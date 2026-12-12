# Fallback collector

Written 12 Dec 2026. The sampler runs as one long GitHub Actions job that starts its own successor. GitHub's terms are written for software projects, and a job that runs around the clock to collect market data for a personal dashboard is a grey area. It also depends on the scheduler, on the `gh workflow run` handoff and on the Actions service being up. A second collector that does not depend on any of that is cheap insurance, and the owner has a Raspberry Pi 5.

## How it works

`sampler.py` runs anywhere Python 3.11 and git run. In standby mode it checks `data/health.json` on the branch before every cycle:

- If somebody else wrote it less than `--standby-minutes` minutes ago (the primary is alive), the standby does nothing.
- If nobody wrote it for longer than that, the standby samples, keeps rows by the same rules, and commits them to the same branch. Its own writes carry its name in `health.json` (`writer`), so it never mistakes itself for the primary.
- When the primary comes back, the standby sees the fresh write and goes quiet again.

A kept row is written at least every 30 minutes, so a standby limit of 60 minutes means a takeover after two missed heartbeats. Both collectors may write for up to one cycle (10 minutes) around a handover. A duplicate row at the seam is harmless: the archive collector builds from the newest row at or before a slot, and `data/quality.json` shows it.

The standby is not a mirror and does not copy data from anywhere. It collects from the same sources with the same code.

## Set up on a Raspberry Pi (or any Linux box)

1. Install: `sudo apt install git python3 python3-venv`, then `git clone https://github.com/BBJcaptain/keju2 ~/keju2-standby` and `cd ~/keju2-standby && python3 -m venv .venv && .venv/bin/pip install requests beautifulsoup4 yfinance numpy pandas`.
2. Create a fine grained personal access token for the repository `keju2` only, permission Contents: read and write. Put the expiry date in your calendar. Store the token with `git config credential.helper store` and one `git push` by hand, or use an SSH deploy key with write access. Never put the token in a file inside the repository.
3. Copy `deploy/keju-standby.service` to `/etc/systemd/system/`, fix `User=` and the paths, then `sudo systemctl enable --now keju-standby`.
4. Check: `journalctl -u keju-standby -f` should say `standby: the primary collector is alive, nothing to do` every 10 minutes while the Actions chain works.
5. Test the takeover once: stop the Actions chain (Actions, Keju Sampler, cancel the running and waiting run) and watch the Pi start committing within about an hour. Then start the chain again with Run workflow.

The unit restarts the process every 24 hours (`--minutes 1440`) and after a crash, so a memory leak or a lost network connection does not leave it dead.

## Limits, said plainly

- The Pi needs a stable network, power and time sync. A Pi that is off is no fallback.
- It uses your home IP address for the sources. UOB, CNBC and Yahoo may treat it differently from GitHub's runners.
- If both collectors die, nothing collects. `scripts/health_watch.py` (workflow `health-watch.yml`) and the archive collector in `weldon-dashboard` both warn you by ntfy.
