"""Current holdings as plain data: positions plus cash.

v1 holdings are a manual YAML edit (see PLAN.md); broker import is a v2
concern. These containers hold no logic beyond storage — validation lives
in config.py, valuation in drift.py.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Position:
    """One holding: *shares* of the asset identified by *symbol*."""

    symbol: str
    shares: float


@dataclass(frozen=True)
class Portfolio:
    """All current holdings: share positions plus a cash balance."""

    positions: tuple[Position, ...] = ()
    cash: float = 0.0