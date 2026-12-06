"""Command-line interface for portfolio-balancer."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .config import ConfigError, PortfolioConfig, load_config
from .drift import DriftReport, compute_drift
from .notify import NotifyError, send_ntfy_message
from .prices import fetch_prices_best_effort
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
    PriceUnavailableError,
    format_as_of,
    load_cache,
    resolve_prices,
    update_cache,
    utc_now_iso,
)

# Module-level so tests can point the cache at a temp path.
CACHE_PATH = DEFAULT_CACHE_PATH


# Exit code for notification problems (missing topic, delivery failure),
# kept distinct from exit 1 (config/data errors).
NOTIFY_EXIT_CODE = 2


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
        help="Path to portfolio.yaml (default: portfolio.yaml in cwd)",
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
    subparsers.add_parser(
        "send-test-alert",
        parents=[common],
        help="Send a short test message to the configured ntfy topic.",
    )

    args = parser.parse_args(argv)
    config_path = getattr(args, "config", Path("portfolio.yaml"))

    if args.command == "check":
        return _cmd_check(config_path, notify=args.notify)
    if args.command == "send-test-alert":
        return _cmd_send_test_alert(config_path)
    return _cmd_plan(config_path, args.income, notify=args.notify)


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

    if notify:
        return _push_report(config, "Portfolio check", drift_text)
    return 0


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

    print(f"Config: {config_path}")
    print(f"Deploying ${amount:,.2f} ({description})")

    prices = _print_price_table(list(config.targets))
    if prices is None:
        return 1

    try:
        report = compute_drift(config.targets, config.positions, prices, config.cash)
        plan = make_plan(
            amount, config.targets, config.positions, prices, config.cash
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    drift_text = _format_drift(report, config.drift_threshold_points)
    guidance_text = _format_guidance(plan, prices, config.targets)
    print(drift_text)
    print(guidance_text)

    if notify:
        return _push_report(
            config,
            "Portfolio plan",
            f"{drift_text}\n{guidance_text}",
        )
    return 0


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


def _push_report(config: PortfolioConfig, title: str, body: str) -> int:
    """Send *body* to the configured ntfy topic; map failures to an exit code.

    Returns 0 on success, NOTIFY_EXIT_CODE when no topic is configured or
    delivery fails. Never raises: the CLI owns printing.
    """
    if not config.ntfy_topic:
        print(
            "error: --notify requires an 'ntfy_topic' in the portfolio section "
            "of your config",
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
    lines.append(f"  Cash: {report.cash_percent:.1f}% of portfolio")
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

    return {entry.ticker: entry.price for entry in resolved}


if __name__ == "__main__":
    sys.exit(main())