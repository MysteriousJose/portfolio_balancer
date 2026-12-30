#! /bin/bash
# Launch the desktop app: `python -m portfolio_balancer gui` plus whatever
# arguments the caller passed (e.g. `PortfolioBalancer.AppImage --self-test`
# for the headless CI probe). The module form is used because the recipe's
# `local+` bundling copies the package tree without console scripts.
{{ python-executable }} -u -m portfolio_balancer gui "$@"
