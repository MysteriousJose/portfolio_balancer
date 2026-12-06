# CLI reference

`pb` is the console script installed by this package (`pb = portfolio_balancer.cli:main`).

## Global options

| Option | Description |
|---|---|
| `--config PATH` | Path to the portfolio config file. Default: `portfolio.yaml` in the current directory. Accepted both before and after the subcommand; an explicit flag on the subcommand wins. |

## `pb check`

Loads and validates the config, fetches current prices for the configured tickers,
and prints a summary plus a price table.

```sh
pb check
pb check --config ~/my-portfolio.yaml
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
```

- The config block echoes the validated targets, drift threshold, and contribution
  default exactly as configured (a fixed dollar amount prints as
  `fixed $500.00`; a percentage-of-income model prints as
  `25% of $400.00 income`).
- Every price line carries an as-of timestamp (UTC). A price served from the local
  cache because the live fetch failed is explicitly marked:
  `VTI: $355.00 (stale, cached from 2026-12-04 21:07 UTC)`.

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
| `0` | Config loaded and every ticker resolved a price (fresh or cached). |
| `1` | Config error (missing file, invalid YAML, failed validation) **or** price error: at least one ticker has neither a fresh nor a cached price. The reason is printed to stderr, e.g. `error: No price available for: VXUS — price fetch failed and no cached price exists. ...` |

M5 will make exit codes breach-aware (nonzero on drift breach); today `0` simply
means "the check ran and had data".

## Notifications (ntfy)

Push the printed report to an ntfy topic. Set an optional `ntfy_topic` in the
`portfolio` section of `portfolio.yaml` (any string; anyone who knows it can read
the topic, so treat it like a capability token).

```sh
pb check --notify    # prints the report, then pushes the drift table
pb plan --notify     # prints the report, then pushes drift table + plan guidance
pb send-test-alert   # sends a short test message to verify delivery
```

Delivery is a plain HTTP POST to `https://ntfy.sh/<topic>` (title via the `Title`
header; no SDK, stdlib only). Failures are loud:

| Condition | Behavior |
|---|---|
| `--notify` / `send-test-alert` without `ntfy_topic` | `error: ... 'ntfy_topic' ...` on stderr, exit `2` |
| ntfy returns non-2xx or the network fails | `error: ntfy POST to <url> failed: ...` on stderr, exit `2` |
| `send-test-alert` succeeds | `Test alert sent to ntfy topic '<topic>'.`, exit `0` |

Notification failures use exit code `2`, distinguishing them from data/config
errors (exit `1`).

## Planned commands (not built yet)

| Command | Milestone | Purpose |
|---|---|---|
| `pb plan [--income N]` | M3 | Two-line contribution guidance: re-balance line + pro-rata remainder line, dollars primary with share counts parenthetical. |