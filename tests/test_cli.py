"""Tests for the `pb` command-line interface (prices stubbed, no network)."""

from pathlib import Path

import pytest
import yaml

from portfolio_balancer import cli
from portfolio_balancer.cli import main
from portfolio_balancer.notify import NotifyError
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


class _SendRecorder:
    """Stand-in for cli.send_ntfy_message: records calls, optionally fails."""

    def __init__(self):
        self.calls: list[tuple[str, str, str]] = []
        self.exception: Exception | None = None

    def __call__(self, topic, title, body, **kwargs):
        self.calls.append((topic, title, body))
        if self.exception is not None:
            raise self.exception


@pytest.fixture
def recorded_sends(monkeypatch):
    """Replace the notify send seam so tests never hit the network."""
    recorder = _SendRecorder()
    monkeypatch.setattr(cli, "send_ntfy_message", recorder)
    return recorder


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
        assert "Cash: 0.0% of portfolio" in out

    def test_drift_at_threshold_is_alert(self, capsys, stubbed_prices, tmp_path):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        config_path = _write_config(
            tmp_path, _holdings_config(positions={"VTI": 65, "VXUS": 35})
        )

        exit_code = main(["check", "--config", config_path])
        out = capsys.readouterr().out

        assert exit_code == 0
        assert "VTI 65.0% (target 70%, drift 5.0 pts — ALERT)" in out
        assert "VXUS 35.0% (target 30%, drift 5.0 pts — ALERT)" in out

    def test_cash_share_is_shown(self, capsys, stubbed_prices, tmp_path):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        config_path = _write_config(
            tmp_path, _holdings_config(positions={"VTI": 60, "VXUS": 30}, cash=1_000)
        )

        exit_code = main(["check", "--config", config_path])
        out = capsys.readouterr().out

        assert exit_code == 0
        assert "Cash: 10.0% of portfolio" in out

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

        assert exit_code == 0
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

        assert exit_code == 0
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

        assert exit_code == 0
        # No positions and no cash: every shortfall is $0, so the plan
        # must split by target weights — never "Nothing to deploy.".
        assert "Nothing to deploy." not in out
        assert "$1,400.00 of this paycheck goes to VTI" in out
        assert "$600.00 of this paycheck goes to VXUS" in out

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

        assert exit_code == 0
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
        assert "ntfy_topic" in captured.err

    def test_plan_notify_without_topic_errors_with_exit_2(
        self, capsys, stubbed_prices, tmp_path
    ):
        configure, _ = stubbed_prices
        configure({"VTI": 100.0, "VXUS": 100.0}, {})
        config_path = _write_config(tmp_path, _holdings_config())

        exit_code = main(["plan", "--config", config_path, "--notify"])
        captured = capsys.readouterr()

        assert exit_code == 2
        assert "ntfy_topic" in captured.err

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
        assert "ntfy_topic" in captured.err

    def test_send_test_alert_failure_exits_nonzero(
        self, capsys, stubbed_prices, tmp_path, recorded_sends
    ):
        recorded_sends.exception = NotifyError("ntfy POST failed: name or service not known")
        config_path = _write_config(tmp_path, _holdings_config(ntfy_topic="t"))

        exit_code = main(["send-test-alert", "--config", config_path])
        captured = capsys.readouterr()

        assert exit_code == 2
        assert "ntfy POST failed" in captured.err
