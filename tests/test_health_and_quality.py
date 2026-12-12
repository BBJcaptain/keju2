"""health_watch.py and quality.py. python3 -m unittest discover -s tests"""
import json, os, sys, tempfile, unittest
from datetime import datetime, timedelta, timezone
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import health_watch as H
import quality as Q

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)


def health(minutes_ago):
    return {"updated_utc": (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ"), "last_reason": "heartbeat"}


class HealthWatch(unittest.TestCase):
    def test_fresh_is_ok(self):
        self.assertEqual(H.decide(health(25), NOW)[0], "ok")
        self.assertEqual(H.decide(health(89), NOW)[0], "ok")

    def test_stale_pushes_once_then_stays_quiet_then_repeats_every_six_hours(self):
        self.assertEqual(H.decide(health(95), NOW)[0], "stale")             # first check after the limit
        self.assertEqual(H.decide(health(125), NOW)[0], "stale_quiet")
        self.assertEqual(H.decide(health(300), NOW)[0], "stale_quiet")
        self.assertEqual(H.decide(health(90 + 360 + 5), NOW)[0], "stale")   # six hours later, once more

    def test_unreadable_health_file_pushes(self):
        self.assertEqual(H.decide({}, NOW)[0], "unreadable")
        self.assertEqual(H.decide({"updated_utc": "yesterday"}, NOW)[0], "unreadable")

    def test_message_has_no_prices(self):
        msg = H.decide(dict(health(200), uob_ok=True, last_row_utc="x"), NOW)[1]
        self.assertIn("silent for", msg); self.assertNotIn("SGD", msg)


class Quality(unittest.TestCase):
    def rows(self):
        def r(i, vix, spx=""):
            return {"timestamp": f"2026-12-01T00:{i:02d}:00+00:00", "vix": vix, "spx": spx, "uob_1kg_sell": "100"}
        return [r(0, "", ""), r(1, "", ""), r(2, "15"), r(3, ""), r(4, "No Data"), r(5, "16")], ["timestamp", "vix", "spx", "uob_1kg_sell"]

    def test_structural_and_real_gaps_are_told_apart(self):
        rows, hdr = self.rows()
        out = Q.analyse(rows, hdr)
        self.assertEqual(out["vix"]["empty_before_first"], 2)             # the column did not exist yet
        self.assertEqual(out["vix"]["empty_after_first"], 2)              # a real gap, 'No Data' counts as empty
        self.assertEqual(out["vix"]["first_value_utc"], "2026-12-01T00:02:00Z")
        self.assertEqual(out["vix"]["gaps"], [{"from_utc": "2026-12-01T00:03:00Z", "to_utc": "2026-12-01T00:04:00Z", "rows": 2}])
        self.assertIsNone(out["spx"]["first_value_utc"]); self.assertEqual(out["spx"]["empty_before_first"], 6)
        self.assertEqual(out["uob_1kg_sell"]["empty_after_first"], 0)

    def test_a_gap_that_runs_to_the_last_row_is_reported(self):
        rows = [{"timestamp": f"2026-12-01T00:0{i}:00+00:00", "vix": v} for i, v in enumerate(["1", "", ""])]
        self.assertEqual(Q.analyse(rows, ["timestamp", "vix"])["vix"]["gaps"][0]["rows"], 2)

    def test_file_is_rewritten_only_when_facts_change(self):
        rows, hdr = self.rows()
        with tempfile.TemporaryDirectory() as d:
            src, dst = os.path.join(d, "2026.csv"), os.path.join(d, "quality.json")
            def write(rs):
                import csv
                with open(src, "w", newline="") as f:
                    w = csv.DictWriter(f, hdr); w.writeheader(); w.writerows(rs)
            write(rows); Q.main([src, dst])
            first = open(dst).read()
            Q.main([src, dst])
            self.assertEqual(open(dst).read(), first, "unchanged data: no rewrite, no commit")
            write(rows + [dict(rows[-1], timestamp="2026-12-01T00:06:00+00:00", vix="")]); Q.main([src, dst])
            self.assertNotEqual(open(dst).read(), first)


if __name__ == "__main__":
    unittest.main()
