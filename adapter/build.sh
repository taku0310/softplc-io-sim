#!/usr/bin/env bash
# Build the vrio adapter (OpENer POSIX port + adapter/app) and install it.
#   adapter/build.sh [install_dir]   (default /opt/vrio)
# The OpENer submodule is copied into a scratch build tree, patched and
# overlaid there, so the submodule checkout itself is never modified.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_DIR="${1:-/opt/vrio}"
WORK="${VRIO_BUILD_DIR:-$HERE/build-opener}"
SRC="$HERE/third_party/OpENer"
TREE="$WORK/OpENer"
JOBS="$(nproc 2>/dev/null || echo 2)"

# 1. Initialise the submodule (only inside a git checkout; in the Docker
#    build context it is already populated).
if git -C "$HERE/.." rev-parse --git-dir >/dev/null 2>&1 && [ -e "$HERE/../.git" ]; then
  git -C "$HERE/.." submodule update --init adapter/third_party/OpENer
fi
[ -f "$SRC/source/CMakeLists.txt" ] || { echo "OpENer sources missing: $SRC" >&2; exit 1; }

# Fresh copy of the OpENer tree to patch and overlay.
rm -rf "$TREE"
mkdir -p "$WORK"
cp -a "$SRC" "$TREE"
rm -rf "$TREE/.git"

# 2. Apply patches; already applied is not an error.
for p in "$HERE"/patches/*.patch; do
  [ -e "$p" ] || continue
  if patch -d "$TREE" -p1 -R --dry-run -s -f < "$p" >/dev/null 2>&1; then
    echo "patch already applied: $(basename "$p")"
  else
    patch -d "$TREE" -p1 -s -f < "$p"
    echo "patch applied: $(basename "$p")"
  fi
done

# 3. Overlay the application onto the POSIX sample application directory.
APPDIR="$TREE/source/src/ports/POSIX/sample_application"
rm -f "$APPDIR/sampleapplication.c"
cp -f "$HERE"/app/* "$APPDIR/"

# 4. Configure and build.
cmake -S "$TREE/source" -B "$WORK/build" \
  -DOpENer_PLATFORM=POSIX \
  -DCMAKE_BUILD_TYPE=Release \
  -DOPENER_CONSUMED_DATA_HAS_RUN_IDLE_HEADER=ON \
  -DOPENER_PRODUCED_DATA_HAS_RUN_IDLE_HEADER=OFF
cmake --build "$WORK/build" -j "$JOBS"

BIN="$(find "$WORK/build" -type f -name OpENer -perm -u+x | head -n1)"
[ -n "$BIN" ] || { echo "OpENer binary not found" >&2; exit 1; }
install -D -m 0755 "$BIN" "$INSTALL_DIR/OpENer"
echo "installed $INSTALL_DIR/OpENer"
