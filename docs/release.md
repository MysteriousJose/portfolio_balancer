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
   and `.tar.gz`, plus `dist/PortfolioBalancer-<version>-x86_64.AppImage`
   (skip with `--skip-appimage`; see [AppImage artifact](#appimage-artifact-v4)).
3. **Tag + Gitea release** — annotated tag at `HEAD`, pushed to `origin`; the
   Gitea release is created via the REST API and all artifacts uploaded.
4. **GitHub release** — the tag is pushed to the `github` remote directly (the
   mirror would eventually sync it too, but pushing avoids the race), then
   `gh release create` attaches the same artifacts with the same title and body.

## Requirements

- `uv` on PATH (builds artifacts), `git`, `gh` authenticated against github.com
  (creates the GitHub release).
- For the AppImage (unless `--skip-appimage`): network access —
  `python-appimage` downloads a manylinux Python runtime, `appimagetool`, and
  `patchelf` on first use (cached afterwards; Docker is no longer required).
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

## AppImage artifact (v4)

Every release also ships `dist/PortfolioBalancer-<version>-x86_64.AppImage`,
built by `scripts/build-appimage.sh` from the recipe in `packaging/appimage/`
(niess/python-appimage: recipe-based, manylinux wheels inside) and attached to
the Gitea and GitHub releases alongside the wheel and sdist. `--skip-appimage`
opts out; `--dry-run` reports the build without running it.

### What it is

A self-contained x86_64 Linux AppImage: Python 3.12, the engine, the web app,
and pywebview are bundled. Double-clicking it runs `pb gui` (the v3 UI in a
native window); `PortfolioBalancer.AppImage --self-test` boots the server
headlessly and probes `/healthz` — the CI verification path, no display needed.

### The GTK caveat (honest status)

pywebview's Linux window uses the system WebKit2GTK via GTK, which needs
PyGObject (`gi`) importable by the **bundled** Python. PyGObject is a C
extension with no manylinux wheels, so the recipe cannot bundle it: in the
current artifact the headless `--self-test` path is fully verified, and opening
the window fails loudly with pywebview's platform error plus a pointer to this
note. Bundling a manylinux-built PyGObject (or a Qt fallback) is the tracked
path to a double-clickable window — **issue #53**.

### CI

`.gitea/workflows/appimage.yml` and its GitHub mirror
`.github/workflows/appimage.yml` build on every `v*` tag and run the
self-test under xvfb in a headless container. `scripts/release.sh` pushes the
tag to both remotes, so both platforms verify the same artifact. The Gitea job
runs when a Gitea Actions runner is registered for the instance; the labels
match GitHub's.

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