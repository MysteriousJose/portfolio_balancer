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

CI builds and verifies the AppImage on `v*` tags (`.gitea/workflows/` +
`.github/workflows/appimage.yml`, headless `--self-test` under xvfb); the
pytest suite itself runs locally — there is no pytest CI workflow yet.

The suite must pass **without network access** — every external seam is stubbed:

- Price fetching: tests stub `fetch_prices_best_effort` at the CLI boundary, or
  inject a fake `yfinance` module for the `_last_price_yfinance` seam tests.
- Cache: pytest `tmp_path` for the JSON cache file.
- Config: hand-written YAML fixtures via `tmp_path`.
- Config writes (`pb buy`, paycheck income persistence): edit copies of the
  fixtures in `tmp_path`; the interactive prompt is stubbed via `builtins.input`.
- Notifications: `send_ntfy_message` takes an injectable `opener` transport seam;
  tests pass a fake and never hit the network.
- Alert state: seeded as hand-written JSON files in `tmp_path`; corrupt/missing
  state files are asserted to fail loudly.
- History file: append/read exercised against a `tmp_path` JSON file.
- Drift/rebalance/alerting math: no seams needed — pure functions tested with
  hand-computed cases.

Manual smoke test (this one hits Yahoo): `.venv/bin/pb check`.

## Layout

```
src/portfolio_balancer/
├── config.py      # load + validate portfolio.yaml (PortfolioConfig, ConfigError)
├── prices.py      # yfinance quotes; single swappable network seam (M1)
├── state.py       # JSON price cache: price + as-of per ticker (M1)
├── drift.py       # weights + signed/absolute drift per asset — PURE (M2)
├── rebalance.py   # contribution allocation: buys + pro-rata remainder — PURE (M3)
├── notify.py      # ntfy push via stdlib urllib; injectable opener seam (M4)
├── history.py     # local run history (JSON, capped) for pb history (M5)
├── alerting.py    # dedupe decision + ntfy priority + alert-state JSON — PURE (v2 M6)
├── record.py      # comment-preserving line-based YAML editor for pb buy
└── cli.py         # pb entrypoint: check / plan / paycheck / history / buy /
                   #   send-test-alert / alert / watchdog

tests/             # pytest; no network
```

Per-milestone test files mirror the modules: `test_config.py`, `test_prices.py`,
`test_state.py`, `test_drift.py`, `test_rebalance.py`, `test_notify.py`,
`test_history.py`, `test_alerting.py`, `test_watchdog.py`, `test_buy.py`, `test_cli.py`.

## Conventions

- `from __future__ import annotations`; type hints throughout; dataclasses for
  structured data.
- Dedicated exception types with actionable messages (`ConfigError`,
  `PriceFetchError`, `CacheError`, `PriceUnavailableError`, `NotifyError`). The CLI
  catches config/resolution errors as `error: …` + exit code 1, notification
  failures as exit code 2, and `CacheError` is deliberately downgraded to a
  `warning:` with exit 0 (cache health never fails the command).
  `PriceFetchError` is the strict contract for library callers — the CLI uses
  `fetch_prices_best_effort` instead so partial outages can fall back to the cache.
- **Pure where it costs money**: the drift (`drift.py`) and rebalance (`rebalance.py`)
  math is plain data in → plain data out with hand-computed tests; that's where
  review energy goes. `prices.py`/`notify.py` stay dumb and swappable.
- Money formatting: dollars primary (`$1,337.21`) with approximate share counts in
  parens (`~12.4 sh`); pro-rata splits round to cents with the residue fixed on the
  largest allocation so dollars sum exactly.
- Milestone scope lives in `PLAN.md` (v1, M0–M5) and `v2PLAN.md` (v2, M6–M8 plus
  the reactive backlog); settled decisions there are not relitigated casually.

## Releasing

`scripts/release.sh` builds the artifacts, tags, and publishes to both Gitea
(source of truth) and GitHub (public mirror): `./scripts/release.sh 0.2.0 --bump`.
Full details: [docs/release.md](release.md).
