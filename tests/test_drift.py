"""Tests for portfolio_balancer.drift — pure drift math.

All values are hand-computed. Prices are chosen so every total is a round
number, keeping the expected weights exact.
"""

import pytest

from portfolio_balancer.drift import compute_drift, compute_drift_from_values

TARGETS_70_30 = {"VTI": 70.0, "VXUS": 30.0}


def _weights(report):
    return {asset.ticker: asset.weight_percent for asset in report.assets}


def test_on_target_portfolio_has_zero_drift():
    # 68 sh * $100 + 32 sh * $100 = $6,800 + $3,200 = $10,000 total.
    report = compute_drift(
        TARGETS_70_30,
        {"VTI": 68, "VXUS": 32},
        {"VTI": 100.0, "VXUS": 100.0},
        cash=0.0,
    )
    assert report.total_value == pytest.approx(10_000.0)
    assert _weights(report) == pytest.approx({"VTI": 68.0, "VXUS": 32.0})
    by_ticker = {asset.ticker: asset for asset in report.assets}
    assert by_ticker["VTI"].drift_points == pytest.approx(-2.0)
    assert by_ticker["VXUS"].drift_points == pytest.approx(2.0)
    assert by_ticker["VTI"].absolute_drift_points == pytest.approx(2.0)
    assert report.cash == pytest.approx(0.0)


def test_cash_is_excluded_from_weights_and_drift():
    # Issue #45: parked cash must not dilute weights or inflate the total.
    # 60*100 + 30*100 = $9,000 invested; the $1,000 cash sits outside.
    report = compute_drift(
        TARGETS_70_30,
        {"VTI": 60, "VXUS": 30},
        {"VTI": 100.0, "VXUS": 100.0},
        cash=1_000.0,
    )
    assert report.total_value == pytest.approx(9_000.0)
    assert _weights(report) == pytest.approx(
        {"VTI": 66.6667, "VXUS": 33.3333}, abs=1e-3
    )
    assert report.cash == pytest.approx(1_000.0)
    by_ticker = {asset.ticker: asset for asset in report.assets}
    assert by_ticker["VTI"].drift_points == pytest.approx(-3.3333, abs=1e-3)
    assert by_ticker["VXUS"].drift_points == pytest.approx(3.3333, abs=1e-3)

    # On-target holdings stay exactly on target no matter how much cash is
    # parked: identical weights, drift, and total to the cash=0 report.
    with_cash = compute_drift(
        TARGETS_70_30,
        {"VTI": 68, "VXUS": 32},
        {"VTI": 100.0, "VXUS": 100.0},
        cash=50_000.0,
    )
    without_cash = compute_drift(
        TARGETS_70_30,
        {"VTI": 68, "VXUS": 32},
        {"VTI": 100.0, "VXUS": 100.0},
        cash=0.0,
    )
    assert with_cash.assets == without_cash.assets
    assert with_cash.total_value == without_cash.total_value == pytest.approx(
        10_000.0
    )
    assert with_cash.cash == pytest.approx(50_000.0)


def test_empty_portfolio_totals_zero_and_everything_is_underweight():
    report = compute_drift(TARGETS_70_30, {}, {}, cash=0.0)
    assert report.total_value == pytest.approx(0.0)
    assert _weights(report) == pytest.approx({"VTI": 0.0, "VXUS": 0.0})
    assert report.cash == pytest.approx(0.0)
    by_ticker = {asset.ticker: asset for asset in report.assets}
    assert by_ticker["VTI"].drift_points == pytest.approx(-70.0)
    assert by_ticker["VXUS"].drift_points == pytest.approx(-30.0)


def test_all_cash_portfolio():
    # No positions: the invested total is $0 and cash is reported separately
    # (issue #45) — it never counts toward the denominator.
    report = compute_drift(TARGETS_70_30, {}, {}, cash=10_000.0)
    assert report.total_value == pytest.approx(0.0)
    assert _weights(report) == pytest.approx({"VTI": 0.0, "VXUS": 0.0})
    assert report.cash == pytest.approx(10_000.0)
    by_ticker = {asset.ticker: asset for asset in report.assets}
    assert by_ticker["VTI"].drift_points == pytest.approx(-70.0)
    assert by_ticker["VXUS"].drift_points == pytest.approx(-30.0)


def test_zero_price_asset_has_zero_weight_and_full_negative_drift():
    # VTI is worthless: 100 sh * $0 = $0; VXUS 100 sh * $50 = $5,000.
    report = compute_drift(
        TARGETS_70_30,
        {"VTI": 100, "VXUS": 100},
        {"VTI": 0.0, "VXUS": 50.0},
        cash=0.0,
    )
    assert report.total_value == pytest.approx(5_000.0)
    assert _weights(report) == pytest.approx({"VTI": 0.0, "VXUS": 100.0})
    by_ticker = {asset.ticker: asset for asset in report.assets}
    assert by_ticker["VTI"].drift_points == pytest.approx(-70.0)
    assert by_ticker["VXUS"].drift_points == pytest.approx(70.0)


def test_single_asset_at_100_percent():
    report = compute_drift({"VTI": 100.0}, {"VTI": 10}, {"VTI": 50.0}, cash=0.0)
    assert report.total_value == pytest.approx(500.0)
    assert _weights(report) == pytest.approx({"VTI": 100.0})
    assert report.assets[0].drift_points == pytest.approx(0.0)
    assert report.cash == pytest.approx(0.0)


def test_target_without_position_reports_zero_weight():
    # Only VXUS is held; VTI is a target with no position.
    report = compute_drift(
        TARGETS_70_30, {"VXUS": 100}, {"VTI": 100.0, "VXUS": 100.0}, cash=0.0
    )
    assert report.total_value == pytest.approx(10_000.0)
    by_ticker = {asset.ticker: asset for asset in report.assets}
    assert by_ticker["VTI"].weight_percent == pytest.approx(0.0)
    assert by_ticker["VTI"].drift_points == pytest.approx(-70.0)
    # VXUS is the whole portfolio, so it is 100% - 70% = +70 pts over.
    assert by_ticker["VXUS"].drift_points == pytest.approx(70.0)


def test_assets_follow_target_order():
    report = compute_drift(TARGETS_70_30, {}, {}, cash=0.0)
    assert [asset.ticker for asset in report.assets] == ["VTI", "VXUS"]


def test_position_ticker_without_price_is_an_error():
    with pytest.raises(ValueError, match="no price.*VTI"):
        compute_drift(TARGETS_70_30, {"VTI": 5}, {"VXUS": 100.0}, cash=0.0)


def test_position_ticker_not_in_targets_is_an_error():
    with pytest.raises(ValueError, match="SPY"):
        compute_drift(
            TARGETS_70_30,
            {"VTI": 5, "SPY": 1},
            {"VTI": 100.0, "SPY": 10.0},
            cash=0.0,
        )


def test_compute_drift_from_values_matches_positions_path():
    from_values = compute_drift_from_values(
        TARGETS_70_30, {"VTI": 6_800.0, "VXUS": 3_200.0}, cash=0.0
    )
    from_positions = compute_drift(
        TARGETS_70_30, {"VTI": 68, "VXUS": 32}, {"VTI": 100.0, "VXUS": 100.0}
    )
    assert from_values == from_positions


def test_compute_drift_from_values_all_cash():
    report = compute_drift_from_values(TARGETS_70_30, {}, cash=500.0)
    assert report.total_value == pytest.approx(0.0)
    assert report.cash == pytest.approx(500.0)
    by_ticker = {asset.ticker: asset for asset in report.assets}
    assert by_ticker["VTI"].drift_points == pytest.approx(-70.0)