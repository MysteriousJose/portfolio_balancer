# v3 Web UI contract (FROZEN)

Sibling lanes build against this contract in parallel. Do not deviate from it;
if something here seems wrong, implement it as written anyway and note it in
your final report.

Repo: `/home/jose/Projects/portfolio_balancer`. Package: `src/portfolio_balancer/`.

**Zero new math.** `drift.py`, `rebalance.py`, `alerting.py`, `state.py`,
`history.py`, `config.py`, `prices.py`, `record.py` must NOT be modified. The
web layer reuses their functions plus the private display helpers in `cli.py`
(`_format_guidance`, `_dry_run_reason`, `_format_history_entry`), which exist
today and must not be reimplemented or changed.

Dependencies are already in `pyproject.toml`: `fastapi`, `uvicorn`, `jinja2`
(runtime); `httpx` (dev, for TestClient). `web/static/htmx.min.js` is vendored
(htmx 1.9.12, MIT) — do not modify or fetch anything else.

## Web package layout

```
src/portfolio_balancer/web/
  __init__.py
  app.py        # create_app factory
  routes.py     # all route handlers + context building
  templates/    # base.html, dashboard.html, plan.html, paycheck.html,
                # alerts.html, history.html, error.html
  static/       # htmx.min.js (vendored)
```

## create_app (web/app.py)

```python
def create_app(
    config_path: Path,
    *,
    now: Callable[[], datetime] | None = None,
    fetch_prices: Callable[[list[str]], tuple[dict[str, float], dict[str, str]]] | None = None,
    cache_path: Path | None = None,
    alert_state_path: Path | None = None,
    history_path: Path | None = None,
) -> FastAPI:
```

- `now`: zero-arg callable returning a tz-aware UTC `datetime`.
  Default `lambda: datetime.now(timezone.utc)`.
- `fetch_prices`: takes the ticker list, returns `(fresh: dict[str, float],
  failures: dict[str, str])`. Default `prices.fetch_prices_best_effort`.
- `cache_path` / `alert_state_path` / `history_path` default to
  `state.DEFAULT_CACHE_PATH`, `alerting.DEFAULT_ALERT_STATE_PATH`,
  `history.DEFAULT_HISTORY_PATH`.
- No module-level singletons; every seam injected. Config is loaded per request.
- Mount `/static` with `StaticFiles` pointing at the package's `static/` dir
  (resolve relative to `__file__` so it works from any checkout).
- Jinja2Templates over the package's `templates/` dir (same `__file__` rule).

## Per-request data flow (web/routes.py)

1. `config = load_config(config_path)`; `ConfigError` → render `error.html`
   with `{"message": str(exc)}` at HTTP 500.
2. `tickers = list(config.targets)`; `timestamp = now().isoformat(timespec="seconds")`;
   `fresh, failures = fetch_prices(tickers)`. If `fresh`: call
   `update_cache(fresh, cache_path, as_of=timestamp)` inside
   `try/except CacheError` → print a warning to stderr and continue without
   updating. `cache = load_cache(cache_path)`.
   `fresh_entries = {t: PriceEntry(price=p, as_of=timestamp) for t, p in fresh.items()}`.
   `resolved = resolve_prices(tickers, fresh_entries, cache)`;
   `PriceUnavailableError` → `error.html` 500 with `str(exc)`.
3. `prices_map = {e.ticker: e.price for e in resolved}`;
   `report = compute_drift(config.targets, config.positions, prices_map, config.cash)`.

## Routes and context

All pages share a base context: `config`, `resolved` (list of `ResolvedPrice`),
`stale` (bool: any `e.stale`), `oldest_stale_as_of` (`format_as_of` of the
oldest stale entry's `as_of`, else `None`), `now_dt` (the `now()` datetime),
`active` (one of `dashboard`, `plan`, `paycheck`, `alerts`, `history`).

- **GET `/`** → `dashboard.html`. Extra: `report`,
  `threshold = config.drift_threshold_points`,
  `breach` (bool: any `report.assets` entry with `absolute_drift_points >= threshold`),
  `worst` (the `AssetDrift` with the largest `absolute_drift_points`, `None` if no breach).
- **GET `/plan`** → `plan.html`.
  `amount, description = resolve_contribution(income_override=None,
  fixed_amount=config.contribution.amount,
  percent_of_income=config.contribution.percent_of_income,
  default_income=config.contribution.income)` (`ValueError` → `error.html` 500).
  `plan = make_plan(amount, config.targets, config.positions, prices_map, config.cash)`.
  Extra context: `amount`, `description`, `plan`,
  `guidance_lines` = `cli._format_guidance(plan, prices_map, config.targets).splitlines()`,
  `split_label = "/".join(f"{w:g}" for w in config.targets.values())`.
- **GET `/paycheck`** → `paycheck.html` (form). `active="paycheck"`,
  `form_error=None`, `result=None`, plus a `contribution_note` string when
  `config.contribution.percent_of_income is None` (income override does not
  apply to fixed-contribution configs).
- **POST `/plan/paycheck`** (form-encoded field `income`: string) →
  `paycheck.html` with `result=True`. Parse `float(income)`; on `ValueError`,
  a non-finite result (`not math.isfinite(income)` — `float()` also parses
  `"nan"`/`"inf"`, and `nan <= 0` is False, so a bare `<= 0` test would leak
  them into the plan), or `<= 0` return 200 with
  `form_error="Enter a positive income amount"` and no plan. Otherwise:
  `amount, description = resolve_contribution(income_override=income,
  fixed_amount=config.contribution.amount,
  percent_of_income=config.contribution.percent_of_income,
  default_income=config.contribution.income, source_label="paycheck income")`;
  `plan = make_plan(amount, ...)`; render the same extra context as GET
  `/plan` plus `submitted_income=income`, `result=True`.
  **Nothing is persisted** — no writes to config, history, or alert state. The
  only write on any request is the price-cache update in step 2.
- **GET `/alerts`** → `alerts.html`. Load alert state:
  `states = load_alert_state(alert_state_path)`, `state_error = None`, or
  `({}, str(exc))` on `AlertStateError` — except when the exception's cause
  is `FileNotFoundError` (the state file has never been created): then
  `state_error` stays `None` and `state_missing = True`, and `alerts.html`
  renders an info note pointing at `pb alert state-create` instead of the
  error banner. One row per `report.assets` asset:
  `{ticker, weight_percent, target_percent, abs_drift_points, breaching
  (abs >= threshold), fires (alerting.should_alert(states.get(ticker), abs,
  threshold, now)), reason, last_alerted}` where `reason` reuses
  `cli._dry_run_reason(states.get(ticker), abs_drift_points, fires, now)`
  — the third argument is the `fires` verdict computed above, not `threshold`
  (the helper's parameter is `fires: bool`; passing the threshold would be
  truthy for any positive value and contradict the `fires` column) — or
  `"ALERT (never alerted)"` when there is no record, which is what the helper
  itself returns for a `None` record. `last_alerted` is the record's
  `alerted_at` or `"never"`. Also
  `priority_if_sent = alerting.priority_for(max_abs_drift, threshold)` among
  the breaching assets, else `None`.
- **GET `/history`** → `history.html`. `entries = load_history(history_path)`;
  `rows` newest-first, max 20, each
  `{timestamp: entry.get("timestamp", "?"), line: cli._format_history_entry(entry),
  breach: bool(entry.get("breach")), error: entry.get("error")}`;
  `empty=True` when there are no entries.

## Templates

Dumb templates: no arithmetic beyond formatting (`%.1f`, `%.2f`, `{:,.2f}`);
all rows and strings come from context. `base.html` contains: page `<title>`,
nav (Dashboard `/`, Plan `/plan`, Paycheck `/paycheck`, Alerts `/alerts`,
History `/history`; active item highlighted), STALE badge when `stale`
("STALE — oldest cached price from {{ oldest_stale_as_of }}"), footer with the
as-of time (`now_dt`), `<script src="/static/htmx.min.js"></script>`, and a
small embedded `<style>` block (no external CSS, no CDN). `{% block content %}`
in the middle.

Paycheck form (in `paycheck.html`): `<form method="post" action="/plan/paycheck"
hx-post="/plan/paycheck" hx-target="#paycheck-result"
hx-select="#paycheck-result">` with `<input name="income">` (type number/step
any) and a result container `<div id="paycheck-result">` — the server-rendered
result on POST, the form (or `form_error` message) otherwise. Must degrade to a
plain form POST without JS.

## Serve CLI (cli.py)

New `serve` subcommand with the shared `--config` parent, plus:
`--host` (default `127.0.0.1`) and `--port` (int, default `8377`). Help text
must say: read-only local view of the same engine; **no authentication**;
localhost-only binding is the security model; overriding `--host` exposes the
UI to the network at your own risk.

Behavior: reject out-of-range ports first — if `port` is not in `1..65535`,
print `error: --port must be between 1 and 65535, got {port}` to stderr and
return 1 (an out-of-range port would otherwise raise `OverflowError`, not
`OSError`, from `bind()`). Otherwise, before starting uvicorn, trial-bind a
socket to `(host, port)`; on
`OSError` print `error: cannot serve on {host}:{port} — address already in use`
to stderr and return 1. Otherwise lazily `import uvicorn` and
`from .web.app import create_app`, run
`uvicorn.run(create_app(config_path), host=host, port=port, log_level="info")`,
return 0.

## Test conventions

FastAPI `TestClient` (httpx). Fixture portfolio written to `tmp_path`
(targets VTI 70 / VXUS 30; `drift_threshold_points: 3`; `percent_of_income: 25`;
`income: 400`; positions VTI 10 / VXUS 20; cash 0). Inject
`now = lambda: datetime(2026, 12, 5, 18, 0, tzinfo=timezone.utc)`,
`fetch_prices = lambda tickers: ({"VTI": 100.0, "VXUS": 50.0}, {})`, and all
three file paths under `tmp_path`. Expected numbers: total value $2,000.00;
VTI $1,000 (50.0%), VXUS $1,000 (50.0%); drift −20.0 / +20.0 pts; both breach.
Assert status codes and key substrings, never whole-HTML snapshots.