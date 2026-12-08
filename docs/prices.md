# Prices & cache

How `pb` gets prices, what it does when the network or Yahoo misbehaves, and the
on-disk cache format. Implemented in `src/portfolio_balancer/prices.py` and
`src/portfolio_balancer/state.py` (milestone M1). Every price-consuming command
(`pb check`, `pb plan`, `pb paycheck`, `pb buy`, `pb alert`) resolves prices
through the same path (CLI helper `_resolve_and_print_prices`).

## Sources

- **yfinance only** — a settled decision (PLAN.md). No Stooq or other fallback;
  a Yahoo fallback sits on the reactive backlog (v2PLAN.md) and only gets built
  if Yahoo proves flaky.
- The single network seam is `prices._last_price_yfinance(ticker)`: it calls
  `yf.Ticker(ticker).history(period="1d")` and takes the last `Close`. The yfinance
  import lives inside that function, so tests (and any future fallback source) can
  replace the seam without touching the rest of the module.
- Guards at the seam: an empty history frame raises, and a non-finite last `Close`
  (halted/suspended symbols return NaN frames) is rejected as a per-ticker failure.

## Public API

`prices.py`:

| Function | Behavior |
|---|---|
| `get_prices(tickers) -> dict[str, float]` | Strict contract: returns every price or raises `PriceFetchError` listing every failed ticker and its reason. |
| `fetch_prices_best_effort(tickers) -> (prices, failures)` | Never raises for fetch failures; returns the tickers that succeeded plus a `{ticker: reason}` map for the rest. The CLI uses this so a partial outage still shows fresh prices for healthy tickers. |

`state.py` (the cache):

| Function | Behavior |
|---|---|
| `load_cache(path=DEFAULT_CACHE_PATH)` | Reads the cache. Missing, unreadable, or corrupt files yield an empty cache — never raises. Individual entries are skipped if they are malformed (non-numeric price, missing/unparseable `as_of`), so one mangled line can't take down the whole cache. |
| `update_cache(fresh_prices, path=..., as_of=None)` | **Merges** fresh prices into the existing cache and writes it back. Entries for tickers not in this batch are preserved, so a partial outage doesn't wipe other tickers' cached prices. Raises `CacheError` only when the file cannot be written. |
| `resolve_prices(tickers, fresh, cached)` | Pure resolution: fresh wins; a cached-only ticker resolves with `stale=True`; a ticker with neither raises `PriceUnavailableError` naming every missing ticker. |

## Cache file

Default location: `~/.cache/portfolio_balancer/prices.json`
(`state.DEFAULT_CACHE_PATH`). Plain, hand-inspectable JSON:

```json
{
  "VTI": {"price": 359.9, "as_of": "2026-12-05T15:21:04+00:00"},
  "VXUS": {"price": 80.53, "as_of": "2026-12-04T21:07:11+00:00"}
}
```

Timestamps are ISO-8601 in UTC with second precision (`utc_now_iso()`); display uses
`format_as_of()` → `2026-12-04 21:07 UTC`. There is no expiry: a cached price stays
usable as long as it exists — staleness is a *label* the CLI shows, never a silent
substitution. Deleting the file is the only way to force "no cache".

## Failure modes

| Situation | Result |
|---|---|
| All fetches succeed | Fresh prices printed with `(as of …)`; cache updated. |
| Some fetches fail, cache has entries | Per-ticker `warning:` on stderr; failed tickers print `(stale, cached from …)`; exit `0`. |
| All fetches fail, cache has entries | Same as above for every ticker; warning on stderr; exit `0`. |
| Fetch succeeds, cache write fails | `warning:` on stderr, fresh prices still printed; exit `0` — cache health never fails the command. |
| A ticker fails **and** has no cache entry | A `warning: … ; no price available` line plus `error: No price available for: …` on stderr naming every such ticker; exit `1`. If the cache file exists but is unreadable/corrupt, an extra `note: a cache file exists at … but could not be read` line accompanies the error. |
| Cache file missing/corrupt | Treated as an empty cache (entries silently skipped); if a fetch also fails, the hard error above fires, plus the corrupt-cache note when the file exists. |

## Testing

No test touches the network: tests stub `fetch_prices_best_effort` at the CLI
boundary, and the seam tests inject a fake `yfinance` module into
`_last_price_yfinance` (empty frames, NaN closes, normal frames). Cache tests use
pytest's `tmp_path`. See `tests/test_prices.py` and `tests/test_state.py`.