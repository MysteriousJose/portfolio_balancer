"""Local web UI for portfolio-balancer (v3, M9-M11).

Reading is the default: a page load only ever refreshes the local price
cache. Two explicit confirm actions — Record paycheck and Buy from cash —
write ``portfolio.yaml`` through the same line editor the CLI uses.

The package exposes one factory, ``create_app`` in ``app.py``; see
v3WEB_CONTRACT.md for the frozen cross-lane contract.
"""
