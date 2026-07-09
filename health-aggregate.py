#!/usr/bin/env python3
"""
health-aggregate.py
Daily, weekly, and monthly aggregator for Pi 5 health logs.

Reads hourly records from YYYY-MM-DD_Pi_Health.jsonl log files,
computes min/max/avg for numeric metrics, counts events (failures, spikes),
and writes aggregated JSON records to:
  /home/admin/logs/health/daily/YYYY-MM-DD_Pi_Health_Daily.json
  /home/admin/logs/health/weekly/YYYY-WNN_Pi_Health_Weekly.json
  /home/admin/logs/health/monthly/YYYY-MM_Pi_Health_Monthly.json

All three are updated on every run — weekly and monthly are rebuilt from
scratch from the existing daily files, ensuring consistency.

Designed to run via cron at 23:55 each night:
  55 23 * * * /usr/bin/python3 /home/admin/health-aggregate.py 2>> /home/admin/logs/health/errors.log

Usage:
  python3 health-aggregate.py              # aggregate yesterday, update week/month
  python3 health-aggregate.py --today      # aggregate today so far, update week/month
  python3 health-aggregate.py --date 2026-07-06   # aggregate a specific date
  python3 health-aggregate.py --print      # also print daily result to stdout
"""

import json
import sys
from datetime import datetime, timedelta, date
from pathlib import Path
from statistics import mean

# ── Config ────────────────────────────────────────────────────────────────────

HEALTH_DIR   = Path("/home/admin/logs/health")
DAILY_DIR    = HEALTH_DIR / "daily"
WEEKLY_DIR   = HEALTH_DIR / "weekly"
MONTHLY_DIR  = HEALTH_DIR / "monthly"

TEMP_WARN_C  = 60.0   # temperature considered a warning spike
LOAD_WARN    = 1.0    # load average considered elevated

# ── Args ──────────────────────────────────────────────────────────────────────

args = sys.argv[1:]
PRINT_OUTPUT = "--print" in args

if "--today" in args:
    target_date = datetime.now().strftime("%Y-%m-%d")
elif "--date" in args:
    idx = args.index("--date")
    target_date = args[idx + 1]
else:
    target_date = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")

# --system <name> must match the name used in health-check.py
_sys_idx = args.index("--system") if "--system" in args else None
SYSTEM_NAME = args[_sys_idx + 1] if _sys_idx is not None else "pihole1"

# ── Helper: load a single daily log file ─────────────────────────────────────

def load_hourly(date_str):
    """Load hourly records from a daily .jsonl file. Returns [] if not found."""
    log_file = HEALTH_DIR / f"{date_str}_{SYSTEM_NAME}_Pi_Health.jsonl"
    if not log_file.exists():
        return []
    records = []
    with open(log_file) as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    return records

# ── Helper: aggregate a list of hourly records ────────────────────────────────

def vals(records, key):
    return [r[key] for r in records if r.get(key) is not None]

def stats(records, key):
    v = vals(records, key)
    if not v:
        return {"min": None, "max": None, "avg": None}
    return {"min": round(min(v), 2), "max": round(max(v), 2), "avg": round(mean(v), 2)}

def count_false(records, key):
    return sum(1 for r in records if r.get(key) is False)

def count_true(records, key):
    return sum(1 for r in records if r.get(key) is True)

def peak_record(records, key):
    v = [(r[key], r['ts']) for r in records if r.get(key) is not None]
    return max(v, key=lambda x: x[0]) if v else None

def build_aggregate(records, date_str, period_label):
    """Build an aggregate dict from a list of hourly records."""
    if not records:
        return None

    temp_stats = stats(records, "temp_c")
    load_stats = stats(records, "load_1m")
    mem_stats  = stats(records, "mem_avail_mb")
    ssd_stats  = stats(records, "ssd_free_gb")

    temp_peak = peak_record(records, "temp_c")
    load_peak = peak_record(records, "load_1m")

    temp_spikes = [
        {"ts": r["ts"], "temp_c": r["temp_c"]}
        for r in records
        if r.get("temp_c") is not None and r["temp_c"] >= TEMP_WARN_C
    ]

    pg_failures       = count_false(records, "pg_running")
    ping_ip_failures  = count_false(records, "ping_ip_ok")
    ping_dns_failures = count_false(records, "ping_dns_ok")
    pgdump_errors     = count_true(records, "pgdump_log_errors")
    pihole_errors     = sum(1 for r in records if r.get("pihole_status") == "error")

    pihole_blocked = vals(records, "pihole_blocked_pct")
    pihole_stats = {
        "blocked_pct_min": round(min(pihole_blocked), 1) if pihole_blocked else None,
        "blocked_pct_max": round(max(pihole_blocked), 1) if pihole_blocked else None,
        "blocked_pct_avg": round(mean(pihole_blocked), 1) if pihole_blocked else None,
    }

    first_ssd = records[0].get("ssd_free_gb")
    last_ssd  = records[-1].get("ssd_free_gb")
    ssd_change_gb = round(last_ssd - first_ssd, 3) if first_ssd and last_ssd else None

    eth0_ips  = sorted(set(r["eth0_ip"]  for r in records if r.get("eth0_ip")))
    wlan0_ips = sorted(set(r["wlan0_ip"] for r in records if r.get("wlan0_ip")))

    return {
        "period":       period_label,
        "date":         date_str,
        "generated_at": datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z"),
        "record_count": len(records),
        "first_ts":     records[0]["ts"],
        "last_ts":      records[-1]["ts"],
        "temperature": {
            **temp_stats,
            "peak_ts":     temp_peak[1] if temp_peak else None,
            "spikes":      temp_spikes,
            "spike_count": len(temp_spikes),
        },
        "load":   {**load_stats, "peak_ts": load_peak[1] if load_peak else None},
        "memory": mem_stats,
        "ssd":    {**ssd_stats, "change_gb": ssd_change_gb},
        "services": {
            "pg_failures":        pg_failures,
            "pgdump_errors":      pgdump_errors,
            "pihole_error_count": pihole_errors,
        },
        "connectivity": {
            "ping_ip_failures":  ping_ip_failures,
            "ping_dns_failures": ping_dns_failures,
        },
        "pihole": pihole_stats,
        "network": {"eth0_ips": eth0_ips, "wlan0_ips": wlan0_ips},
        "flags": {
            "any_temp_spike":    len(temp_spikes) > 0,
            "any_pg_failure":    pg_failures > 0,
            "any_dns_failure":   ping_dns_failures > 0,
            "any_pgdump_error":  pgdump_errors > 0,
            "any_pihole_error":  pihole_errors > 0,
            "all_checks_passed": (pg_failures == 0 and ping_ip_failures == 0
                                  and ping_dns_failures == 0 and pgdump_errors == 0
                                  and len(temp_spikes) == 0),
        },
    }

# ── Write aggregate ───────────────────────────────────────────────────────────

def write_aggregate(agg, out_dir, filename):
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / filename
    with open(out_file, "w") as f:
        json.dump(agg, f, indent=2)
    return out_file

def print_summary(agg, label):
    flags  = agg["flags"]
    status = "\u2705 All clear" if flags["all_checks_passed"] else "\u26a0\ufe0f  Issues detected"
    t = agg["temperature"]
    print(f"{status} \u2014 {label} \u2014 {agg['record_count']} records \u2014 "
          f"temp {t['min']}\u00b0-{t['max']}\u00b0C avg {t['avg']}\u00b0C")
    if flags["any_temp_spike"]:
        print(f"   \U0001f321  {t['spike_count']} temperature spike(s) >= {TEMP_WARN_C}\u00b0C")
    if flags["any_pg_failure"]:
        print(f"   \U0001f534 PostgreSQL down for {agg['services']['pg_failures']} check(s)")
    if flags["any_dns_failure"]:
        print(f"   \u26a0\ufe0f  DNS failures: {agg['connectivity']['ping_dns_failures']} check(s)")
    if flags["any_pgdump_error"]:
        print(f"   \U0001f4be pg_dump errors detected")

# ── ISO calendar week helpers ─────────────────────────────────────────────────

def week_dates(date_str):
    d = date.fromisoformat(date_str)
    monday = d - timedelta(days=d.weekday())
    return [(monday + timedelta(days=i)).isoformat() for i in range(7)]

def week_label(date_str):
    d = date.fromisoformat(date_str)
    year, week, _ = d.isocalendar()
    return f"{year}-W{week:02d}"

def month_dates(date_str):
    d = date.fromisoformat(date_str)
    first = date(d.year, d.month, 1)
    days = (d - first).days + 1
    return [(first + timedelta(days=i)).isoformat() for i in range(days)]

def month_label(date_str):
    return date_str[:7]

# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    # ── Daily ─────────────────────────────────────────────────────────────────
    hourly = load_hourly(target_date)
    if not hourly:
        print(f"No hourly records found for {target_date}", file=sys.stderr)
        sys.exit(1)

    daily_agg  = build_aggregate(hourly, target_date, "daily")
    daily_file = write_aggregate(daily_agg, DAILY_DIR,
                                 f"{target_date}_{SYSTEM_NAME}_Pi_Health_Daily.json")
    print_summary(daily_agg, target_date)
    print(f"   Written: {daily_file}")
    if PRINT_OUTPUT:
        print(json.dumps(daily_agg, indent=2))

    # ── Weekly (rebuild from hourly logs for each day this week) ──────────────
    w_label   = week_label(target_date)
    w_records = []
    for d in week_dates(target_date):
        w_records.extend(load_hourly(d))

    if w_records:
        weekly_agg  = build_aggregate(w_records, w_label, "weekly")
        weekly_file = write_aggregate(weekly_agg, WEEKLY_DIR,
                                      f"{w_label}_{SYSTEM_NAME}_Pi_Health_Weekly.json")
        print_summary(weekly_agg, f"Week {w_label}")
        print(f"   Written: {weekly_file}")

    # ── Monthly (rebuild from hourly logs for each day this month) ────────────
    m_label   = month_label(target_date)
    m_records = []
    for d in month_dates(target_date):
        m_records.extend(load_hourly(d))

    if m_records:
        monthly_agg  = build_aggregate(m_records, m_label, "monthly")
        monthly_file = write_aggregate(monthly_agg, MONTHLY_DIR,
                                       f"{m_label}_{SYSTEM_NAME}_Pi_Health_Monthly.json")
        print_summary(monthly_agg, f"Month {m_label}")
        print(f"   Written: {monthly_file}")

if __name__ == "__main__":
    main()
