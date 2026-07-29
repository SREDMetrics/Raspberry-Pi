#!/usr/bin/env python3
"""
health-summary.py

AI-driven narrative summary of Pi health monitoring data.
Reads weekly aggregate JSON + recent daily JSONL files,
calls Claude API, and produces a concise human narrative.

Usage:
    python3 health-summary.py [--system pihole1] [--week 2026-W29] [--on-demand]

Options:
    --system <name>   System name (default: pihole1)
    --week <id>       Week to summarise e.g. 2026-W29 (default: most recent)
    --on-demand       Run immediately regardless of day (default: runs on Sunday only)
    --dry-run         Print prompt without calling Claude API
    --output <dir>    Override output directory (default: ~/summaries)

Output:
    ~/summaries/<week>_<system>_summary.txt   narrative text
    ~/summaries/<week>_<system>_summary.log   full log with data used
    stdout                                     narrative text
"""

import sys
import os
import json
import glob
import argparse
import datetime
import urllib.request
import urllib.error
from pathlib import Path

VERSION = "1.0.0"
SYSTEM  = "pihole1"

# ---------------------------------------------------------------------------
# Load .env
# ---------------------------------------------------------------------------

def load_env(path=None):
    """Load key=value pairs from .env file into os.environ."""
    candidates = [
        path,
        Path.home() / ".env",
        Path(__file__).parent / ".env",
    ]
    for p in candidates:
        if p and Path(p).exists():
            with open(p) as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, _, v = line.partition("=")
                        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
            return str(p)
    return None

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

DATA_DIR    = Path.home()          # where *.jsonl and aggregate JSON files live
SUMMARY_DIR = Path.home() / "logs" / "health" / "summaries"
CLAUDE_API  = "https://api.anthropic.com/v1/messages"
CLAUDE_MODEL = "claude-sonnet-4-6"

TEMP_SPIKE_THRESHOLD = 60.0        # °C — matches health-check.py
TEMP_WARN_THRESHOLD  = 58.0        # °C — worth noting in summary

# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------

def parse_args():
    p = argparse.ArgumentParser(description="Pi health AI summary")
    p.add_argument("--system",    default="pihole1")
    p.add_argument("--week",      default=None,  help="Week ID e.g. 2026-W29")
    p.add_argument("--on-demand", action="store_true")
    p.add_argument("--dry-run",   action="store_true")
    p.add_argument("--output",    default=None)
    return p.parse_args()

# ---------------------------------------------------------------------------
# File discovery
# ---------------------------------------------------------------------------

def current_week_id():
    today = datetime.date.today()
    return f"{today.isocalendar()[0]}-W{today.isocalendar()[1]:02d}"

def find_weekly_aggregate(system, week_id, data_dir):
    pattern = str(data_dir / "weekly" / f"{week_id}_{system}_Pi_Health_Weekly.json")
    matches = glob.glob(pattern)
    return matches[0] if matches else None

def find_monthly_aggregate(system, data_dir):
    year_month = datetime.date.today().strftime("%Y-%m")
    pattern = str(data_dir / "monthly" / f"{year_month}_{system}_Pi_Health_Monthly.json")
    matches = glob.glob(pattern)
    return matches[0] if matches else None

def find_daily_jsonl(system, data_dir, days=7):
    """Find JSONL files for the last N days."""
    files = []
    today = datetime.date.today()
    for i in range(days):
        d = today - datetime.timedelta(days=i)
        pattern = str(data_dir / f"{d.isoformat()}_{system}_Pi_Health.jsonl")
        matches = glob.glob(pattern)
        if matches:
            files.append(matches[0])
    return sorted(files)

def load_jsonl(path):
    rows = []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    return rows

# ---------------------------------------------------------------------------
# Data preparation
# ---------------------------------------------------------------------------

def extract_flagged_rows(all_rows):
    """Return rows where something notable happened."""
    flagged = []
    for r in all_rows:
        notable = (
            r.get("temp_c", 0) >= TEMP_WARN_THRESHOLD or
            not r.get("pg_running", True) or
            not r.get("ping_ip_ok", True) or
            not r.get("ping_dns_ok", True) or
            r.get("pihole_status") == "error" or
            r.get("pgdump_log_errors", False)
        )
        if notable:
            flagged.append({
                "ts":            r.get("ts"),
                "temp_c":        r.get("temp_c"),
                "load_1m":       r.get("load_1m"),
                "pg_running":    r.get("pg_running"),
                "ping_ip_ok":    r.get("ping_ip_ok"),
                "ping_dns_ok":   r.get("ping_dns_ok"),
                "pihole_status": r.get("pihole_status"),
                "pgdump_errors": r.get("pgdump_log_errors"),
                "ssd_free_gb":   r.get("ssd_free_gb"),
            })
    return flagged

def ssd_days_remaining(monthly):
    """Estimate days until SSD is full based on monthly change rate."""
    try:
        avg_free = monthly["ssd"]["avg"]
        change_gb = monthly["ssd"]["change_gb"]  # negative = growing
        total = monthly["ssd"].get("min", 0) + abs(change_gb)
        if change_gb >= 0:
            return None  # shrinking or stable
        daily_growth = abs(change_gb) / 30.0
        if daily_growth == 0:
            return None
        return int(avg_free / daily_growth)
    except (KeyError, TypeError, ZeroDivisionError):
        return None

def build_context(week_id, system, weekly, monthly, flagged_rows, jsonl_files):
    """Build structured context string for Claude."""
    lines = []

    lines.append(f"SYSTEM: {system}")
    lines.append(f"REPORT PERIOD: {week_id}")
    lines.append(f"GENERATED: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M')}")
    lines.append("")

    if weekly:
        w = weekly
        lines.append("=== WEEKLY AGGREGATE ===")
        lines.append(f"Records: {w.get('record_count')} hourly checks")
        lines.append(f"Period: {w.get('first_ts')} to {w.get('last_ts')}")
        lines.append("")

        t = w.get("temperature", {})
        lines.append(f"Temperature: avg={t.get('avg')}°C  min={t.get('min')}°C  max={t.get('max')}°C")
        lines.append(f"  Spikes (>{TEMP_SPIKE_THRESHOLD}°C): {t.get('spike_count', 0)}")
        if t.get("spikes"):
            for s in t["spikes"]:
                lines.append(f"    {s['ts']}: {s['temp_c']}°C")

        ld = w.get("load", {})
        lines.append(f"CPU Load (1m): avg={ld.get('avg')}  max={ld.get('max')}  peak_at={ld.get('peak_ts')}")

        mem = w.get("memory", {})
        lines.append(f"Memory available: avg={mem.get('avg')}MB  min={mem.get('min')}MB  max={mem.get('max')}MB")

        ssd = w.get("ssd", {})
        lines.append(f"SSD free: avg={ssd.get('avg')}GB  change={ssd.get('change_gb')}GB this week")

        svc = w.get("services", {})
        lines.append(f"PostgreSQL failures: {svc.get('pg_failures', 0)}")
        lines.append(f"pg_dump errors: {svc.get('pgdump_errors', 0)}")
        lines.append(f"PiHole API error count: {svc.get('pihole_error_count', 0)}")

        conn = w.get("connectivity", {})
        lines.append(f"Ping IP failures: {conn.get('ping_ip_failures', 0)}")
        lines.append(f"Ping DNS failures: {conn.get('ping_dns_failures', 0)}")

        ph = w.get("pihole", {})
        if ph.get("blocked_pct_avg") is not None:
            lines.append(f"PiHole blocking: avg={ph.get('blocked_pct_avg')}%  min={ph.get('blocked_pct_min')}%  max={ph.get('blocked_pct_max')}%")
        else:
            lines.append("PiHole blocking: data unavailable (API auth error)")

        flags = w.get("flags", {})
        lines.append(f"Flags: {json.dumps(flags)}")
        lines.append("")

    if monthly:
        m = monthly
        lines.append("=== MONTHLY CONTEXT ===")
        lines.append(f"Period: {m.get('first_ts')} to {m.get('last_ts')} ({m.get('record_count')} records)")

        t = m.get("temperature", {})
        lines.append(f"Temperature: avg={t.get('avg')}°C  max={t.get('max')}°C  spikes={t.get('spike_count', 0)}")

        ssd = m.get("ssd", {})
        lines.append(f"SSD change this month: {ssd.get('change_gb')}GB")

        days_left = ssd_days_remaining(m)
        if days_left:
            lines.append(f"SSD estimated days until full: {days_left} days (~{days_left//30} months)")

        svc = m.get("services", {})
        lines.append(f"Monthly PiHole API errors: {svc.get('pihole_error_count', 0)}")
        conn = m.get("connectivity", {})
        lines.append(f"Monthly DNS failures: {conn.get('ping_dns_failures', 0)}")
        lines.append("")

    if flagged_rows:
        lines.append(f"=== NOTABLE HOURLY READINGS ({len(flagged_rows)} rows) ===")
        # Cap at 30 rows to keep prompt reasonable
        for r in flagged_rows[:30]:
            issues = []
            if r.get("temp_c", 0) >= TEMP_WARN_THRESHOLD:
                issues.append(f"temp={r['temp_c']}°C")
            if not r.get("pg_running", True):
                issues.append("PG_DOWN")
            if not r.get("ping_ip_ok", True):
                issues.append("PING_IP_FAIL")
            if not r.get("ping_dns_ok", True):
                issues.append("PING_DNS_FAIL")
            if r.get("pihole_status") == "error":
                issues.append("PIHOLE_ERR")
            if r.get("pgdump_errors"):
                issues.append("PGDUMP_ERR")
            lines.append(f"  {r.get('ts')}: {', '.join(issues)}")
        if len(flagged_rows) > 30:
            lines.append(f"  ... and {len(flagged_rows)-30} more notable rows")
        lines.append("")

    lines.append(f"JSONL files used: {[os.path.basename(f) for f in jsonl_files]}")

    return "\n".join(lines)

# ---------------------------------------------------------------------------
# Claude API call
# ---------------------------------------------------------------------------

def call_claude(context, dry_run=False):
    prompt = f"""You are a concise system health analyst for a Raspberry Pi 5 home server (pihole1).
Analyse the following health monitoring data and write a clear, concise narrative summary.

The system runs: PostgreSQL (archive databases), PiHole v6 (DNS ad blocker), Tailscale VPN, 
and a custom health monitoring pipeline. It serves a home network in Toronto.

Known baselines:
- Temperature: normal range 50-58°C. Threshold alert at 60°C. The 2AM pg_dump spike to ~61.5°C is expected and known.
- CPU load: normally very low (< 0.15). Spikes during pg_dump are expected.
- SSD: 219GB total, ~13% used. Slow growth expected from database accumulation.
- PiHole: normally blocks 17-19% of queries.
- PiHole API errors: if pihole_error_count > 0, the session auth is failing — likely a password/token issue.
- DNS ping failures in late W28 were a known transient issue during router migration.

Write the summary in this structure:
1. One-line overall verdict (healthy / attention needed / action required)
2. Subsystem status — Temperature, PostgreSQL, PiHole, Connectivity, SSD — one line each
3. Notable events or trends this week vs monthly baseline
4. Action items (if any) — be specific

Keep it to one screen (~25 lines). Use plain text, no markdown formatting.
Be direct — skip phrases like "it's worth noting" or "it appears that".

HEALTH DATA:
{context}"""

    if dry_run:
        print("=== DRY RUN — PROMPT ===")
        print(prompt)
        print("=== END PROMPT ===")
        return "[dry-run — no API call made]"

    payload = json.dumps({
        "model": CLAUDE_MODEL,
        "max_tokens": 1000,
        "messages": [{"role": "user", "content": prompt}]
    }).encode("utf-8")

    req = urllib.request.Request(
        CLAUDE_API,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "x-api-key": os.environ.get("ANTHROPIC_API_KEY", ""),
            "anthropic-version": "2023-06-01",
        },
        method="POST"
    )

    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode())
            return data["content"][0]["text"]
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        raise RuntimeError(f"Claude API error {e.code}: {body}")

# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def write_outputs(summary_text, context, week_id, system, output_dir, log_lines):
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    stem = f"{week_id}_{system}_summary"

    # Narrative text file
    txt_path = output_dir / f"{stem}.txt"
    with open(txt_path, "w") as f:
        f.write(summary_text + "\n")

    # Full log with context used
    log_path = output_dir / f"{stem}.log"
    with open(log_path, "w") as f:
        f.write("\n".join(log_lines) + "\n")
        f.write("\n=== DATA CONTEXT SENT TO CLAUDE ===\n")
        f.write(context + "\n")
        f.write("\n=== AI SUMMARY ===\n")
        f.write(summary_text + "\n")

    return txt_path, log_path

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    args = parse_args()

    # Load .env for API key
    env_path = load_env()

    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key and not args.dry_run:
        print("ERROR: ANTHROPIC_API_KEY not found in environment or .env file.", file=sys.stderr)
        sys.exit(1)

    print(f"health-summary.py  v{VERSION}  {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}", file=sys.stderr)
    print(f"System: {args.system}  Env: {env_path or 'not found'}", file=sys.stderr)

    # Day-of-week guard — only run on Sunday unless --on-demand
    if not args.on_demand:
        if datetime.date.today().weekday() != 6:  # 6 = Sunday
            print("Not Sunday — use --on-demand to run today. Exiting.", file=sys.stderr)
            sys.exit(0)

    week_id = args.week or current_week_id()
    print(f"Week: {week_id}", file=sys.stderr)

    output_dir = args.output or str(Path.home() / "logs" / "health" / "summaries")

    log_lines = [
        f"health-summary.py  v{VERSION}",
        f"System: {args.system}  Week: {week_id}",
        f"Generated: {datetime.datetime.now().isoformat()}",
        "",
    ]

    # Load aggregate files
    weekly_path  = find_weekly_aggregate(args.system, week_id, DATA_DIR)
    monthly_path = find_monthly_aggregate(args.system, DATA_DIR)

    weekly  = json.load(open(weekly_path))  if weekly_path  else None
    monthly = json.load(open(monthly_path)) if monthly_path else None

    log_lines.append(f"Weekly aggregate:  {weekly_path or 'NOT FOUND'}")
    log_lines.append(f"Monthly aggregate: {monthly_path or 'NOT FOUND'}")

    if not weekly:
        print(f"ERROR: No weekly aggregate found for {week_id}. Run health-aggregate.py first.", file=sys.stderr)
        sys.exit(1)

    # Load JSONL files
    jsonl_files = find_daily_jsonl(args.system, DATA_DIR, days=7)
    log_lines.append(f"JSONL files: {len(jsonl_files)}")

    all_rows = []
    for f in jsonl_files:
        all_rows.extend(load_jsonl(f))

    flagged_rows = extract_flagged_rows(all_rows)
    log_lines.append(f"Total hourly records: {len(all_rows)}")
    log_lines.append(f"Notable rows: {len(flagged_rows)}")
    log_lines.append("")

    # Build context and call Claude
    context = build_context(week_id, args.system, weekly, monthly, flagged_rows, jsonl_files)

    print("Calling Claude API...", file=sys.stderr)
    summary_text = call_claude(context, dry_run=args.dry_run)

    # Output
    txt_path, log_path = write_outputs(summary_text, context, week_id, args.system, output_dir, log_lines)

    # Print to stdout
    header = f"{'='*72}\npihole1 Health Summary — {week_id}\n{'='*72}\n"
    print(header)
    print(summary_text)
    print(f"\n{'='*72}")
    print(f"Summary: {txt_path}")
    print(f"Log:     {log_path}")

if __name__ == "__main__":
    main()
