#!/usr/bin/env bash
set -euo pipefail

# Dump all live TOPPERS/FMP RTOS tasks from a running Nikon Z5 II C1.20 QEMU instance.

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
QEMU_DIR="${Z52_QEMU_DIR:-$HOME/z52-qemu-build/qemu-z63}"
RUN_DIR="${Z52_RUN_DIR:-$HOME/z52-qemu-build/run_z52}"
FW="${1:-$ROOT_DIR/local/unpacked_z52/eg2270_0120i0.bi}"
MCU="$ROOT_DIR/local/unpacked_z52/ex2270_010000.bi"
SNOR="$ROOT_DIR/qemu/snor_user_z52.bin"

cp "$SNOR" "$RUN_DIR/snor_run.bin"
cp "$RUN_DIR/nand_z52.img" "$RUN_DIR/nand_run.img"
rm -f "$RUN_DIR/qmp.sock" "$RUN_DIR/diag_tasks.log"

"$QEMU_DIR/build/qemu-system-aarch64" -name z52-diag \
  -machine "nikon-z63,snor-user=$RUN_DIR/snor_run.bin,nand=$RUN_DIR/nand_run.img,mcu-image=$MCU,mcu-wires=B14=a3:2+E3=a3:3+D12=a4:3+G6=a4:7,z9-capture=on,z9-capture-raw=$RUN_DIR/bars.raw,gfx-skip-unmodelled=on,sio-sink=9:8:7:5" \
  -cpu cortex-a53 -smp 4,maxcpus=5 -bios "$FW" \
  -serial null -monitor none -display none \
  -qmp "unix:$RUN_DIR/qmp.sock,server=on,wait=off" > "$RUN_DIR/diag_tasks.log" 2>&1 &
QPID=$!
trap 'kill "$QPID" 2>/dev/null || true' EXIT

sleep 14

python3 - "$RUN_DIR/qmp.sock" "$RUN_DIR/tasks_z52.txt" <<'PY'
import sys, socket, json, struct

s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.connect(sys.argv[1])
f = s.makefile("rw", encoding="utf-8", newline="\n")
f.readline()
f.write(json.dumps({"execute": "qmp_capabilities"}) + "\n"); f.flush(); f.readline()

def cmd(ex, **a):
    f.write(json.dumps({"execute": ex, "arguments": a}) + "\n"); f.flush()
    while True:
        d = json.loads(f.readline())
        if "return" in d: return d["return"]
        if "error" in d: raise RuntimeError(d["error"])

tmp = "/tmp/z52_pmem_cur.bin"
def read_pa(pa, sz):
    cmd("pmemsave", val=pa, size=sz, filename=tmp)
    return open(tmp, "rb").read()

# Z5 II C1.20 TCB pointer table at 0xa04c31110 (stride 0x78)
tcb_ptrs = struct.unpack("<256Q", read_pa(0xa04c31110, 256 * 8))
rows = []
for i, tcb in enumerate(tcb_ptrs):
    if not (0xa00000000 <= tcb < 0xa40000000):
        continue
    rec = read_pa(tcb, 0x78)
    wait, tinib, st = struct.unpack_from("<QQQ", rec, 8)
    if not (0xa00000000 <= tinib < 0xa40000000):
        continue
    exinf = struct.unpack_from("<Q", read_pa(tinib + 8, 8), 0)[0]
    if not (0xa00000000 <= exinf < 0xa40000000):
        continue
    obj = read_pa(exinf, 0x30)
    tid, entry, pri, stk, core = struct.unpack_from("<QQIII", obj, 0)
    name = obj[0x1d:].split(b"\0")[0]
    name = name.decode("latin1") if name and all(32 <= c < 127 for c in name) else "?"
    rows.append((i + 1, name, st & 0xff, pri, core, entry, wait, tcb))

with open(sys.argv[2], "w", encoding="utf-8") as tf:
    tf.write(f"{'id':<4} {'name':<12} {'tstat':<5} {'pri':<4} {'core':<4} {'entry':<12} {'wait_q':<14} tcb\n")
    for r in rows:
        tf.write(f"{r[0]:<4d} {r[1]:<12} 0x{r[2]:02x}  {r[3]:<4d} {r[4]:<4d} 0x{r[5]:08x}  0x{r[6]:011x}  0x{r[7]:011x}\n")

print(f"[+] Dumped {len(rows)} live Z5 II tasks to {sys.argv[2]}")
cmd("quit")
PY
wait "$QPID" 2>/dev/null || true
