"""Portfolio drift math: total value, effective weights, absolute drift.

Pure module (PLAN.md): plain data in, plain data out — no I/O, no YAML,
no price fetching. Callers convert holdings + prices into dollar values
(or pass values directly to ``compute_drift_from_values``).

Drift is absolute only in v1: ``drift_points`` is the signed difference
weight_percent - target_percent; ``AssetDrift.absolute_drift_points`` is
what the alert threshold compares against.

Cash is excluded from the whole calculation (issue #45): weights and drift
are computed over invested value alone, and the cash balance is carried on
the report as an informational figure only. Parked cash is leftover for the
budgeting system, not part of the investment split.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class AssetDrift:
    """One target asset's effective weight and deviation from target."""

    ticker: str
    target_percent: float
    weight_percent: float
    drift_points: float  # signed: weight_percent - target_percent

    @property
    def absolute_drift_points(self) -> float:
        return abs(self.drift_points)


@dataclass(frozen=True)
class DriftReport:
    """Whole-portfolio drift: invested value, per-target assets, cash.

    ``total_value`` is the invested value only (sum of position values);
    cash is excluded from weights, drift, and the total (issue #45) and is
    reported separately as ``cash``.
    """

    total_value: float
    cash: float
    assets: tuple[AssetDrift, ...]  # one per target, in targets order


def compute_drift(
    targets: Mapping[str, float],
    positions: Mapping[str, float],
    prices: Mapping[str, float],
    cash: float = 0.0,
) -> DriftReport:
    """Compute drift from share counts and prices.

    *positions* maps ticker -> shares; every position ticker must be a
    target and must have a price entry, otherwise ValueError.
    """
    values = _position_values(targets, positions, prices)
    return compute_drift_from_values(targets, values, cash)


def compute_drift_from_values(
    targets: Mapping[str, float],
    values: Mapping[str, float],
    cash: float = 0.0,
) -> DriftReport:
    """Compute drift from per-ticker dollar values (plus optional cash).

    Cash never enters the denominator: weights are shares of invested value
    only, and ``total_value`` is the invested total (issue #45).

    A zero invested value (empty portfolio) yields zero weights, so
    every target reads as fully underweight instead of dividing by zero.
    """
    unknown = sorted(set(values) - set(targets))
    if unknown:
        raise ValueError(
            f"no target configured for position ticker(s): {', '.join(unknown)}"
        )

    invested = sum(values.values())
    assets: list[AssetDrift] = []
    for ticker, target in targets.items():
        value = values.get(ticker, 0.0)
        weight = value / invested * 100.0 if invested > 0 else 0.0
        assets.append(
            AssetDrift(
                ticker=ticker,
                target_percent=target,
                weight_percent=weight,
                drift_points=weight - target,
            )
        )
    return DriftReport(
        total_value=invested,
        cash=cash,
        assets=tuple(assets),
    )


def _position_values(
    targets: Mapping[str, float],
    positions: Mapping[str, float],
    prices: Mapping[str, float],
) -> dict[str, float]:
    for ticker in positions:
        if ticker not in targets:
            raise ValueError(
                f"no target configured for position ticker '{ticker}'"
            )
        if ticker not in prices:
            raise ValueError(f"no price available for position ticker '{ticker}'")
    return {ticker: shares * prices[ticker] for ticker, shares in positions.items()}