"""Liveness probe tests: /healthz must answer 200 without touching anything.

The probe exists for `pb gui --self-test` (v4, M13): CI verifies the server
boots headlessly, so /healthz must not load the config, fetch prices, or do
any file I/O — it answers even with a missing or invalid config.
"""

from fastapi.testclient import TestClient


def _make_client(config_path):
    from portfolio_balancer.web.app import create_app

    return TestClient(create_app(config_path))


def test_healthz_returns_ok_with_valid_config(tmp_path):
    config = tmp_path / "portfolio.yaml"
    config.write_text(
        "portfolio:\n"
        "  targets: {VTI: 70, VXUS: 30}\n"
        "  drift_threshold_points: 3\n"
        "  percent_of_income: 25\n"
        "  income: 400\n"
        "  positions: {VTI: 10, VXUS: 20}\n"
        "  cash: 0\n",
        encoding="utf-8",
    )
    response = _make_client(config).get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_healthz_answers_without_any_config(tmp_path):
    # A config path that does not exist: the probe must still be 200,
    # because it performs no I/O at all.
    response = _make_client(tmp_path / "missing.yaml").get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
