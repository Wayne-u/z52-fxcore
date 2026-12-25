#!/usr/bin/env bash
set -euo pipefail

# Build z52-qemu (Wayne-u/z52-qemu) + TCG log plugin on native WSL/Linux.
#
# Usage:
#   ./qemu/setup_qemu.sh

BUILD_ROOT="${Z52_BUILD_ROOT:-$HOME/z52-qemu-build}"
QEMU_DIR="${Z52_QEMU_DIR:-$BUILD_ROOT/qemu-z63}"
QEMU_REPO="${Z52_QEMU_REPO:-https://github.com/Wayne-u/z52-qemu.git}"
QEMU_BRANCH="${Z52_QEMU_BRANCH:-main}"

echo "[1/4] Installing Ubuntu build dependencies..."
sudo apt-get update
sudo apt-get install -y \
  git build-essential clang ninja-build meson pkg-config python3 python3-venv python3-pip \
  libglib2.0-dev libpixman-1-dev libfdt-dev device-tree-compiler \
  libjpeg-turbo8-dev libx264-dev libx265-dev libslirp-dev libgtk-3-dev libsdl2-dev \
  zlib1g-dev flex bison

mkdir -p "$BUILD_ROOT"
if [[ ! -d "$QEMU_DIR/.git" ]]; then
  echo "[2/4] Cloning $QEMU_REPO ($QEMU_BRANCH) into $QEMU_DIR..."
  git clone --depth 1 --branch "$QEMU_BRANCH" "$QEMU_REPO" "$QEMU_DIR"
else
  echo "[2/4] Reusing existing QEMU repo at $QEMU_DIR"
fi

cd "$QEMU_DIR"

echo "[3/4] Configuring & building qemu-system-aarch64..."
if [[ ! -f build/build.ninja ]]; then
  ./configure --target-list=aarch64-softmmu --enable-plugins --enable-gtk --enable-sdl --disable-docs --disable-werror
fi
ninja -C build qemu-system-aarch64

echo "[4/4] Building TCG log plugin (libz63log.so)..."
cc -O2 -shared -fPIC -Iinclude/qemu $(pkg-config --cflags glib-2.0) \
  z63-tools/plugins/z63log.c -o z63-tools/plugins/libz63log.so \
  $(pkg-config --libs glib-2.0)

echo ""
echo "[+] Setup complete!"
echo "    QEMU:   $QEMU_DIR/build/qemu-system-aarch64"
echo "    Plugin: $QEMU_DIR/z63-tools/plugins/libz63log.so"
