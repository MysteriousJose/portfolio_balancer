# CLI reference

`pb` is the console script installed by this package (`pb = portfolio_balancer.cli:main`).

## Global options

| Option | Description |
|---|---|
| `--config PATH` | Path to the portfolio config file. Default: `portfolio.yaml` in the current directory. Accepted both before and after the subcommand; an explicit flag on the subcommand wins. |

## `pb check`

Loads and validates the config, fetches current prices for the configured tickers,
and prints the config summary, a price table, and the per-asset drift report.

```sh
pb check
pb check --config ~/my-portfolio.yaml
pb check --notify
```

### Output

```text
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
  Cash: 0.0% of portfolio
```

- The config block echoes the validated targets, drift threshold, and contribution
  default exactly as configured (a fixed dollar amount prints as
  `fixed $500.00`; a percentage-of-income model prints as
  `25% of $400.00 income`).
- Every price line carries an as-of timestamp (UTC). A price served from the local
  cache because the live fetch failed is explicitly marked:
  `VTI: $355.00 (stale, cached from 2026-12-04 21:07 UTC)`.
- Each drift line shows the effective weight, the target, and the signed deviation;
  an asset whose **absolute** drift is ≥ `drift_threshold_points` is marked `ALERT`
  instead of `OK`. The final line reports cash as a share of the total portfolio.

### Warnings (stderr)

- `warning: could not fetch fresh price for <TICKER> (<reason>); using cached price`
  — one line per ticker whose live fetch failed but whose cached price was usable.
  This variant alone does not affect the exit code.
- `warning: could not fetch fresh price for <TICKER> (<reason>); no price available`
  — the ticker has neither a fresh nor a cached price. This warning accompanies the
  `error: No price available for: …` hard failure and exit code `1` below.
- `warning: <reason>` — the price cache could not be written (e.g. permissions).
  Fresh prices are still shown; the command does not fail because of a cache-write
  problem.

### Exit codes

| Code | Meaning |
|---|---|
| `0` | Config loaded, every ticker resolved a price (fresh or cached), drift reported, and no asset breached the threshold. |
| `1` | Config error (missing file, invalid YAML, failed validation) **or** price error: at least one ticker has neither a fresh nor a cached price. The reason is printed to stderr, e.g. `error: No price available for: VXUS — price fetch failed and no cached price exists. ...` |
| `2` | Notification error (see below). |
| `3` | Drift breach: at least one asset's **absolute** drift is ≥ `drift_threshold_points` (the `ALERT` condition in the drift table). The report was still printed. |

Exit-code precedence: config/data errors (`1`) beat a breach, and a notification
failure (`2`) beats a breach. A run that notifies successfully and breaches exits `3`.

Each successful `pb check` run also appends one entry to the local history file
(`~/.cache/portfolio_balancer/history.json`), viewable with `pb history`. A
history-write failure only prints a warning on stderr and never changes the exit code.

## `pb plan`

Plans how to deploy the contribution: buy underweights only, never sell (settled
decision). Two blocks are printed after the price table and drift report:

1. **Re-balance line** — the exact dollars that, bought into the underweights,
   restore the target weights (with approximate share counts in parens).
2. **Remainder line** — any surplus, invested pro-rata to target weights to
   maintain the split.

```sh
pb plan
pb plan --income 1800        # override the income base for percent_of_income
pb plan --notify             # push drift table + plan to ntfy
```

### Contribution resolution

`resolve_contribution` decides the amount, and the command **always prints the
amount and its source**:

| Config | `--income` passed? | Amount | Printed as |
|---|---|---|---|
| `percent_of_income: 25` + `income: 400` | no | 25% of 400 = $100 | `Deploying $100.00 (25% of $400.00 income (config income))` |
| `percent_of_income: 25` + `income: 400` | `--income 2000` | 25% of 2000 = $500 | `Deploying $500.00 (25% of $2,000.00 income (--income override))` |
| `contribution: 500` | any | $500 (fixed ignores `--income`) | `Deploying $500.00 (fixed $500.00)` |

`--income` must be non-negative. A fixed contribution never uses the income base.

### Output example

```text
Config: portfolio.yaml
Deploying $2,000.00 (fixed $2,000.00)
Prices:
  VTI: $359.90 (as of 2026-12-05 15:21 UTC)
  VXUS: $80.53 (as of 2026-12-05 15:21 UTC)
Drift:
  VTI 68.2% (target 70%, drift 1.8 pts — OK)
  VXUS 31.5% (target 30%, drift 1.5 pts — OK)
  Cash: 0.0% of portfolio
$743.21 of this paycheck goes to VTI (~2.1 sh) → portfolio back at 70/30.
Remaining $1,256.79: invest pro-rata (VTI $879.75, VXUS $377.04) to maintain the split.
```

Edge cases:

- **No drift / on target**: the re-balance line is skipped; the whole contribution
  goes pro-rata (maintaining the split).
- **Contribution too small** (shortfall): all of it goes to the underweights
  (pro-rata to their dollar shortfalls), and the residual drift after the
  contribution is printed instead of the restore claim:

  ```text
  $500.00 of this paycheck goes to VXUS (~6.2 sh)
  After this contribution: VTI still 20.4 pts over, VXUS 20.4 pts under.
  ```

  The `→ portfolio back at …` suffix is only printed when the post-buy portfolio
  is actually within epsilon of the targets — it's derived from the measured
  outcome, never assumed.
- **Zero contribution**: `Nothing to deploy.`

### Exit codes

| Code | Meaning |
|---|---|
| `0` | Plan printed (notification delivered if `--notify`), no drift breach. |
| `1` | Config error, contribution-resolution error (negative `--income`, missing income base), or price error (same resolution rules as `pb check`). |
| `2` | Notification error (see below). |
| `3` | Drift breach: at least one asset's **absolute** drift is ≥ `drift_threshold_points` (same rules as `pb check`). Precedence: `1` beats `3`, `2` beats `3`. |

## `pb history`

Prints the most recent check runs recorded by `pb check` in the local history
file (`~/.cache/portfolio_balancer/history.json`). Offline — no config needed,
no prices fetched.

```sh
pb history              # 10 most recent entries, newest first
pb history --last 30    # 30 entries
```

Each entry is one compact line: the UTC timestamp, then each asset's effective
weight with its signed drift in points, then the cash share. A `BREACH` marker
is appended when that run breached the drift threshold.

```text
2026-12-05T18:00:00+00:00  VTI 68.2% (-1.8)  VXUS 30.6% (+0.6)  cash 1.2%
2026-12-04T18:00:00+00:00  VTI 65.0% (-5.0)  VXUS 35.0% (+5.0)  cash 0.0%  BREACH
```

- `--last N` must be a non-negative integer (default `10`).
- No history file (or an empty one) prints `No history yet.` and exits `0`.
- The history file is capped at the 365 most recent entries; a missing or
  corrupt file is treated as empty.

### Exit codes

| Code | Meaning |
|---|---|
| `0` | History printed (or `No history yet.`). |
| `1` | Invalid `--last` (negative). |

## Notifications (ntfy)

Push the printed report to an ntfy topic. Set an optional `ntfy_topic` in the
`portfolio` section of `portfolio.yaml` (any string; anyone who knows it can read
the topic, so treat it like a capability token).

```sh
pb check --notify    # prints the report, then pushes the drift table
pb plan --notify     # prints the report, then pushes drift table + plan guidance
pb send-test-alert   # sends a short test message to verify delivery
```

The drift-table and plan blocks pushed to ntfy are the exact same text as the
terminal output.

Delivery is a plain HTTP POST to `https://ntfy.sh/<topic>` (title via the `Title`
header; no SDK, stdlib only). Failures are loud:

| Condition | Behavior |
|---|---|
| `--notify` / `send-test-alert` without `ntfy_topic` | `error: ... 'ntfy_topic' ...` on stderr, exit `2` |
| ntfy returns non-2xx or the network fails | `error: ntfy POST to <url> failed: ...` on stderr, exit `2` |
| `send-test-alert` succeeds | `Test alert sent to ntfy topic '<topic>'.`, exit `0` |

Notification failures use exit code `2`, distinguishing them from data/config
errors (exit `1`) and from drift breaches (exit `3`).
