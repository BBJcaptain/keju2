#!/usr/bin/env python3
"""Writes data/quality.json: for every column of the annual CSV, when it starts, how many cells are empty after that, and where the gaps are.

Why. Some columns are empty for a structural reason (the collector did not fetch them yet: VIX, DXY and others start on 2026-05-15),
some for a real one (a source failed in one run). A research user must be able to tell the two apart without guessing, and nothing is
filled in or invented here: this file only flags. Runs from the sampler's daily job. Standard library only.
   python3 scripts/quality.py [data/2026.csv] [data/quality.json]
"""
import csv, json, os, sys
from datetime import datetime, timezone

MAX_GAPS = 25                                   # gap ranges listed per column, newest first
EMPTY = ("", "No Data", None)


def analyse(rows, header):
    n = len(rows)
    out = {}
    for col in header:
        if col == "timestamp":
            continue
        first = next((i for i, r in enumerate(rows) if r.get(col) not in EMPTY), None)
        if first is None:
            out[col] = dict(first_value_utc=None, empty_before_first=n, empty_after_first=0, gaps=[])
            continue
        gaps, start = [], None
        for i in range(first, n):
            empty = rows[i].get(col) in EMPTY
            if empty and start is None:
                start = i
            if (not empty or i == n - 1) and start is not None:
                end = i if empty else i - 1
                gaps.append(dict(from_utc=rows[start]["timestamp"][:19] + "Z", to_utc=rows[end]["timestamp"][:19] + "Z", rows=end - start + 1))
                start = None
        out[col] = dict(first_value_utc=rows[first]["timestamp"][:19] + "Z", empty_before_first=first,
                        empty_after_first=sum(g["rows"] for g in gaps), gaps=gaps[-MAX_GAPS:][::-1])
    return out


def main(argv=None):
    argv = argv or sys.argv[1:]
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    src = argv[0] if argv else os.path.join(root, "data", f"{datetime.now(timezone.utc):%Y}.csv")
    dst = argv[1] if len(argv) > 1 else os.path.join(root, "data", "quality.json")
    if not os.path.exists(src):
        print(f"no {src}")
        return 0
    with open(src, newline="", encoding="utf-8") as f:
        rd = csv.DictReader(f)
        rows = list(rd)
        header = list(rd.fieldnames or [])
    cols = analyse(rows, header)
    doc = dict(file=os.path.basename(src), rows=len(rows), first_row_utc=rows[0]["timestamp"][:19] + "Z" if rows else None,
               last_row_utc=rows[-1]["timestamp"][:19] + "Z" if rows else None,
               note="empty_before_first rows are structural (the column did not exist yet). empty_after_first rows are real gaps. Nothing is filled in.",
               columns=cols)
    # Rewrite only when the facts changed (the generated time is left out of the comparison), so a quiet run makes no commit
    old = {}
    if os.path.exists(dst):
        try:
            old = json.load(open(dst, encoding="utf-8"))
        except Exception:
            old = {}
    if {k: v for k, v in old.items() if k != "generated_utc"} == doc:
        print("quality.json unchanged")
        return 0
    doc["generated_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with open(dst, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=1)
        f.write("\n")
    bad = {c: v["empty_after_first"] for c, v in cols.items() if v["empty_after_first"]}
    print(f"quality.json written: {len(rows)} rows, columns with real gaps: {bad or 'none'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
