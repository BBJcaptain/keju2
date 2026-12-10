# keju2 — UOB gold price collector and data store

This public repository is the price feed behind the Keju Weldon dashboard (keju.eurocontrail.com) and the GSA Desk page. GitHub Actions runs a Python scraper that collects UOB gold quotes, spot gold, USD/SGD, correlated markets and technical indicators, then commits the result back here. The dashboard and the GSA monitor read the files from `raw.githubusercontent.com`.

The repository is public on purpose, so a browser can fetch the data without a login or token. **Never put holdings, stops, capital or any secret in this repository.** Those live in the private `weldon-dashboard` repository.

Last documentation review: 8 Dec 2026.

## Repositories in this system

| Repository | Visibility | Role |
|---|---|---|
| `keju2` (this one) | public | Scraper, price data, indicators |
| `weldon-dashboard` | private | The dashboard site, the GSA Desk page, the GSA monitor and ntfy alerts |
| `keju-archive` | private | Data mining archive, written four times a day by the dashboard export workflow |
| `Keju-Dashboard` | private | Not documented here |

## What is collected

Defined in the header of `fetch_gold_prices.py`:

1. UOB gold bar prices and the UOB Gold Savings Account (GSA) quote, from https://www.uobgroup.com/wsm/gold-silver
2. Spot gold XAUUSD, source A: CNBC
3. Spot gold XAUUSD, source B: GoldPrice.org, with GC=F as fallback
4. USD/SGD and other currencies, source A: ExchangeRate-API
5. USD/SGD, source B: Frankfurter (ECB data)
6. Technical indicators computed from the CSV history (see below)
7. Correlated assets (silver, VIX, DXY, S&P 500, oil, bitcoin, platinum) via yfinance
8. US Treasury yields (3 month, 10 year, 30 year) via yfinance
9. CFTC Disaggregated COT for COMEX gold, weekly, cached between releases

Spot and USD/SGD are averaged from the two sources. The `gold_cross_validated` and `forex_cross_validated` columns are true when at least two sources returned a price in that run. They do not test that the two prices agree. `spot_stale` is true when the spot average has not changed (within 0.01 US dollars) over the last several consecutive rows, which is typical outside market hours.

## When it runs

From 10 Dec 2026 one long job, `.github/workflows/keju-sampler.yml`, runs `sampler.py`. It samples every 10 minutes for 330 minutes and starts its own successor, because GitHub's scheduler was delivering only about one in nine of the scheduled runs. A cron entry is kept as a watchdog that restarts the chain if it breaks. A sample is kept (committed) only when a UOB price changed, spot moved 0.05 percent or more, or 30 minutes have passed. `data/health.json` says how alive the collector is. Design, limits and rollback: [docs/SAMPLER.md](docs/SAMPLER.md). The four hourly cron workflows it replaces (`keju-data-scraper-a.yml` to `-d.yml`) are removed.

**Even so, always check the `timestamp` of the newest row before trading on it.** Before the sampler, observed spacing between rows was about 15 minutes in June, a median of 67 minutes in November and 97 minutes in December 2026. The GSA Desk treats a row older than 2 hours as too old to trade on.

`keju-data-scraper.yml` in the repository root is a stray single line file, not a working workflow. It is not read by GitHub Actions because it is outside `.github/workflows/`.

## Files

| Path | Content |
|---|---|
| `gold_prices.json` | Latest reading only: UOB prices, spot, USD/SGD, calculated premiums and spreads, status and errors |
| `history_<year>.json` | Raw collector record of every kept row for that UTC year (`history_2026.json`, and `history_2027.json` from 1 January 2027). Kept alive and committed with each kept row |
| `data/health.json` | Sampler health: last row, why it was kept, cycles, kept, dropped, failed, history size |
| `data/YYYY-MM.csv` | One CSV per month, one row per kept sample |
| `data/YYYY.csv` | The same rows for the whole year. The indicators read this file |

Raw URLs:

```
https://raw.githubusercontent.com/BBJcaptain/keju2/main/gold_prices.json
https://raw.githubusercontent.com/BBJcaptain/keju2/main/data/2026-12.csv
https://raw.githubusercontent.com/BBJcaptain/keju2/main/data/2026.csv
```

### CSV columns (86)

| Group | Columns |
|---|---|
| Time | `timestamp` (UTC) |
| UOB bars | `uob_100g_buy`, `uob_100g_sell`, `uob_1kg_buy`, `uob_1kg_sell` |
| Spot gold | `gold_spot_usd_avg`, `gold_spot_cnbc`, `gold_spot_goldprice_org`, `gold_cross_validated` |
| USD/SGD | `usdsgd_avg`, `usdsgd_exchangerate_api`, `usdsgd_frankfurter`, `forex_cross_validated` |
| Calculated | `spot_sgd_per_gram`, `spot_sgd_per_kg`, `uob_1kg_premium_sgd`, `uob_1kg_premium_pct`, `uob_spread_sgd`, `uob_spread_pct`, `spot_stale` |
| UOB GSA | `uob_gsa_sell` (Bank Sells, you buy), `uob_gsa_buy` (Bank Buys, you sell), `uob_gsa_spread_pct` |
| 24 hour range | `spot_24h_*`, `uob_1kg_24h_*`, `uob_gsa_24h_*` (open, high, low, range) |
| Bollinger | `spot_bb_upper`, `spot_bb_mid`, `spot_bb_lower`, `spot_bb_width_pct` |
| Averages | `spot_sma_20`, `spot_sma_50`, `spot_sma_200`, `spot_ema_12`, `spot_ema_20`, `spot_ema_26`, `spot_ema_50`, `spot_ema_100`, `spot_ema_osc` |
| Rate of change | `spot_roc_24h`, `spot_roc_7d`, `spot_roc_21`, `spot_roc_63` |
| Trend score | `timid_c1_price_gt_ema100`, `timid_c2_ema50_gt_ema100`, `timid_c3_ema20_gt_sma20`, `timid_c4_roc21_positive`, `timid_c5_roc21_gt_roc63`, `timid_score`, `timid_zone` |
| Gold in other currencies | `xau_eur`, `xau_gbp`, `xau_jpy`, `xau_aud`, `xau_cad`, `xau_chf`, `xau_cny`, `xau_inr`, `xau_hkd`, `xau_sgd` |
| Markets | `xag_usd`, `vix`, `dxy`, `spx`, `wti_oil`, `btc_usd`, `xpt_usd` |
| Yields | `ust_3m`, `ust_10y`, `ust_30y` |
| CFTC COT | `cot_date`, `cot_noncomm_long`, `cot_noncomm_short`, `cot_noncomm_net`, `cot_comm_long`, `cot_comm_short`, `cot_comm_net` |

Prices in SGD are per gram for GSA and for the SGD spot columns, per bar for the 100 g and 1 kg columns.

## Technical indicators and the time base

**Change of 8 Dec 2026 (branch `indicator-daily-bars`).** Before this change the indicators counted CSV rows. Because the scraper cadence drifted, EMA100 covered about 25 hours in June but 6 to 7 days at December's pace, so the trend score meant different things in different months.

Now every indicator uses one close per UTC trading day, Monday to Friday. The last value seen on a day is that day's close. Weekends are dropped because the spot feed is frozen or thin. The price being fetched in the current run closes today's bar, so the indicators are not one run behind. This is done in `_trading_day_closes()` and `compute_technical_indicators(annual_csv_file, current_spot)`.

| Indicator | Period |
|---|---|
| EMA 20, 50, 100 and SMA 20, 50, 200 | trading days |
| Bollinger bands | 20 daily bars, 2 standard deviations |
| ROC 21 and ROC 63 | trading days |
| ROC 24h and ROC 7d | calendar time, measured from the live price |

**Stored history is not rewritten.** Rows written before the change keep their old row based values. Only rows from the first scrape after the merge onwards use daily bars. Compare history across that line with care.

### Trend score (Keju approximation of Weldon's TIMID)

Gregory Weldon, *Gold Trading Boot Camp* (2007), describes a TIMID index that combines weekly and daily input (pp.255 to 257). The book does not publish the formula. The five tests below, the 0 to 5 score and the zone names are **Keju's design**, not Weldon's.

| Test | Column | Yes when |
|---|---|---|
| C1 | `timid_c1_price_gt_ema100` | price above EMA100 |
| C2 | `timid_c2_ema50_gt_ema100` | EMA50 above EMA100 |
| C3 | `timid_c3_ema20_gt_sma20` | EMA20 above SMA20 |
| C4 | `timid_c4_roc21_positive` | ROC21 above zero |
| C5 | `timid_c5_roc21_gt_roc63` | ROC21 above ROC63 |

Score is the number of yes answers. Zones: 0 to 1 `NO_TREND`, 2 `EMERGING`, 3 to 4 `DOMINANT`, 5 `EXTENDED`. A score of 5 is read as a reason to hold less, not more, following Weldon's point that exposure should be smallest when a trend is overextended (p.257).

## Using the data

- **Dashboard** (`weldon-dashboard`, keju.eurocontrail.com): reads `data/2026.csv` and `gold_prices.json` from the raw URLs above.
- **GSA Desk** (`keju.eurocontrail.com/gsa.html`): reads the newest monthly CSV.
- **GSA monitor** (private `gsa-monitor.yml`): checks out this repository's `data/` folder read only.
- **Other tools**: any client can fetch the raw URLs. No authentication is needed.

Raw GitHub files can lag the commit by a few minutes because of caching, so a dashboard can show an older row than the one just committed.

## Setup, if you recreate it

1. Create the repository, public.
2. Put `fetch_gold_prices.py` and `sampler.py` in the root and `keju-sampler.yml` in `.github/workflows/`.
3. Settings, Actions, General: set workflow permissions to read and write.
4. Run Keju Sampler by hand from the Actions tab (Run workflow) and check that `gold_prices.json` and `data/` appear.

Dependencies installed by the workflows: `requests`, `beautifulsoup4`, `yfinance`, on Python 3.11.

## Troubleshooting

- **Data not updating:** open the Actions tab and read the failed run. UOB selector or JSON changes are the usual cause. Remember that skipped schedules are normal on GitHub.
- **Stale row:** compare `timestamp` with the clock. If older than 2 hours during UOB hours, trade on the UOB screen, not on this data.
- **Cross validation false:** fewer than two sources answered in that run. Treat the row as single source.
- **Weekend rows:** the market is closed, `spot_stale` normally turns true after a few runs and the daily indicators ignore Saturday and Sunday.

## Security notes

- The repository is public by design. It contains market prices only. No credentials, holdings or personal data belong here. GitHub secret scanning and push protection should stay enabled in the repository settings.
- The scraper reads public web pages and APIs and treats every response as untrusted. Spot prices outside 1,000 to 10,000 US dollars are rejected before they can enter an indicator. Consumers must validate rows too: the GSA Desk rejects UOB quotes where Bank Buys is not below Bank Sells, the spread is over 10%, or the quote is more than 20% away from spot.
- Workflows use `GITHUB_TOKEN` with write access to contents so they can commit data. Third party actions in the sampler workflow are referenced by version tag, not by commit SHA, and `pip install` is not pinned or locked. These are known gaps (see Open items).
- To report a vulnerability, open a private security advisory on this repository (Security tab, Report a vulnerability) or contact the owner through eurocontrail.com. Do not post details in a public issue.

### Open items

- Pin the actions in the sampler workflow to commit SHAs and add Dependabot for them.
- Pin `requests`, `beautifulsoup4` and `yfinance` with a lockfile and add dependency scanning.
- No SBOM is produced for this repository.

## Notes

- GitHub Actions runners are not blocked by UOB, unlike some VPS ranges.
- UOB GSA online trading hours are Monday to Friday 08:00 to 23:00 Singapore time, excluding public holidays.
- Prices are information only. Check the quote on the UOB screen before you trade.

## Change log

| Date | Change |
|---|---|
| 8 Dec 2026 | Input check on the live spot before it closes today's bar. Security notes added |
| 8 Dec 2026 | Indicators computed on daily bars, live price closes today's bar, ROC 24h and 7d use the live price. TIMID wording corrected: Keju approximation, not Weldon's index. README rewritten and checked against the code |
