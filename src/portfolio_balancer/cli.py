"""Command-line interface for portfolio-balancer."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .config import ConfigError, load_config
from .prices import fetch_prices_best_effort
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
    subparsers.add_parser(
        "check",
        parents=[common],
        help="Load the config and print a summary of your targets.",
    )
    # M1+ subcommands (plan, send-test-alert) attach to `subparsers` and
    # dispatch on `args.command`.

    args = parser.parse_args(argv)
    config_path = getattr(args, "config", Path("portfolio.yaml"))

    # `check` is the only subcommand so far; M1+ commands dispatch here.
    return _cmd_check(config_path)


def _cmd_check(config_path: Path) -> int:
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
    return _print_price_table(list(config.targets))


def _print_price_table(tickers: list[str]) -> int:
    """Print one price line per ticker; fall back to cache on fetch failure.

    Returns 0 when every ticker resolved (fresh or cached), 1 when any
    ticker has neither a fresh nor a cached price.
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
        return 1

    print("Prices:")
    for entry in resolved:
        if entry.stale:
            print(
                f"  {entry.ticker}: ${entry.price:,.2f} "
                f"(stale, cached from {format_as_of(entry.as_of)})"
            )
        else:
            print(f"  {entry.ticker}: ${entry.price:,.2f} (as of {format_as_of(entry.as_of)})")

    return 0


if __name__ == "__main__":
    sys.exit(main())