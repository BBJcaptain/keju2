# Overheat lamps (replaces the bubble score)

`data/overheat.json` is written once a day by `.github/workflows/overheat-daily.yml` using `scripts/overheat.py`.
It holds three lamps, a market stress reading kept apart from them, and the evidence from the long history test.
It holds market data only. Nothing about anyone's holdings, stops or capital goes into this repository.

## Why the old score was dropped

The old 0 to 100 bubble score was tested on gold in SGD per gram from December 2003 to December 2026 (5,786 trading
days, three market eras tested separately, 21 block bootstrap bands). Pooled AUC for a 5 percent drawdown within 21
trading days was 0.49. RSI, band position, 20 and 63 day run up, acceleration and distance from the 200 day average
did not clear the bar in all three eras. It also read 98 CRASH on a sharp bounce after a fall, which is the opposite
of a bubble.

## What the lamps are

| Lamp | On when | Basis |
|---|---|---|
| Explosive growth test | BSADF above 0.56 | Phillips, Shi and Yu (2015). 0.56 is the simulated 95 percent critical value, window 250 |
| 63 day run up | Top decile of the last five years | Chosen in advance |
| Volatility regime | 21 day volatility over its 252 day median, top decile of the last five years | Chosen in advance |
| Market stress (not in the count) | VIX in its top decile of the last five years | Only single signal that passed the strict 5 percent test |

## What the history says

With no lamp on, a 5 percent drop within 21 trading days happened 13.8 percent of the time. With two lamps, 30.1
percent. With three, 43.5 percent, but that is 23 days, about one episode. Pooled AUC of the count: 0.56 (90 percent
band 0.53 to 0.60). Real, but weak.

Acting on it did not pay. Halving exposure on two or more lamps, with half the 1.73 percent spread charged on every
unit sold or bought, took the return from 8.9 to 7.2 percent a year and the worst drawdown from minus 36.0 to
minus 39.7 percent. So the lamps are context. They never trigger a sale.

## Limits, stated plainly

* 34 signals were tested, so one or two pass by luck. The VIX at 5 percent and BSADF at 8 percent passed the strict
  rule, and both would need to keep passing on data that did not exist when they were chosen.
* A second lamp set (explosive test, volatility, VIX) was tried after the first table was seen. It is not a clean
  result and is not used for the count.
* The proxy is GC=F times USDSGD per gram with no spread. A GSA holder pays the spread, which the cost test includes.
* The research run and its log: branch `research-longrun`, `research/longrun.py`, Actions run 48493537207.
* The daily file is the clean forward test from 10 Dec 2026. Keep it and judge the lamps on it.
