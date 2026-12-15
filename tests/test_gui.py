"""Tests for the `pb gui` bootstrap (v4, M13): port pick, single-instance
lock, and the headless --self-test path.

None of these need pywebview or a display: gui.py imports both lazily, the
headless check fails before the webview import, and run_self_test never
opens a window. The lock tests use a real subprocess pid so "alive" and
"stale" are exercised honestly rather than with a magic number.
"""

import os
import socket
import subprocess
import sys

import pytest

from portfolio_balancer import gui

CONFIG_RAW = (
    "portfolio:\n"
    "  targets: {VTI: 70, VXUS: 30}\n"
    "  drift_threshold_points: 3\n"
    "  percent_of_income: 25\n"
    "  income: 400\n"
    "  positions: {VTI: 10, VXUS: 20}\n"
    "  cash: 0\n"
)


@pytest.fixture
def config_path(tmp_path):
    path = tmp_path / "portfolio.yaml"
    path.write_text(CONFIG_RAW, encoding="utf-8")
    return path


@pytest.fixture
def live_pid():
    """A real process whose pid is definitely alive, then definitely dead."""
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    yield proc
    proc.kill()
    proc.wait()


def test_free_loopback_port_is_bindable():
    port = gui._free_loopback_port()
    assert 1 <= port <= 65535
    # The OS released it, so we can bind it again.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", port))


def test_lock_acquire_then_second_instance_sees_holder(tmp_path, live_pid):
    lock = tmp_path / "gui.lock"
    lock.write_text(f"{live_pid.pid} http://127.0.0.1:1111", encoding="utf-8")
    # A live holder: the second acquire reports its URL and does not take over.
    assert gui._acquire_lock(lock, "http://127.0.0.1:2222") == "http://127.0.0.1:1111"
    assert lock.read_text(encoding="utf-8").startswith(f"{live_pid.pid} ")


def test_lock_stale_pid_is_taken_over(tmp_path, live_pid):
    lock = tmp_path / "gui.lock"
    lock.write_text(f"{live_pid.pid} http://127.0.0.1:1111", encoding="utf-8")
    live_pid.kill()
    live_pid.wait()
    # The holder is gone: the lock is removed and the claim succeeds.
    assert gui._acquire_lock(lock, "http://127.0.0.1:2222") is None
    assert lock.read_text(encoding="utf-8").startswith(f"{os.getpid()} ")


def test_lock_corrupt_content_is_treated_as_stale(tmp_path):
    lock = tmp_path / "gui.lock"
    lock.write_text("not a lock file at all", encoding="utf-8")
    assert gui._acquire_lock(lock, "http://127.0.0.1:2222") is None


def test_lock_fresh_acquire_writes_pid_and_url(tmp_path):
    lock = tmp_path / "sub" / "gui.lock"  # parent dir must be created
    assert gui._acquire_lock(lock, "http://127.0.0.1:3333") is None
    assert lock.read_text(encoding="utf-8") == f"{os.getpid()} http://127.0.0.1:3333"


def test_lock_acquire_leaves_no_temp_files(tmp_path):
    # The lock is published via temp-file + atomic link (issue #49): a reader
    # never sees partial content, and no scratch files survive the acquire.
    lock = tmp_path / "gui.lock"
    assert gui._acquire_lock(lock, "http://127.0.0.1:3333") is None
    assert sorted(p.name for p in tmp_path.iterdir()) == ["gui.lock"]


def test_self_test_boots_server_and_probes_healthz(config_path):
    # End-to-end: real uvicorn thread, real /healthz probe, no window.
    assert gui.run_self_test(config_path) == 0


def test_run_gui_without_display_fails_loudly(config_path, monkeypatch, capsys):
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    assert gui.run_gui(config_path, lock_path=config_path.parent / "gui.lock") == 1
    assert "no display" in capsys.readouterr().err
