#!/usr/bin/env python3
"""
Overheating lamps for gold, written to data/overheat.json once a day.

Why this exists. The old bubble score (a 0 to 100 blend of RSI, band position, run up and so on) was tested on gold
from December 2003 to December 2026 and had no skill: pooled AUC 0.49, nothing consistent across the three market
eras. See research/RESULTS.md on the research-longrun branch and docs/OVERHEAT.md. What did hold up was narrower:
an explosive growth test (BSADF), the volatility regime and the VIX. These three lamps are all about the size of
a possible drop, not its direction, and they do not tell you to sell.

The three lamps (all on daily closes of gold in SGD per gram, proxy = GC=F times USDSGD divided by 31.1035):
  1. explosive    BSADF statistic (Phillips, Shi and Yu 2015, window 250, minimum 40, step 5) above the 95 percent
                  critical value of random walks of the same length (0.56, simulated in the research run).
  2. run up       63 day return in its own top decile over the trailing five years.
  3. volatility   21 day volatility divided by its 252 day median, in its own top decile over the trailing five years.
Separate from the count: market stress, the VIX in its own top decile over the trailing five years. It was the one
single signal that passed the strict test for a 5 percent drop, so it is shown, but it is not part of the count.

Lamp 2 and the pre registered set (1, 2, 3) are the ones chosen before the results were seen. Swapping lamp 2 for the
VIX gave about the same pooled AUC (0.57 against 0.56) but was chosen after seeing the table, so it is not clean.

Standard library, numpy, pandas and yfinance. Writes nothing if any input is missing, so a bad day never overwrites a
good file. `--selftest` runs on synthetic data and needs no network.
"""
import json
import math
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

OUT = Path(__file__).resolve().parent.parent / "data" / "overheat.json"
START = "2018-01-01"
BSADF_CV = 0.56              # 95 percent critical value, window 250, simulated from 1000 random walks (research run)
TOP = 0.90

# What the long history test found, copied from the research run so the desk can show it next to the lamps.
# Research run: keju2 branch research-longrun, GitHub Actions run 48493537207, 10 Dec 2026, 5,786 trading days.
EVIDENCE = {
    "sample": "gold in SGD per gram, December 2003 to December 2026, 5,786 trading days",
    "window": "21 trading days",
    "event": "worst close at least 5 percent below today",
    "by_lamps_on": [
        {"lamps": 0, "share_of_days": 84.4, "p_drop_5": 13.8, "p_drop_8": 4.0},
        {"lamps": 1, "share_of_days": 10.0, "p_drop_5": 23.4, "p_drop_8": 6.4},
        {"lamps": 2, "share_of_days": 5.1, "p_drop_5": 30.1, "p_drop_8": 11.8},
        {"lamps": 3, "share_of_days": 0.4, "p_drop_5": 43.5, "p_drop_8": 21.7, "note": "23 days, about one episode"},
    ],
    "auc_pooled": "0.56 (90 percent band 0.53 to 0.60)",
    "pays": "No. Halving exposure on two or more lamps, after the spread, cost 1.7 points of yearly return and did not "
            "shrink the worst drawdown (8.9 to 7.2 percent a year, worst drawdown minus 36.0 to minus 39.7 percent).",
    "old_score": "The previous 0 to 100 bubble score had a pooled AUC of 0.49 and no consistent skill in any era.",
}


def adf_stat(y):
    dy = np.diff(y)
    x = y[:-1]
    n = len(dy)
    xm = x.mean()
    sxx = ((x - xm) ** 2).sum()
    if sxx <= 0:
        return float("nan")
    b = ((x - xm) * (dy - dy.mean())).sum() / sxx
    a = dy.mean() - b * xm
    res = dy - a - b * x
    s2 = (res ** 2).sum() / (n - 2)
    return b / math.sqrt(s2 / sxx)


def bsadf_last(logp, win=250, minw=40, step=5):
    """BSADF statistic on the last `win`+1 points only (that is all the lamp needs)."""
    v = np.asarray(logp, dtype=float)
    if len(v) < win + 1:
        return float("nan")
    seg = v[-(win + 1):]
    best = -np.inf
    for s in range(0, win - minw, step):
        a = adf_stat(seg[s:])
        if a == a and a > best:
            best = a
    return float(best)


def pct_rank_last(x, win=1260, minp=500):
    """Percentile rank of the last value inside the trailing window, last value included."""
    a = np.asarray(x.dropna().values[-win:], dtype=float)
    if len(a) < minp:
        return float("nan")
    return float((a <= a[-1]).mean())


def compute(gold_usd, usdsgd, vix):
    fx = usdsgd.reindex(gold_usd.index, method="ffill")
    p = (gold_usd * fx / 31.1035).dropna()
    if len(p) < 1300:
        raise ValueError(f"only {len(p)} daily bars, need at least 1300 for a five year percentile")
    lp = np.log(p)
    r = lp.diff()
    roc63 = p.pct_change(63)
    v21 = r.rolling(21).std() * math.sqrt(252)
    volratio = v21 / v21.rolling(252).median()
    vx = vix.reindex(p.index, method="ffill")

    bs = bsadf_last(lp.values)
    rank_run = pct_rank_last(roc63)
    rank_vol = pct_rank_last(volratio)
    rank_vix = pct_rank_last(vx)
    lamps = [
        dict(id="explosive", label="Explosive growth test", on=bool(bs > BSADF_CV), value=round(bs, 2), threshold=BSADF_CV,
             words="Is the climb of the last year faster than a random walk would produce?"),
        dict(id="runup", label="63 day run up", on=bool(rank_run >= TOP), value=round(float(roc63.iloc[-1]) * 100, 1),
             rank=round(rank_run, 3), unit="percent", words="Is the three month gain in its top decile of the last five years?"),
        dict(id="volatility", label="Volatility regime", on=bool(rank_vol >= TOP), value=round(float(volratio.iloc[-1]), 2),
             rank=round(rank_vol, 3), words="Is gold moving far more than its own normal?"),
    ]
    stress = dict(id="vix", label="Market stress, VIX", on=bool(rank_vix >= TOP), value=round(float(vx.iloc[-1]), 1),
                  rank=round(rank_vix, 3), words="Is the VIX in its top decile of the last five years? Shown apart from the count.")
    for lamp in lamps + [stress]:
        for k in ("value", "rank"):
            if k in lamp and lamp[k] != lamp[k]:
                raise ValueError(f"lamp {lamp['id']} has no {k}")
    return dict(
        asof=str(p.index[-1].date()),
        gold_sgd_per_gram=round(float(p.iloc[-1]), 2),
        lamps_on=int(sum(1 for x in lamps if x["on"])),
        lamps=lamps,
        stress=stress,
    )


def _yf(ticker):
    import yfinance as yf
    for attempt in range(3):
        try:
            d = yf.download(ticker, start=START, progress=False, auto_adjust=False, threads=False)
            if d is not None and len(d):
                s = d["Close"]
                if isinstance(s, pd.DataFrame):
                    s = s.iloc[:, 0]
                s = s.dropna()
                s.index = pd.to_datetime(s.index).tz_localize(None)
                return s.astype(float)
        except Exception as e:
            print(f"  {ticker}: attempt {attempt + 1} failed: {e}", flush=True)
        time.sleep(3)
    return pd.Series(dtype=float)


def selftest():
    rng = np.random.default_rng(7)
    idx = pd.bdate_range("2018-01-01", periods=1700)
    calm = pd.Series(2000 * np.exp(np.cumsum(rng.normal(0.0002, 0.008, len(idx)))), index=idx)
    fx = pd.Series(1.35 + 0.01 * rng.standard_normal(len(idx)).cumsum() / 30, index=idx)
    vx = pd.Series(16 + 3 * rng.standard_normal(len(idx)), index=idx).clip(9, 80)
    out = compute(calm, fx, vx)
    assert out["lamps_on"] in (0, 1, 2, 3) and len(out["lamps"]) == 3, out
    # a parabolic run in the last 120 days must switch the explosive lamp and the run up lamp on
    hot = calm.copy()
    ramp = np.exp(np.linspace(0, 0.6, 120)) * np.exp(rng.normal(0, 0.012, 120))
    hot.iloc[-120:] = calm.iloc[-121] * ramp
    out2 = compute(hot, fx, vx)
    on = {x["id"] for x in out2["lamps"] if x["on"]}
    assert "explosive" in on and "runup" in on, out2
    assert compute(calm, fx, vx)["asof"] == str(idx[-1].date())
    # short history is refused, not guessed
    try:
        compute(calm.iloc[:500], fx, vx)
        raise SystemExit("short history was accepted")
    except ValueError:
        pass
    print("selftest ok: calm lamps on", out["lamps_on"], "| hot lamps on", out2["lamps_on"], sorted(on))


def main():
    if "--selftest" in sys.argv:
        return selftest()
    gold, fx, vix = _yf("GC=F"), _yf("SGD=X"), _yf("^VIX")
    for nm, s in (("GC=F", gold), ("SGD=X", fx), ("^VIX", vix)):
        print(f"{nm}: {len(s)} days, last {s.index[-1].date() if len(s) else 'none'}")
    if not len(gold) or not len(fx) or not len(vix):
        print("A source returned nothing. Leaving the existing file untouched.")
        return 1
    res = compute(gold, fx, vix)
    res.update(updated_utc=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), evidence=EVIDENCE,
               note="Context only. Tested on 2003 to 2026 gold. Does not tell you to sell, and acting on it did not pay.",
               method="scripts/overheat.py; docs/OVERHEAT.md")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".tmp")
    tmp.write_text(json.dumps(res, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(OUT)
    print(json.dumps({k: res[k] for k in ("asof", "lamps_on", "lamps", "stress")}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
