"""Current prices via yfinance.

Kept dumb and swappable on purpose (PLAN.md): yfinance is the only source,
failures are loud, and the single network call is isolated in
``_last_price_yfinance`` so tests can monkeypatch it.
"""

from __future__ import annotations

import math


class PriceFetchError(Exception):
    """Raised when one or more tickers' prices cannot be determined."""

    def __init__(self, failures: dict[str, str]):
        self.failures = dict(failures)
        detail = "; ".join(f"{t}: {msg}" for t, msg in self.failures.items())
        super().__init__(f"Could not fetch prices — {detail}")


def get_prices(tickers: list[str]) -> dict[str, float]:
    """Return ``{ticker: last price}`` for every ticker in *tickers*.

    Raises PriceFetchError listing every ticker whose price could not be
    determined. yfinance only; no fallback sources.
    """
    fresh, failures = fetch_prices_best_effort(tickers)
    if failures:
        raise PriceFetchError(failures)
    return fresh


def fetch_prices_best_effort(
    tickers: list[str],
) -> tuple[dict[str, float], dict[str, str]]:
    """Fetch each ticker independently; never raises for fetch failures.

    Returns ``(prices, failures)`` where *prices* holds the tickers that
    succeeded and *failures* maps each failed ticker to its error message.
    Used by the CLI so a partial outage can fall back to cached prices.
    """
    prices: dict[str, float] = {}
    failures: dict[str, str] = {}
    for ticker in tickers:
        try:
            prices[ticker] = _last_price_yfinance(ticker)
        except Exception as exc:  # yfinance raises a variety of errors
            failures[ticker] = str(exc) or exc.__class__.__name__
    return prices, failures


def _last_price_yfinance(ticker: str) -> float:
    """Fetch the last traded price for one ticker via yfinance.

    The yfinance import lives inside this function so it is the single
    seam tests (and a future fallback source) can replace.
    """
    import yfinance as yf

    history = yf.Ticker(ticker).history(period="1d")
    if history.empty:
        raise ValueError(f"no price data returned for '{ticker}'")
    value = float(history["Close"].iloc[-1])
    if not math.isfinite(value):
        # yfinance can return a non-empty frame whose last Close is NaN
        # (halted/suspended symbols); treat it as a per-ticker failure.
        raise ValueError(f"non-finite price data returned for '{ticker}'")
    return value
