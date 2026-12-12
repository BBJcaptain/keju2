"""The CSV header, the schema table and the compact file's columns must agree. python3 -m unittest discover -s tests"""
import csv, json, os, sys, unittest
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "scripts"))
import make_schema as M
import sampler as S


def latest_header():
    years = sorted(f for f in os.listdir(os.path.join(ROOT, "data")) if f[:4].isdigit() and f.endswith(".csv") and len(f) == 8)
    with open(os.path.join(ROOT, "data", years[-1]), newline="", encoding="utf-8") as f:
        return next(csv.reader(f))


@unittest.skipIf(os.environ.get("KEJU_SKIP_SCHEMA") == "1", "documentation check: must never stop the live collector, it runs in tests.yml on pull requests")
class Schema(unittest.TestCase):
    def test_table_matches_the_csv_header_in_order(self):
        self.assertEqual([c[0] for c in M.COLUMNS], latest_header(),
                         "a column was added or renamed: describe it in scripts/make_schema.py, raise SCHEMA_VERSION, run the script")

    def test_every_column_is_described(self):
        for name, typ, unit, desc in M.COLUMNS:
            self.assertTrue(typ and desc, name)

    def test_committed_outputs_are_current(self):
        doc = json.load(open(os.path.join(ROOT, "data", "schema.json")))
        self.assertEqual(doc["schema_version"], M.SCHEMA_VERSION)
        self.assertEqual([c["name"] for c in doc["columns"]], [c[0] for c in M.COLUMNS])
        md = open(os.path.join(ROOT, "docs", "DATA-DICTIONARY.md")).read()
        for name, *_ in M.COLUMNS:
            self.assertIn(f"`{name}`", md)

    def test_sampler_and_schema_share_one_version(self):
        self.assertEqual(S.SCHEMA_VERSION, M.SCHEMA_VERSION)

    def test_compact_columns_exist_in_the_schema(self):
        names = {c[0] for c in M.COLUMNS}
        self.assertEqual([c for c in S.COMPACT_COLS if c not in names], [])
        self.assertEqual(S.COMPACT_COLS[0], "timestamp")


if __name__ == "__main__":
    unittest.main()
