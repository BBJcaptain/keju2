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
            open(f"history_{self.clock.now:%Y}.json", "a").write("partial")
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
        with open(f"history_{self.clock.now:%Y}.json", "a") as h:
            h.write("x" * 50)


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
        open(os.path.join(self.repo, "history_2026.json"), "w").write("[]")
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
        s = self.sampler(script, minutes=75)
        rc = s.run()
        self.assertEqual(rc, 0)
        st = s.stats
        self.assertEqual(st["cycles"], 8)
        self.assertEqual((st["kept"], st["failed"]), (3, 1), st)
        # kept: the GSA change (08:20), the spot move (08:30), then the heartbeat at 09:10 (the 09:00 cycle failed)
        ts = [r["timestamp"][11:16] for r in self.rows()]
        self.assertEqual(ts, ["07:50", "08:20", "08:30", "09:10"], ts)
        # the failed cycle left no partial history behind, and the history file is committed with the kept rows only
        hist = open(os.path.join(self.repo, "history_2026.json")).read()
        self.assertEqual(hist.count("partial"), 0)
        self.assertEqual(hist.count("x" * 50), 3, "one history record per kept row")
        self.assertEqual(sh("git", "show", "origin/main:history_2026.json", cwd=self.repo), hist)
        h = json.load(open(os.path.join(self.repo, "data", "health.json")))
        self.assertEqual(h["kept_this_run"], 3); self.assertTrue(h["uob_ok"]); self.assertEqual(h["every_min"], 10)
        self.assertEqual(h["history_file"], "history_2026.json")
        remote = sh("git", "log", "--oneline", "origin/main", cwd=self.repo).splitlines()
        self.assertEqual(len(remote), 4, remote)                           # init plus three kept rows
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
        s = self.sampler([{"uob_gsa_sell": 170.0}, {"uob_gsa_sell": 171.0}], minutes=25)
        s.run()
        files = sh("git", "ls-tree", "-r", "--name-only", "origin/main", cwd=self.repo).split()
        self.assertIn("history_2026.json", files); self.assertIn("history_2027.json", files)
        self.assertIn("data/2027.csv", files)
        self.assertEqual(open(os.path.join(self.repo, "history_2026.json")).read().count("x" * 50), 1)
        self.assertEqual(open(os.path.join(self.repo, "history_2027.json")).read().count("x" * 50), 1)
        self.assertEqual(json.load(open(os.path.join(self.repo, "data", "health.json")))["history_file"], "history_2027.json")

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


if __name__ == "__main__":
    unittest.main()
