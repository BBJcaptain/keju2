"""Tests for sampler.py: keep or drop rule, rollback of dropped rows, git commit and rebase, health.json, handoff.
Runs offline against a local bare git repository. python3 -m unittest discover -s tests
"""
import csv, json, os, subprocess, sys, tempfile, unittest
from datetime import datetime, timedelta, timezone
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import sampler as S

HDR = ["timestamp", "uob_100g_buy", "uob_100g_sell", "uob_1kg_buy", "uob_1kg_sell", "gold_spot_usd_avg", "uob_gsa_sell", "uob_gsa_buy",
       "gold_cross_validated", "forex_cross_validated"]
T0 = datetime(2026, 12, 10, 8, 0, tzinfo=timezone.utc)


def sh(*a, cwd=None):
    return subprocess.run(a, cwd=cwd, check=True, capture_output=True, text=True).stdout


class Fake:
    """A stand in collector. `script` is a list of dicts or exceptions, one per cycle."""
    def __init__(self, repo, clock, script):
        self.repo, self.clock, self.script, self.i = repo, clock, script, 0

    def __call__(self):
        step = self.script[self.i]; self.i += 1
        if isinstance(step, BaseException):
            os.makedirs("history", exist_ok=True)
            open(f"history/{self.clock.now:%Y-%m}.jsonl", "a").write("partial")
            raise step
        row = dict(timestamp=self.clock.now.isoformat(), uob_100g_buy=1, uob_100g_sell=2, uob_1kg_buy=3, uob_1kg_sell=4, gold_spot_usd_avg=3800.0,
                   uob_gsa_sell=158.0, uob_gsa_buy=155.0, gold_cross_validated="True", forex_cross_validated="True")
        row.update(step)
        for p in (f"data/{self.clock.now:%Y-%m}.csv", f"data/{self.clock.now:%Y}.csv"):
            new_file = not os.path.exists(p)
            with open(p, "a", newline="") as f:
                w = csv.DictWriter(f, HDR)
                if new_file:
                    w.writeheader()
                w.writerow(row)
        open("gold_prices.json", "w").write(json.dumps(row))
        os.makedirs("history", exist_ok=True)
        with open(f"history/{self.clock.now:%Y-%m}.jsonl", "a") as h:
            h.write("x" * 50 + "\n")


class Clock:
    def __init__(self): self.now = T0
    def __call__(self): return self.now
    def sleep(self, s): self.now += timedelta(seconds=s)


class SamplerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        sh("git", "init", "-q", "--bare", "-b", "main", os.path.join(t, "remote.git"))
        self.repo = os.path.join(t, "work")
        sh("git", "clone", "-q", os.path.join(t, "remote.git"), self.repo)
        for k, v in (("user.email", "t@t"), ("user.name", "t")):
            sh("git", "config", k, v, cwd=self.repo)
        os.makedirs(os.path.join(self.repo, "data"))
        base = dict(timestamp=(T0 - timedelta(minutes=10)).isoformat(), uob_100g_buy=1, uob_100g_sell=2, uob_1kg_buy=3, uob_1kg_sell=4,
                    gold_spot_usd_avg=3800.0, uob_gsa_sell=158.0, uob_gsa_buy=155.0, gold_cross_validated="True", forex_cross_validated="True")
        for p in ("data/2026-12.csv", "data/2026.csv"):
            with open(os.path.join(self.repo, p), "w", newline="") as f:
                w = csv.DictWriter(f, HDR); w.writeheader(); w.writerow(base)
        os.makedirs(os.path.join(self.repo, "history"))
        open(os.path.join(self.repo, "history", "2026-12.jsonl"), "w").write("")
        self.start_clock = T0
        open(os.path.join(self.repo, "gold_prices.json"), "w").write("{}")
        sh("git", "add", "-A", cwd=self.repo); sh("git", "commit", "-q", "-m", "init", cwd=self.repo); sh("git", "push", "-q", "origin", "HEAD:main", cwd=self.repo)
        self.clock = Clock(); self.log = []
        self.cwd = os.getcwd()

    def tearDown(self):
        os.chdir(self.cwd); self.tmp.cleanup()

    def sampler(self, script, minutes=60, **kw):
        f = Fake(self.repo, self.clock, script)
        os.environ["GITHUB_REF_NAME"] = "main"
        s = S.Sampler(f, 10, minutes, repo=self.repo, log=self.log.append, sleep=self.clock.sleep, clock=self.clock, **kw)
        s.clock = self.clock
        return s

    def rows(self):
        return list(csv.DictReader(open(os.path.join(self.repo, "data", "2026.csv"))))

    def test_decide_rules(self):
        p = dict(timestamp="2026-12-10T08:00:00+00:00", uob_gsa_sell="158", uob_gsa_buy="155", uob_1kg_sell="4", uob_1kg_buy="3", gold_spot_usd_avg="3800")
        n = dict(p, timestamp="2026-12-10T08:10:00+00:00")
        self.assertEqual(S.decide(p, n), (False, "unchanged"))
        self.assertEqual(S.decide(p, dict(n, uob_gsa_sell="158.5"))[1], "UOB price changed")
        self.assertEqual(S.decide(p, dict(n, gold_spot_usd_avg="3802"))[1], "spot moved")
        self.assertEqual(S.decide(p, dict(n, gold_spot_usd_avg="3801"))[0], False)
        self.assertEqual(S.decide(p, dict(n, timestamp="2026-12-10T08:30:00+00:00"))[1], "heartbeat")
        self.assertEqual(S.decide(p, dict(n, uob_gsa_sell="No Data", uob_gsa_buy="No Data")), (False, "UOB failed, dropped"))
        self.assertEqual(S.decide(p, dict(n, timestamp="2026-12-10T08:30:00+00:00", uob_gsa_sell="No Data", uob_gsa_buy="No Data"))[1], "heartbeat, UOB failed")
        self.assertEqual(S.decide(None, n)[1], "first row"); self.assertEqual(S.decide(p, None)[0], False)

    def test_full_run_keeps_drops_and_commits(self):
        script = [{}, {}, {"uob_gsa_sell": 158.5}, {"gold_spot_usd_avg": 3803.0, "uob_gsa_sell": 158.5},
                  {"uob_gsa_sell": "No Data", "uob_gsa_buy": "No Data"}, {"gold_spot_usd_avg": 3803.0, "uob_gsa_sell": 158.5}, RuntimeError("boom"), {"gold_spot_usd_avg": 3803.0, "uob_gsa_sell": 158.5}]
        s = self.sampler(script, minutes=75, fast_every=0)
        rc = s.run()
        self.assertEqual(rc, 0)
        st = s.stats
        self.assertEqual(st["cycles"], 8)
        self.assertEqual((st["kept"], st["failed"]), (3, 1), st)
        # kept: the GSA change (08:20), the spot move (08:30), then the heartbeat at 09:10 (the 09:00 cycle failed)
        ts = [r["timestamp"][11:16] for r in self.rows()]
        self.assertEqual(ts, ["07:50", "08:20", "08:30", "09:10"], ts)
        # the failed cycle left no partial history behind, and the history file is committed with the kept rows only
        hist = open(os.path.join(self.repo, "history", "2026-12.jsonl")).read()
        self.assertEqual(hist.count("partial"), 0)
        self.assertEqual(hist.count("x" * 50), 3, "one history record per kept row")
        self.assertEqual(sh("git", "show", "origin/main:history/2026-12.jsonl", cwd=self.repo), hist)
        h = json.load(open(os.path.join(self.repo, "data", "health.json")))
        self.assertEqual(h["kept_this_run"], 3); self.assertTrue(h["uob_ok"]); self.assertEqual(h["every_min"], 10)
        self.assertEqual(h["history_file"], "history/2026-12.jsonl")
        self.assertEqual(h["schema_version"], S.SCHEMA_VERSION); self.assertTrue(h["writer"])
        remote = sh("git", "log", "--oneline", "origin/main", cwd=self.repo).splitlines()
        self.assertEqual(len(remote), 5, remote)                           # init, the compact file built at the start, three kept rows
        self.assertEqual(sh("git", "status", "--porcelain", cwd=self.repo).strip().replace("?? ", ""), "", "working tree should be clean")

    def test_rebases_over_a_concurrent_commit(self):
        other = os.path.join(self.tmp.name, "other")
        sh("git", "clone", "-q", os.path.join(self.tmp.name, "remote.git"), other)
        for k, v in (("user.email", "o@o"), ("user.name", "o")):
            sh("git", "config", k, v, cwd=other)
        open(os.path.join(other, "data", "overheat.json"), "w").write("{}")
        sh("git", "add", "-A", cwd=other); sh("git", "commit", "-q", "-m", "overheat", cwd=other); sh("git", "push", "-q", "origin", "HEAD:main", cwd=other)
        s = self.sampler([{"uob_gsa_sell": 160.0}])
        s.minutes = 5
        s.run()
        self.assertEqual(s.stats["kept"], 1)
        files = sh("git", "ls-tree", "-r", "--name-only", "origin/main", cwd=self.repo).split()
        self.assertIn("data/overheat.json", files); self.assertIn("data/health.json", files)

    def test_a_stale_checkout_starts_from_the_branch_head(self):
        """The queued run is checked out behind the branch: the previous run committed rows meanwhile."""
        other = os.path.join(self.tmp.name, "prev_run")
        sh("git", "clone", "-q", os.path.join(self.tmp.name, "remote.git"), other)
        for k, v in (("user.email", "o@o"), ("user.name", "o")):
            sh("git", "config", k, v, cwd=other)
        for p in ("data/2026-12.csv", "data/2026.csv"):
            with open(os.path.join(other, p), "a", newline="") as f:
                csv.DictWriter(f, HDR).writerow(dict(timestamp="2026-12-10T07:55:00+00:00", uob_gsa_sell=157.0, uob_gsa_buy=154.0, gold_spot_usd_avg=3790.0))
        sh("git", "commit", "-qam", "previous run row", cwd=other); sh("git", "push", "-q", "origin", "HEAD:main", cwd=other)
        s = self.sampler([{"uob_gsa_sell": 166.0}], minutes=5)
        s.run()
        self.assertEqual(s.stats["kept"], 1)
        ts = [r["timestamp"][11:16] for r in self.rows()]
        self.assertEqual(ts, ["07:50", "07:55", "08:00"], ts)
        self.assertEqual(sh("git", "rev-parse", "HEAD", cwd=self.repo), sh("git", "rev-parse", "origin/main", cwd=self.repo))

    def test_handoff_called_once_near_the_end(self):
        flag = os.path.join(self.tmp.name, "handoff.log")
        s = self.sampler([{}] * 8, minutes=40, handoff=f"echo ran >> {flag}", push=False)
        s.run()
        self.assertEqual(open(flag).read().count("ran"), 1)

    def test_new_year_starts_a_new_history_file(self):
        self.clock.now = datetime(2026, 12, 31, 23, 50, tzinfo=timezone.utc)
        s = self.sampler([{"uob_gsa_sell": 170.0}, {"uob_gsa_sell": 171.0}], minutes=25, fast_every=0)
        s.run()
        files = sh("git", "ls-tree", "-r", "--name-only", "origin/main", cwd=self.repo).split()
        self.assertIn("history/2026-12.jsonl", files); self.assertIn("history/2027-01.jsonl", files)
        self.assertIn("data/2027.csv", files); self.assertIn("data/compact-2027.csv", files)
        self.assertEqual(open(os.path.join(self.repo, "history", "2026-12.jsonl")).read().count("x" * 50), 1)
        self.assertEqual(open(os.path.join(self.repo, "history", "2027-01.jsonl")).read().count("x" * 50), 1)
        self.assertEqual(json.load(open(os.path.join(self.repo, "data", "health.json")))["history_file"], "history/2027-01.jsonl")

    def test_daily_job_runs_every_six_hours_and_commits_its_file(self):
        cmd = "python3 -c \"import time;open('data/overheat.json','w').write('{\\\"t\\\": %s}' % time.time())\""
        s = self.sampler([{}] * 5, minutes=45, daily=cmd)
        s.run()
        self.assertEqual(sum("daily job:" in l and "exit" not in l for l in self.log), 1, "once in 45 minutes")
        files = sh("git", "ls-tree", "-r", "--name-only", "origin/main", cwd=self.repo).split()
        self.assertIn("data/overheat.json", files)
        n = len(sh("git", "log", "--oneline", "origin/main", "--", "data/overheat.json", cwd=self.repo).splitlines())
        self.assertEqual(n, 1)

    def test_daily_job_failure_does_not_stop_the_loop(self):
        s = self.sampler([{"uob_gsa_sell": 162.0}] * 2, minutes=15, daily="exit 3")
        s.run()
        self.assertEqual(s.stats["kept"], 1)

    def test_stops_after_repeated_failures(self):
        s = self.sampler([RuntimeError("x")] * 8, minutes=300, push=False)
        self.assertEqual(s.run(), 1)
        self.assertEqual(s.stats["failed"], S.MAX_CONSECUTIVE_FAILURES)

    def test_system_exit_inside_the_collector_does_not_kill_the_loop(self):
        s = self.sampler([SystemExit(1), {"uob_gsa_sell": 161.0}], minutes=15, push=False)
        s.run()
        self.assertEqual((s.stats["failed"], s.stats["kept"]), (1, 1))

    # ---- 12 Dec 2026 hardening
    def test_heartbeat_has_slack_so_a_slightly_early_cycle_still_counts(self):
        p = dict(timestamp="2026-12-10T08:00:00+00:00", uob_gsa_sell="158", uob_gsa_buy="155", uob_1kg_sell="4", uob_1kg_buy="3", gold_spot_usd_avg="3800")
        self.assertEqual(S.decide(p, dict(p, timestamp="2026-12-10T08:28:45+00:00"))[1], "heartbeat")        # 28m45s: inside the 90 s slack
        self.assertEqual(S.decide(p, dict(p, timestamp="2026-12-10T08:28:00+00:00")), (False, "unchanged"))   # 28m00s: not yet

    def test_ticks_stay_on_a_fixed_grid_even_when_cycles_take_time(self):
        class Slow(Fake):
            def __call__(inner):
                self.clock.now += timedelta(seconds=47)          # a collector that needs 47 seconds
                Fake.__call__(inner)
        f = Slow(self.repo, self.clock, [{}] * 6)
        os.environ["GITHUB_REF_NAME"] = "main"
        s = S.Sampler(f, 10, 50, repo=self.repo, log=self.log.append, sleep=self.clock.sleep, clock=self.clock, push=False)
        starts = []
        orig = s.cycle
        s.cycle = lambda: (starts.append(self.clock.now), orig())
        s.run()
        gaps = {round((b - a).total_seconds() / 60, 2) for a, b in zip(starts, starts[1:])}
        self.assertEqual(gaps, {10.0}, gaps)

    def test_a_change_tightens_the_grid_to_five_minutes_then_relaxes(self):
        s = self.sampler([{}, {"uob_gsa_sell": 170.0}] + [{"uob_gsa_sell": 170.0}] * 12, minutes=100, push=False)
        starts = []
        orig = s.cycle
        s.cycle = lambda: (starts.append(self.clock.now), orig())
        s.run()
        gaps = [int((b - a).total_seconds() / 60) for a, b in zip(starts, starts[1:])]
        self.assertEqual(gaps[:1], [10])
        self.assertEqual(gaps[1:7], [5] * 6, gaps)               # 30 minutes of 5 minute samples after the change
        self.assertEqual(gaps[7], 10, gaps)

    def test_fast_mode_can_be_switched_off(self):
        s = self.sampler([{}, {"uob_gsa_sell": 170.0}] + [{"uob_gsa_sell": 170.0}] * 4, minutes=60, push=False, fast_every=0)
        starts = []
        orig = s.cycle
        s.cycle = lambda: (starts.append(self.clock.now), orig())
        s.run()
        self.assertEqual({int((b - a).total_seconds() / 60) for a, b in zip(starts, starts[1:])}, {10})

    def test_old_history_file_moves_into_monthly_files_once(self):
        recs = [{"last_updated": "2026-11-30T23:59:00+00:00", "n": 1}, {"last_updated": "2026-12-01T00:01:00+00:00", "n": 2},
                {"last_updated": "2026-12-02T00:01:00+00:00", "n": 3}]
        open(os.path.join(self.repo, "history_2026.json"), "w").write(json.dumps(recs, indent=2))
        sh("git", "add", "-A", cwd=self.repo); sh("git", "commit", "-qm", "old history", cwd=self.repo); sh("git", "push", "-q", "origin", "HEAD:main", cwd=self.repo)
        s = self.sampler([{"uob_gsa_sell": 175.0}], minutes=5)
        s.run()
        files = sh("git", "ls-tree", "-r", "--name-only", "origin/main", cwd=self.repo).split()
        self.assertNotIn("history_2026.json", files)
        nov = [json.loads(l) for l in open(os.path.join(self.repo, "history", "2026-11.jsonl"))]
        dec = open(os.path.join(self.repo, "history", "2026-12.jsonl")).read().splitlines()
        self.assertEqual([r["n"] for r in nov], [1])
        self.assertEqual([json.loads(l)["n"] for l in dec if l.startswith("{")], [2, 3])
        self.assertEqual(sum(1 for l in dec if l.startswith("{")) + len(nov), 3, "no record lost")
        self.assertTrue(any("history migrated: 3 records" in l for l in self.log))

    def test_compact_file_has_the_same_rows_as_the_annual_csv_and_only_dashboard_columns(self):
        s = self.sampler([{"uob_gsa_sell": 181.0}, {"uob_gsa_sell": 182.0}], minutes=25)
        s.run()
        compact = list(csv.reader(open(os.path.join(self.repo, "data", "compact-2026.csv"))))
        self.assertEqual(compact[0], S.COMPACT_COLS)
        self.assertEqual(len(compact) - 1, len(self.rows()))
        ts = [r[0] for r in compact[1:]]
        self.assertEqual(ts, [r["timestamp"] for r in self.rows()])
        self.assertEqual(compact[-1][S.COMPACT_COLS.index("uob_gsa_sell")], "182.0")

    def test_compact_file_is_rebuilt_when_it_does_not_match(self):
        s = self.sampler([{}], minutes=5, push=False)
        os.makedirs(os.path.join(self.repo, "data"), exist_ok=True)
        open(os.path.join(self.repo, "data", "compact-2026.csv"), "w").write("timestamp\n2026-01-01\n2026-01-02\n2026-01-03\n")
        s.ensure_compact()
        self.assertEqual(len(list(csv.reader(open(os.path.join(self.repo, "data", "compact-2026.csv"))))) - 1, len(self.rows()))

    def test_standby_stays_quiet_while_the_primary_is_alive_and_takes_over_when_it_is_not(self):
        hp = os.path.join(self.repo, "data", "health.json")
        def write(minutes_ago, writer):
            json.dump({"updated_utc": (self.clock.now - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ"), "writer": writer}, open(hp, "w"))
            sh("git", "add", "-A", cwd=self.repo); sh("git", "commit", "-qm", "health", cwd=self.repo); sh("git", "push", "-q", "origin", "HEAD:main", cwd=self.repo)
        write(20, "actions-1")
        s = self.sampler([{"uob_gsa_sell": 190.0}], minutes=5, standby_min=60, writer="pi")
        s.run()
        self.assertEqual(s.stats["cycles"], 0, "primary wrote 20 minutes ago: standby must not sample")
        write(90, "actions-1")
        s = self.sampler([{"uob_gsa_sell": 191.0}], minutes=5, standby_min=60, writer="pi")
        s.run()
        self.assertEqual((s.stats["cycles"], s.stats["kept"]), (1, 1))
        self.assertEqual(json.load(open(hp))["writer"], "pi")
        s = self.sampler([{"uob_gsa_sell": 192.0}], minutes=5, standby_min=60, writer="pi")
        s.run()
        self.assertEqual(s.stats["cycles"], 1, "a fresh health write by the standby itself is not a reason to stay quiet")


if __name__ == "__main__":
    unittest.main()
