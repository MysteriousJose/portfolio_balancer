# Changelog

Notable changes per release. Release notes on Gitea/GitHub are generated from
the commit shortlog since the previous tag; this file is the human-curated
summary.

## Unreleased — v4 desktop shell (M13)

### Added

- **`pb gui`** — opens the same web view as `pb serve` in a native desktop
  window (pywebview on the system GTK/WebKit2GTK; the first step of v4's
  AppImage plan). Picks a free loopback port, serves `create_app` in-process
  on `127.0.0.1`, and shuts the server down cleanly when the window closes.
  A second instance reads the single-instance lock in
  `~/.cache/portfolio_balancer/gui.lock` and points at the running window
  instead of double-binding. Needs the new `desktop` dependency group
  (`pywebview`) and WebKit2GTK (`libwebkit2gtk-4.1` / `gir1.2-webkit`) on
  minimal distros; missing pieces fail loudly with the exact package names.
- **`pb gui --self-test`** — boots the server headlessly, probes
  `GET /healthz`, and exits 0/1 without opening a window (the CI path).
- **`GET /healthz`** — pure liveness probe on the web app: no config load,
  no price fetch, no file I/O; answers 200 even with a missing config.
- **`desktop` dependency group** in `pyproject.toml` (`pywebview>=5`); the
  base install stays light, and the CLI imports the gui lazily so `pb` works
  without the extra.
- **First-run setup (M14)** — with no `portfolio.yaml`, the dashboard
  redirects to a setup page (`/setup`): a form for assets (targets), drift
  threshold, and contribution default writes a validated config through
  `config.py`'s own loader, verifies the write by reading it back and diffing,
  and reloads into the dashboard. The written file is accepted by `pb check`
  by construction; a rejected write never survives on disk. An existing config
  makes `/setup` redirect home.
- **AppImage build (M15)** — `scripts/build-appimage.sh` produces
  `dist/PortfolioBalancer-<version>-x86_64.AppImage` from the
  `packaging/appimage/` recipe (niess/python-appimage; manylinux wheels inside:
  Python 3.12 + engine + web app + pywebview). The headless `--self-test`
  path is verified green inside the artifact; opening the window needs GTK
  bindings the recipe cannot bundle (PyGObject has no manylinux wheels) —
  resolved by the container-built PyGObject bundle below (issue #53),
  documented in `docs/release.md`.
  `scripts/release.sh` attaches the AppImage to releases (`--skip-appimage`
  opts out), and `.gitea/workflows/appimage.yml` builds and self-tests on
  `v*` tags. Adds `python -m portfolio_balancer` (the AppImage entrypoint
  form; behaves exactly like `pb`).
- **Desktop docs (M16)** — `docs/desktop.md`: install, WebKit2GTK
  prerequisite, first-run flow, single-instance behavior, the no-auto-update
  caveat, the honest statement that alerting lives on the homelab cron, and
  the audited state-isolation table (all app state is per-machine under
  `~/.cache/portfolio_balancer/`; nothing shared with the cron, nothing
  synced). `docs/cli.md` gains a `pb gui` section; the README milestone table
  covers M13–M16.
- **CI + docs sync** — the AppImage build + self-test workflow is mirrored to
  GitHub Actions (`.github/workflows/appimage.yml`), so both platforms verify
  tagged releases; the README status line reflects v4; `docs/desktop.md`
  links the public releases page; `docs/release.md` and `docs/development.md`
  note the dual CI (the pytest suite remains local-only).
- **Bundled PyGObject window bindings (issue #53)** —
  `scripts/build-pygobject.sh` builds PyGObject 3.44.2 against the bundled
  Python 3.12 inside a `manylinux_2_28` container (pinned: the newest series
  that builds against that image's glib) into
  `packaging/appimage/pygobject/` (gitignored, ~3MB), which
  `scripts/build-appimage.sh` bundles via python-appimage's `--extra-data`;
  the entrypoint puts it on `PYTHONPATH` beside a bundled `libffi.so.6` (the
  one dependency modern distros no longer ship). glib, girepository, Gtk,
  WebKit2 and the typelibs resolve from the system. Both tag workflows build
  the bindings before the AppImage; without them the build warns and yields a
  headless-only artifact.
- **Packaging hardening (M15)** — `python-appimage` is pinned to `1.4.7` in
  `scripts/build-appimage.sh` with a version-naming failure message (#56);
  the script gains `--no-build` so `scripts/release.sh` reuses the wheel it
  just built instead of rebuilding it twice (#55); desktop-menu integration
  verified and documented in `docs/desktop.md` (#54) — the bundled `.desktop`
  passes `desktop-file-validate`, and appimaged/AppImageLauncher rewrite
  `Exec=` to the AppImage path.

### Fixed

- **`pb gui` single-instance lock** — the lock content is published via a
  temp file + atomic `os.link`, so a concurrent reader never observes partial
  content and cannot unlink a *live* lock (#49).
- **Web price cache** — the `update_cache` read-modify-write is serialized
  with a module-level `threading.Lock`, so concurrent threadpool requests
  cannot interleave `load_cache` -> `write_text` and lose an update (#41).
- **`pb gui` typing** — `_start_server` is annotated with the real
  `uvicorn.Server` type via a `TYPE_CHECKING` import, keeping the lazy-import
  discipline (#50).
- **`pb gui` exit semantics** — exit `0` on the "already running" path is
  documented as deliberate, with the recommended script-side distinction
  (#52); the free-port TOCTOU is documented as an accepted, loudly-failing
  risk (#51).

## 0.3.0 — local web UI (`pb serve`)

### Added

- **`pb serve`** — a read-only local web view over the same engine the CLI
  uses (same config parser, price cache, drift math, rebalance planner, and
  alert-state verdicts; no new math). `--host` defaults to `127.0.0.1` and
  `--port` to `8377`; before the server starts, `pb serve` trial-binds the
  address and, if it is taken, prints
  `error: cannot serve on <host>:<port> — address already in use` and exits
  `1`. There is no authentication — localhost-only binding is the security
  model, and overriding `--host` exposes the UI to the network at your own
  risk.
- Five pages: **Dashboard** (`/` — total portfolio value, per-asset weights
  vs targets, signed drift, breach markers, and a STALE badge when any price
  came from the cache), **Plan** (`/plan` — the same two-line contribution
  guidance `pb plan` prints), **Paycheck** (`/paycheck`), **Alerts** (`/alerts`
  — per-asset alert-state records and the live `should_alert` verdict with its
  reason, the `pb alert --dry-run` story), and **History** (`/history` — the
  last 20 runs, newest first, with BREACH markers).
- An htmx paycheck form (`POST /plan/paycheck`) that recomputes the plan
  against the entered income and renders the result in the page — nothing is
  persisted, no trading, no notifications.
- Two more paycheck forms: **Plan this contribution** (`POST
  /plan/contribution`) deploys an exact dollar amount you type, bypassing the
  configured `contribution` / `percent_of_income` model (nothing persisted),
  and **Record paycheck** (`POST /paycheck/record`) writes the entered amount
  into `portfolio.yaml` — it rewrites the `income:` line and adds the amount
  to the `cash:` line (the same two edits `pb paycheck` offers at its
  prompt) — then plans the result. A config with no `income:` or `cash:` line
  gets a warning next to the plan rather than a failed request.
- A **Buy from cash** form on the Plan page: pick a target ticker and a dollar
  amount, `POST /plan/buy` previews the purchase (shares at the resolved
  price, cash before → after, and a warning when the amount exceeds the cash
  on file), and `POST /plan/buy/confirm` records it through `record.py`'s line
  editor — shares added to the ticker's position line, dollars deducted from
  `cash:` — then re-renders the plan from the new position. Comments and
  layout in `portfolio.yaml` survive; a purchase that would drive cash
  negative is rejected with the editor's message and writes nothing. Both
  writes are atomic with a rolling `portfolio.yaml.bak` — see *Changed* below.
- The invariant the whole UI is built on: refreshing the local price cache
  with fresh quotes is the only write a *read* request performs — the history
  file and the alert-state file are never written. `portfolio.yaml` is written
  only by the two explicit confirm actions above (Record paycheck, Confirm
  and record); both are unauthenticated, so the localhost-only binding stays
  the security model.

### Changed

- `pb serve --port` now rejects out-of-range ports (outside 1–65535) with a
  clean `error: --port must be between 1 and 65535` and exit `1`, instead of
  an uncaught `OverflowError` traceback from the trial bind (issue #39).
- The Alerts page no longer shows a "Could not load alert state" error banner
  when the alert-state file simply doesn't exist yet (no alert has fired on
  this machine); it shows an info note pointing at `pb alert state-create`.
  Genuine corruption still shows the error banner (issue #42).
- The homelab deployment no longer requires a Gitea deploy key: the LXC
  clones and pulls from the public GitHub mirror over anonymous HTTPS, and
  `deploy/bootstrap.sh` now defaults `PB_REPO_URL` to that mirror (override
  only for a private remote); deployment docs updated accordingly
  (issue #35).
- `docs/web-ui.md` gains a troubleshooting section for "another device on the
  LAN cannot reach the server" (issue #43).

### Fixed

- Cash is now excluded from the portfolio total, weights, and drift math
  (issue #45). Putting money in the `cash:` line no longer inflates the
  dashboard total or dilutes effective weights away from the target split.
  `pb check`/`pb plan` report cash as a dollar figure —
  `Cash: $1,000.00 (excluded from weights)` — and only when cash is
  non-zero; the dashboard's first card is now **Invested**, with cash shown
  as its own figure. History entries record `cash` (dollars) instead of
  `cash_percent`; older entries with `cash_percent` still render.
- The contribution plan no longer recommends micro-buys when holdings are
  already at the target split (issue #46). The plan's split path no longer
  receives cash at all, so parked cash can no longer dilute weights and turn
  an on-target portfolio into an underweight that prints a dust
  `$0.05 of VTI`-style buy; an at-target portfolio with cash now gets pure
  pro-rata guidance and no breach.
- A rebalance buy worth less than `0.1` shares is no longer printed as its own
  guidance line. `rebalance.DUST_SHARE_THRESHOLD` (new) marks it dust and
  `make_plan` folds its dollars into the pro-rata remainder, so a
  near-on-target portfolio prints one actionable line —
  `Remaining $400.00: invest pro-rata (VTI $280.00 (~0.8 sh), VXUS $120.00
  (~1.5 sh))` — instead of a `$0.08 of this paycheck goes to VXUS (~0.0 sh)`
  line nobody can place. The two lines still sum to the contribution, and the
  residual drift is measured from the kept buys only, so `targets_restored`
  keeps reporting what the plan actually executes. A buy with no usable price
  is never folded (its share count cannot be measured), and the shortfall path
  — which has no remainder line and sends everything to underweights — does
  not fold. The CLI and the web Plan/Paycheck pages share this output.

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