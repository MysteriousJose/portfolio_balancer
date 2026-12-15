"""Tests for portfolio_balancer.rebalance — pure contribution planner.

All dollar figures are hand-computed. Prices of $100 per share keep every
total a round number.
"""

import pytest

from portfolio_balancer.rebalance import (
    DUST_SHARE_THRESHOLD,
    RESTORED_EPSILON_POINTS,
    Allocation,
    _fold_dust_buys,
    make_plan,
    resolve_contribution,
)

TARGETS_70_30 = {"VTI": 70.0, "VXUS": 30.0}
PRICE_100 = {"VTI": 100.0, "VXUS": 100.0}


def _assert_sums_to(total, allocations):
    """The pro-rata rounding invariant: allocations sum to the input amount."""
    dollars = sum(a.dollars for a in allocations)
    assert dollars == pytest.approx(total, abs=0.005)
    assert round(dollars, 2) == round(total, 2)


def _by_ticker(allocations):
    return {a.ticker: a.dollars for a in allocations}


def test_underweight_only_rebalance_restores_targets_exactly():
    # VTI 72 sh = $7,200 (72%, over); VXUS 28 sh = $2,800 (28%, under).
    # Required buy into VXUS: X = (0.30*10000 - 2800) / (1 - 0.30) = 200/0.7.
    plan = make_plan(500.0, TARGETS_70_30, {"VTI": 72, "VXUS": 28}, PRICE_100)
    assert plan.targets_restored is True
    assert plan.deployed == pytest.approx(500.0)

    buys = _by_ticker(plan.rebalance_buys)
    assert set(buys) == {"VXUS"}
    assert buys["VXUS"] == pytest.approx(200.0 / 0.7, abs=0.01)

    # Post-buy check: VXUS = 2800 + X, total = 10000 + X, weight = 30%.
    x = buys["VXUS"]
    assert (2800.0 + x) / (10_000.0 + x) == pytest.approx(0.30, abs=1e-4)
    assert 7200.0 / (10_000.0 + x) == pytest.approx(0.70, abs=1e-4)

    # Remainder = 500 - X goes pro-rata to targets: VTI 70%, VXUS 30%.
    remainder = _by_ticker(plan.remainder)
    assert remainder["VTI"] == pytest.approx((500.0 - x) * 0.70, abs=0.02)
    assert remainder["VXUS"] == pytest.approx((500.0 - x) * 0.30, abs=0.02)
    _assert_sums_to(500.0, plan.rebalance_buys + plan.remainder)

    # After the full contribution the portfolio is back on target.
    for asset in plan.residual_drift:
        assert asset.drift_points == pytest.approx(0.0, abs=0.01)


def test_shortfall_contribution_goes_entirely_to_underweights():
    # Same portfolio; $100 < required $285.71. VXUS is the only underweight,
    # so the whole $100 buys VXUS. Post-contribution: VTI 7200/10100,
    # VXUS 2900/10100.
    plan = make_plan(100.0, TARGETS_70_30, {"VTI": 72, "VXUS": 28}, PRICE_100)
    assert plan.targets_restored is False
    assert _by_ticker(plan.rebalance_buys) == {"VXUS": 100.0}
    assert plan.remainder == ()

    residual = {a.ticker: a.drift_points for a in plan.residual_drift}
    assert residual["VTI"] == pytest.approx(7200.0 / 10_100.0 * 100.0 - 70.0, abs=1e-6)
    assert residual["VXUS"] == pytest.approx(2900.0 / 10_100.0 * 100.0 - 30.0, abs=1e-6)


def test_no_drift_sends_whole_paycheck_pro_rata():
    # 70 sh / 30 sh at $100 => exactly 70/30.
    plan = make_plan(2_000.0, TARGETS_70_30, {"VTI": 70, "VXUS": 30}, PRICE_100)
    assert plan.targets_restored is True
    assert plan.rebalance_buys == ()
    assert _by_ticker(plan.remainder) == {"VTI": 1_400.0, "VXUS": 600.0}
    _assert_sums_to(2_000.0, plan.remainder)
    for asset in plan.residual_drift:
        assert asset.drift_points == pytest.approx(0.0, abs=1e-9)


def test_three_assets_rebalance_splits_across_underweights():
    targets = {"VTI": 50.0, "VXUS": 30.0, "BND": 20.0}
    prices = {"VTI": 100.0, "VXUS": 100.0, "BND": 100.0}
    # 40/30/15 sh => $4,000/$3,000/$1,500; T = $8,500.
    # Underweights: VTI (4,000 vs 4,250 target) and BND (1,500 vs 1,700).
    # S = 0.70, D = 5,500 => X = (0.70*8500 - 5500) / (1 - 0.70) = 1,500.
    # Per-asset: VTI = 0.50*(T+X) - 4000 = 1,000; BND = 0.20*(T+X) - 1500 = 500.
    plan = make_plan(5_000.0, targets, {"VTI": 40, "VXUS": 30, "BND": 15}, prices)
    assert plan.targets_restored is True

    buys = _by_ticker(plan.rebalance_buys)
    assert buys["VTI"] == pytest.approx(1_000.0, abs=0.02)
    assert buys["BND"] == pytest.approx(500.0, abs=0.02)
    assert "VXUS" not in buys  # VXUS is the overweight: never sold, never bought.
    _assert_sums_to(5_000.0, plan.rebalance_buys + plan.remainder)

    # Post-buy weights must equal the targets (T + X = 10,000).
    x = sum(buys.values())
    new_total = 8_500.0 + x
    assert (4000.0 + buys["VTI"]) / new_total == pytest.approx(0.50, abs=1e-4)
    assert 3000.0 / new_total == pytest.approx(0.30, abs=1e-4)
    assert (1500.0 + buys["BND"]) / new_total == pytest.approx(0.20, abs=1e-4)


def test_three_assets_shortfall_allocates_pro_rata_to_shortfalls():
    targets = {"VTI": 50.0, "VXUS": 30.0, "BND": 20.0}
    prices = {"VTI": 100.0, "VXUS": 100.0, "BND": 100.0}
    # Same 40/30/15 portfolio; shortfalls: VTI 250, BND 200 (total 450).
    # $600 < required 1,500 => split pro-rata: VTI 333.33, BND 266.67.
    plan = make_plan(600.0, targets, {"VTI": 40, "VXUS": 30, "BND": 15}, prices)
    assert plan.targets_restored is False
    assert _by_ticker(plan.rebalance_buys) == {"VTI": 333.33, "BND": 266.67}
    assert plan.remainder == ()


def test_pro_rata_rounding_sums_exactly_and_stays_within_a_cent_of_ideal():
    # On-target portfolio (no underweights): every allocation is a pro-rata
    # split of the contribution. Rounding each dollar amount to cents leaves
    # a residue that must be fixed on the largest allocation, so the parts
    # always sum exactly to the input.
    for amount in (10.01, 99.99, 100.03, 33.33, 0.03, 1_234.57):
        plan = make_plan(amount, TARGETS_70_30, {"VTI": 70, "VXUS": 30}, PRICE_100)
        _assert_sums_to(amount, plan.remainder)
        for allocation in plan.remainder:
            ideal = amount * TARGETS_70_30[allocation.ticker] / 100.0
            assert allocation.dollars == pytest.approx(ideal, abs=0.01)


def test_empty_portfolio_deploys_pro_rata_and_lands_on_target():
    # Issue #45: cash no longer participates in the split at all. An empty
    # portfolio deploys the paycheck pro-rata to targets (70/30), and the
    # invested amount lands exactly on target: restored True, zero residual
    # drift. (Previously cash diluted the weights and the plan reported a
    # large residual drift against the invested+cash total.)
    plan = make_plan(2_000.0, TARGETS_70_30, {}, {})
    assert plan.targets_restored is True
    assert _by_ticker(plan.rebalance_buys) == {"VTI": 1_400.0, "VXUS": 600.0}
    assert plan.remainder == ()
    residual = {a.ticker: a.drift_points for a in plan.residual_drift}
    assert residual["VTI"] == pytest.approx(0.0, abs=1e-9)
    assert residual["VXUS"] == pytest.approx(0.0, abs=1e-9)


def test_completely_empty_portfolio_deploys_by_target_weights():
    # No positions: every shortfall is $0, so the shortfall split must fall
    # back to target weights — the whole paycheck is deployed, never
    # "Nothing to deploy." The invested amount lands exactly on target.
    plan = make_plan(2_000.0, TARGETS_70_30, {}, {})
    assert plan.deployed == pytest.approx(2_000.0)
    assert _by_ticker(plan.rebalance_buys) == {"VTI": 1_400.0, "VXUS": 600.0}
    assert plan.remainder == ()
    assert plan.targets_restored is True
    _assert_sums_to(2_000.0, plan.rebalance_buys)


def test_multi_overweight_restore_may_flip_targets_and_reports_not_restored():
    # Regression: with two overweights at inconsistent ratios, buying the
    # single underweight restores the total but not the weights — BND flips
    # below target post-buy. targets_restored must reflect the measured
    # outcome (False here), never a hardcoded True.
    # VTI 0.68 sh = $68 (53.1% vs target 34, over), BND 0.60 sh = $60
    # (46.9% vs 33, over), GSC $0 (under). Required buy into GSC only:
    # X = 0.33*128/0.67 = $63.04. Post-buy total $191.04:
    # VTI 35.6% (+1.6 over), BND 31.4% (flipped under), GSC 33.0%.
    targets = {"VTI": 34.0, "BND": 33.0, "GSC": 33.0}
    prices = {"VTI": 100.0, "BND": 100.0, "GSC": 100.0}
    plan = make_plan(100.0, targets, {"VTI": 0.68, "BND": 0.60}, prices)
    assert plan.targets_restored is False
    assert _by_ticker(plan.rebalance_buys) == {"GSC": 63.04}
    residual = {a.ticker: a.drift_points for a in plan.residual_drift}
    assert residual["VTI"] == pytest.approx(68.0 / 191.04 * 100.0 - 34.0, abs=1e-6)
    assert residual["BND"] == pytest.approx(60.0 / 191.04 * 100.0 - 33.0, abs=1e-6)
    assert residual["BND"] < 0  # was overweight pre-buy, flipped under


def test_zero_contribution_deploys_nothing():
    plan = make_plan(0.0, TARGETS_70_30, {"VTI": 72, "VXUS": 28}, PRICE_100)
    assert plan.deployed == pytest.approx(0.0)
    assert plan.rebalance_buys == ()
    assert plan.remainder == ()
    assert plan.targets_restored is False


def test_missing_price_for_position_is_an_error():
    with pytest.raises(ValueError, match="no price.*VTI"):
        make_plan(500.0, TARGETS_70_30, {"VTI": 10}, {"VXUS": 100.0})


class TestResolveContribution:
    def test_income_override_beats_config_income(self):
        amount, description = resolve_contribution(
            income_override=1800.0,
            fixed_amount=None,
            percent_of_income=25.0,
            default_income=400.0,
        )
        assert amount == pytest.approx(450.0)
        assert "1,800" in description
        assert "--income" in description

    def test_source_label_replaces_default_override_label(self):
        # The paycheck path labels its positional amount, not '--income'.
        amount, description = resolve_contribution(
            income_override=2000.0,
            fixed_amount=None,
            percent_of_income=25.0,
            default_income=400.0,
            source_label="paycheck amount",
        )
        assert amount == pytest.approx(500.0)
        assert "paycheck amount" in description
        assert "--income" not in description

    def test_source_label_ignored_without_override(self):
        # Without an override the description says 'config income' regardless
        # of the label.
        amount, description = resolve_contribution(
            income_override=None,
            fixed_amount=None,
            percent_of_income=25.0,
            default_income=400.0,
            source_label="paycheck amount",
        )
        assert amount == pytest.approx(100.0)
        assert "config income" in description
        assert "paycheck amount" not in description

    def test_config_income_used_without_override(self):
        amount, description = resolve_contribution(
            income_override=None,
            fixed_amount=None,
            percent_of_income=25.0,
            default_income=400.0,
        )
        assert amount == pytest.approx(100.0)
        assert "400" in description

    def test_fixed_contribution_ignores_income_override(self):
        amount, description = resolve_contribution(
            income_override=2000.0,
            fixed_amount=1000.0,
            percent_of_income=None,
            default_income=None,
        )
        assert amount == pytest.approx(1000.0)
        assert "fixed" in description

    def test_negative_income_override_rejected(self):
        with pytest.raises(ValueError, match="non-negative"):
            resolve_contribution(
                income_override=-100.0,
                fixed_amount=None,
                percent_of_income=10.0,
                default_income=2000.0,
            )

    def test_no_contribution_model_rejected(self):
        with pytest.raises(ValueError, match="contribution"):
            resolve_contribution(
                income_override=None,
                fixed_amount=None,
                percent_of_income=None,
                default_income=None,
            )


class TestDustBuys:
    """A rebalance buy too small to place is folded into the pro-rata line.

    VTI 20 sh @ $350 = $7,000 and VXUS 37.499 sh @ $80 = $2,999.92 give a
    required VXUS buy of exactly $0.08 — one tenth of a cent a share, the
    "$0.08 of this paycheck goes to VXUS (~0.0 sh)" line that told the user
    nothing actionable.
    """

    TARGETS = {"VTI": 70.0, "VXUS": 30.0}
    PRICES = {"VTI": 350.0, "VXUS": 80.0}
    POSITIONS = {"VTI": 20, "VXUS": 37.499}

    def _plan(self, contribution):
        return make_plan(
            contribution, self.TARGETS, self.POSITIONS, self.PRICES
        )

    def test_dust_buy_is_folded_into_the_pro_rata_remainder(self):
        plan = self._plan(400.0)
        # The $0.08 restore buy is gone ...
        assert plan.rebalance_buys == ()
        # ... and the whole paycheck is one pro-rata line instead.
        assert _by_ticker(plan.remainder) == {"VTI": 280.0, "VXUS": 120.0}
        _assert_sums_to(400.0, plan.rebalance_buys + plan.remainder)

    def test_folded_dust_still_reports_the_targets_restored(self):
        # Honesty check: the residual drift is measured from the *kept*
        # buys, so a folded-away buy cannot make the plan claim a restore
        # it did not actually execute.
        plan = self._plan(400.0)
        assert plan.targets_restored is True
        for asset in plan.residual_drift:
            assert asset.absolute_drift_points < RESTORED_EPSILON_POINTS

    def test_a_buy_above_the_threshold_is_kept(self):
        # $8.01 of VXUS at $80 is 0.1001 sh — over the line, so it stands.
        buy = Allocation("VXUS", 8.01)
        assert _fold_dust_buys((buy,), self.PRICES) == (buy,)

    def test_the_threshold_is_inclusive_at_the_boundary(self):
        # Exactly 0.1 sh ($8.00 at $80) is still dust: "at most" the
        # threshold folds, one hair over does not.
        assert _fold_dust_buys((Allocation("VXUS", 8.00),), self.PRICES) == ()
        assert DUST_SHARE_THRESHOLD == 0.1

    def test_a_buy_with_no_usable_price_is_never_folded(self):
        # Without a price the share count cannot be measured, so the buy is
        # kept rather than folded on a guess.
        for prices in ({}, {"VXUS": 0.0}, {"VXUS": -80.0}):
            buy = Allocation("VXUS", 0.01)
            assert _fold_dust_buys((buy,), prices) == (buy,)

    def test_folded_dust_keeps_the_lines_summing_to_the_contribution(self):
        # The invariant the guidance depends on: however much dust is
        # folded, the rebalance line and the pro-rata line together still
        # account for every dollar of the paycheck.
        for contribution in (0.08, 1.0, 8.0, 100.0, 400.0, 1_234.56):
            plan = self._plan(contribution)
            _assert_sums_to(contribution, plan.rebalance_buys + plan.remainder)

    def test_shortfall_path_does_not_fold(self):
        # A shortfall contribution is entirely destined for underweights and
        # has no pro-rata line to fold into; splitting it pro-rata across
        # *all* targets would push dollars at overweights. $0.01 < the $0.08
        # required, so the shortfall branch runs and keeps its dust buy.
        plan = self._plan(0.01)
        assert _by_ticker(plan.rebalance_buys) == {"VXUS": 0.01}
        assert plan.remainder == ()


def test_allocation_is_frozen():
    allocation = Allocation("VTI", 100.0)
    try:
        allocation.dollars = 5.0  # type: ignore[misc]
    except Exception:
        pass
    else:
        raise AssertionError("Allocation should be frozen")