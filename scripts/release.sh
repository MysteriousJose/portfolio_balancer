#!/usr/bin/env bash
# Publish a release: build artifacts, tag + release on Gitea, mirror the
# release to GitHub (tags sync via mirror, releases do not — we copy them).
#
# Usage:
#   scripts/release.sh <version> [--title TITLE] [--notes-file FILE] [--bump] [--dry-run] [--skip-appimage]
#
#   <version>         e.g. 0.2.0 or v0.2.0 (the "v" prefix is added automatically)
#   --title           release title (default: "v<version>")
#   --notes-file      file with release body (default: generated shortlog since last tag)
#   --bump            also update pyproject.toml version and commit it on dev
#   --dry-run         print what would be done, change nothing remote
#   --skip-appimage   skip the AppImage build (v4 artifact) this release
set -euo pipefail

cd "$(dirname "$0")/.."
GITEA_OWNER=jose
GITEA_REPO=portfolio_balancer
GH_REPO=MysteriousJose/portfolio_balancer
GH_REMOTE=github
MCP_JSON="$HOME/.pi/agent/mcp.json"

# GITEA_HOST is deployment-specific and MUST NOT be committed: it is an
# internal address. Supply it either by exporting it, or by keeping it in
# scripts/release.env, which is gitignored:
#
#   printf 'GITEA_HOST=https://git.example.com\n' > scripts/release.env
#
if [[ -z "${GITEA_HOST:-}" && -f scripts/release.env ]]; then
  # shellcheck disable=SC1091
  . scripts/release.env
fi
: "${GITEA_HOST:?GITEA_HOST is not set. Export it, or create the gitignored
scripts/release.env containing: GITEA_HOST=https://your-gitea-host}"

# --- args -------------------------------------------------------------------
VERSION="" TITLE="" NOTES_FILE="" BUMP=0 DRY=0 SKIP_APPIMAGE=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --title)          TITLE="$2"; shift 2 ;;
    --notes-file)     NOTES_FILE="$2"; shift 2 ;;
    --bump)           BUMP=1; shift ;;
    --dry-run)        DRY=1; shift ;;
    --skip-appimage)  SKIP_APPIMAGE=1; shift ;;
    -h|--help)        sed -n '2,13p' "$0"; exit 0 ;;
    -*)           echo "unknown option: $1" >&2; exit 1 ;;
    *)            [[ -z "$VERSION" ]] || { echo "one version argument only" >&2; exit 1; }
                  VERSION="$1"; shift ;;
  esac
done
[[ -n "$VERSION" ]] || { sed -n '2,13p' "$0"; exit 1; }
VERSION="${VERSION#v}"
TAG="v$VERSION"
[[ "$TITLE" == "" ]] && TITLE="$TAG"

CURRENT_BRANCH=$(git branch --show-current)
[[ "$CURRENT_BRANCH" == "dev" ]] || { echo "error: releases must be run from dev (currently on $CURRENT_BRANCH)" >&2; exit 1; }

gitea_api() { curl -sS -H "Authorization: token $GITEA_TOKEN" "$@"; }

# --- token ------------------------------------------------------------------
GITEA_TOKEN="${GITEA_TOKEN:-$(python3 -c "import json;print(json.load(open('$MCP_JSON'))['mcpServers']['gitea']['env']['GITEA_ACCESS_TOKEN'])")}"

# --- version bump (optional) -------------------------------------------------
PYPROJECT_VERSION=$(python3 -c "import re;print(re.search(r'version = \"([^\"]+)\"', open('pyproject.toml').read()).group(1))")
if [[ "$BUMP" == 1 && "$PYPROJECT_VERSION" != "$VERSION" ]]; then
  if [[ "$DRY" == 1 ]]; then
    echo "==> dry run: would bump pyproject.toml $PYPROJECT_VERSION -> $VERSION, commit, and push dev"
  else
    sed -i "s/^version = \"$PYPROJECT_VERSION\"/version = \"$VERSION\"/" pyproject.toml
    git add pyproject.toml
    git commit -m "release: $TAG"
    echo "==> bumped pyproject.toml to $VERSION"
  fi
fi
if [[ "$PYPROJECT_VERSION" != "$VERSION" && "$BUMP" != 1 && "$DRY" != 1 ]]; then
  echo "error: pyproject.toml is at $PYPROJECT_VERSION, not $VERSION (use --bump to update it)" >&2
  exit 1
fi

# --- sanity -----------------------------------------------------------------
git rev-parse -q --verify "refs/tags/$TAG" >/dev/null && { echo "error: tag $TAG already exists locally" >&2; exit 1; }
if gitea_api "$GITEA_HOST/api/v1/repos/$GITEA_OWNER/$GITEA_REPO/releases/tags/$TAG" | grep -q '"tag_name"'; then
  echo "error: release $TAG already exists on Gitea" >&2; exit 1
fi
git remote get-url "$GH_REMOTE" >/dev/null 2>&1 || git remote add "$GH_REMOTE" "https://github.com/$GH_REPO.git"

# --- build ------------------------------------------------------------------
rm -rf dist
if [[ "$SKIP_APPIMAGE" == 1 || "$DRY" == 1 ]]; then
  echo "==> building wheel and sdist"
  uv build
else
  echo "==> building wheel, sdist, and AppImage"
  scripts/build-appimage.sh
fi

# --- AppImage (v4, M15) -------------------------------------------------------
# The bundle joins the wheel and sdist in the upload loop below. The build
# script checks recipe dependencies against pyproject.toml before packaging.
if [[ "$SKIP_APPIMAGE" == 1 ]]; then
  echo "==> --skip-appimage: skipping the AppImage build"
elif [[ "$DRY" == 1 ]]; then
  echo "==> dry run: would build dist/PortfolioBalancer-${VERSION}-x86_64.AppImage"
else
  echo "==> building AppImage"
  # --no-build (issue #55): the wheel above is the one to ship; the AppImage
  # script would otherwise wipe dist/ and rebuild an identical wheel.
  scripts/build-appimage.sh --no-build
fi

# --- notes ------------------------------------------------------------------
if [[ -z "$NOTES_FILE" ]]; then
  PREV_TAG=$(git describe --tags --abbrev=0 2>/dev/null || echo "")
  NOTES_FILE=$(mktemp)
  {
    echo "Release $TAG"
    echo
    if [[ -n "$PREV_TAG" ]]; then
      echo "Changes since $PREV_TAG:"
      echo
      git log --oneline "$PREV_TAG"..HEAD | sed 's/^/- /'
    fi
  } > "$NOTES_FILE"
fi

if [[ "$DRY" == 1 ]]; then
  echo "==> dry run: would push dev, open and merge a dev -> main PR, tag the resulting main merge commit, and create Gitea + GitHub releases with:"
  ls -1 dist/ | sed 's/^/    /'
  exit 0
fi

# --- promote dev to main through a Gitea PR -------------------------------
git push origin dev
PR_PAYLOAD=$(mktemp)
printf '{"head":"dev","base":"main","title":"Release %s","body":"Promote dev for %s release."}' "$TAG" "$TAG" > "$PR_PAYLOAD"
PR_JSON=$(gitea_api -X POST "$GITEA_HOST/api/v1/repos/$GITEA_OWNER/$GITEA_REPO/pulls" \
  -H 'Content-Type: application/json' -d "@$PR_PAYLOAD")
PR_INDEX=$(printf '%s' "$PR_JSON" | python3 -c "import json,sys; print(json.load(sys.stdin)['number'])")
echo "==> merging Gitea PR #$PR_INDEX with a merge commit"
printf '{"Do":"merge","merge_title":"Merge dev into main for %s","merge_message":"Release %s"}' "$TAG" "$TAG" > "$PR_PAYLOAD"
gitea_api -X POST "$GITEA_HOST/api/v1/repos/$GITEA_OWNER/$GITEA_REPO/pulls/$PR_INDEX/merge" \
  -H 'Content-Type: application/json' -d "@$PR_PAYLOAD" >/dev/null
git fetch origin main
git merge-base --is-ancestor HEAD origin/main || { echo "error: merged main does not contain dev HEAD" >&2; exit 1; }
SHA=$(git rev-parse origin/main)
git tag -a "$TAG" -m "$TITLE" "$SHA"
git push origin "$TAG"
echo "==> creating Gitea release $TAG"
PAYLOAD=$(mktemp)
REL_TAG="$TAG" REL_SHA="$SHA" REL_TITLE="$TITLE" REL_NOTES="$NOTES_FILE" REL_PAYLOAD="$PAYLOAD" python3 -c "
import json,os
json.dump({'tag_name':os.environ['REL_TAG'],'target':os.environ['REL_SHA'],'name':os.environ['REL_TITLE'],'body':open(os.environ['REL_NOTES']).read()}, open(os.environ['REL_PAYLOAD'],'w'))"
RELEASE_ID=$(gitea_api -X POST "$GITEA_HOST/api/v1/repos/$GITEA_OWNER/$GITEA_REPO/releases" \
  -H 'Content-Type: application/json' -d "@$PAYLOAD" | python3 -c "import json,sys;print(json.load(sys.stdin)['id'])")
echo "==> uploading assets to Gitea release $RELEASE_ID"
for f in dist/*; do
  gitea_api -X POST -F "attachment=@$f" \
    "$GITEA_HOST/api/v1/repos/$GITEA_OWNER/$GITEA_REPO/releases/$RELEASE_ID/assets" >/dev/null
  echo "    uploaded $(basename "$f")"
done

# --- GitHub (mirror syncs branches/tags, push directly to be safe) ---------
git push "$GH_REMOTE" dev main "$TAG"
echo "==> creating GitHub release $TAG"
gh release create "$TAG" -R "$GH_REPO" dist/* --title "$TITLE" --notes-file "$NOTES_FILE"

echo
echo "done:"
echo "  gitea:   $GITEA_HOST/$GITEA_OWNER/$GITEA_REPO/releases/tag/$TAG"
echo "  github:  https://github.com/$GH_REPO/releases/tag/$TAG"