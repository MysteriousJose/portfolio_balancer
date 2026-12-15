"""Enable ``python -m portfolio_balancer``.

The AppImage entrypoint invokes the CLI through the module (its ``local+``
bundling copies the package tree but installs no console scripts), so the
module form must behave exactly like the ``pb`` console script.
"""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
