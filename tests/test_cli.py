"""Tests for the `pb` command-line interface (prices stubbed, no network)."""

from pathlib import Path

import pytest

from portfolio_balancer import cli
from portfolio_balancer.cli import main
from portfolio_balancer.state import update_cache

REPO_ROOT = Path(__file__).resolve().parent.parent
PLACEHOLDER_CONFIG = REPO_ROOT / "portfolio.yaml"
STALE_AS_OF = "2026-12-03T21:00:00+00:00"


@pytest.fixture
def stubbed_prices(monkeypatch, tmp_path):
    """Stub the fetch seam and redirect the cache to a temp file.

    Returns (set_result, cache_path) where set_result(configured by the
    test) is a callable taking (prices, failures) that the stub returns.
    """
    cache_path = tmp_path / "prices.json"
    monkeypatch.setattr(cli, "CACHE_PATH", cache_path)

    state = {"prices": {}, "failures": {}}

    def fake_fetch(tickers):
        return state["prices"], state["failures"]

    monkeypatch.setattr(cli, "fetch_prices_best_effort", fake_fetch)

    def configure(prices, failures):
        state["prices"] = prices
        state["failures"] = failures

    return configure, cache_path


def _write_cache(path: Path, entries: dict[str, float]) -> None:
    update_cache(entries, path, as_of=STALE_AS_OF)


def test_check_with_config_before_subcommand(capsys, stubbed_prices):
    configure, _ = stubbed_prices
    configure({"VTI": 359.90, "VXUS": 92.11}, {})
    exit_code = main(["--config", str(PLACEHOLDER_CONFIG), "check"])
    assert exit_code == 0
    assert "VTI: 70%" in capsys.readouterr().out


def test_check_with_config_after_subcommand(capsys, stubbed_prices):
    configure, _ = stubbed_prices
    configure({"VTI": 359.90, "VXUS": 92.11}, {})
    exit_code = main(["check", "--config", str(PLACEHOLDER_CONFIG)])
    assert exit_code == 0
    assert "VTI: 70%" in capsys.readouterr().out


def test_check_reports_missing_config(capsys, stubbed_prices):
    exit_code = main(["check", "--config", "/nonexistent/portfolio.yaml"])
    captured = capsys.readouterr()
    assert exit_code == 1
    assert "not found" in captured.err


def test_check_without_subcommand_exits_with_usage_error():
    try:
        main([])
    except SystemExit as exc:
        assert exc.code == 2
    else:
        raise AssertionError("expected SystemExit for missing subcommand")


def test_check_prints_price_table_with_timestamps(capsys, stubbed_prices):
    configure, cache_path = stubbed_prices
    configure({"VTI": 359.90, "VXUS": 92.11}, {})

    exit_code = main(["check", "--config", str(PLACEHOLDER_CONFIG)])
    out = capsys.readouterr().out

    assert exit_code == 0
    assert "Prices:" in out
    assert "VTI: $359.90 (as of" in out
    assert "UTC)" in out
    # Fresh prices are persisted to the cache.
    assert cache_path.is_file()


def test_check_falls_back_to_cache_and_marks_stale(capsys, stubbed_prices):
    configure, cache_path = stubbed_prices
    _write_cache(cache_path, {"VTI": 355.0, "VXUS": 90.0})
    configure({}, {"VTI": "network down", "VXUS": "network down"})

    exit_code = main(["check", "--config", str(PLACEHOLDER_CONFIG)])
    captured = capsys.readouterr()
    out = captured.out

    assert exit_code == 0
    assert "VTI: $355.00 (stale, cached from 2026-12-03 21:00 UTC)" in out
    assert "VXUS: $90.00 (stale, cached from 2026-12-03 21:00 UTC)" in out
    assert "network down" in captured.err


def test_check_partial_fetch_failure_warns_but_succeeds(capsys, stubbed_prices):
    configure, cache_path = stubbed_prices
    _write_cache(cache_path, {"VXUS": 90.0})
    configure({"VTI": 359.90}, {"VXUS": "no data"})

    exit_code = main(["check", "--config", str(PLACEHOLDER_CONFIG)])
    captured = capsys.readouterr()
    out = captured.out

    assert exit_code == 0
    assert "VTI: $359.90 (as of" in out
    assert "VXUS: $90.00 (stale, cached from" in out
    assert "warning" in captured.err


def test_check_fails_when_no_fresh_and_no_cached_price(capsys, stubbed_prices):
    configure, cache_path = stubbed_prices
    configure({}, {"VTI": "no data", "VXUS": "no data"})

    exit_code = main(["check", "--config", str(PLACEHOLDER_CONFIG)])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert "No price available" in captured.err
    assert "VTI" in captured.err
    assert "VXUS" in captured.err
    # Per-ticker fetch failure details must survive the hard-error path.
    assert "could not fetch fresh price for VTI (no data)" in captured.err


def test_check_survives_cache_write_failure(capsys, stubbed_prices, tmp_path, monkeypatch):
    """Fresh prices are printed even when the cache cannot be written."""
    configure, _ = stubbed_prices
    # Point the cache at a path whose parent cannot be created (a file
    # occupies the directory slot), so update_cache raises CacheError.
    blocker = tmp_path / "blocked"
    blocker.write_text("not a directory", encoding="utf-8")
    monkeypatch.setattr(cli, "CACHE_PATH", blocker / "prices.json")

    configure({"VTI": 359.90, "VXUS": 92.11}, {})

    exit_code = main(["check", "--config", str(PLACEHOLDER_CONFIG)])
    captured = capsys.readouterr()

    assert exit_code == 0
    assert "VTI: $359.90 (as of" in captured.out
    assert "warning" in captured.err
