#!/usr/bin/env bash
# One-time setup for the nightly-alert LXC (Debian 12), run by hand inside the
# container. Idempotent: safe to re-run to update an existing checkout.
#
# Usage:
#   deploy/bootstrap.sh [REPO_DIR]
#
# Environment:
#   PB_REPO_DIR  repository directory (default: $HOME/portfolio_balancer;
#                positional REPO_DIR wins over this)
#   PB_REPO_URL  git remote to clone when REPO_DIR is absent (required in that
#                case), SSH deploy-key form, e.g.
#                ssh://git@<gitea-host>:222/<user>/<repo>.git
#
# Assumes the read-only SSH deploy key already works (key creation is covered
# in the runbook); this script never creates keys or touches ssh config.
set -euo pipefail

REPO_DIR="${1:-${PB_REPO_DIR:-$HOME/portfolio_balancer}}"

log() {
    printf '[bootstrap] %s\n' "$*"
}

# 1. uv — install only if missing.
if command -v uv >/dev/null 2>&1; then
    log "uv already installed: $(command -v uv)"
else
    log "installing uv via the official installer"
    curl -LsSf https://astral.sh/uv/install.sh | sh
    # The installer puts uv in $HOME/.local/bin; make it visible for this run.
    export PATH="$HOME/.local/bin:$PATH"
fi

# 2. Repository — clone on first run, fast-forward update afterwards.
if [ -d "$REPO_DIR/.git" ]; then
    log "updating existing checkout at $REPO_DIR"
    git -C "$REPO_DIR" pull --ff-only
elif [ -e "$REPO_DIR" ]; then
    printf 'error: %s exists but is not a git checkout\n' "$REPO_DIR" >&2
    exit 1
else
    if [ -z "${PB_REPO_URL:-}" ]; then
        printf 'error: PB_REPO_URL must be set to clone %s\n' "$REPO_DIR" >&2
        printf '  e.g. PB_REPO_URL=ssh://git@<gitea-host>:222/<user>/<repo>.git %s\n' "$0" >&2
        exit 1
    fi
    log "cloning $PB_REPO_URL into $REPO_DIR"
    git clone "$PB_REPO_URL" "$REPO_DIR"
fi

# 3. Dependencies + alert-state seed + smoke run.
cd "$REPO_DIR"
log "syncing dependencies with uv"
uv sync

# Idempotent: state-create leaves an existing alert-state file untouched.
log "seeding alert state: uv run pb alert state-create"
uv run pb alert state-create

log "smoke run: uv run pb alert --dry-run"
uv run pb alert --dry-run

log "done. Install the nightly cron entry from deploy/crontab.example next."
