"""Command-line interface for portfolio-balancer."""

from __future__ import annotations

import argparse
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

from .alerting import (
    RE_ALERT_INTERVAL,
    DEFAULT_ALERT_STATE_PATH,
    AlertRecord,
    AlertStateError,
    load_alert_state,
    priority_for,
    save_alert_state,
    should_alert,
)
from .config import ConfigError, PortfolioConfig, load_config, update_income
from .drift import AssetDrift, DriftReport, compute_drift
from .history import (
    DEFAULT_HISTORY_PATH,
    WATCHDOG_MAX_GAP_DAYS,
    append_history,
    load_history,
    parse_timestamp_utc,
    watchdog_is_due,
)
from .notify import NotifyError, send_ntfy_message
from .prices import fetch_prices_best_effort
from .record import PortfolioEditError, record_cash_increment, record_purchase
from .rebalance import (
    RESTORED_EPSILON_POINTS,
    RebalancePlan,
    make_plan,
    resolve_contribution,
)
from .state import (
    DEFAULT_CACHE_PATH,
    CacheError,
    PriceEntry,
    ResolvedPrice,
    PriceUnavailableError,
    format_as_of,
    load_cache,
    resolve_prices,
    update_cache,
    utc_now_iso,
)

# Module-level so tests can point the cache at a temp path.
CACHE_PATH = DEFAULT_CACHE_PATH
# Module-level so tests can point the history at a temp path.
HISTORY_PATH = DEFAULT_HISTORY_PATH
# Module-level so tests can point the alert-state file at a temp path.
ALERT_STATE_PATH = DEFAULT_ALERT_STATE_PATH


# Exit code for notification problems (missing topic, delivery failure),
# kept distinct from exit 1 (config/data errors).
NOTIFY_EXIT_CODE = 2

# Exit code for a drift breach (any asset at or past the alert threshold),
# kept distinct from exits 1 and 2 so cron can react to drift specifically.
BREACH_EXIT_CODE = 3

# Watchdog alert identity: single source for the ntfy title and priority so
# the dry-run prose, the send call, and the confirmation line cannot drift.
WATCHDOG_TITLE = "Watchdog: nightly portfolio job silent"
WATCHDOG_PRIORITY = 4


def main(argv: list[str] | None = None) -> int:
    """Entry point for the `pb` console script. Returns a process exit code."""
    # Shared options for the root parser and every subcommand, so --config
    # works both before and after the subcommand name.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--config",
        # SUPPRESS keeps the root parser's value when the flag is given
        # before the subcommand; an explicit flag on the subcommand wins.
        default=argparse.SUPPRESS,
        type=Path,
        help=(
            "Path to portfolio.yaml (default: cwd/portfolio.yaml, falling back "
            "to ~/.config/portfolio_balancer/portfolio.yaml)"
        ),
    )

    parser = argparse.ArgumentParser(
        prog="pb",
        description="Track a target allocation and plan rebalancing.",
        parents=[common],
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    check_parser = subparsers.add_parser(
        "check",
        parents=[common],
        help="Load the config and print a summary of your targets.",
    )
    check_parser.add_argument(
        "--notify",
        action="store_true",
        help="Push the drift report to the configured ntfy topic after printing.",
    )
    plan_parser = subparsers.add_parser(
        "plan",
        parents=[common],
        help="Plan how to deploy this paycheck's contribution.",
    )
    plan_parser.add_argument(
        "--income",
        type=float,
        default=None,
        help="Override the income base for a percent_of_income contribution.",
    )
    plan_parser.add_argument(
        "--notify",
        action="store_true",
        help="Push the drift report and plan to the configured ntfy topic after printing.",
    )
    paycheck_parser = subparsers.add_parser(
        "paycheck",
        parents=[common],
        help="Plan one paycheck by amount and optionally persist it as income.",
    )
    paycheck_parser.add_argument(
        "amount",
        type=float,
        help="Paycheck amount in dollars (must be positive).",
    )
    paycheck_parser.add_argument(
        "--notify",
        action="store_true",
        help="Push the drift report and plan to the configured ntfy topic after printing.",
    )
    subparsers.add_parser(
        "send-test-alert",
        parents=[common],
        help="Send a short test message to the configured ntfy topic.",
    )
    history_parser = subparsers.add_parser(
        "history",
        parents=[common],
        help="Print recent check runs from the local history file.",
    )
    history_parser.add_argument(
        "--last",
        type=int,
        default=10,
        help="Number of entries to print, newest first (default: 10).",
    )
    buy_parser = subparsers.add_parser(
        "buy",
        parents=[common],
        help="Record a purchase: add shares to positions in the config YAML.",
    )
    buy_parser.add_argument(
        "ticker",
        help="Target ticker to buy (must appear in 'targets' in the config).",
    )
    buy_parser.add_argument(
        "amount",
        type=float,
        help="Dollar amount invested (must be greater than 0).",
    )
    alert_parser = subparsers.add_parser(
        "alert",
        parents=[common],
        help="Nightly drift check: ping ntfy only when a breach earns it.",
    )
    alert_parser.add_argument(
        "--alert-state",
        type=Path,
        default=None,
        help="Override the alert-state file path for this run only.",
    )
    alert_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would or would not alert and why; send nothing, write nothing.",
    )
    # Optional subcommand: no subcommand keeps the plain `pb alert` flow.
    alert_subparsers = alert_parser.add_subparsers(dest="alert_command")
    alert_state_create_parser = alert_subparsers.add_parser(
        "state-create",
        parents=[common],
        help="Seed the alert-state file with an empty state; never touch an existing one.",
    )
    alert_state_create_parser.add_argument(
        "--alert-state",
        type=Path,
        default=argparse.SUPPRESS,
        help="Override the alert-state file path to seed.",
    )
    watchdog_parser = subparsers.add_parser(
        "watchdog",
        parents=[common],
        help="Alert via ntfy when the nightly job has been silent for too long.",
    )
    watchdog_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print exactly what would happen and why; send nothing.",
    )
    serve_parser = subparsers.add_parser(
        "serve",
        parents=[common],
        help="Serve a local web view of the portfolio.",
        description=(
            "Serve a local web view over the same engine as the CLI. Reading "
            "is the default, but two explicit confirm actions (Record "
            "paycheck, Buy from cash) write portfolio.yaml. WARNING: the UI "
            "has NO authentication; binding to localhost only is the "
            "security model. Overriding --host exposes the UI to the network "
            "at your own risk — anyone who can reach the port could edit "
            "your config, not just read it."
        ),
    )
    serve_parser.add_argument(
        "--host",
        default="127.0.0.1",
        help=(
            "Address to bind (default: 127.0.0.1). The UI has no "
            "authentication — localhost-only binding is the security model; "
            "binding elsewhere exposes it to the network at your own risk."
        ),
    )
    serve_parser.add_argument(
        "--port",
        type=int,
        default=8377,
        help="Port to serve on (default: 8377).",
    )
    gui_parser = subparsers.add_parser(
        "gui",
        parents=[common],
        help="Open the portfolio in a native desktop window.",
        description=(
            "Open the same web view as `pb serve` in a native window via "
            "pywebview (v4 desktop shell). Needs a desktop session and the "
            "desktop extra (pywebview); a second instance points at the "
            "running one instead of double-binding. On headless machines use "
            "--self-test to boot the server and probe /healthz without a "
            "window."
        ),
    )
    gui_parser.add_argument(
        "--self-test",
        action="store_true",
        help=(
            "Boot the server, probe /healthz, and exit 0/1 without opening a "
            "window (for CI / headless verification)."
        ),
    )

    args = parser.parse_args(argv)
    config_path = getattr(args, "config", None) or discover_config_path()

    if args.command == "check":
        return _cmd_check(config_path, notify=args.notify)
    if args.command == "send-test-alert":
        return _cmd_send_test_alert(config_path)
    if args.command == "history":
        return _cmd_history(args.last)
    if args.command == "paycheck":
        return _cmd_paycheck(config_path, args.amount, notify=args.notify)
    if args.command == "buy":
        return _cmd_buy(config_path, args.ticker, args.amount)
    if args.command == "alert":
        if getattr(args, "alert_command", None) == "state-create":
            return _cmd_alert_state_create(alert_state=args.alert_state)
        return _cmd_alert(
            config_path, alert_state=args.alert_state, dry_run=args.dry_run
        )
    if args.command == "watchdog":
        return _cmd_watchdog(config_path, dry_run=args.dry_run)
    if args.command == "serve":
        return _cmd_serve(config_path, host=args.host, port=args.port)
    if args.command == "gui":
        # Lazy import: the rest of the CLI must work without the desktop
        # extra (pywebview) installed.
        from .gui import run_gui, run_self_test

        return run_self_test(config_path) if args.self_test else run_gui(config_path)
    return _cmd_plan(config_path, args.income, notify=args.notify)


def discover_config_path(*, cwd: Path | None = None, home: Path | None = None) -> Path:
    """Find the default config: cwd first, then the per-user config dir."""
    current_dir = Path.cwd() if cwd is None else Path(cwd)
    home_dir = Path.home() if home is None else Path(home)
    local = current_dir / "portfolio.yaml"
    if local.is_file():
        return local
    user_config = home_dir / ".config" / "portfolio_balancer" / "portfolio.yaml"
    return user_config if user_config.is_file() else local


def _cmd_serve(config_path: Path, *, host: str, port: int) -> int:
    """Serve the web UI via uvicorn; 0 on success, 1 on an
    out-of-range port or a failed trial bind.

    The trial bind happens BEFORE importing the web package so the
    port-in-use path works even when web/app.py is absent (and so the rest
    of the CLI never needs uvicorn at import time).
    """
    import socket

    # Out-of-range ports would raise OverflowError (not OSError) from bind(),
    # producing a traceback instead of a clean error (issue #39); reject them
    # up front. Port 0 is excluded: it would ask the OS for an ephemeral
    # port, which the trial bind cannot meaningfully pre-check for uvicorn.
    if not 1 <= port <= 65535:
        print(
            f"error: --port must be between 1 and 65535, got {port}",
            file=sys.stderr,
        )
        return 1

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((host, port))
    except OSError:
        print(
            f"error: cannot serve on {host}:{port} — address already in use",
            file=sys.stderr,
        )
        return 1

    import uvicorn

    from .web.app import create_app

    uvicorn.run(create_app(config_path), host=host, port=port, log_level="info")
    return 0


def _cmd_check(config_path: Path, *, notify: bool) -> int:
    try:
        config = load_config(config_path)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(f"Config: {config_path}")
    print("Targets:")
    for ticker, weight in config.targets.items():
        print(f"  {ticker}: {weight:g}%")
    print(f"Drift threshold: {config.drift_threshold_points:g} points")
    print(f"Contribution default: {config.contribution.describe()}")
    prices = _print_price_table(list(config.targets))
    if prices is None:
        return 1

    report = compute_drift(config.targets, config.positions, prices, config.cash)
    drift_text = _format_drift(report, config.drift_threshold_points)
    print(drift_text)

    breach = _has_breach(report, config.drift_threshold_points)
    _append_history_entry(report, prices, breach)
    if notify:
        notify_code = _push_report(config, "Portfolio check", drift_text)
        if notify_code != 0:
            return notify_code
        return BREACH_EXIT_CODE if breach else 0
    return BREACH_EXIT_CODE if breach else 0


def _cmd_plan(config_path: Path, income: float | None, *, notify: bool) -> int:
    try:
        config = load_config(config_path)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    try:
        amount, description = resolve_contribution(
            income_override=income,
            fixed_amount=config.contribution.amount,
            percent_of_income=config.contribution.percent_of_income,
            default_income=config.contribution.income,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    return _run_plan(config_path, config, amount, description, notify=notify)


def _cmd_paycheck(config_path: Path, paycheck_amount: float, *, notify: bool) -> int:
    """Plan one paycheck by command-line amount, then offer to persist it.

    The amount replaces the config's income base; after printing the plan
    (exactly like `pb plan`), the user is asked whether to rewrite the
    `income:` value in the config so the next `pb plan` uses this paycheck.
    """
    if paycheck_amount <= 0:
        print(
            f"error: paycheck amount must be a positive number, got {paycheck_amount}",
            file=sys.stderr,
        )
        return 1

    try:
        config = load_config(config_path)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if config.contribution.percent_of_income is None:
        print(
            "error: pb paycheck requires 'percent_of_income' in the contribution "
            "section of your config",
            file=sys.stderr,
        )
        return 1

    try:
        amount, description = resolve_contribution(
            income_override=paycheck_amount,
            fixed_amount=config.contribution.amount,
            percent_of_income=config.contribution.percent_of_income,
            default_income=config.contribution.income,
            source_label="paycheck amount",
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    exit_code = _run_plan(config_path, config, amount, description, notify=notify)
    # Only offer the update when the plan actually printed (exit codes
    # 0/2/3); a hard failure (exit 1) means nothing useful to persist yet.
    if exit_code != 1:
        _offer_income_update(config_path, paycheck_amount)
    return exit_code


def _offer_income_update(config_path: Path, paycheck_amount: float) -> None:
    """Ask whether to persist *paycheck_amount* as the config's income.

    Any answer other than y/yes, EOF, or interrupt skips the update
    silently. A failed update warns on stderr but never changes the exit
    code: the plan itself already printed successfully.
    """
    prompt = f"Set income in {config_path} to ${paycheck_amount:,.2f}? [y/N]"
    try:
        answer = input(prompt).strip().lower()
    except (EOFError, KeyboardInterrupt, OSError):
        # Non-interactive stdin (cron, piped input) behaves like EOF.
        return
    if answer not in ("y", "yes"):
        return
    try:
        update_income(config_path, paycheck_amount)
    except (OSError, ConfigError) as exc:
        print(
            f"warning: could not update income in {config_path}: {exc}",
            file=sys.stderr,
        )
        return
    print(f"Updated income in {config_path} to ${paycheck_amount:,.2f}.")
    # #22: the paycheck also lands in the cash line, when the file has one.
    try:
        cash_edit = record_cash_increment(config_path, paycheck_amount)
    except PortfolioEditError as exc:
        print(
            f"warning: could not update cash in {config_path}: {exc}",
            file=sys.stderr,
        )
        return
    if cash_edit.previous_cash is not None:
        print(
            f"Cash: ${cash_edit.previous_cash:,.2f} \u2192 ${cash_edit.new_cash:,.2f}"
        )


def _run_plan(
    config_path: Path,
    config: PortfolioConfig,
    amount: float,
    description: str,
    *,
    notify: bool,
) -> int:
    """Print the plan for *amount* and return the exit code.

    Shared body of `pb plan` and `pb paycheck`, after contribution
    resolution. Keeps the plan/notify/breach exit-code semantics identical:
    0 or BREACH_EXIT_CODE normally, NOTIFY_EXIT_CODE on notify failure.
    """
    print(f"Config: {config_path}")
    print(f"Deploying ${amount:,.2f} ({description})")

    prices = _print_price_table(list(config.targets))
    if prices is None:
        return 1

    try:
        report = compute_drift(config.targets, config.positions, prices, config.cash)
        plan = make_plan(amount, config.targets, config.positions, prices)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    drift_text = _format_drift(report, config.drift_threshold_points)
    guidance_text = _format_guidance(plan, prices, config.targets)
    print(drift_text)
    print(guidance_text)

    breach = _has_breach(report, config.drift_threshold_points)
    if notify:
        notify_code = _push_report(
            config,
            "Portfolio plan",
            f"{drift_text}\n{guidance_text}",
        )
        if notify_code != 0:
            return notify_code
        return BREACH_EXIT_CODE if breach else 0
    return BREACH_EXIT_CODE if breach else 0


def _cmd_buy(config_path: Path, ticker: str, amount: float) -> int:
    """Record a purchase of *amount* dollars of *ticker* in the config YAML.

    Fetches the ticker's price (fresh, with cache fallback), converts
    dollars to shares, and edits portfolio.yaml in place — the ticker's
    position line grows by the new shares (rounded to 3 decimals) and the
    cash line, when present, shrinks by the dollar amount. Comments and
    layout survive the edit; anything the editor cannot handle safely is
    an explicit error, never a silent rewrite.
    """
    if not math.isfinite(amount) or amount <= 0:
        print("error: amount must be a positive dollar amount", file=sys.stderr)
        return 1

    try:
        config = load_config(config_path)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if ticker not in config.targets:
        print(
            f"error: '{ticker}' is not a target ticker; "
            f"add it to 'targets' in {config_path} first",
            file=sys.stderr,
        )
        return 1

    price = _resolve_buy_price(ticker)
    if price is None:
        return 1

    try:
        edit = record_purchase(
            config_path, ticker, amount / price, cash_dollars=amount
        )
    except PortfolioEditError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(
        f"Bought ${amount:,.2f} of {ticker} at ${price:,.2f}/share "
        f"\u2192 +{edit.shares_added:.3f} shares "
        f"(new total: {edit.new_shares:.3f})"
    )
    if edit.previous_cash is not None:
        print(
            f"Cash: ${edit.previous_cash:,.2f} \u2192 ${edit.new_cash:,.2f}"
        )
    return 0


def _resolve_buy_price(ticker: str) -> float | None:
    """Resolve one ticker's price through the shared fetch/cache/resolve flow.

    Reuses _resolve_and_print_prices (the same flow `pb check`/`plan`/`alert`
    use) for the single bought ticker, then rejects the non-positive prices
    that the shared flow itself would accept. Returns the price, or None
    after an error has been printed to stderr.
    """
    resolved = _resolve_and_print_prices([ticker])
    if resolved is None:
        return None
    entry = resolved[0]
    if entry.price <= 0:
        print(
            f"error: no usable price for {ticker} (got ${entry.price:,.2f})",
            file=sys.stderr,
        )
        return None
    return entry.price


def _has_breach(report: DriftReport, threshold_points: float) -> bool:
    """True when any asset is at or past the alert threshold (same test
    _format_drift uses to mark a line ALERT)."""
    return any(
        asset.absolute_drift_points >= threshold_points for asset in report.assets
    )


def _append_history_entry(
    report: DriftReport, prices: dict[str, float], breach: bool
) -> None:
    """Append one flat snapshot of this check run to the history file.

    A history-write failure must not fail the command: warn on stderr and
    keep going, mirroring the cache-write handling in _print_price_table.
    """
    entry = {
        "prices": dict(prices),
        "weights_percent": {
            asset.ticker: asset.weight_percent for asset in report.assets
        },
        "drift_points": {asset.ticker: asset.drift_points for asset in report.assets},
        "cash": report.cash,
        "breach": breach,
    }
    try:
        append_history(entry, HISTORY_PATH)
    except OSError as exc:
        print(
            f"warning: could not append to history file {HISTORY_PATH}: {exc}",
            file=sys.stderr,
        )


def _cmd_history(last: int) -> int:
    if last < 0:
        print("error: --last must be non-negative", file=sys.stderr)
        return 1

    entries = load_history(HISTORY_PATH)
    if not entries:
        print("No history yet.")
        return 0

    for entry in reversed(entries[-last:] if last else []):
        print(_format_history_entry(entry))
    return 0


def _format_history_entry(entry: dict) -> str:
    """One compact history line: timestamp, per-asset weight and signed
    drift, cash balance, and a BREACH marker when the run breached.

    New entries record the cash balance in dollars (``cash``); older entries
    recorded a share of the invested+cash total (``cash_percent``) and keep
    rendering through the fallback.
    """
    parts = [str(entry.get("timestamp", "?"))]
    weights = entry.get("weights_percent") or {}
    drifts = entry.get("drift_points") or {}
    for ticker, weight in weights.items():
        drift = drifts.get(ticker, 0.0)
        parts.append(f"{ticker} {weight:.1f}% ({drift:+.1f})")
    if "cash" in entry:
        parts.append(f"cash ${entry['cash']:,.2f}")
    else:
        parts.append(f"cash {entry.get('cash_percent', 0.0):.1f}%")
    line = "  ".join(parts)
    if entry.get("breach"):
        line += "  BREACH"
    return line


def _cmd_send_test_alert(config_path: Path) -> int:
    try:
        config = load_config(config_path)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    exit_code = _push_report(
        config,
        "Test alert",
        "Test alert from portfolio-balancer: notifications are wired up correctly.",
    )
    if exit_code == 0:
        print(f"Test alert sent to ntfy topic '{config.ntfy_topic}'.")
    return exit_code


def _alert_now() -> datetime:
    """Current UTC time for alert dedupe decisions (tests monkeypatch this).

    The clock lives at the CLI boundary so alerting.should_alert stays a
    pure function with an injected *now*; it must be tz-aware because the
    stored alert timestamps resolve to UTC.
    """
    return datetime.now(timezone.utc)


def _cmd_alert_state_create(*, alert_state: Path | None) -> int:
    """`pb alert state-create`: seed the alert-state file with an empty state.

    Pure local operation: never loads portfolio.yaml, fetches prices, appends
    history, or sends notifications. Idempotent — an existing file is left
    completely untouched. Uses alerting.save_alert_state so the on-disk format
    matches every other writer (including parent-directory creation).
    """
    state_path = alert_state if alert_state is not None else ALERT_STATE_PATH
    try:
        if state_path.is_file():
            print(f"alert state already exists: {state_path}")
            return 0
        if state_path.exists():
            # A directory (or other non-regular file) at the target can never
            # hold the state; seeding into it is impossible and silently
            # exiting 0 would mask the misconfiguration.
            print(
                f"error: alert state path exists but is not a file: {state_path}",
                file=sys.stderr,
            )
            return 1
        save_alert_state({}, state_path)
    except (AlertStateError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"alert state created: {state_path}")
    return 0


def _cmd_alert(config_path: Path, *, alert_state: Path | None, dry_run: bool) -> int:
    """M7: the nightly alert run — a dedupe-gated ntfy push for drift breaches.

    Unlike `check`/`plan`, exit 0 on any successful run (breach or not):
    alerting is the job, not a side effect. Nonzero only on errors — 1 for
    config/price/state problems, NOTIFY_EXIT_CODE for a missing topic or
    delivery failure. Every non-dry-run appends one history record with a
    'status' key ('ok' or 'error'); state is written on send only, so a
    failed delivery retries the next night.
    """
    try:
        config = load_config(config_path)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        # #24: even a config failure records the run, mirroring the
        # no-price path below (report=None omits the snapshot keys).
        if not dry_run:
            _append_alert_history(None, {}, False, status="error", error=str(exc))
        return 1

    state_path = alert_state if alert_state is not None else ALERT_STATE_PATH
    threshold = config.drift_threshold_points

    resolved = _resolve_and_print_prices(list(config.targets))
    if resolved is None:
        # Dry runs never touch history, even on failure.
        if not dry_run:
            _append_alert_history(
                None, {}, False, status="error", error="no price available"
            )
        return 1
    prices = {entry.ticker: entry.price for entry in resolved}

    now = _alert_now()
    report = compute_drift(config.targets, config.positions, prices, config.cash)
    breach_assets = [
        asset
        for asset in report.assets
        if asset.absolute_drift_points >= threshold
    ]

    try:
        states = load_alert_state(state_path)
    except AlertStateError as exc:
        print(f"error: {exc}", file=sys.stderr)
        if not dry_run:
            _append_alert_history(
                report, prices, bool(breach_assets), status="error", error=str(exc)
            )
        return 1

    firing: list[tuple[AssetDrift, AlertRecord | None]] = []
    for asset in breach_assets:
        record = states.get(asset.ticker)
        if should_alert(record, asset.absolute_drift_points, threshold, now):
            firing.append((asset, record))

    print(_format_drift(report, threshold))

    if dry_run:
        _print_dry_run_decisions(breach_assets, states, threshold, now)
        return 0

    if not firing:
        if not breach_assets:
            print(
                f"No assets at or past the {threshold:g}-point drift "
                "threshold; nothing to do."
            )
        else:
            print(
                f"{len(breach_assets)} breached asset(s) suppressed by "
                "dedupe; nothing to send."
            )
        _append_alert_history(report, prices, bool(breach_assets), status="ok")
        return 0

    if not config.ntfy_topic:
        print(
            "error: pb alert requires an 'ntfy_topic' in the portfolio section "
            "of your config",
            file=sys.stderr,
        )
        _append_alert_history(
            report, prices, True, status="error", error="no ntfy_topic configured"
        )
        return NOTIFY_EXIT_CODE

    worst_drift = max(asset.absolute_drift_points for asset, _record in firing)
    priority = priority_for(worst_drift, threshold)
    body = _format_alert_body(report, firing, config, resolved)
    try:
        send_ntfy_message(
            config.ntfy_topic, "Portfolio alert", body, priority=priority
        )
    except NotifyError as exc:
        print(f"error: {exc}", file=sys.stderr)
        _append_alert_history(report, prices, True, status="error", error=str(exc))
        return NOTIFY_EXIT_CODE

    # Update state on send only: delivered alerts advance the dedupe clock;
    # suppressed assets keep their existing records untouched.
    updated_states = dict(states)
    for asset, _record in firing:
        updated_states[asset.ticker] = AlertRecord(
            drift_points=asset.absolute_drift_points,
            alerted_at=now.isoformat(),
        )
    try:
        save_alert_state(updated_states, state_path)
    except AlertStateError as exc:
        print(f"error: {exc}", file=sys.stderr)
        _append_alert_history(report, prices, True, status="error", error=str(exc))
        return 1

    _append_alert_history(report, prices, True, status="ok")
    print(f"Alert sent to ntfy topic '{config.ntfy_topic}' (priority {priority}).")
    return 0


def _cmd_watchdog(config_path: Path, *, dry_run: bool) -> int:
    """Watchdog for the nightly job: ntfy-alert when it has gone silent.

    Cron swallows exit codes, so a dead nightly job is otherwise invisible;
    this reads `pb history` and pings when the newest successful run is at
    least WATCHDOG_MAX_GAP_DAYS old (or none is recorded). Exit-code contract
    mirrors `pb alert`: 0 on any successful run (due-and-sent, due-but-dry-run,
    or not due), NOTIFY_EXIT_CODE for notification problems, 1 for config errors.

    The watchdog deliberately does NOT append its own runs to the history
    file: a self-recorded 'ok' entry would reset the last-successful-run
    clock and silence the watchdog forever. No dedupe state either — a daily
    cron ping while the job stays broken is the intended behavior.
    """
    try:
        config = load_config(config_path)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    entries = load_history(HISTORY_PATH)
    now = _alert_now()
    due, last_success = watchdog_is_due(entries, now)

    if last_success is None:
        print("no successful run recorded")
        detail = "No successful run recorded."
    else:
        last_ts = parse_timestamp_utc(last_success["timestamp"])
        # Clamp at 0: a future-dated entry (host clock skew) would otherwise
        # print a negative "days ago"; due/not-due is unaffected either way.
        days_ago = max(0.0, (now - last_ts).total_seconds() / 86400)
        print(
            f"last successful run: {last_success['timestamp']} "
            f"({days_ago:.1f} days ago)"
        )
        detail = (
            f"No successful run in >= {WATCHDOG_MAX_GAP_DAYS} days "
            f"(last: {days_ago:.1f} days ago)."
        )

    if not due:
        print("watchdog OK — recent successful run.")
        return 0

    # Reuse `detail` so the console line matches the ntfy body, including the
    # "no successful run recorded" case.
    print(f"watchdog DUE: {detail}")
    if dry_run:
        print(
            f"Would send one ntfy message to the configured topic at "
            f"priority {WATCHDOG_PRIORITY}, titled '{WATCHDOG_TITLE}'. "
            "Nothing sent."
        )
        return 0

    if not config.ntfy_topic:
        print(
            "error: pb watchdog requires an 'ntfy_topic' in the portfolio "
            "section of your config",
            file=sys.stderr,
        )
        return NOTIFY_EXIT_CODE

    body = (
        f"{detail} The nightly portfolio job may be down. "
        "Check the LXC and cron (crontab -l, container logs), then run "
        "'pb history' to inspect recent runs."
    )
    try:
        send_ntfy_message(
            config.ntfy_topic,
            WATCHDOG_TITLE,
            body,
            priority=WATCHDOG_PRIORITY,
        )
    except NotifyError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return NOTIFY_EXIT_CODE

    print(
        f"Watchdog alert sent to ntfy topic '{config.ntfy_topic}' "
        f"(priority {WATCHDOG_PRIORITY})."
    )
    return 0


def _append_alert_history(
    report: DriftReport | None,
    prices: dict[str, float],
    breach: bool,
    *,
    status: str,
    error: str | None = None,
) -> None:
    """Append one `pb alert` run record to the history file.

    Same flat snapshot shape as `pb check` plus a 'status' key ('ok' or
    'error', with an 'error' detail on failures). *report* is None when the
    run failed before drift could be computed (e.g. no prices), so the
    snapshot keys are omitted — `pb history` printing tolerates that.
    History-write failures stay non-fatal, like _append_history_entry.
    """
    entry: dict = {"prices": dict(prices), "breach": breach, "status": status}
    if report is not None:
        entry["weights_percent"] = {
            asset.ticker: asset.weight_percent for asset in report.assets
        }
        entry["drift_points"] = {asset.ticker: asset.drift_points for asset in report.assets}
        entry["cash"] = report.cash
    if error is not None:
        entry["error"] = error
    try:
        append_history(entry, HISTORY_PATH)
    except OSError as exc:
        print(
            f"warning: could not append to history file {HISTORY_PATH}: {exc}",
            file=sys.stderr,
        )


def _format_alert_body(
    report: DriftReport,
    firing: list[tuple[AssetDrift, AlertRecord | None]],
    config: PortfolioConfig,
    resolved: list[ResolvedPrice],
) -> str:
    """The alert message body: drift table, optional STALE marker, trade plan.

    The trade plan section is one line per firing asset (signed direction
    and drift points), then the standard plan guidance for the config
    contribution when its dollar amount resolves; an unresolvable
    contribution just skips the guidance lines.
    """
    prices = {entry.ticker: entry.price for entry in resolved}
    lines = [_format_drift(report, config.drift_threshold_points)]
    stale_entries = [entry for entry in resolved if entry.stale]
    if stale_entries:
        # Pinned edge case: proceed but mark staleness — a possibly
        # outdated breach alert beats silence.
        oldest = min(stale_entries, key=lambda entry: parse_timestamp_utc(entry.as_of))
        lines.append(f"STALE (as-of {format_as_of(oldest.as_of)})")
    lines.append("Trade plan:")
    for asset, _record in firing:
        direction = "over" if asset.drift_points > 0 else "under"
        lines.append(
            f"  {asset.ticker}: {asset.drift_points:+.1f} pts — {direction} target"
        )
    try:
        amount, _description = resolve_contribution(
            income_override=None,
            fixed_amount=config.contribution.amount,
            percent_of_income=config.contribution.percent_of_income,
            default_income=config.contribution.income,
        )
        plan = make_plan(amount, config.targets, config.positions, prices)
    except ValueError:
        return "\n".join(lines)
    lines.append(
        _format_guidance(plan, prices, config.targets)
    )
    return "\n".join(lines)


def _print_dry_run_decisions(
    breach_assets: list[AssetDrift],
    states: dict[str, AlertRecord],
    threshold: float,
    now: datetime,
) -> None:
    """`pb alert --dry-run`: one decision line per breached asset, plus the
    priority that would be used. Sends nothing and writes nothing."""
    print("Alert decisions:")
    firing_drifts: list[float] = []
    for asset in breach_assets:
        record = states.get(asset.ticker)
        fires = should_alert(
            record, asset.absolute_drift_points, threshold, now
        )
        print(
            f"  {asset.ticker}: "
            f"{_dry_run_reason(record, asset.absolute_drift_points, fires, now)}"
        )
        if fires:
            firing_drifts.append(asset.absolute_drift_points)
    if firing_drifts:
        worst = max(firing_drifts)
        print(
            f"Priority if sent: {priority_for(worst, threshold)} "
            f"(worst firing drift {worst:.1f} pts vs {threshold:g} threshold)"
        )
    else:
        print("Nothing would be sent.")


def _dry_run_reason(
    record: AlertRecord | None,
    current_abs_drift: float,
    fires: bool,
    now: datetime,
) -> str:
    """Human-readable why for one dry-run decision line, per v2PLAN.md M7."""
    if record is None:
        return "ALERT (never alerted)"
    elapsed = now - parse_timestamp_utc(record.alerted_at)
    days_ago = elapsed.days
    growth = current_abs_drift - record.drift_points
    if fires:
        if elapsed >= RE_ALERT_INTERVAL:
            return f"ALERT (last alert {days_ago} days ago)"
        return f"ALERT (drift grew {growth:.1f} pts since last alert)"
    return (
        f"suppress (last alert {days_ago} days ago, "
        f"drift change {growth:.2f} pts < 1.0)"
    )


def _push_report(config: PortfolioConfig, title: str, body: str) -> int:
    """Send *body* to the configured ntfy topic; map failures to an exit code.

    Returns 0 on success, NOTIFY_EXIT_CODE when no topic is configured or
    delivery fails. Never raises: the CLI owns printing.
    """
    if not config.ntfy_topic:
        print(
            "error: notifications require an 'ntfy_topic' in the portfolio "
            "section of your config",
            file=sys.stderr,
        )
        return NOTIFY_EXIT_CODE
    try:
        send_ntfy_message(config.ntfy_topic, title, body)
    except NotifyError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return NOTIFY_EXIT_CODE
    return 0


def _format_drift(report: DriftReport, threshold_points: float) -> str:
    """The drift table as one text block, shared by terminal and ntfy body."""
    lines = ["Drift:"]
    for asset in report.assets:
        status = "ALERT" if asset.absolute_drift_points >= threshold_points else "OK"
        lines.append(
            f"  {asset.ticker} {asset.weight_percent:.1f}% "
            f"(target {asset.target_percent:g}%, "
            f"drift {asset.absolute_drift_points:.1f} pts \u2014 {status})"
        )
    # Cash is excluded from weights and drift (issue #45); show the parked
    # balance in dollars, and only when there is one — a zero cash line is
    # not portfolio news.
    if report.cash > 0:
        lines.append(f"  Cash: ${report.cash:,.2f} (excluded from weights)")
    return "\n".join(lines)


def _format_guidance(
    plan: RebalancePlan,
    prices: dict[str, float],
    targets: dict[str, float],
) -> str:
    """The plan as dollars first, with approximate share counts, one text block."""
    split = "/".join(f"{weight:g}" for weight in targets.values())

    if not plan.rebalance_buys and not plan.remainder:
        return "Nothing to deploy."

    lines = []
    for buy in plan.rebalance_buys:
        restored = f" → portfolio back at {split}." if plan.targets_restored else ""
        lines.append(
            f"${buy.dollars:,.2f} of this paycheck goes to {buy.ticker}"
            f"{restored}"
            f"{_share_suffix(buy.ticker, buy.dollars, prices)}"
        )

    if plan.remainder:
        remainder_total = sum(allocation.dollars for allocation in plan.remainder)
        parts = ", ".join(
            f"{allocation.ticker} ${allocation.dollars:,.2f}"
            f"{_share_suffix(allocation.ticker, allocation.dollars, prices)}"
            for allocation in plan.remainder
        )
        lines.append(
            f"Remaining ${remainder_total:,.2f}: invest pro-rata ({parts}) "
            "to maintain the split."
        )

    if not plan.targets_restored:
        residual_parts = []
        for asset in plan.residual_drift:
            if asset.absolute_drift_points < RESTORED_EPSILON_POINTS:
                continue
            direction = "over" if asset.drift_points > 0 else "under"
            word = "still " if direction == "over" else ""
            residual_parts.append(
                f"{asset.ticker} {word}{asset.absolute_drift_points:.1f} pts {direction}"
            )
        if residual_parts:
            lines.append("After this contribution: " + ", ".join(residual_parts) + ".")

    return "\n".join(lines)


def _share_suffix(ticker: str, dollars: float, prices: dict[str, float]) -> str:
    """Approximate share count in parens, or empty when the price is unknown."""
    price = prices.get(ticker)
    if price is None or price <= 0:
        return ""
    return f" (~{dollars / price:.1f} sh)"


def _print_price_table(tickers: list[str]) -> dict[str, float] | None:
    """Print one price line per ticker; fall back to cache on fetch failure.

    Returns the resolved ticker -> price mapping when every ticker resolved
    (fresh or cached), or None when any ticker has neither a fresh nor a
    cached price.
    """
    resolved = _resolve_and_print_prices(tickers)
    if resolved is None:
        return None
    return {entry.ticker: entry.price for entry in resolved}


def _resolve_and_print_prices(tickers: list[str]) -> list[ResolvedPrice] | None:
    """Same fetch/cache/resolve flow and printing as _print_price_table, but
    returning the full resolved entries (price + as-of + stale) so `pb alert`
    can mark a stale message. None on the same hard-failure condition."""
    fresh_prices, failures = fetch_prices_best_effort(tickers)

    timestamp = utc_now_iso()
    try:
        if fresh_prices:
            cache = update_cache(fresh_prices, CACHE_PATH, as_of=timestamp)
        else:
            cache = load_cache(CACHE_PATH)
    except CacheError as exc:
        # A cache-write failure must not fail the command: fresh prices were
        # still fetched. Warn and fall back to whatever is readable on disk.
        print(f"warning: {exc}", file=sys.stderr)
        cache = load_cache(CACHE_PATH)

    fresh_entries = {
        ticker: PriceEntry(price=price, as_of=timestamp)
        for ticker, price in fresh_prices.items()
    }

    # Warn about per-ticker fetch failures before resolving, so the
    # specific error messages survive even when resolution hard-fails.
    for ticker, message in failures.items():
        source = "using cached price" if ticker in cache else "no price available"
        print(
            f"warning: could not fetch fresh price for {ticker} ({message}); {source}",
            file=sys.stderr,
        )

    try:
        resolved = resolve_prices(tickers, fresh_entries, cache)
    except PriceUnavailableError as exc:
        print(f"error: {exc}", file=sys.stderr)
        # A cache file that exists but yields no entries is unreadable or
        # corrupt (load_cache swallows those failures). Point it out; a
        # readable cache with entries for other tickers is not corrupt, so
        # the emptiness check keeps the hint off that case and off a
        # missing file.
        if CACHE_PATH.is_file() and not cache:
            print(
                f"note: a cache file exists at {CACHE_PATH} but could not be read",
                file=sys.stderr,
            )
        return None

    print("Prices:")
    for entry in resolved:
        if entry.stale:
            print(
                f"  {entry.ticker}: ${entry.price:,.2f} "
                f"(stale, cached from {format_as_of(entry.as_of)})"
            )
        else:
            print(f"  {entry.ticker}: ${entry.price:,.2f} (as of {format_as_of(entry.as_of)})")

    return resolved


if __name__ == "__main__":
    sys.exit(main())