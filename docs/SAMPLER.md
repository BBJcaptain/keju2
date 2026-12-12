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
| 30 minutes passed since the last kept row (with 90 seconds of slack) | heartbeat |

A cycle where the UOB prices failed is dropped unless the heartbeat is due. A dropped cycle is rolled back: the CSV files, `gold_prices.json` and the history file return to their state before the cycle, so nothing half written stays behind.

The history is kept alive, and since 12 Dec 2026 it is append only. `history/<YYYY-MM>.jsonl` holds the raw collector record of every kept row (per source prices, errors, status), one JSON object per line, richer than the CSV. It is committed with each kept row and rolled back with the CSV files when a cycle is dropped. Before, `history_<year>.json` was one JSON array of 14 MB that was rewritten in full with every kept row, which is the likely reason `.git` grew to 81 MB (I did not measure it file by file). The monthly files stay under about 2.5 MB each and only grow at the end. The first sampler run after the change moves the old file into the monthly files by itself, checks that no record was lost (12,463 of 12,463 in a trial on the real file), and removes the old file in the same commit. `data/health.json` reports `history_file` and `history_mb`. A test covers the move and the month rollover.

The existing `.git` history is not rewritten: the old blobs stay in it. Shrinking the clone would need a history rewrite, which is destructive on a public repository and is not done here.

## Timing

- **Fixed grid.** The next sample is the previous tick plus the step, not the end of the last cycle plus the step. A slow cycle no longer shifts everything after it. A cycle that overruns its slot restarts the grid instead of firing a burst.
- **Heartbeat slack.** The 30 minute heartbeat has 90 seconds of slack: a gap of 28 minutes 30 seconds or more counts as 30 minutes. Before, a cycle that finished a few seconds early missed the heartbeat and the row came one tick later, which is where the 40 minute gaps came from.
- **Faster after a change.** After a UOB change or a spot move the grid tightens to 5 minutes for 30 minutes, then relaxes to 10. UOB reprices in bursts, so this is where a missed move would hurt. `--fast-every 0` turns it off. It does not make quiet hours denser.

## Dashboard file

`data/compact-<YYYY>.csv` has only the 21 columns the dashboard reads and exactly the rows of `data/<YYYY>.csv`, so the dashboard's arithmetic is unchanged: 2.1 MB against 6.8 MB on the real file. It is appended with each kept row (a small change in git) and rebuilt from the annual file at the start of a run if the row counts differ. The dashboard still has to be pointed at it (separate change in `weldon-dashboard`). raw.githubusercontent.com already compresses in transit, so the gain is mostly parse time and memory, less on the wire than the raw sizes suggest.

## The overheat lamps ride along

`data/overheat.json` (the lamp data, see OVERHEAT.md) used to depend on two cron entries a day, which GitHub mostly drops. Left like that, the lamp card would show "old" most days. The sampler now runs `scripts/overheat.py` itself every 6 hours and commits `data/overheat.json` if it changed. A failed lamp run is logged and never stops the sampling loop. The old `overheat-daily.yml` stays as a second chance.

## Health

Each kept row also writes `data/health.json`: the schema version, when the row was written and by whom (`writer`), why it was kept, how many cycles this run has made, kept, dropped as unchanged, and failed, whether the UOB, VIX, DXY and cross validation checks were fine, and whether the fast grid is on. `.github/workflows/health-watch.yml` reads it twice an hour and sends an ntfy push (secret `NTFY_TOPIC`) when the newest write is more than 90 minutes old. A dashboard can read it to say how alive the collector is. It carries no holdings, stops or capital.

## Limits, said plainly

- Sampling is every 10 minutes, every 5 after a change. A UOB move in a quiet stretch can still be missed, and a move between two 5 minute samples as well. The heartbeat and change rules only decide which samples are kept.
- Slow sources (correlated assets, treasury yields, CFTC) are still fetched on every cycle. That costs time per cycle, not rows. Caching them for 15 minutes is a later step.
- GitHub Actions terms: the service is meant for software projects. A job that runs around the clock to collect market data for a personal dashboard is a grey area. A self chaining job is more visible than four cron jobs, so this is the one risk I cannot measure from here. The fallback is the standby collector in [FALLBACK.md](FALLBACK.md), and below that going back to cron (see rollback). Minutes are not the constraint: this repository is public, and standard runners on public repositories are free.
- If someone pushes to `main` often, the sampler rebases over it. It never force pushes.
- VIX, DXY and the other Yahoo columns are empty before 15 May 2026 because the collector did not fetch them then. That is not a failure and nothing is filled in. `data/quality.json` lists, per column, where the data starts and every real gap after that (on 12 Dec 2026: one VIX and one DXY row, 8 July 07:02 UTC).
- The source parsers are tested with synthetic payloads in the shape the code reads, not with recordings of the live services. A service that changes its shape shows up as a run of `No Data` in `data/quality.json` and in the health file, not in the tests.

## Rollback

Revert the merge commit of the sampler pull request. That removes `keju-sampler.yml` and `sampler.py` and restores the four cron workflows. Stop a running chain first: Actions, Keju Sampler, cancel the running and the waiting run.

## Tests

`python -I -m unittest discover -s tests` (offline; the sampler tests run against a local bare git repository): the keep or drop rule, heartbeat slack, the fixed grid, the 5 minute grid after a change, rollback of dropped rows, rebase over a concurrent commit, handoff called once, stop after repeated failures, a `SystemExit` inside the collector, the history move, the compact file, standby takeover; the source parsers and fetchers (`test_sources.py`); the schema table against the CSV header (`test_schema.py`); the alert and the quality file (`test_health_and_quality.py`).
