# Portfolio Balancer — v3 Plan

v1 and v2 are done: manual `pb check` / `pb plan` / `pb paycheck`, the nightly cron
alert loop with the 14-days-or-+1pt dedupe rule, watchdog, homelab LXC deployment.
Everything today is a terminal command or a phone notification.

v3 adds a **local web UI**: `pb serve` starts a small HTTP server on a localhost port
and renders the same numbers the CLI prints — drift table, trade plan, paycheck plan,
alert state, run history — in a browser. It is a *view over the existing engine*, not
a second implementation of the math, and not a replacement for the nightly alert loop.

Same discipline as v1/v2: each milestone is small, runnable, and testable; the pure
modules stay untouched; review energy goes into the HTTP boundary, not the math.

> **Amended after M12.** Three decisions below were revisited once the UI shipped and
> turned out to be useful: the UI now writes `portfolio.yaml` through two explicit
> confirm actions, and `rebalance.py` gained one display-oriented rule. The original
> wording is kept and marked *amended* rather than rewritten, so the reasoning behind
> the no-writes stance stays readable. Multi-account isolation — the one idea from
> this plan's reactive backlog that the write access makes load-bearing — moved to
> [v4PLAN.md](v4PLAN.md).

---

## Settled decisions (do not relitigate without reason)

| Question | Decision |
|---|---|
| v3 scope | **Read-first local web UI only.** No broker API, no auth subsystem, no remote access. The nightly cron alert path is untouched — the UI reads the same state, it never replaces the alerting decision. ~~no writing `portfolio.yaml` from the UI~~ **amended:** the UI writes it through two explicit confirm actions (see *Writes from the UI*) |
| Entry point | New **`pb serve`** subcommand. `check`/`plan`/`paycheck`/`alert` stay honest CLI tools; `serve` reuses the exact same code paths (`config.load`, `drift`, `rebalance`, `state`, `history`, `alerting`) so the UI can never disagree with the terminal |
| Framework | **FastAPI + uvicorn** (ASGI, testable with `httpx`/TestClient), Jinja2 templates, **htmx for interactivity** — no JS build step, no bundler, no npm. This project has two runtime deps; a frontend toolchain would be a third world of its own |
| Binding | **`127.0.0.1` hardcoded default**, `--port` flag (default `8377`), `--host` flag documented as "you are on your own" (no auth is built; if you bind 0.0.0.0 that's a documented informed choice, not a supported config) |
| Auth | **None in v3.** Localhost-only is the security model. Tailscale/SSH-tunnel access is the user's problem and works fine with a localhost bind |
| Writes from the UI | ~~Exactly **one mutating action**~~ **amended: three mutating actions, two of which persist.** `POST /plan/paycheck` and `POST /plan/contribution` recompute and render a plan without persisting. `POST /paycheck/record` rewrites the `income:`/`cash:` lines and `POST /plan/buy/confirm` records a purchase — both through `record.py`'s line editor, the same code `pb paycheck` and `pb buy` use. Never trades, never sends ntfy, never touches state/history. Still no endpoint *deletes* anything |
| Data sources | Same files the CLI uses: `portfolio.yaml`, price cache + alert state in `~/.cache/portfolio_balancer/`, history JSON. Read on each request; no in-server cache to go stale |
| Freshness UX | Every page shows price **as-of timestamps** and a STALE badge when the cache is stale — same honesty rule as `pb check` |
| Layout | Pages: **Dashboard** (drift table + worst-breach summary), **Plan** (rebalance lines with dollars + share parentheticals), **Paycheck** (income input → two-line plan), **Alerts** (alert state per asset + last-alerted/dedupe reasons), **History** (recent runs incl. error-status records) |
| Testing | Route logic tested with FastAPI's TestClient against a **fixture portfolio.yaml and a fake clock/injected price fetcher** — same injection seams the CLI already uses. Templates are dumb; assertions are on status + key substrings, not HTML snapshots |

### The v3 headline

`pb serve` on the homelab box (or locally), browser pointed at `http://<box>:8377`:

1. **Dashboard** — total value, per-asset target vs actual, absolute drift, threshold,
   breach badges, price as-of times, STALE markers.
2. **Plan** — the paycheck's full deployment: re-balance line + remainder line, in
   dollars with parenthetical share counts. Identical numbers to `pb plan`.
3. **Paycheck** — income override box → recomputed two-line plan. *(amended: no
   longer the only POST — the Plan page also previews and records a purchase, and
   the Paycheck page can record the paycheck into `portfolio.yaml`.)*
4. **Alerts** — per-asset alert-state records, what `should_alert` would decide right
   now and why (never-alerted / expired / grew-+1pt / suppressed), i.e. the
   `pb alert --dry-run` story as a page.
5. **History** — the last N runs, including error records.

Edge cases:
- **Stale or missing price cache**: Dashboard renders with the STALE badge and the
  last-known prices; never a 500. Missing config → a clear one-page error, not a stack
  trace.
- **Port already in use**: `pb serve` fails loudly with the port in the message
  (fail-loudly like everything else in this project).
- **Concurrent cron + UI**: ~~no locking needed because v3 has no writes~~
  **amended — this premise no longer holds.** The nightly `pb alert` path reads
  `portfolio.yaml` while a browser POST can rewrite it. The window is small (the
  edit is a read-validate-write of a few hundred bytes, and `os.replace` is
  atomic, so a reader sees either the old or the new file, never a partial one)
  and the cron job only *reads* the config, so the worst case is a nightly run
  computing against a slightly stale snapshot. Accepted, not solved: if the UI
  ever grows a second writer or the cron path starts writing, this needs real
  locking.

---

## Architecture delta

```
src/portfolio_balancer/
├── web/
│   ├── __init__.py
│   ├── app.py          # NEW: FastAPI app factory — create_app(config_path, now, prices)
│   │                   #        all injection seams passed in; no module-level singletons
│   ├── routes.py       # NEW: dashboard / plan / paycheck / alerts / history routes,
│   │                   #        thin glue: load -> pure module -> render context
│   └── templates/      # NEW: Jinja2 — base + 5 pages, htmx <script> only
├── cli.py              # EXTEND: `pb serve` subcommand (--host, --port), starts uvicorn
├── drift.py rebalance.py alerting.py state.py history.py config.py prices.py
│                       # UNCHANGED by v3 — zero new math. If a page needs a number
│                       # the CLI can't compute, that's a smell: fix the shared module
│                       # instead. (Post-v3: rebalance.py gained DUST_SHARE_THRESHOLD,
│                       # which folds sub-0.1-share buys into the pro-rata line — a
│                       # display rule shared by the CLI and the UI, not new math.)
```

`web/` is the only new review surface. The rule that keeps v3 honest: **every number on
a page must come from the same function call the CLI makes** — if a template ever needs
arithmetic, that arithmetic moves into a tested pure function.

New runtime deps: `fastapi`, `uvicorn`, `jinja2` (htmx is one `<script src>` from a CDN
or vendored as a single file — vendored, so the UI works on an offline LAN box).

---

## Milestones (each ends with something runnable)

### M9 — Web skeleton + Dashboard (read-only)
- `pb serve` boots uvicorn on 127.0.0.1:8377; `create_app` takes config path + injected
  clock + injected price fetcher so tests never touch yfinance.
- Dashboard route + template: drift table, breach badges, as-of timestamps, STALE badge.
- TestClient tests: fixture portfolio renders expected drift numbers (reuse the
  hand-computed cases from the drift tests); missing config → clear error page;
  stale cache → STALE badge present.
- ✅ Done when: `pb serve` + browser shows the real portfolio, drift numbers match
  `pb check` exactly, pytest green.

### M10 — Plan + Paycheck pages
- Plan page renders the rebalance + remainder lines via `rebalance.py` (same call
  `pb plan` makes).
- Paycheck page: form → `POST /plan/paycheck` → recomputed plan with the entered
  income; nothing persisted; income shown with "amount used" honesty line.
- Tests: POST with override matches the CLI's `--income` math for the same fixture.
- ✅ Done when: paycheck page numbers match `pb plan --income X` for several X,
  including a shortfall case.

### M11 — Alerts + History pages
- Alerts page: alert-state records + live `should_alert` verdict per asset with the
  reason string (never-alerted / expired / grew / suppressed) — the dry-run story.
- History page: last N runs, error-status records visibly distinct.
- ✅ Done when: hand-editing a fake state file (same drill as M7) flips the Alerts
  page verdicts, and history matches `pb history`.

### M12 — Homelab serve + docs
- Optional second systemd unit (or the deploy runbook gains a section): `pb serve`
  as a long-running process on the LXC, localhost bind, reachable via SSH tunnel.
- `docs/web-ui.md` + README section; `pb serve --help` states the no-auth/localhost
  model explicitly.
- ✅ Done when: running on the homelab box, the UI is reachable from the laptop via
  `ssh -L` and agrees with the nightly cron's view of the world.

---

## Reactive backlog (pinned triggers, not built)

| Item | Promote when | Shape |
|---|---|---|
| Remote access (Tailscale Funnel, reverse proxy + auth) | You want the UI off the LAN | v3's no-auth stance makes this a real design conversation — likely out of the box only, or behind Tailscale ACLs |
| ~~Write access to `portfolio.yaml` from the UI~~ **BUILT AHEAD OF ITS TRIGGER** | Manual YAML edits start hurting (same trigger as broker import) | Shipped as Record paycheck + Buy from cash. Built on `record.py`'s existing line editor rather than a new `config.py` path; the atomic write and backup from this row landed later. **Broker CSV import is still not built** — it was meant to ship together with this |
| Drift history charts | More than ~2 assets and you want to *see* drift over time | History JSON already records runs; charting is a template concern |
| Multi-portfolio support | A second `portfolio.yaml` exists | `--config` flag threading + a portfolio picker; v3's app factory makes this cheap |
| Native desktop app (window, tray, offline) | The browser tab bothers you enough to package it | That's **v4** — see [v4PLAN.md](v4PLAN.md) |

---

## AI-assistance workflow per milestone

Same as v1/v2: smallest diff first; TestClient tests alongside each route; **zero new
math** — if a milestone adds a calculation, stop and move it into a pure module with
tests first. Review energy on `web/routes.py` (the boundary), templates stay dumb.