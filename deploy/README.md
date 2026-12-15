# deploy/

Reproducible LXC deployment for the nightly drift alert. `bootstrap.sh` is the
idempotent first-run setup (installs uv, clones or updates the repo, syncs
dependencies, smoke-runs `pb alert --dry-run`); `nightly-alert.sh` is the tiny
cron wrapper (resolves uv under cron's minimal PATH, pulls, runs `pb alert`
and exits with pb's exit code); `crontab.example` is the 22:00 UTC crontab
fragment to install with absolute-path placeholders; `pb-serve.service` is an
optional systemd unit template for `pb serve`, the read-only web UI bound to
127.0.0.1 only (the nightly cron path is untouched by it). See
`docs/deployment.md` for the full runbook (LXC creation, repo access,
timezone, optional serve unit, verification).
