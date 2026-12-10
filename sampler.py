#!/usr/bin/env python3
"""
Keju sampler: runs the collector (fetch_gold_prices.main) every few minutes inside one long GitHub Actions job,
keeps a row only when it carries news, and commits it.

Why. GitHub drops most scheduled triggers. Measured on 10 Dec 2026, the four hourly cron workflows delivered 11 rows a
day against 96 scheduled (12 percent), with gaps up to 15 hours. A cron entry is a request, not a promise. This job does
not depend on the schedule: it runs for about 5.5 hours, samples every `--every` minutes, and starts its own successor
shortly before the end (workflow_dispatch, which GITHUB_TOKEN is allowed to trigger). A cron entry stays in the workflow
only as a watchdog that restarts the chain if it ever breaks.

What it keeps. A row is kept when a UOB price changed, the spot moved by 0.05 percent or more, or 30 minutes passed since
the last kept row (a heartbeat, so a quiet market still shows the collector alive). A cycle in which the UOB prices
failed is dropped unless the heartbeat is due. Dropped rows are rolled back: the CSV files, gold_prices.json and
history_2026.json go back to their state before the cycle.

history_<year>.json (the raw collector record of every kept row, with source errors and status) is kept alive: it is committed
with each kept row and rolled back with the CSVs when a cycle is dropped. The file name carries the UTC year, so 1 January 2027
starts history_2027.json by itself. Because only kept rows are written, it grows with the rows kept, not with the cycles run.

Writes data/health.json with each kept row so a dashboard can say how alive the collector is.
Standard library only.
"""
import argparse
import csv
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone, timedelta

HEARTBEAT_MIN = 30
SPOT_MOVE = 0.0005                      # 0.05 percent
UOB_FIELDS = ("uob_gsa_sell", "uob_gsa_buy", "uob_1kg_sell", "uob_1kg_buy")
SPOT_FIELD = "gold_spot_usd_avg"
MAX_CONSECUTIVE_FAILURES = 5


def now_utc():
    return datetime.now(timezone.utc)


def num(x):
    try:
        v = float(x)
        return v if v == v else None
    except (TypeError, ValueError):
        return None


def parse_ts(s):
    try:
        return datetime.fromisoformat(s)
    except (TypeError, ValueError):
        return None


def last_row(path):
    """Last data row of a CSV as a dict, or None. Reads only the tail of the file."""
    if not os.path.exists(path):
        return None
    with open(path, "rb") as f:
        head = f.readline().decode("utf-8", "replace").strip()
        f.seek(0, os.SEEK_END)
        size = f.tell()
        f.seek(max(0, size - 40000))
        tail = f.read().decode("utf-8", "replace").splitlines()
    lines = [l for l in tail if l.strip()]
    if not lines or lines[-1].strip() == head:
        return None
    header = next(csv.reader([head]))
    vals = next(csv.reader([lines[-1]]))
    if len(vals) != len(header):
        return None
    return dict(zip(header, vals))


def decide(prev, new, heartbeat_min=HEARTBEAT_MIN):
    """Return (keep, reason). `prev` is the last kept row (or None), `new` the row the cycle just appended."""
    if new is None:
        return False, "no new row"
    if prev is None:
        return True, "first row"
    pt, nt = parse_ts(prev.get("timestamp")), parse_ts(new.get("timestamp"))
    due = pt is None or nt is None or (nt - pt) >= timedelta(minutes=heartbeat_min)
    prev_uob_ok = all(num(prev.get(k)) is not None for k in UOB_FIELDS[:2])
    new_uob_ok = all(num(new.get(k)) is not None for k in UOB_FIELDS[:2])
    if prev_uob_ok and not new_uob_ok:
        return (True, "heartbeat, UOB failed") if due else (False, "UOB failed, dropped")
    if any(new.get(k) != prev.get(k) for k in UOB_FIELDS):
        return True, "UOB price changed"
    ps, ns = num(prev.get(SPOT_FIELD)), num(new.get(SPOT_FIELD))
    if ps and ns and abs(ns - ps) / ps >= SPOT_MOVE:
        return True, "spot moved"
    if due:
        return True, "heartbeat"
    return False, "unchanged"


class Sampler:
    def __init__(self, fetch, every_min, minutes, handoff=None, push=True, repo=".", log=print, sleep=time.sleep, clock=now_utc,
                 heartbeat_min=HEARTBEAT_MIN, daily=None, daily_file="data/overheat.json", daily_hours=6):
        self.fetch, self.every, self.minutes, self.handoff, self.push = fetch, every_min, minutes, handoff, push
        self.repo, self.log, self.sleep, self.clock, self.heartbeat_min = repo, log, sleep, clock, heartbeat_min
        self.started = clock()
        self.stats = dict(cycles=0, kept=0, dropped=0, failed=0, last_reason="", last_kept_utc=None, consecutive_failures=0)
        self.handed_off = False
        self.daily, self.daily_file, self.daily_hours, self.last_daily = daily, daily_file, daily_hours, None

    # ---- paths
    def csv_paths(self):
        n = self.clock()
        return [os.path.join(self.repo, "data", n.strftime("%Y-%m") + ".csv"), os.path.join(self.repo, "data", n.strftime("%Y") + ".csv")]

    def history_path(self):
        return os.path.join(self.repo, f"history_{self.clock().strftime('%Y')}.json")

    def tracked(self):
        return self.csv_paths() + [os.path.join(self.repo, "gold_prices.json"), self.history_path()]

    # ---- one cycle
    def cycle(self):
        self.stats["cycles"] += 1
        bak = tempfile.mkdtemp(prefix="sampler_bak_")
        saved = {}
        for p in self.tracked():
            if os.path.exists(p):
                saved[p] = os.path.join(bak, str(len(saved)))
                shutil.copy2(p, saved[p])
        annual = self.csv_paths()[1]
        prev = last_row(annual)
        try:
            cwd = os.getcwd()
            os.chdir(self.repo)
            try:
                self.fetch()
            finally:
                os.chdir(cwd)
            ok = True
        except BaseException as e:                       # SystemExit included: a collector must not stop the loop
            if isinstance(e, KeyboardInterrupt):
                raise
            self.log(f"  cycle failed: {type(e).__name__}: {e}")
            ok = False
        new = last_row(annual) if ok else None
        if ok and prev is not None and new is not None and new.get("timestamp") == prev.get("timestamp"):
            new = None                                   # the collector wrote nothing new
        keep, reason = decide(prev, new, self.heartbeat_min) if ok else (False, "collector failed")
        self.stats["last_reason"] = reason
        if ok:
            self.stats["consecutive_failures"] = 0
        else:
            self.stats["failed"] += 1
            self.stats["consecutive_failures"] += 1
        if keep:
            self.stats["kept"] += 1
            self.stats["last_kept_utc"] = new.get("timestamp")
            self.write_health(new)
            self.commit(reason, new)
        else:
            self.stats["dropped"] += 1 if ok else 0
            for p, b in saved.items():
                shutil.copy2(b, p)
        shutil.rmtree(bak, ignore_errors=True)
        self.log(f"  {'kept' if keep else 'dropped'}: {reason}")

    # ---- the once in a while job (overheat lamps). The cron entry of its own workflow gets dropped most of the time.
    def run_daily(self):
        if not self.daily:
            return
        now = self.clock()
        if self.last_daily and (now - self.last_daily) < timedelta(hours=self.daily_hours):
            return
        self.last_daily = now
        self.log(f"  daily job: {self.daily}")
        try:
            r = subprocess.run(self.daily, shell=True, cwd=self.repo, capture_output=True, text=True, timeout=600)   # command comes from the workflow file
            self.log(f"  daily job exit {r.returncode}: {(r.stdout + r.stderr).strip()[-200:]}")
        except Exception as e:
            self.log(f"  daily job failed: {type(e).__name__}")
            return
        if self.push and os.path.exists(os.path.join(self.repo, self.daily_file)):
            self.git("add", "--", self.daily_file)
            if self.git("diff", "--staged", "--quiet", check=False).returncode != 0:
                self.git("commit", "-q", "-m", f"Update {os.path.basename(self.daily_file)} - {now:%Y-%m-%d %H:%M} UTC")
                for attempt in range(4):
                    if self.git("pull", "--rebase", "--autostash", "-q", "origin", self.branch(), check=False).returncode == 0 \
                       and self.git("push", "-q", "origin", f"HEAD:{self.branch()}", check=False).returncode == 0:
                        return
                    self.git("rebase", "--abort", check=False)
                    time.sleep(2 * (attempt + 1))
                self.log("  daily job: push failed, the next cycle tries again")

    # ---- health and git
    def write_health(self, new):
        up = self.clock()
        h = dict(updated_utc=up.strftime("%Y-%m-%dT%H:%M:%SZ"), last_row_utc=new.get("timestamp"), last_reason=self.stats["last_reason"],
                 sampler_started_utc=self.started.strftime("%Y-%m-%dT%H:%M:%SZ"), cycles_this_run=self.stats["cycles"],
                 kept_this_run=self.stats["kept"], dropped_unchanged_this_run=self.stats["dropped"], failed_this_run=self.stats["failed"],
                 every_min=self.every, heartbeat_min=self.heartbeat_min,
                 uob_ok=all(num(new.get(k)) is not None for k in UOB_FIELDS[:2]), gold_cross_validated=new.get("gold_cross_validated"),
                 forex_cross_validated=new.get("forex_cross_validated"),
                 history_file=os.path.basename(self.history_path()),
                 history_mb=round(os.path.getsize(self.history_path()) / 1e6, 1) if os.path.exists(self.history_path()) else None)
        with open(os.path.join(self.repo, "data", "health.json"), "w", encoding="utf-8") as f:
            json.dump(h, f, indent=1)
            f.write("\n")

    def git(self, *args, check=True):
        return subprocess.run(["git", "-C", self.repo, *args], check=check, capture_output=True, text=True)

    def commit(self, reason, new):
        if not self.push:
            return
        files = ["data/health.json", "gold_prices.json"] + [os.path.relpath(p, self.repo) for p in self.csv_paths() + [self.history_path()] if os.path.exists(p)]
        self.git("add", "--", *files)
        if self.git("diff", "--staged", "--quiet", check=False).returncode == 0:
            return
        self.git("commit", "-q", "-m", f"Update gold prices - {new.get('timestamp', '')[:19].replace('T', ' ')} UTC ({reason})")
        for attempt in range(4):
            r = self.git("pull", "--rebase", "--autostash", "-q", "origin", self.branch(), check=False)
            if r.returncode != 0:
                self.git("rebase", "--abort", check=False)
                self.log(f"  pull failed: {r.stderr.strip()[:200]}")
                time.sleep(2 * (attempt + 1))
                continue
            p = self.git("push", "-q", "origin", f"HEAD:{self.branch()}", check=False)
            if p.returncode == 0:
                return
            self.log(f"  push failed (try {attempt + 1}): {p.stderr.strip()[:200]}")
            time.sleep(2 * (attempt + 1))
        raise RuntimeError("could not push after 4 tries")

    def branch(self):
        return os.environ.get("GITHUB_REF_NAME") or self.git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()

    # ---- the loop
    def sync(self):
        """Start from the branch head. A queued run is checked out at the commit that existed when it was queued, which is
        behind by the rows the previous run committed in its last minutes. Committing on top of that makes the CSV appends conflict."""
        if not self.push:
            return
        b = self.branch()
        f = self.git("fetch", "-q", "origin", b, check=False)
        if f.returncode != 0:
            self.log(f"  sync: fetch failed: {f.stderr.strip()[:200]}")
            return
        r = self.git("reset", "-q", "--hard", "FETCH_HEAD", check=False)
        self.log(f"  sync: at {self.git('rev-parse', '--short', 'HEAD', check=False).stdout.strip()} ({'ok' if r.returncode == 0 else 'reset failed'})")

    def run(self):
        self.sync()
        end = self.started + timedelta(minutes=self.minutes)
        while True:
            t0 = self.clock()
            self.log(f"[{t0.strftime('%H:%M:%S')}] cycle {self.stats['cycles'] + 1}")
            try:
                self.cycle()
            except RuntimeError as e:                    # a push that will not go through: stop, the watchdog restarts us
                self.log(f"stopping: {e}")
                return 1
            self.run_daily()
            if self.stats["consecutive_failures"] >= MAX_CONSECUTIVE_FAILURES:
                self.log(f"stopping: {MAX_CONSECUTIVE_FAILURES} failed cycles in a row")
                return 1
            now = self.clock()
            if self.handoff and not self.handed_off and now >= end - timedelta(minutes=5):
                self.handed_off = True
                self.log(f"handing over: {self.handoff}")
                subprocess.run(self.handoff, shell=True, check=False)     # the command comes from the workflow file, not from data
            if now + timedelta(minutes=self.every) >= end:
                if self.handoff and not self.handed_off:
                    self.handed_off = True
                    subprocess.run(self.handoff, shell=True, check=False)
                break
            wait = self.every * 60 - (self.clock() - t0).total_seconds()
            self.sleep(max(5, wait))
        self.log(f"done: {self.stats}")
        return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--minutes", type=float, default=330, help="how long this run lasts, GitHub allows 360 at most")
    ap.add_argument("--every", type=float, default=10, help="minutes between samples")
    ap.add_argument("--heartbeat", type=float, default=HEARTBEAT_MIN, help="keep a row at least this often, minutes")
    ap.add_argument("--handoff", help="shell command that starts the next run, called about 5 minutes before the end")
    ap.add_argument("--daily", help="shell command run at most every --daily-hours hours (overheat lamps), its file is committed if changed")
    ap.add_argument("--daily-hours", type=float, default=6)
    ap.add_argument("--no-push", action="store_true", help="test mode: keep and drop rows but do not commit or push")
    a = ap.parse_args(argv)
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    fgp = importlib.import_module("fetch_gold_prices")
    return Sampler(fgp.main, a.every, a.minutes, a.handoff, push=not a.no_push, repo=os.path.dirname(os.path.abspath(__file__)),
                   heartbeat_min=a.heartbeat, daily=a.daily, daily_hours=a.daily_hours).run()


if __name__ == "__main__":
    sys.exit(main())
