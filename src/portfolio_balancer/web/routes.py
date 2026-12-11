"""Route handlers and per-request context building for the web UI.

Every handler runs the frozen per-request flow from v3WEB_CONTRACT.md:
load the config, fetch prices (updating the price cache on success),
resolve fresh-over-cached, compute drift. The only write any request
performs is the price-cache update; config, history, and alert state are
never written here.
"""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qsl

from fastapi import FastAPI, Request
from starlette.concurrency import run_in_threadpool
from starlette.templating import Jinja2Templates

from .. import cli
from ..alerting import AlertStateError, load_alert_state, priority_for, should_alert
from ..config import ConfigError, PortfolioConfig, load_config
from ..drift import DriftReport, compute_drift
from ..history import load_history
from ..rebalance import RebalancePlan, make_plan, resolve_contribution
from ..state import (
    CacheError,
    PriceEntry,
    PriceUnavailableError,
    ResolvedPrice,
    format_as_of,
    load_cache,
    parse_timestamp_utc,
    resolve_prices,
    update_cache,
)

# The history page shows the newest entries only, newest-first.
HISTORY_PAGE_SIZE = 20

# Exact message the contract pins for a bad paycheck form submission.
INCOME_FORM_ERROR = "Enter a positive income amount"


@dataclass(frozen=True)
class WebSeams:
    """Everything a route needs that is not derived from the config itself."""

    config_path: Path
    now: Callable[[], datetime]
    fetch_prices: Callable[[list[str]], tuple[dict[str, float], dict[str, str]]]
    cache_path: Path
    alert_state_path: Path
    history_path: Path
    templates: Jinja2Templates


@dataclass(frozen=True)
class PageData:
    """Per-request data shared by every page, built by _load_page."""

    config: PortfolioConfig
    resolved: list[ResolvedPrice]
    now_dt: datetime
    prices_map: dict[str, float]
    report: DriftReport


def register_routes(app: FastAPI, seams: WebSeams) -> None:
    """Attach all page routes to *app*, closing over the injected *seams*."""

    @app.get("/")
    def dashboard(request: Request):
        data, error = _load_page(seams)
        if error is not None:
            return _error_response(seams, request, error)
        threshold = data.config.drift_threshold_points
        breach = any(
            asset.absolute_drift_points >= threshold for asset in data.report.assets
        )
        worst = None
        if breach:
            worst = max(data.report.assets, key=lambda a: a.absolute_drift_points)
        context = _base_context(seams, data, active="dashboard")
        context.update(
            report=data.report, threshold=threshold, breach=breach, worst=worst
        )
        return seams.templates.TemplateResponse(request, "dashboard.html", context)

    @app.get("/plan")
    def plan_page(request: Request):
        data, error = _load_page(seams)
        if error is not None:
            return _error_response(seams, request, error)
        try:
            amount, description = resolve_contribution(
                income_override=None,
                fixed_amount=data.config.contribution.amount,
                percent_of_income=data.config.contribution.percent_of_income,
                default_income=data.config.contribution.income,
            )
        except ValueError as exc:
            return _error_response(seams, request, exc)
        plan = make_plan(
            amount,
            data.config.targets,
            data.config.positions,
            data.prices_map,
            data.config.cash,
        )
        context = _base_context(seams, data, active="plan")
        context.update(_plan_context(data, amount, description, plan))
        return seams.templates.TemplateResponse(request, "plan.html", context)

    @app.get("/paycheck")
    def paycheck_page(request: Request):
        data, error = _load_page(seams)
        if error is not None:
            return _error_response(seams, request, error)
        context = _base_context(seams, data, active="paycheck")
        context.update(
            form_error=None,
            result=None,
            contribution_note=_contribution_note(data.config),
        )
        return seams.templates.TemplateResponse(request, "paycheck.html", context)

    @app.post("/plan/paycheck")
    async def paycheck_post(request: Request):
        # _load_page does file I/O and (with the default seam) blocking
        # per-ticker price fetches. Run it off the event loop so this POST
        # cannot stall the other routes or static asset serving; the other
        # five routes are sync `def` and get FastAPI's threadpool for free.
        data, error = await run_in_threadpool(_load_page, seams)
        if error is not None:
            return _error_response(seams, request, error)

        form = _parse_form(await request.body())
        try:
            income = float(form.get("income", ""))
        except ValueError:
            income = None
        # float() also parses "nan"/"inf", and `nan <= 0` is False, so
        # non-finite values must be rejected here; otherwise they flow into
        # resolve_contribution/make_plan and render a NaN/Infinity plan.
        if income is None or not math.isfinite(income) or income <= 0:
            # Validation failure: 200 with the form's error message, no plan.
            context = _base_context(seams, data, active="paycheck")
            context.update(
                form_error=INCOME_FORM_ERROR,
                result=None,
                contribution_note=_contribution_note(data.config),
            )
            return seams.templates.TemplateResponse(request, "paycheck.html", context)

        try:
            amount, description = resolve_contribution(
                income_override=income,
                fixed_amount=data.config.contribution.amount,
                percent_of_income=data.config.contribution.percent_of_income,
                default_income=data.config.contribution.income,
                source_label="paycheck income",
            )
        except ValueError as exc:
            return _error_response(seams, request, exc)
        plan = make_plan(
            amount,
            data.config.targets,
            data.config.positions,
            data.prices_map,
            data.config.cash,
        )
        context = _base_context(seams, data, active="paycheck")
        context.update(
            _plan_context(data, amount, description, plan),
            form_error=None,
            result=True,
            submitted_income=income,
            contribution_note=_contribution_note(data.config),
        )
        return seams.templates.TemplateResponse(request, "paycheck.html", context)

    @app.get("/alerts")
    def alerts_page(request: Request):
        data, error = _load_page(seams)
        if error is not None:
            return _error_response(seams, request, error)
        try:
            states = load_alert_state(seams.alert_state_path)
            state_error, state_missing = None, False
        except AlertStateError as exc:
            states = {}
            # A state file that was never created (no alert has fired on this
            # machine yet) is benign: surface it as an info note, not the
            # error banner. Anything else — corrupt JSON, bad records,
            # unreadable file — stays an error (issue #42).
            state_missing = isinstance(exc.__cause__, FileNotFoundError)
            state_error = None if state_missing else str(exc)

        threshold = data.config.drift_threshold_points
        rows = []
        for asset in data.report.assets:
            abs_drift = asset.absolute_drift_points
            record = states.get(asset.ticker)
            fires = should_alert(record, abs_drift, threshold, data.now_dt)
            rows.append(
                {
                    "ticker": asset.ticker,
                    "weight_percent": asset.weight_percent,
                    "target_percent": asset.target_percent,
                    "abs_drift_points": abs_drift,
                    "breaching": abs_drift >= threshold,
                    "fires": fires,
                    # The contract's parenthetical ("ALERT (never alerted)"
                    # when there is no record) is exactly what
                    # _dry_run_reason returns for a None record.
                    "reason": cli._dry_run_reason(record, abs_drift, fires, data.now_dt),
                    "last_alerted": record.alerted_at if record is not None else "never",
                }
            )

        breaching_drifts = [row["abs_drift_points"] for row in rows if row["breaching"]]
        priority_if_sent = None
        if breaching_drifts:
            priority_if_sent = priority_for(max(breaching_drifts), threshold)

        context = _base_context(seams, data, active="alerts")
        context.update(
            rows=rows,
            state_error=state_error,
            state_missing=state_missing,
            priority_if_sent=priority_if_sent,
        )
        return seams.templates.TemplateResponse(request, "alerts.html", context)

    @app.get("/history")
    def history_page(request: Request):
        data, error = _load_page(seams)
        if error is not None:
            return _error_response(seams, request, error)
        entries = load_history(seams.history_path)
        rows = [
            {
                "timestamp": entry.get("timestamp", "?"),
                "line": cli._format_history_entry(entry),
                "breach": bool(entry.get("breach")),
                "error": entry.get("error"),
            }
            # Newest first, capped at the most recent HISTORY_PAGE_SIZE.
            for entry in reversed(entries[-HISTORY_PAGE_SIZE:])
        ]
        context = _base_context(seams, data, active="history")
        context.update(rows=rows, empty=not entries)
        return seams.templates.TemplateResponse(request, "history.html", context)


def _load_page(seams: WebSeams) -> tuple[PageData | None, Exception | None]:
    """Run the contract's per-request flow.

    Returns ``(data, None)`` on success, or ``(None, exc)`` when the
    config is unusable (ConfigError) or no price resolves (
    PriceUnavailableError); callers render those as error.html 500. A
    CacheError on the cache update is non-fatal: warn on stderr and
    continue with whatever is readable on disk.
    """
    try:
        config = load_config(seams.config_path)
    except ConfigError as exc:
        return None, exc

    tickers = list(config.targets)
    now_dt = seams.now()
    timestamp = now_dt.isoformat(timespec="seconds")
    fresh, _failures = seams.fetch_prices(tickers)
    if fresh:
        try:
            update_cache(fresh, seams.cache_path, as_of=timestamp)
        except CacheError as exc:
            print(f"warning: {exc}", file=sys.stderr)
    cache = load_cache(seams.cache_path)
    fresh_entries = {
        ticker: PriceEntry(price=price, as_of=timestamp)
        for ticker, price in fresh.items()
    }

    try:
        resolved = resolve_prices(tickers, fresh_entries, cache)
    except PriceUnavailableError as exc:
        return None, exc

    prices_map = {entry.ticker: entry.price for entry in resolved}
    report = compute_drift(config.targets, config.positions, prices_map, config.cash)
    return PageData(config, resolved, now_dt, prices_map, report), None


def _base_context(seams: WebSeams, data: PageData, *, active: str) -> dict:
    """The context keys every page shares (v3WEB_CONTRACT.md)."""
    stale_entries = [entry for entry in data.resolved if entry.stale]
    oldest_stale_as_of = None
    if stale_entries:
        oldest = min(
            stale_entries, key=lambda entry: parse_timestamp_utc(entry.as_of)
        )
        oldest_stale_as_of = format_as_of(oldest.as_of)
    return {
        "config": data.config,
        "resolved": data.resolved,
        "stale": bool(stale_entries),
        "oldest_stale_as_of": oldest_stale_as_of,
        "now_dt": data.now_dt,
        "active": active,
    }


def _plan_context(
    data: PageData, amount: float, description: str, plan: RebalancePlan
) -> dict:
    """Extra context shared by GET /plan and a successful paycheck POST."""
    return {
        "amount": amount,
        "description": description,
        "plan": plan,
        "guidance_lines": cli._format_guidance(
            plan, data.prices_map, data.config.targets
        ).splitlines(),
        "split_label": "/".join(f"{weight:g}" for weight in data.config.targets.values()),
    }


def _contribution_note(config: PortfolioConfig) -> str | None:
    """Note for the paycheck form when income override cannot apply."""
    if config.contribution.percent_of_income is None:
        return "income override does not apply to fixed-contribution configs"
    return None


def _parse_form(body: bytes) -> dict[str, str]:
    """Parse an application/x-www-form-urlencoded body into a dict.

    starlette's request.form() would require python-multipart (not a
    dependency of this project), so parse the urlencoded body directly;
    the paycheck form posts exactly one 'income' field.
    """
    return dict(parse_qsl(body.decode("utf-8", errors="replace")))


def _error_response(seams: WebSeams, request: Request, exc: Exception):
    """error.html at HTTP 500 with the exception message (contract)."""
    return seams.templates.TemplateResponse(
        request, "error.html", {"message": str(exc)}, status_code=500
    )
