"""pywebview bootstrap for `pb gui` — a thin native shell around the v3 web app.

Deliberately dumb (v4PLAN.md, M13): pick a free loopback port, serve
``create_app`` in a daemon thread, open a webview window, and shut everything
down cleanly when the window closes. It owns no state, computes nothing, and
renders nothing; anything that grows logic here belongs in ``web/`` or a pure
module where it can be tested. Imports of pywebview and uvicorn are lazy so
the rest of the CLI works without the desktop extra installed.
"""

from __future__ import annotations

import os
import socket
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover — annotation-only, keeps the lazy import
    import uvicorn

# Single-instance lock lives beside the engine's other per-machine state.
LOCK_PATH = Path.home() / ".cache" / "portfolio_balancer" / "gui.lock"
_SERVER_START_TIMEOUT_S = 10.0


def _free_loopback_port() -> int:
    """Ask the OS for a free port on 127.0.0.1, then release it.

    There is a TOCTOU window between the release and uvicorn's bind, and the
    port can be stolen in it. Accepted deliberately (issue #51): the failure
    degrades cleanly — ``server.started`` stays False and the user gets
    ``error: local server failed to start`` — never a silent misbind. Do not
    harden preemptively; if it ever bites, hand uvicorn port 0 and read the
    bound port back, or retry the bind once.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists, owned by another user
    return True


def _read_lock(path: Path) -> str | None:
    """Return the URL of the live instance holding *path*, else ``None``.

    A lock whose process is gone (stale after a crash) or that is corrupt is
    removed, so the next launch takes over instead of wedging forever.
    """
    try:
        raw = path.read_text(encoding="utf-8")
        pid_text, url = raw.split(" ", 1)
        pid = int(pid_text)
    except (OSError, ValueError):
        path.unlink(missing_ok=True)
        return None
    if _pid_alive(pid):
        return url
    path.unlink(missing_ok=True)
    return None


def _acquire_lock(path: Path, url: str) -> str | None:
    """Claim *path* for this process; return the live holder's URL or ``None``.

    The lock content is written to a temp file and published with ``os.link``
    (issue #49): a concurrent reader never observes partial content, so it
    can't mistake a mid-write lock for a corrupt one and unlink a *live* lock.
    ``os.link`` — not ``os.replace`` — because link fails atomically when the
    lock path already exists, preserving the never-double-bind guarantee;
    replace would silently clobber a racer's live lock.
    """
    existing = _read_lock(path)
    if existing is not None:
        return existing
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp{os.getpid()}")
    try:
        tmp.write_text(f"{os.getpid()} {url}", encoding="utf-8")
        os.link(tmp, path)  # atomic claim; FileExistsError if a racer won
        return None
    except FileExistsError:
        # A racer beat us to the lock; report whoever holds it now.
        return _read_lock(path)
    finally:
        tmp.unlink(missing_ok=True)


def _start_server(app, port: int) -> tuple[uvicorn.Server, threading.Thread]:
    """Run *app* on 127.0.0.1:*port* in a daemon thread; return (server, thread)."""
    import uvicorn

    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + _SERVER_START_TIMEOUT_S
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    return server, thread


def run_self_test(config_path: Path) -> int:
    """Boot the server headlessly, probe ``/healthz``, exit 0/1.

    No window, no display, no pywebview — this is the CI path for verifying
    the bundle on a headless machine (v4PLAN.md, M13).
    """
    from .web.app import create_app

    port = _free_loopback_port()
    server, thread = _start_server(create_app(config_path), port)
    url = f"http://127.0.0.1:{port}/healthz"
    ok = False
    try:
        if not server.started:
            print("error: local server failed to start", file=sys.stderr)
            return 1
        try:
            with urllib.request.urlopen(url, timeout=5) as response:
                ok = response.status == 200
        except OSError as exc:
            print(f"error: /healthz probe failed: {exc}", file=sys.stderr)
    finally:
        server.should_exit = True
        thread.join(timeout=5)
    if ok:
        print(f"self-test ok: {url} -> 200")
        return 0
    return 1


def run_gui(config_path: Path, *, lock_path: Path = LOCK_PATH) -> int:
    """Open the v3 web app in a native window; 0 on clean window close."""
    if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        print(
            "error: no display detected (DISPLAY and WAYLAND_DISPLAY are "
            "unset). `pb gui` needs a desktop session; on a headless machine "
            "use `pb gui --self-test` or `pb serve`.",
            file=sys.stderr,
        )
        return 1

    try:
        import webview
    except ImportError:
        print(
            "error: pywebview is not installed. Install the desktop extra "
            "(uv sync --group desktop, or pip install pywebview). Minimal "
            "distros also need WebKit2GTK: libwebkit2gtk-4.1 / gir1.2-webkit.",
            file=sys.stderr,
        )
        return 1

    from .web.app import create_app

    port = _free_loopback_port()
    url = f"http://127.0.0.1:{port}"
    existing = _acquire_lock(lock_path, url)
    if existing is not None:
        # Never double-bind: point the user at the running instance.
        print(f"another pb gui instance is already running at {existing}")
        return 0

    server, thread = _start_server(create_app(config_path), port)
    try:
        if not server.started:
            print("error: local server failed to start", file=sys.stderr)
            return 1
        try:
            webview.create_window("Portfolio Balancer", url)
            webview.start()  # blocks until the window closes
        except Exception as exc:  # e.g. WebKit2GTK missing on minimal distros
            print(f"error: could not open the window: {exc}", file=sys.stderr)
            print(
                "hint: the window uses the system's WebKit2GTK and GTK3 — "
                "install libwebkit2gtk-4.1 (Debian/Ubuntu: gir1.2-webkit, "
                "Arch: webkit2gtk-4.1). Inside the AppImage the PyGObject "
                "bindings are bundled; see docs/desktop.md.",
                file=sys.stderr,
            )
            return 1
        return 0
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        lock_path.unlink(missing_ok=True)
