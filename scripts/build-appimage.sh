#!/usr/bin/env bash
# Build the Portfolio Balancer AppImage (v4, M15) into dist/.
#
# Usage: scripts/build-appimage.sh [--no-build] [PYTHON_VERSION]   (default: 3.12)
#
#   --no-build   reuse the wheel already in dist/ instead of rebuilding it
#                (release.sh just built one; keeps it standalone-usable too)
#
# Uses niess/python-appimage (recipe-based, manylinux wheels inside) through
# a uv overlay environment carrying both the tool and the freshly built
# wheel: the recipe's `local+portfolio_balancer` requirement copies the
# package out of the build environment (niess/python-appimage PR 49), so
# portfolio_balancer must be importable wherever python-appimage runs.
#
# The tool version is PINNED (issue #56): floating `--with python-appimage`
# fetched an untested version during M15 whose output parser broke on a
# spaced desktop Name. Bump deliberately, with a verified build.
#
# Caveat resolved (issue #53): PyGObject — pywebview's GTK platform bindings —
# is a C extension with no manylinux wheels, so it cannot ride in
# requirements.txt. scripts/build-pygobject.sh builds it for the bundled
# Python in a manylinux container; when packaging/appimage/pygobject/ exists
# it is bundled below via --extra-data and the window can open. Without it the
# build still succeeds but only the headless --self-test path works.
set -euo pipefail
cd "$(dirname "$0")/.."

# appimagetool (and any AppImage the toolchain runs) needs FUSE to mount; CI
# containers typically lack /dev/fuse, so extract-and-run everywhere. Harmless
# on desktops that have FUSE.
export APPIMAGE_EXTRACT_AND_RUN=1

NO_BUILD=0
if [[ "${1:-}" == "--no-build" ]]; then
  NO_BUILD=1
  shift
fi
PYVER="${1:-3.12}"
# Pinned tool version (issue #56) — see the header note before bumping.
TOOL_PIN="python-appimage==1.4.7"
VERSION="$(python3 -c "import re;print(re.search(r'version = \"([^\"]+)\"', open('pyproject.toml').read()).group(1))")"
OUT="dist/PortfolioBalancer-${VERSION}-x86_64.AppImage"

# The recipe's `local+` bundling installs no dependencies, so every
# [project.dependencies] entry must be mirrored in packaging/appimage/
# requirements.txt. Refuse to build a bundle we know would be broken.
python3 - <<'EOF'
import sys
import tomllib


def base(requirement: str) -> str:
    """Normalised distribution name: extras, specifiers, markers stripped."""
    for sep in ("[", ">", "<", "=", "!", "~", ";", " ", "@"):
        requirement = requirement.split(sep)[0]
    return requirement.strip().lower().replace("_", "-")


pyproject = tomllib.load(open("pyproject.toml", "rb"))
recipe = {
    base(line)
    for line in open("packaging/appimage/requirements.txt")
    if line.strip()
    and not line.lstrip().startswith("#")
    and not line.startswith("local+")
}
missing = [
    base(dep) for dep in pyproject["project"]["dependencies"] if base(dep) not in recipe
]
if missing:
    sys.exit(
        "error: pyproject dependencies missing from "
        f"packaging/appimage/requirements.txt: {missing}"
    )
print("dependency drift check: ok")
EOF

if [[ "$NO_BUILD" == 1 ]]; then
  echo "==> --no-build: reusing the existing wheel"
  WHEEL="$(ls dist/portfolio_balancer-${VERSION}-py3-none-any.whl 2>/dev/null)" || {
    echo "error: --no-build needs dist/portfolio_balancer-${VERSION}-py3-none-any.whl; run 'uv build' first" >&2
    exit 1
  }
else
  echo "==> building wheel"
  rm -rf dist
  uv build
  WHEEL="$(ls dist/portfolio_balancer-${VERSION}-py3-none-any.whl)"
fi

echo "==> building AppImage (python ${PYVER}, manylinux x86_64, ${TOOL_PIN})"
EXTRA_DATA=()
if [[ -d packaging/appimage/pygobject ]]; then
  EXTRA_DATA=(-x packaging/appimage/pygobject)
  echo "==> window bindings: bundling packaging/appimage/pygobject (issue #53)"
else
  echo "warning: packaging/appimage/pygobject not found — building WITHOUT the" >&2
  echo "         PyGObject window bindings: --self-test works, the window does" >&2
  echo "         not. Run scripts/build-pygobject.sh, then rebuild (#53)." >&2
fi
# Note: appdir goes before -x — python-appimage's --extra-data is nargs='+'
# and would otherwise swallow the trailing positional.
if ! uv run --with "${TOOL_PIN}" --with "${WHEEL}" -- \
  python-appimage build app -p "${PYVER}" packaging/appimage "${EXTRA_DATA[@]}"; then
  echo "error: python-appimage build failed (${TOOL_PIN}). If this is tool"
  echo "drift, fix forward and bump the pin deliberately (issue #56)." >&2
  exit 1
fi

# python-appimage names its output after the app; locate the newest AppImage
# it produced anywhere in the tree and normalise the name for the release.
BUILT="$(find . -path ./dist -prune -o -name '*.AppImage' -printf '%T@ %p\n' 2>/dev/null | sort -rn | head -1 | cut -d' ' -f2-)"
if [[ -z "$BUILT" ]]; then
  echo "error: python-appimage produced no AppImage" >&2
  exit 1
fi
mkdir -p dist
mv "$BUILT" "$OUT"
chmod +x "$OUT"
echo "==> built ${OUT} ($(du -h "$OUT" | cut -f1))"
