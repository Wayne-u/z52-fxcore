#!/usr/bin/env python3
"""Provision a Nikon Z5 II C1.20 NAND image by invoking the firmware's own ANAND write
from STSQNAND via QEMU gdbstub (adapted from WonderLantern/z63-qemu nand_provision.py).
"""
import argparse, hashlib, json, os, re, socket, struct, subprocess, sys, time

BREAK = 0x40D6DE74          # Z5 II C1.20 STSQNAND, right after ANAND mount (0x41158EC0)
WRITE = 0x411590EC          # Z5 II C1.20 ANAND write(unit, units, src)
LI_ADDR = 0x0A07800000


class Rsp:
    def __init__(self, port):
        for _ in range(150):
            try:
                self.s = socket.create_connection(("127.0.0.1", port), 600)
                break
            except OSError:
                time.sleep(0.2)
        else:
            sys.exit(f"no gdbstub on port {port}")
        self.buf = b""

    def send(self, cmd):
        self.s.sendall(b"$" + cmd + b"#%02x" % (sum(cmd) & 0xFF))
        while True:
            c = self.s.recv(1)
            if c == b"+":
                return
            if not c:
                raise EOFError

    def recv(self):
        while True:
            i = self.buf.find(b"#")
            if i >= 0 and len(self.buf) >= i + 3:
                body = self.buf[self.buf.find(b"$") + 1 : i]
                self.buf = self.buf[i + 3 :]
                self.s.sendall(b"+")
                return body.decode()
            d = self.s.recv(65536)
            if not d:
                raise EOFError
            self.buf += d

    def cmd(self, c):
        self.send(c)
        return self.recv()

    def regs(self):
        g = self.cmd(b"g")
        return [int.from_bytes(bytes.fromhex(g[i * 16 : (i + 1) * 16]), "little") for i in range(34)]

    def setreg(self, n, v):
        r = self.cmd(b"P%x=%s" % (n, v.to_bytes(8, "little").hex().encode()))
        if r != "OK":
            sys.exit(f"cannot set register {n}: {r!r}")

    def mem(self, addr, n):
        r = self.cmd(b"m%x,%x" % (addr, n))
        return bytes.fromhex(r) if not r.startswith("E") else None

    def run_to(self, addr):
        self.cmd(b"Z0,%x,4" % addr)
        self.send(b"c")
        stop = self.recv()
        self.cmd(b"z0,%x,4" % addr)
        m = re.search(r"thread:([0-9a-fp.]+);", stop)
        if m:
            self.cmd(b"Hg" + m.group(1).encode())
        return m.group(1) if m else "?"


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    ap = argparse.ArgumentParser()
    for a in ("qemu", "eg", "snor-user", "li", "nand"):
        ap.add_argument("--" + a, required=True)
    ap.add_argument("--port", type=int, default=41234)
    ap.add_argument("--settle", type=float, default=10)
    a = ap.parse_args()

    li = open(a.li, "rb").read()
    if li[:4] != b"NISI":
        sys.exit(f"{a.li} is not a NISI container")
    units = 0
    for o in range(0x20, 0x60, 0x10):
        start, count = struct.unpack_from("<II", li, o)
        units = max(units, start + count)
    if units * 2048 > len(li) or units >= 0x10000:
        sys.exit(f"NISI table says {units} units, file has {len(li)} bytes")
    if os.path.exists(a.nand):
        os.remove(a.nand)

    log = open(a.nand + ".qemu.log", "w")
    q = subprocess.Popen(
        [
            a.qemu,
            "-machine",
            f"nikon-z63,snor-user={a.snor_user},nand={a.nand},sio-sink=9:8:7",
            "-cpu",
            "cortex-a53",
            "-smp",
            "4",
            "-bios",
            a.eg,
            "-device",
            f"loader,file={a.li},addr=0x{LI_ADDR:x},force-raw=on",
            "-serial",
            "null",
            "-monitor",
            "none",
            "-display",
            "none",
            "-gdb",
            f"tcp:127.0.0.1:{a.port}",
            "-S",
        ],
        stdout=log,
        stderr=log,
    )
    try:
        r = Rsp(a.port)
        r.cmd(b"qSupported:multiprocess+")
        r.cmd(b"?")
        print(f"[*] Waiting for Z5 II STSQNAND breakpoint at {BREAK:#x}...", flush=True)
        th = r.run_to(BREAK)
        head = r.mem(LI_ADDR, 0x60)
        print(f"[*] Hit STSQNAND ({th}); li at {LI_ADDR:#x}: {'intact' if head == li[:0x60] else 'CHANGED'}", flush=True)
        if head != li[:0x60]:
            sys.exit("li copy at 0xa07800000 was overwritten before STSQNAND")
        regs = r.regs()
        r.setreg(0, 0)
        r.setreg(1, units)
        r.setreg(2, LI_ADDR)
        r.setreg(30, BREAK)
        r.setreg(32, WRITE)
        t0 = time.time()
        print(f"[*] Calling Z5 II ANAND write {WRITE:#x}(0, {units}, {LI_ADDR:#x})...", flush=True)
        r.run_to(BREAK)
        result = r.regs()[0] & 0xFFFFFFFF
        print(f"[+] ANAND write returned {result} after {time.time() - t0:.1f}s", flush=True)
        if result != 0:
            sys.exit(f"ANAND write failed with {result}")
        assert r.regs()[31] == regs[31], "stack pointer moved"
        r.send(b"c")
        time.sleep(a.settle)
    finally:
        q.terminate()
        q.wait()
        log.close()

    print(f"[+] Provisioned Z5 II NAND: {a.nand} ({os.path.getsize(a.nand)} bytes, sha256={sha256(a.nand)})")


if __name__ == "__main__":
    main()
