"""Tests for yfinance price fetching (no network: _last_price_yfinance is stubbed)."""

import sys
import types

import pytest

from portfolio_balancer import prices
from portfolio_balancer.prices import (
    PriceFetchError,
    fetch_prices_best_effort,
    get_prices,
)


def _stub_last_price(monkeypatch, table: dict[str, float | Exception]) -> None:
    """Replace the single yfinance seam with a lookup into *table*."""

    def fake(ticker: str) -> float:
        value = table[ticker]
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(prices, "_last_price_yfinance", fake)


def test_get_prices_maps_every_ticker(monkeypatch):
    _stub_last_price(monkeypatch, {"VTI": 359.90, "VXUS": 92.11})
    assert get_prices(["VTI", "VXUS"]) == {"VTI": 359.90, "VXUS": 92.11}


def test_partial_fetch_failure_raises_listing_affected_tickers(monkeypatch):
    _stub_last_price(
        monkeypatch,
        {"VTI": 359.90, "VXUS": RuntimeError("boom")},
    )
    with pytest.raises(PriceFetchError) as excinfo:
        get_prices(["VTI", "VXUS"])
    assert "VXUS" in str(excinfo.value)
    assert "boom" in str(excinfo.value)
    assert excinfo.value.failures.keys() == {"VXUS"}


def test_best_effort_returns_prices_and_failures_separately(monkeypatch):
    _stub_last_price(
        monkeypatch,
        {"VTI": 359.90, "VXUS": RuntimeError("no data")},
    )
    fetched, failures = fetch_prices_best_effort(["VTI", "VXUS"])
    assert fetched == {"VTI": 359.90}
    assert "boom" not in failures["VXUS"]
    assert failures["VXUS"] == "no data"


def test_ticker_returning_no_data_is_a_failure(monkeypatch):
    # Simulates yfinance yielding an empty history frame for a bad symbol.
    _stub_last_price(monkeypatch, {"NOPE": ValueError("no price data returned for 'NOPE'")})
    with pytest.raises(PriceFetchError, match="NOPE"):
        get_prices(["NOPE"])


def test_last_price_yfinance_raises_on_empty_history(monkeypatch):
    """The isolated yfinance call must reject an empty frame, not return NaN."""

    class EmptyHistory:
        empty = True

    class FakeTicker:
        def history(self, period: str):
            assert period == "1d"
            return EmptyHistory()

    fake_module = types.ModuleType("yfinance")
    fake_module.Ticker = lambda symbol: FakeTicker()
    monkeypatch.setitem(sys.modules, "yfinance", fake_module)

    with pytest.raises(ValueError, match="no price data"):
        prices._last_price_yfinance("BAD")


def test_last_price_yfinance_reads_last_close(monkeypatch):
    """The isolated yfinance call returns the last Close from the 1d frame."""

    class FakeFrame:
        empty = False

        def __init__(self, closes):
            self.closes = closes

        def __getitem__(self, key):
            assert key == "Close"
            return self

        @property
        def iloc(self):
            closes = self.closes

            class _Last:
                def __getitem__(self, idx):
                    return closes[idx]

            return _Last()

    class FakeTicker:
        def history(self, period: str):
            assert period == "1d"
            return FakeFrame([358.0, 359.9])

    fake_module = types.ModuleType("yfinance")
    fake_module.Ticker = lambda symbol: FakeTicker()
    monkeypatch.setitem(sys.modules, "yfinance", fake_module)

    assert prices._last_price_yfinance("VTI") == 359.9


def test_last_price_yfinance_rejects_non_finite_close(monkeypatch):
    """A non-empty frame with a NaN last Close is a failure, not a price."""

    class FakeFrame:
        empty = False

        def __getitem__(self, key):
            assert key == "Close"
            return self

        @property
        def iloc(self):
            class _Last:
                def __getitem__(self, idx):
                    return float("nan")

            return _Last()

    class FakeTicker:
        def history(self, period: str):
            return FakeFrame()

    fake_module = types.ModuleType("yfinance")
    fake_module.Ticker = lambda symbol: FakeTicker()
    monkeypatch.setitem(sys.modules, "yfinance", fake_module)

    with pytest.raises(ValueError, match="non-finite price"):
        prices._last_price_yfinance("HALTED")
