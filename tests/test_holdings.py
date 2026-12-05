"""Tests for portfolio_balancer.holdings (plain data containers)."""

from portfolio_balancer.holdings import Portfolio, Position


def test_position_holds_symbol_and_shares():
    position = Position("VTI", 12.5)
    assert position.symbol == "VTI"
    assert position.shares == 12.5


def test_portfolio_defaults_to_empty():
    portfolio = Portfolio()
    assert portfolio.positions == ()
    assert portfolio.cash == 0.0


def test_portfolio_from_positions_and_cash():
    portfolio = Portfolio(
        positions=(Position("VTI", 10), Position("VXUS", 20)),
        cash=1500.0,
    )
    assert tuple(p.symbol for p in portfolio.positions) == ("VTI", "VXUS")
    assert tuple(p.shares for p in portfolio.positions) == (10.0, 20.0)
    assert portfolio.cash == 1500.0


def test_portfolio_is_frozen():
    portfolio = Portfolio(positions=(Position("VTI", 1),), cash=0.0)
    try:
        portfolio.cash = 5.0  # type: ignore[misc]
    except Exception:
        pass
    else:
        raise AssertionError("Portfolio should be frozen")