#!/usr/bin/env bash
set -euo pipefail

# Unified Nikon Z5 II C1.20 QEMU launcher (native WSL / Linux).
#
# Environment overrides (optional):
#   Z52_QEMU_DIR   Path to qemu-z63 repo on branch nikon-z52 (default: $HOME/z52-qemu-build/qemu-z63)
#   Z52_RUN_DIR    Runtime scratch dir with nand_z52.img & bars.raw (default: $HOME/z52-qemu-build/run_z52)
#
# Examples:
#   ./qemu/run_z52.sh                                           # Interactive GUI window (WSLg / X11)
#   ./qemu/run_z52.sh --headless --wake-hud                     # Headless boot + wake HUD + save frame.png
#   ./qemu/run_z52.sh --fw build/hello_world/eg2270_hello.bi --headless --trace 0x408d4000:0x40c8f574
#   ./qemu/run_z52.sh --fw build/my_patch/eg2270_patched.bi     # Interactive GUI with custom firmware

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
QEMU_DIR="${Z52_QEMU_DIR:-$HOME/z52-qemu-build/qemu-z63}"
RUN_DIR="${Z52_RUN_DIR:-$HOME/z52-qemu-build/run_z52}"
QEMU_BIN="$QEMU_DIR/build/qemu-system-aarch64"
PLUGIN_LOG="$QEMU_DIR/z63-tools/plugins/libz63log.so"

FW="$ROOT_DIR/local/unpacked_z52/eg2270_0120i0.bi"
MCU="$ROOT_DIR/local/unpacked_z52/ex2270_010000.bi"
SNOR="$ROOT_DIR/qemu/snor_user_z52.bin"

RAW_FILE="$RUN_DIR/bars.raw"
COLOR_PIPE="auto"
HEADLESS=0
WAKE_HUD=0
RESET_SETTINGS=0
VERBOSE=0
TIMEOUT_SEC=0
TRACE_CALLS=""
USBIP_SOCK=""
OUT_PNG="$RUN_DIR/frame.png"
EXTRA_QEMU_ARGS=()

usage() {
  sed -n '3,16p' "$0" | sed 's/^# \{0,1\}//'
  cat <<'EOF'

Options:
  --fw <path>         Path to decrypted eg2270*.bi (default: local/unpacked_z52/eg2270_0120i0.bi)
  --raw <path>        Path to NZ9RAW1 sensor input (default: $Z52_RUN_DIR/bars.raw)
  --color-pipe <mode> Live QEMU ISP color pipeline: off (stock sRGB) | auto (Photo/SDR=sRGB, Video+N-Log=Log/VA) | log | va
  --headless          Run without display window; dump 1024x682 screenshot to PNG
  --wake-hud          In headless mode, wait for Live View then pulse F8 via QMP to show HUD
  --reset-settings    Reset persisted camera settings (snor_run.bin) back to factory image
  --timeout <sec>     Stop QEMU automatically after <sec> seconds (default: 22 in --headless, 0 in GUI)
  --trace <addrs>     Enable libz63log.so with optional colon-separated A53 call hooks (e.g. 0x408d4000:0x40c8f574)
  --usbip <sock>      Enable QEMU DWC3 USB/IP server (unix socket path, unix:<path>, or tcp:<host>:<port>)
  --out-png <path>    Output PNG path in --headless mode (default: $Z52_RUN_DIR/frame.png)
  --verbose           Show unfiltered QEMU stderr (including per-frame Z9_152C/1530_CONFIG logs)
  -h, --help          Show this help

Interactive GUI keys:
  V                   Toggle Photo / Video mode lever (QMP: mcu-keys "lever=video" / "lever=photo")
  M / I / Arrows / Enter / Esc / Q,E  Camera MENU / i-menu / D-pad / OK / Cancel / Command dial
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --fw)            FW="$2"; shift 2 ;;
    --raw)           RAW_FILE="$2"; shift 2 ;;
    --color-pipe)    COLOR_PIPE="$2"; shift 2 ;;
    --headless)      HEADLESS=1; shift ;;
    --wake-hud)      WAKE_HUD=1; HEADLESS=1; shift ;;
    --reset-settings) RESET_SETTINGS=1; shift ;;
    --timeout)       TIMEOUT_SEC="$2"; shift 2 ;;
    --trace)         TRACE_CALLS="$2"; shift 2 ;;
    --usbip)         USBIP_SOCK="$2"; shift 2 ;;
    --out-png)       OUT_PNG="$2"; shift 2 ;;
    --verbose)       VERBOSE=1; shift ;;
    -h|--help)       usage; exit 0 ;;
    *)               EXTRA_QEMU_ARGS+=("$1"); shift ;;
  esac
done

[[ -x "$QEMU_BIN" ]] || { echo "[!] QEMU binary not found: $QEMU_BIN" >&2; exit 1; }
[[ -f "$FW" ]]       || { echo "[!] Firmware not found: $FW" >&2; exit 1; }
[[ -f "$MCU" ]]      || { echo "[!] MCU image not found: $MCU" >&2; exit 1; }
[[ -f "$RAW_FILE" ]] || { echo "[!] Sensor RAW not found: $RAW_FILE" >&2; exit 1; }
[[ -f "$RUN_DIR/nand_z52.img" ]] || { echo "[!] NAND image missing: $RUN_DIR/nand_z52.img (see README.md)" >&2; exit 1; }

if [[ ! -f "$SNOR" ]]; then
  echo "[*] Generating synthetic SNOR_USER image..."
  python3 "$ROOT_DIR/qemu/build_snor_user_z52.py"
fi

mkdir -p "$RUN_DIR"
if [[ "$RESET_SETTINGS" -eq 1 || ! -f "$RUN_DIR/snor_run.bin" ]]; then
  cp "$SNOR" "$RUN_DIR/snor_run.bin"
fi
cp "$RUN_DIR/nand_z52.img" "$RUN_DIR/nand_run.img"
rm -f "$RUN_DIR/frame.ppm" "$RUN_DIR/qmp.sock" "$RUN_DIR/z52_run.log" "$RUN_DIR/z52_trace.log"

MACHINE="nikon-z63,snor-user=$RUN_DIR/snor_run.bin,nand=$RUN_DIR/nand_run.img"
MACHINE+=",mcu-image=$MCU,mcu-wires=B14=a3:2+E3=a3:3+D12=a4:3+G6=a4:7+G8=a3:12+D7=a3:7"
MACHINE+=",mcu-pins=D13=1:G7=1:E9=1:C2=0"
MACHINE+=",z9-capture=on,z9-capture-raw=$RAW_FILE"
MACHINE+=",gfx-skip-unmodelled=on,sio-sink=9:8:7:5"
if [[ -n "$USBIP_SOCK" ]]; then
  if [[ "$USBIP_SOCK" == tcp:* ]]; then
    MACHINE+=",usbip=$USBIP_SOCK,usb-cable=on"
  else
    USBIP_UNIX="${USBIP_SOCK#unix:}"
    rm -f "$USBIP_UNIX"
    MACHINE+=",usbip=unix:$USBIP_UNIX,usb-cable=on"
  fi
fi

if [[ "$COLOR_PIPE" != "off" ]]; then
  export Z52_COLOR_PIPE="$COLOR_PIPE"
else
  unset Z52_COLOR_PIPE || true
fi

CMD=("$QEMU_BIN" -name z52 -cpu cortex-a53 -smp 4,maxcpus=5 -bios "$FW" -serial null -monitor none)

if [[ -n "$TRACE_CALLS" ]]; then
  [[ -f "$PLUGIN_LOG" ]] || { echo "[!] libz63log.so not found: $PLUGIN_LOG" >&2; exit 1; }
  if [[ "$TRACE_CALLS" == "default" ]]; then
    CMD+=(-plugin "$PLUGIN_LOG,out=$RUN_DIR/z52_trace.log")
  else
    CMD+=(-plugin "$PLUGIN_LOG,out=$RUN_DIR/z52_trace.log,call=$TRACE_CALLS")
  fi
fi

if [[ "$HEADLESS" -eq 1 ]]; then
  MACHINE+=",scanout-dump=$RUN_DIR/frame.ppm"
  CMD+=(-machine "$MACHINE" -display none -qmp "unix:$RUN_DIR/qmp.sock,server,nowait" "${EXTRA_QEMU_ARGS[@]}")
  [[ "$TIMEOUT_SEC" -eq 0 ]] && TIMEOUT_SEC=22

  echo "[*] Booting Z5 II (headless, timeout=${TIMEOUT_SEC}s)..."
  echo "    FW:  $FW"
  echo "    Log: $RUN_DIR/z52_run.log"

  if [[ "$WAKE_HUD" -eq 1 ]]; then
    "${CMD[@]}" > "$RUN_DIR/z52_run.log" 2>&1 &
    QPID=$!
    trap 'kill "$QPID" 2>/dev/null || true' EXIT
    for _ in $(seq 1 $((TIMEOUT_SEC * 2))); do
      grep -qE "direct input \(live view\)|Z63_SCANOUT: first frame" "$RUN_DIR/z52_run.log" 2>/dev/null && break
      kill -0 "$QPID" 2>/dev/null || break
      sleep 0.5
    done
    sleep 2
    python3 - "$RUN_DIR/qmp.sock" <<'PY'
import sys, socket, json, time
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.connect(sys.argv[1])
def recv():
    b = b""
    while b"\n" not in b:
        b += s.recv(4096)
    return b.decode()
recv()
s.sendall(b'{"execute":"qmp_capabilities"}\n'); recv()
for pin in ("F8", "F9", "F10"):
    s.sendall(json.dumps({"execute":"qom-set","arguments":{"path":"/machine","property":"mcu-pins","value":f"{pin}=0"}}).encode() + b"\n"); recv()
    time.sleep(0.3)
    s.sendall(json.dumps({"execute":"qom-set","arguments":{"path":"/machine","property":"mcu-pins","value":f"{pin}=1"}}).encode() + b"\n"); recv()
    time.sleep(0.5)
time.sleep(1.5)
s.sendall(b'{"execute":"quit"}\n'); recv()
PY
    wait "$QPID" 2>/dev/null || true
  else
    timeout "$TIMEOUT_SEC" "${CMD[@]}" > "$RUN_DIR/z52_run.log" 2>&1 || true
  fi

  grep -E "SCANOUT:|stopping|Z63_GFX: first" "$RUN_DIR/z52_run.log" | tail -n 15 || true
  if [[ -n "$TRACE_CALLS" && -f "$RUN_DIR/z52_trace.log" ]]; then
    echo "=== Hook Calls ($RUN_DIR/z52_trace.log) ==="
    grep " call " "$RUN_DIR/z52_trace.log" | head -n 30 || true
  fi
  if [[ -f "$RUN_DIR/frame.ppm" ]]; then
    python3 - "$RUN_DIR/frame.ppm" "$OUT_PNG" <<'PY'
import sys, struct, zlib
f = open(sys.argv[1], 'rb')
f.readline()
line = f.readline()
while line.startswith(b'#'): line = f.readline()
w, h = map(int, line.split())
f.readline()
rgb = f.read()
def chunk(t, d):
    return struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)
raw = b''.join(b'\x00' + rgb[y*w*3:(y+1)*w*3] for y in range(h))
ihdr = struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)
png = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) + chunk(b'IDAT', zlib.compress(raw, 6)) + chunk(b'IEND', b'')
open(sys.argv[2], 'wb').write(png)
print(f"[+] Saved screenshot: {sys.argv[2]} ({w}x{h})")
PY
  else
    echo "[!] No frame.ppm produced. Inspect $RUN_DIR/z52_run.log" >&2
    exit 1
  fi
else
  CMD+=(-machine "$MACHINE" -qmp "unix:$RUN_DIR/qmp.sock,server,nowait" "${EXTRA_QEMU_ARGS[@]}")
  echo "[*] Launching Z5 II interactive QEMU..."
  echo "    FW:  $FW"
  echo "    QMP: $RUN_DIR/qmp.sock"
  if [[ "$VERBOSE" -eq 1 ]]; then
    exec "${CMD[@]}"
  else
    exec "${CMD[@]}" 2> >(grep --line-buffered -vE '^(Z9_152C_CONFIG|Z9_1530_CONFIG) ' >&2)
  fi
fi
