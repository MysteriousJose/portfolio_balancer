"""Web UI tests: FastAPI TestClient against create_app with injected seams.

The fixture portfolio (VTI 70 / VXUS 30 targets; 10 VTI shares at $100 and
20 VXUS shares at $50; cash 0) resolves to $2,000.00 total, 50.0% / 50.0%
effective weights, and -20.0 / +20.0 drift points — both breaching the
3-point threshold. Assertions are on status codes and key substrings, never
whole-HTML snapshots (v3WEB_CONTRACT.md, Test conventions).
"""

import socket
from datetime import datetime, timezone

import pytest
import yaml
from fastapi.testclient import TestClient

from portfolio_balancer import cli
from portfolio_balancer.history import append_history
from portfolio_balancer.rebalance import resolve_contribution
from portfolio_balancer.state import update_cache

NOW = datetime(2026, 12, 5, 18, 0, tzinfo=timezone.utc)
FRESH_PRICES = {"VTI": 100.0, "VXUS": 50.0}
CONFIG_RAW = {
    "portfolio": {
        "targets": {"VTI": 70, "VXUS": 30},
        "drift_threshold_points": 3,
        "percent_of_income": 25,
        "income": 400,
        "positions": {"VTI": 10, "VXUS": 20},
        "cash": 0,
    }
}


def _fetch_fresh(tickers):
    return dict(FRESH_PRICES), {}


def _fetch_failed(tickers):
    return {}, {ticker: "stubbed failure" for ticker in tickers}


@pytest.fixture
def config_path(tmp_path):
    path = tmp_path / "portfolio.yaml"
    path.write_text(yaml.safe_dump(CONFIG_RAW), encoding="utf-8")
    return path


@pytest.fixture
def state_paths(tmp_path):
    return {
        "cache_path": tmp_path / "prices.json",
        "alert_state_path": tmp_path / "alert_state.json",
        "history_path": tmp_path / "history.json",
    }


def _make_client(config_path, state_paths, *, fetch_prices=None):
    """create_app with every seam injected: fixed clock, stubbed prices,
    and all three state files under tmp_path."""
    # Imported lazily so collection (and the port-in-use test) works even
    # when the sibling-lane web package is not yet present.
    from portfolio_balancer.web.app import create_app

    return TestClient(
        create_app(
            config_path,
            now=lambda: NOW,
            fetch_prices=fetch_prices or _fetch_fresh,
            **state_paths,
        )
    )


@pytest.fixture
def client(config_path, state_paths):
    return _make_client(config_path, state_paths)


def test_dashboard_renders_expected_totals(client):
    response = client.get("/")
    assert response.status_code == 200
    body = response.text
    # Total $2,000.00; VTI $1,000 (50.0%) and VXUS $1,000 (50.0%);
    # drift -20.0 / +20.0 pts, both breaching the 3-point threshold.
    assert "2,000.00" in body
    assert "50.0" in body
    assert "20.0" in body
    assert "VTI" in body
    assert "VXUS" in body


def test_plan_shows_expected_contribution(client, config_path, state_paths):
    expected_amount, _description = resolve_contribution(
        income_override=None,
        fixed_amount=None,
        percent_of_income=25,
        default_income=400,
    )
    assert expected_amount == 100.0  # 25% of $400 income
    response = client.get("/plan")
    assert response.status_code == 200
    assert f"{expected_amount:,.2f}" in response.text


def test_paycheck_form_present(client):
    response = client.get("/paycheck")
    assert response.status_code == 200
    body = response.text
    assert 'action="/plan/paycheck"' in body
    assert 'hx-post="/plan/paycheck"' in body
    assert 'name="income"' in body


def test_paycheck_post_income_5000(client):
    expected_amount, _description = resolve_contribution(
        income_override=5000.0,
        fixed_amount=None,
        percent_of_income=25,
        default_income=400,
        source_label="paycheck income",
    )
    assert expected_amount == 1250.0  # 25% of $5,000 paycheck
    response = client.post("/plan/paycheck", data={"income": "5000"})
    assert response.status_code == 200
    assert f"{expected_amount:,.2f}" in response.text


@pytest.mark.parametrize("income", ["abc", "-5"])
def test_paycheck_post_invalid_income(client, config_path, state_paths, income):
    def snapshot():
        # cache_path is excluded on purpose: the contract's per-request flow
        # refreshes the price cache on every request (including this POST).
        # "Nothing persisted" means the paycheck result itself never lands in
        # config, history, or alert state.
        result = {"config": config_path.read_bytes() if config_path.exists() else None}
        for name in ("alert_state_path", "history_path"):
            path = state_paths[name]
            result[name] = path.read_bytes() if path.exists() else None
        return result

    before = snapshot()
    response = client.post("/plan/paycheck", data={"income": income})
    assert response.status_code == 200
    assert "Enter a positive income amount" in response.text
    assert snapshot() == before  # nothing persisted on an invalid paycheck


def test_alerts_renders_rows(client):
    response = client.get("/alerts")
    assert response.status_code == 200
    body = response.text
    assert "VTI" in body
    assert "VXUS" in body


def test_history_empty_then_renders_appended_entry(client, state_paths):
    response = client.get("/history")
    assert response.status_code == 200

    append_history(
        {
            "weights_percent": {"VTI": 50.0, "VXUS": 50.0},
            "drift_points": {"VTI": -20.0, "VXUS": 20.0},
            "cash_percent": 0.0,
            "breach": True,
        },
        state_paths["history_path"],
    )
    response = client.get("/history")
    assert response.status_code == 200
    body = response.text
    assert "VTI 50.0% (-20.0)" in body
    assert "BREACH" in body


def test_stale_badge_when_cached_prices_are_old(config_path, state_paths, tmp_path):
    # Pre-seed the cache with an old as_of and make every live fetch fail,
    # so both tickers resolve from cache and count as stale.
    old_as_of = "2026-12-01T09:00:00+00:00"
    update_cache(
        {"VTI": 100.0, "VXUS": 50.0},
        state_paths["cache_path"],
        as_of=old_as_of,
    )
    client = _make_client(config_path, state_paths, fetch_prices=_fetch_failed)
    response = client.get("/")
    assert response.status_code == 200
    assert "STALE" in response.text


@pytest.mark.parametrize("broken", ["missing", "invalid-yaml"])
def test_broken_config_renders_error_page(tmp_path, state_paths, broken):
    if broken == "missing":
        config_path = tmp_path / "does-not-exist.yaml"
    else:
        config_path = tmp_path / "portfolio.yaml"
        config_path.write_text("portfolio: {targets: [unclosed\n", encoding="utf-8")
    client = _make_client(config_path, state_paths)
    response = client.get("/")
    assert response.status_code == 500
    assert response.text  # error page rendered, not an empty body


def test_serve_reports_port_in_use(tmp_path, capsys):
    # The trial bind happens before web.app is imported, so this passes even
    # when the sibling-lane web package is absent.
    config_path = tmp_path / "portfolio.yaml"
    config_path.write_text(yaml.safe_dump(CONFIG_RAW), encoding="utf-8")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker:
        blocker.bind(("127.0.0.1", 0))
        port = blocker.getsockname()[1]
        exit_code = cli.main(
            [
                "serve",
                "--config",
                str(config_path),
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
            ]
        )
    assert exit_code == 1
    captured = capsys.readouterr()
    assert (
        f"error: cannot serve on 127.0.0.1:{port} — address already in use"
        in captured.err
    )