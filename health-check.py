#!/usr/bin/env python3
"""
health-check.py
Hourly Pi 5 health logger.

Appends one JSON line per run to /home/admin/logs/health/YYYY-MM-DD_<system>_Pi_Health.jsonl
Designed to run via cron: 0 * * * * /usr/bin/python3 /home/admin/health-check.py --system pihole1

Checks:
  - CPU temperature (vcgencmd)
  - CPU load average (1, 5, 15 min)
  - Memory available
  - PostgreSQL service status
  - SSD free space (/home partition)
  - PiHole stats (via local API)
  - Network interfaces (eth0, wlan0)
  - Internet connectivity (ping + PiHole DNS)

Usage:
  python3 health-check.py --system pihole1           # run once, append to today's log
  python3 health-check.py --system pihole1 --print   # also print to stdout
"""

import json
import os
import re
import subprocess
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

# ── Config ────────────────────────────────────────────────────────────────────

LOG_DIR   = Path("/home/admin/logs/health")
PIHOLE_API_BASE = "http://localhost/api"
PIHOLE_PASSWORD = "7BDwswAIWS3sdTG4p17K5fycf2QlJIXgEK6Dp4JyGYM="

PRINT_OUTPUT = "--print" in sys.argv

# --system <name> identifies which Pi is running this script
# Defaults to hostname if not specified
_system_idx = sys.argv.index("--system") if "--system" in sys.argv else None
SYSTEM_NAME = sys.argv[_system_idx + 1] if _system_idx is not None else os.uname().nodename

# ── Helpers ───────────────────────────────────────────────────────────────────

def run(cmd):
    """Run a shell command, return stdout string or None on error."""
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        return result.stdout.strip() if result.returncode == 0 else None
    except Exception:
        return None

def now_iso():
    return datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")

def today_str():
    return datetime.now().strftime("%Y-%m-%d")

def log_filename():
    return f"{today_str()}_{SYSTEM_NAME}_Pi_Health.jsonl"

# ── Checks ────────────────────────────────────────────────────────────────────

def check_temperature():
    """CPU temperature via vcgencmd."""
    out = run(["vcgencmd", "measure_temp"])
    if out:
        m = re.search(r"temp=([\d.]+)", out)
        if m:
            return float(m.group(1))
    return None

def check_load():
    """Load averages from /proc/loadavg."""
    try:
        with open("/proc/loadavg") as f:
            parts = f.read().split()
        return {
            "load_1m":  float(parts[0]),
            "load_5m":  float(parts[1]),
            "load_15m": float(parts[2]),
        }
    except Exception:
        return {"load_1m": None, "load_5m": None, "load_15m": None}

def check_memory():
    """Available memory in MB from /proc/meminfo."""
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    kb = int(line.split()[1])
                    return round(kb / 1024, 1)
    except Exception:
        pass
    return None

def check_postgresql():
    """Check if postgresql@15-main is active."""
    out = run(["systemctl", "is-active", "postgresql@15-main"])
    return out == "active"

def check_disk(path="/"):
    """Free space in GB for the filesystem containing path."""
    try:
        stat = os.statvfs(path)
        free_gb = (stat.f_bavail * stat.f_frsize) / (1024 ** 3)
        total_gb = (stat.f_blocks * stat.f_frsize) / (1024 ** 3)
        used_pct = round(100 * (1 - stat.f_bavail / stat.f_blocks), 1)
        return {
            "free_gb":  round(free_gb, 2),
            "total_gb": round(total_gb, 2),
            "used_pct": used_pct,
        }
    except Exception:
        return {"free_gb": None, "total_gb": None, "used_pct": None}

def check_pihole():
    """PiHole v6 summary stats via session auth."""
    try:
        # Step 1: authenticate
        auth_data = json.dumps({"password": PIHOLE_PASSWORD}).encode()
        auth_req = urllib.request.Request(
            f"{PIHOLE_API_BASE}/auth",
            data=auth_data,
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        with urllib.request.urlopen(auth_req, timeout=5) as r:
            auth_resp = json.loads(r.read().decode())
        sid = auth_resp["session"]["sid"]

        # Step 2: get stats
        stats_req = urllib.request.Request(
            f"{PIHOLE_API_BASE}/stats/summary",
            headers={"X-FTL-SID": sid}
        )
        with urllib.request.urlopen(stats_req, timeout=5) as r:
            data = json.loads(r.read().decode())

        # Step 3: get blocking status
        blocking_req = urllib.request.Request(
            f"{PIHOLE_API_BASE}/dns/blocking",
            headers={"X-FTL-SID": sid}
        )
        with urllib.request.urlopen(blocking_req, timeout=5) as r:
            blocking_data = json.loads(r.read().decode())

        return {
            "queries_today":   data["queries"]["total"],
            "blocked_today":   data["queries"]["blocked"],
            "blocked_pct":     round(data["queries"]["percent_blocked"], 1),
            "domains_blocked": data["gravity"]["domains_being_blocked"],
            "status":          blocking_data.get("blocking", "unknown"),
        }
    except Exception as e:
        return {
            "queries_today": None, "blocked_today": None,
            "blocked_pct": None, "domains_blocked": None,
            "status": "error", "error": str(e),
        }

def check_network():
    """IP addresses for eth0 and wlan0."""
    def get_ip(iface):
        out = run(["ip", "-4", "addr", "show", iface])
        if out:
            m = re.search(r"inet ([\d.]+)/", out)
            if m:
                return m.group(1)
        return None

    return {
        "eth0_ip":  get_ip("eth0"),
        "wlan0_ip": get_ip("wlan0"),
    }

def check_connectivity():
    """Ping 1.1.1.1 (raw IP) and test PiHole DNS directly via dig."""
    def ping(target):
        out = run(["ping", "-c", "1", "-W", "3", target])
        return out is not None

    ip_ok  = ping("1.1.1.1")
    # Test PiHole DNS directly at 127.0.0.1 — avoids Tailscale DNS taking over
    dns_ok = run(["dig", "+short", "google.com", "@127.0.0.1"]) not in [None, ""]
    return {
        "ping_ip_ok":  ip_ok,
        "ping_dns_ok": dns_ok,
    }

def check_pgdump_log():
    """Check if pgdump.log has grown since last check (errors present)."""
    log_path = Path("/home/admin/backups/pgdump.log")
    try:
        size = log_path.stat().st_size
        return {"pgdump_log_bytes": size, "pgdump_log_errors": size > 0}
    except Exception:
        return {"pgdump_log_bytes": None, "pgdump_log_errors": None}


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    ts = now_iso()

    load = check_load()
    disk = check_disk("/home")
    network = check_network()
    pihole = check_pihole()
    connectivity = check_connectivity()
    pgdump = check_pgdump_log()

    record = {
        "system":       SYSTEM_NAME,
        "ts":           ts,
        "temp_c":       check_temperature(),
        "load_1m":      load["load_1m"],
        "load_5m":      load["load_5m"],
        "load_15m":     load["load_15m"],
        "mem_avail_mb": check_memory(),
        "pg_running":   check_postgresql(),
        "ssd_free_gb":  disk["free_gb"],
        "ssd_total_gb": disk["total_gb"],
        "ssd_used_pct": disk["used_pct"],
        "eth0_ip":      network["eth0_ip"],
        "wlan0_ip":     network["wlan0_ip"],
        "ping_ip_ok":   connectivity["ping_ip_ok"],
        "ping_dns_ok":  connectivity["ping_dns_ok"],
        "pihole_queries_today":   pihole["queries_today"],
        "pihole_blocked_today":   pihole["blocked_today"],
        "pihole_blocked_pct":     pihole["blocked_pct"],
        "pihole_domains_blocked": pihole["domains_blocked"],
        "pihole_status":          pihole["status"],
        "pgdump_log_bytes":       pgdump["pgdump_log_bytes"],
        "pgdump_log_errors":      pgdump["pgdump_log_errors"],
    }

    # Write to daily log file
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_file = LOG_DIR / log_filename()
    with open(log_file, "a") as f:
        f.write(json.dumps(record) + "\n")

    if PRINT_OUTPUT:
        print(json.dumps(record, indent=2))

if __name__ == "__main__":
    main()
