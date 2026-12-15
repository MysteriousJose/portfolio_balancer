"""Route handlers and per-request context building for the web UI.

Every handler runs the frozen per-request flow from v3WEB_CONTRACT.md:
load the config, fetch prices (updating the price cache on success),
resolve fresh-over-cached, compute drift. The only write any request
performs is the price-cache update; config, history, and alert state are
never written here.
"""

from __future__ import annotations

import math
import os
import sys
import threading
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qsl

import yaml
from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from starlette.concurrency import run_in_threadpool
from starlette.templating import Jinja2Templates

from .. import cli
from ..alerting import AlertStateError, load_alert_state, priority_for, should_alert
from ..config import ConfigError, PortfolioConfig, load_config, update_income
from ..drift import DriftReport, compute_drift
from ..history import load_history
from ..record import (
    PortfolioEditError,
    PurchaseEdit,
    record_cash_increment,
    record_purchase,
)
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

# Same rule, own message, for the two forms added on top of the contract:
# a direct contribution amount and the buy-from-cash form.
CONTRIBUTION_FORM_ERROR = "Enter a positive contribution amount"
BUY_FORM_ERROR = "Enter a positive dollar amount"


def _positive_amount(raw: str | None) -> float | None:
    """Parse a form field as a strictly positive, finite dollar amount.

    ``float()`` also parses "nan"/"inf" and ``nan <= 0`` is False, so the
    finiteness check is what keeps non-finite input out of the planners.
    """
    if raw is None:
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return value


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
        if not seams.config_path.exists():
            # First run (v4, M14): there is no config to show yet — send the
            # user to the setup page instead of a "config not found" error.
            return RedirectResponse("/setup", status_code=307)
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
        context, error = _plan_page_context(seams, data)
        if error is not None:
            return _error_response(seams, request, error)
        context.update(buy_error=None, buy_preview=None, buy_recorded=None)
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
            recorded=None,
            record_warnings=[],
            contribution_note=_contribution_note(data.config),
        )
        return seams.templates.TemplateResponse(request, "paycheck.html", context)

    @app.post("/plan/contribution")
    async def contribution_post(request: Request):
        """Plan a direct dollar contribution, bypassing the income math.

        The amount is deployed exactly as entered (no percent_of_income /
        fixed-contribution resolution). Nothing is persisted.
        """
        data, error = await run_in_threadpool(_load_page, seams)
        if error is not None:
            return _error_response(seams, request, error)

        form = _parse_form(await request.body())
        amount = _positive_amount(form.get("amount"))
        context = _base_context(seams, data, active="paycheck")
        if amount is None:
            context.update(
                form_error=CONTRIBUTION_FORM_ERROR,
                result=None,
                recorded=None,
                record_warnings=[],
                contribution_note=_contribution_note(data.config),
            )
            return seams.templates.TemplateResponse(request, "paycheck.html", context)

        plan = make_plan(
            amount,
            data.config.targets,
            data.config.positions,
            data.prices_map,
        )
        context.update(
            _plan_context(
                data, amount, f"direct contribution of ${amount:,.2f}", plan
            ),
            form_error=None,
            result=True,
            recorded=None,
            record_warnings=[],
            contribution_note=_contribution_note(data.config),
        )
        return seams.templates.TemplateResponse(request, "paycheck.html", context)

    @app.post("/paycheck/record")
    async def paycheck_record_post(request: Request):
        """Record a paycheck: persist it as income and as a cash increment.

        This is the web counterpart of ``pb paycheck`` + its income-update
        prompt: ``income:`` is rewritten in portfolio.yaml and the paycheck
        amount is added to the ``cash:`` line. Both writes are optional in
        the file's shape (no ``income:`` line, no ``cash:`` line), so a
        failure there is reported as a warning next to the plan instead of
        failing the request. The plan itself is never blocked by a write.
        """
        data, error = await run_in_threadpool(_load_page, seams)
        if error is not None:
            return _error_response(seams, request, error)

        form = _parse_form(await request.body())
        income = _positive_amount(form.get("income"))
        context = _base_context(seams, data, active="paycheck")
        if income is None:
            context.update(
                form_error=INCOME_FORM_ERROR,
                result=None,
                recorded=None,
                record_warnings=[],
                contribution_note=_contribution_note(data.config),
            )
            return seams.templates.TemplateResponse(request, "paycheck.html", context)

        recorded, record_warnings = _record_paycheck(seams, income)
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
        )
        context.update(
            _plan_context(data, amount, description, plan),
            form_error=None,
            result=True,
            submitted_income=income,
            recorded=recorded,
            record_warnings=record_warnings,
            contribution_note=_contribution_note(data.config),
        )
        return seams.templates.TemplateResponse(request, "paycheck.html", context)

    @app.post("/plan/buy")
    async def buy_preview(request: Request):
        """Preview a buy of *amount* dollars of one ticker (no write).

        Renders the plan page with the share count, the price used, and the
        cash balance before/after, plus a confirm form. Nothing touches the
        config until POST /plan/buy/confirm.
        """
        data, error = await run_in_threadpool(_load_page, seams)
        if error is not None:
            return _error_response(seams, request, error)
        context, error = _plan_page_context(seams, data)
        if error is not None:
            return _error_response(seams, request, error)
        context.update(buy_error=None, buy_preview=None, buy_recorded=None)

        form = _parse_form(await request.body())
        ticker = (form.get("ticker") or "").strip()
        amount = _positive_amount(form.get("amount"))
        if ticker not in data.config.targets:
            context["buy_error"] = f"'{ticker}' is not a target ticker"
            return seams.templates.TemplateResponse(request, "plan.html", context)
        if amount is None:
            context["buy_error"] = BUY_FORM_ERROR
            return seams.templates.TemplateResponse(request, "plan.html", context)

        price = data.prices_map.get(ticker)
        if price is None or price <= 0:
            context["buy_error"] = f"no usable price for {ticker}"
            return seams.templates.TemplateResponse(request, "plan.html", context)

        cash = data.config.cash
        cash_after = round(cash - amount, 2)
        context["buy_preview"] = {
            "ticker": ticker,
            "amount": amount,
            "price": price,
            "shares": amount / price,
            # Pre-formatted so the template stays dumb and a negative cash
            # balance renders as "-$250.00", not "$-250.00".
            "amount_label": f"${amount:,.2f}",
            "price_label": f"${price:,.2f}",
            "shares_label": f"{amount / price:.3f}",
            "cash_before_label": f"${cash:,.2f}",
            "cash_after_label": (
                f"-${abs(cash_after):,.2f}" if cash_after < 0 else f"${cash_after:,.2f}"
            ),
            # Only meaningful when the file actually has a cash line; with
            # none, config.cash is 0 and the write leaves cash alone.
            "has_cash_line": cash > 0,
            # record_purchase refuses to write a negative cash balance.
            "insufficient_cash": 0 < cash < amount,
        }
        return seams.templates.TemplateResponse(request, "plan.html", context)

    @app.post("/plan/buy/confirm")
    async def buy_confirm(request: Request):
        """Record the previewed buy in portfolio.yaml (the one config write).

        Adds the shares to the ticker's position line and subtracts the
        dollars from the ``cash:`` line, both through record.py's line
        editor (comments and layout survive). The rendered plan is then
        recomputed from the edited values so the page shows the new state.
        """
        data, error = await run_in_threadpool(_load_page, seams)
        if error is not None:
            return _error_response(seams, request, error)
        context, error = _plan_page_context(seams, data)
        if error is not None:
            return _error_response(seams, request, error)
        context.update(buy_error=None, buy_preview=None, buy_recorded=None)

        form = _parse_form(await request.body())
        ticker = (form.get("ticker") or "").strip()
        amount = _positive_amount(form.get("amount"))
        if ticker not in data.config.targets:
            context["buy_error"] = f"'{ticker}' is not a target ticker"
            return seams.templates.TemplateResponse(request, "plan.html", context)
        if amount is None:
            context["buy_error"] = BUY_FORM_ERROR
            return seams.templates.TemplateResponse(request, "plan.html", context)

        price = data.prices_map.get(ticker)
        if price is None or price <= 0:
            context["buy_error"] = f"no usable price for {ticker}"
            return seams.templates.TemplateResponse(request, "plan.html", context)

        try:
            edit = await run_in_threadpool(
                record_purchase,
                seams.config_path,
                ticker,
                amount / price,
                cash_dollars=amount,
            )
        except PortfolioEditError as exc:
            context["buy_error"] = str(exc)
            return seams.templates.TemplateResponse(request, "plan.html", context)

        # Rebuild the whole page from the values record.py just wrote, so the
        # contribution plan and guidance below the confirmation reflect the
        # new position instead of the pre-buy one.
        updated = _post_purchase_page(seams, data, edit, ticker)
        context, error = _plan_page_context(seams, updated)
        if error is not None:
            return _error_response(seams, request, error)
        context.update(
            buy_error=None,
            buy_preview=None,
            buy_recorded=_format_purchase(edit, ticker, amount, price),
        )
        return seams.templates.TemplateResponse(request, "plan.html", context)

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
                recorded=None,
                record_warnings=[],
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
        )
        context = _base_context(seams, data, active="paycheck")
        context.update(
            _plan_context(data, amount, description, plan),
            form_error=None,
            result=True,
            submitted_income=income,
            recorded=None,
            record_warnings=[],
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

    @app.get("/setup")
    def setup_page(request: Request):
        """First-run setup form (v4, M14); only meaningful with no config."""
        if seams.config_path.exists():
            return RedirectResponse("/", status_code=303)
        return seams.templates.TemplateResponse(
            request,
            "setup.html",
            {"active": None, "now_dt": seams.now(), "form_error": None, "values": {}},
        )

    @app.post("/setup")
    async def setup_post(request: Request):
        """Validate the form, write portfolio.yaml, and reload into the dashboard.

        This is the only config write the app makes besides its own state
        (v4PLAN.md). The written file is validated by config.py's own loader
        and verified by reading it back, so the CLI accepts it by construction.
        """
        if seams.config_path.exists():
            return RedirectResponse("/", status_code=303)
        form = _parse_form(await request.body())
        context = {
            "active": None,
            "now_dt": seams.now(),
            "form_error": None,
            "values": form,
        }
        section, form_error = _build_setup_section(form)
        if form_error is None:
            error = _write_setup_config(seams, section)
            if error is not None:
                form_error = str(error)
        if form_error is not None:
            context["form_error"] = form_error
            return seams.templates.TemplateResponse(request, "setup.html", context)
        return RedirectResponse("/", status_code=303)


def _build_setup_section(
    form: dict[str, str],
) -> tuple[dict[str, Any] | None, str | None]:
    """Parse the setup form into a ``portfolio:`` section, or an error message.

    Structural parsing only (line shape, numbers, duplicates). Semantic rules
    — weight sum, contribution exclusivity, signs — belong to config.py, which
    is the final arbiter via ``load_config`` on the written file; this
    function must never become a second, drifting validator.
    """
    assets_text = (form.get("assets") or "").strip()
    targets: dict[str, float] = {}
    for line in assets_text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) != 2:
            return None, (
                f"Asset line '{line}' must be 'TICKER WEIGHT', e.g. 'VTI 70'"
            )
        ticker, weight_text = parts[0].upper(), parts[1]
        try:
            weight = float(weight_text)
        except ValueError:
            return None, f"Weight '{weight_text}' for {ticker} is not a number"
        if ticker in targets:
            return None, f"Duplicate asset '{ticker}'"
        targets[ticker] = weight
    if not targets:
        return None, "List at least one asset, e.g. 'VTI 70'"

    section: dict[str, Any] = {"targets": targets}
    threshold_text = (form.get("threshold") or "").strip()
    if threshold_text:
        try:
            section["drift_threshold_points"] = float(threshold_text)
        except ValueError:
            return None, f"Threshold '{threshold_text}' is not a number"

    # Contribution models: at most one of (fixed amount) and (percent +
    # income). Whatever combination the form yields, config.py's
    # _validate_contribution is what rejects a bad one.
    for key, label in (
        ("contribution_amount", "contribution"),
        ("percent_of_income", "percent_of_income"),
        ("income", "income"),
    ):
        raw = (form.get(key) or "").strip()
        if not raw:
            continue
        try:
            section[label] = float(raw)
        except ValueError:
            return None, f"{label} '{raw}' is not a number"
    return section, None


def _write_setup_config(
    seams: WebSeams, section: dict[str, Any]
) -> Exception | None:
    """Validate, write, and round-trip-verify the first-run config.

    Returns ``None`` on success, or the error to show on the setup form.
    The candidate YAML is validated in a temp file beside the target with
    config.py's ``load_config`` (the CLI's own loader), moved into place
    with ``os.replace`` only after it passes, then read back and diffed
    against the validated values before success is declared — the user is
    never left with a config the CLI would reject.
    """
    text = yaml.safe_dump({"portfolio": section}, sort_keys=False)
    temp_path = seams.config_path.with_name(f".{seams.config_path.name}.setup.tmp")
    replaced = False
    try:
        temp_path.write_text(text, encoding="utf-8")
        try:
            candidate = load_config(temp_path)
        except ConfigError as exc:
            # The validator quotes the file it read; relabel the temp path so
            # the user sees the config they are about to get, not a temp file.
            return ConfigError(
                str(exc).replace(str(temp_path), str(seams.config_path))
            )
        os.replace(temp_path, seams.config_path)
        replaced = True
        written = load_config(seams.config_path)
    except (ConfigError, OSError) as exc:
        # Never leave a rejected config behind: if the replace landed but the
        # read-back failed, remove the file rather than hand the user (and
        # the CLI) something invalid.
        if replaced:
            seams.config_path.unlink(missing_ok=True)
        return exc
    finally:
        temp_path.unlink(missing_ok=True)  # no-op after a successful replace
    mismatch = _config_diff(candidate, written)
    if mismatch is not None:
        # The file is loader-valid but not what the user entered — a bug in
        # the dump path, so remove it and let the user retry, never declare
        # success over it.
        seams.config_path.unlink(missing_ok=True)
        return ConfigError(
            f"setup write failed round-trip verification: {mismatch}"
        )
    return None


def _config_diff(
    intended: PortfolioConfig, written: PortfolioConfig
) -> str | None:
    """Compare the validated candidate against the read-back file.

    Both went through the same loader, so a difference can only mean the
    YAML dump/load cycle is not value-preserving for these inputs — which
    must never be declared a success.
    """
    if intended.targets != written.targets:
        return f"targets {intended.targets!r} != {written.targets!r}"
    if (
        intended.drift_threshold_points != written.drift_threshold_points
        or intended.contribution != written.contribution
        or intended.positions != written.positions
        or intended.cash != written.cash
    ):
        return f"{intended!r} != {written!r}"
    return None


# Serializes the cache read-modify-write (update_cache) across requests: with
# `_load_page` running in the threadpool, two concurrent requests could
# otherwise interleave load_cache -> write_text and lose an update (issue #41).
# In-process only; a second writer *process* would need fcntl file locks, which
# the backlog keeps pinned until that actually shows up.
_CACHE_WRITE_LOCK = threading.Lock()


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
            with _CACHE_WRITE_LOCK:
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


def _plan_page_context(seams: WebSeams, data: PageData) -> tuple[dict, Exception | None]:
    """The plan page's context (contribution + guidance), or its error.

    Shared by GET /plan and the two buy routes so every render of
    plan.html shows the same contribution plan above the buy form.
    """
    try:
        amount, description = resolve_contribution(
            income_override=None,
            fixed_amount=data.config.contribution.amount,
            percent_of_income=data.config.contribution.percent_of_income,
            default_income=data.config.contribution.income,
        )
    except ValueError as exc:
        return {}, exc
    plan = make_plan(
        amount,
        data.config.targets,
        data.config.positions,
        data.prices_map,
    )
    return _base_context(seams, data, active="plan") | _plan_context(
        data, amount, description, plan
    ), None


def _record_paycheck(seams: WebSeams, income: float) -> tuple[list[str], list[str]]:
    """Persist *income* as the config's income and as a cash increment.

    Returns (recorded, warnings): the lines describing what changed, and
    the lines describing what could not be changed. A config without an
    ``income:`` line (fixed-contribution configs) or without a ``cash:``
    line is not an error — the CLI warns the same way.
    """
    recorded: list[str] = []
    warnings: list[str] = []
    try:
        update_income(seams.config_path, income)
    except (ConfigError, OSError) as exc:
        warnings.append(f"income not updated: {exc}")
    else:
        recorded.append(f"income set to ${income:,.2f}")

    try:
        cash_edit = record_cash_increment(seams.config_path, income)
    except PortfolioEditError as exc:
        warnings.append(f"cash not updated: {exc}")
    else:
        if cash_edit.previous_cash is not None:
            recorded.append(
                f"cash ${cash_edit.previous_cash:,.2f} \u2192 "
                f"${cash_edit.new_cash:,.2f}"
            )
        else:
            warnings.append("no 'cash:' line in the config; cash left alone")
    return recorded, warnings


def _format_purchase(
    edit: PurchaseEdit, ticker: str, amount: float, price: float
) -> str:
    """One-line confirmation of a recorded buy (mirrors `pb buy`'s output)."""
    line = (
        f"Recorded ${amount:,.2f} of {ticker} at ${price:,.2f}/share \u2192 "
        f"+{edit.shares_added:.3f} shares (new total: {edit.new_shares:.3f})"
    )
    if edit.previous_cash is not None:
        line += (
            f"; cash ${edit.previous_cash:,.2f} \u2192 ${edit.new_cash:,.2f}"
        )
    return line


def _post_purchase_page(
    seams: WebSeams, data: PageData, edit: PurchaseEdit, ticker: str
) -> PageData:
    """Re-derive the page's numbers from the values record.py just wrote.

    Reloading the config would mean a second price fetch; record_purchase
    already reports the exact shares and cash it wrote, so the config and
    drift report are rebuilt from those instead.
    """
    positions = dict(data.config.positions)
    positions[ticker] = edit.new_shares
    cash = data.config.cash if edit.new_cash is None else edit.new_cash
    config = replace(data.config, positions=positions, cash=cash)
    prices_map = {entry.ticker: entry.price for entry in data.resolved}
    report = compute_drift(config.targets, positions, prices_map, cash)
    return replace(data, config=config, report=report, prices_map=prices_map)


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
