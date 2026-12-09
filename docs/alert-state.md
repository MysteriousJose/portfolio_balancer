# Alert state

What the alert-state file is, how it gets created, and what it drives. Implemented
in `src/portfolio_balancer/alerting.py` (the dedupe math plus the JSON storage
helpers); the writers are `pb alert` in `cli.py` (on send, milestones M6/M7) and
`pb alert state-create` (the idempotent first seed). The
command-level contract (flags, exit codes, message format) lives in
[cli.md](cli.md) §`pb alert`; this doc covers the state itself.

## What it does

The alert-state file is the **dedupe memory** for the nightly `pb alert` job: one
record per asset that has ever earned an alert. For each breached asset,
`alerting.should_alert` consults its record and fires the alert when the absolute
drift is at or past `drift_threshold_points` **and** one of:

- there is **no record** for the ticker (never alerted before) → fire;
- at least `RE_ALERT_INTERVAL` (**14 days**) has passed since `alerted_at` → fire;
- the current absolute drift grew by at least `DRIFT_GROWTH_TRIGGER_POINTS`
  (**1.0 pt**) since the `drift_points` recorded at the last alert → fire;
- otherwise the breach is **suppressed** (a suppressed alert is still a
  successful run, exit `0`).

Each record is a frozen `AlertRecord` dataclass:

| Field | Meaning |
|---|---|
| `drift_points` | Absolute drift (points) at the moment the alert fired — the baseline the +1-point re-alert rule measures growth against. |
| `alerted_at` | ISO-8601 timestamp of the send. Naive timestamps are resolved as UTC (`_as_utc`), so the file stays correct across clock-tz changes. |

The state influences **only whether an ntfy message goes out**. It never changes
the drift math, the printed report, or the exit code of a run.

## Where it lives

Default path: `~/.cache/portfolio_balancer/alert_state.json`
(`alerting.DEFAULT_ALERT_STATE_PATH`). `pb alert --alert-state PATH` overrides it
for one run (tests use this to point the whole flow at fake state). Plain,
hand-inspectable JSON — one entry per previously-alerted ticker:

```json
{
  "VTI": {"drift_points": 6.0, "alerted_at": "2026-12-05T22:00:03+00:00"},
  "VXUS": {"drift_points": 4.2, "alerted_at": "2026-11-28T22:00:01+00:00"}
}
```

## How it is created

1. **The first seed is `pb alert state-create`.** A *missing* file is a hard
   error for `pb alert` itself — it prints `error: Cannot read alert state …`
   and exits `1`. It is deliberately never treated as "never alerted": a
   silently-reset state would either re-ping every breached asset every night
   or, worse, mask the reset. Seed the file once before the first real run:

   ```sh
   pb alert state-create
   ```

   The command is idempotent: it creates parent dirs, writes an empty state
   `{}`, and leaves an existing file completely untouched. `deploy/bootstrap.sh`
   runs it automatically during LXC setup, so a bootstrapped box is already
   seeded. (The legacy manual `mkdir -p ~/.cache/portfolio_balancer &&
   echo '{}' > ~/.cache/portfolio_balancer/alert_state.json` still works, but
   the command is the supported way.) `pb alert --dry-run` reads the state too,
   so even the dry run needs the seed first.
2. **After that, `pb alert` writes it — on send only.** When an alert fires and
   the ntfy POST *succeeds*, `save_alert_state` rewrites the whole file with a
   fresh `AlertRecord` (current absolute drift + the send timestamp) for every
   firing asset. The parent directory is created if needed. Consequences of
   write-on-send:
   - a **failed delivery** (missing `ntfy_topic`, ntfy POST error) or a failed
     state write leaves the records untouched, so the breach re-alerts the next
     night — the dedupe clock only advances on actual delivery;
   - **suppressed** assets keep their old records verbatim;
   - `--dry-run` never writes (a fresh price fetch still refreshes the price
     cache, nothing else).
3. **Nothing else touches it.** `pb check`/`plan`/`watchdog` neither read nor
   write it; the history file (`history.json`) is an append-only audit log and
   is *not* the source of truth for dedupe (pinned in v2PLAN.md).

There is no pruning: if you remove a ticker from `targets`, its stale record
just sits there harmlessly. Delete its key by hand if you care.

## Failure modes

| Situation | Result |
|---|---|
| File missing | `AlertStateError` → `pb alert` exits `1` (`error: Cannot read alert state …` on stderr); non-dry-run appends one `status: "error"` history entry. |
| Corrupt JSON, non-object top level, or a malformed record (non-numeric `drift_points` — booleans rejected — missing fields, unparseable `alerted_at`) | Same exit `1` with `error: Corrupt alert state …` naming the offending entry. One bad record fails the whole load; there is no partial trust. |
| Alert sent but state write fails | Exit `1`; the alert already went out, but the records did not advance, so the same breach re-alerts next night. |

Rationale for the loud failure (vs. the price cache, which silently tolerates a
missing/corrupt file): a wrong `--alert-state` path must not quietly mean
"never alerted" — that spams the phone every night.

## Reset & recovery

- **Force one asset to re-alert:** delete its key from the JSON. The next
  breaching run treats it as never-alerted and fires.
- **Full reset:** replace the file contents with `{}`. Every currently-breaching
  asset re-alerts on the next run (the intended post-recovery behavior).
- **After a box rebuild:** restore the file from the state backup (see
  [deployment.md](deployment.md) §7); if the backup is gone, re-seed with
  `pb alert state-create` (equivalent to `{}`)
  and expect a one-night re-alert wave for anything still breaching.

## Tests

`tests/test_alerting.py` covers load/save round-trips, the on-disk JSON shape,
and every corrupt/missing rejection path; `tests/test_cli.py` covers
write-on-send, the `--alert-state` override (including "the override must exist
too"), suppressed assets keeping old records, and dry-run write-freedom.