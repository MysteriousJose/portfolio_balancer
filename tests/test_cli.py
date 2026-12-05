"""Tests for the `pb` command-line interface."""

from pathlib import Path

from portfolio_balancer.cli import main

REPO_ROOT = Path(__file__).resolve().parent.parent
PLACEHOLDER_CONFIG = REPO_ROOT / "portfolio.yaml"


def test_check_with_config_before_subcommand(capsys):
    exit_code = main(["--config", str(PLACEHOLDER_CONFIG), "check"])
    assert exit_code == 0
    assert "VTI: 70%" in capsys.readouterr().out


def test_check_with_config_after_subcommand(capsys):
    exit_code = main(["check", "--config", str(PLACEHOLDER_CONFIG)])
    assert exit_code == 0
    assert "VTI: 70%" in capsys.readouterr().out


def test_check_reports_missing_config(capsys):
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