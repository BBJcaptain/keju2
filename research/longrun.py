#!/usr/bin/env python3
"""
Long history test of bubble and overextension signals on gold.

Question: does any signal in the Keju bubble risk monitor, or any signal the literature suggests, tell you something
about the next 21 trading days of gold that you could use, after the 1.73 percent GSA spread?

Data (public, downloaded when the script runs, never from memory):
  GC=F      COMEX gold futures, daily close, yfinance (front month continuous contract)
  SGD=X     USD per SGD cross, daily close, yfinance
  ^VIX, DX-Y.NYB, ^TNX, GLD   yfinance daily
  DFII10    10 year TIPS real yield, FRED public CSV (fredgraph.csv, no key)
Gold in SGD per gram = GC=F * SGD=X / 31.1035. It is a proxy for the UOB Bank Buys price without the spread.

Rules of the test, set before looking at results:
  * A signal at the close of day t may use data up to day t only. Percentile ranks use the trailing 5 years only.
  * Event: the lowest close in the next 21 trading days is at least 5 percent below today's close (also 8 percent).
  * Skill measure: AUC (0.5 is a coin toss) with a 90 percent block bootstrap band, 21 day blocks, because windows overlap.
  * A signal is promoted only if the lower end of its band is above 0.5 in each of three eras (2004 to 2012,
    2013 to 2019, 2020 to now) and in the pooled sample.
  * Tested signals: 18. Chance alone will make about one look good at 90 percent bands, so a single pass is not enough.
  * Cost aware: for the lamp rule, halve exposure when two or more lamps are on, charge 1.73 percent of the traded
    fraction on every change, and compare with staying fully invested.
Standard library plus numpy, pandas, yfinance, requests. Prints a markdown report and writes research/RESULTS.md.
"""
import io
import math
import sys
import time

import numpy as np
import pandas as pd

SPREAD = 0.0173
H = 21                      # forward window, trading days
RNG = np.random.default_rng(20261210)


# ----------------------------------------------------------------------------------------------- data
def _yf(ticker, start="2000-01-01"):
    import yfinance as yf
    for attempt in range(3):
        try:
            d = yf.download(ticker, start=start, progress=False, auto_adjust=False, threads=False)
            if d is not None and len(d):
                s = d["Close"]
                if isinstance(s, pd.DataFrame):
                    s = s.iloc[:, 0]
                s = s.dropna()
                s.index = pd.to_datetime(s.index).tz_localize(None)
                return s.astype(float)
        except Exception as e:                       # network, rate limit
            print(f"  {ticker}: attempt {attempt + 1} failed: {e}", flush=True)
        time.sleep(3)
    return pd.Series(dtype=float)


def _fred(series):
    import requests
    r = requests.get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series}", timeout=60)
    r.raise_for_status()
    d = pd.read_csv(io.StringIO(r.text))
    d.columns = ["date", "v"]
    d["date"] = pd.to_datetime(d["date"])
    d["v"] = pd.to_numeric(d["v"], errors="coerce")
    return d.dropna().set_index("date")["v"]


def load():
    out = {}
    for name, t in [("gold", "GC=F"), ("usdsgd", "SGD=X"), ("vix", "^VIX"), ("dxy", "DX-Y.NYB"),
                    ("tnx", "^TNX"), ("gld", "GLD")]:
        s = _yf(t)
        print(f"  {name} ({t}): {len(s)} days, {s.index.min().date() if len(s) else 'none'} to "
              f"{s.index.max().date() if len(s) else 'none'}", flush=True)
        out[name] = s
    try:
        out["dfii10"] = _fred("DFII10")
        print(f"  dfii10 (FRED): {len(out['dfii10'])} days, {out['dfii10'].index.min().date()} to "
              f"{out['dfii10'].index.max().date()}", flush=True)
    except Exception as e:
        print(f"  dfii10 failed: {e}", flush=True)
        out["dfii10"] = pd.Series(dtype=float)
    return out


# ----------------------------------------------------------------------------------------------- signals
def rsi(p, n=14):
    d = p.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))


def trailing_pct(x, win=1260, minp=500):
    """Percentile rank of today's value inside the trailing 5 years, today included. Uses the past only."""
    return x.rolling(win, min_periods=minp).apply(lambda a: (a <= a[-1]).mean(), raw=True)


def adf_stat(y):
    """ADF t statistic with intercept and no lags: dy = a + b*y_prev. Simple and fast, as used inside PSY."""
    dy = np.diff(y)
    x = y[:-1]
    n = len(dy)
    xm = x.mean()
    sxx = ((x - xm) ** 2).sum()
    if sxx <= 0:
        return np.nan
    b = ((x - xm) * (dy - dy.mean())).sum() / sxx
    a = dy.mean() - b * xm
    res = dy - a - b * x
    s2 = (res ** 2).sum() / (n - 2)
    return b / math.sqrt(s2 / sxx)


def bsadf(logp, win=250, minw=40, step=5):
    """Backward sup ADF (Phillips, Shi, Yu 2015) over a rolling window: the largest ADF statistic over start dates
    from the window start to today minus minw. Same ADF form for the data and for the simulated critical value."""
    v = logp.values
    out = np.full(len(v), np.nan)
    for t in range(win, len(v)):
        seg = v[t - win:t + 1]
        best = -np.inf
        for s in range(0, win - minw, step):
            a = adf_stat(seg[s:])
            if a == a and a > best:
                best = a
        out[t] = best
    return pd.Series(out, index=logp.index)


def bsadf_critical(sims=1000, win=250, drift=0.0, vol=0.01):
    """95th percentile of the same statistic on random walks of the same length, simulated here."""
    vals = []
    for _ in range(sims):
        w = np.cumsum(RNG.normal(drift, vol, win + 1))
        best = -np.inf
        for s in range(0, win - 40, 5):
            a = adf_stat(w[s:])
            if a == a and a > best:
                best = a
        vals.append(best)
    return float(np.percentile(vals, 95))


def build(data):
    g = data["gold"]
    fx = data["usdsgd"].reindex(g.index, method="ffill")
    # SGD=X in yfinance is SGD per USD (about 1.3), so SGD per gram = USD/oz * (SGD per USD) / 31.1035
    sgd = (g * fx / 31.1035).dropna()
    df = pd.DataFrame({"p": sgd})
    lp = np.log(df["p"])
    r = lp.diff()
    df["rsi14"] = rsi(df["p"])
    sma20 = df["p"].rolling(20).mean()
    sd20 = df["p"].rolling(20).std()
    df["z20"] = (df["p"] - sma20) / sd20
    df["roc20"] = df["p"].pct_change(20)
    df["roc63"] = df["p"].pct_change(63)
    df["roc250"] = df["p"].pct_change(250)
    df["accel"] = df["roc20"] - df["roc20"].shift(20)
    df["dist200"] = df["p"] / df["p"].rolling(200).mean() - 1
    df["bandpos"] = (df["p"] - (sma20 - 2 * sd20)) / (4 * sd20)
    v21 = r.rolling(21).std() * math.sqrt(252)
    df["vol21"] = v21
    df["volratio"] = v21 / v21.rolling(252).median()
    df["volchg"] = v21 / v21.shift(21)
    # macro, aligned to gold dates, past values only
    for k in ("vix", "dxy", "tnx", "gld"):
        s = data[k].reindex(df.index, method="ffill")
        df[k] = s
    df["dfii"] = data["dfii10"].reindex(df.index, method="ffill") if len(data["dfii10"]) else np.nan
    df["dfii_chg20"] = df["dfii"] - df["dfii"].shift(20)
    df["dxy_roc20"] = df["dxy"].pct_change(20)
    df["vix_lvl"] = df["vix"]
    df["tnx_chg20"] = df["tnx"] - df["tnx"].shift(20)
    df["gld_roc20"] = df["gld"].pct_change(20)
    return df


# ----------------------------------------------------------------------------------------------- outcomes and tests
def outcomes(p):
    """Worst close in the next H days relative to today, and the return H days ahead."""
    v = p.values
    n = len(v)
    worst = np.full(n, np.nan)
    ret = np.full(n, np.nan)
    for i in range(n - H):
        worst[i] = v[i + 1:i + H + 1].min() / v[i] - 1
        ret[i] = v[i + H] / v[i] - 1
    return pd.Series(worst, index=p.index), pd.Series(ret, index=p.index)


def auc(score, label):
    s = np.asarray(score, float)
    y = np.asarray(label, bool)
    m = ~np.isnan(s)
    s, y = s[m], y[m]
    n1, n0 = y.sum(), (~y).sum()
    if n1 < 10 or n0 < 10:
        return np.nan
    ranks = pd.Series(s).rank().values
    return (ranks[y].sum() - n1 * (n1 + 1) / 2) / (n1 * n0)


def block_boot_auc(score, label, block=21, reps=400):
    s = np.asarray(score, float)
    y = np.asarray(label, bool)
    m = ~np.isnan(s)
    s, y = s[m], y[m]
    n = len(s)
    if n < 200 or y.sum() < 10:
        return np.nan, np.nan, np.nan, n, int(y.sum())
    point = auc(s, y)
    nb = max(1, n // block)
    vals = []
    for _ in range(reps):
        starts = RNG.integers(0, n - block, nb)
        idx = np.concatenate([np.arange(a, a + block) for a in starts])
        a = auc(s[idx], y[idx])
        if a == a:
            vals.append(a)
    lo, hi = np.percentile(vals, [5, 95])
    return point, lo, hi, n, int(y.sum())


ERAS = [("2004-2012", "2004-01-01", "2012-12-31"), ("2013-2019", "2013-01-01", "2019-12-31"),
        ("2020-now", "2020-01-01", "2100-01-01")]


def run_signals(df, label, name):
    sig = ["rsi14", "z20", "bandpos", "roc20", "roc63", "roc250", "accel", "dist200", "volratio", "volchg", "bsadf",
           "dfii", "dfii_chg20", "dxy_roc20", "vix_lvl", "tnx_chg20", "gld_roc20"]
    rows = []
    for k in sig:
        if k not in df or df[k].isna().all():
            continue
        res = {"signal": k}
        p = block_boot_auc(df[k], label)
        res["pooled"] = p
        ok = bool(p[1] == p[1] and p[1] > 0.5)
        for en, a, b in ERAS:
            sub = df.loc[a:b]
            e = block_boot_auc(sub[k], label.loc[sub.index])
            res[en] = e
            ok = ok and bool(e[1] == e[1] and e[1] > 0.5)
        res["promoted"] = ok
        rows.append(res)
    return rows


def fmt(t):
    if t[0] != t[0]:
        return "n/a"
    return f"{t[0]:.2f} ({t[1]:.2f} to {t[2]:.2f}, n {t[3]}, events {t[4]})"


# ----------------------------------------------------------------------------------------------- strategy overlay
def _stats(x):
    eq = (1 + x).cumprod()
    yrs = len(x) / 252
    cagr = eq.iloc[-1] ** (1 / yrs) - 1
    dd = (eq / eq.cummax() - 1).min()
    sh = x.mean() / x.std() * math.sqrt(252) if x.std() > 0 else np.nan
    return cagr, dd, sh


def overlay(df, target):
    """Run an exposure rule. `target` is the wanted exposure at each close (1.0 fully invested). It takes effect next day.
    A GSA round trip costs the spread once, so each unit of exposure sold or bought pays half the spread."""
    r = df["p"].pct_change().fillna(0)
    expo = target.shift(1).fillna(1.0)
    traded = expo.diff().abs().fillna(0)
    strat = expo * r - traded * SPREAD / 2
    return _stats(strat), int((traded > 0).sum()), float((expo < 1).mean())


def sticky(target, band=0.25, every=5):
    """Hysteresis: only move the held exposure when the wanted exposure differs by at least `band`, checked every
    `every` trading days. Fewer trades, which matters when each round trip costs 1.73 percent."""
    out = []
    cur = 1.0
    for i, t in enumerate(target.values):
        if i % every == 0 and abs(t - cur) >= band:
            cur = t
        out.append(cur)
    return pd.Series(out, index=target.index)


def main():
    print("Loading data ...", flush=True)
    data = load()
    if len(data["gold"]) < 2000 or len(data["usdsgd"]) < 2000:
        print("Not enough gold or FX history downloaded. Stopping without a result.")
        sys.exit(2)
    df = build(data)
    df = df.dropna(subset=["p"])
    print(f"Gold SGD per gram proxy: {len(df)} days, {df.index.min().date()} to {df.index.max().date()}", flush=True)

    # explosive test, daily
    lp = np.log(df["p"])
    print("Simulating the BSADF critical value ...", flush=True)
    cv = bsadf_critical()
    print(f"  95 percent critical value from simulation: {cv:.2f}", flush=True)
    print("Computing BSADF on every day ...", flush=True)
    df["bsadf"] = bsadf(lp)

    worst, fwd = outcomes(df["p"])
    ev5 = worst <= -0.05
    ev8 = worst <= -0.08
    evspread = fwd <= -SPREAD
    base5 = float(ev5[worst.notna()].mean())
    base8 = float(ev8[worst.notna()].mean())
    basesp = float(evspread[fwd.notna()].mean())

    out = []
    out.append("# Long history test of bubble and overextension signals\n")
    out.append(f"Gold in SGD per gram (proxy, no spread), {df.index.min().date()} to {df.index.max().date()}, "
               f"{len(df)} trading days. Forward window {H} trading days.\n")
    out.append(f"Base rates over the whole sample: worst close at least 5 percent below today {base5:.1%}, 8 percent "
               f"{base8:.1%}, price {H} days later lower by more than the 1.73 percent spread {basesp:.1%}.\n")
    out.append(f"Simulated BSADF 95 percent critical value: {cv:.2f}. Days above it: "
               f"{float((df['bsadf'] > cv).mean()):.1%}.\n")

    for lab, name in [(ev5, "drawdown of 5 percent or worse"), (ev8, "drawdown of 8 percent or worse")]:
        out.append(f"\n## AUC for: {name}\n")
        out.append("| Signal | Pooled | 2004 to 2012 | 2013 to 2019 | 2020 to now | Promoted |")
        out.append("|---|---|---|---|---|---|")
        for r in run_signals(df, lab.where(worst.notna()), name):
            out.append(f"| {r['signal']} | {fmt(r['pooled'])} | {fmt(r['2004-2012'])} | {fmt(r['2013-2019'])} | "
                       f"{fmt(r['2020-now'])} | {'YES' if r['promoted'] else 'no'} |")

    # lamps. Set A is the literature set, set B swaps the run up for the VIX, chosen AFTER the table above was seen,
    # so it is not a clean out of sample result. The live forward test, logged daily, is the clean one.
    L1 = (df["bsadf"] > cv).astype(int)
    L2 = (trailing_pct(df["roc63"]) >= 0.90).astype(int)
    L3 = (trailing_pct(df["volratio"]) >= 0.90).astype(int)
    L4 = (trailing_pct(df["vix_lvl"]) >= 0.90).astype(int)
    sets = {"A: explosive test, 63 day run up, volatility ratio": L1 + L2 + L3,
            "B: explosive test, volatility ratio, VIX": L1 + L3 + L4}
    valid = worst.notna()
    for nm, lamps in sets.items():
        out.append(f"\n## Lamp set {nm}\n")
        out.append("Each lamp is on when it is above its simulated critical value (explosive test) or in its own top "
                   "decile over the trailing five years (the rest).\n")
        out.append("| Lamps on | Days | Share | Worst close 5 percent or lower | 8 percent or lower | Mean 21 day return | Lower than spread after 21 days |")
        out.append("|---|---|---|---|---|---|---|")
        for k in range(4):
            m = (lamps == k) & valid
            n = int(m.sum())
            if n < 20:
                out.append(f"| {k} | {n} | {n / valid.sum():.1%} | too few | too few | too few | too few |")
            else:
                out.append(f"| {k} | {n} | {n / valid.sum():.1%} | {ev5[m].mean():.1%} | {ev8[m].mean():.1%} | "
                           f"{fwd[m & fwd.notna()].mean():+.2%} | {evspread[m & fwd.notna()].mean():.1%} |")
        for en, a0, b0 in ERAS:
            sub = df.loc[a0:b0].index
            res = block_boot_auc(lamps.loc[sub], ev5.where(valid).loc[sub])
            out.append(f"\nAUC of the lamp count, 5 percent drawdown, {en}: {fmt(res)}")
        out.append(f"\nAUC pooled: {fmt(block_boot_auc(lamps, ev5.where(valid)))}\n")

    out.append("\n## Does acting on it pay? Costs: half the 1.73 percent spread on every unit of exposure bought or sold\n")
    out.append("| Rule | CAGR | Worst drawdown | Sharpe | Exposure changes | Days below full exposure |")
    out.append("|---|---|---|---|---|---|")
    full = _stats(df["p"].pct_change().fillna(0))
    out.append(f"| Stay fully invested | {full[0]:.1%} | {full[1]:.1%} | {full[2]:.2f} | 0 | 0% |")
    rules = {}
    for nm, lamps in sets.items():
        rules[f"Halve when 2 or more lamps on, set {nm[0]}"] = pd.Series(np.where(lamps >= 2, 0.5, 1.0), index=df.index)
    rules["Halve when the VIX is in its top decile"] = pd.Series(np.where(L4 == 1, 0.5, 1.0), index=df.index)
    vt = (0.15 / df["vol21"]).clip(0.5, 1.0).fillna(1.0)
    rules["Volatility target 15 percent, floor 0.5, moves of 0.25 or more, weekly check"] = sticky(vt)
    for nm, tg in rules.items():
        st, sw, below = overlay(df, tg)
        out.append(f"| {nm} | {st[0]:.1%} | {st[1]:.1%} | {st[2]:.2f} | {sw} | {below:.1%} |")
    lamps = sets["B: explosive test, volatility ratio, VIX"]
    df["lamps"] = lamps

    # recent state
    last = df.iloc[-1]
    out.append("\n## State on the last day of data\n")
    out.append(f"Date {df.index[-1].date()}. Lamps on (set B): {int(last['lamps'])} of 3. BSADF {last['bsadf']:.2f} against "
               f"{cv:.2f}. 63 day run up {last['roc63']:.1%}, 250 day {last['roc250']:.1%}. "
               f"Volatility ratio {last['volratio']:.2f}.\n")
    text = "\n".join(out)
    print(text)
    with open("research/RESULTS.md", "w", encoding="utf8") as f:
        f.write(text + "\n")
    df.to_csv("research/long_history_features.csv.gz", compression="gzip", float_format="%.5f")


if __name__ == "__main__":
    main()
