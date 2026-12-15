#!/usr/bin/env bash
# Build the PyGObject (gi) bindings for the AppImage's bundled Python
# (issue #53) into packaging/appimage/pygobject/, so
# scripts/build-appimage.sh can bundle them with python-appimage's
# --extra-data and the AppImage window can actually open.
#
# Why a container: PyGObject is a C extension with no manylinux wheels, so it
# cannot ride along in requirements.txt. Instead we build it here against the
# *bundled* Python 3.12 — taken from the same base AppImage that
# python-appimage itself bundles — inside the manylinux_2_28 image (glibc 2.28
# baseline, glib 2.56, GI 1.56). The recipe then ships only the built `gi`
# package (~3MB) plus libffi.so.6 (37KB — the one dependency modern distros
# no longer ship; libgirepository-1.0.so.1, glib/gobject/gio, Gtk and WebKit2
# all come from the system at runtime, sonames included).
#
# PyGObject 3.44.2 is pinned: it is the newest series that still builds
# against the manylinux_2_28 glib (>= 2.56; 3.50 needs >= 2.64, 3.52 needs
# girepository-2.0/glib >= 2.80), and it is verified to import and load
# Gtk 3.0 / WebKit2 4.1 under Python 3.12.
#
# Usage: scripts/build-pygobject.sh [--force]
#
# Requires: docker (or podman aliased to docker), network on first run.
set -euo pipefail
cd "$(dirname "$0")/.."

PYGOBJECT_VERSION="3.44.2"
CONTAINER_IMAGE="quay.io/pypa/manylinux_2_28_x86_64"
OUT="packaging/appimage/pygobject"
CACHE="${HOME}/.cache/portfolio_balancer-build"
FORCE=0
[[ "${1:-}" == "--force" ]] && FORCE=1

STAMP="pygobject=${PYGOBJECT_VERSION}"
if [[ "$FORCE" != 1 && -f "$OUT/VERSION.txt" ]] && grep -qx "$STAMP" "$OUT/VERSION.txt"; then
  echo "==> ${OUT} already up to date (${STAMP}); use --force to rebuild"
  exit 0
fi

command -v docker >/dev/null || { echo "error: docker is required" >&2; exit 1; }
mkdir -p "$CACHE"

# --- base Python: the same release python-appimage bundles ------------------
# The _gi extension must match the interpreter that ships inside the final
# AppImage. python-appimage tags its base images `python3.12` (the patch
# version lives in the asset name) and picks the manylinux2014 x86_64 asset
# for -p 3.12 — mirror that choice here.
BASE_URL="$(curl -sS https://api.github.com/repos/niess/python-appimage/releases | python3 -c '
import json, sys
for rel in json.load(sys.stdin):
    if rel["tag_name"] != "python3.12":
        continue
    assets = [a for a in rel["assets"]
              if "manylinux2014_x86_64" in a["name"] and a["name"].endswith(".AppImage")]
    if assets:
        # Newest patch version wins (asset names: python3.12.N-cp312-...).
        assets.sort(key=lambda a: tuple(int(p) for p in a["name"].split("-")[0].split(".")[1:]))
        print(assets[-1]["browser_download_url"])
        break')"
[[ -n "$BASE_URL" ]] || { echo "error: no python3.12 manylinux2014_x86_64 base image found upstream" >&2; exit 1; }

BASE_APPIMAGE="${CACHE}/$(basename "$BASE_URL")"
BASE_EXTRACT_NAME="$(basename "$BASE_URL" .AppImage)"

if [[ ! -f "$BASE_APPIMAGE" ]]; then
  echo "==> downloading base image ${BASE_EXTRACT_NAME}"
  curl -sSL -o "${BASE_APPIMAGE}.tmp" "$BASE_URL"
  mv "${BASE_APPIMAGE}.tmp" "$BASE_APPIMAGE"
fi
chmod +x "$BASE_APPIMAGE"

EXTRACT_DIR="${CACHE}/${BASE_EXTRACT_NAME}-extracted"
if [[ ! -x "${EXTRACT_DIR}/squashfs-root/opt/python3.12/bin/python3.12" ]]; then
  echo "==> extracting base image"
  rm -rf "$EXTRACT_DIR"
  mkdir -p "$EXTRACT_DIR"
  (cd "$EXTRACT_DIR" && APPIMAGE_EXTRACT_AND_RUN=1 "$BASE_APPIMAGE" --appimage-extract >/dev/null)
fi
BASE_PY="${EXTRACT_DIR}/squashfs-root/opt/python3.12/bin/python3.12"

# --- tarball, cached ----------------------------------------------------------
TARBALL="${CACHE}/pygobject-${PYGOBJECT_VERSION}.tar.xz"
if [[ ! -f "$TARBALL" ]]; then
  echo "==> downloading pygobject ${PYGOBJECT_VERSION}"
  curl -sSL -o "${TARBALL}.tmp" \
    "https://download.gnome.org/sources/pygobject/${PYGOBJECT_VERSION%.*}/pygobject-${PYGOBJECT_VERSION}.tar.xz"
  mv "${TARBALL}.tmp" "$TARBALL"
fi

# --- build inside manylinux_2_28 ----------------------------------------------
echo "==> building pygobject ${PYGOBJECT_VERSION} for $("$BASE_PY" --version 2>&1) in ${CONTAINER_IMAGE}"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
cat > "$STAGE/container-build.sh" <<EOF
set -eux
dnf install -y pkgconf-pkg-config glib2-devel gobject-introspection-devel libffi-devel make >/dev/null 2>&1
if ! python3 -m pip install -q meson ninja >/dev/null 2>&1; then
  python3 -m ensurepip >/dev/null 2>&1
  python3 -m pip install -q meson ninja >/dev/null 2>&1
fi

# Present the bundled Python as \`python3\` for meson's find_installation.
# (Host cache path ${EXTRACT_DIR} is mounted read-only at /cache.)
mkdir -p /mnt/pybin
ln -sf /cache/${BASE_EXTRACT_NAME}-extracted/squashfs-root/opt/python3.12/bin/python3.12 /mnt/pybin/python3
export PATH="/mnt/pybin:\$PATH"
python3 -c 'import sys; assert sys.version_info[:2] == (3, 12), sys.version'

cd /mnt
tar xf /cache/pygobject-${PYGOBJECT_VERSION}.tar.xz
cd "pygobject-${PYGOBJECT_VERSION}"
meson setup build -Dpython=python3 -Dpycairo=disabled -Dtests=false --prefix=/usr
ninja -C build
DESTDIR=/mnt/stage ninja -C build install

mkdir -p /mnt/result/site-packages /mnt/result/lib
cp -r /mnt/stage/usr/lib/python3.12/site-packages/gi /mnt/result/site-packages/
cp /usr/lib64/libffi.so.6* /mnt/result/lib/

# The container ran as root; hand /mnt back to the invoking user so the
# host-side trap can clean the staging directory up.
chown -R "\${HOST_UID}:\${HOST_GID}" /mnt
EOF

docker run --rm \
  -e HOST_UID="$(id -u)" \
  -e HOST_GID="$(id -g)" \
  -v "${STAGE}:/mnt" \
  -v "${CACHE}:/cache:ro" \
  "$CONTAINER_IMAGE" bash /mnt/container-build.sh

# --- assemble the recipe bundle ------------------------------------------------
PYVER_FULL="$("$BASE_PY" --version 2>&1 | awk '{print $2}')"
rm -rf "$OUT"
mkdir -p "$OUT"
cp -r "$STAGE/result/site-packages" "$OUT/"
cp -r "$STAGE/result/lib" "$OUT/"
{
  echo "$STAMP"
  echo "python=${PYVER_FULL}"
  echo "container=${CONTAINER_IMAGE}"
} > "$OUT/VERSION.txt"

echo "==> built ${OUT} ($(du -sh "$OUT" | cut -f1)): gi ${PYGOBJECT_VERSION} + libffi.so.6"
echo "    rebuild the AppImage (scripts/build-appimage.sh) to bundle them"