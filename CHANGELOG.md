# Changelog

Notable changes per release. Release notes on Gitea/GitHub are generated from
the commit shortlog since the previous tag; this file is the human-curated
summary.

## 0.2.0 — homelab deployment + watchdog

### Added

- **`pb watchdog`** — a second cron line that pings ntfy (priority 4) when the
  nightly job has recorded no successful run for 3+ days (or none at all).
  It never appends to the history file, so a self-recorded `ok` cannot reset
  the last-successful-run clock and silence it. `--dry-run` prints exactly
  what it would send and needs no `ntfy_topic`.
- **`pb alert state-create`** — seeds the alert-state file idempotently;
  exits 0 if the file already exists, 1 on a non-file at the target path.
  `deploy/bootstrap.sh` runs it during setup.
- **M8 homelab deployment** — `deploy/bootstrap.sh` (LXC-ready bootstrap:
  uv, clone or fast-forward, alert-state seed, smoke test),
  `deploy/nightly-alert.sh` (cron wrapper robust to cron's minimal `PATH`),
  `deploy/crontab.example` (22:00 nightly alert + 22:30 watchdog), and the
  full runbook in `docs/deployment.md`.
- `CHANGELOG.md` (this file).

### Changed

- ISO-timestamp→UTC parsing consolidated into a single
  `state.parse_timestamp_utc`, shared by the price cache, alert state, and
  history (re-exported from `history` for compatibility).
- Watchdog ntfy title/priority are single-source constants in `cli.py`.
- Watchdog cron line chains `git pull --ff-only;` with a semicolon: a failed
  pull (the scenario the watchdog exists to catch) no longer skips it.
- Docs synced with the M8 state; watchdog coverage claims corrected to what
  the code structurally covers (bad config and dead-host modes are called
  out as out-of-reach in `docs/cli.md` and `docs/deployment.md` §4).

### Fixed

- Watchdog "days ago" display clamps at 0 for future-dated history entries
  (host clock skew); due/not-due is unaffected.

## 0.1.1

- `pb alert` config errors are recorded as `status: error` history entries;
  paycheck cash credit fix; URL-safe ntfy topic rules; docs refresh
  (`pb history`, `paycheck --notify`).

## 0.1.0

- Initial release: target allocation tracking, contribution-based
  rebalancing plans, `pb check` / `plan` / `paycheck` / `history` / `buy` /
  `send-test-alert`, ntfy notifications, local run history.