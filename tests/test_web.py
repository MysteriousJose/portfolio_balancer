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
    # Signed drift: VTI -20.0, VXUS +20.0 (dashboard renders "%+.1f").
    assert "-20.0" in body
    assert "+20.0" in body
    assert "VTI" in body
    assert "VXUS" in body
    # Fresh prices (stubbed fetch succeeds): no STALE badge.
    assert "STALE" not in body


def test_cash_is_excluded_from_dashboard_weights_and_totals(tmp_path, state_paths):
    # Issues #45/#46: parked cash must not dilute the displayed weights or
    # inflate the total, and an on-target portfolio plus cash must not
    # produce a micro-buy recommendation on the Plan page. (Before the fix,
    # $750 cash over $1,000 invested made the dashboard show a $1,750.00
    # total, 40.0%/17.1% weights, a breach, and a tiny VTI rebalance buy.)
    config_path = tmp_path / "portfolio.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "portfolio": {
                    "targets": {"VTI": 70, "VXUS": 30},
                    "drift_threshold_points": 3,
                    "percent_of_income": 25,
                    "income": 400,
                    # $700 / $300 invested: exactly 70/30, zero drift.
                    "positions": {"VTI": 7, "VXUS": 6},
                    "cash": 750,
                }
            }
        ),
        encoding="utf-8",
    )
    client = _make_client(config_path, state_paths)

    body = client.get("/").text
    # Invested total excludes cash; cash shows as its own dollar figure.
    assert "1,000.00" in body
    assert "750.00" in body
    # Weights over invested value only: 70.0% / 30.0%, zero drift, no breach.
    assert "70.0" in body
    assert "30.0" in body
    assert "+0.0" in body
    assert "BREACH" not in body

    plan_body = client.get("/plan").text
    # The $100 paycheck (25% of $400) splits pro-rata 70/30 — no rebalance
    # buys, so no "goes to" guidance line at all.
    assert "goes to" not in plan_body
    assert "Remaining $100.00: invest pro-rata" in plan_body
    assert "VTI $70.00" in plan_body
    assert "VXUS $30.00" in plan_body


def test_request_refreshes_price_cache(client, state_paths):
    # The contract's one permitted write: a page request refreshes the price
    # cache with fresh quotes, stamped with the injected clock.
    import json

    client.get("/")
    cache = json.loads(state_paths["cache_path"].read_text())
    assert set(cache) == {"VTI", "VXUS"}
    assert cache["VTI"]["price"] == 100.0
    assert cache["VTI"]["as_of"] == NOW.isoformat(timespec="seconds")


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
    # Guidance routes every dollar to the underweight (the VTI shortfall).
    assert "goes to VTI" in response.text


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


@pytest.mark.parametrize("income", ["abc", "-5", "0"])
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
    # The fixture has no alert-state file: a benign info note, not the error
    # banner (issue #42).
    assert "Could not load alert state" not in body
    assert "pb alert state-create" in body


def test_history_empty_then_renders_appended_entry(client, state_paths):
    response = client.get("/history")
    assert response.status_code == 200
    assert "No history yet" in response.text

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
def test_broken_config_response(tmp_path, state_paths, broken):
    if broken == "missing":
        config_path = tmp_path / "does-not-exist.yaml"
    else:
        config_path = tmp_path / "portfolio.yaml"
        config_path.write_text("portfolio: {targets: [unclosed\n", encoding="utf-8")
    client = _make_client(config_path, state_paths)
    # follow_redirects=False: the missing-config case is a redirect we inspect.
    response = client.get("/", follow_redirects=False)
    if broken == "missing":
        # v4 (M14): a missing config is the first-run case, not an error —
        # the dashboard redirects to the setup page instead.
        assert response.status_code == 307
        assert response.headers["location"] == "/setup"
        return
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


@pytest.mark.parametrize("port", ["0", "-1", "99999"])
def test_serve_rejects_out_of_range_port(tmp_path, capsys, port):
    # Issue #39: out-of-range ports used to raise an uncaught OverflowError
    # from bind(); they must be rejected cleanly with exit 1 instead.
    config_path = tmp_path / "portfolio.yaml"
    config_path.write_text(yaml.safe_dump(CONFIG_RAW), encoding="utf-8")

    exit_code = cli.main(
        [
            "serve",
            "--config",
            str(config_path),
            "--host",
            "127.0.0.1",
            "--port",
            port,
        ]
    )

    assert exit_code == 1
    captured = capsys.readouterr()
    assert f"error: --port must be between 1 and 65535, got {port}" in captured.err


# ---------------------------------------------------------------------------
# Contract edge paths (appended; existing tests above are unchanged).
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("income", ["nan", "inf"])
def test_paycheck_post_non_finite_income_rejected(client, income):
    # float("nan")/float("inf") parse successfully and `nan <= 0` is False,
    # so the route's math.isfinite guard must treat them exactly like the
    # invalid case: 200 with the pinned form error, no plan.
    response = client.post("/plan/paycheck", data={"income": income})
    assert response.status_code == 200
    assert "Enter a positive income amount" in response.text


# Second config fixture: fixed-contribution model (percent_of_income null).
FIXED_CONTRIBUTION_RAW = {
    "portfolio": {
        "targets": {"VTI": 70, "VXUS": 30},
        "drift_threshold_points": 3,
        "contribution": 50,
        "positions": {"VTI": 10, "VXUS": 20},
        "cash": 0,
    }
}


def _persisted_snapshot(config_path, state_paths):
    """Bytes of config, alert state, and history (the price cache is
    excluded on purpose: the per-request flow refreshes it on every
    request; "nothing persisted" means the paycheck result itself never
    lands in config, history, or alert state)."""
    result = {"config": config_path.read_bytes() if config_path.exists() else None}
    for name in ("alert_state_path", "history_path"):
        path = state_paths[name]
        result[name] = path.read_bytes() if path.exists() else None
    return result


def test_paycheck_fixed_contribution_note_and_override_ignored(tmp_path, state_paths):
    config_path = tmp_path / "fixed.yaml"
    config_path.write_text(
        yaml.safe_dump(FIXED_CONTRIBUTION_RAW), encoding="utf-8"
    )
    client = _make_client(config_path, state_paths)

    response = client.get("/paycheck")
    assert response.status_code == 200
    assert (
        "income override does not apply to fixed-contribution configs"
        in response.text
    )

    # Cross-check the expected amount: with percent_of_income null the
    # fixed amount wins and the income override is ignored.
    expected_amount, _description = resolve_contribution(
        income_override=5000.0,
        fixed_amount=50.0,
        percent_of_income=None,
        default_income=None,
        source_label="paycheck income",
    )
    assert expected_amount == 50.0

    before = _persisted_snapshot(config_path, state_paths)
    response = client.post("/plan/paycheck", data={"income": "5000"})
    assert response.status_code == 200
    # Fixed $50.00 wins; the 25%-of-$5,000 amount ($1,250.00) must not appear.
    assert "$50.00" in response.text
    assert "1,250.00" not in response.text
    # Nothing persisted on a fixed-contribution paycheck POST either.
    assert _persisted_snapshot(config_path, state_paths) == before


def test_alerts_shows_banner_when_state_file_is_corrupt(client, state_paths):
    state_paths["alert_state_path"].write_text("{not valid json", encoding="utf-8")
    response = client.get("/alerts")
    assert response.status_code == 200
    body = response.text
    assert "Could not load alert state" in body
    # Rows still render with the empty (error) state: never alerted.
    assert "ALERT (never alerted)" in body


def test_alerts_missing_state_file_shows_info_note_not_error(client, state_paths):
    # Issue #42: a never-created state file (FileNotFoundError under the
    # AlertStateError) must render the benign note, not the error banner.
    assert not state_paths["alert_state_path"].exists()

    response = client.get("/alerts")

    assert response.status_code == 200
    body = response.text
    assert "No alert state yet" in body
    assert "pb alert state-create" in body
    assert "Could not load alert state" not in body
    # Rows still render with the empty state: never alerted.
    assert "ALERT (never alerted)" in response.text


def test_history_renders_twenty_rows_newest_first(client, state_paths, monkeypatch):
    from datetime import timedelta

    from portfolio_balancer import history as history_module

    # append_history stamps every entry with the real clock (utc_now_iso),
    # so patch that module-level seam to give the 25 entries distinct,
    # ordered timestamps.
    base = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
    stamps = iter(
        (base + timedelta(minutes=i)).isoformat(timespec="seconds")
        for i in range(25)
    )
    monkeypatch.setattr(history_module, "utc_now_iso", lambda: next(stamps))
    for _ in range(25):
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
    # Exactly 20 rows: the header row plus 20 data rows.
    assert body.count("<tr") == 21
    # Newest first: the newest timestamp is present; the five oldest
    # (dropped by the 20-entry cap) are absent.
    assert (base + timedelta(minutes=24)).isoformat(timespec="seconds") in body
    for dropped in range(5):
        dropped_ts = (base + timedelta(minutes=dropped)).isoformat(
            timespec="seconds"
        )
        assert dropped_ts not in body


def test_dashboard_shows_breach_banner_and_worst_asset(client):
    response = client.get("/")
    assert response.status_code == 200
    body = response.text
    # Fixture portfolio: both assets breach at 20.0 pts (threshold 3).
    assert "BREACH" in body
    # Both assets tie at 20.0 absolute drift; max() keeps the first at a
    # tie, i.e. VTI (targets order).
    assert "Worst deviation: VTI at 20.0 pts" in body


def test_dashboard_no_breach_when_weights_match_targets(tmp_path, state_paths):
    # Positions chosen so effective weights equal targets (70/30):
    # VTI 7 @ $100 = $700, VXUS 6 @ $50 = $300; drift 0.0 pts.
    config_path = tmp_path / "on-target.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "portfolio": {
                    "targets": {"VTI": 70, "VXUS": 30},
                    "drift_threshold_points": 3,
                    "percent_of_income": 25,
                    "income": 400,
                    "positions": {"VTI": 7, "VXUS": 6},
                    "cash": 0,
                }
            }
        ),
        encoding="utf-8",
    )
    client = _make_client(config_path, state_paths)
    response = client.get("/")
    assert response.status_code == 200
    assert "BREACH" not in response.text


@pytest.mark.parametrize(
    ("broken", "expected_message"),
    [
        ("missing", "Config file not found"),
        ("invalid-yaml", "is not valid YAML"),
    ],
)
def test_config_error_page_shows_message(
    tmp_path, state_paths, broken, expected_message
):
    if broken == "missing":
        config_path = tmp_path / "does-not-exist.yaml"
    else:
        config_path = tmp_path / "portfolio.yaml"
        config_path.write_text("portfolio: {targets: [unclosed\n", encoding="utf-8")
    client = _make_client(config_path, state_paths)
    # follow_redirects=False: the missing-config case is a redirect we inspect.
    response = client.get("/", follow_redirects=False)
    if broken == "missing":
        # v4 (M14): missing config goes to first-run setup, not the error page.
        assert response.status_code == 307
        assert response.headers["location"] == "/setup"
        return
    assert response.status_code == 500
    assert expected_message in response.text


def test_stale_badge_shows_formatted_oldest_as_of(config_path, state_paths):
    from portfolio_balancer.state import format_as_of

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
    body = response.text
    # The badge carries the formatted oldest as_of, not just the word.
    assert "STALE" in body
    assert format_as_of(old_as_of) in body
    assert f"oldest cached price from {format_as_of(old_as_of)}" in body


def test_alerts_shows_priority_if_sent(client):
    from portfolio_balancer.alerting import priority_for

    # Fixture: both assets breach at 20.0 pts, threshold 3 → 20 >= 3*3 → 5.
    expected = priority_for(20.0, 3)
    assert expected == 5
    response = client.get("/alerts")
    assert response.status_code == 200
    assert f"Priority if sent: {expected}" in response.text


# Issue #36: the two error paths _load_page can hit that no existing test
# covered — PriceUnavailableError as a 500 page, CacheError as a non-fatal
# stderr warning.


def test_dashboard_price_unavailable_renders_500_error_page(
    config_path, state_paths
):
    # Every fetch fails and the cache is empty: neither ticker resolves, so
    # state.resolve_prices raises PriceUnavailableError and the dashboard
    # must render error.html at 500 with its exact message.
    client = _make_client(config_path, state_paths, fetch_prices=_fetch_failed)
    response = client.get("/")
    assert response.status_code == 500
    expected = (
        "No price available for: VTI, VXUS — "
        "price fetch failed and no cached price exists. "
        "Check the ticker symbol(s) or try again when the data source is "
        "reachable."
    )
    assert expected in response.text


def test_dashboard_cache_write_failure_warns_and_renders(
    config_path, state_paths, tmp_path, capsys
):
    # Point the cache path at a DIRECTORY so update_cache's write_text
    # raises OSError -> CacheError. The route must warn on stderr with the
    # exact state.py message and still render the dashboard (200): the
    # fresh fetch succeeded, so the page does not need the cache file.
    cache_dir = tmp_path / "cache-is-a-directory"
    cache_dir.mkdir()
    state_paths["cache_path"] = cache_dir
    client = _make_client(config_path, state_paths)
    response = client.get("/")
    assert response.status_code == 200
    assert "VTI" in response.text  # the real dashboard, not an error page
    captured = capsys.readouterr()
    # The full message ends with the platform-specific OSError detail, so
    # assert the deterministic prefix state.py produces.
    assert (
        f"warning: Cannot write price cache {cache_dir}"
        in captured.err
    )


# Issue #37: closing the remaining web-coverage gaps — the healthy
# alert-state path, the history edge fields, and the serve CLI defaults.


def test_alerts_healthy_state_shows_suppression_reason(client, state_paths):
    # A VALID alert-state file (the record shape load_alert_state expects:
    # {ticker: {drift_points, alerted_at}}). VTI was alerted at the very
    # drift it has now (20.0 pts) one day ago, so should_alert suppresses
    # it: drift growth 0.0 < 1.0 pt and well inside the 14-day window.
    import json
    from datetime import timedelta

    alerted_at = (NOW - timedelta(days=1)).isoformat()
    state_paths["alert_state_path"].write_text(
        json.dumps({"VTI": {"drift_points": 20.0, "alerted_at": alerted_at}}),
        encoding="utf-8",
    )
    response = client.get("/alerts")
    assert response.status_code == 200
    body = response.text
    # The error banner must stay away for a valid state file.
    assert "Could not load alert state" not in body
    # cli._dry_run_reason's suppression line; Jinja escapes '<' as &lt;.
    assert "suppress (last alert 1 days ago, drift change 0.00 pts" in body
    assert "&lt; 1.0)" in body
    # The record's timestamp renders in the Last alerted column.
    assert alerted_at in body
    # VXUS has no record: it still fires as never-alerted.
    assert "ALERT (never alerted)" in body


def test_history_renders_error_column_and_missing_timestamp_fallback(
    client, state_paths
):
    # Issue #37: rows surface an entry's 'error' detail, and an entry with
    # no 'timestamp' key falls back to '?' (routes.py: entry.get("timestamp",
    # "?") and the same fallback inside cli._format_history_entry).
    import json

    append_history(
        {
            "weights_percent": {"VTI": 50.0, "VXUS": 50.0},
            "drift_points": {"VTI": -20.0, "VXUS": 20.0},
            "cash_percent": 0.0,
            "breach": True,
            "error": "boom",
        },
        state_paths["history_path"],
    )
    # append_history always stamps a timestamp, so the '?' case has to be
    # added directly to the file: an entry with no 'timestamp' key at all.
    entries = json.loads(state_paths["history_path"].read_text())
    entries.append(
        {
            "weights_percent": {"VTI": 50.0, "VXUS": 50.0},
            "drift_points": {"VTI": -20.0, "VXUS": 20.0},
            "cash_percent": 0.0,
            "breach": False,
        }
    )
    state_paths["history_path"].write_text(json.dumps(entries), encoding="utf-8")

    response = client.get("/history")
    assert response.status_code == 200
    body = response.text
    # The error column renders the entry's error detail.
    assert "boom" in body
    # The missing-timestamp entry's row shows the '?' fallback.
    assert "<td>?</td>" in body
    # Its formatted line also starts with the fallback timestamp.
    assert "?  VTI 50.0% (-20.0)" in body


def test_serve_defaults_to_localhost_8377(tmp_path, monkeypatch):
    # Issue #37: pin the serve subcommand's argparse defaults — host
    # 127.0.0.1, port 8377 — without binding or starting a server: the
    # trial bind and uvicorn.run are both stubbed, so nothing listens.
    import uvicorn

    from portfolio_balancer.web import app as web_app

    config_path = tmp_path / "portfolio.yaml"
    config_path.write_text(yaml.safe_dump(CONFIG_RAW), encoding="utf-8")

    bound_addresses = []

    class _TrialSocket:
        """Records the trial bind's address; never binds for real."""

        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return False

        def bind(self, address):
            bound_addresses.append(address)

    monkeypatch.setattr(socket, "socket", _TrialSocket)

    uvicorn_calls = []
    create_app_calls = []
    sentinel_app = object()

    def _fake_run(app, host, port, log_level):
        uvicorn_calls.append((app, host, port, log_level))

    def _fake_create_app(config_path_arg, **kwargs):
        create_app_calls.append(config_path_arg)
        return sentinel_app

    monkeypatch.setattr(uvicorn, "run", _fake_run)
    monkeypatch.setattr(web_app, "create_app", _fake_create_app)

    exit_code = cli.main(["serve", "--config", str(config_path)])

    assert exit_code == 0
    # argparse defaults per v3WEB_CONTRACT.md: --host 127.0.0.1, --port 8377.
    assert bound_addresses == [("127.0.0.1", 8377)]
    assert create_app_calls == [config_path]
    # uvicorn.run receives the built app plus the defaulted host/port.
    assert uvicorn_calls == [(sentinel_app, "127.0.0.1", 8377, "info")]


def test_serve_help_pins_defaults_and_no_auth_warning(monkeypatch, capsys):
    # Issue #37: the serve help must state the defaults (127.0.0.1 / 8377)
    # and the no-auth / localhost-only security model.
    # argparse wraps help at the terminal width; COLUMNS keeps the pinned
    # phrases on single lines so substring assertions are reliable.
    monkeypatch.setenv("COLUMNS", "400")
    with pytest.raises(SystemExit) as excinfo:
        cli.main(["serve", "--help"])
    assert excinfo.value.code == 0
    help_text = capsys.readouterr().out
    assert "default: 127.0.0.1" in help_text
    assert "default: 8377" in help_text
    # The no-auth warning: subcommand description ...
    assert "NO authentication" in help_text
    assert "localhost only is the security model" in help_text
    # ... and the --host option's own help text.
    assert "no authentication" in help_text
    assert "localhost-only binding is the security model" in help_text


# --- Direct contribution, paycheck recording, and buy-from-cash ----------
#
# These three forms go beyond v3WEB_CONTRACT.md's read-only paycheck page:
# the contribution planner and the buy preview write nothing, while "Record
# paycheck" and "Confirm and record" are the only routes that edit
# portfolio.yaml (income/cash lines and a position line respectively).


def _config_text(config_path):
    return config_path.read_text(encoding="utf-8")


def test_paycheck_page_offers_all_three_forms(client):
    body = client.get("/paycheck").text
    assert 'action="/plan/paycheck"' in body
    assert 'action="/plan/contribution"' in body
    assert 'action="/paycheck/record"' in body
    assert 'name="amount"' in body
    assert 'name="income"' in body
    # The write route is labelled as such.
    assert "Writes to portfolio.yaml" in body


def test_contribution_post_deploys_exactly_the_entered_amount(client, config_path):
    # 25% of $5,000 would be $1,250; the direct form must ignore that model.
    before = _config_text(config_path)
    response = client.post("/plan/contribution", data={"amount": "300"})
    assert response.status_code == 200
    assert "300.00" in response.text
    assert "1,250.00" not in response.text
    assert "direct contribution of $300.00" in response.text
    assert _config_text(config_path) == before  # planning writes nothing


@pytest.mark.parametrize("amount", ["abc", "-5", "0", "nan"])
def test_contribution_post_rejects_bad_amount(client, config_path, amount):
    before = _config_text(config_path)
    response = client.post("/plan/contribution", data={"amount": amount})
    assert response.status_code == 200
    assert "Enter a positive contribution amount" in response.text
    assert _config_text(config_path) == before


def test_record_paycheck_writes_income_and_cash(client, config_path):
    response = client.post("/paycheck/record", data={"income": "5000"})
    assert response.status_code == 200
    body = response.text
    assert "Recorded in the config" in body
    assert "income set to $5,000.00" in body
    # The fixture's cash line starts at 0, so the paycheck lands there.
    assert "cash $0.00 → $5,000.00" in body
    # And the plan for 25% of the new income is shown.
    assert "1,250.00" in body

    from portfolio_balancer.config import load_config

    config = load_config(config_path)
    assert config.contribution.income == 5000.0
    assert config.cash == 5000.0


def test_record_paycheck_invalid_amount_writes_nothing(client, config_path):
    before = _config_text(config_path)
    response = client.post("/paycheck/record", data={"income": "-1"})
    assert response.status_code == 200
    assert "Enter a positive income amount" in response.text
    assert _config_text(config_path) == before


def test_record_paycheck_warns_when_config_has_no_cash_line(
    tmp_path, state_paths
):
    # A fixed-contribution config has no income: line either; both missing
    # lines are warnings, not a failed request.
    config_path = tmp_path / "portfolio.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "portfolio": {
                    "targets": {"VTI": 70, "VXUS": 30},
                    "drift_threshold_points": 3,
                    "contribution": 500,
                    "positions": {"VTI": 10, "VXUS": 20},
                }
            }
        ),
        encoding="utf-8",
    )
    client = _make_client(config_path, state_paths)
    response = client.post("/paycheck/record", data={"income": "100"})
    assert response.status_code == 200
    assert "income not updated" in response.text
    # Autoescaping turns the quotes in the message into entities.
    assert "no &#39;cash:&#39; line in the config" in response.text


def test_plan_page_offers_buy_form_with_target_tickers(client):
    body = client.get("/plan").text
    assert 'action="/plan/buy"' in body
    assert 'name="ticker"' in body
    assert 'value="VTI"' in body
    assert 'value="VXUS"' in body
    assert 'action="/plan/buy/confirm"' not in body  # only after a preview


def test_buy_preview_shares_and_cash_without_writing(client, config_path):
    before = _config_text(config_path)
    response = client.post("/plan/buy", data={"ticker": "VTI", "amount": "100"})
    assert response.status_code == 200
    body = response.text
    # VTI is $100/share in the fixture: $100 buys exactly 1.000 shares.
    assert "1.000" in body
    assert "$100.00/share" in body
    assert 'action="/plan/buy/confirm"' in body
    assert _config_text(config_path) == before  # preview writes nothing


@pytest.mark.parametrize(
    "form",
    [{"ticker": "NOPE", "amount": "100"}, {"ticker": "VTI", "amount": "0"}],
)
def test_buy_preview_rejects_bad_input(client, config_path, form):
    before = _config_text(config_path)
    response = client.post("/plan/buy", data=form)
    assert response.status_code == 200
    assert "form-error" in response.text
    assert _config_text(config_path) == before


def test_buy_confirm_records_shares_and_deducts_cash(tmp_path, state_paths):
    config_path = tmp_path / "portfolio.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "portfolio": {
                    "targets": {"VTI": 70, "VXUS": 30},
                    "drift_threshold_points": 3,
                    "contribution": 500,
                    "positions": {"VTI": 10, "VXUS": 20},
                    "cash": 500,
                }
            }
        ),
        encoding="utf-8",
    )
    client = _make_client(config_path, state_paths)

    response = client.post(
        "/plan/buy/confirm", data={"ticker": "VTI", "amount": "200"}
    )
    assert response.status_code == 200
    assert "Recorded $200.00 of VTI at $100.00/share" in response.text
    assert "+2.000 shares (new total: 12.000)" in response.text
    assert "cash $500.00 → $300.00" in response.text

    from portfolio_balancer.config import load_config

    config = load_config(config_path)
    assert config.positions["VTI"] == 12.0
    assert config.cash == 300.0


def test_buy_confirm_rejects_over_spend_and_writes_nothing(
    tmp_path, state_paths
):
    config_path = tmp_path / "portfolio.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "portfolio": {
                    "targets": {"VTI": 70, "VXUS": 30},
                    "drift_threshold_points": 3,
                    "contribution": 500,
                    "positions": {"VTI": 10, "VXUS": 20},
                    "cash": 50,
                }
            }
        ),
        encoding="utf-8",
    )
    client = _make_client(config_path, state_paths)
    before = _config_text(config_path)

    response = client.post(
        "/plan/buy/confirm", data={"ticker": "VTI", "amount": "200"}
    )
    assert response.status_code == 200
    # record_purchase refuses a negative cash balance; the message surfaces.
    assert "update the cash line" in response.text
    assert _config_text(config_path) == before
