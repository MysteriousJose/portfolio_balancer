# Desktop app

v4 makes portfolio-balancer installable as a desktop app: one downloadable
**AppImage** a non-terminal user can double-click, with the portfolio editor,
drift dashboard, and plan views in a real window. The app is a thin native
shell (pywebview) around the same FastAPI app and math engine the CLI and
`pb serve` use — one codebase, three shapes.

For the design decisions and what was deliberately *not* built (auto-update,
tray notifications, in-app cron), see [v4PLAN.md](../v4PLAN.md).

## Install

Download `PortfolioBalancer-<version>-x86_64.AppImage` from the
[releases page](https://github.com/MysteriousJose/portfolio_balancer/releases)
(the public mirror; releases are published to Gitea and GitHub together by
`scripts/release.sh`), make it executable, and run it:

```sh
chmod +x PortfolioBalancer-*-x86_64.AppImage
./PortfolioBalancer-*-x86_64.AppImage
```

Double-clicking the file does the same in most desktop environments. No
Python, no `uv`, no terminal required — the engine is bundled inside.

### Prerequisites

- **x86_64 Linux** with a desktop session (the app binds a random port on
  `127.0.0.1` and opens a window on your display).
- **WebKit2GTK** — the window is a system webview: `libwebkit2gtk-4.1` /
  `gir1.2-webkit` on Debian/Ubuntu, `webkit2gtk-4.1` on Arch. If it is
  missing, the app fails loudly with the exact package names.
- **glib / girepository** — the GTK bindings (PyGObject) are bundled inside
  the AppImage, but the GObject-Introspection runtime and the typelibs come
  from the system, as do WebKit2GTK itself. Anything that can run a GTK app
  can run this window.

### The bundled GTK bindings (issue #53)

pywebview's Linux window needs PyGObject (`gi`) importable by the *bundled*
Python — a C extension with no manylinux wheels, so it cannot ride in
`requirements.txt` like everything else. `scripts/build-pygobject.sh` solves
it: it builds PyGObject 3.44.2 against the bundled Python 3.12 inside a
`manylinux_2_28` container and drops the result in `packaging/appimage/pygobject/`
(gitignored, ~3MB), which `scripts/build-appimage.sh` bundles via the
tool's `--extra-data`. At runtime the entrypoint puts it on `PYTHONPATH`;
the only bundled shared library is `libffi.so.6` (37KB — modern distros no
longer ship it), everything else (`glib`, `girepository-1.0`, `Gtk`,
`WebKit2`, typelibs) resolves from the system.

If `packaging/appimage/pygobject/` is absent, the AppImage build prints a
warning and produces a headless-only artifact: `--self-test` works, the
window does not. Run `scripts/build-pygobject.sh` (needs docker) before
building a window-capable AppImage.

## First run

With no `portfolio.yaml` in the working directory, the app opens a **setup
page**: a form for your assets (ticker + target %), drift threshold, and a
contribution default. Submitting it writes a validated `portfolio.yaml`
through the same loader the CLI uses, verifies the write by reading it back,
and drops you on the dashboard. The file is CLI-clean by construction —
`pb check` works on it immediately.

Config discovery matches the CLI: `portfolio.yaml` in the current directory,
falling back to `~/.config/portfolio_balancer/portfolio.yaml` (or an explicit
`--config`). The app writes nothing else besides its own state (below).

## Verifying an install

```sh
./PortfolioBalancer-*-x86_64.AppImage --self-test
```

boots the bundled server headlessly, probes `/healthz`, and exits `0`/`1`
without opening a window. This is the same check CI runs on every `v*` tag
(`.gitea/workflows/appimage.yml`, under xvfb).

## Desktop-menu integration

The AppImage carries a validated `.desktop` entry (`Name=PortfolioBalancer`).
How it gets into your menu depends on the tool you use:

- **appimaged / AppImageLauncher** (recommended): point them at the file —
  they extract the entry, rewrite `Exec=` to the AppImage's own path, and
  register it. The `Exec=portfolio-balancer` value in the recipe is a
  placeholder for that rewrite; the AppImage runtime itself exposes only
  `AppRun`, so nothing else is needed for these tools.
- **Manual**: copy the AppImage somewhere on your `PATH` (e.g.
  `~/.local/bin/PortfolioBalancer.AppImage`), then install a `.desktop`
  entry whose `Exec=` points at that file, e.g.
  `Exec=/home/you/.local/bin/PortfolioBalancer.AppImage`. Validate any hand
  written entry with `desktop-file-validate` (`desktop-file-utils`).

Double-clicking the `.AppImage` itself works in most desktop environments
without any of this.

## Single instance

A lock file in `~/.cache/portfolio_balancer/gui.lock` guards against
double-launching: a second instance prints the URL of the running one and
exits `0` — it never double-binds. A lock left behind by a crashed instance
(stale pid) is taken over on the next launch.

## No auto-update

The AppImage has no update channel in v4: when a release comes out,
download the new AppImage. (Pinned backlog: `AppImageUpdate`/zsync — see
v4PLAN.md.)

## Alerting lives on the homelab

The app **displays** alert state (the Alerts page shows per-asset records and
the live `should_alert` verdict) and can rehearse a dry run, but it does not
alert: the nightly `pb alert` cron on the homelab box owns delivery
([docs/deployment.md](deployment.md)). A desktop machine isn't on 22:00 UTC
duty — there is no in-app cron and no tray notification.

## State and isolation from the cron

Everything the app writes is per-machine state; nothing is shared with the
homelab cron, and nothing the app writes is synced anywhere:

| File | Location | Notes |
|---|---|---|
| `prices.json`, `history.json`, `alert_state.json` | `~/.cache/portfolio_balancer/` | per-machine caches on a local disk |
| `gui.lock` | `~/.cache/portfolio_balancer/` | single-instance lock, same directory |
| `portfolio.yaml` (+ rolling `.bak`) | wherever you put it (default: cwd) | user-managed; the app writes it only from the setup page and the explicit UI confirm actions |

The homelab cron runs `pb alert` on its own machine (LXC) with its own
`~/.cache` — the two never touch the same files. (Audited at M16: all state
paths are under `$HOME` on a local filesystem, no sync tools in the path,
and the app never writes state into the repo or any shared directory.)
