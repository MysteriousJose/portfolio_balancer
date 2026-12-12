"""Contribution allocation: re-balance line + pro-rata remainder line.

Pure module (PLAN.md): plain data in, plain data out — no I/O, no YAML.
Strategy is buy-underweights-only, never sell (settled decision):

1. Re-balance line: the exact dollars that, bought into the underweights,
   restore the target weights exactly. Buying raises the portfolio total,
   so with underweight target share S and current underweight value D at
   total T, the required amount is X = (S*T - D) / (1 - S) — solving
   (value_i + x_i) / (T + X) == target_i for every underweight.
2. Remainder line: any surplus is invested pro-rata to target weights to
   maintain the split.

If the contribution cannot cover X, all of it goes to the underweights
(pro-rata to their dollar shortfalls) and the residual drift after the
contribution is reported.

Cash never participates (issue #45): weights and drift are computed over
invested value alone, so parked cash cannot dilute the split or spawn
micro-buy recommendations when the holdings are already on target (#46).
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass

from .drift import AssetDrift, compute_drift, compute_drift_from_values

# Below this total target share of the underweights, exact restoration is
# impossible by buying alone (e.g. an empty-positions portfolio where every
# asset is an underweight); the shortfall path is used instead.
_ALL_UNDERWEIGHT_EPSILON = 1e-9

# A post-contribution portfolio within this many drift points of the
# targets counts as restored; the CLI also uses this threshold to decide
# which residual-drift lines to print.
RESTORED_EPSILON_POINTS = 0.05


@dataclass(frozen=True)
class Allocation:
    """A dollar amount directed at one ticker."""

    ticker: str
    dollars: float


@dataclass(frozen=True)
class RebalancePlan:
    """Full deployment plan for one contribution.

    - ``rebalance_buys``: dollars into underweights (empty when the
      portfolio is on target or the contribution is zero).
    - ``remainder``: dollars invested pro-rata to targets; empty when the
      contribution is exhausted by the re-balance buys.
    - ``targets_restored``: True when every asset is within
      ``RESTORED_EPSILON_POINTS`` of its target after the whole
      contribution. Buying into underweights alone only raises the
      portfolio total, so with two or more overweights at inconsistent
      ratios the restores may not be exact — the flag reports the
      actual outcome, never an assumption.
    - ``residual_drift``: per-target drift after the whole contribution.
    """

    deployed: float
    rebalance_buys: tuple[Allocation, ...]
    remainder: tuple[Allocation, ...]
    targets_restored: bool
    residual_drift: tuple[AssetDrift, ...]


def make_plan(
    contribution: float,
    targets: Mapping[str, float],
    positions: Mapping[str, float],
    prices: Mapping[str, float],
) -> RebalancePlan:
    """Plan how to deploy *contribution* dollars against *targets*.

    *positions* maps ticker -> shares; missing prices for position
    tickers raise ValueError (via compute_drift). Cash is deliberately not
    an input: the split is computed over invested value alone (issue #45).
    """
    current = compute_drift(targets, positions, prices)
    if contribution <= 0:
        restored = all(
            asset.absolute_drift_points < RESTORED_EPSILON_POINTS
            for asset in current.assets
        )
        return RebalancePlan(0.0, (), (), restored, current.assets)

    underweights = [a for a in current.assets if a.drift_points < 0]
    if not underweights:
        # On target: the whole contribution maintains the split.
        return RebalancePlan(
            contribution, (), _pro_rata(contribution, targets), True, current.assets
        )

    values = {
        ticker: shares * prices[ticker] for ticker, shares in positions.items()
    }
    total = current.total_value
    shortfalls = {
        a.ticker: a.target_percent / 100.0 * total - values.get(a.ticker, 0.0)
        for a in underweights
    }
    underweight_target_share = sum(a.target_percent for a in underweights) / 100.0

    required = math.inf
    if underweight_target_share < 1.0 - _ALL_UNDERWEIGHT_EPSILON:
        underweight_value = sum(values.get(a.ticker, 0.0) for a in underweights)
        required = (
            underweight_target_share * total - underweight_value
        ) / (1.0 - underweight_target_share)

    if contribution >= required:
        # Buy exactly what restores the targets, then split the surplus.
        # With multiple overweights at inconsistent ratios, this one-pass
        # buy can overshoot or flip an overweight, so the flag is derived
        # from the measured outcome, not assumed.
        post_total = total + required
        exact_buys = {
            a.ticker: a.target_percent / 100.0 * post_total - values.get(a.ticker, 0.0)
            for a in underweights
        }
        buys = _pro_rata(required, exact_buys)
        new_values = _post_buy_values(targets, values, buys)
        residual = compute_drift_from_values(targets, new_values)
        return RebalancePlan(
            contribution,
            buys,
            _pro_rata(contribution - required, targets),
            all(
                asset.absolute_drift_points < RESTORED_EPSILON_POINTS
                for asset in residual.assets
            ),
            residual.assets,
        )

    # Shortfall: all of the contribution goes to the underweights. When the
    # portfolio is completely empty every shortfall is $0, so split by target
    # weights instead. Like the exact-restore path, the restored flag reports
    # the measured outcome (an empty portfolio deployed pro-rata lands exactly
    # on target), never an assumption.
    buys = _pro_rata(contribution, shortfalls if total > 0 else targets)
    new_values = _post_buy_values(targets, values, buys)
    residual = compute_drift_from_values(targets, new_values)
    return RebalancePlan(
        contribution,
        buys,
        (),
        all(
            asset.absolute_drift_points < RESTORED_EPSILON_POINTS
            for asset in residual.assets
        ),
        residual.assets,
    )


def resolve_contribution(
    *,
    income_override: float | None,
    fixed_amount: float | None,
    percent_of_income: float | None,
    default_income: float | None,
    source_label: str = "--income override",
) -> tuple[float, str]:
    """Resolve the dollars to deploy for this run.

    ``--income`` overrides the YAML income base when the contribution is a
    percentage of income; a fixed contribution ignores it. Returns
    ``(amount, description)`` — the CLI always prints the description so
    the user sees which amount was used. ``source_label`` names the override
    source in the description for non-``--income`` callers (e.g. paycheck).
    """
    if income_override is not None and income_override < 0:
        raise ValueError("--income must be a non-negative number")

    if percent_of_income is not None:
        base = income_override if income_override is not None else default_income
        if base is None:
            raise ValueError(
                "percent_of_income requires an income amount (set 'income' "
                "in the config or pass --income)"
            )
        source = source_label if income_override is not None else "config income"
        return (
            percent_of_income / 100.0 * base,
            f"{percent_of_income:g}% of ${base:,.2f} income ({source})",
        )

    if fixed_amount is not None:
        return fixed_amount, f"fixed ${fixed_amount:,.2f}"

    raise ValueError("no contribution model configured")


def _all_values(
    targets: Mapping[str, float], values: Mapping[str, float]
) -> dict[str, float]:
    """Per-target dollar values, zero for targets with no position."""
    return {ticker: values.get(ticker, 0.0) for ticker in targets}


def _post_buy_values(
    targets: Mapping[str, float],
    values: Mapping[str, float],
    buys: tuple[Allocation, ...],
) -> dict[str, float]:
    """Per-target dollar values after buying *buys* into the underweights."""
    bought = {allocation.ticker: allocation.dollars for allocation in buys}
    return {
        ticker: value + bought.get(ticker, 0.0)
        for ticker, value in _all_values(targets, values).items()
    }


def _pro_rata(total: float, weights: Mapping[str, float]) -> tuple[Allocation, ...]:
    """Split *total* dollars across *weights*, rounded to cents.

    Each share is rounded to cents; the residue against *total* is fixed
    on the largest allocation so the dollars sum exactly to the input.
    Allocations of $0.00 are dropped.
    """
    weight_sum = sum(weights.values())
    if total <= 0 or weight_sum <= 0:
        return ()
    rounded = {
        ticker: round(total * weight / weight_sum, 2) for ticker, weight in weights.items()
    }
    residue = round(total - sum(rounded.values()), 2)
    if residue:
        largest = max(rounded, key=lambda ticker: rounded[ticker])
        rounded[largest] = round(rounded[largest] + residue, 2)
    return tuple(
        Allocation(ticker, dollars)
        for ticker, dollars in rounded.items()
        if dollars > 0
    )