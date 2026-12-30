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

A re-balance buy worth less than `0.1` shares (`rebalance.DUST_SHARE_THRESHOLD`)
is too small to place as an order, so it never gets a line of its own: its dollars
are folded into the remainder line instead. A near-on-target portfolio therefore
prints one actionable pro-rata line rather than a `$0.08 of this paycheck goes to
VXUS (~0.0 sh)` line. The two lines always sum to the contribution.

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
- **Dust-sized restore buy** (under `0.1` shares): folded into the pro-rata line,
  so only the remainder line prints:

  ```text
  Remaining $400.00: invest pro-rata (VTI $280.00 (~0.8 sh), VXUS $120.00 (~1.5 sh)) to maintain the split.
  ```

  A ticker with no usable price is never folded — its share count cannot be
  measured — and the shortfall case below does not fold at all.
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

## `pb paycheck`

One-paycheck run: prints the plan exactly like `pb plan`, but the contribution is
`percent_of_income`% of the **command-line amount** instead of the config's income
base. After the plan prints, it offers to persist that amount as the config's
`income` so the next plain `pb plan` uses it, and adds the amount to the config's
`cash:` line when the file has one.

```sh
pb paycheck 2000
pb paycheck 2000 --notify
```

- The amount must be a positive number.
- The config must use a `percent_of_income` contribution; a fixed `contribution`
  config is rejected (`error: pb paycheck requires 'percent_of_income' ...`).
- Output is otherwise identical to `pb plan`; the contribution line shows the CLI
  amount as the source:
  `Deploying $500.00 (25% of $2,000.00 income (--income override))`.

### Income persistence prompt

Only after the plan actually printed (exit codes 0/2/3 — never on a hard failure),
the command asks:

```text
Set income in portfolio.yaml to $2,000.00? [y/N]
```

- `y`/`yes`: the `income:` line in the config is rewritten in place (line-based,
  comments and layout preserved), then `Updated income in portfolio.yaml to
  $2,000.00.` prints. The paycheck amount is then **added to the `cash:` line**
  when the file has one (same line-based edit; `pb buy` does the reverse), and
  `Cash: $1,000.00 → $3,000.00` prints; with no `cash:` line, cash is left alone.
- Any other answer, EOF, or Ctrl-C (including non-interactive runs like cron or
  piped stdin) skips the update silently.
- Both writes go through `record.py`'s atomic writer: temp file in the same
  directory, fsync, `os.replace`, with a rolling `portfolio.yaml.bak` of the
  previous contents. The income edit and the cash edit are two separate atomic
  writes, not one transaction — a crash between them leaves income updated and cash
  not, which the warnings above report. See [`pb buy`](#pb-buy) for the details.
- A failed save prints `warning: could not update income in ...` on stderr and
  never changes the exit code — the plan itself already printed. A failed cash
  edit warns the same way (`warning: could not update cash in ...`) and never
  changes the exit code, even though the income line was already updated.

### Exit codes

| Code | Meaning |
|---|---|
| `0` | Plan printed (notification delivered if `--notify`), no drift breach. |
| `1` | Non-positive amount, config error, config without `percent_of_income`, or price error (same resolution rules as `pb check`). The income prompt is never reached. |
| `2` | Notification error (see below). |
| `3` | Drift breach (same rules as `pb plan`). The income prompt still runs. |

## `pb history`

Prints the most recent check runs recorded by `pb check` in the local history
file (`~/.cache/portfolio_balancer/history.json`). Offline — no config needed,
no prices fetched. (`pb alert` appends to the same file with a `status` key —
see the `pb alert` section below.)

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

## `pb buy`

Records a trade you already made: fetches the ticker's price, converts dollars
into shares, and edits `portfolio.yaml` in place. No broker connection — the YAML
is the ledger.

```sh
pb buy VTI 250
```

```text
Prices:
  VTI: $220.10 (as of 2026-12-06 21:51 UTC)
Bought $250.00 of VTI at $220.10/share → +1.136 shares (new total: 7.565)
Cash: $1,000.00 → $750.00
```

- The amount must be a positive dollar amount; the ticker must appear in `targets`.
- The price comes from the same source as `pb check`: a fresh yfinance fetch with
  fallback to the local cache (marked `stale` when used). A ticker with no price
  at all is a hard error.
- What gets edited (in `src/portfolio_balancer/record.py`, line-based so comments
  and layout survive; no new dependencies):
  - the ticker's line under `positions` (or `holdings`) grows by
    `amount / price`, rounded to three decimals; a ticker with no line yet is
    added to the block;
  - the `cash:` line shrinks by the dollar amount when the file has one (the buy
    fails if that would make cash negative); with no `cash:` line, cash is left
    alone.
- The edited file is re-validated before it is written. Structures the editor
  cannot handle safely (e.g. inline `positions: {VTI: 6}`) are an explicit error,
  never a silent rewrite.
- **The write is atomic and leaves a backup.** `record.py` is the only code path
  that rewrites `portfolio.yaml`, so it writes the new contents to a temp file in
  the same directory, fsyncs, and `os.replace`s it over the target — a crash mid-write
  leaves either the old file or the new one, never a truncated config. Before that,
  the previous contents are copied to `portfolio.yaml.bak` (one rolling generation,
  permissions matched to the source). Restore with
  `cp portfolio.yaml.bak portfolio.yaml`. `*.bak` is gitignored.

  Validation runs before any of this, so a rejected edit — cash too low, or a file
  shape the editor refuses — writes neither the config nor the backup.

### Exit codes

| Code | Meaning |
|---|---|
| `0` | Purchase recorded, config edited and re-validated. |
| `1` | Non-positive or non-finite amount, config error, ticker not in `targets`, or no price available (fresh or cached). The config file is left untouched. |

## `pb alert`

The nightly drift check: sends at most one ntfy message when a breach earns it,
and stays silent otherwise. Unlike `check`/`plan`, a successful run never exits
`3` — alerting is the job, not a side effect.

An asset alerts when its **absolute** drift is at or past `drift_threshold_points`
and one of (see `alerting.py`): it has never alerted before; at least 14 days have
passed since its last alert; or its drift grew by at least 1 point since the drift
recorded at the last alert. The ntfy priority scales with the worst firing breach
(3/4/5 at 1x/2x/3x the threshold).

```sh
pb alert                          # fetch prices, check breaches, send at most one ntfy alert
pb alert --dry-run                # print per-asset ALERT/suppress decisions; send nothing, write no alert state (a fresh price fetch still refreshes the price cache)
pb alert --alert-state PATH       # use a different alert-state file for this run only
pb alert state-create             # seed the alert-state file with an empty {} if missing; existing file left untouched
pb alert state-create --alert-state PATH # seed a different alert-state file
```

- Alert-state records live in `~/.cache/portfolio_balancer/alert_state.json` and
  are written only after a successful send, so a failed delivery retries the next
  night. The file must be seeded once before the first run (`pb alert
  state-create`): a missing or corrupt file is a loud exit-`1` error, never a
  silent "never alerted" reset. Full lifecycle: [alert-state.md](alert-state.md).
- `pb alert state-create` is the supported seeder and is **idempotent**: if the
  target file already exists it is left completely untouched, prints
  `alert state already exists: <path>`, and exits `0`; otherwise it creates the
  parent directories, writes an empty state `{}` (same format as any other
  writer), prints `alert state created: <path>`, and exits `0`. Pure local
  operation — no config, no network, no prices, no history, no ntfy; it works
  with no `portfolio.yaml` present. On error it prints `error: <reason>` on
  stderr and exits `1`. The legacy manual `echo '{}'` seed still works, but the
  command is the supported way; `deploy/bootstrap.sh` runs it automatically.
- The message body is the drift table plus a trade-plan summary; every non-dry-run
  appends one record to the history file with a `status` key (`ok`/`error`).
- A firing alert needs `ntfy_topic` in the config; `pb alert --dry-run` works
  without it.

### Exit codes

| Code | Meaning |
|---|---|
| `0` | Any successful run — no breach, breaches suppressed by dedupe, or an alert sent. |
| `1` | Config error, price error (same resolution rules as `pb check`), or an alert-state file error. The reason is printed to stderr. |
| `2` | A firing alert with no `ntfy_topic` configured, or the ntfy POST failed. |

Never exits `3`: a fired or suppressed alert is a successful run.

`pb alert state-create` exits `0` (seeded, or already existed and was left
untouched) or `1` (error, reason on stderr — including a non-file at the
target path); on valid invocations it never exits `2` or `3` (malformed
flags still exit `2` via argparse, as everywhere in the CLI).

## `pb watchdog`

The safety net for the nightly `pb alert` job. Cron swallows exit codes, so
a nightly job that stops recording successful runs — price failures, corrupt
alert state, a missing `ntfy_topic`, failed deliveries, failed `git pull`s —
is otherwise silent. `pb watchdog` reads the local history file and decides,
from the newest successful run, whether the nightly job has gone quiet for
too long:
due when the newest successful run is at least **3 days** old (entries with
`status: error` never count; legacy `pb check` entries without a `status` key
do), or when no successful run is recorded at all. When due, it sends one
ntfy message at priority 4; when not due, it prints a status line and exits.

```sh
pb watchdog           # send at most one ntfy ping when the job has been silent
pb watchdog --dry-run # print exactly what would happen and why; send nothing
```

- The watchdog **never appends to the history file** — a self-recorded `ok`
  entry would reset the last-successful-run clock and silence the watchdog
  forever. It only reads history.
- No dedupe state: if the job stays broken, the daily cron line re-pings
  every night — that is the intended behavior.
- A firing ping needs `ntfy_topic` in the config; `--dry-run` works without
  it.
- Two failure modes are out of reach by construction: a **bad config** (the
  `ntfy_topic` lives in the config that failed to parse, so the watchdog
  exits 1 without pinging — though `pb alert` still records the failure as a
  `status: error` history entry) and a **dead host** (a watchdog cron line
  on the same machine as the nightly job dies with it). See
  `docs/deployment.md` §4.

### Exit codes

| Code | Meaning |
|---|---|
| `0` | Any successful run — not due, due-and-sent, or due-but-dry-run. |
| `1` | Config error. The reason is printed to stderr. |
| `2` | A due watchdog with no `ntfy_topic` configured, or the ntfy POST failed. |

## `pb serve`

Serves a local web view of the portfolio (dashboard, plan, paycheck, alerts,
history) over the same engine as the CLI. Most of it is read-only, but two
explicit confirm actions write `portfolio.yaml`. See
[docs/web-ui.md](web-ui.md) for the full page tour and security model.

```sh
uv run pb serve                    # 127.0.0.1:8377

```

| Option | Default | Description |
|---|---|---|
| `--host HOST` | `127.0.0.1` | Address to bind. The UI has **no authentication**; localhost-only binding is the security model. Binding elsewhere exposes the UI to the network at your own risk. |
| `--port PORT` | `8377` | Port to serve on. |

`--port` must be between 1 and 65535; an out-of-range value is rejected with
`error: --port must be between 1 and 65535` and exit `1`.

Before starting uvicorn, `pb serve` trial-binds the socket; if the bind fails
it prints `error: cannot serve on <host>:<port> — address already in use` to
stderr and exits `1`. The bind catches **any** `OSError`, so the same message
also covers a privileged port (`EACCES`) or an unresolvable `--host` — an
address already in use is the most common cause, but not the only one. The UI
never writes to `portfolio.yaml`, the history file, or the alert-state file —
the only write any request performs is refreshing the local price cache.

### Exit codes

| Code | Meaning |
|---|---|
| `0` | The server started and ran (uvicorn foreground; Ctrl-C to stop). |
| `1` | Invalid `--port` (outside 1–65535), or trial-bind failed — most commonly the address is already in use (any bind `OSError` prints the same message, e.g. a privileged port or unresolvable host). |

## `pb gui`

Opens the same web view as `pb serve` in a native desktop window (pywebview
on the system GTK/WebKit2GTK). Picks a free loopback port, serves the app
in-process on `127.0.0.1`, and shuts the server down cleanly when the window
closes. Needs a desktop session and the desktop extra
(`uv sync --group desktop`); missing WebKit2GTK or pywebview fails loudly
with the package names to install. See [docs/desktop.md](desktop.md) for the
AppImage shape and its bundled GTK bindings (issue #53).

```sh
uv sync --group desktop
uv run pb gui                 # opens the window
uv run pb gui --self-test     # headless: boot server, probe /healthz, exit 0/1
```

`--config PATH` selects a portfolio file. By default, CLI and GUI look for
`portfolio.yaml` in the current directory, then
`~/.config/portfolio_balancer/portfolio.yaml`. If neither exists, the GUI
shows first-run setup; the form creates a validated config without replacing
an existing file. See [docs/desktop.md](desktop.md) for AppImage details and
its bundled GTK bindings (issue #53).

A second instance reads the single-instance lock in
`~/.cache/portfolio_balancer/gui.lock`, prints the running instance's URL,
and exits `0` — it never double-binds. Exit `0` there is deliberate (issue
#52): finding a running instance is not an error, so scripts should match the
`already running` line rather than rely on a distinct exit code. A stale lock
from a crashed instance is taken over on the next launch.

### Exit codes

| Code | Meaning |
|---|---|
| `0` | Window closed cleanly, or an instance was already running. |
| `1` | Missing display, desktop dependency, or failed `/healthz` probe. |

## Notifications (ntfy)

Push the printed report to an ntfy topic. Set an optional `ntfy_topic` in the
`portfolio` section of `portfolio.yaml` (URL-safe characters only — letters,
digits, `-`, `.`, `_`, `~`; anyone who knows the topic can read it, so treat it
like a capability token). A topic with other characters is a config error
(exit `1`).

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
uv run pb serve --host 0.0.0.0 --port 9000