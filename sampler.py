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

history/<YYYY-MM>.jsonl is the raw collector record of every kept row, one JSON object per line, appended and never rewritten
(it replaced history_<year>.json, a 14 MB JSON array that was rewritten with every kept row). The first run after the change moves
the old file into the monthly files by itself.

data/compact-<YYYY>.csv carries only the columns the dashboard reads, one line per kept row, appended. It has exactly the rows of
data/<YYYY>.csv, so the dashboard's arithmetic does not change; it just downloads a fraction of the bytes.

Timing. Ticks sit on a fixed grid from the start of the run (no drift). The heartbeat allows 90 seconds of slack, so a cycle that
ends a few seconds early no longer pushes the heartbeat to the next tick (the cause of the 40 minute gaps). After a UOB change or a
spot move the grid tightens to 5 minutes for 30 minutes, because UOB reprices in bursts.

Standby. `--standby-minutes N` makes this process a second collector (a Raspberry Pi, say): it samples only when data/health.json
on the branch was written by someone else more than N minutes ago. See docs/FALLBACK.md.

Writes data/health.json with each kept row so a dashboard can say how alive the collector is.
Standard library only.
"""
import argparse
import csv
import glob
import importlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone, timedelta

SCHEMA_VERSION = "1.0"                  # the CSV columns, see data/schema.json and docs/DATA-DICTIONARY.md
HEARTBEAT_MIN = 30
HEARTBEAT_TOL_S = 90                    # a cycle that ends this early still counts as "30 minutes passed"
FAST_EVERY = 5                          # minutes between samples around a change
FAST_WINDOW = 30                        # minutes the tighter grid lasts after a change
COMPACT_COLS = ["timestamp", "uob_100g_buy", "uob_100g_sell", "uob_1kg_buy", "uob_1kg_sell", "gold_spot_usd_avg", "gold_spot_cnbc",
                "gold_spot_goldprice_org", "gold_cross_validated", "usdsgd_avg", "forex_cross_validated", "spot_sgd_per_gram",
                "spot_sgd_per_kg", "uob_1kg_premium_pct", "uob_spread_sgd", "uob_spread_pct", "spot_stale", "uob_gsa_sell",
                "uob_gsa_buy", "vix", "dxy"]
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


def decide(prev, new, heartbeat_min=HEARTBEAT_MIN, tol_s=HEARTBEAT_TOL_S):
    """Return (keep, reason). `prev` is the last kept row (or None), `new` the row the cycle just appended."""
    if new is None:
        return False, "no new row"
    if prev is None:
        return True, "first row"
    pt, nt = parse_ts(prev.get("timestamp")), parse_ts(new.get("timestamp"))
    due = pt is None or nt is None or (nt - pt) >= timedelta(minutes=heartbeat_min) - timedelta(seconds=tol_s)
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
                 heartbeat_min=HEARTBEAT_MIN, daily=None, daily_file="data/overheat.json,data/quality.json", daily_hours=6,
                 fast_every=FAST_EVERY, fast_window=FAST_WINDOW, standby_min=0, writer=None):
        self.fetch, self.every, self.minutes, self.handoff, self.push = fetch, every_min, minutes, handoff, push
        self.repo, self.log, self.sleep, self.clock, self.heartbeat_min = repo, log, sleep, clock, heartbeat_min
        self.started = clock()
        self.stats = dict(cycles=0, kept=0, dropped=0, failed=0, last_reason="", last_kept_utc=None, consecutive_failures=0)
        self.handed_off = False
        self.daily, self.daily_file, self.daily_hours, self.last_daily = daily, daily_file, daily_hours, None
        self.fast_every, self.fast_window, self.fast_until = fast_every, fast_window, None
        self.standby_min = standby_min
        self.writer = writer or os.environ.get("KEJU_WRITER") or (f"actions-{os.environ['GITHUB_RUN_ID']}" if os.environ.get("GITHUB_RUN_ID") else socket.gethostname())

    # ---- paths
    def csv_paths(self):
        n = self.clock()
        return [os.path.join(self.repo, "data", n.strftime("%Y-%m") + ".csv"), os.path.join(self.repo, "data", n.strftime("%Y") + ".csv")]

    def history_path(self):
        return os.path.join(self.repo, "history", self.clock().strftime("%Y-%m") + ".jsonl")

    def compact_path(self):
        return os.path.join(self.repo, "data", f"compact-{self.clock().strftime('%Y')}.csv")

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
            self.append_compact(new)
            if reason in ("UOB price changed", "spot moved") and self.fast_every:
                self.fast_until = self.clock() + timedelta(minutes=self.fast_window)
            self.write_health(new)
            self.commit(reason, new)
        else:
            self.stats["dropped"] += 1 if ok else 0
            for p, b in saved.items():
                shutil.copy2(b, p)
        shutil.rmtree(bak, ignore_errors=True)
        self.log(f"  {'kept' if keep else 'dropped'}: {reason}")

    # ---- the once in a while job (overheat lamps, data quality). The cron entry of its own workflow gets dropped most of the time.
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
        files = [f.strip() for f in self.daily_file.split(",") if f.strip() and os.path.exists(os.path.join(self.repo, f.strip()))]
        if self.push and files:
            self.git("add", "--", *files)
            if self.git("diff", "--staged", "--quiet", check=False).returncode != 0:
                self.git("commit", "-q", "-m", f"Update {', '.join(os.path.basename(f) for f in files)} - {now:%Y-%m-%d %H:%M} UTC")
                if not self.push_with_retry(4):
                    self.log("  daily job: push failed, the next cycle tries again")

    # ---- compact dashboard file: the columns the dashboard reads, one line per kept row, same rows as data/<year>.csv
    def ensure_compact(self):
        annual, compact = self.csv_paths()[1], self.compact_path()
        if not os.path.exists(annual):
            return
        with open(annual, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        have = -1
        if os.path.exists(compact):
            with open(compact, encoding="utf-8") as f:
                have = sum(1 for _ in f) - 1
        if have == len(rows):
            return
        tmp = compact + ".tmp"
        with open(tmp, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(COMPACT_COLS)
            for r in rows:
                w.writerow([r.get(c, "") or "" for c in COMPACT_COLS])
        os.replace(tmp, compact)
        self.log(f"  compact file built: {len(rows)} rows ({os.path.getsize(compact) / 1e6:.1f} MB against {os.path.getsize(annual) / 1e6:.1f} MB)")
        if self.push:
            self.git("add", "--", os.path.relpath(compact, self.repo))
            if self.git("diff", "--staged", "--quiet", check=False).returncode != 0:
                self.git("commit", "-q", "-m", f"Build {os.path.basename(compact)} ({len(rows)} rows)")
                self.push_with_retry(4)

    def append_compact(self, new):
        compact = self.compact_path()
        fresh = not os.path.exists(compact)
        with open(compact, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if fresh:
                w.writerow(COMPACT_COLS)
            w.writerow([new.get(c, "") or "" for c in COMPACT_COLS])

    # ---- history_<year>.json (one 14 MB array rewritten per kept row) becomes history/<YYYY-MM>.jsonl (append only)
    def migrate_history(self):
        for old in sorted(glob.glob(os.path.join(self.repo, "history_[0-9][0-9][0-9][0-9].json"))):
            year = os.path.basename(old)[8:12]
            try:
                with open(old, encoding="utf-8") as f:
                    recs = json.load(f)
                assert isinstance(recs, list)
            except Exception as e:
                self.log(f"  history migration skipped for {os.path.basename(old)}: {type(e).__name__}")
                continue
            by_month, last = {}, f"{year}-01"
            for r in recs:
                m = str((r or {}).get("last_updated", ""))[:7]
                last = m if len(m) == 7 and m[:4] == year else last
                by_month.setdefault(last, []).append(r)
            os.makedirs(os.path.join(self.repo, "history"), exist_ok=True)
            total = 0
            for m, items in sorted(by_month.items()):
                path = os.path.join(self.repo, "history", m + ".jsonl")
                existing = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
                body = "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in items)
                with open(path, "w", encoding="utf-8") as f:
                    f.write(body + existing)
                total += len(items)
            if total != len(recs):
                self.log("  history migration: record count mismatch, old file kept")
                continue
            if self.push:
                self.git("add", "--", "history")
                self.git("rm", "-q", "--", os.path.basename(old), check=False)
            if os.path.exists(old):
                os.remove(old)
            if self.push and self.git("diff", "--staged", "--quiet", check=False).returncode != 0:
                self.git("commit", "-q", "-m", f"Move {os.path.basename(old)} into history/<month>.jsonl ({total} records, append only from now on)")
                self.push_with_retry(4)
            self.log(f"  history migrated: {total} records from {os.path.basename(old)} into {len(by_month)} monthly files")

    # ---- health and git
    def write_health(self, new):
        up = self.clock()
        hp = self.history_path()
        h = dict(schema_version=SCHEMA_VERSION, updated_utc=up.strftime("%Y-%m-%dT%H:%M:%SZ"), writer=self.writer, last_row_utc=new.get("timestamp"),
                 last_reason=self.stats["last_reason"], sampler_started_utc=self.started.strftime("%Y-%m-%dT%H:%M:%SZ"),
                 cycles_this_run=self.stats["cycles"], kept_this_run=self.stats["kept"], dropped_unchanged_this_run=self.stats["dropped"],
                 failed_this_run=self.stats["failed"], every_min=self.every, heartbeat_min=self.heartbeat_min,
                 fast_mode=bool(self.fast_until and up < self.fast_until),
                 uob_ok=all(num(new.get(k)) is not None for k in UOB_FIELDS[:2]), gold_cross_validated=new.get("gold_cross_validated"),
                 forex_cross_validated=new.get("forex_cross_validated"),
                 vix_ok=num(new.get("vix")) is not None, dxy_ok=num(new.get("dxy")) is not None,
                 history_file=os.path.relpath(hp, self.repo),
                 history_mb=round(os.path.getsize(hp) / 1e6, 1) if os.path.exists(hp) else None)
        with open(os.path.join(self.repo, "data", "health.json"), "w", encoding="utf-8") as f:
            json.dump(h, f, indent=1)
            f.write("\n")

    def git(self, *args, check=True):
        return subprocess.run(["git", "-C", self.repo, *args], check=check, capture_output=True, text=True)

    def push_with_retry(self, tries):
        """Rebase over whatever else was pushed meanwhile, then push. Never force pushes."""
        for attempt in range(tries):
            r = self.git("pull", "--rebase", "--autostash", "-q", "origin", self.branch(), check=False)
            if r.returncode != 0:
                self.git("rebase", "--abort", check=False)
                self.log(f"  pull failed: {r.stderr.strip()[:200]}")
                time.sleep(2 * (attempt + 1))
                continue
            p = self.git("push", "-q", "origin", f"HEAD:{self.branch()}", check=False)
            if p.returncode == 0:
                return True
            self.log(f"  push failed (try {attempt + 1}): {p.stderr.strip()[:200]}")
            time.sleep(2 * (attempt + 1))
        return False

    def commit(self, reason, new):
        if not self.push:
            return
        files = ["data/health.json", "gold_prices.json"] + [os.path.relpath(p, self.repo) for p in self.csv_paths() + [self.history_path(), self.compact_path()] if os.path.exists(p)]
        self.git("add", "--", *files)
        if self.git("diff", "--staged", "--quiet", check=False).returncode == 0:
            return
        self.git("commit", "-q", "-m", f"Update gold prices - {new.get('timestamp', '')[:19].replace('T', ' ')} UTC ({reason})")
        if not self.push_with_retry(4):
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

    def primary_alive(self):
        """Standby mode: True when somebody else wrote data/health.json less than standby_min minutes ago."""
        try:
            with open(os.path.join(self.repo, "data", "health.json"), encoding="utf-8") as f:
                h = json.load(f)
            up = datetime.strptime(h["updated_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except Exception:
            return False
        return h.get("writer") != self.writer and (self.clock() - up) < timedelta(minutes=self.standby_min)

    def run(self):
        self.sync()
        self.migrate_history()
        self.ensure_compact()
        end = self.started + timedelta(minutes=self.minutes)
        tick = self.started                                  # fixed grid: the next tick is the previous tick plus a step, not now plus a step
        while True:
            t0 = self.clock()
            self.log(f"[{t0.strftime('%H:%M:%S')}] cycle {self.stats['cycles'] + 1}")
            try:
                if self.standby_min:
                    self.sync()
                if self.standby_min and self.primary_alive():
                    self.log("  standby: the primary collector is alive, nothing to do")
                else:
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
            step = self.fast_every if (self.fast_every and self.fast_until and now < self.fast_until) else self.every
            tick += timedelta(minutes=step)
            if tick <= now:                              # the cycle overran its slot: do not try to catch up, restart the grid
                tick = now + timedelta(seconds=5)
            if tick >= end:
                if self.handoff and not self.handed_off:
                    self.handed_off = True
                    subprocess.run(self.handoff, shell=True, check=False)
                break
            self.sleep(max(5, (tick - self.clock()).total_seconds()))
        self.log(f"done: {self.stats}")
        return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--minutes", type=float, default=330, help="how long this run lasts, GitHub allows 360 at most")
    ap.add_argument("--every", type=float, default=10, help="minutes between samples")
    ap.add_argument("--heartbeat", type=float, default=HEARTBEAT_MIN, help="keep a row at least this often, minutes")
    ap.add_argument("--handoff", help="shell command that starts the next run, called about 5 minutes before the end")
    ap.add_argument("--daily", help="shell command run at most every --daily-hours hours (overheat lamps, data quality), its files are committed if changed")
    ap.add_argument("--daily-files", default="data/overheat.json,data/quality.json", help="comma separated files the daily command writes")
    ap.add_argument("--fast-every", type=float, default=FAST_EVERY, help="minutes between samples for --fast-window minutes after a UOB change or a spot move, 0 turns it off")
    ap.add_argument("--fast-window", type=float, default=FAST_WINDOW)
    ap.add_argument("--standby-minutes", type=float, default=0, help="second collector: sample only when the primary has not written data/health.json for this many minutes")
    ap.add_argument("--writer", help="name written to data/health.json, default the Actions run id or the host name")
    ap.add_argument("--daily-hours", type=float, default=6)
    ap.add_argument("--no-push", action="store_true", help="test mode: keep and drop rows but do not commit or push")
    a = ap.parse_args(argv)
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    fgp = importlib.import_module("fetch_gold_prices")
    return Sampler(fgp.main, a.every, a.minutes, a.handoff, push=not a.no_push, repo=os.path.dirname(os.path.abspath(__file__)),
                   heartbeat_min=a.heartbeat, daily=a.daily, daily_file=a.daily_files, daily_hours=a.daily_hours,
                   fast_every=a.fast_every, fast_window=a.fast_window, standby_min=a.standby_minutes, writer=a.writer).run()


if __name__ == "__main__":
    sys.exit(main())
