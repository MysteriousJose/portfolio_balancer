"""Serving-path tests for the web app: TestClient static serving + real uvicorn.

Two paths test_web.py's TestClient harness does not exercise:

1. Static asset serving — GET /static/htmx.min.js through the Starlette
   StaticFiles mount created by create_app (status, content-type, length;
   never a whole-file snapshot).
2. A real ASGI server — uvicorn.Server bound to port 0 (OS-assigned) in a
   daemon thread, driven with a sync httpx client over a real TCP socket.

Same fixture portfolio as test_web.py, duplicated inline per the contract's
self-containment rule (targets VTI 70 / VXUS 30, threshold 3 pts,
25% of income, income 400, positions VTI 10 / VXUS 20, cash 0). Prices are
stubbed, so yfinance is never touched — no network needed.
"""

import asyncio
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
import uvicorn
import yaml

from portfolio_balancer.web.app import create_app

NOW = datetime(2026, 12, 5, 18, 0, tzinfo=timezone.utc)
CONFIG_RAW = {
    "portfolio": {
        "targets": {"VTI": 70, "VXUS": 30},
        "drift_threshold_points": 3,
        "percent_of_income": 25,
        "income": 400,
        "positions": {"VTI": 10, "VXUS": 20},
        "cash": 0,
    }
}


def _fetch_fresh(tickers):
    return {"VTI": 100.0, "VXUS": 50.0}, {}


def _write_config(tmp_path: Path) -> Path:
    path = tmp_path / "portfolio.yaml"
    path.write_text(yaml.safe_dump(CONFIG_RAW), encoding="utf-8")
    return path


def _state_paths(tmp_path: Path) -> dict[str, Path]:
    return {
        "cache_path": tmp_path / "prices.json",
        "alert_state_path": tmp_path / "alert_state.json",
        "history_path": tmp_path / "history.json",
    }


def _make_app(tmp_path: Path):
    """create_app with every seam injected, mirroring test_web.py's setup."""
    return create_app(
        _write_config(tmp_path),
        now=lambda: NOW,
        fetch_prices=_fetch_fresh,
        **_state_paths(tmp_path),
    )


# ---------------------------------------------------------------------------
# 1. Static asset serving via TestClient + the StaticFiles mount.
# ---------------------------------------------------------------------------


def test_static_htmx_served(tmp_path):
    from fastapi.testclient import TestClient

    app = _make_app(tmp_path)
    # The /static mount exists on the app (contract: mount resolved from
    # __file__, works from any checkout).
    assert any(
        getattr(route, "path", None) == "/static" for route in app.routes
    ), "create_app must mount /static"

    client = TestClient(app)
    response = client.get("/static/htmx.min.js")
    assert response.status_code == 200
    assert "javascript" in response.headers["content-type"]
    # Vendored htmx 1.9.12 minified is ~48 KB; assert on length only,
    # never a whole-file snapshot.
    assert len(response.content) > 10000


# ---------------------------------------------------------------------------
# 2. Real ASGI serving path: uvicorn in a daemon thread, real http client.
# ---------------------------------------------------------------------------


@pytest.fixture
def live_server(tmp_path):
    """Yield (base_url, server, thread); always shut the server down.

    uvicorn's capture_signals() skips signal handling off the main thread
    (verified in uvicorn 0.56), so serving from a worker thread is safe.
    Port 0 lets the OS assign the port; the bound port is read back from
    the listening socket (uvicorn 0.56 keeps asyncio.Server objects in
    ``server.servers``, so the raw socket is ``servers[0].sockets[0]``).
    uvicorn.Server.serve() is a coroutine (uvicorn 0.56), so run it inside
    the thread's own event loop.
    """
    server = uvicorn.Server(
        uvicorn.Config(_make_app(tmp_path), host="127.0.0.1", port=0, log_level="error")
    )
    thread = threading.Thread(
        target=asyncio.run, args=(server.serve(),), name="uvicorn-live-test", daemon=True
    )
    thread.start()

    # The startup poll/asserts live inside the try so a failed startup still
    # runs the shutdown below (no orphaned daemon thread).
    try:
        # Poll up to ~10 s for the server to bind and report started.
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and not server.started:
            time.sleep(0.05)
        assert server.started, "uvicorn server did not start within 10 s"
        assert server.servers, "uvicorn bound no sockets"
        listening_sockets = server.servers[0].sockets
        assert listening_sockets, "uvicorn bound no listening sockets"
        port = listening_sockets[0].getsockname()[1]

        yield f"http://127.0.0.1:{port}", server, thread
    finally:
        # Always shut down, even if a startup or test assertion failed.
        server.should_exit = True
        thread.join(timeout=10.0)
        assert not thread.is_alive(), "uvicorn thread did not stop within 10 s"


def test_pages_served_over_real_asgi(live_server):
    base_url, _server, _thread = live_server
    with httpx.Client(base_url=base_url, timeout=10.0) as client:
        for path in ("/", "/plan", "/paycheck", "/alerts", "/history"):
            response = client.get(path)
            assert response.status_code == 200, f"GET {path} -> {response.status_code}"

        # Fixture portfolio totals $2,000.00 on the dashboard.
        assert "2,000.00" in client.get("/").text

        # Static asset over the real socket too.
        response = client.get("/static/htmx.min.js")
        assert response.status_code == 200
        assert "javascript" in response.headers["content-type"]

        # POST /plan/paycheck: 25% of $5,000 = $1,250.00.
        response = client.post("/plan/paycheck", data={"income": "5000"})
        assert response.status_code == 200
        assert "1,250.00" in response.text
