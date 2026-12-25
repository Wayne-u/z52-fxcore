#!/usr/bin/env python3
"""Reusable headless QEMU QMP + GDB + QSD1/QSD2 VFS harness for FXCore targets.

See docs/TESTING.md for usage. Import from the repository root.
"""
from __future__ import annotations

import json
import os
import re
import signal
import socket
import struct
import subprocess
import sys
import time
import zlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from z52patch.target import load_target  # noqa: E402

_TARGET = load_target()
_BUDGETS = _TARGET.budgets
FW_DATA = _TARGET.fw_data

CAVE_CODE_START = _BUDGETS.cave_code_start
CAVE_COPY_END = _BUDGETS.cave_copy_end
DRAM_ALIAS_DELTA = _BUDGETS.dram_alias_delta
STATE_RAM_VA = _BUDGETS.state_ram_va
LOADER_STATE_VA = _BUDGETS.loader_ram_va
MENU_VA = STATE_RAM_VA + 0x60

# QEMU SD mailboxes ("QSD1" single-file & "QSD2" multi-file VFS)
QEMU_STAGING_VA = _BUDGETS.qsd_mailbox_va
QEMU_EXT_PAYLOAD_VA = 0x0A18000000
QEMU_VFS_VA = _BUDGETS.qsd_vfs_va
QEMU_VFS_MAGIC = 0x51534432  # "QSD2"
QEMU_VFS_MAX_FILES = 32
QEMU_VFS_HDR_SIZE = 64
QEMU_VFS_ENTRY_SIZE = 64
QEMU_VFS_DIR_SIZE = QEMU_VFS_HDR_SIZE + QEMU_VFS_MAX_FILES * QEMU_VFS_ENTRY_SIZE  # 2,112 B
QEMU_VFS_PAYLOAD_BASE = 0x0A18200000
QEMU_VFS_ALIGN = 64
QEMU_VFS_FLAG_READY = 1

RUN_DIR = Path(os.environ.get("Z52_RUN_DIR", str(Path.home() / "z52-qemu-build" / "run_z52")))
QEMU_DIR = Path(os.environ.get("Z52_QEMU_DIR", str(Path.home() / "z52-qemu-build" / "qemu-z63")))
QEMU_BIN = QEMU_DIR / "build" / "qemu-system-aarch64"
DEFAULT_USBIP_SOCK = RUN_DIR / "usbip.sock"

LOADER_ST = {
    0x00: "IDLE", 0x01: "OK", 0x02: "NO_FILE", 0x03: "READ_ERR",
    0x04: "BAD_HDR", 0x05: "BAD_ABI", 0x06: "BAD_ID", 0x07: "BAD_CRC",
    0x0E: "INIT_FAIL", 0x0F: "SKIPPED",
}

Region = tuple[int, int, int, int]  # x, y, width, height


def _ptr(words: list[int]) -> int:
    return words[0] | (words[1] << 32)


@dataclass(frozen=True)
class MenuState:
    page: int
    row: int
    count: int
    items_va: int  # shared leaf pages may have different row tables
    events_va: int = 0


@dataclass(frozen=True)
class Frame:
    width: int
    height: int
    rgb: bytes = field(repr=False)

    @classmethod
    def read(cls, ppm: Path) -> Frame:
        with ppm.open("rb") as f:
            if f.readline().strip() != b"P6":
                raise ValueError("Expected P6 screendump")
            line = f.readline()
            while line.startswith(b"#"):
                line = f.readline()
            w, h = map(int, line.split())
            if w <= 0 or h <= 0 or f.readline().strip() != b"255":
                raise ValueError("Invalid PPM dimensions or depth")
            rgb = f.read()
            if len(rgb) != w * h * 3:
                raise ValueError("Incomplete PPM frame")
            return cls(w, h, rgb)

    def pixels(self, region: Region | None = None) -> bytes:
        if region is None:
            return self.rgb
        x, y, w, h = region
        if min(x, y) < 0 or min(w, h) <= 0 or x + w > self.width or y + h > self.height:
            raise ValueError(f"Invalid region {region} for {self.width}x{self.height}")
        stride = self.width * 3
        return b"".join(self.rgb[i * stride + x * 3 : i * stride + (x + w) * 3] for i in range(y, y + h))

    def save(self, png: Path) -> None:
        def chunk(tag: bytes, data: bytes) -> bytes:
            return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

        stride = self.width * 3
        raw = b"".join(b"\x00" + self.rgb[i : i + stride] for i in range(0, len(self.rgb), stride))
        ihdr = struct.pack(">IIBBBBB", self.width, self.height, 8, 2, 0, 0, 0)
        png.parent.mkdir(parents=True, exist_ok=True)
        png.write_bytes(
            b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")
        )


class GdbSession:
    """Minimal QEMU GDB RSP (-s) memory read/write session."""

    def __init__(self, host: str, port: int, timeout: float = 10.0) -> None:
        self.s = socket.create_connection((host, port), timeout=timeout)
        self._buf = b""
        self.s.sendall(b"+")

    def __enter__(self) -> GdbSession:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        try:
            self.send_pkt("D")
        except OSError:
            pass
        finally:
            try:
                self.s.close()
            except OSError:
                pass

    def _recv_pkt(self) -> str:
        while True:
            start = self._buf.find(b"$")
            if start >= 0:
                if start > 0:
                    self._buf = self._buf[start:]
                end = self._buf.find(b"#", 1)
                if end >= 0 and len(self._buf) >= end + 3:
                    body = self._buf[1:end]
                    self._buf = self._buf[end + 3 :]
                    self.s.sendall(b"+")
                    return body.decode(errors="replace")
            elif self._buf:
                # Discard leading '+' / '-' ACK bytes before the next '$' frame.
                self._buf = b""
            chunk = self.s.recv(4096)
            if not chunk:
                return ""
            self._buf += chunk

    def send_pkt(self, payload: str) -> str:
        csum = sum(payload.encode()) & 0xFF
        self.s.sendall(f"${payload}#{csum:02x}".encode())
        return self._recv_pkt()

    def read_bytes(self, addr: int, length: int, chunk_size: int = 1024) -> bytes:
        out = bytearray()
        for off in range(0, length, chunk_size):
            n = min(chunk_size, length - off)
            reply = self.send_pkt(f"m{addr + off:x},{n:x}")
            if not reply or (len(reply) == 3 and reply.startswith("E")):
                raise RuntimeError(f"GDB memory read failed at {addr + off:#x}: {reply!r}")
            piece = bytes.fromhex(reply)
            if len(piece) != n:
                raise RuntimeError(
                    f"GDB short read at {addr + off:#x}: expected {n} B, got {len(piece)} B"
                )
            out.extend(piece)
        return bytes(out)

    def write_bytes(self, addr: int, data: bytes, chunk_size: int = 1024) -> None:
        for off in range(0, len(data), chunk_size):
            piece = data[off : off + chunk_size]
            reply = self.send_pkt(f"M{addr + off:x},{len(piece):x}:{piece.hex()}")
            if reply != "OK":
                raise RuntimeError(f"GDB memory write failed at {addr + off:#x}: {reply!r}")


def gdb_write_u32(host: str, port: int, addr: int, val: int) -> None:
    """Write a little-endian uint32 to guest virtual memory via QEMU GDB RSP (-s)."""
    with GdbSession(host, port) as gdb:
        gdb.write_bytes(addr, val.to_bytes(4, "little"))


class Z52Qmp:
    _STATEFUL_PREFIXES = ("lever=", "mode=", "power=")

    def __init__(self, sock_path: Path, *, timeout: float = 20.0) -> None:
        self.sock_path = Path(sock_path)
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self.s.settimeout(timeout)
            self.s.connect(str(self.sock_path))
            self._buf = b""
            self._recv()
            self.cmd("qmp_capabilities")
        except Exception:
            self.close()
            raise

    def _run_dir(self) -> Path:
        sp = getattr(self, "sock_path", None)
        return sp.parent if isinstance(sp, Path) else RUN_DIR

    @classmethod
    def connect_when_ready(
        cls,
        sock_path: Path,
        *,
        timeout: float = 25.0,
        socket_timeout: float = 20.0,
        proc: subprocess.Popen[Any] | None = None,
        log_path: Path | None = None,
    ) -> Z52Qmp:
        """Wait until QEMU creates and binds qmp.sock, then return a ready Z52Qmp."""
        deadline = time.monotonic() + timeout
        last_err: Exception | None = None
        while True:
            if proc is not None and proc.poll() is not None:
                raise RuntimeError(
                    f"QEMU exited prematurely (rc={proc.returncode}) before QMP ready{_tail_log(log_path)}"
                )
            remaining = deadline - time.monotonic()
            if sock_path.exists() and remaining > 0:
                try:
                    q = cls(sock_path, timeout=max(0.1, min(socket_timeout, remaining)))
                    q.s.settimeout(socket_timeout)
                    return q
                except (OSError, EOFError) as exc:
                    last_err = exc
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"Timed out connecting to QMP socket {sock_path}: {last_err}{_tail_log(log_path)}"
                )
            time.sleep(0.15)

    def close(self) -> None:
        try:
            self.s.close()
        except OSError:
            pass

    def __enter__(self) -> Z52Qmp:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def ensure_running(self, *, timeout: float = 5.0) -> None:
        """Resume QEMU via QMP cont if paused (e.g. after GDB write) and verify running."""
        deadline = time.monotonic() + timeout
        while True:
            st = self.cmd("query-status").get("return", {})
            if st.get("running", False):
                return
            self.cmd("cont")
            if time.monotonic() >= deadline:
                raise TimeoutError(f"QEMU failed to resume running: {st}")
            time.sleep(0.1)

    def _recv(self) -> dict:
        while b"\n" not in self._buf:
            chunk = self.s.recv(4096)
            if not chunk:
                raise EOFError("QMP closed")
            self._buf += chunk
        line, _, self._buf = self._buf.partition(b"\n")
        return json.loads(line.decode())

    def cmd(self, execute: str, arguments: dict | None = None) -> dict:
        msg: dict = {"execute": execute}
        if arguments is not None:
            msg["arguments"] = arguments
        self.s.sendall((json.dumps(msg) + "\n").encode())
        while True:
            r = self._recv()
            if "event" not in r:  # skip async STOP/RESUME/SHUTDOWN events
                if "error" in r:
                    raise RuntimeError(f"{execute}: {r['error']}")
                return r

    def hmp(self, line: str) -> str:
        return self.cmd("human-monitor-command", {"command-line": line}).get("return", "")

    def read_words(self, va: int, count: int) -> list[int]:
        out = self.hmp(f"xp /{count}wx {va:#x}")
        words = [
            int(t, 16)
            for ln in out.splitlines()
            if ":" in ln
            for t in re.findall(r"0x[0-9a-fA-F]+", ln.split(":", 1)[1])
        ]
        if len(words) < count:
            raise RuntimeError(f"Short QMP read at {va:#x}: {out!r}")
        return words[:count]

    def read_bytes(self, va: int, length: int) -> bytes:
        if length <= 0:
            return b""
        aligned = va & ~3
        lead = va - aligned
        nwords = (lead + length + 3) // 4
        words = self.read_words(aligned, nwords)
        raw = b"".join(w.to_bytes(4, "little") for w in words)
        return raw[lead : lead + length]

    def read_i16s(self, va: int, count: int) -> list[int]:
        out = self.hmp(f"xp /{count}hd {va:#x}")
        vals: list[int] = []
        for line in out.splitlines():
            if ":" not in line:
                continue
            rhs = line.split(":", 1)[1]
            for tok in re.findall(r"-?\d+", rhs):
                v = int(tok)
                vals.append(v - 65536 if v >= 32768 else v)
        return vals[:count]

    def read_u16s(self, va: int, count: int) -> list[int]:
        out = self.hmp(f"xp /{count}hu {va:#x}")
        vals: list[int] = []
        for line in out.splitlines():
            if ":" not in line:
                continue
            rhs = line.split(":", 1)[1]
            vals.extend(int(tok) for tok in re.findall(r"\d+", rhs))
        return vals[:count]

    def set_mcu(self, token: str, *, settle: float = 0.35) -> None:
        """Set a stateful MCU control (lever=photo|video, mode=*, power=*) without clearing."""
        self.cmd("qom-set", {"path": "/machine", "property": "mcu-keys", "value": token})
        if settle > 0:
            time.sleep(settle)

    def key(self, name: str, count: int = 1, hold: float = 0.36, delay: float = 0.25) -> None:
        if any(name.startswith(p) for p in self._STATEFUL_PREFIXES):
            raise ValueError(
                f"Stateful MCU token {name!r} must not be cleared via key(); use set_mcu({name!r}) instead"
            )
        for _ in range(count):
            self.cmd("qom-set", {"path": "/machine", "property": "mcu-keys", "value": name})
            try:
                time.sleep(hold)
            finally:
                self.cmd("qom-set", {"path": "/machine", "property": "mcu-keys", "value": ""})
            time.sleep(delay)

    def _capture(self) -> Frame:
        ppm = self._run_dir() / "live_snap.ppm"
        ppm.unlink(missing_ok=True)
        self.cmd("screendump", {"filename": str(ppm)})
        return Frame.read(ppm)

    def snap(self, out_png: Path, wait: float = 0.45) -> None:
        time.sleep(wait)
        self._capture().save(out_png)

    def menu_state(self) -> MenuState | None:
        """Read the top window, not a cached parent or the last custom selection."""
        def ram(va: int, count: int) -> list[int] | None:
            if va % 4 or not FW_DATA.SYS_PA_BASE <= va <= FW_DATA.SYS_PA_LIMIT - count * 4:
                return None
            return self.read_words(va, count)

        if self.read_words(FW_DATA.DISP_VA_STATE_VA, 1)[0] != 2:
            return None
        stack = _ptr(self.read_words(FW_DATA.UI_STACK_PTR_VA, 2))
        header = ram(stack, 6)
        if not header:
            return None
        stride, capacity, depth = header[:3]
        if stride != 8 or not 0 < depth <= capacity <= 256:
            return None
        top = ram(_ptr(header[4:]) + stride * (depth - 1), 2)
        window = ram(_ptr(top), 23) if top else None
        if not window:
            return None
        desc = ram(_ptr(window[20:]), 9)
        if not desc:
            return None
        row = (window[12] >> 16) + (window[22] & 0xFFFF)
        count = desc[8] & 0xFFFF
        if row >= count:
            return None
        return MenuState(window[0] >> 16, row, count, _ptr(desc[4:]), _ptr(desc[6:]))

    def _wait_menu(self, page: int, row: int | None, timeout: float) -> MenuState:
        deadline = time.monotonic() + timeout
        previous = None
        while True:
            state = self.menu_state()
            if state and state.page == page and (row is None or state.row == row) and state == previous:
                return state
            previous = state
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Expected page={page:#x} row={row}, last={state}")
            time.sleep(0.12)

    def wait_menu_page(self, page: int, timeout: float = 12) -> MenuState:
        return self._wait_menu(page, None, timeout)

    def wait_cursor(self, page: int, row: int, timeout: float = 12) -> MenuState:
        return self._wait_menu(page, row, timeout)

    def wait_screen_stable(
        self, out_png: Path | None = None, *, region: Region | None = None,
        before: Frame | None = None, verify: Callable[[], bool] | None = None,
        timeout: float = 12, samples: int = 3, interval: float = 0.25,
    ) -> Frame:
        """Require consecutive equal RGB samples after a verified change. Save that exact frame."""
        if samples < 2 or interval <= 0 or timeout <= 0:
            raise ValueError("Need >=2 samples, positive interval and timeout")
        baseline = before.pixels(region) if before else None
        deadline = time.monotonic() + timeout
        last = None
        streak = 0
        while True:
            frame = self._capture()
            pixels = frame.pixels(region)
            ready = verify is None or verify()
            if ready and pixels != baseline:
                streak = streak + 1 if pixels == last else 1
                if streak >= samples:
                    if out_png:
                        frame.save(out_png)
                    return frame
            else:
                streak = 0
            last = pixels
            if time.monotonic() >= deadline:
                diagnostic = out_png.with_suffix(".timeout.png") if out_png else self._run_dir() / "last_timeout.png"
                frame.save(diagnostic)
                raise TimeoutError(
                    f"ready={ready}, changed={pixels != baseline}, stable={streak}/{samples}, "
                    f"menu={self.menu_state()}, last frame={diagnostic}"
                )
            time.sleep(interval)

    def press_and_verify(
        self, key: str, verify: Callable[[], bool], *, out_png: Path | None = None,
        region: Region | None = None, timeout: float = 12, hold: float = 0.38,
    ) -> Frame:
        """Press once. A delayed OK, toggle or save must never be replayed automatically."""
        if verify():
            raise ValueError(f"{key}: postcondition already true before keypress")
        if timeout <= 0 or hold <= 0:
            raise ValueError("Timeout and hold must be positive")
        before = self._capture()
        before.pixels(region)
        self.key(key, hold=hold, delay=0.32)
        try:
            return self.wait_screen_stable(
                out_png, before=before, verify=verify, region=region, timeout=timeout
            )
        except TimeoutError as exc:
            raise TimeoutError(f"{key} sent once: {exc}") from exc

    def _check_right(self, state: MenuState, expected: int) -> None:
        def _pa(va: int) -> int:
            if CAVE_CODE_START <= va < CAVE_COPY_END:
                return va + DRAM_ALIAS_DELTA
            return va

        table = _ptr(self.read_words(_pa(state.events_va + state.row * 8), 2)) if state.events_va else 0
        if table:
            for i in range(32):
                event = self.read_words(_pa(table + i * 32), 8)
                if event[0] == 0x3F7:
                    break
                if event[0] == 0x2B2:
                    target = _ptr(event[6:])
                    if target == expected and target not in (0x6E2, 0x6E3):
                        return
                    raise ValueError(f"Right at {state} leads to {target:#x}, expected {expected:#x}")
        raise ValueError(f"No verified Right transition at {state}")

    def navigate_menu(
        self, path: Sequence[tuple[int, int | None]], *, out_png: Path | None = None,
        timeout: float = 12, max_steps: int = 100,
    ) -> MenuState:
        """Starting on the first page, move to each absolute row. Right enters the next page only."""
        if not path or any(row is None for _, row in path[:-1]):
            raise ValueError("Supply (page, row) steps. Only the final row may be None")
        state = self.wait_menu_page(path[0][0], timeout)
        steps = 0

        def move(key: str, page: int, row: int | None) -> MenuState:
            nonlocal steps
            if steps >= max_steps or self.menu_state() != state:
                raise RuntimeError(f"Navigation interrupted before {key}, expected {state}, steps={steps}")
            steps += 1

            def reached() -> bool:
                current = self.menu_state()
                if not current or current.page != page:
                    return False
                if row is None:
                    return True
                if current.items_va != state.items_va:
                    return False
                if key == "down":
                    return state.row < current.row <= row
                return row <= current.row < state.row

            self.press_and_verify(key, reached, timeout=timeout)
            return self.wait_menu_page(page, timeout)

        for index, (page, target) in enumerate(path):
            if index:
                self._check_right(state, page)
                state = move("right", page, None)
            if target is None:
                break
            if not 0 <= target < state.count:
                raise ValueError(f"Row {target} outside {state}")
            while state.row != target:
                state = move("down" if state.row < target else "up", page, target)
        self.wait_screen_stable(out_png, verify=lambda: self.menu_state() == state, timeout=timeout)
        return state

    def wait_liveview(
        self, mode: int | None = None, *, timeout: float = 15, counter_va: int | None = None
    ) -> int:
        """Observe two frame changes in the requested mode, even on a static test chart."""
        if mode not in (None, 0, 1):
            raise ValueError("mode must be 0 (photo), 1 (video) or None")
        deadline = time.monotonic() + timeout
        previous = None
        changes = 0
        while True:
            shoot = self.read_words(FW_DATA.SHOOT_MODE_VA, 1)[0]
            display = self.read_words(FW_DATA.DISP_VA_STATE_VA, 1)[0]
            sample = None
            if display <= 1 and shoot in (0, 1) and mode in (None, shoot):
                if counter_va is not None:
                    sample = (shoot, counter_va, self.read_words(counter_va, 1)[0])
                else:
                    for base in (FW_DATA.DISP1_BASE, FW_DATA.DISP0_BASE):
                        if self.read_words(base + FW_DATA.DISP_DIRECT_CTRL, 1)[0] & 3 == 3:
                            y = _ptr(self.read_words(base + FW_DATA.DISP_DIRECT_Y, 2))
                            if y:
                                sample = (shoot, base, y)
                                break
            if not sample or not previous or sample[:2] != previous[:2]:
                changes = 0
            elif sample != previous:
                changes += 1
                if changes >= 2:
                    return shoot
            previous = sample
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"LiveView expected={mode}, mode={shoot}, display={display}, "
                    f"sample={sample}, changes={changes}"
                )
            time.sleep(0.10)

    def ok_and_wait_parent(self, timeout: float = 6.0) -> bool:
        before = self.read_words(MENU_VA, 1)[0]
        self.key("ok", 1, hold=0.38, delay=0.30)
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            if self.read_words(MENU_VA, 1)[0] > before:
                time.sleep(0.40)
                return True
            time.sleep(0.15)
        return False

    def wait_loader(self, expect: str, timeout: float = 35.0) -> dict:
        t0 = time.monotonic()
        st: dict = {}
        while time.monotonic() - t0 < timeout:
            if not self.cmd("query-status").get("return", {}).get("running", True):
                self.cmd("cont")
            w = self.read_words(LOADER_STATE_VA, 14)
            st = {
                "loaded": bool(w[2]),
                "tick_cnt": w[7],
                "hook_cnt": w[8],
                "status": LOADER_ST.get(w[11], hex(w[11])),
                "probe_ticks": w[12],
                "done": bool(w[13]),
            }
            if st["status"] == expect:
                return st
            time.sleep(0.4)
        raise TimeoutError(f"Loader did not reach {expect}: {st}")


def qmp_try_cont(sock_path: Path, timeout: float = 0.8) -> bool:
    """Best-effort QMP `cont` after a standalone GDB write so QEMU never stays paused."""
    if not sock_path.exists():
        return False
    try:
        with Z52Qmp(sock_path, timeout=timeout) as qmp:
            st = qmp.cmd("query-status").get("return", {})
            if not st.get("running", True):
                qmp.cmd("cont")
        return True
    except (OSError, TimeoutError, EOFError, json.JSONDecodeError, ValueError, RuntimeError):
        return False


def normalize_vfs_rel_path(rel_path: str) -> str:
    """Normalize a relative SD path to backslash-separated ASCII (<= 47 chars)."""
    norm = rel_path.replace("/", "\\").strip()
    while norm.startswith("\\"):
        norm = norm[1:]
    while "\\\\" in norm:
        norm = norm.replace("\\\\", "\\")
    if not norm:
        raise ValueError("Empty VFS relative path")
    encoded = norm.encode("ascii")
    if len(encoded) > 47:
        raise ValueError(f"VFS relative path too long (>47 bytes): {norm!r}")
    return norm


_VFS_DIR_SPECS: tuple[tuple[str, tuple[str, ...], bool], ...] = (
    ("Z52/LIB/PHOTO", (".ZPL",), True),
    ("Z52/LIB/VIDEO", (".ZVL",), True),
    ("Z52/LIB/SOUND", (".ZSM",), True),
    ("IMPORT/PHOTO", (".CUBE",), False),
    ("IMPORT/VIDEO", (".CUBE",), False),
    ("IMPORT/SOUND", (".WAV",), False),
)


def collect_vfs_dir_files(sd_root: Path) -> list[tuple[str, Path]]:
    """Discover managed library assets (`Z52/LIB/*`) and import assets (`IMPORT/{PHOTO,VIDEO,SOUND}`)."""
    root = Path(sd_root)
    if not root.is_dir():
        raise FileNotFoundError(f"SD root directory not found: {root}")

    found: list[tuple[str, Path]] = []
    seen: set[str] = set()

    for rel_dir, suffixes, upper_name in _VFS_DIR_SPECS:
        cand_dir = root.joinpath(*rel_dir.split("/"))
        if not cand_dir.is_dir():
            for p in root.rglob("*"):
                if p.is_dir() and p.relative_to(root).as_posix().upper() == rel_dir:
                    cand_dir = p
                    break
        if cand_dir.is_dir():
            rel_prefix = rel_dir.replace("/", "\\")
            for f in sorted(cand_dir.iterdir(), key=lambda x: x.name.upper()):
                if f.is_file() and f.suffix.upper() in suffixes:
                    fname = f.name.upper() if upper_name else f.name
                    rel = normalize_vfs_rel_path(f"{rel_prefix}\\{fname}")
                    if rel.upper() not in seen:
                        seen.add(rel.upper())
                        found.append((rel, f))
    return found


def build_qsd2_image(
    files: list[tuple[str, bytes]],
    generation: int,
    payload_base: int = QEMU_VFS_PAYLOAD_BASE,
) -> tuple[bytes, bytes, list[dict[str, Any]]]:
    """Build the 2,112-byte QSD2 directory blob and 64B-aligned packed payload blob."""
    if len(files) > QEMU_VFS_MAX_FILES:
        raise ValueError(f"Too many VFS files ({len(files)} > {QEMU_VFS_MAX_FILES})")
    if payload_base % QEMU_VFS_ALIGN != 0:
        raise ValueError(f"payload_base must be {QEMU_VFS_ALIGN}B-aligned: {payload_base:#x}")

    payload_buf = bytearray()
    entries_buf = bytearray()
    manifest: list[dict[str, Any]] = []

    for rel_raw, data in files:
        norm = normalize_vfs_rel_path(rel_raw)
        rel_bytes = norm.encode("ascii")
        rel_padded = rel_bytes + bytes(48 - len(rel_bytes))

        if data:
            pad = (-len(payload_buf)) & (QEMU_VFS_ALIGN - 1)
            if pad:
                payload_buf.extend(bytes(pad))
            p_va = payload_base + len(payload_buf)
            payload_buf.extend(data)
        else:
            p_va = 0

        entries_buf.extend(struct.pack("<QII48s", p_va, len(data), QEMU_VFS_FLAG_READY, rel_padded))
        manifest.append({
            "rel_path": norm,
            "payload_va": hex(p_va),
            "size": len(data),
            "crc32": f"{(zlib.crc32(data) & 0xFFFFFFFF):#010x}",
        })

    remaining = QEMU_VFS_MAX_FILES - len(files)
    entries_buf.extend(bytes(remaining * QEMU_VFS_ENTRY_SIZE))

    magic = QEMU_VFS_MAGIC if files else 0
    hdr = struct.pack("<16I", magic, len(files), generation & 0xFFFFFFFF, *([0] * 13))
    dir_blob = hdr + bytes(entries_buf)
    assert len(dir_blob) == QEMU_VFS_DIR_SIZE
    return dir_blob, bytes(payload_buf), manifest


def vfs_stage_files(
    file_specs: Mapping[str, Path | bytes] | Sequence[tuple[str, Path | bytes]],
    *,
    host: str = "127.0.0.1",
    port: int = 1234,
    generation: int | None = None,
    payload_base: int = QEMU_VFS_PAYLOAD_BASE,
    qmp: Z52Qmp | None = None,
) -> dict[str, Any]:
    """Stage multiple files into QEMU 'QSD2' VFS in ONE atomic GDB session."""
    items = file_specs.items() if isinstance(file_specs, Mapping) else file_specs
    loaded: list[tuple[str, bytes]] = []
    for rel_path, src in items:
        data = src if isinstance(src, (bytes, bytearray)) else Path(src).read_bytes()
        loaded.append((rel_path, bytes(data)))

    with GdbSession(host, port) as gdb:
        if generation is None:
            cur_hdr = gdb.read_bytes(QEMU_VFS_VA, 12)
            cur_magic, _cur_cnt, cur_gen = struct.unpack("<III", cur_hdr)
            if cur_magic == QEMU_VFS_MAGIC:
                generation = ((cur_gen + 1) & 0xFFFFFFFF) or 1
            else:
                generation = 1

        dir_blob, payload_blob, manifest = build_qsd2_image(
            loaded, generation=generation, payload_base=payload_base
        )
        if payload_blob:
            gdb.write_bytes(payload_base, payload_blob)
        gdb.write_bytes(QEMU_VFS_VA + QEMU_VFS_HDR_SIZE, dir_blob[QEMU_VFS_HDR_SIZE:])
        gdb.write_bytes(QEMU_VFS_VA, dir_blob[:QEMU_VFS_HDR_SIZE])

    if qmp is not None:
        time.sleep(0.05)
        qmp.ensure_running()

    return {
        "vfs_va": hex(QEMU_VFS_VA),
        "payload_base": hex(payload_base),
        "generation": generation,
        "count": len(loaded),
        "total_payload_bytes": len(payload_blob),
        "files": manifest,
    }


def inject_mailbox(
    rel_path: bytes,
    payload: bytes,
    gdb_port: int = 1234,
    *,
    qmp: Z52Qmp | None = None,
) -> None:
    """Write payload + QSD1 header + re-arm done=0 in ONE atomic GDB session."""
    payload_va = 0 if len(payload) <= 0xFFC0 else QEMU_EXT_PAYLOAD_VA
    dst_va = (QEMU_STAGING_VA + 64) if payload_va == 0 else payload_va
    rel = rel_path + bytes(32 - len(rel_path))
    hdr = struct.pack("<IIIIQQ32s", 0x51534431, 1, len(payload), 0, payload_va, 0, rel)
    with GdbSession("127.0.0.1", gdb_port) as gdb:
        if payload:
            gdb.write_bytes(dst_va, payload)
        gdb.write_bytes(QEMU_STAGING_VA, hdr)
        gdb.write_bytes(LOADER_STATE_VA + 0x34, (0).to_bytes(4, "little"))
    if qmp is not None:
        time.sleep(0.05)
        qmp.ensure_running()


def _tail_log(log_path: Path | None, lines: int = 20) -> str:
    if log_path is None or not log_path.is_file():
        return ""
    try:
        tail = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:]
    except OSError:
        return ""
    if not tail:
        return ""
    return f"\n--- {log_path} (last {len(tail)} lines) ---\n" + "\n".join(tail)


def wait_usbip_socket(
    sock_path: Path = DEFAULT_USBIP_SOCK,
    *,
    timeout: float = 20.0,
    proc: subprocess.Popen[Any] | None = None,
    log_path: Path | None = None,
) -> Path:
    """Wait until QEMU binds its USB/IP unix socket."""
    deadline = time.monotonic() + timeout
    while not sock_path.exists():
        if proc is not None and proc.poll() is not None:
            raise RuntimeError(
                f"QEMU exited prematurely (rc={proc.returncode}) before USB/IP socket ready{_tail_log(log_path)}"
            )
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Timed out waiting for USB/IP socket {sock_path}{_tail_log(log_path)}")
        time.sleep(0.15)
    return sock_path


class QemuSession:
    """Context manager launching headless QEMU (`run_z52.sh`) with QMP, optional USB/IP, and clean teardown."""

    def __init__(
        self,
        fw_path: Path,
        *,
        log_path: Path,
        usbip_sock: Path | None = None,
        qmp_sock: Path | None = None,
        gdb_port: int | None = 1234,
        extra_args: Sequence[str] = (),
        wait_liveview_mode: int | None = 0,
        qmp_timeout: float = 30.0,
        liveview_timeout: float = 35.0,
        boot_retries: int = 1,
    ) -> None:
        if boot_retries < 0:
            raise ValueError("boot_retries must be >= 0")
        self.fw_path = Path(fw_path)
        self.log_path = Path(log_path)
        self.usbip_sock = usbip_sock
        self.qmp_sock = qmp_sock or (RUN_DIR / "qmp.sock")
        self.gdb_port = gdb_port
        self.extra_args = list(extra_args)
        self.wait_liveview_mode = wait_liveview_mode
        self.qmp_timeout = qmp_timeout
        self.liveview_timeout = liveview_timeout
        self.boot_retries = boot_retries
        self._log_fh: Any = None
        self.proc: subprocess.Popen[bytes] | None = None
        self.qmp: Z52Qmp | None = None

    def __enter__(self) -> QemuSession:
        RUN_DIR.mkdir(parents=True, exist_ok=True)
        self.qmp_sock.parent.mkdir(parents=True, exist_ok=True)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)

        cmd = [str(ROOT / "qemu" / "run_z52.sh"), "--fw", str(self.fw_path)]
        if self.usbip_sock is not None:
            cmd.extend(["--usbip", str(self.usbip_sock)])
        cmd.extend(["-display", "none"])
        if self.gdb_port is not None:
            cmd.extend(["-gdb", f"tcp::{self.gdb_port}"])
        cmd.extend(self.extra_args)

        for attempt in range(self.boot_retries + 1):
            self.qmp_sock.unlink(missing_ok=True)
            if self.usbip_sock is not None:
                self.usbip_sock.unlink(missing_ok=True)

            self._log_fh = self.log_path.open("wb")
            try:
                self.proc = subprocess.Popen(
                    cmd,
                    stdout=self._log_fh,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
                self.qmp = Z52Qmp.connect_when_ready(
                    self.qmp_sock,
                    timeout=self.qmp_timeout,
                    proc=self.proc,
                    log_path=self.log_path,
                )
                if self.usbip_sock is not None:
                    wait_usbip_socket(
                        self.usbip_sock,
                        timeout=20.0,
                        proc=self.proc,
                        log_path=self.log_path,
                    )
                if self.wait_liveview_mode is not None:
                    self.qmp.wait_liveview(mode=self.wait_liveview_mode, timeout=self.liveview_timeout)
                return self
            except TimeoutError:
                self.__exit__(None, None, None)
                if attempt >= self.boot_retries:
                    raise
            except BaseException:
                self.__exit__(None, None, None)
                raise
        raise AssertionError("unreachable")

    def __exit__(self, *_exc: object) -> None:
        if self.qmp is not None:
            try:
                self.qmp.cmd("quit")
            except Exception:
                pass
            self.qmp.close()
            self.qmp = None
        if self.proc is not None:
            pid = self.proc.pid
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                for sig, wait_s in ((signal.SIGTERM, 3), (signal.SIGKILL, 2)):
                    try:
                        os.killpg(pid, sig)
                    except ProcessLookupError:
                        break
                    except PermissionError:
                        if sig == signal.SIGTERM:
                            self.proc.terminate()
                        else:
                            self.proc.kill()
                    try:
                        self.proc.wait(timeout=wait_s)
                        break
                    except subprocess.TimeoutExpired:
                        pass
            finally:
                # Reap any remaining children in the session process group (e.g. stderr grep filter).
                try:
                    os.killpg(pid, signal.SIGTERM)
                except (ProcessLookupError, PermissionError):
                    pass
            self.proc = None
        if self._log_fh is not None:
            self._log_fh.close()
            self._log_fh = None
