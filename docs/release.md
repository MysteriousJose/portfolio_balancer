# Releasing

`scripts/release.sh` publishes a version end to end: it builds the wheel + sdist,
tags and releases on **Gitea** (the source of truth), then copies the release to
**GitHub** (the public mirror).

## Why two platforms

The GitHub repo mirrors Gitea, but the mirror only syncs **refs** (branches,
tags) — it never copies **releases**. The script therefore creates the release
on Gitea first, then reproduces it on GitHub with the same title, body, and
artifacts.

## Usage

```sh
# release current HEAD as v0.2.0 (notes = shortlog since the previous tag)
./scripts/release.sh 0.2.0

# custom title and release body
./scripts/release.sh 0.2.0 --title "v0.2.0 — nightly alerts" --notes-file RELEASE_NOTES.md

# bump pyproject.toml first (commit + push main), then release
./scripts/release.sh 0.2.0 --bump

# preview everything; no remote writes, no local commits
./scripts/release.sh 0.2.0 --bump --dry-run
```

| Option | Description |
|---|---|
| `<version>` | Required. `0.2.0` or `v0.2.0` — the `v` prefix is added automatically. The tag is placed at current `HEAD`. |
| `--title TITLE` | Release title. Default: the tag name. |
| `--notes-file FILE` | Release body. Default: generated `Release <tag>` + one-line-per-commit shortlog since the previous tag. |
| `--bump` | Update the `version` in `pyproject.toml`, commit as `release: <tag>`, and push `main` before tagging. |
| `--dry-run` | Run every check, build artifacts, and print what would happen — without touching remotes or committing. |

## What it does, in order

1. **Validate** — the tag must not exist locally or on Gitea; the `pyproject.toml`
   version must match the argument (unless `--bump`).
2. **Build** — `rm -rf dist && uv build` → `dist/portfolio_balancer-<version>.whl`
   and `.tar.gz`.
3. **Tag + Gitea release** — annotated tag at `HEAD`, pushed to `origin`; the
   Gitea release is created via the REST API and both artifacts uploaded.
4. **GitHub release** — the tag is pushed to the `github` remote directly (the
   mirror would eventually sync it too, but pushing avoids the race), then
   `gh release create` attaches the same artifacts with the same title and body.

## Requirements

- `uv` on PATH (builds artifacts), `git`, `gh` authenticated against github.com
  (creates the GitHub release).
- A Gitea API token. The script reads it from
  `~/.pi/agent/mcp.json` (`mcpServers.gitea.env.GITEA_ACCESS_TOKEN`); set
  `$GITEA_TOKEN` to override.
- Remotes named `origin` (Gitea) and `github`
  (`https://github.com/MysteriousJose/portfolio_balancer.git` — added
  automatically if missing).

## Safety rails

- Duplicate tags/releases abort **before** any side effects.
- Version mismatch between `pyproject.toml` and the argument is an error, so a
  wheel's metadata can never disagree with its tag.
- `--dry-run` exercises the full path (including artifact build and note
  generation) with no writes.
- The script tags `HEAD` — if your working branch has moved past what you want
  to ship, checkout or merge first.

## Manual equivalent

If the script ever misbehaves, the same result by hand:

```sh
uv build
git tag -a v0.2.0 -m "v0.2.0" && git push origin v0.2.0
# create release + upload dist/* on Gitea (web UI or API)
git push github v0.2.0
gh release create v0.2.0 -R MysteriousJose/portfolio_balancer dist/* \
  --title "v0.2.0" --notes-file RELEASE_NOTES.md
```