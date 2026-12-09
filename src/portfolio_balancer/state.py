"""Tiny JSON price cache: last known price + as-of timestamp per ticker."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_CACHE_PATH = Path.home() / ".cache" / "portfolio_balancer" / "prices.json"


class CacheError(Exception):
    """Raised when the price cache file cannot be written."""


class PriceUnavailableError(Exception):
    """Raised when a ticker has neither a fresh nor a cached price."""


@dataclass(frozen=True)
class PriceEntry:
    """One cached price with the UTC timestamp it was observed at."""

    price: float
    as_of: str  # ISO-8601 timestamp in UTC


@dataclass(frozen=True)
class ResolvedPrice:
    """A price for a ticker after fresh/cached resolution."""

    ticker: str
    price: float
    as_of: str  # ISO-8601 timestamp in UTC
    stale: bool


def utc_now_iso() -> str:
    """Current UTC time as an ISO-8601 string with second precision."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def parse_timestamp_utc(raw: str) -> datetime:
    """ISO timestamp as tz-aware UTC; naive stamps are stored in UTC by
    convention (state/alert-state files, history entries).

    Single home for the naive->UTC rule so cache, alert-state, and history
    parsing cannot drift apart; state.py is the lowest layer (history.py and
    alerting.py both import from here).
    """
    parsed = datetime.fromisoformat(raw)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def format_as_of(iso_timestamp: str) -> str:
    """Format an ISO timestamp for display: '2026-12-04 16:00 UTC'."""
    return parse_timestamp_utc(iso_timestamp).astimezone(timezone.utc).strftime(
        "%Y-%m-%d %H:%M UTC"
    )


def load_cache(path: Path = DEFAULT_CACHE_PATH) -> dict[str, PriceEntry]:
    """Read the cache file, returning an empty cache if missing or invalid."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    entries: dict[str, PriceEntry] = {}
    for ticker, value in raw.items():
        if not isinstance(value, dict):
            continue
        price, as_of = value.get("price"), value.get("as_of")
        # bool is an int subclass: reject it alongside non-numeric prices.
        if isinstance(price, bool) or not isinstance(price, (int, float)):
            continue
        if not isinstance(as_of, str):
            continue
        try:
            datetime.fromisoformat(as_of)
        except ValueError:
            continue  # mangled timestamp: skip this entry
        entries[ticker] = PriceEntry(float(price), as_of)
    return entries


def update_cache(
    fresh_prices: dict[str, float],
    path: Path = DEFAULT_CACHE_PATH,
    *,
    as_of: str | None = None,
) -> dict[str, PriceEntry]:
    """Merge *fresh_prices* into the on-disk cache and return the result.

    Existing entries for tickers not in *fresh_prices* are preserved.
    *as_of* defaults to now (UTC); tests may pass a fixed timestamp.
    """
    cache = load_cache(path)
    timestamp = as_of if as_of is not None else utc_now_iso()
    for ticker, price in fresh_prices.items():
        cache[ticker] = PriceEntry(price=float(price), as_of=timestamp)
    payload = {
        ticker: {"price": entry.price, "as_of": entry.as_of}
        for ticker, entry in cache.items()
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        raise CacheError(f"Cannot write price cache {path}: {exc}") from exc
    return cache


def resolve_prices(
    tickers: list[str],
    fresh: dict[str, PriceEntry],
    cached: dict[str, PriceEntry],
) -> list[ResolvedPrice]:
    """Resolve one price per ticker: fresh wins, cached counts as stale.

    Raises PriceUnavailableError listing every ticker that has neither a
    fresh nor a cached price.
    """
    resolved: list[ResolvedPrice] = []
    missing: list[str] = []
    for ticker in tickers:
        entry = fresh.get(ticker) or cached.get(ticker)
        if entry is None:
            missing.append(ticker)
            continue
        resolved.append(
            ResolvedPrice(
                ticker=ticker,
                price=entry.price,
                as_of=entry.as_of,
                stale=ticker not in fresh,
            )
        )
    if missing:
        raise PriceUnavailableError(
            f"No price available for: {', '.join(missing)} — "
            "price fetch failed and no cached price exists. "
            "Check the ticker symbol(s) or try again when the data source is reachable."
        )
    return resolved
