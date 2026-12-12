#!/usr/bin/env python3
"""Tells you when the collector has gone quiet. Reads data/health.json (written with every kept row) and sends an ntfy push when the newest
write is older than --stale-min minutes. Standard library only.

A kept row is written at least every 30 minutes (the heartbeat), so 90 minutes of silence means the sampler chain has stopped, not that
the market is quiet. The push carries no prices and no holdings.

To avoid a push every half hour for the same outage, a push goes out in the first check window after the limit is crossed, and again
once every 6 hours while the outage lasts. GitHub drops some cron runs, so this is a best effort second pair of eyes; the archive
collector in weldon-dashboard checks keju2 independently every 2 hours.

   python3 scripts/health_watch.py [--health data/health.json] [--stale-min 90] [--window-min 30] [--dry-run]
Environment: NTFY_TOPIC (required to send), NTFY_SERVER (default https://ntfy.sh)
"""
import argparse, json, os, sys, urllib.request
from datetime import datetime, timezone

REPEAT_MIN = 360


def age_minutes(health, now):
    up = datetime.strptime(health["updated_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return (now - up).total_seconds() / 60.0


def decide(health, now, stale_min=90, window_min=30):
    """(state, message). state is ok, stale (send a push now), stale_quiet (stale but already announced) or unreadable (send a push now)."""
    try:
        age = age_minutes(health, now)
    except Exception:
        return "unreadable", "keju2 data/health.json cannot be read, the collector may be down"
    if age < stale_min:
        return "ok", f"collector alive, last write {age:.0f} minutes ago"
    over = age - stale_min
    msg = f"keju2 collector silent for {age / 60:.1f} hours (last write {health.get('updated_utc')}, last reason: {health.get('last_reason')})"
    if over % REPEAT_MIN < window_min:
        return "stale", msg
    return "stale_quiet", msg


def send(topic, server, message):
    req = urllib.request.Request(f"{server.rstrip('/')}/{topic}", data=message.encode("utf-8"),
                                 headers={"Title": "keju2 collector stale", "Priority": "high", "Tags": "warning"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.status


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--health", default="data/health.json")
    ap.add_argument("--stale-min", type=float, default=90)
    ap.add_argument("--window-min", type=float, default=30)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    try:
        health = json.load(open(a.health, encoding="utf-8"))
    except Exception:
        health = None
    state, msg = decide(health or {}, datetime.now(timezone.utc), a.stale_min, a.window_min)
    print(f"{state}: {msg}")
    if state in ("stale", "unreadable") and not a.dry_run:
        topic = os.environ.get("NTFY_TOPIC", "").strip()
        if topic:
            try:
                print("ntfy", send(topic, os.environ.get("NTFY_SERVER") or "https://ntfy.sh", msg))
            except Exception as e:
                print(f"ntfy failed: {type(e).__name__}")
        else:
            print("NTFY_TOPIC is not set, no push sent")
    return 1 if state.startswith("stale") or state == "unreadable" else 0      # a red run also makes GitHub email the owner


if __name__ == "__main__":
    sys.exit(main())
