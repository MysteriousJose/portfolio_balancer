#!/usr/bin/env bash
# Wrapper invoked by cron for the nightly drift alert.
# Must work with cron's minimal PATH (/usr/bin:/bin): uv lives in
# $HOME/.local/bin, so resolve it explicitly. Exits with pb's own exit code
# (0 ok — alert sent, suppressed, or no breach; 1 config/data error; 2
# notification failure; never 3). A failed `git pull --ff-only` is the one
# exception: set -e exits with git's code before pb runs, so pb never gets
# to record that failure (docs/deployment.md §6).
set -euo pipefail

if command -v uv >/dev/null 2>&1; then
    UV="$(command -v uv)"
elif [ -x "$HOME/.local/bin/uv" ]; then
    UV="$HOME/.local/bin/uv"
else
    printf 'error: uv not found on PATH or in %s/.local/bin\n' "$HOME" >&2
    exit 1
fi

REPO_DIR="${PB_REPO_DIR:-$HOME/portfolio_balancer}"

if [ ! -d "$REPO_DIR" ]; then
    printf 'error: repo directory %s does not exist\n' "$REPO_DIR" >&2
    printf '  set PB_REPO_DIR or run deploy/bootstrap.sh first\n' >&2
    exit 1
fi

cd "$REPO_DIR"
git pull --ff-only
exec "$UV" run pb alert
