#!/usr/bin/env bash
set -euo pipefail

# Build QEMU 10.2.4 + WonderLantern/z63-qemu + Z5 II overlay patch + TCG plugins on native WSL/Linux.
#
# Usage:
#   ./qemu/setup_qemu.sh

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BUILD_ROOT="${Z52_BUILD_ROOT:-$HOME/z52-qemu-build}"
QEMU_DIR="${Z52_QEMU_DIR:-$BUILD_ROOT/qemu-z63}"
Z63_PATCH_REPO="$ROOT_DIR/references/z63-qemu"
Z52_OVERLAY="$ROOT_DIR/qemu/z52_qemu_overlay.patch"

echo "[1/5] Installing Ubuntu build dependencies..."
sudo apt-get update
sudo apt-get install -y \
  git build-essential clang ninja-build meson pkg-config python3 python3-venv python3-pip \
  libglib2.0-dev libpixman-1-dev libfdt-dev device-tree-compiler \
  libjpeg-turbo8-dev libx264-dev libx265-dev libslirp-dev libgtk-3-dev libsdl2-dev \
  zlib1g-dev flex bison

mkdir -p "$BUILD_ROOT"
if [[ ! -d "$QEMU_DIR/.git" ]]; then
  echo "[2/5] Cloning QEMU v10.2.4 into $QEMU_DIR..."
  git clone --depth 1 --branch v10.2.4 https://gitlab.com/qemu-project/qemu.git "$QEMU_DIR"
else
  echo "[2/5] Reusing existing QEMU repo at $QEMU_DIR"
fi

cd "$QEMU_DIR"
if ! git rev-parse --verify nikon-z52 >/dev/null 2>&1; then
  echo "[3/5] Applying z63-qemu patches + Z5 II overlay..."
  if [[ ! -d "$Z63_PATCH_REPO/patches" ]]; then
    echo "[!] Missing $Z63_PATCH_REPO/patches. Clone WonderLantern/z63-qemu into references/z63-qemu first." >&2
    exit 1
  fi
  git switch -c nikon-z52
  git config user.name "Z52 Dev"
  git config user.email "z52@local"
  git am "$Z63_PATCH_REPO"/patches/*.patch
  if [[ -f "$Z52_OVERLAY" ]]; then
    git am "$Z52_OVERLAY"
  fi
else
  echo "[3/5] Branch nikon-z52 already exists"
  git switch nikon-z52
fi

echo "[4/5] Configuring & building qemu-system-aarch64..."
if [[ ! -f build/build.ninja ]]; then
  ./configure --target-list=aarch64-softmmu --enable-plugins --enable-gtk --enable-sdl --disable-docs --disable-werror
fi
ninja -C build qemu-system-aarch64

echo "[5/5] Building TCG log plugin (libz63log.so)..."
cc -O2 -shared -fPIC -Iinclude/qemu $(pkg-config --cflags glib-2.0) \
  z63-tools/plugins/z63log.c -o z63-tools/plugins/libz63log.so \
  $(pkg-config --libs glib-2.0)

echo ""
echo "[+] Setup complete!"
echo "    QEMU:   $QEMU_DIR/build/qemu-system-aarch64"
echo "    Plugin: $QEMU_DIR/z63-tools/plugins/libz63log.so"
