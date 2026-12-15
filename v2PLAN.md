# Portfolio Balancer — v2 Plan

v1 is done: manual `pb check` / `pb plan`, ntfy push on demand, cron-friendly exit codes.
v2 makes the nightly loop real — a homelab cron that runs the check, applies the dedupe
rule, and only pings the phone when the breach actually matters. Everything else from
the v1 backlog stays reactive: promoted only when its trigger condition occurs.

v3 (localhost web UI) and v4 (AppImage desktop app) are planned in
[v3PLAN.md](v3PLAN.md) and [v4PLAN.md](v4PLAN.md).

Decided via design interview; all decisions below are settled. Same discipline as v1:
each milestone is small, runnable, and testable; review energy goes into the math.

---

## Settled decisions (do not relitigate without reason)

| Question | Decision |
|---|---|
| v2 scope | **Nightly cron + real alerting only.** Broker holdings import, relative drift, Stooq fallback, dividend/tax-lot handling all stay in the reactive backlog |
| Alert command | New **`pb alert`** subcommand: drift table + trade plan summary, dedupe gate, scaled ntfy priority. `check`/`plan` stay honest manual tools |
| Dedupe rule | Re-alert the same breach at most every **14 days**, *or* immediately if drift grows **≥ 1 point** since the last alert for that asset (pinned in v1 PLAN) |
| Alert state | Tiny JSON file, same dumb pattern as `state.py`, one record per breached asset, in `~/.cache/portfolio_balancer/`. The history log stays an append-only record, **not** the source of truth for dedupe |
| Dedupe logic | Pure function over `(state, current_drift, now)` with an **injected clock**; tests first, like `drift.py`/`rebalance.py` |
| ntfy priority | **3 / 4 / 5 at 1× / 2× / 3× the drift threshold**, driven by the worst asset's absolute drift |
| Alert message | Per-asset drift table + trade plan summary (title + body), per v1 PLAN's pinned policy |
| Failure policy | **Quiet on failure**: failed runs append to `pb history` with an error status and exit nonzero; cron swallows it. Watchdog ("alert if no successful run in 3 days") is built as `pb watchdog` |
| `pb alert` exit code | **0 on any successful run**, breach or not — alerting is its job. (Unlike `check`/`plan`, which exit 3 on breach.) Nonzero only on errors |
| Schedule | **22:00 UTC fixed, year-round** — after close in both seasons, yfinance daily bars settled, zero DST logic |
| Runtime | **Persistent Proxmox LXC** (Debian 12 template), single-purpose box. `crontab` entry: `git pull && uv run pb alert` |
| Repo sync | ~~Homelab pulls from the existing Gitea remote via a **read-only deploy key**, not a personal SSH identity~~ **SUPERSEDED** (issue #35): the repo is mirrored publicly on GitHub; the box clones/pulls over anonymous HTTPS, no credentials on the box (private remote still possible via `PB_REPO_URL`; see docs/deployment.md §1) |
| Deployment | No deploy tooling: `uv` bootstraps its own Python 3.11+; one setup script for the LXC, then cron does the rest |
| State path override | `--alert-state PATH` flag on `pb alert` (plus injectable clock) so the full nightly flow is testable against fake state |

### Alert flow (the v2 headline)

Cron fires `pb alert` at 22:00 UTC nightly. The command:

1. Fetches prices (falls back to cache, marks stale, per v1 `state.py`).
2. Computes drift; finds breached assets (absolute drift ≥ threshold).
3. For each breach, consults the alert-state JSON:
   - never alerted → alert;
   - last alert > 14 days ago → alert;
   - drift grew ≥ 1 pt since last alert → alert;
   - otherwise → suppress, no ping.
4. If anything fires: one ntfy message (drift table + plan summary), priority from the
   worst breach (3/4/5 at 1×/2×/3× threshold). Alert state updated on send only.
5. If nothing fires: exit 0, silence. History gets the run record either way.

Edge cases:
- **Stale prices at alert time**: proceed but mark the message "STALE (as-of <date>)" —
  a possibly-outdated breach alert beats silence; the user can re-run manually.
- **Multiple assets breaching**: one message covers all; state records each asset
  separately (dedupe is per-asset, message is per-run).
- **ntfy delivery fails**: error status in history, exit nonzero, cron swallows. No
  retry loop — next night is the retry.

---

## Architecture delta

```
src/portfolio_balancer/
├── alerting.py     # NEW: pure dedupe decision (state, drift, now) -> per-asset alert?
│                   #        + priority mapping (threshold multiples -> 3/4/5). No I/O.
├── state.py        # EXTEND: alert-state JSON alongside prices.json
│                   #        (load/save; same dumb pattern, same failure mode;
│                   #         as implemented, the helpers live in alerting.py)
├── history.py      # EXTEND: error-status run records (already append-only)
├── notify.py       # UNCHANGED: priority already an injectable parameter
└── cli.py          # EXTEND: `pb alert` subcommand, --alert-state override,
                    #         injectable now for tests; exit 0 on successful run
```

`alerting.py` is where review energy goes — it's the v2 "money" module: a wrong dedupe
decision means either phone-spam or a breach that silently goes unaddressed for weeks.
It takes plain data in, returns plain decisions out; all I/O stays in `cli.py`.

---

## Milestones (each ends with something runnable)

### M6 — Alerting math (the heart — tests first)
- `alerting.py`: pure `should_alert(asset_state, current_drift_points, threshold, now)`
  implementing the 14-days-or-+1pt rule, and `priority_for(worst_drift, threshold)`
  mapping to 3/4/5 at 1×/2×/3×.
- Tests before implementation: never-alerted, fresh-alert suppression, 14-day expiry,
  +1pt re-alert trigger, boundary cases (exactly 14 days, exactly +1pt), priority
  boundaries (exactly 2×, 2.9×, 3×).
- Alert-state JSON load/save in `state.py` (or `alerting.py`-local storage helper):
  corrupt/missing file fails loudly like the price cache.
- ✅ Done when: pytest green, `alerting.py` fully unit-tested, no CLI yet.

### M7 — `pb alert` command
- Wire the pure logic to real I/O: fetch prices, compute drift, consult state, push
  via `notify.py` with scaled priority, update state on send, append history
  (including error-status records for failed fetches/notifications).
- `--alert-state PATH` override; clock injected at the CLI boundary.
- `pb alert --dry-run`: print exactly what would/wouldn't alert and why, send nothing
  — the manual rehearsal tool.
- ✅ Done when: `pb alert` against real config fires/suppresses correctly (verify by
  hand-editing a fake `--alert-state` file), `pb send-test-alert` still works, exit
  codes behave per the table above.

### M8 — Homelab deployment
- Proxmox LXC (Debian 12): create, install `uv`, clone repo with a **read-only deploy
  key** to Gitea, one smoke run of `pb alert` by hand.
  *(SUPERSEDED — issue #35: the box clones/pulls from the public GitHub mirror over
  anonymous HTTPS, no deploy key; see docs/deployment.md §1.)*
- `crontab`: `22:00 UTC nightly — cd <repo> && git pull && uv run pb alert`
  (cron swallows exit codes; no MAILTO).
- A checked-in `deploy/` script or documented runbook so the LXC is reproducible from
  zero — the box is disposable in principle even if it's persistent in practice.
- ✅ Done when: unattended, it alerts correctly for a week (or stays correctly quiet).

---

## Reactive backlog (pinned triggers, not built)

| Item | Promote when | Shape |
|---|---|---|
| ~~Watchdog alert~~ **(built)** | ~~History shows no successful run in ≥ 3 days~~ | Done: `pb watchdog` + the commented 22:30 UTC cron line (docs/deployment.md §4) |
| Ephemeral LXC (fun refactor) | Nightly job proven stable and you want the idle-RAM back | Host script: `pct create` from pre-baked template (uv + repo + deps cached) → run → `pct push`/`pull` alert state back to host → `pct destroy`. Contained; nothing in v2 blocks it |
| Broker holdings import | Manual YAML edits start hurting | `pb import <csv>`, dry-run + diff, rewrites `positions`. No API/auth subsystem |
| Stooq price fallback | Yahoo flakes are observed (fetch failures / stale fallbacks) | Small `prices.py` swap behind the same seam |
| Relative drift | Target allocations under ~5% appear | Design then, with a real case in hand |
| Dividends / tax-lot selling | They become real money | Out of scope until then |

---

## AI-assistance workflow per milestone

Same as v1: smallest diff first; **tests before implementation** for M6 (the dedupe
rule encodes requirements — review the test cases yourself); review energy concentrated
on `alerting.py`; `notify.py` and `prices.py` stay dumb and swappable.