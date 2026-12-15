"""First-run setup flow tests (v4, M14).

The setup page appears only when portfolio.yaml is missing, writes a
CLI-clean config through config.py's own validator, verifies the write by
reading it back, and reloads into the dashboard. Prices are stubbed and
every state file lives under tmp_path, mirroring test_web.py's conventions
(status codes + key substrings, never whole-HTML snapshots).
"""

from datetime import datetime, timezone
from html import unescape

import pytest
from fastapi.testclient import TestClient

from portfolio_balancer import cli
from portfolio_balancer.config import Contribution, ConfigError, load_config

NOW = datetime(2026, 12, 5, 18, 0, tzinfo=timezone.utc)
PRICES = {"VTI": 100.0, "VXUS": 50.0}
VALID_YAML = (
    "portfolio:\n"
    "  targets: {VTI: 70, VXUS: 30}\n"
    "  drift_threshold_points: 3\n"
    "  percent_of_income: 25\n"
    "  income: 400\n"
    "  positions: {VTI: 10, VXUS: 20}\n"
    "  cash: 0\n"
)


def _fetch_fresh(tickers):
    return {t: PRICES[t] for t in tickers if t in PRICES}, {}


def _make_client(config_path, tmp_path):
    from portfolio_balancer.web.app import create_app

    return TestClient(
        create_app(
            config_path,
            now=lambda: NOW,
            fetch_prices=_fetch_fresh,
            cache_path=tmp_path / "prices.json",
            alert_state_path=tmp_path / "alert_state.json",
            history_path=tmp_path / "history.json",
        )
    )


def _setup_fields():
    return {
        "assets": "VTI 70\nVXUS 30",
        "threshold": "3",
        "percent_of_income": "25",
        "income": "400",
    }


# --- routing ---------------------------------------------------------------


def test_dashboard_redirects_to_setup_when_config_missing(tmp_path):
    client = _make_client(tmp_path / "portfolio.yaml", tmp_path)
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 307
    assert response.headers["location"] == "/setup"


def test_setup_page_renders_form_without_config(tmp_path):
    client = _make_client(tmp_path / "portfolio.yaml", tmp_path)
    response = client.get("/setup")
    assert response.status_code == 200
    body = response.text
    for name in ("assets", "threshold", "contribution_amount", "percent_of_income", "income"):
        assert f'name="{name}"' in body


def test_setup_redirects_home_when_config_exists(tmp_path):
    config = tmp_path / "portfolio.yaml"
    config.write_text(VALID_YAML, encoding="utf-8")
    client = _make_client(config, tmp_path)
    response = client.get("/setup", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/"


# --- successful writes -----------------------------------------------------


def test_setup_post_percent_model_writes_cli_clean_config(tmp_path):
    config_path = tmp_path / "portfolio.yaml"
    client = _make_client(config_path, tmp_path)
    response = client.post("/setup", data=_setup_fields(), follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/"

    # The written file is exactly what the form described, per config.py.
    config = load_config(config_path)
    assert config.targets == {"VTI": 70.0, "VXUS": 30.0}
    assert config.drift_threshold_points == 3.0
    assert config.contribution == Contribution(percent_of_income=25.0, income=400.0)
    assert config.positions == {}
    assert config.cash == 0.0

    # No temp debris beside the config.
    assert [p.name for p in tmp_path.iterdir()] == ["portfolio.yaml"]


def test_setup_post_fixed_contribution_model(tmp_path):
    config_path = tmp_path / "portfolio.yaml"
    client = _make_client(config_path, tmp_path)
    fields = {"assets": "VTI 100", "contribution_amount": "500"}
    response = client.post("/setup", data=fields, follow_redirects=False)
    assert response.status_code == 303
    config = load_config(config_path)
    assert config.contribution == Contribution(amount=500.0)
    assert config.drift_threshold_points == 3.0  # config.py default when absent


def test_setup_success_reloads_into_dashboard(tmp_path):
    config_path = tmp_path / "portfolio.yaml"
    client = _make_client(config_path, tmp_path)
    client.post("/setup", data=_setup_fields())
    response = client.get("/")
    assert response.status_code == 200


def test_written_config_is_accepted_by_pb_check(tmp_path, monkeypatch):
    # The milestone promise: `pb check` works on the written file. Prices are
    # stubbed and the history append is a no-op so no network or real state
    # is touched; the breach exit code is fine — only a config rejection (1)
    # would fail this test.
    config_path = tmp_path / "portfolio.yaml"
    client = _make_client(config_path, tmp_path)
    client.post("/setup", data=_setup_fields())

    monkeypatch.setattr(cli, "_print_price_table", lambda tickers: dict(PRICES))
    monkeypatch.setattr(cli, "_append_history_entry", lambda *args, **kwargs: None)
    assert cli.main(["check", "--config", str(config_path)]) in (
        0,
        cli.BREACH_EXIT_CODE,
    )


# --- rejected submissions --------------------------------------------------


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        (
            {"assets": "VTI 70\nVXUS 20", "contribution_amount": "100"},
            "sum to 90%",
        ),  # config.py weight-sum rule, quoted verbatim
        ({"assets": "VTI seventy", "contribution_amount": "100"}, "not a number"),
        ({"assets": "VTI 70 extra", "contribution_amount": "100"}, "TICKER WEIGHT"),
        ({"assets": "VTI 70\nVTI 30", "contribution_amount": "100"}, "Duplicate asset"),
        ({"assets": "", "contribution_amount": "100"}, "at least one asset"),
        (
            {"assets": "VTI 100", "contribution_amount": "100", "percent_of_income": "25", "income": "400"},
            "mutually exclusive",
        ),
        ({"assets": "VTI 100", "percent_of_income": "25"}, "requires an 'income'"),
        ({"assets": "VTI 100", "income": "400"}, "only valid together"),
        ({"assets": "VTI 100"}, "set a contribution default"),
    ],
)
def test_setup_post_rejects_and_keeps_inputs(tmp_path, fields, expected):
    config_path = tmp_path / "portfolio.yaml"
    client = _make_client(config_path, tmp_path)
    response = client.post("/setup", data=fields)
    assert response.status_code == 200  # re-rendered form, not a 500
    # unescape: Jinja turns the apostrophes in config.py's messages into entities.
    assert expected in unescape(response.text)
    # The rejected submission wrote nothing: no config, no temp debris
    # (hidden .tmp files included — glob("*.tmp") would miss them).
    assert not config_path.exists()
    assert list(tmp_path.iterdir()) == []


def test_setup_error_keeps_submitted_assets_in_form(tmp_path):
    config_path = tmp_path / "portfolio.yaml"
    client = _make_client(config_path, tmp_path)
    fields = {"assets": "VTI 70\nVXUS 20", "contribution_amount": "100"}
    response = client.post("/setup", data=fields)
    # Values survive the round trip so the user edits, not retypes.
    assert "VTI 70" in response.text
    assert "VXUS 20" in response.text


def test_setup_post_ignored_when_config_appeared_mid_flight(tmp_path):
    # Race guard: if a config exists (e.g. created by the CLI in another
    # window), the setup POST redirects home instead of overwriting it.
    config_path = tmp_path / "portfolio.yaml"
    client = _make_client(config_path, tmp_path)
    config_path.write_text(VALID_YAML, encoding="utf-8")
    response = client.post("/setup", data=_setup_fields(), follow_redirects=False)
    assert response.status_code == 303
    # The existing config is untouched.
    assert load_config(config_path).targets == {"VTI": 70.0, "VXUS": 30.0}
    assert load_config(config_path).positions == {"VTI": 10.0, "VXUS": 20.0}


# --- rejected writes never survive (v4PLAN.md: "never leave a user with a
# config the CLI then rejects") ---------------------------------------------


def test_rejected_readback_removes_the_written_file(tmp_path, monkeypatch):
    # Simulate: temp validation passes, the replace lands, but the read-back
    # fails. The written file must be removed, not left behind.
    from portfolio_balancer.web import routes as web_routes

    config_path = tmp_path / "portfolio.yaml"
    client = _make_client(config_path, tmp_path)
    real_load = web_routes.load_config
    calls = {"n": 0}

    def flaky_load(path):
        calls["n"] += 1
        if calls["n"] == 1:
            return real_load(path)  # temp validation passes
        raise ConfigError("simulated read-back failure")

    monkeypatch.setattr(web_routes, "load_config", flaky_load)
    response = client.post("/setup", data=_setup_fields())
    assert response.status_code == 200
    assert "simulated read-back failure" in unescape(response.text)
    assert not config_path.exists()


def test_roundtrip_mismatch_removes_the_written_file(tmp_path, monkeypatch):
    from portfolio_balancer.web import routes as web_routes

    config_path = tmp_path / "portfolio.yaml"
    client = _make_client(config_path, tmp_path)
    monkeypatch.setattr(web_routes, "_config_diff", lambda a, b: "simulated mismatch")
    response = client.post("/setup", data=_setup_fields())
    assert response.status_code == 200
    assert "round-trip verification" in unescape(response.text)
    assert not config_path.exists()
