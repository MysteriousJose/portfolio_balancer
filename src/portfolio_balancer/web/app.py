"""create_app factory: wires every seam into a FastAPI app.

No module-level singletons: the clock, price fetcher, state paths, and
templates are injected per app and handed to routes.register_routes.
Config is loaded per request inside the route handlers.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates

from ..alerting import DEFAULT_ALERT_STATE_PATH
from ..history import DEFAULT_HISTORY_PATH
from ..prices import fetch_prices_best_effort
from ..state import DEFAULT_CACHE_PATH
from . import routes

# Templates and static assets live next to this file; resolving them from
# __file__ keeps the app working from any checkout location.
_PACKAGE_DIR = Path(__file__).resolve().parent


def create_app(
    config_path: Path,
    *,
    now: Callable[[], datetime] | None = None,
    fetch_prices: (
        Callable[[list[str]], tuple[dict[str, float], dict[str, str]]] | None
    ) = None,
    cache_path: Path | None = None,
    alert_state_path: Path | None = None,
    history_path: Path | None = None,
) -> FastAPI:
    """Build the portfolio-balancer web app with all seams injected.

    Defaults per v3WEB_CONTRACT.md: wall-clock UTC ``now``, the
    best-effort yfinance fetcher, and the engine's default cache /
    alert-state / history file paths.
    """
    seams = routes.WebSeams(
        config_path=Path(config_path),
        now=now if now is not None else (lambda: datetime.now(timezone.utc)),
        fetch_prices=(
            fetch_prices if fetch_prices is not None else fetch_prices_best_effort
        ),
        cache_path=cache_path if cache_path is not None else DEFAULT_CACHE_PATH,
        alert_state_path=(
            alert_state_path
            if alert_state_path is not None
            else DEFAULT_ALERT_STATE_PATH
        ),
        history_path=history_path if history_path is not None else DEFAULT_HISTORY_PATH,
        templates=Jinja2Templates(directory=str(_PACKAGE_DIR / "templates")),
    )
    app = FastAPI(title="portfolio-balancer")

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        """Liveness probe for `pb gui --self-test` (v4, M13).

        Pure liveness: no config load, no price fetch, no file I/O — it must
        answer 200 even when the config is missing or invalid, so CI can
        verify the bundle without a valid portfolio.yaml.
        """
        return {"status": "ok"}

    app.mount(
        "/static",
        StaticFiles(directory=str(_PACKAGE_DIR / "static")),
        name="static",
    )
    routes.register_routes(app, seams)

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app
