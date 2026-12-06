# Portfolio Balancer

Tracks a target asset allocation across N user-chosen tickers (e.g. 70% VTI / 30% VXUS),
detects when positions drift beyond a threshold, and (eventually) tells you exactly how
to deploy your paycheck to get back in balance. Python 3.11+, local-first, holdings live
in a manual YAML file you update after each trade.

## Status

**Early development.** `pb check` works end-to-end: it loads and validates your
`portfolio.yaml`, fetches live prices via yfinance (with a local JSON cache that
keeps the command working through network hiccups), and prints the config summary
plus a price table with as-of timestamps. Notifications push the report to ntfy via
`--notify` and `pb send-test-alert`.

| Milestone | Scope | Status |
|---|---|---|
| M0 | Scaffold: config load + validation, `pb check` | ✅ done |
| M1 | Prices: yfinance quotes with a local JSON cache | ✅ done |
| M2 | Drift math: weights + absolute drift per asset (test-first) | planned |
| M3 | Rebalance planner: `pb plan` two-line contribution guidance | planned |
| M4 | ntfy push: `--notify` flag + `pb send-test-alert` | ✅ done |
| M5 | Scheduling prep: cron-friendly exit codes (nonzero on breach) | planned |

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
  percent_of_income: 10   # combined with:
  income: 2000            #   ...a declared income amount
  # OR:
  # contribution: 500     #   ...a fixed dollar amount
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

Example validation errors you'll see on a bad config:

```text
error: portfolio.yaml: target weights sum to 95%, expected 100% (+/- 0.5 points tolerance)
error: portfolio.yaml: 'contribution' and 'percent_of_income' are mutually exclusive; use one or the other
error: portfolio.yaml: 'percent_of_income' requires an 'income' amount
error: Config file not found: portfolio.yaml
```

The repo's own `portfolio.yaml` ships with placeholder tickers (VTI/VXUS) — replace
them with your real holdings.

## Usage

The only command implemented so far is `check`:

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
```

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

Load a config file other than `./portfolio.yaml` with `--config`, which works either
before or after the subcommand:

```sh
pb --config ~/my-portfolio.yaml check
pb check --config ~/my-portfolio.yaml
```

Exit codes:

- `0` — config loaded and every ticker resolved a price (fresh or cached)
- `1` — config error (missing file, invalid YAML, failed validation) **or** a price
  error (some ticker has neither a fresh nor a cached price); the reason is printed
  to stderr

Full CLI reference: [docs/cli.md](docs/cli.md).

## Roadmap / design notes

Docs: [CLI reference](docs/cli.md) · [prices & cache](docs/prices.md) ·
[development](docs/development.md).

The plan (see `PLAN.md` for the full version) settles on:

- **Drift**: absolute drift only in v1, alerting when an asset deviates from target by
  at least the threshold (default ≥ 3 percentage points). Relative drift is a known
  limitation.
- **Rebalancing**: buy underweights only; never sell.
- **Entire-paycheck deployment**: `pb plan` gives every dollar a job — a re-balance
  line (exact dollars into underweights to restore targets) plus a remainder line
  (surplus invested pro-rata to target weights to maintain the split). If income is
  less than needed, all of it goes to underweights and residual drift is shown.
- **v1 limitations**: manual holdings (broker import is v2), no autonomous alerts
  (`pb plan` arrives in M3; the `--notify` flag arrives in M4), run manually until
  homelab cron in v2.
- **v2 backlog**: nightly cron + real alerting with a 14-days-or-+1pt dedupe rule,
  broker CSV/API holdings import, relative drift, Stooq price fallback, dividends and
  tax-lot-aware selling — all deferred until they become real needs.