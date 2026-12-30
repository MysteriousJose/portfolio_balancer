# Portfolio Balancer

Tracks a target asset allocation across N user-chosen tickers (e.g. 70% VTI / 30% VXUS),
detects when positions drift beyond a threshold, and tells you exactly how to deploy your
paycheck to get back in balance. Python 3.11+, local-first, holdings live in a manual YAML
file you update after each trade.

## Status

**Early development — v1–v2 CLI complete, v3 web UI landed, v4 desktop app
in progress** (see the milestone table below). `pb check` loads and validates your
`portfolio.yaml`, fetches live prices via yfinance (with a local JSON cache that keeps the
command working through network hiccups), and prints your targets, a price table, and the
per-asset drift report. `pb plan` resolves your contribution and prints two-line guidance:
exact dollars into underweights to restore the targets, plus a pro-rata split of any
remainder. `pb paycheck <amount>` plans one paycheck by amount and can persist it as
your income base, adding the amount to your cash line. `pb buy` records a trade you made by adding the shares to your
holdings and decrementing cash. Notifications push the report to ntfy via `--notify` and `pb send-test-alert`.
`pb alert` is the nightly job: it checks for drift breaches and pings ntfy at most
once per breach, deduped per asset (14-day window or 1-point drift growth).
`pb watchdog` is its safety net: a second cron line that reads the local history
and pings ntfy when the history shows no successful run for 3 or more days.

| Milestone | Scope | Status |
|---|---|---|
| M0 | Scaffold: config load + validation, `pb check` | ✅ done |
| M1 | Prices: yfinance quotes with a local JSON cache | ✅ done |
| M2 | Drift math: weights + absolute drift per asset (test-first) | ✅ done |
| M3 | Rebalance planner: `pb plan` two-line contribution guidance | ✅ done |
| M4 | ntfy push: `--notify` flag + `pb send-test-alert` | ✅ done |
| M5 | Scheduling prep: cron-friendly exit codes (nonzero on breach) | ✅ done |
| M6 | Alerting math: dedupe policy, alert state, priority mapping (test-first) | ✅ done |
| M7 | `pb alert`: dedupe-gated nightly breach alerts via ntfy | ✅ done |
| M8 | Homelab deployment: Proxmox LXC + cron running the nightly alert | 🟡 deploy scripts + runbook landed; done-criteria is a week of unattended correct alerting/quiet |
| M9 | Web skeleton + Dashboard: `pb serve` + read-only drift view with STALE badge | ✅ done |
| M10 | Plan + Paycheck pages: paycheck income recomputes the plan; nothing persisted | ✅ done |
| M11 | Alerts + History pages: dry-run alert verdicts + last-20 runs | ✅ done |
| M12 | Homelab serve + docs: localhost bind, SSH tunnel, web-ui docs | 🟡 `pb serve` CLI + docs landed; homelab tunnel verification pending |
| Watchdog | v2 backlog, promoted: `pb watchdog` + second cron line when the nightly job goes silent | ✅ done |
| M13 | `pb gui`: pywebview desktop shell, single-instance lock, `--self-test` | ✅ done (dev-machine window verified) |
| M14 | First-run setup page: form → validated `portfolio.yaml` → dashboard | ✅ done |
| M15 | AppImage build: recipe, CI self-test, release artifact | ✅ done — build + headless self-test + window (bundled PyGObject, #53) |
| M16 | Dogfood + `docs/desktop.md` | 🟡 docs landed; #53 resolved — the week-long AppImage dogfood run is the remaining step |

**Web UI:** `pb serve` runs a local web view (dashboard, plan, paycheck,
alerts, history) over the same engine — no auth, localhost-only by default.
Pages are read-only except two explicit actions: **Record paycheck** (writes
the `income:` and `cash:` lines) and **Buy from cash** on the Plan page
(preview, then confirm to add shares and deduct cash). See
[docs/web-ui.md](docs/web-ui.md).

**Desktop app:** `pb gui` (and the v4 AppImage, see
[docs/desktop.md](docs/desktop.md)) wrap that same web view in a native
window via pywebview, with a first-run setup page for machines with no
config. The AppImage bundles the whole engine; its headless `--self-test`
path is the CI verification, and its window bundles a container-built
PyGObject (#53) against the system's WebKit2GTK.

## Installation

Requires Python 3.11+. From a clone of the repo, using [uv](https://docs.astral.sh/uv/)
(what this repo is built and tested with):

```sh
uv venv
uv pip install -e .
```

Or with plain pip:

```sh
python -m venv .venv
.venv/bin/pip install -e .
```

Then create your config: `cp portfolio.example.yaml portfolio.yaml` and edit the
targets and positions to match your holdings.

To run `pb alert` unattended on a homelab box (Proxmox LXC + cron), see the
from-zero runbook: [docs/deployment.md](docs/deployment.md).

To run the tests, install the dev group and use pytest:

```sh
uv sync          # installs the dev dependency group (pytest)
uv run pytest
```

## Configuration

Everything lives in `portfolio.yaml` under a top-level `portfolio:` mapping.

```yaml
portfolio:
  # Ticker symbol -> target weight in percent.
  targets:
    VTI: 70
    VXUS: 30

  # Absolute drift threshold in percentage points. Default: 3.
  drift_threshold_points: 3

  # Default contribution to deploy at each rebalance. Two mutually
  # exclusive styles:
  percent_of_income: 25  # combined with:
  income: 400            #   ...a declared income amount
  # OR:
  # contribution: 500    #   ...a fixed dollar amount

  # Current holdings: ticker -> share count. Every ticker must be a
  # target. Optional; omit for a cash-only plan. "holdings" is accepted
  # as an alias for "positions" (not both).
  positions:
    VTI: 72
    VXUS: 28

  # Cash balance not invested in the targets. Optional; default 0.
  cash: 0

  # ntfy topic for `--notify` and `pb send-test-alert`. Optional.
  # ntfy_topic: your-topic-here
```

Field rules (enforced by the validator in `config.py`):

- **`targets`** — non-empty mapping of ticker → weight in percent. Each weight must be
  a positive, finite number; the weights must sum to 100% within a **±0.5 point
  tolerance**.
- **`drift_threshold_points`** — optional positive number; defaults to `3`.
- **Contribution** — exactly one of:
  - `contribution: <dollars>` — a fixed non-negative dollar amount, or
  - `percent_of_income: <pct>` + `income: <dollars>` — both non-negative; `income` is
    only valid together with `percent_of_income`.
  - Omitting all three is an error.
- **`positions`** — optional mapping of ticker → share count (non-negative). Every ticker
  must appear in `targets`. `holdings` works as an alias; setting both is an error.
- **`cash`** — optional non-negative dollar balance parked outside the
  targets. It is **excluded from the portfolio total, weights, and drift**
  (issue #45) — reported as its own dollar figure, never counted toward the
  target split. Default `0`.
- **`ntfy_topic`** — optional non-empty, URL-safe string (letters, digits, `-`,
  `.`, `_`, `~`) for push notifications; anything else is a config error.

Example validation errors you'll see on a bad config:

```text
error: portfolio.yaml: target weights sum to 95%, expected 100% (+/- 0.5 points tolerance)
error: portfolio.yaml: 'contribution' and 'percent_of_income' are mutually exclusive; use one or the other
error: portfolio.yaml: 'percent_of_income' requires an 'income' amount
error: portfolio.yaml: position ticker 'SPY' is not a target ticker
error: portfolio.yaml: 'ntfy_topic' may only contain URL-safe characters (letters, digits, '-', '.', '_', '~'); got 'my topic'
error: Config file not found: portfolio.yaml
```

`portfolio.yaml` is gitignored user config — the repo ships
`portfolio.example.yaml` with placeholder tickers (VTI/VXUS); copy it and replace
them with your real holdings.

## Usage

### `pb check`

Loads the config, prints the summary, fetches prices, and reports drift per asset:

```sh
$ pb check
Config: portfolio.yaml
Targets:
  VTI: 70%
  VXUS: 30%
Drift threshold: 3 points
Contribution default: 25% of $400.00 income
Prices:
  VTI: $359.90 (as of 2026-12-05 15:21 UTC)
  VXUS: $80.53 (as of 2026-12-05 15:21 UTC)
Drift:
  VTI 68.2% (target 70%, drift 1.8 pts — OK)
  VXUS 31.5% (target 30%, drift 1.5 pts — OK)
```

An asset is flagged `ALERT` when its absolute drift is at least
`drift_threshold_points`. A `Cash: $... (excluded from weights)` line is
printed below the drift table only when the config has a non-zero `cash:` —
parked cash never enters weights or drift (issue #45).

### `pb plan`

Plans how to deploy your contribution — buy underweights only, never sell. The re-balance
buys restore the target weights exactly when possible; any surplus is invested pro-rata to
targets to maintain the split:

```sh
$ pb plan --income 2000
Config: portfolio.yaml
Deploying $500.00 (25% of $2,000.00 income (--income override))
Prices:
  VTI: $359.90 (as of 2026-12-05 15:21 UTC)
  VXUS: $80.53 (as of 2026-12-05 15:21 UTC)
Drift:
  VTI 68.2% (target 70%, drift 1.8 pts — OK)
  VXUS 31.5% (target 30%, drift 1.5 pts — OK)
$743.21 of this paycheck goes to VTI (~2.1 sh) → portfolio back at 70/30.
Remaining $1,256.79: invest pro-rata (VTI $879.75, VXUS $377.04) to maintain the split.
```

Without drift, the re-balance line is skipped and the whole contribution goes pro-rata —
an on-target portfolio never gets a micro-buy recommendation, even when the
`cash:` line is non-zero (issue #46; cash never enters the split math).
A re-balance buy worth under `0.1` shares is dust too: its dollars are folded into
the pro-rata line instead of printing a `$0.08 of this paycheck goes to VXUS
(~0.0 sh)` line nobody can place.
When the contribution can't fully cover the re-balance, all of it goes to the underweights
and the residual drift after the contribution is shown:

```text
$500.00 of this paycheck goes to VXUS (~6.2 sh)
After this contribution: VTI still 20.4 pts over, VXUS 20.4 pts under.
```

Contribution resolution: `--income` overrides the YAML income base for a
`percent_of_income` contribution; a fixed `contribution` ignores it. The amount and its
source are always printed. Omitting `--income` uses the YAML defaults.

### `pb paycheck`

Plans a single paycheck by the amount you just got — identical output to `pb plan`,
but the contribution is `percent_of_income`% of the command-line amount instead of
the YAML income base. Afterwards it offers to set that amount as `income` in
`portfolio.yaml` (y/N prompt), so the next plain `pb plan` uses it:

```sh
$ pb paycheck 2000
Config: portfolio.yaml
Deploying $500.00 (25% of $2,000.00 income (--income override))
...
$743.21 of this paycheck goes to VTI (~2.1 sh) → portfolio back at 70/30.
Remaining $1,256.79: invest pro-rata (VTI $879.75, VXUS $377.04) to maintain the split.
Set income in portfolio.yaml to $2,000.00? [y/N] y
Updated income in portfolio.yaml to $2,000.00.
Cash: $1,000.00 → $3,000.00
```

Requires a `percent_of_income` contribution in the config and a positive amount.
Declining the prompt (or running non-interactively, e.g. from cron) skips the
update silently; a failed save only warns and never changes the exit code.
Answering yes also adds the paycheck amount to the `cash:` line when the file
has one (the `Cash: $prev → $new` line above); with no `cash:` line, cash is
left alone.

### `pb buy`

Records a trade you already made: converts dollars into shares and edits your
`portfolio.yaml` in place.

```sh
$ pb buy VTI 250
Prices:
  VTI: $220.10 (as of 2026-12-06 21:51 UTC)
Bought $250.00 of VTI at $220.10/share → +1.136 shares (new total: 7.565)
Cash: $1,000.00 → $750.00
```

What it edits:

- The ticker's line under `positions` (or `holdings`) grows by `amount / price`,
  rounded to three decimals; a ticker with no line yet is added to the block.
- The `cash:` line shrinks by the dollar amount when the file has one (the buy
  fails if that would make cash negative); with no `cash:` line, cash is left
  alone.

The ticker must appear in `targets`, and the amount must be a positive number.
The file is edited line-by-line so your comments and layout survive; unusual
structure (e.g. inline `positions: {VTI: 6}`) is a hard error rather than a
silent rewrite. The price comes from the same source as `pb check` — a fresh
yfinance fetch with fallback to the local cache (marked `stale` when used).
No price at all, an unknown ticker, or a bad config is an error on stderr
(exit code 1) and the file is left untouched.

### `pb history`

Prints the most recent check runs from the local history file
(`~/.cache/portfolio_balancer/history.json`), newest first. Offline — no config
needed, no prices fetched. Each line shows the UTC timestamp, per-asset weights
with signed drift, the cash amount (dollars, new entries only), and a
`BREACH` marker for runs that breached the threshold.

```sh
pb history           # 10 most recent entries
pb history --last 30 # 30 entries
```

`pb alert` appends to the same file with a `status` key (`ok`/`error`), so the
history also records alert runs. The file is capped at the 365 most recent
entries; a missing or corrupt file is treated as empty. Exit code `1` only for
an invalid `--last`.

### `pb alert`

The nightly drift check: sends at most one ntfy message when a breach earns it,
and stays silent (exit 0) otherwise. An asset alerts when its absolute drift is
at or past `drift_threshold_points` and one of:

- it has never alerted before;
- at least 14 days have passed since its last alert;
- its drift grew by at least 1 point since the drift recorded at the last alert.

The message body is the drift table plus a trade-plan summary, and its ntfy
priority scales with the worst firing breach (3/4/5 at 1x/2x/3x the threshold).
Alert-state records live in `~/.cache/portfolio_balancer/alert_state.json`
(`--alert-state PATH` overrides for one run); they are written only after a
successful send, so a failed delivery retries the next night. A missing or
corrupt state file is a loud exit-`1` error — seed it once with
`pb alert state-create` (idempotent; `deploy/bootstrap.sh` runs it during
setup) before the first run; see [docs/alert-state.md](docs/alert-state.md)
for the full lifecycle. Every non-dry-run
appends one record to the history file with a `status` key (`ok`/`error`).

```sh
pb alert                     # fetch prices, check breaches, send at most one ntfy alert
pb alert --dry-run           # print per-asset ALERT/suppress decisions; send nothing
pb alert state-create        # seed the alert-state file idempotently ({}) if missing
```

Exit codes: `0` on any successful run (even a breach that fired or was
suppressed), `1` for config/price/alert-state errors, `2` for a missing
`ntfy_topic` or a failed delivery — never `3`.

### `pb watchdog`

The safety net for the nightly job. Cron swallows exit codes, so a dead
nightly job is otherwise silent; `pb watchdog` reads the local history file
and, when the newest successful run is 3 or more days old (or none is
recorded), sends one ntfy message at priority 4 hinting to check the LXC/cron
and `pb history`. It never appends to the history file itself — a
self-recorded 'ok' entry would reset the last-successful-run clock and
silence the watchdog forever. Exit codes mirror `pb alert`: `0` on any
successful run (not due, due-and-sent, or due-but-dry-run), `1` for config
errors, `2` for a missing `ntfy_topic` or a failed delivery.

```sh
pb watchdog           # send at most one ntfy ping when the job has been silent
pb watchdog --dry-run # print exactly what would happen and why; send nothing
```

### Prices and caching

Prices come from Yahoo Finance (via yfinance). Every run that fetches at least one
fresh price refreshes a small JSON cache (`~/.cache/portfolio_balancer/prices.json`)
recording each ticker's last known price and the UTC timestamp it was observed. If a
fetch fails, the cached price is used instead and explicitly marked `stale`:

```sh
Prices:
  VTI: $359.90 (as of 2026-12-05 15:21 UTC)
  VXUS: $80.53 (stale, cached from 2026-12-04 21:07 UTC)
```

Per-ticker fetch failures print a `warning:` line to stderr explaining the fallback.
A ticker with neither a fresh nor a cached price is a hard error (exit code 1) —
the tool never invents a price. See [docs/prices.md](docs/prices.md) for the cache
format and failure-mode details.

### Notifications (ntfy)

Set `ntfy_topic` in your config, then push any report to your phone:

```sh
pb check --notify      # prints the report, then pushes the drift table
pb plan --notify       # prints the report, then pushes drift table + plan guidance
pb paycheck 500 --notify  # same, for a paycheck run
pb send-test-alert     # verifies delivery with a short test message
pb alert               # dedupe-gated breach alerts (see above)
```

### Config file location

Load a config file other than `./portfolio.yaml` with `--config`, which works either
before or after the subcommand:

```sh
pb --config ~/my-portfolio.yaml check
pb check --config ~/my-portfolio.yaml
```

Exit codes:

- `0` — success (report printed; notification delivered if requested)
- `1` — config error (missing file, invalid YAML, failed validation), a contribution
  resolution error, or a price error (some ticker has neither a fresh nor a cached
  price); the reason is printed to stderr
- `2` — notification error (`--notify` without `ntfy_topic`, or the ntfy POST failed)
- `3` — drift breach: at least one asset's absolute drift is at or past the configured
  threshold, so a scheduled `pb check` / `pb plan` run can react to it
  (`pb alert` never exits 3; a fired or suppressed alert is still a successful run)

Full CLI reference: [docs/cli.md](docs/cli.md).

## Roadmap / design notes

Docs: [CLI reference](docs/cli.md) · [prices & cache](docs/prices.md) ·
[alert state](docs/alert-state.md) ·
[development](docs/development.md) · [deployment](docs/deployment.md) ·
[releasing](docs/release.md).

The plan (see `PLAN.md` for the full version) settles on:

- **Drift**: absolute drift only in v1, alerting when an asset deviates from target by
  at least the threshold (default ≥ 3 percentage points). Relative drift is a known
  limitation.
- **Rebalancing**: buy underweights only; never sell. `pb plan` gives every dollar a job —
  a re-balance line (exact dollars into underweights to restore targets) plus a remainder
  line (surplus invested pro-rata to target weights to maintain the split). If income is
  less than needed, all of it goes to underweights and residual drift is shown.
- **v1 limitations**: manual holdings (broker import is on the backlog); `pb alert`
  handles the dedupe-gated nightly alerting itself, and the homelab automation has
  landed — `deploy/` ships the LXC bootstrap script, the cron wrapper, and a
  crontab fragment, with the from-zero runbook in [docs/deployment.md](docs/deployment.md).
- **v2 backlog** (reactive — promoted when they become real needs, see
  `v2PLAN.md`): ephemeral LXC, broker CSV holdings
  import, Stooq price fallback, relative drift, dividends and tax-lot-aware selling.
- **v3 — local web UI** (landed in M9–M11; homelab serve pending as M12, see the
  status table and `v3PLAN.md`): `pb serve` runs a localhost-only web UI
  (FastAPI + Jinja2 + htmx, no JS build step) over the same engine as the CLI —
  drift dashboard, plan, paycheck form, alert-state rehearsal, and history pages.
- **v4 — desktop app** (M13–M15 in progress; see `v4PLAN.md`): `pb gui` wraps the v3
  UI in pywebview, has a headless `--self-test`, and offers validated first-run
  config setup. AppImage build/release wiring passes locally, including a
  headless smoke test; hosted tag workflow is pending. Alerting stays the homelab
  cron's job. See [docs/desktop.md](docs/desktop.md).
