# Portfolio Balancer — v4 Plan

v1–v3: CLI tools, nightly cron alerting on the homelab LXC, and a localhost web UI
(`pb serve`). v4 makes the thing **installable as a desktop app**: one downloadable
**AppImage** that a non-terminal user can double-click, with the portfolio editor,
drift dashboard, and plan views in a real window.

The load-bearing idea: **v4 does not rewrite v3's UI.** The app is a thin native shell
that embeds the same FastAPI app (or, fallback, launches it as a local server and opens
a webview on it) and bundles the whole Python engine with it. One codebase, one math
engine, three shapes: CLI, server, app.

Same discipline as v1–v3: each milestone is small, runnable, and testable; the pure
modules stay untouched; review energy goes into the packaging, which is where the
surprises live.

---

## Settled decisions (do not relitigate without reason)

| Question | Decision |
|---|---|
| v4 scope | **Desktop distribution only.** New features are limited to what the app shape needs (first-run experience, config location discovery, single-instance behavior). The homelab cron path and the web UI are untouched |
| Packaging target | **AppImage (x86_64 Linux) is the v4 deliverable.** Flatpak is a pinned-backlog item, not a milestone; Windows/macOS are explicitly out until someone asks |
| GUI toolkit | **pywebview** (single dependency, uses the system GTK/WebKit2GTK webview on Linux) wrapping the **v3 FastAPI app** served in-process on a random localhost port. No PyQt/PySide, no Electron, no Tauri/Rust, no npm. The UI investment made in v3 is reused verbatim |
| Why not Qt | A native-Qt rebuild would mean a second UI to maintain and a second set of drift-table bugs. pywebview keeps *one* template tree as the single source of UI truth. If the system webview ever proves unusable, the escape hatch is a bundled Chromium via Electron later — that's a rebuild, so it stays in the backlog |
| Bundling | **python-appimage** (recipe-based, manylinux wheels inside) producing a self-contained AppImage with Python, deps, and the package frozen in. `pyproject.toml` gains a `desktop` dependency group (pywebview, build tooling) — base install stays light |
| App entry point | `pb gui` subcommand (or `portfolio-balancer` console script): boots the app factory on `127.0.0.1:<random free port>`, opens the webview window, single-instance guarded by a lock file |
| Config location | App mode reads the **same `portfolio.yaml` discovery** as the CLI (cwd → `~/.config/portfolio_balancer/`). First run with no config: the app shows a **setup page** (form: tickers, targets, threshold, contribution) that writes a valid `portfolio.yaml` via `config.py` validation — the only write the app makes besides its own state |
| Auth model | Inherits v3's: loopback bind, no auth. The random port + loopback-only bind is the boundary. The window is the user's own session |
| Alerting | **Unchanged and not owned by the app.** Nightly alerting stays the homelab cron's job; the app *displays* alert state and can run a dry-run rehearsal, but there is no tray notification and no in-app cron. A desktop machine isn't on 22:00 UTC duty |
| Update story | AppImage has no auto-update in v4: the release pipeline (existing `scripts/release.sh` + Gitea/GitHub releases) gains an AppImage artifact, and users re-download. Pinned backlog: `AppImageUpdate`/zsync if this hurts |
| Testing | The FastAPI TestClient suite from v3 runs unchanged inside the bundle (smoke test in CI: build AppImage → run `pb gui --self-test` headless → exit 0). GUI itself is verified by hand per milestone, like the homelab milestones |

### The v4 headline

A user downloads `PortfolioBalancer-x.y.z-amd64.AppImage`, double-clicks, and gets a
window showing drift, breach badges, the paycheck plan form, alert state, and history —
the v3 UI in a native window, with the engine bundled inside. No Python, no `uv`, no
terminal. On the homelab box, nothing changes: `pb serve` and the cron still work,
because the app is a consumer of the same modules, never a fork of them.

Edge cases:
- **No display (headless CI / SSH)**: `pb gui` fails loudly with a clear message;
  `--self-test` mode exists precisely so CI can verify the bundle without a window.
- **Second instance**: lock file in `~/.cache/portfolio_balancer/` → focus the existing
  window / print the existing URL, never double-bind.
- **WebKit2GTK missing** (minimal distros): app fails loudly with the exact package
  name to install (`libwebkit2gtk-4.1` / `gir1.2-webkit`), same fail-loudly discipline
  as the price cache.
- **Config written from the setup page** must round-trip: load it back through
  `config.py` and diff before declaring success — never leave a user with a config the
  CLI then rejects.

---

## Architecture delta

```
src/portfolio_balancer/
├── web/app.py          # REUSE v3: create_app(...) — v4 adds a first-run/setup route
│                       #            (only when config is missing) and a /healthz probe
├── gui.py              # NEW: pywebview bootstrap — free-port pick, in-process uvicorn
│                       #        thread, webview window, single-instance lock, --self-test
├── cli.py              # EXTEND: `pb gui` subcommand + `--self-test` flag
└── everything else     # UNCHANGED — no new math, no second UI

build/
├── portfolio-balancer.AppImage.yml   # NEW: python-appimage recipe (app dir, deps,
│                                     #        desktop file, icon, run script -> pb gui)
└── icon.png                          # NEW: simple asset icon (placeholder-able)

scripts/release.sh      # EXTEND: build + attach the AppImage to the release
```

`gui.py` is the only new runtime module and it should stay under ~100 lines: it owns
no state, computes nothing, renders nothing. If it grows logic, that logic belongs in
`web/` or a pure module where it can be tested.

---

## Milestones (each ends with something runnable)

### M13 — `pb gui` on a dev machine
- `gui.py`: pick a free loopback port, run uvicorn in a daemon thread against
  `create_app`, open a pywebview window, clean shutdown when the window closes.
- Single-instance lock file; `--self-test` boots the server, probes `/healthz`, exits
  0/1 without opening a window.
- ✅ Done when: `pb gui` on the dev machine shows the real portfolio in a window and
  `pb gui --self-test` exits 0 headlessly.
- **Current status:** implemented in `gui.py`; CLI and headless health-check tests
  pass. Manual window verification remains pending.

### M14 — First-run experience
- Missing-config detection in the app factory → setup page (form: tickers, targets,
  threshold, contribution) → validated write via `config.py` → reload into dashboard.
- Round-trip verification (load back + diff) before success; CLI accepts the written
  file without complaint (`pb check` immediately works on it).
- ✅ Done when: on a clean machine with no config, the app walks a first-time user to
  a working dashboard, and the resulting YAML is CLI-clean.
- **Current status:** setup route and form are implemented; `config.py` validates,
  round-trips, and atomically creates the file without replacing existing config.
  Route and validation tests pass.

### M15 — AppImage build
- python-appimage recipe: manylinux wheels for `portfolio-balancer[desktop]`, run
  script invoking `pb gui`, `.desktop` file + icon; build produces
  `PortfolioBalancer-<version>-x86_64.AppImage`.
- CI check (Gitea Actions): build on tag → run inside a headless container with
  xvfb → `--self-test` green.
- `scripts/release.sh` + `docs/release.md`: AppImage joins the wheel/sdist as a
  release artifact.
- ✅ Done when: a tagged release produces an AppImage that, on a clean Debian box with
  only WebKit2GTK installed, opens the dashboard.
- **Current status:** the AppImage builds locally and its headless self-test
  passes. The bundled window is blocked on importing PyGObject into the bundled
  Python runtime (issue #53); the release workflow is configured but has not yet
  been verified on the hosted Gitea runner.

### M16 — Dogfood + docs
- Run the AppImage as the daily driver for a week: paycheck planning from the window,
  alert-state viewing, and it never fights the homelab cron over shared state files
  (it must not — verify paths are per-machine caches, not synced files).
- `docs/desktop.md`: install, WebKit2GTK prerequisite, the no-auto-update caveat, and
  the honest statement that alerting lives on the homelab.
- ✅ Done when: the AppImage is the installed answer on the desktop for a week.

---

## Reactive backlog (pinned triggers, not built)

| Item | Promote when | Shape |
|---|---|---|
| Flatpak | AppImage users hit sandbox/portal friction, or a distro pushes Flatpak | Same `create_app` core; flatpak manifest + freedesktop portal for config dir. The webview-in-a-shell design ports cleanly |
| Tray icon + breach notifications | You check the window rarely and want the drift *to* you locally | StatusNotifier (pywebview is headless-friendly here) reading alert state; explicitly **not** a second alerting engine — display-only, dedupe still belongs to cron |
| Auto-update (AppImageUpdate/zsync) | Re-downloading releases actually becomes annoying | Release pipeline emits zsync; in-app update check against the Gitea/GitHub release API |
| Windows/macOS builds | Someone non-Linux asks | pywebview supports both; the recipe work is the cost, the app code is already portable. Revisit only on a real request |
| Bundled Chromium (Electron-style) | System WebKit2GTK proves broken across target distros | Rebuild the shell around a bundled browser; keep `web/` as the single UI source so the swap is contained |
| Native Qt front-end | pywebview's webview is a permanent second-class citizen | Full rewrite of the shell only — never of the math |
| **Accounts** (per-account `portfolio.yaml`, hard isolation between them) | A second *person* needs the UI, not a second portfolio file — see [Accounts](#accounts-proposed--not-scheduled) below. Unlike the other rows this is **not** a small feature: it retires v3's no-auth stance and its single-global-config assumption | Form + validation via `config.py`, per-account state paths, a session layer. Promote deliberately, not incrementally |
| Serialize price-cache writes (issue #41 — in-process lock shipped; the `fcntl` cross-process variant stays pinned) | Lost updates become observable (stale/redundant fetches under load), or a second writer process appears (two `pb serve` instances, cron overlap) | A module-level `threading.Lock` around the `update_cache` call in `routes.py` — ~15 min, behavior-neutral, no contract change. Cross-process races would need `fcntl` file locks; only if a second writer ever shows up. The race is self-healing today (mangled cache → refetch), hence backlog not milestone |

---

## Accounts (proposed — not scheduled)

**The requirement:** more than one person uses this. Each account owns its own
`portfolio.yaml`, and **no account can read or write another's**.

This is deliberately stronger than v3's backlog item *Multi-portfolio support*
(`--config` flag + picker), which is one user switching between their own files.
Accounts are about **isolation between people**, and that distinction is the whole
cost of the feature.

### Why it is not a backlog row

It retires two of v3's load-bearing decisions at once:

| v3 decision | Why accounts break it |
|---|---|
| *"Auth: **None in v3.** Localhost-only is the security model"* | Isolation between people **is** an authorization problem. There is no localhost-only answer to "user A must not see user B's holdings" |
| *"Writes from the UI"* + single global config | `create_app(config_path=...)` binds **one** config for the life of the app. Accounts need the config resolved **per request** from an authenticated session |

It also collides with v4's own shape: an AppImage on a personal desktop is a
single-user artifact. Accounts are a **`pb serve` on a shared box** feature. Decide
which shape you are building before scoping this.

### The isolation boundary — the config file is not the leak

The obvious per-account item is `portfolio.yaml`. The non-obvious ones are the
global state files in `~/.cache/portfolio_balancer/`, which are shared singletons
today and carry portfolio-derived numbers:

| File | Contents | Per-account? |
|---|---|---|
| `portfolio.yaml` | targets, positions, cash | **Yes** — the account's identity |
| `history.json` | per-run `weights_percent` and `drift_points` (see `cli.py:_append_history_entry`) | **Yes** — this is the holdings, reconstructed |
| `alert_state.json` | per-ticker last-alerted + drift at alert | **Yes** — same leak, smaller |
| `prices.json` | ticker → quote | **No — keep shared.** Market data is not private, and one fetch serving every account is the point of the cache |
| `portfolio.yaml.bak` | previous config | **Yes**, automatically, if configs are per-account (the rolling `.bak` from `record.py` lands beside its own config) |

Getting this table wrong is the failure mode: ship accounts with a shared
`history.json` and every account can read every other account's weights and drift
off the History page. **The config file is the easy half.**

### Two candidate models

**(a) OS-level isolation — one `pb serve` per account, run as that Unix user.**
`pb serve --account alice` under `useradd`-managed accounts; the kernel enforces
file permissions and there is **no in-app auth code at all**. Strongest guarantee
for the least code, and it composes with the existing `deploy/pb-serve.service`
template (one unit per account, `User=` set).

- *Pros:* no session layer, no CSRF, no password hashing; isolation is enforced by
  something that has survived decades of audit.
- *Cons:* one process and one port per account; account creation is a sysadmin
  task, not a form; does not fit the desktop-app shape at all.

**(b) In-app accounts — login, session, per-request config.**
A real auth subsystem: credentials, session cookies, CSRF protection, and an
ACL enforced at every route.

- *Pros:* one process, account switching in the UI, provisioning by form.
- *Cons:* this is the subsystem v3 explicitly excluded, and it is where the bugs
  live. Every route that reads or writes config or state must resolve the account
  from the session and **never** from a request-supplied path — one route that
  trusts a query parameter reopens the whole boundary.

Recommendation: **(a) if the goal is a shared homelab box**, because it buys the
isolation guarantee for almost no code. Only reach for (b) if account switching
in one browser is the actual requirement.

### Enforcement points (whichever model)

1. `create_app` must stop taking a single `config_path` and resolve it per request
   from the account. This is the crux — everything else is scaffolding.
2. State paths (`history`, `alert_state`) become per-account; `prices` stays global.
3. No route accepts a config path, ticker list, or state path from the request.
4. The write paths (`record.py`) are unchanged — they already take an explicit
   `path`, and the atomic write + rolling `.bak` means a failed edit cannot damage
   a neighbour's file.

### What it actually costs (measured, not estimated)

This is **not** a feature you add alongside the current code; it changes how every
request finds its data. The reason is one structural fact:

> `WebSeams` (`web/routes.py`) is a **frozen dataclass built once in `create_app`**
> and closed over by all ten route handlers. It carries `config_path`,
> `cache_path`, `alert_state_path`, and `history_path`. Per-account means it can no
> longer be built once — it has to be resolved **per request**, which touches every
> handler that reads it.

| Surface | Size | What changes |
|---|---|---|
| `web/routes.py` | 10 route handlers, 676 lines | Every handler resolves the account before reading `seams`; `WebSeams` becomes a per-account factory, not an app-level constant |
| `web/app.py` | 68 lines | `create_app` stops binding one config; the seams wiring moves behind account resolution |
| `cli.py` | 1,194 lines, 40 `config_path` refs | Every subcommand grows account resolution (or a `--account` flag) |
| `config.py` / `state.py` / `history.py` / `alerting.py` | 4 module-level `DEFAULT_*_PATH` constants | Paths become per-account arguments instead of module constants |
| `tests/` | 16 files reference `config_path`/`tmp_path` | Per-account fixtures, plus a new class of test asserting cross-account isolation |

The math modules (`drift.py`, `rebalance.py`, `prices.py`) are untouched — they are
pure and already take their inputs as arguments. That is the one piece of good news:
**the isolation work is entirely plumbing, and none of it is the part that is hard
to get right.** The hard part is that it is *wide*: ~10 handlers and ~50 call sites
all have to agree, and one that disagrees silently serves the wrong portfolio.

Which is the argument for model (a): under OS-level isolation the config path is
resolved **once at process start** and `WebSeams` stays exactly as it is. Model (a)
is not just fewer lines, it is *no change to the seams at all*.

**This is v4 scope.** Nothing above is built, and none of it should be started until
the open questions below are answered.

### Open questions (answer before scoping milestones)

- Is the threat model *accidental* (two people sharing a browser tab) or *adversarial*
  (someone deliberately probing)? The first is a UX problem; the second is a security
  one, and only the second justifies model (b).
- Does an account own its **price cache** for staleness purposes, or is a shared
  cache acceptable? (Recommended: shared — see the table.)
- What happens to the nightly cron? One run per account, or one run that iterates
  accounts? This decides whether `pb alert` grows an `--account` flag.

### If promoted, the shape would be

- **M-a** — per-account directory layout (`accounts/<name>/portfolio.yaml`),
  per-account `history.json` / `alert_state.json`, `pb serve --account`, and the
  `create_app` signature change. **No auth yet** — this milestone is only correct
  under model (a), where the OS is the bouncer.
- **M-b** — account provisioning (`pb account create|list`) + the docs' security
  model rewritten around it.
- **M-c** *(model b only)* — login, sessions, CSRF, and the per-route ACL, with
  tests that assert account A's requests cannot render account B's numbers.

M-a is genuinely useful on its own and is where most of the value sits; M-c is the
expensive one and should not be started until the threat model above is answered.

---

## AI-assistance workflow per milestone

Same as v1–v3: smallest diff first; `gui.py` stays a dumb bootstrap (no logic to test
beyond `--self-test`); the v3 TestClient suite is the regression net for every app
change; packaging milestones (M15) get the review energy — reproducible builds, honest
CI claims, and docs that state exactly what the AppImage does and does not do.