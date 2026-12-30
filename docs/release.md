# Releasing

`scripts/release.sh` publishes a version end to end: it builds the wheel, sdist,
and Linux x86_64 AppImage, tags and releases on **Gitea** (the source of truth),
then copies the release and artifacts to **GitHub** (the public mirror).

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

# bump pyproject.toml on dev, then promote dev to main through a merge-commit PR
./scripts/release.sh 0.2.0 --bump

# preview everything; no remote writes, no local commits
./scripts/release.sh 0.2.0 --bump --dry-run
```

| Option | Description |
|---|---|
| `<version>` | Required. `0.2.0` or `v0.2.0` — the `v` prefix is added automatically. The tag is placed at current `HEAD`. |
| `--title TITLE` | Release title. Default: the tag name. |
| `--notes-file FILE` | Release body. Default: generated `Release <tag>` + one-line-per-commit shortlog since the previous tag. |
| `--bump` | Update the `version` in `pyproject.toml` and commit as `release: <tag>` on `dev`; the promotion step pushes it and opens the PR. |
| `--dry-run` | Build the wheel and sdist, then print what would happen — without touching remotes or committing. |
| `--skip-appimage` | Skip the AppImage build for this release. |

## What it does, in order

1. **Validate** — the tag must not exist locally or on Gitea; the `pyproject.toml`
   version must match the argument (unless `--bump`).
2. **Build** — `rm -rf dist && uv build` produces the wheel and sdist. Unless
   `--skip-appimage` is supplied, `scripts/build-appimage.sh` also creates
   `dist/PortfolioBalancer-<version>-x86_64.AppImage` (see
   [AppImage artifact](#appimage-artifact-v4)). The AppImage step reuses the
   wheel just built (`--no-build`, issue #55), and `python-appimage` is
   version-pinned (issue #56).
3. **Promote branches** — push `dev` to Gitea, open a `dev` → `main` PR, and
   merge it with a merge commit. The script must be run from `dev`; the release
   tag targets the resulting `main` merge commit.
4. **Tag + Gitea release** — create and push the annotated tag, create the
   Gitea release via the REST API, and upload all artifacts.
5. **GitHub release** — push `dev`, `main`, and the tag to GitHub, then create
   the GitHub release with the same artifacts, title, and body.

The `.gitea/workflows/appimage.yml` tag workflow builds the AppImage and runs
`pb gui --self-test` under Xvfb with AppImage extraction mode enabled. It is a
headless server/health smoke test; it does not verify a real desktop window.

## Requirements

- `uv` on PATH, Python 3.12, `git`, and `gh` authenticated against github.com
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
- The script must run from `dev`. It promotes `dev` to `main` through a Gitea
  PR merged with a merge commit, then tags the resulting `main` tip.

## AppImage artifact (v4)

Every release also ships `dist/PortfolioBalancer-<version>-x86_64.AppImage`,
built by `scripts/build-appimage.sh` from `packaging/appimage/` and attached to
the Gitea and GitHub releases alongside the wheel and sdist. `--skip-appimage`
opts out; `--dry-run` builds only the wheel and sdist, then reports the AppImage
it would have built.

### What it is

A self-contained x86_64 Linux AppImage: Python 3.12, the engine, the web app,
and pywebview are bundled. Double-clicking it runs `pb gui` (the v3 UI in a
native window); `PortfolioBalancer-<version>-x86_64.AppImage --self-test` boots
the server headlessly and probes `/healthz` — the CI verification path, no
display needed.

### Window bindings: bundled PyGObject (issue #53)

pywebview's Linux window uses the system WebKit2GTK via GTK, which needs
PyGObject (`gi`) importable by the **bundled** Python — a C extension with no
manylinux wheels, so it cannot ride in `requirements.txt`. `scripts/build-
pygobject.sh` builds PyGObject 3.44.2 against the bundled Python 3.12 inside a
`manylinux_2_28` container (pinned: the newest series that builds against that
image's glib) into `packaging/appimage/pygobject/`, and `scripts/build-
appimage.sh` bundles it via the tool's `--extra-data`; the entrypoint puts it
on `PYTHONPATH` alongside a bundled `libffi.so.6`. The window then uses the
system's glib/girepository/Gtk/WebKit2 + typelibs.

Without that directory the build prints a warning and yields a headless-only
artifact (`--self-test` green, window fails loudly). Both tag workflows run
`scripts/build-pygobject.sh` before the AppImage build, so tagged releases are
window-capable; local builds need docker once to produce the bundle.

### CI

`.gitea/workflows/appimage.yml` builds on every `v*` tag and runs the
self-test under xvfb in a headless container. `scripts/release.sh` pushes the
tag to both remotes; the Gitea job runs when an Actions runner is registered
for the instance. This smoke test does not verify a real desktop window.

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