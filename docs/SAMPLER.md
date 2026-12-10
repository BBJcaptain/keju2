# Keju sampler

Written 10 Dec 2026. This replaces the four hourly scraper workflows (`keju-data-scraper-a` to `d`).

## The problem it solves

GitHub treats a cron entry as a request, not a promise. Measured on 10 Dec 2026 on this repository: the four scraper workflows were scheduled for 96 runs a day (every 15 minutes) and delivered 11 rows a day, with gaps up to 15.5 hours. A trading desk that reads "the latest price" from that file is reading prices that can be many hours old.

## How it works

`sampler.py` runs the existing collector (`fetch_gold_prices.main`) in a loop inside one long Actions job.

- A run lasts 330 minutes (the job limit is 360) and samples every 10 minutes.
- About 5 minutes before the end it starts the next run with `gh workflow run` (workflow_dispatch, which `GITHUB_TOKEN` is allowed to trigger). The concurrency group `keju-sampler` makes the new run wait until the old one finishes, so there is one sampler at a time and no gap.
- A cron entry (`17,47 * * * *`) is only a watchdog. If the chain ever breaks, the next cron that GitHub does deliver starts a new one. Extra watchdog runs queue behind the live one, and a newer waiting run replaces an older waiting run, so they never pile up.
- The loop stops (and the watchdog restarts it) after 5 failed cycles in a row, or when a push cannot go through after 4 tries.

A run that waited in the queue is checked out at the commit that existed when it was queued, which is behind by the rows the previous run committed in its last minutes. Committing on top of that makes the CSV appends conflict (seen in the first branch test, 10 Dec 2026). So the sampler starts every run by resetting to the head of its branch (`sync` in `sampler.py`), and a test covers it.

## What a row is worth

Every cycle runs the full collector, but a row is only kept (committed) when it carries news:

| Kept when | Reason in the log |
|---|---|
| a UOB price (GSA or 1 kg bar) changed | UOB price changed |
| spot moved 0.05 percent or more since the last kept row | spot moved |
| 30 minutes passed since the last kept row | heartbeat |

A cycle where the UOB prices failed is dropped unless the heartbeat is due. A dropped cycle is rolled back: the CSV files, `gold_prices.json` and the history file return to their state before the cycle, so nothing half written stays behind.

The history is kept alive. `history_<year>.json` holds the raw collector record of every kept row (per source prices, errors, status), which is richer than the CSV. It is committed with each kept row and rolled back with the CSV files when a cycle is dropped. The year in the file name is the UTC year, the same key the CSV files use, so on 1 January 2027 the collector starts `history_2027.json` and `data/2027.csv` by itself and `history_2026.json` stays as the closed 2026 archive. A test covers the rollover.

Only kept rows are written, so the file grows with rows kept, not with cycles run. For planning: the 2026 file holds 12,275 records in 13.9 MB, about 1.1 KB a record. At 100 kept rows a day a full year is roughly 40 MB, at the 144 a day ceiling about 60 MB. GitHub warns above 50 MB and refuses above 100 MB. `data/health.json` reports `history_mb`, so the growth is visible. If a year gets near 50 MB, the clean answer is to split by half year, not to drop data.

## The overheat lamps ride along

`data/overheat.json` (the lamp data, see OVERHEAT.md) used to depend on two cron entries a day, which GitHub mostly drops. Left like that, the lamp card would show "old" most days. The sampler now runs `scripts/overheat.py` itself every 6 hours and commits `data/overheat.json` if it changed. A failed lamp run is logged and never stops the sampling loop. The old `overheat-daily.yml` stays as a second chance.

## Health

Each kept row also writes `data/health.json`: when the row was written, why it was kept, how many cycles this run has made, kept, dropped as unchanged, and failed, and whether the UOB and cross validation checks were fine. A dashboard can read it to say how alive the collector is. It carries no holdings, stops or capital.

## Limits, said plainly

- Sampling is every 10 minutes. UOB reprices when spot moves; between samples a UOB move can be missed. The heartbeat and change rules only decide which samples are kept, they do not make the sampling denser.
- Slow sources (correlated assets, treasury yields, CFTC) are still fetched on every cycle. That costs time per cycle, not rows. Caching them for 15 minutes is a later step.
- `data/2026.csv` (6.7 MB) is still the file the dashboards download on every page load. A compact file for the dashboards is a separate change.
- GitHub Actions terms: the service is meant for software projects. A job that runs around the clock to collect market data for a personal dashboard is a grey area. A self chaining job is more visible than four cron jobs, so this is the one risk I cannot measure from here. The fallback is to go back to cron (see rollback). Minutes are not the constraint: this repository is public, and standard runners on public repositories are free.
- If someone pushes to `main` often, the sampler rebases over it. It never force pushes.

## Rollback

Revert the merge commit of the sampler pull request. That removes `keju-sampler.yml` and `sampler.py` and restores the four cron workflows. Stop a running chain first: Actions, Keju Sampler, cancel the running and the waiting run.

## Tests

`python -I -m unittest discover -s tests` (runs offline against a local bare git repository): the keep or drop rule, rollback of dropped rows, rebase over a concurrent commit, handoff called once, stop after repeated failures, a `SystemExit` inside the collector.
