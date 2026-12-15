"""Tests for the `pb` command-line interface (prices stubbed, no network)."""

import builtins
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

from portfolio_balancer import cli
from portfolio_balancer.alerting import load_alert_state
from portfolio_balancer.cli import main
from portfolio_balancer.config import ConfigError, load_config
from portfolio_balancer.notify import NotifyError
from portfolio_balancer.record import PortfolioEditError
from portfolio_balancer.state import update_cache

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_python_m_portfolio_balancer_matches_console_script(capsys):
    # The AppImage entrypoint runs the CLI via `python -m portfolio_balancer`
    # (the recipe's local+ bundling installs no console scripts), so the
    # module form must behave like `pb`.
    import subprocess
    import sys

    result = subprocess.run(
        [sys.executable, "-m", "portfolio_balancer", "--help"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0
    assert "usage: pb" in result.stdout
    assert "gui" in result.stdout
# The shipped example config (10 VTI / 20 VXUS) breaches the 3-point drift
# threshold at the stubbed breach prices used below, mirroring the old
# repo-tracked portfolio.yaml (which is now gitignored user config).
PLACEHOLDER_CONFIG = REPO_ROOT / "portfolio.example.yaml"
STALE_AS_OF = "2026-12-03T21:00:00+00:00"
# Fixed UTC clock for the `pb alert` tests (dedupe windows are pinned).
ALERT_NOW = datetime(2026, 12, 5, 18, 0, tzinfo=timezone.utc)


@pytest.fixture
def stubbed_prices(monkeypatch, tmp_path):
    """Stub the fetch seam and redirect the cache and history to temp paths.

    Returns (set_result, cache_path) where set_result(configured by the
    test) is a callable taking (prices, failures) that the stub returns.
    """
    cache_path = tmp_path / "prices.json"
    monkeypatch.setattr(cli, "CACHE_PATH", cache_path)
    monkeypatch.setattr(cli, "HISTORY_PATH", tmp_path / "history.json")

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


def _write_config(tmp_path: Path, raw: dict) -> str:
    path = tmp_path / "portfolio.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return str(path)


def _holdings_config(**overrides) -> dict:
    section = {
        "targets": {"VTI": 70, "VXUS": 30},
        "drift_threshold_points": 3,
        "contribution": 500,
        "positions": {"VTI": 72, "VXUS": 28},
        "cash": 0,
    }
    section.update(overrides)
    return {"portfolio": section}


def _percent_income_config(**overrides) -> dict:
    """On-target 70/30 config with percent_of_income, for `pb paycheck` runs.

    `pb paycheck` requires percent_of_income; pass ntfy_topic=... in
    *overrides* to configure a topic (none by default).
    """
    section = {
        "targets": {"VTI": 70, "VXUS": 30},
        "drift_threshold_points": 3,
        "percent_of_income": 25,
        "income": 400,
        "positions": {"VTI": 70, "VXUS": 30},
        "cash": 0,
    }
    section.update(overrides)
    return {"portfolio": section}


def _eof_input(*_args) -> str:
    """Stand-in for input() that simulates non-interactive stdin (EOF)."""
    raise EOFError


class _SendRecorder:
    """Stand-in for cli.send_ntfy_message: records calls, optionally fails."""

    def __init__(self):
        self.calls: list[tuple[str, str, str]] = []
        # Keyword arguments (e.g. priority) per call, same order as calls.
        self.kwargs: list[dict] = []
        self.exception: Exception | None = None

    def __call__(self, topic, title, body, **kwargs):
        self.calls.append((topic, title, body))
        self.kwargs.append(kwargs)
        if self.exception is not None:
            raise self.exception


@pytest.fixture
def recorded_sends(monkeypatch):
    """Replace the notify send seam so tests never hit the network."""
    recorder = _SendRecorder()
    monkeypatch.setattr(cli, "send_ntfy_message", recorder)
    return recorder


@pytest.fixture
def alert_env(monkeypatch, tmp_path, stubbed_prices, recorded_sends):
    """Pin the alert-state path and the alert clock for `pb alert` tests.

    Returns (configure, alert_state_path, set_now) where configure comes
    from stubbed_prices and set_now(moment) freezes cli._alert_now.
    """
    configure, _ = stubbed_prices
    alert_state_path = tmp_path / "alert_state.json"
    monkeypatch.setattr(cli, "ALERT_STATE_PATH", alert_state_path)

    def set_now(moment):
        monkeypatch.setattr(cli, "_alert_now", lambda: moment)

    return configure, alert_state_path, set_now


def _seed_alert_state(path: Path, records: dict[str, tuple[float, str]]) -> None:
    """Write an alert-state file from {ticker: (drift_points, alerted_at)}."""
    payload = {
        ticker: {"drift_points": drift, "alerted_at": alerted_at}
        for ticker, (drift, alerted_at) in records.items()
    }
    path.write_text(json.dumps(payload), encoding="utf-8")


def _load_history(tmp_path: Path) -> list[dict]:
    return json.loads((tmp_path / "history.json").read_text(encoding="utf-8"))


def test_check_with_config_before_subcommand(capsys, stubbed_prices):
    configure, _ = stubbed_prices
    configure({"VTI": 359.90, "VXUS": 92.11}, {})
    # The placeholder holdings are in breach at these prices, so the
    # breach-aware exit code applies.
    exit_code = main(["--config", str(PLACEHOLDER_CONFIG), "check"])
    assert exit_code == 3
    assert "VTI: 70%" in capsys.readouterr().out


def test_check_with_config_after_subcommand(capsys, stubbed_prices):
    configure, _ = stubbed_prices
    configure({"VTI": 359.90, "VXUS": 92.11}, {})
    exit_code = main(["check", "--config", str(PLACEHOLDER_CONFIG)])
    assert exit_code == 3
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

    assert exit_code == 3  # placeholder holdings breach at these prices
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

    assert exit_code == 3  # placeholder holdings breach at these prices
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

    assert exit_code == 3  # placeholder holdings breach at these prices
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

    assert exit_code == 3  # placeholder holdings breach at these prices
    assert "VTI: $359.90 (as of" in captured.out
    assert "warning" in captured.err


class TestPriceUnavailableCacheHint:
    """The hard price failure gains a 'cache file ... could not be read'
    hint only when a cache file exists at CACHE_PATH but yields no entries
    (unreadable or corrupt); a missing or readable-but-incomplete cache
    gets no hint."""

    def test_check_corrupt_cache_file_gets_hint(self, capsys, stubbed_prices):
        configure, cache_path = stubbed_prices
        cache_path.write_text("{not json", encoding="utf-8")
        configure({}, {"VTI": "no data", "VXUS": "no data"})

        exit_code = main(["check", "--config", str(PLACEHOLDER_CONFIG)])
        captured = capsys.readouterr()

        assert exit_code == 1
        assert "No price available" in captured.err
        assert (
            f"note: a cache file exists at {cache_path} but could not be read"
            in captured.err
        )

    def test_check_without_cache_file_gets_no_hint(self, capsys, stubbed_prices):
        configure, cache_path = stubbed_prices
        configure({}, {"VTI": "no data", "VXUS": "no data"})
        assert not cache_path.exists()

        exit_code = main(["check", "--config", str(PLACEHOLDER_CONFIG)])
        captured = capsys.readouterr()

        assert exit_code == 1
        assert "note: a cache file exists" not in captured.err

    def test_check_readable_cache_missing_one_ticker_gets_no_hint(
        self, capsys, stubbed_prices
    ):
        configure, cache_path = stubbed_prices
        _write_cache(cache_path, {"VTI": 355.0})
        configure({}, {"VTI": "no data", "VXUS": "no data"})

        exit_code = main(["check", "--config", str(PLACEHOLDER_CONFIG)])
        captured = capsys.readouterr()

        # VTI resolves from the cache; VXUS has neither fresh nor cached.
        assert exit_code == 1
        assert "note: a cache file exists" not in captured.err

    def test_buy_corrupt_cache_file_gets_hint(self, capsys, stubbed_prices, tmp_path):
        configure, cache_path = stubbed_prices
        cache_path.write_text("{not json", encoding="utf-8")
        configure({}, {"VTI": "no data"})
        config_path = _write_config(tmp_path, _holdings_config())

        exit_code = main(["buy", "VTI", "100", "--config", config_path])
        captured = capsys.readouterr()

        assert exit_code == 1
        assert "No price available" in captured.err
        assert (
            f"note: a cache file exists at {cache_path} but could not be read"
            in captured.err
        )


class TestCheckDriftLines:
    """`pb check` prints one drift line per target after the price table."""

    def test_drift_lines_below_threshold_are_ok(self, capsys, stubbed_prices, tmp_path):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        config_path = _write_config(tmp_path, _holdings_config())

        exit_code = main(["check", "--config", config_path])
        out = capsys.readouterr().out

        assert exit_code == 0
        # VTI 72 sh * $100 = $7,200 of $10,000 => 72% weight.
        assert "VTI 72.0% (target 70%, drift 2.0 pts — OK)" in out
        assert "VXUS 28.0% (target 30%, drift 2.0 pts — OK)" in out
        # No cash line at all when the config has no cash (issue #45).
        assert "Cash:" not in out

    def test_drift_at_threshold_is_alert(self, capsys, stubbed_prices, tmp_path):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        config_path = _write_config(
            tmp_path, _holdings_config(positions={"VTI": 65, "VXUS": 35})
        )

        exit_code = main(["check", "--config", config_path])
        out = capsys.readouterr().out

        assert exit_code == 3  # ALERT lines mean a breach
        assert "VTI 65.0% (target 70%, drift 5.0 pts — ALERT)" in out
        assert "VXUS 35.0% (target 30%, drift 5.0 pts — ALERT)" in out

    def test_cash_is_shown_in_dollars_and_excluded_from_weights(
        self, capsys, stubbed_prices, tmp_path
    ):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        config_path = _write_config(
            tmp_path, _holdings_config(positions={"VTI": 60, "VXUS": 30}, cash=1_000)
        )

        exit_code = main(["check", "--config", config_path])
        out = capsys.readouterr().out

        # Issue #45: cash is reported in dollars, excluded from weights.
        # 60/30 sh over $9,000 invested => 66.7%/33.3%, not the diluted
        # 60%/30% of an invested+cash total.
        assert exit_code == 3  # VTI is 3.3 pts underweight: still a breach
        assert "VTI 66.7% (target 70%, drift 3.3 pts — ALERT)" in out
        assert "VXUS 33.3% (target 30%, drift 3.3 pts — ALERT)" in out
        assert "Cash: $1,000.00 (excluded from weights)" in out

    def test_check_without_positions_prints_underweight_drift(
        self, capsys, stubbed_prices, tmp_path
    ):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        config_path = _write_config(
            tmp_path, _holdings_config(positions={}, cash=0)
        )

        exit_code = main(["check", "--config", config_path])
        out = capsys.readouterr().out

        assert exit_code == 3  # everything underweight is a breach
        assert "VTI 0.0% (target 70%, drift 70.0 pts — ALERT)" in out
        assert "VXUS 0.0% (target 30%, drift 30.0 pts — ALERT)" in out


class TestPlanCommand:
    """`pb plan` prints contribution resolution plus the guidance lines."""

    def test_plan_prints_rebalance_and_remainder_lines(self, capsys, stubbed_prices, tmp_path):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        config_path = _write_config(
            tmp_path,
            {
                "portfolio": {
                    "targets": {"VTI": 70, "VXUS": 30},
                    "drift_threshold_points": 3,
                    "percent_of_income": 25,
                    "income": 400,
                    "positions": {"VTI": 72, "VXUS": 28},
                    "cash": 0,
                }
            },
        )

        exit_code = main(["plan", "--config", config_path, "--income", "2000"])
        out = capsys.readouterr().out

        assert exit_code == 0
        # Amount used: 25% of the --income paycheck, and it must be printed.
        assert "Deploying $500.00" in out
        assert "--income" in out
        # Re-balance line: $285.71 into the only underweight, VXUS.
        assert "$285.71" in out
        assert "goes to VXUS" in out
        assert "back at 70/30" in out
        # Remainder line: pro-rata to targets.
        assert "Remaining $214.29" in out
        assert "VTI $150.00" in out
        assert "VXUS $64.29" in out
        # Share counts at the current prices.
        assert "~1.5 sh" in out  # VTI $150.00 / $100.00

    def test_plan_income_flag_overrides_percent_base(self, capsys, stubbed_prices, tmp_path):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        config_path = _write_config(
            tmp_path,
            {
                "portfolio": {
                    "targets": {"VTI": 70, "VXUS": 30},
                    "percent_of_income": 10,
                    "income": 2000,
                    "positions": {"VTI": 70, "VXUS": 30},
                    "cash": 0,
                }
            },
        )

        exit_code = main(["plan", "--config", config_path, "--income", "4000"])
        out = capsys.readouterr().out

        assert exit_code == 0
        assert "Deploying $400.00" in out
        assert "$4,000.00" in out

    def test_plan_fixed_contribution_ignores_income_flag(self, capsys, stubbed_prices, tmp_path):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        config_path = _write_config(
            tmp_path,
            {
                "portfolio": {
                    "targets": {"VTI": 70, "VXUS": 30},
                    "contribution": 1000,
                    "positions": {"VTI": 70, "VXUS": 30},
                    "cash": 0,
                }
            },
        )

        exit_code = main(["plan", "--config", config_path, "--income", "2000"])
        out = capsys.readouterr().out

        assert exit_code == 0
        # On-target portfolio: whole $1,000 goes pro-rata (no re-balance line).
        assert "Deploying $1,000.00" in out
        assert "fixed" in out
        assert "VTI $700.00" in out
        assert "VXUS $300.00" in out
        assert "back at" not in out

    def test_plan_shortfall_reports_residual_drift(self, capsys, stubbed_prices, tmp_path):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        config_path = _write_config(
            tmp_path,
            {
                "portfolio": {
                    "targets": {"VTI": 70, "VXUS": 30},
                    "contribution": 100,
                    "positions": {"VTI": 72, "VXUS": 28},
                    "cash": 0,
                }
            },
        )

        exit_code = main(["plan", "--config", config_path])
        out = capsys.readouterr().out

        assert exit_code == 0
        # $100 < the $285.71 needed: all of it buys VXUS, residual drift shown.
        assert "$100.00 of this paycheck goes to VXUS" in out
        assert "back at" not in out  # targets are not restored yet
        assert "VTI still 1.3 pts over" in out
        assert "VXUS 1.3 pts under" in out

    def test_plan_without_positions_deals_with_all_cash(self, capsys, stubbed_prices, tmp_path):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        config_path = _write_config(
            tmp_path,
            {
                "portfolio": {
                    "targets": {"VTI": 70, "VXUS": 30},
                    "contribution": 2000,
                    "positions": {},
                    "cash": 10000,
                }
            },
        )

        exit_code = main(["plan", "--config", config_path])
        out = capsys.readouterr().out

        assert exit_code == 3  # empty portfolio is a breach
        # Every asset is underweight; paycheck splits pro-rata to shortfalls.
        assert "$1,400.00 of this paycheck goes to VTI" in out
        assert "$600.00 of this paycheck goes to VXUS" in out

    def test_plan_empty_portfolio_deploys_whole_paycheck(self, capsys, stubbed_prices, tmp_path):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        config_path = _write_config(
            tmp_path,
            {
                "portfolio": {
                    "targets": {"VTI": 70, "VXUS": 30},
                    "contribution": 2000,
                    "positions": {},
                    "cash": 0,
                }
            },
        )

        exit_code = main(["plan", "--config", config_path])
        out = capsys.readouterr().out

        assert exit_code == 3  # no positions: every target is underweight
        # No positions and no cash: every shortfall is $0, so the plan
        # must split by target weights — never "Nothing to deploy.".
        assert "Nothing to deploy." not in out
        assert "$1,400.00 of this paycheck goes to VTI" in out
        assert "$600.00 of this paycheck goes to VXUS" in out

    def test_plan_with_cash_and_on_target_holdings_recommends_no_buys(
        self, capsys, stubbed_prices, tmp_path
    ):
        # Issue #46: holdings exactly at the target split plus parked cash
        # must not produce a micro-buy recommendation (the old cash-diluted
        # weights made every asset an underweight and printed a tiny
        # "$0.05 of VTI" buy). The whole paycheck goes pro-rata, nothing
        # breaches, and cash is only reported in dollars.
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        config_path = _write_config(
            tmp_path,
            {
                "portfolio": {
                    "targets": {"VTI": 70, "VXUS": 30},
                    "drift_threshold_points": 3,
                    "contribution": 100,
                    "positions": {"VTI": 7, "VXUS": 3},
                    "cash": 750,
                }
            },
        )

        exit_code = main(["plan", "--config", config_path])
        out = capsys.readouterr().out

        assert exit_code == 0  # on target: no drift, no breach
        assert "VTI 70.0% (target 70%, drift 0.0 pts — OK)" in out
        assert "goes to" not in out  # no rebalance buys at all
        assert "Remaining $100.00: invest pro-rata" in out
        assert "VTI $70.00" in out
        assert "VXUS $30.00" in out
        assert "Cash: $750.00 (excluded from weights)" in out

    def test_plan_multi_overweight_restore_reports_residual_not_back_at(
        self, capsys, stubbed_prices, tmp_path
    ):
        # Regression (P1): two overweights at inconsistent ratios. The
        # restore buy into the single underweight raises the total but
        # flips BND below target, so the CLI must not claim "back at
        # 34/33/33" — it must print the honest residual-drift line.
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "BND": 100.0, "GSC": 100.0}, {})
        config_path = _write_config(
            tmp_path,
            {
                "portfolio": {
                    "targets": {"VTI": 34, "BND": 33, "GSC": 33},
                    "contribution": 100,
                    "positions": {"VTI": 0.68, "BND": 0.6},
                    "cash": 0,
                }
            },
        )

        exit_code = main(["plan", "--config", config_path])
        out = capsys.readouterr().out

        assert exit_code == 3  # VTI is heavily overweight here
        assert "$63.04 of this paycheck goes to GSC" in out
        assert "back at" not in out
        assert "VTI still 1.6 pts over" in out
        assert "BND 1.6 pts under" in out

    def test_plan_rejects_negative_income(self, capsys, stubbed_prices, tmp_path):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        config_path = _write_config(tmp_path, _holdings_config())

        exit_code = main(["plan", "--config", config_path, "--income", "-5"])
        captured = capsys.readouterr()
        assert exit_code == 1
        assert "non-negative" in captured.err

    def test_plan_fails_loudly_without_prices(self, capsys, stubbed_prices, tmp_path):
        configure, _ = stubbed_prices
        configure({}, {"VTI": "no data", "VXUS": "no data"})
        config_path = _write_config(tmp_path, _holdings_config())

        exit_code = main(["plan", "--config", config_path])
        captured = capsys.readouterr()
        assert exit_code == 1
        assert "No price available" in captured.err


class TestNotifyFlag:
    """`--notify` pushes the printed report to the configured ntfy topic."""

    def test_check_notify_without_topic_errors_with_exit_2(
        self, capsys, stubbed_prices, tmp_path
    ):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        config_path = _write_config(tmp_path, _holdings_config())

        exit_code = main(["check", "--config", config_path, "--notify"])
        captured = capsys.readouterr()

        assert exit_code == 2
        assert "notifications require an 'ntfy_topic'" in captured.err

    def test_plan_notify_without_topic_errors_with_exit_2(
        self, capsys, stubbed_prices, tmp_path
    ):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        config_path = _write_config(tmp_path, _holdings_config())

        exit_code = main(["plan", "--config", config_path, "--notify"])
        captured = capsys.readouterr()

        assert exit_code == 2
        assert "notifications require an 'ntfy_topic'" in captured.err

    def test_paycheck_notify_without_topic_errors_with_exit_2(
        self, capsys, stubbed_prices, tmp_path, monkeypatch
    ):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        monkeypatch.setattr(builtins, "input", _eof_input)
        config_path = _write_config(tmp_path, _percent_income_config())

        exit_code = main(["paycheck", "2000", "--config", config_path, "--notify"])
        captured = capsys.readouterr()

        assert exit_code == 2
        assert "notifications require an 'ntfy_topic'" in captured.err

    def test_paycheck_notify_sends_plan_report(
        self, capsys, stubbed_prices, tmp_path, recorded_sends, monkeypatch
    ):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        monkeypatch.setattr(builtins, "input", _eof_input)
        config_path = _write_config(
            tmp_path, _percent_income_config(ntfy_topic="paycheck-topic")
        )

        exit_code = main(["paycheck", "2000", "--config", config_path, "--notify"])
        out = capsys.readouterr().out

        assert exit_code == 0
        assert len(recorded_sends.calls) == 1
        topic, title, body = recorded_sends.calls[0]
        assert topic == "paycheck-topic"
        assert title == "Portfolio plan"
        assert "Drift:" in body
        assert "Deploying $500.00" in out

    def test_check_notify_sends_drift_report(self, capsys, stubbed_prices, tmp_path, recorded_sends):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        config_path = _write_config(
            tmp_path, _holdings_config(ntfy_topic="my-topic")
        )

        exit_code = main(["check", "--config", config_path, "--notify"])
        out = capsys.readouterr().out

        assert exit_code == 0
        assert len(recorded_sends.calls) == 1
        topic, title, body = recorded_sends.calls[0]
        assert topic == "my-topic"
        assert title == "Portfolio check"
        # The same drift text is printed and sent.
        assert "Drift:" in body
        assert "VTI 72.0% (target 70%, drift 2.0 pts — OK)" in body
        assert "VTI 72.0% (target 70%, drift 2.0 pts — OK)" in out

    def test_plan_notify_sends_drift_and_guidance(
        self, capsys, stubbed_prices, tmp_path, recorded_sends
    ):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        config_path = _write_config(
            tmp_path, _holdings_config(contribution=500, ntfy_topic="plan-topic")
        )

        exit_code = main(["plan", "--config", config_path, "--notify"])
        out = capsys.readouterr().out

        assert exit_code == 0
        topic, title, body = recorded_sends.calls[0]
        assert topic == "plan-topic"
        assert title == "Portfolio plan"
        assert "Drift:" in body
        assert "goes to VXUS" in body
        assert "goes to VXUS" in out

    def test_notify_send_failure_exits_2(self, capsys, stubbed_prices, tmp_path, recorded_sends):
        recorded_sends.exception = NotifyError("ntfy POST to https://ntfy.sh/t failed: HTTP 503")
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        config_path = _write_config(tmp_path, _holdings_config(ntfy_topic="t"))

        exit_code = main(["check", "--config", config_path, "--notify"])
        captured = capsys.readouterr()

        assert exit_code == 2
        assert "HTTP 503" in captured.err


class TestSendTestAlert:
    """`pb send-test-alert` verifies ntfy delivery."""

    def test_send_test_alert_success(self, capsys, stubbed_prices, tmp_path, recorded_sends):
        config_path = _write_config(tmp_path, _holdings_config(ntfy_topic="my-topic"))

        exit_code = main(["send-test-alert", "--config", config_path])
        out = capsys.readouterr().out

        assert exit_code == 0
        assert len(recorded_sends.calls) == 1
        topic, title, body = recorded_sends.calls[0]
        assert topic == "my-topic"
        assert "Test alert" in title
        assert "portfolio-balancer" in body
        assert "Test alert sent" in out

    def test_send_test_alert_without_topic_errors(self, capsys, stubbed_prices, tmp_path):
        config_path = _write_config(tmp_path, _holdings_config())

        exit_code = main(["send-test-alert", "--config", config_path])
        captured = capsys.readouterr()

        assert exit_code == 2
        # The message is command-agnostic: this command has no --notify flag,
        # so the error must not mention one.
        assert "notifications require an 'ntfy_topic'" in captured.err
        assert "--notify" not in captured.err

    def test_send_test_alert_failure_exits_nonzero(
        self, capsys, stubbed_prices, tmp_path, recorded_sends
    ):
        recorded_sends.exception = NotifyError("ntfy POST failed: name or service not known")
        config_path = _write_config(tmp_path, _holdings_config(ntfy_topic="t"))

        exit_code = main(["send-test-alert", "--config", config_path])
        captured = capsys.readouterr()

        assert exit_code == 2
        assert "ntfy POST failed" in captured.err


class TestBreachExitCodes:
    """M5: check/plan exit 3 when any asset is at or past the threshold."""

    def test_check_exits_0_when_within_threshold(self, capsys, stubbed_prices, tmp_path):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        config_path = _write_config(tmp_path, _holdings_config())

        exit_code = main(["check", "--config", config_path])
        out = capsys.readouterr().out

        assert exit_code == 0
        assert "OK)" in out

    def test_check_exits_3_when_drift_exactly_equals_threshold(
        self, capsys, stubbed_prices, tmp_path
    ):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        # VTI 67 sh, VXUS 33 sh at $100 => 67%/33% weights => drift of
        # exactly 3.0 points against a 3-point threshold (>= semantics).
        config_path = _write_config(
            tmp_path, _holdings_config(positions={"VTI": 67, "VXUS": 33})
        )

        exit_code = main(["check", "--config", config_path])
        out = capsys.readouterr().out

        assert exit_code == 3
        assert "drift 3.0 pts — ALERT" in out

    def test_plan_exits_3_on_breach(self, capsys, stubbed_prices, tmp_path):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        config_path = _write_config(
            tmp_path, _holdings_config(positions={"VTI": 65, "VXUS": 35})
        )

        exit_code = main(["plan", "--config", config_path])
        out = capsys.readouterr().out

        assert exit_code == 3
        assert "Drift:" in out

    def test_config_error_beats_breach(self, capsys, stubbed_prices):
        # A missing config is a hard error (exit 1), even though the
        # holdings it would load are themselves in breach.
        exit_code = main(["check", "--config", "/nonexistent/portfolio.yaml"])
        captured = capsys.readouterr()
        assert exit_code == 1
        assert "not found" in captured.err

    def test_notify_failure_with_breach_returns_2(
        self, capsys, stubbed_prices, tmp_path, recorded_sends
    ):
        recorded_sends.exception = NotifyError("ntfy POST failed: HTTP 503")
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        config_path = _write_config(
            tmp_path,
            _holdings_config(positions={"VTI": 65, "VXUS": 35}, ntfy_topic="t"),
        )

        exit_code = main(["check", "--config", config_path, "--notify"])
        captured = capsys.readouterr()

        assert exit_code == 2
        assert "ALERT" in captured.out

    def test_successful_notify_with_breach_returns_3(
        self, capsys, stubbed_prices, tmp_path, recorded_sends
    ):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        config_path = _write_config(
            tmp_path,
            _holdings_config(positions={"VTI": 65, "VXUS": 35}, ntfy_topic="t"),
        )

        exit_code = main(["check", "--config", config_path, "--notify"])
        out = capsys.readouterr().out

        assert exit_code == 3
        assert len(recorded_sends.calls) == 1


class TestHistoryAppend:
    """`pb check` appends one flat entry per run to the history file."""

    def test_check_appends_one_entry_with_documented_keys(
        self, capsys, stubbed_prices, tmp_path
    ):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        config_path = _write_config(
            tmp_path, _holdings_config(positions={"VTI": 60, "VXUS": 30}, cash=1_000)
        )

        exit_code = main(["check", "--config", config_path])
        assert exit_code == 3  # VTI is 3.3 pts underweight (issue #45 weights)

        history_path = tmp_path / "history.json"
        entries = json.loads(history_path.read_text(encoding="utf-8"))
        assert len(entries) == 1
        entry = entries[0]
        assert set(entry) == {
            "timestamp",
            "prices",
            "weights_percent",
            "drift_points",
            "cash",
            "breach",
        }
        assert entry["prices"] == {"VTI": 100.0, "VXUS": 100.0}
        # Weights over invested value only; cash recorded in dollars.
        assert entry["weights_percent"] == pytest.approx(
            {"VTI": 66.6667, "VXUS": 33.3333}, abs=1e-3
        )
        assert entry["drift_points"] == pytest.approx(
            {"VTI": -3.3333, "VXUS": 3.3333}, abs=1e-3
        )
        assert entry["cash"] == pytest.approx(1_000.0)
        assert entry["breach"] is True

    def test_history_write_failure_warns_and_keeps_exit_code(
        self, capsys, stubbed_prices, tmp_path, monkeypatch
    ):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        config_path = _write_config(tmp_path, _holdings_config())
        # A file in the parent slot makes the write impossible.
        blocker = tmp_path / "blocked"
        blocker.write_text("not a directory", encoding="utf-8")
        monkeypatch.setattr(cli, "HISTORY_PATH", blocker / "history.json")

        exit_code = main(["check", "--config", config_path])
        captured = capsys.readouterr()

        assert exit_code == 0  # within threshold: unaffected by the warning
        assert "Drift:" in captured.out
        assert "warning" in captured.err


class TestHistoryCommand:
    """`pb history` prints recent entries, newest first."""

    def _write_history(self, path: Path, entries: list[dict]) -> None:
        path.write_text(json.dumps(entries), encoding="utf-8")

    def test_history_prints_entries_newest_first(self, capsys, tmp_path, monkeypatch):
        history_path = tmp_path / "history.json"
        self._write_history(
            history_path,
            [
                {
                    "timestamp": "2026-12-04T18:00:00+00:00",
                    "weights_percent": {"VTI": 68.2, "VXUS": 30.6},
                    "drift_points": {"VTI": -1.8, "VXUS": 0.6},
                    "cash_percent": 1.2,
                    "breach": False,
                },
                {
                    "timestamp": "2026-12-05T18:00:00+00:00",
                    "weights_percent": {"VTI": 65.0, "VXUS": 35.0},
                    "drift_points": {"VTI": -5.0, "VXUS": 5.0},
                    "cash_percent": 0.0,
                    "breach": True,
                },
            ],
        )
        monkeypatch.setattr(cli, "HISTORY_PATH", history_path)

        exit_code = main(["history"])
        out = capsys.readouterr().out

        assert exit_code == 0
        lines = [line for line in out.splitlines() if line]
        assert len(lines) == 2
        assert lines[0] == (
            "2026-12-05T18:00:00+00:00  VTI 65.0% (-5.0)  VXUS 35.0% (+5.0)  "
            "cash 0.0%  BREACH"
        )
        assert lines[1] == (
            "2026-12-04T18:00:00+00:00  VTI 68.2% (-1.8)  VXUS 30.6% (+0.6)  "
            "cash 1.2%"
        )

    def test_history_without_file_prints_no_history_yet(self, capsys, tmp_path, monkeypatch):
        monkeypatch.setattr(cli, "HISTORY_PATH", tmp_path / "missing" / "history.json")

        exit_code = main(["history"])
        out = capsys.readouterr().out

        assert exit_code == 0
        assert "No history yet." in out

    def test_history_last_limits_output_newest_first(self, capsys, tmp_path, monkeypatch):
        history_path = tmp_path / "history.json"
        self._write_history(
            history_path,
            [
                {"timestamp": f"2026-12-0{day}T18:00:00+00:00"} for day in range(1, 4)
            ],
        )
        monkeypatch.setattr(cli, "HISTORY_PATH", history_path)

        exit_code = main(["history", "--last", "2"])
        out = capsys.readouterr().out

        assert exit_code == 0
        lines = [line for line in out.splitlines() if line]
        assert len(lines) == 2
        assert "2026-12-03" in lines[0]
        assert "2026-12-02" in lines[1]

    def test_history_rejects_negative_last(self, capsys, tmp_path, monkeypatch):
        monkeypatch.setattr(cli, "HISTORY_PATH", tmp_path / "history.json")

        exit_code = main(["history", "--last", "-1"])
        captured = capsys.readouterr()

        assert exit_code == 1
        assert "non-negative" in captured.err


def _raise_os_error(*_args) -> None:
    """Stand-in for update_income that always fails the write."""
    raise OSError("read-only filesystem")


def _raise_portfolio_edit_error(*_args) -> None:
    """Stand-in for record_cash_increment that always fails the edit."""
    raise PortfolioEditError("cannot edit the cash line")


# A config written as raw text so the paycheck tests keep comments intact.
_PERCENT_INCOME_CONFIG_TEXT = """# Target 70/30 split; income drives the paycheck contribution.
portfolio:
  targets:
    VTI: 70
    VXUS: 30
  drift_threshold_points: 3
  percent_of_income: 25
  income: 400  # current income
  positions:
    VTI: 72
    VXUS: 28
  cash: 0
"""


class TestPaycheckCommand:
    """`pb paycheck <amount>` plans one paycheck by CLI amount."""

    @staticmethod
    def _stub_input(monkeypatch, answer: str | None) -> list[str]:
        """Replace builtins.input; returns the recorded prompts.

        *answer* is what input() returns; None simulates EOF.
        """
        prompts: list[str] = []

        def fake_input(prompt: str = "") -> str:
            prompts.append(prompt)
            if answer is None:
                raise EOFError
            return answer

        monkeypatch.setattr(builtins, "input", fake_input)
        return prompts

    def _write_percent_income_config(self, tmp_path: Path) -> Path:
        path = tmp_path / "portfolio.yaml"
        path.write_text(_PERCENT_INCOME_CONFIG_TEXT, encoding="utf-8")
        return path

    def test_paycheck_uses_cli_amount_not_yaml_income(
        self, capsys, stubbed_prices, tmp_path, monkeypatch
    ):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        self._stub_input(monkeypatch, "n")
        config_path = self._write_percent_income_config(tmp_path)

        # yaml income is $400; 25% of the $2,000 paycheck must be $500.
        exit_code = main(["paycheck", "2000", "--config", str(config_path)])
        out = capsys.readouterr().out

        assert exit_code == 0
        assert "Deploying $500.00" in out
        assert "$2,000.00 income" in out
        # #13: the source label reflects the paycheck amount, not "--income override"
        assert "paycheck amount" in out
        assert "--income override" not in out

    def test_paycheck_rejects_non_positive_amount(
        self, capsys, stubbed_prices, tmp_path, monkeypatch
    ):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        prompts = self._stub_input(monkeypatch, "y")
        config_path = self._write_percent_income_config(tmp_path)

        exit_code = main(["paycheck", "-5", "--config", str(config_path)])
        captured = capsys.readouterr()

        assert exit_code == 1
        assert "positive" in captured.err
        # A rejected amount never reaches the income prompt.
        assert prompts == []

    def test_paycheck_requires_percent_of_income(
        self, capsys, stubbed_prices, tmp_path, monkeypatch
    ):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        self._stub_input(monkeypatch, "y")
        config_path = _write_config(tmp_path, _holdings_config())

        exit_code = main(["paycheck", "500", "--config", config_path])
        captured = capsys.readouterr()

        assert exit_code == 1
        assert "percent_of_income" in captured.err

    def test_paycheck_yes_updates_income_in_place(
        self, capsys, stubbed_prices, tmp_path, monkeypatch
    ):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        prompts = self._stub_input(monkeypatch, "Y")
        config_path = self._write_percent_income_config(tmp_path)

        exit_code = main(["paycheck", "2000", "--config", str(config_path)])
        captured = capsys.readouterr()

        assert exit_code == 0
        assert prompts == [f"Set income in {config_path} to $2,000.00? [y/N]"]
        assert f"Updated income in {config_path} to $2,000.00." in captured.out
        # The income line is rewritten, comments and layout preserved.
        text = config_path.read_text(encoding="utf-8")
        assert "  income: 2000  # current income\n" in text
        assert "# Target 70/30 split" in text
        # The rewritten config still loads and parses the new income.
        config = load_config(config_path)
        assert config.contribution.income == 2000.0

    def test_paycheck_no_answer_leaves_income_unchanged(
        self, capsys, stubbed_prices, tmp_path, monkeypatch
    ):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        self._stub_input(monkeypatch, "n")
        config_path = self._write_percent_income_config(tmp_path)
        before = config_path.read_text(encoding="utf-8")

        exit_code = main(["paycheck", "2000", "--config", str(config_path)])
        captured = capsys.readouterr()

        assert exit_code == 0
        assert config_path.read_text(encoding="utf-8") == before
        assert "Updated income" not in captured.out

    def test_paycheck_eof_skips_prompt_update_silently(
        self, capsys, stubbed_prices, tmp_path, monkeypatch
    ):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        self._stub_input(monkeypatch, None)
        config_path = self._write_percent_income_config(tmp_path)
        before = config_path.read_text(encoding="utf-8")

        exit_code = main(["paycheck", "2000", "--config", str(config_path)])
        captured = capsys.readouterr()

        assert exit_code == 0
        assert config_path.read_text(encoding="utf-8") == before
        assert "Updated income" not in captured.out

    def test_paycheck_income_update_failure_warns_but_keeps_exit_code(
        self, capsys, stubbed_prices, tmp_path, monkeypatch
    ):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        self._stub_input(monkeypatch, "y")
        config_path = self._write_percent_income_config(tmp_path)
        # Fail the update at its seam; chmod-based read-only files succeed
        # anyway when the test process runs as root (common in CI).
        monkeypatch.setattr(cli, "update_income", _raise_os_error)

        exit_code = main(["paycheck", "2000", "--config", str(config_path)])
        captured = capsys.readouterr()

        assert exit_code == 0
        assert f"warning: could not update income in {config_path}" in captured.err

    def test_paycheck_exits_3_on_breach_like_plan(
        self, capsys, stubbed_prices, tmp_path, monkeypatch
    ):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        self._stub_input(monkeypatch, "n")
        # 65/35 positions are 5 pts off target: a breach at the 3-point alert.
        config_path = tmp_path / "portfolio.yaml"
        config_path.write_text(
            _PERCENT_INCOME_CONFIG_TEXT.replace("VTI: 72", "VTI: 65").replace(
                "VXUS: 28", "VXUS: 35"
            ),
            encoding="utf-8",
        )

        exit_code = main(["paycheck", "100", "--config", str(config_path)])
        out = capsys.readouterr().out

        assert exit_code == 3  # breach exit code, same as plan
        assert "Deploying $25.00" in out

    def _write_notify_config(self, tmp_path: Path) -> Path:
        """Percent-income config plus an ntfy topic, for --notify tests."""
        path = tmp_path / "portfolio.yaml"
        path.write_text(
            _PERCENT_INCOME_CONFIG_TEXT.replace(
                "  cash: 0\n", "  cash: 0\n  ntfy_topic: paycheck-topic\n"
            ),
            encoding="utf-8",
        )
        return path

    def test_paycheck_notify_sends_drift_and_guidance(
        self, capsys, stubbed_prices, tmp_path, monkeypatch, recorded_sends
    ):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        self._stub_input(monkeypatch, "n")
        config_path = self._write_notify_config(tmp_path)

        exit_code = main(
            ["paycheck", "2000", "--config", str(config_path), "--notify"]
        )
        out = capsys.readouterr().out

        assert exit_code == 0
        topic, title, body = recorded_sends.calls[0]
        assert topic == "paycheck-topic"
        assert title == "Portfolio plan"
        # The pushed body carries both the drift table and the plan guidance.
        assert "Drift:" in body
        assert "goes to VXUS" in body
        # The same guidance line is printed locally.
        assert "goes to VXUS" in out

    def test_paycheck_notify_send_failure_exits_2(
        self, capsys, stubbed_prices, tmp_path, monkeypatch, recorded_sends
    ):
        recorded_sends.exception = NotifyError("ntfy POST failed: HTTP 503")
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        self._stub_input(monkeypatch, "n")
        config_path = self._write_notify_config(tmp_path)

        exit_code = main(
            ["paycheck", "2000", "--config", str(config_path), "--notify"]
        )
        captured = capsys.readouterr()

        assert exit_code == 2
        assert "HTTP 503" in captured.err

    def test_paycheck_yes_updates_income_and_cash(
        self, capsys, stubbed_prices, tmp_path, monkeypatch
    ):
        # #22: the yes path also adds the paycheck to the cash line.
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        self._stub_input(monkeypatch, "y")
        config_path = self._write_percent_income_config(tmp_path)

        exit_code = main(["paycheck", "2000", "--config", str(config_path)])
        captured = capsys.readouterr()

        assert exit_code == 0
        assert "Cash: $0.00 → $2,000.00" in captured.out
        text = config_path.read_text(encoding="utf-8")
        assert "  cash: 2000\n" in text
        # The income line is still rewritten, comments and layout preserved.
        assert "  income: 2000  # current income\n" in text
        config = load_config(config_path)
        assert config.contribution.income == 2000.0
        assert config.cash == pytest.approx(2000.0)

    def test_paycheck_yes_without_cash_line_leaves_cash_alone(
        self, capsys, stubbed_prices, tmp_path, monkeypatch
    ):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        self._stub_input(monkeypatch, "y")
        text = _PERCENT_INCOME_CONFIG_TEXT.replace("  cash: 0\n", "")
        config_path = tmp_path / "portfolio.yaml"
        config_path.write_text(text, encoding="utf-8")

        exit_code = main(["paycheck", "2000", "--config", str(config_path)])
        captured = capsys.readouterr()

        assert exit_code == 0
        # The 'Cash: $prev → $new' line only prints when a cash line exists.
        assert "Cash: $" not in captured.out
        updated = config_path.read_text(encoding="utf-8")
        assert "cash" not in updated
        # The income update still happened.
        assert "  income: 2000  # current income\n" in updated

    def test_paycheck_cash_edit_failure_warns_and_keeps_exit_code(
        self, capsys, stubbed_prices, tmp_path, monkeypatch
    ):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        self._stub_input(monkeypatch, "y")
        config_path = self._write_percent_income_config(tmp_path)
        # Fail the cash edit at its seam; the income update must survive.
        monkeypatch.setattr(cli, "record_cash_increment", _raise_portfolio_edit_error)

        exit_code = main(["paycheck", "2000", "--config", str(config_path)])
        captured = capsys.readouterr()

        assert exit_code == 0
        assert f"warning: could not update cash in {config_path}" in captured.err
        text = config_path.read_text(encoding="utf-8")
        assert "  income: 2000  # current income\n" in text


class TestAlertCommand:
    """`pb alert`: dedupe-gated ntfy pushes for drift breaches (M7)."""

    @staticmethod
    def _config(tmp_path, **overrides) -> str:
        """A 70/30 config with a topic; override positions to set drift."""
        section = {"positions": {"VTI": 61, "VXUS": 39}}  # 9 pts off at even prices
        section.update(overrides)
        raw = _holdings_config(ntfy_topic="nightly-test", **section)
        return _write_config(tmp_path, raw)

    def test_alert_never_alerted_breach_sends_and_writes_state(
        self, capsys, alert_env, tmp_path, recorded_sends
    ):
        configure, state_path, set_now = alert_env
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        _seed_alert_state(state_path, {})
        set_now(ALERT_NOW)
        config_path = self._config(tmp_path)

        exit_code = main(["alert", "--config", config_path])
        captured = capsys.readouterr()

        # A real breach, but the exit code says "run succeeded", not 3.
        assert exit_code == 0
        assert len(recorded_sends.calls) == 1
        topic, title, body = recorded_sends.calls[0]
        assert topic == "nightly-test"
        assert title == "Portfolio alert"
        assert "Drift:" in body and "Trade plan:" in body
        # 9 pts vs a 3-pt threshold: 3x, the priority-5 band.
        assert recorded_sends.kwargs[0]["priority"] == 5

        state = json.loads(state_path.read_text(encoding="utf-8"))
        assert set(state) == {"VTI", "VXUS"}
        for record in state.values():
            assert record["drift_points"] == pytest.approx(9.0)
            assert record["alerted_at"] == ALERT_NOW.isoformat()

        entries = _load_history(tmp_path)
        assert len(entries) == 1
        assert entries[0]["status"] == "ok"
        assert entries[0]["breach"] is True
        assert set(entries[0]) == {
            "timestamp",
            "prices",
            "weights_percent",
            "drift_points",
            "cash",
            "breach",
            "status",
        }

    def test_alert_suppressed_run_sends_nothing_and_keeps_state(
        self, capsys, alert_env, tmp_path, recorded_sends
    ):
        configure, state_path, set_now = alert_env
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        recent = (ALERT_NOW - timedelta(days=2)).isoformat()
        # 4.5 pts recorded 2 days ago vs 5.0 now: 0.5 pts growth < 1.0.
        _seed_alert_state(
            state_path, {"VTI": (4.5, recent), "VXUS": (4.5, recent)}
        )
        set_now(ALERT_NOW)
        config_path = self._config(tmp_path, positions={"VTI": 65, "VXUS": 35})
        before = state_path.read_text(encoding="utf-8")

        exit_code = main(["alert", "--config", config_path])
        out = capsys.readouterr().out

        assert exit_code == 0
        assert recorded_sends.calls == []
        assert "suppressed" in out
        assert state_path.read_text(encoding="utf-8") == before
        entries = _load_history(tmp_path)
        assert len(entries) == 1
        assert entries[0]["status"] == "ok"

    def test_alert_refires_at_exactly_14_days(
        self, capsys, alert_env, tmp_path, recorded_sends
    ):
        configure, state_path, set_now = alert_env
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        # Exactly 14 days old with unchanged drift: the window is inclusive.
        _seed_alert_state(
            state_path, {"VTI": (9.0, (ALERT_NOW - timedelta(days=14)).isoformat())}
        )
        set_now(ALERT_NOW)
        config_path = self._config(tmp_path)

        exit_code = main(["alert", "--config", config_path])

        assert exit_code == 0
        assert len(recorded_sends.calls) == 1

    def test_alert_does_not_refire_one_second_before_14_days(
        self, capsys, alert_env, tmp_path, recorded_sends
    ):
        configure, state_path, set_now = alert_env
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        almost = ALERT_NOW - timedelta(days=14, seconds=-1)
        _seed_alert_state(
            state_path,
            {"VTI": (9.0, almost.isoformat()), "VXUS": (9.0, almost.isoformat())},
        )
        set_now(ALERT_NOW)
        config_path = self._config(tmp_path)

        exit_code = main(["alert", "--config", config_path])

        assert exit_code == 0
        assert recorded_sends.calls == []

    def test_alert_refires_on_exactly_1_point_growth(
        self, capsys, alert_env, tmp_path, recorded_sends
    ):
        configure, state_path, set_now = alert_env
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        recent = (ALERT_NOW - timedelta(days=2)).isoformat()
        # Recorded 8.0 vs 9.0 now: growth is exactly the 1.0-pt trigger.
        _seed_alert_state(state_path, {"VTI": (8.0, recent)})
        set_now(ALERT_NOW)
        config_path = self._config(tmp_path)

        exit_code = main(["alert", "--config", config_path])

        assert exit_code == 0
        assert len(recorded_sends.calls) == 1

    def test_alert_does_not_refire_on_0_99_point_growth(
        self, capsys, alert_env, tmp_path, recorded_sends
    ):
        configure, state_path, set_now = alert_env
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        recent = (ALERT_NOW - timedelta(days=2)).isoformat()
        _seed_alert_state(state_path, {"VTI": (8.01, recent), "VXUS": (8.01, recent)})
        set_now(ALERT_NOW)
        config_path = self._config(tmp_path)

        exit_code = main(["alert", "--config", config_path])

        assert exit_code == 0
        assert recorded_sends.calls == []

    @pytest.mark.parametrize(
        "vti_weight,expected_priority",
        [
            (67.0, 3),  # drift 3.0 pts: 1x threshold
            (64.0, 4),  # drift 6.0 pts: exactly 2x threshold
            (61.0, 5),  # drift 9.0 pts: exactly 3x threshold
            (61.3, 4),  # drift 8.7 pts (2.9x): above 2x, below 3x
        ],
    )
    def test_alert_priority_mapping_end_to_end(
        self, capsys, alert_env, tmp_path, recorded_sends,
        vti_weight, expected_priority,
    ):
        configure, state_path, set_now = alert_env
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        _seed_alert_state(state_path, {})
        set_now(ALERT_NOW)
        # At equal prices and no cash, share counts equal weight percent,
        # so VTI weight w gives both assets the same 70 - w drift.
        config_path = self._config(
            tmp_path,
            positions={"VTI": vti_weight, "VXUS": 100 - vti_weight},
        )

        exit_code = main(["alert", "--config", config_path])

        assert exit_code == 0
        assert len(recorded_sends.calls) == 1
        assert recorded_sends.kwargs[0]["priority"] == expected_priority

    def test_alert_multiple_firing_assets_one_send_separate_records(
        self, capsys, alert_env, tmp_path, recorded_sends
    ):
        configure, state_path, set_now = alert_env
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        recent = (ALERT_NOW - timedelta(days=2)).isoformat()
        # VTI never alerted (fires at 9 pts); VXUS alerted 2 days ago at
        # 8.5 (0.5 growth, suppressed) — one message for VTI only.
        _seed_alert_state(state_path, {"VXUS": (8.5, recent)})
        set_now(ALERT_NOW)
        config_path = self._config(tmp_path)
        before_vxus = json.loads(state_path.read_text(encoding="utf-8"))["VXUS"]

        exit_code = main(["alert", "--config", config_path])

        assert exit_code == 0
        assert len(recorded_sends.calls) == 1
        body = recorded_sends.calls[0][2]
        trade_plan = body.split("Trade plan:", 1)[1]
        # Firing-asset lines are the only indented lines; guidance text may
        # mention suppressed tickers, so scope the exclusion to those lines.
        firing_lines = [
            line for line in trade_plan.splitlines() if line.startswith("  ")
        ]
        assert "VTI: -9.0 pts" in "\n".join(firing_lines)  # firing asset present
        assert not any("VXUS" in line for line in firing_lines)  # suppressed excluded
        # Worst firing drift is 9 → priority 5 even though VXUS breached.
        assert recorded_sends.kwargs[0]["priority"] == 5

        state = json.loads(state_path.read_text(encoding="utf-8"))
        assert state["VTI"]["alerted_at"] == ALERT_NOW.isoformat()
        assert state["VXUS"] == before_vxus  # suppressed record untouched

    def test_alert_no_breach_exits_0_without_sending(
        self, capsys, alert_env, tmp_path, recorded_sends
    ):
        configure, state_path, set_now = alert_env
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        _seed_alert_state(state_path, {})
        set_now(ALERT_NOW)
        # 2 pts off target: inside the 3-pt threshold.
        config_path = self._config(
            tmp_path, positions={"VTI": 68, "VXUS": 32}
        )

        exit_code = main(["alert", "--config", config_path])
        out = capsys.readouterr().out

        assert exit_code == 0
        assert recorded_sends.calls == []
        assert "nothing to do" in out
        assert json.loads(state_path.read_text(encoding="utf-8")) == {}
        entries = _load_history(tmp_path)
        assert len(entries) == 1
        assert entries[0]["status"] == "ok"
        assert entries[0]["breach"] is False

    def test_alert_stale_prices_fire_with_stale_marker(
        self, capsys, alert_env, tmp_path, recorded_sends
    ):
        configure, state_path, set_now = alert_env
        _ = state_path
        # No fresh prices at all: fall back to the stale cache and mark it.
        configure({}, {"VTI": "network down", "VXUS": "network down"})
        cache_path = tmp_path / "prices.json"
        _write_cache(cache_path, {"VTI": 100.0, "VXUS": 100.0})
        _seed_alert_state(state_path, {})
        set_now(ALERT_NOW)
        config_path = self._config(tmp_path)

        exit_code = main(["alert", "--config", config_path])

        assert exit_code == 0
        assert len(recorded_sends.calls) == 1
        body = recorded_sends.calls[0][2]
        assert "STALE (as-of 2026-12-03 21:00 UTC)" in body

    def test_alert_notify_failure_exits_2_with_error_history(
        self, capsys, alert_env, tmp_path, recorded_sends
    ):
        configure, state_path, set_now = alert_env
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        _seed_alert_state(state_path, {})
        set_now(ALERT_NOW)
        config_path = self._config(tmp_path)
        recorded_sends.exception = NotifyError("ntfy POST failed: HTTP 503")
        before = state_path.read_text(encoding="utf-8")

        exit_code = main(["alert", "--config", config_path])
        captured = capsys.readouterr()

        assert exit_code == 2
        assert "ntfy POST failed" in captured.err
        # Failed delivery must not advance the dedupe clock.
        assert state_path.read_text(encoding="utf-8") == before
        entries = _load_history(tmp_path)
        assert len(entries) == 1
        assert entries[0]["status"] == "error"
        assert "503" in entries[0]["error"]

    def test_alert_fetch_failure_without_cache_exits_1_with_error_history(
        self, capsys, alert_env, tmp_path, recorded_sends
    ):
        configure, state_path, set_now = alert_env
        configure({}, {"VTI": "no data", "VXUS": "no data"})
        set_now(ALERT_NOW)
        config_path = self._config(tmp_path)

        exit_code = main(["alert", "--config", config_path])
        captured = capsys.readouterr()

        assert exit_code == 1
        assert "No price available" in captured.err
        assert recorded_sends.calls == []
        entries = _load_history(tmp_path)
        assert len(entries) == 1
        assert entries[0]["status"] == "error"
        # `pb history` must stay backward compatible with the snapshot-less
        # error record.
        assert main(["history"]) == 0

    def test_alert_missing_topic_exits_2_without_sending(
        self, capsys, alert_env, tmp_path, recorded_sends
    ):
        configure, state_path, set_now = alert_env
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        _seed_alert_state(state_path, {})
        set_now(ALERT_NOW)
        raw = _holdings_config(positions={"VTI": 61, "VXUS": 39})
        config_path = _write_config(tmp_path, raw)
        before = state_path.read_text(encoding="utf-8")

        exit_code = main(["alert", "--config", config_path])
        captured = capsys.readouterr()

        assert exit_code == 2
        assert "ntfy_topic" in captured.err
        assert recorded_sends.calls == []
        assert state_path.read_text(encoding="utf-8") == before
        entries = _load_history(tmp_path)
        assert len(entries) == 1
        assert entries[0]["status"] == "error"

    def test_alert_corrupt_state_exits_1_with_stderr(
        self, capsys, alert_env, tmp_path, recorded_sends
    ):
        configure, state_path, set_now = alert_env
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        state_path.write_text("{not json", encoding="utf-8")
        set_now(ALERT_NOW)
        config_path = self._config(tmp_path)

        exit_code = main(["alert", "--config", config_path])
        captured = capsys.readouterr()

        assert exit_code == 1
        assert "Corrupt alert state" in captured.err
        assert recorded_sends.calls == []
        entries = _load_history(tmp_path)
        assert len(entries) == 1
        assert entries[0]["status"] == "error"

    def test_alert_state_flag_overrides_default_path(
        self, capsys, alert_env, tmp_path, recorded_sends, monkeypatch
    ):
        configure, state_path, set_now = alert_env
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        _seed_alert_state(state_path, {})
        set_now(ALERT_NOW)
        config_path = self._config(tmp_path)
        override_path = tmp_path / "custom_state.json"
        # The override must exist too: a missing state file is a loud error,
        # never a silent "never alerted" reset.
        _seed_alert_state(override_path, {})

        exit_code = main(
            ["alert", "--config", config_path, "--alert-state", str(override_path)]
        )

        assert exit_code == 0
        assert override_path.is_file()
        # The default path was only read, never written.
        assert json.loads(state_path.read_text(encoding="utf-8")) == {}

    def test_alert_dry_run_prints_decisions_and_writes_nothing(
        self, capsys, alert_env, tmp_path, recorded_sends
    ):
        configure, state_path, set_now = alert_env
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        recent = (ALERT_NOW - timedelta(days=2)).isoformat()
        _seed_alert_state(state_path, {"VXUS": (8.5, recent)})
        set_now(ALERT_NOW)
        config_path = self._config(tmp_path)
        before = state_path.read_text(encoding="utf-8")

        exit_code = main(["alert", "--dry-run", "--config", config_path])
        out = capsys.readouterr().out

        assert exit_code == 0
        assert "VTI: ALERT (never alerted)" in out
        assert (
            "VXUS: suppress (last alert 2 days ago, "
            "drift change 0.50 pts < 1.0)" in out
        )
        assert "Priority if sent: 5" in out
        assert recorded_sends.calls == []
        assert state_path.read_text(encoding="utf-8") == before
        # Dry runs never touch the history file.
        assert not (tmp_path / "history.json").exists()

    def test_alert_dry_run_shows_expiry_and_growth_reasons(
        self, capsys, alert_env, tmp_path, recorded_sends
    ):
        configure, state_path, set_now = alert_env
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        _seed_alert_state(
            state_path,
            {
                "VTI": (9.0, (ALERT_NOW - timedelta(days=14)).isoformat()),
                "VXUS": (8.0, (ALERT_NOW - timedelta(days=2)).isoformat()),
            },
        )
        set_now(ALERT_NOW)
        config_path = self._config(tmp_path)

        exit_code = main(["alert", "--dry-run", "--config", config_path])
        out = capsys.readouterr().out

        assert exit_code == 0
        assert "VTI: ALERT (last alert 14 days ago)" in out
        assert "VXUS: ALERT (drift grew 1.0 pts since last alert)" in out

    def test_alert_dry_run_fetch_failure_exits_1_without_history(
        self, capsys, alert_env, tmp_path, recorded_sends
    ):
        configure, state_path, set_now = alert_env
        configure({}, {"VTI": "no data", "VXUS": "no data"})
        set_now(ALERT_NOW)
        config_path = self._config(tmp_path)

        exit_code = main(["alert", "--dry-run", "--config", config_path])
        captured = capsys.readouterr()

        assert exit_code == 1
        assert "No price available" in captured.err
        assert recorded_sends.calls == []
        # Dry runs never write history, even when they fail.
        assert not (tmp_path / "history.json").exists()

    def test_alert_dry_run_corrupt_state_exits_1_without_history(
        self, capsys, alert_env, tmp_path, recorded_sends
    ):
        configure, state_path, set_now = alert_env
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        state_path.write_text("{not json", encoding="utf-8")
        set_now(ALERT_NOW)
        config_path = self._config(tmp_path)

        exit_code = main(["alert", "--dry-run", "--config", config_path])
        captured = capsys.readouterr()

        assert exit_code == 1
        assert "Corrupt alert state" in captured.err
        assert recorded_sends.calls == []
        assert not (tmp_path / "history.json").exists()

    def test_alert_config_error_exits_1(self, capsys, alert_env):
        exit_code = main(["alert", "--config", "/nonexistent/portfolio.yaml"])
        captured = capsys.readouterr()

        assert exit_code == 1
        assert "not found" in captured.err


class TestAlertConfigErrorHistory:
    """Issue #24: a config failure still records exactly one error history
    record (like the no-price path), and dry runs still write nothing."""

    @staticmethod
    def _invalid_config(tmp_path: Path) -> Path:
        """A config that exists but fails YAML parsing (ConfigError on load)."""
        path = tmp_path / "portfolio.yaml"
        path.write_text("portfolio: {invalid yaml\n", encoding="utf-8")
        return path

    def test_alert_config_error_writes_one_error_history_record(
        self, capsys, alert_env, tmp_path, recorded_sends
    ):
        configure, state_path, set_now = alert_env
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        _seed_alert_state(state_path, {})
        set_now(ALERT_NOW)
        config_path = self._invalid_config(tmp_path)
        expected_error = None
        try:
            load_config(config_path)
        except ConfigError as exc:
            expected_error = str(exc)
        assert expected_error is not None

        exit_code = main(["alert", "--config", str(config_path)])
        captured = capsys.readouterr()

        assert exit_code == 1
        assert "error:" in captured.err
        assert recorded_sends.calls == []
        entries = _load_history(tmp_path)
        assert len(entries) == 1
        entry = entries[0]
        assert entry["status"] == "error"
        assert entry["error"] == expected_error
        # No drift snapshot keys: the run failed before drift was computed.
        assert entry["prices"] == {}
        assert entry["breach"] is False
        assert set(entry) == {"timestamp", "prices", "breach", "status", "error"}
        # `pb history` must stay compatible with the snapshot-less record.
        assert main(["history"]) == 0

    def test_alert_dry_run_config_error_writes_no_history(
        self, capsys, alert_env, tmp_path, recorded_sends
    ):
        configure, state_path, set_now = alert_env
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        _seed_alert_state(state_path, {})
        set_now(ALERT_NOW)
        config_path = self._invalid_config(tmp_path)

        exit_code = main(["alert", "--dry-run", "--config", str(config_path)])
        captured = capsys.readouterr()

        assert exit_code == 1
        assert "error:" in captured.err
        assert recorded_sends.calls == []
        # Dry runs never write history, even when they fail.
        assert not (tmp_path / "history.json").exists()


class TestWatchdogCommand:
    """`pb watchdog`: ntfy-alert when the nightly job has been silent (M-watchdog).

    The watchdog never appends to the history file — a self-recorded 'ok'
    entry would reset the last-successful-run clock and silence it forever.
    """

    # 22:30 UTC: the second cron line, after the 22:00 nightly alert.
    WATCHDOG_NOW = datetime(2026, 12, 5, 22, 30, tzinfo=timezone.utc)

    @staticmethod
    def _env(monkeypatch, tmp_path, days_since_success: float | None):
        """Point HISTORY_PATH and _alert_now at test-owned seams; seed the
        history file. days_since_success=None writes no history file at all."""
        history_path = tmp_path / "history.json"
        monkeypatch.setattr(cli, "HISTORY_PATH", history_path)
        monkeypatch.setattr(cli, "_alert_now", lambda: TestWatchdogCommand.WATCHDOG_NOW)
        if days_since_success is not None:
            stamp = (TestWatchdogCommand.WATCHDOG_NOW - timedelta(days=days_since_success)).isoformat()
            history_path.write_text(
                json.dumps([{"timestamp": stamp, "status": "ok"}]), encoding="utf-8"
            )
        return history_path

    @staticmethod
    def _config(tmp_path) -> str:
        return _write_config(tmp_path, _holdings_config(ntfy_topic="nightly-test"))

    def test_watchdog_future_dated_entry_clamps_days_ago_at_zero(
        self, capsys, stubbed_prices, tmp_path, monkeypatch, recorded_sends
    ):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        # A timestamp ~1.2 h in the future (host clock skew) must display as
        # "0.0 days ago", never a negative value — and is trivially not due.
        history_path = self._env(monkeypatch, tmp_path, days_since_success=-1.2 / 24)
        config_path = self._config(tmp_path)

        exit_code = main(["watchdog", "--config", config_path])
        out = capsys.readouterr().out

        assert exit_code == 0
        assert recorded_sends.calls == []
        assert "0.0 days ago" in out
        assert "watchdog OK" in out

    def test_watchdog_not_due_exits_0_and_sends_nothing(
        self, capsys, stubbed_prices, tmp_path, monkeypatch, recorded_sends
    ):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        history_path = self._env(monkeypatch, tmp_path, days_since_success=2)
        before = history_path.read_text(encoding="utf-8")
        config_path = self._config(tmp_path)

        exit_code = main(["watchdog", "--config", config_path])
        out = capsys.readouterr().out

        assert exit_code == 0
        assert recorded_sends.calls == []
        assert "last successful run:" in out
        assert "2.0 days ago" in out
        assert "watchdog OK" in out
        # The watchdog never appends to the history file.
        assert history_path.read_text(encoding="utf-8") == before

    def test_watchdog_due_sends_one_priority_4_message_and_exits_0(
        self, capsys, stubbed_prices, tmp_path, monkeypatch, recorded_sends
    ):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        history_path = self._env(monkeypatch, tmp_path, days_since_success=5)
        before = history_path.read_text(encoding="utf-8")
        config_path = self._config(tmp_path)

        exit_code = main(["watchdog", "--config", config_path])
        out = capsys.readouterr().out

        assert exit_code == 0
        assert "watchdog DUE" in out
        assert len(recorded_sends.calls) == 1
        topic, title, body = recorded_sends.calls[0]
        assert topic == "nightly-test"
        assert title == "Watchdog: nightly portfolio job silent"
        assert "5.0 days ago" in body
        assert "pb history" in body
        assert "cron" in body
        assert recorded_sends.kwargs[0]["priority"] == 4
        assert "sent" in out
        assert history_path.read_text(encoding="utf-8") == before

    def test_watchdog_due_with_no_history_records_sends_and_exits_0(
        self, capsys, stubbed_prices, tmp_path, monkeypatch, recorded_sends
    ):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        history_path = self._env(monkeypatch, tmp_path, days_since_success=None)
        config_path = self._config(tmp_path)

        exit_code = main(["watchdog", "--config", config_path])
        out = capsys.readouterr().out

        assert exit_code == 0
        assert "no successful run recorded" in out
        assert len(recorded_sends.calls) == 1
        body = recorded_sends.calls[0][2]
        assert "No successful run recorded" in body
        # The due run still writes nothing to the history file.
        assert not history_path.exists()

    def test_watchdog_error_status_history_counts_as_no_success(
        self, capsys, stubbed_prices, tmp_path, monkeypatch, recorded_sends
    ):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        history_path = tmp_path / "history.json"
        monkeypatch.setattr(cli, "HISTORY_PATH", history_path)
        monkeypatch.setattr(cli, "_alert_now", lambda: self.WATCHDOG_NOW)
        stamp = (self.WATCHDOG_NOW - timedelta(days=1)).isoformat()
        history_path.write_text(
            json.dumps([{"timestamp": stamp, "status": "error", "error": "boom"}]),
            encoding="utf-8",
        )
        config_path = self._config(tmp_path)

        exit_code = main(["watchdog", "--config", config_path])

        assert exit_code == 0
        assert "no successful run recorded" in capsys.readouterr().out
        assert len(recorded_sends.calls) == 1

    def test_watchdog_due_without_topic_exits_2(
        self, capsys, stubbed_prices, tmp_path, monkeypatch, recorded_sends
    ):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        self._env(monkeypatch, tmp_path, days_since_success=5)
        raw = _holdings_config()  # no topic
        config_path = _write_config(tmp_path, raw)

        exit_code = main(["watchdog", "--config", config_path])
        captured = capsys.readouterr()

        assert exit_code == 2
        assert "ntfy_topic" in captured.err
        assert recorded_sends.calls == []

    def test_watchdog_notify_failure_exits_2(
        self, capsys, stubbed_prices, tmp_path, monkeypatch, recorded_sends
    ):
        recorded_sends.exception = NotifyError("ntfy POST failed: HTTP 503")
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        self._env(monkeypatch, tmp_path, days_since_success=5)
        config_path = self._config(tmp_path)

        exit_code = main(["watchdog", "--config", config_path])
        captured = capsys.readouterr()

        assert exit_code == 2
        assert "HTTP 503" in captured.err

    def test_watchdog_dry_run_when_due_sends_nothing_and_exits_0(
        self, capsys, stubbed_prices, tmp_path, monkeypatch, recorded_sends
    ):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        history_path = self._env(monkeypatch, tmp_path, days_since_success=5)
        before = history_path.read_text(encoding="utf-8")
        config_path = self._config(tmp_path)

        exit_code = main(["watchdog", "--dry-run", "--config", config_path])
        out = capsys.readouterr().out

        assert exit_code == 0
        assert "watchdog DUE" in out
        assert "Would send" in out
        assert recorded_sends.calls == []
        assert history_path.read_text(encoding="utf-8") == before

    def test_watchdog_dry_run_without_topic_sends_nothing_and_exits_0(
        self, capsys, stubbed_prices, tmp_path, monkeypatch, recorded_sends
    ):
        # docs/cli.md contract: a firing ping needs ntfy_topic, but --dry-run
        # works without it (the dry-run branch returns before the topic check).
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        history_path = self._env(monkeypatch, tmp_path, days_since_success=5)
        before = history_path.read_text(encoding="utf-8")
        config_path = _write_config(tmp_path, _holdings_config())  # no topic

        exit_code = main(["watchdog", "--dry-run", "--config", config_path])
        out = capsys.readouterr().out

        assert exit_code == 0
        assert "watchdog DUE" in out
        assert "Would send" in out
        assert "ntfy_topic" not in out
        assert recorded_sends.calls == []
        assert history_path.read_text(encoding="utf-8") == before

    def test_watchdog_dry_run_when_not_due_exits_0(
        self, capsys, stubbed_prices, tmp_path, monkeypatch, recorded_sends
    ):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        self._env(monkeypatch, tmp_path, days_since_success=2)
        config_path = self._config(tmp_path)

        exit_code = main(["watchdog", "--dry-run", "--config", config_path])
        out = capsys.readouterr().out

        assert exit_code == 0
        assert "watchdog OK" in out
        assert recorded_sends.calls == []

    def test_watchdog_config_error_exits_1(self, capsys, stubbed_prices):
        exit_code = main(["watchdog", "--config", "/nonexistent/portfolio.yaml"])
        captured = capsys.readouterr()

        assert exit_code == 1
        assert "not found" in captured.err

    def test_watchdog_appends_nothing_to_history_even_on_send(
        self, capsys, stubbed_prices, tmp_path, monkeypatch, recorded_sends
    ):
        # Explicit regression guard: the watchdog is a reader, never a writer.
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        history_path = self._env(monkeypatch, tmp_path, days_since_success=None)
        config_path = self._config(tmp_path)

        exit_code = main(["watchdog", "--config", config_path])

        assert exit_code == 0
        assert len(recorded_sends.calls) == 1
        assert not history_path.exists()


class TestAlertStateCreateCommand:
    """`pb alert state-create`: seed the alert-state file, idempotently."""

    def test_fresh_seed_creates_empty_state_file(self, capsys, tmp_path):
        # Missing parent directory: the seed must create it too.
        state_path = tmp_path / "nested" / "alert_state.json"

        exit_code = main(["alert", "state-create", "--alert-state", str(state_path)])
        captured = capsys.readouterr()

        assert exit_code == 0
        assert f"alert state created: {state_path}" in captured.out
        assert json.loads(state_path.read_text(encoding="utf-8")) == {}
        # The seeded file must load through the normal reader as an empty state.
        assert load_alert_state(state_path) == {}

    def test_existing_state_file_is_left_untouched(self, capsys, tmp_path):
        state_path = tmp_path / "alert_state.json"
        _seed_alert_state(state_path, {"VXUS": (8.5, "2026-12-05T18:00:00+00:00")})
        before = state_path.read_bytes()

        exit_code = main(
            ["alert", "state-create", "--alert-state", str(state_path)]
        )
        captured = capsys.readouterr()

        assert exit_code == 0
        assert f"alert state already exists: {state_path}" in captured.out
        assert state_path.read_bytes() == before

    def test_default_path_is_used_without_flag(self, capsys, tmp_path, monkeypatch):
        default_path = tmp_path / "default" / "alert_state.json"
        monkeypatch.setattr(cli, "ALERT_STATE_PATH", default_path)

        exit_code = main(["alert", "state-create"])

        assert exit_code == 0
        assert f"alert state created: {default_path}" in capsys.readouterr().out
        assert default_path.is_file()

    def test_runs_without_any_config_file(self, capsys, tmp_path):
        # Pure local operation: a nonexistent --config must not matter.
        state_path = tmp_path / "alert_state.json"

        exit_code = main(
            [
                "alert",
                "state-create",
                "--config",
                "/nonexistent/portfolio.yaml",
                "--alert-state",
                str(state_path),
            ]
        )

        assert exit_code == 0
        assert "alert state created" in capsys.readouterr().out
        assert state_path.is_file()

    def test_write_error_exits_1(self, capsys, tmp_path, monkeypatch):
        state_path = tmp_path / "alert_state.json"

        def fail_write(*args, **kwargs):
            raise OSError("disk on fire")

        monkeypatch.setattr(cli, "save_alert_state", fail_write)

        exit_code = main(
            ["alert", "state-create", "--alert-state", str(state_path)]
        )
        captured = capsys.readouterr()

        assert exit_code == 1
        assert captured.out == ""
        assert "error: " in captured.err

    def test_directory_at_target_exits_1(self, capsys, tmp_path):
        # A directory can never hold the state; seeding must not pretend
        # success (and must not touch the directory).
        state_dir = tmp_path / "alert_state.json"
        state_dir.mkdir()

        exit_code = main(
            ["alert", "state-create", "--alert-state", str(state_dir)]
        )
        captured = capsys.readouterr()

        assert exit_code == 1
        assert captured.out == ""
        assert "not a file" in captured.err
        assert state_dir.is_dir()
