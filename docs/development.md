# Development

## Setup

Requires Python 3.11+ (developed on 3.14). The repo is built with
[uv](https://docs.astral.sh/uv/), but plain pip works too:

```sh
uv venv && uv sync        # creates .venv, installs the package + dev group
# or:
python -m venv .venv && .venv/bin/pip install -e . && .venv/bin/pip install pytest
```

Dependencies: `pyyaml` (config), `yfinance` (prices); dev group: `pytest`.

## Tests

```sh
.venv/bin/pytest -q        # or: uv run pytest
```

The suite must pass **without network access** — every external seam is stubbed:

- Price fetching: tests stub `fetch_prices_best_effort` at the CLI boundary, or
  inject a fake `yfinance` module for the `_last_price_yfinance` seam tests.
- Cache: pytest `tmp_path` for the JSON cache file.
- Config: hand-written YAML fixtures via `tmp_path`.

Manual smoke test (this one hits Yahoo): `.venv/bin/pb check`.

## Layout

```
src/portfolio_balancer/
├── config.py    # load + validate portfolio.yaml (PortfolioConfig, ConfigError)
├── prices.py    # yfinance quotes; single swappable network seam (M1)
├── state.py     # JSON price cache: price + as-of per ticker (M1)
├── cli.py       # pb entrypoint; `check` implemented (M0/M1)
└── (M2+)        # holdings.py, drift.py, rebalance.py, notify.py — see PLAN.md
tests/           # pytest; no network
```

## Conventions

- `from __future__ import annotations`; type hints throughout; dataclasses for
  structured data.
- Dedicated exception types with actionable messages (`ConfigError`,
  `PriceFetchError`, `CacheError`, `PriceUnavailableError`). The CLI catches
  config/resolution errors as `error: …` + exit code 1; `CacheError` is
  deliberately downgraded to a `warning:` with exit 0 (cache health never fails
  the command). `PriceFetchError` is the strict contract for library callers —
  the CLI uses `fetch_prices_best_effort` instead so partial outages can fall
  back to the cache.
- **Pure where it costs money**: the drift and rebalance math (M2/M3) is planned as
  plain data in → plain data out with hand-computed tests; that's where review
  energy goes. `prices.py`/`notify.py` stay dumb and swappable.
- Milestone scope lives in `PLAN.md`; settled decisions there are not relitigated
  casually.