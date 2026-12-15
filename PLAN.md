# Portfolio Balancer — Plan

A tool that tracks a target asset allocation (N user-chosen tickers, e.g. 70% VTI /
30% VXUS), detects when positions drift beyond a threshold, and tells you exactly how
to get back in balance — including how to deploy your next paycheck.

Decided via design interview; all decisions below are settled. You write most of the
code; each milestone is small, runnable, and testable with AI assistance.

---

## Settled decisions (do not relitigate without reason)

| Question | Decision |
|---|---|
| Language | Python 3.11+ |
| Assets | N user-chosen tickers, declared in YAML |
| Holdings | Manual YAML edit in v1 (update after each trade); broker import/API is v2 |
| Prices | yfinance only, fail loudly, tiny JSON price cache; Stooq fallback = v2 only if Yahoo flakes |
| Drift | **Absolute only** in v1, default threshold ≥ 3 percentage points. Relative drift is a known v1 limitation — revisit if smaller allocations appear |
| Rebalance style | **Buy underweights only; never sell** by default |
| Contribution model | YAML default (`contribution: 500`, or `percent_of_income: 10` + `income: 2000` for salaried); `pb plan --income 1800` overrides per run for hourly. CLI always prints which amount it used |
| Output units | Dollars primary, ~share counts parenthetical (`"$1,337 (~12.4 sh)"`) |
| Scheduling | v1: manual, run when you remember. v2: homelab cron |
| Alerting | v1: no autonomous alerts. `--notify` flag pushes the report of each manual check to ntfy. Dedupe/state machinery deferred to v2 |
| Runs on | This machine / homelab later; no GitHub Actions |

### Rebalance output format (the headline UX)

`pb plan` deploys the **entire paycheck** — every dollar gets an instruction, no
"you decide" output:

1. **Re-balance line**: compute the exact dollar amount needed to restore targets
   (buying underweights only, never sell).
   → *"$743 of this paycheck goes to VXUS → portfolio back at 70/30."*
2. **Remainder line**: surplus invested pro-rata to target weights to *maintain* the split.
   → *"Remaining $1,257: invest pro-rata (VTI $880, VXUS $377) to maintain the split."*

Edge cases:
- **Income < amount needed**: allocate all income to underweights, then show
  *residual drift* ("VTI still 1.8 pts over after this contribution") so you can see
  if the problem is improving.
- **No drift**: skip the re-balance line, whole paycheck goes pro-rata.

### v2 alert policy (pinned down now, deferred in scope)

- Nightly cron after US market close on the homelab.
- Alert fires only when any asset's absolute drift ≥ threshold.
- **Dedupe**: re-alert the same breach at most every 14 days, *or* immediately if
  drift grows ≥ 1 point since the last alert.
- Message = per-asset drift table + trade plan summary; ntfy priority scales with
  breach size. No quiet hours (nightly cron fires once anyway).

---

## Architecture

```
portfolio_balancer/
├── portfolio.yaml        # targets, tickers, threshold, contribution default, ntfy topic
├── pyproject.toml        # deps: pyyaml, requests, pytest, yfinance
├── src/portfolio_balancer/
│   ├── config.py         # load + validate portfolio.yaml
│   ├── prices.py         # yfinance quotes + JSON price cache
│   ├── drift.py          # weights, absolute drift per asset (pure)
│   ├── rebalance.py      # contribution allocation: re-balance line + remainder line (pure)
│   ├── notify.py         # ntfy push (plain HTTP POST, no SDK)
│   ├── state.py          # tiny JSON cache: last known prices + as-of timestamps
│   └── cli.py            # entrypoint: pb check / pb plan / pb send-test-alert
└── tests/                # pytest; drift + rebalance math fully unit-tested
```

`drift.py` and `rebalance.py` are pure (plain data in, plain data out). That's where
the unit tests live and where review energy goes — a bug there costs money.
`prices.py` and `notify.py` stay dumb and swappable.

---

## Milestones (each ends with something runnable)

### M0 — Scaffold (small)
- `pyproject.toml`, package skeleton, `portfolio.yaml` with real holdings.
- `config.py` loads + validates: fail loudly on bad YAML (negative weights, weights
  not summing to ~100%, missing tickers, invalid contribution config).
- ✅ Done when: `pb check` loads config and prints it.

### M1 — Prices (small)
- `prices.py`: `get_prices(tickers) -> dict[str, float]` via yfinance.
- `state.py`: cache last known price + timestamp per ticker; on fetch failure use
  cache and mark data stale; if no cache, fail loudly with a clear error.
- ✅ Done when: `pb check` prints a price table with as-of timestamps.

### M2 — Drift math (the heart — tests first)
- `drift.py`: total value, weights, absolute drift per asset (holdings enter as
  plain `dict[str, float]` + cash, validated in `config.py`).
- Write tests BEFORE implementation: hand-computed cases + edge cases (empty
  portfolio, 100% cash, zero-price asset, single asset at 100%).
- ✅ Done when: pytest green and `pb check` shows
  "VTI 68.2% (target 70%, drift 1.8 pts — OK)".

### M3 — Rebalance planner (income-aware)
- `rebalance.py`: given income amount and current portfolio, compute
  (1) exact dollars into underweights to restore targets, (2) pro-rata split of the
  remainder. Handle shortfall (residual drift) and no-drift cases.
- Contribution resolution: `--income` flag > YAML `contribution` > YAML
  `percent_of_income × income`. Always print the amount used.
- Same test-first approach: hand-computed 70/30 cases, shortfall, no-drift,
  N>2 assets, pro-rata rounding.
- ✅ Done when: `pb plan --income 2000` prints the two-line guidance with dollars
  and parenthetical share counts.

### M4 — ntfy report push
- `notify.py`: POST to `https://ntfy.sh/<topic>` with title + body (drift table +
  plan summary). `--notify` flag on `pb check` / `pb plan`; `pb send-test-alert`
  verifies delivery.
- ✅ Done when: report lands on your phone.

### M5 — Scheduling prep (v1 tail)
- Human-run only. Make exit codes cron-friendly (nonzero on breach) so the v2 cron
  job is a one-liner later. Optional `pb history` append-to-JSON if it's fun, skip if
  it drags.
- ✅ Done when: `pb check; echo $?` behaves sanely.

### v2 → see [v2PLAN.md](v2PLAN.md)

v1 is done. The v2 scope (nightly cron + real alerting with the 14-days-or-+1pt dedupe
rule and alert state) is planned, decided, and milestone-broken-down in
**[v2PLAN.md](v2PLAN.md)**. The remaining backlog items below stay reactive — promoted
only when their trigger condition occurs:

- Automated holdings (broker CSV import or API) if manual YAML hurts.
- Relative drift definition if smaller allocations appear.
- Stooq price fallback only if Yahoo proves flaky.
- Dividend handling; tax-lot-aware selling — only if they become real needs.

### v3 → see [v3PLAN.md](v3PLAN.md)

v2 is done. The v3 scope (a localhost web UI — `pb serve`: drift dashboard, plan,
paycheck, alert-state, and history views over the same engine) is planned and
milestone-broken-down in **[v3PLAN.md](v3PLAN.md)**.

### v4 → see [v4PLAN.md](v4PLAN.md)

The v4 scope (a downloadable desktop app — an AppImage wrapping the v3 UI in a
pywebview window) is planned and milestone-broken-down in
**[v4PLAN.md](v4PLAN.md)**.

---

## AI-assistance workflow per milestone

1. State the milestone goal; have the AI propose the smallest diff.
2. For M2/M3 (math): tests first, then implementation — review the test cases
   yourself; they encode the requirements.
3. Review energy goes into `drift.py` and `rebalance.py`; keep `prices.py`/`notify.py`
   dumb and swappable.