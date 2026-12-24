"""Standard AArch64 GDB Remote Serial Protocol (RSP) Live-Inspection Stub over FXP2.

Allows standard `gdb-multiarch`, IDA Pro, Ghidra, LLDB, and VSCode debuggers to
connect via `target remote 127.0.0.1:<port>` directly to a live Nikon Z5 II (C1.20)
or QEMU USB/IP instance over FXP2 USB/PTP.

Design (Non-Halting Live Inspection + Snapshot Replay):
  - Never halts the live camera CPU (avoids USB disconnect & hardware WDT reset).
  - Exposes standard AArch64 `target.xml` (`x0..x30, sp, pc, cpsr`), `QStartNoAckMode`,
    full RTOS multi-thread list (`qfThreadInfo`/`qThreadExtraInfo`), per-thread TCB
    registers & stack frames (`g`/`p`/`m`), and `monitor` (`qRcmd`) commands.
  - Maps standard GDB hardware execution breakpoints (`Z1`) to 6-slot 3-core
    `DBGBVR0..5` and hardware watchpoints (`Z2/Z3/Z4`) to 4-slot 3-core `DBGWVR0..3`.
  - On `c` / `vCont;c`, polls the camera for live BP/WP hits while listening for
    `Ctrl-C` (`\\x03`). When a hit arrives, switches the register view to the exact
    captured 31-GPR + SP + PC + SPSR hit snapshot and emits a standard `T05` stop
    reply so GDB / IDA jumps straight to the hit instruction with full registers!
  - Memory writes (`M`/`X`) are rejected (`E01`) unless `--allow-write` is passed;
    camera-side NOR Flash write prohibition remains enforced unconditionally.
  - Detach (`D`) or socket close automatically disarms all session BP/WP slots.
"""
from __future__ import annotations

import select
import socket
import struct
import sys
import time
from pathlib import Path

from z52patch.target import TargetProfile, Z52_C120_PROFILE
from z52patch.slots import LOADER_SLOT_BY_ID

from .analysis import (
    SymbolTable,
    disassemble_aarch64,
    format_crash_line,
    format_dbg_snap_lines,
    format_probe_list_lines,
    format_status_line,
    format_sysregs_line,
    format_trace_status_line,
    format_wp_state_lines,
    reconstruct_call_tree,
)
from .fxp2 import Fxp2Client
from .proto import (
    DebugHitSnapshot,
    Fxp2Error,
    RtosTaskInfo,
)
from .rtos import format_task_stack_lines
from .sd import SdCardError, SdCardFs
from .transport import PtpError

AARCH64_TARGET_XML = """<?xml version="1.0"?>
<!DOCTYPE target SYSTEM "gdb-target.dtd">
<target version="1.0">
  <architecture>aarch64</architecture>
  <feature name="org.gnu.gdb.aarch64.core">
    <reg name="x0" bitsize="64"/>
    <reg name="x1" bitsize="64"/>
    <reg name="x2" bitsize="64"/>
    <reg name="x3" bitsize="64"/>
    <reg name="x4" bitsize="64"/>
    <reg name="x5" bitsize="64"/>
    <reg name="x6" bitsize="64"/>
    <reg name="x7" bitsize="64"/>
    <reg name="x8" bitsize="64"/>
    <reg name="x9" bitsize="64"/>
    <reg name="x10" bitsize="64"/>
    <reg name="x11" bitsize="64"/>
    <reg name="x12" bitsize="64"/>
    <reg name="x13" bitsize="64"/>
    <reg name="x14" bitsize="64"/>
    <reg name="x15" bitsize="64"/>
    <reg name="x16" bitsize="64"/>
    <reg name="x17" bitsize="64"/>
    <reg name="x18" bitsize="64"/>
    <reg name="x19" bitsize="64"/>
    <reg name="x20" bitsize="64"/>
    <reg name="x21" bitsize="64"/>
    <reg name="x22" bitsize="64"/>
    <reg name="x23" bitsize="64"/>
    <reg name="x24" bitsize="64"/>
    <reg name="x25" bitsize="64"/>
    <reg name="x26" bitsize="64"/>
    <reg name="x27" bitsize="64"/>
    <reg name="x28" bitsize="64"/>
    <reg name="x29" bitsize="64"/>
    <reg name="x30" bitsize="64"/>
    <reg name="sp" bitsize="64" type="data_ptr"/>
    <reg name="pc" bitsize="64" type="code_ptr"/>
    <reg name="cpsr" bitsize="32"/>
  </feature>
</target>
"""


def rsp_checksum(payload: bytes) -> int:
    return sum(payload) & 0xFF


def rsp_encode_packet(payload: bytes | str) -> bytes:
    raw = payload.encode("ascii") if isinstance(payload, str) else payload
    return b"$" + raw + f"#{rsp_checksum(raw):02x}".encode("ascii")


def rsp_escape_binary(data: bytes) -> bytes:
    out = bytearray()
    for b in data:
        if b in (0x23, 0x24, 0x2A, 0x7D):  # '#', '$', '*', '}'
            out.append(0x7D)
            out.append(b ^ 0x20)
        else:
            out.append(b)
    return bytes(out)


def rsp_unescape_binary(data: bytes) -> bytes:
    out = bytearray()
    i = 0
    while i < len(data):
        if data[i] == 0x7D and i + 1 < len(data):
            out.append(data[i + 1] ^ 0x20)
            i += 2
        else:
            out.append(data[i])
            i += 1
    return bytes(out)


class GdbRspSession:
    """Protocol handler for one connected GDB/IDA/Ghidra client."""

    def __init__(
        self,
        client: Fxp2Client,
        conn: socket.socket,
        *,
        allow_write: bool = False,
        syms: SymbolTable | None = None,
        poll_interval: float = 0.04,
        initial_tasks: list[RtosTaskInfo] | None = None,
    ) -> None:
        self.client = client
        self.target: TargetProfile = getattr(client, "target", None) or Z52_C120_PROFILE
        self.sd = SdCardFs(client, target=self.target)
        self.conn = conn
        self.allow_write = allow_write
        self.syms = syms or SymbolTable(target=self.target)
        self.poll_interval = poll_interval
        self.no_ack = False
        self._rx_buf = bytearray()

        # Thread cache & active selection (avoid blocking before initial RSP handshake!)
        self.tasks: dict[int, RtosTaskInfo] = {}
        self.thread_ids: list[int] = [1]
        self.cur_tid: int = 1
        self._thread_cursor: int = 0
        self._threads_loaded: bool = False

        # Active hit snapshot overlay (None -> live thread inspection)
        self.active_snap: DebugHitSnapshot | None = None
        self._snap_pc_override: int | None = None
        self._pending_wp_step: bool = False
        self.last_hit_seq: int = 0
        self._thread_reg_cache: dict[int, tuple[list[int], int, int, int]] = {}

        # Hardware BP (0..5), WP (0..3), and Hot-Probe IDs owned by this GDB session
        self.bp_slots: dict[int, int] = {}  # addr -> slot (0..5)
        self.wp_slots: dict[tuple[int, int, str], int] = {}  # (addr, width, mode) -> slot (0..3)
        self.probe_ids: set[int] = set()

        if initial_tasks is not None:
            self._apply_tasks(initial_tasks)
        try:
            self.last_hit_seq = self.client.dbg_snap().hit_seq
        except Exception:
            self.last_hit_seq = 0

    def _apply_tasks(self, tlist: list[RtosTaskInfo]) -> None:
        self._thread_reg_cache.clear()
        self._threads_loaded = True
        if tlist:
            self.tasks = {t.tid: t for t in tlist}
            self.thread_ids = [t.tid for t in tlist]
            if self.cur_tid not in self.tasks:
                self.cur_tid = self.thread_ids[0]
        else:
            self.tasks = {}
            self.thread_ids = [1]
            self.cur_tid = 1

    def _ensure_threads(self) -> None:
        if not self._threads_loaded:
            self._refresh_threads()

    def _refresh_threads(self) -> None:
        try:
            tlist = self.client.read_tasks()
        except Exception:
            tlist = []
        self._apply_tasks(tlist)

    def _send(self, payload: bytes | str) -> None:
        self.conn.sendall(rsp_encode_packet(payload))

    def _send_console(self, text: str) -> None:
        """Send GDB console output packet (`O<hex>`)."""
        if not text.endswith("\n"):
            text += "\n"
        self._send("O" + text.encode("utf-8", "replace").hex())

    def _recv_packet(self) -> bytes | None:
        """Read one RSP packet payload (or b'\\x03' on Ctrl-C, or None on EOF)."""
        while True:
            # Strip leading ACKs/NAKs
            while self._rx_buf and self._rx_buf[0] in (0x2B, 0x2D):  # '+', '-'
                del self._rx_buf[0]
            if self._rx_buf and self._rx_buf[0] == 0x03:
                del self._rx_buf[0]
                return b"\x03"
            start = self._rx_buf.find(b"$")
            if start > 0:
                del self._rx_buf[:start]
                start = 0
            if start == 0:
                end = self._rx_buf.find(b"#", 1)
                if end != -1 and len(self._rx_buf) >= end + 3:
                    payload = bytes(self._rx_buf[1:end])
                    chk_hex = bytes(self._rx_buf[end + 1 : end + 3])
                    del self._rx_buf[: end + 3]
                    try:
                        want = int(chk_hex, 16)
                    except ValueError:
                        want = -1
                    if want == rsp_checksum(payload):
                        if not self.no_ack:
                            self.conn.sendall(b"+")
                        return payload
                    if not self.no_ack:
                        self.conn.sendall(b"-")
                    continue
            chunk = self.conn.recv(4096)
            if not chunk:
                return None
            self._rx_buf.extend(chunk)

    def _mem_read_arbitrary(self, va: int, length: int) -> bytes:
        """Read any VA/length by splitting unaligned edges across 1/2/4/8-byte aligned FXP2 reads."""
        if length <= 0:
            return b""
        out = bytearray()
        cur = va
        rem = length
        while rem > 0:
            if (cur & 7) == 0 and rem >= 8:
                n = min(rem & ~7, 3968)
                out.extend(self.client.mem_read(cur, n, width=8))
            elif (cur & 3) == 0 and rem >= 4:
                n = min(rem & ~3, 3968)
                out.extend(self.client.mem_read(cur, n, width=4))
            elif (cur & 1) == 0 and rem >= 2:
                n = min(rem & ~1, 3968)
                out.extend(self.client.mem_read(cur, n, width=2))
            else:
                n = min(rem, 4 - (cur & 3)) if (cur & 3) else 1
                out.extend(self.client.mem_read(cur, n, width=1))
            cur += n
            rem -= n
        return bytes(out)

    def _mem_write_arbitrary(self, va: int, data: bytes) -> None:
        if not data:
            return
        self.client.unlock_write()
        try:
            cur = va
            off = 0
            rem = len(data)
            while rem > 0:
                if (cur & 7) == 0 and rem >= 8:
                    n = min(rem & ~7, 1920)
                    self.client.mem_write(cur, data[off : off + n], width=8)
                elif (cur & 3) == 0 and rem >= 4:
                    n = min(rem & ~3, 1920)
                    self.client.mem_write(cur, data[off : off + n], width=4)
                elif (cur & 1) == 0 and rem >= 2:
                    n = min(rem & ~1, 1920)
                    self.client.mem_write(cur, data[off : off + n], width=2)
                else:
                    n = 1
                    self.client.mem_write(cur, data[off : off + n], width=1)
                cur += n
                off += n
                rem -= n
        finally:
            try:
                self.client.lock_write()
            except Exception:
                pass

    def _build_regs(self) -> tuple[list[int], int, int, int]:
        """Return `(x0..x30 (31 ints), sp, pc, cpsr)` for active hit snapshot or selected RTOS thread."""
        if self.active_snap is not None:
            sn = self.active_snap
            pc = self._snap_pc_override if self._snap_pc_override is not None else sn.elr_el1
            return (list(sn.regs[:31]), sn.sp, pc, sn.spsr_el1 & 0xFFFFFFFF)
        cached = self._thread_reg_cache.get(self.cur_tid)
        if cached is not None:
            return (list(cached[0]), cached[1], cached[2], cached[3])
        regs = [0] * 31
        sp = 0
        pc = 0
        cpsr = 0x00000004  # EL1t
        if self.cur_tid in self.tasks:
            t = self.tasks[self.cur_tid]
            code_floor = self.target.base_va
            if t.saved_sp != 0 or t.saved_pc != 0:
                sp = t.saved_sp if t.saved_sp > 0x10000 else t.stack_va + t.stack_size
                pc = t.saved_pc if t.saved_pc >= code_floor else t.entry
            elif t.entry == 0 and t.stack_va == 0:
                sp = 0
                pc = 0
            else:
                try:
                    info = self.client.read_task_stack(self.cur_tid, max_frames=8)
                    sp = info.saved_sp if info.saved_sp > 0x10000 else info.task.stack_va + info.task.stack_size
                    pc = info.saved_pc if info.saved_pc >= code_floor else (
                        info.backtrace[0] if info.backtrace else info.task.entry
                    )
                    if len(info.backtrace) >= 2:
                        regs[30] = info.backtrace[1]
                    elif info.backtrace:
                        regs[30] = info.backtrace[0]
                except Exception:
                    sp = t.stack_va + t.stack_size
                    pc = t.entry
        self._thread_reg_cache[self.cur_tid] = (list(regs), sp, pc, cpsr)
        return (regs, sp, pc, cpsr)

    def _encode_all_regs_hex(self) -> str:
        regs, sp, pc, cpsr = self._build_regs()
        blob = struct.pack("<33QI", *regs, sp, pc, cpsr & 0xFFFFFFFF)
        return blob.hex()

    def _encode_single_reg_hex(self, regno: int) -> str:
        regs, sp, pc, cpsr = self._build_regs()
        if 0 <= regno <= 30:
            return struct.pack("<Q", regs[regno]).hex()
        if regno == 31:
            return struct.pack("<Q", sp).hex()
        if regno == 32:
            return struct.pack("<Q", pc).hex()
        if regno == 33:
            return struct.pack("<I", cpsr & 0xFFFFFFFF).hex()
        return ""

    def _handle_z_packet(self, insert: bool, body: str) -> str:
        """Handle Z1/Z2/Z3/Z4 (insert) and z1/z2/z3/z4 (remove)."""
        parts = body.split(",")
        if len(parts) < 3:
            return "E01"
        kind = parts[0]
        addr = int(parts[1], 16)
        size = int(parts[2].split(";")[0], 16)

        if kind == "0":
            return ""  # Software breakpoint not supported on live camera

        if kind == "1":  # Hardware execution breakpoint (6 slots)
            if insert:
                if addr in self.bp_slots:
                    return "OK"
                used = set(self.bp_slots.values())
                free = [s for s in range(6) if s not in used]
                if not free:
                    return "E0C"  # ENOMEM (all 6 HW BP slots used)
                slot = free[0]
                self.client.unlock_write()
                try:
                    self.client.bp_set(addr, slot=slot)
                except (Fxp2Error, ValueError):
                    return "E01"
                finally:
                    try:
                        self.client.lock_write()
                    except Exception:
                        pass
                self.bp_slots[addr] = slot
                return "OK"
            slot = self.bp_slots.pop(addr, None)
            if slot is None:
                return "OK"
            self.client.unlock_write()
            try:
                self.client.bp_clear(slot)
            finally:
                try:
                    self.client.lock_write()
                except Exception:
                    pass
            return "OK"

        if kind in ("2", "3", "4"):  # Hardware watchpoint (4 slots)
            mode = {"2": "write", "3": "read", "4": "rw"}[kind]
            width = size if size in (1, 2, 4, 8) else 4
            key = (addr, width, mode)
            if insert:
                if key in self.wp_slots:
                    return "OK"
                used = set(self.wp_slots.values())
                free = [s for s in range(4) if s not in used]
                if not free:
                    return "E0C"
                slot = free[0]
                self.client.unlock_write()
                try:
                    self.client.wp_set(addr, width=width, mode=mode, slot=slot)
                except (Fxp2Error, ValueError):
                    return "E01"
                finally:
                    try:
                        self.client.lock_write()
                    except Exception:
                        pass
                self.wp_slots[key] = slot
                return "OK"
            slot = self.wp_slots.pop(key, None)
            if slot is None:
                return "OK"
            self.client.unlock_write()
            try:
                self.client.wp_clear(slot)
            finally:
                try:
                    self.client.lock_write()
                except Exception:
                    pass
            return "OK"
        return ""

    def _watchpoint_stop_reason(self, far: int, is_write: bool) -> str:
        """Match FAR against active session WP slots to emit `awatch`/`watch`/`rwatch` per RSP spec."""
        for addr, width, mode in self.wp_slots:
            if addr <= far < addr + width:
                if mode == "rw":
                    return "awatch"
                if mode == "read":
                    return "rwatch"
                return "watch"
        return "watch" if is_write else "rwatch"

    def _handle_continue(self) -> str:
        """Non-halting live continue: wait for next BP/WP hit snapshot or Ctrl-C."""
        self.active_snap = None
        self._snap_pc_override = None
        self._pending_wp_step = False
        self._thread_reg_cache.clear()
        consecutive_errs = 0
        while True:
            rlist, _, _ = select.select([self.conn], [], [], self.poll_interval)
            if rlist:
                chunk = self.conn.recv(4096)
                if not chunk:
                    return ""
                self._rx_buf.extend(chunk)
                if 0x03 in self._rx_buf:
                    idx = self._rx_buf.index(0x03)
                    del self._rx_buf[: idx + 1]
                    self.active_snap = None
                    return f"T02thread:{self.cur_tid:x};"
            if self.bp_slots or self.wp_slots:
                try:
                    st = self.client.dbg_snap()
                    consecutive_errs = 0
                except Fxp2Error:
                    consecutive_errs += 1
                    if consecutive_errs >= 5:
                        self._send_console("[z52] Repeated FXP2 errors while polling target; interrupting.")
                        return f"T02thread:{self.cur_tid:x};"
                    continue
                except Exception as exc:
                    self._send_console(f"[z52] Target connection lost while polling: {exc}")
                    return ""
                if st.snap is not None and st.snap.seq > self.last_hit_seq:
                    self.last_hit_seq = st.snap.seq
                    self.active_snap = st.snap
                    self._snap_pc_override = None
                    sn = st.snap
                    sym = self.syms.format_va(sn.elr_el1)
                    if sn.is_breakpoint:
                        self._pending_wp_step = False
                        self._send_console(
                            f"[z52] HW Breakpoint #{sn.seq} cpu={sn.cpu_id} "
                            f"PC={sn.elr_el1:#010x} ({sym}) SP={sn.sp:#012x} tpidr={sn.tpidr_el1:#012x}"
                        )
                        return f"T05hwbreak:;thread:{self.cur_tid:x};"
                    self._pending_wp_step = True
                    reason = self._watchpoint_stop_reason(sn.far_el1, sn.is_write)
                    rw = "W" if sn.is_write else "R"
                    self._send_console(
                        f"[z52] HW Watchpoint #{sn.seq} [{rw}] cpu={sn.cpu_id} "
                        f"PC={sn.elr_el1:#010x} ({sym}) FAR={sn.far_el1:#012x} tpidr={sn.tpidr_el1:#012x}"
                    )
                    return f"T05{reason}:{sn.far_el1:x};thread:{self.cur_tid:x};"

    def _handle_step(self) -> str:
        """Virtual step-over for AArch64 watchpoints (never halts or single-steps the live CPU)."""
        if self._pending_wp_step and self.active_snap is not None:
            # Camera VBAR already executed hardware single-step & re-armed the CPU before reporting the hit.
            # Advance only the snapshot PC view by 4 bytes so AArch64 GDB completes its post-watchpoint step-over.
            self._pending_wp_step = False
            self._snap_pc_override = self.active_snap.elr_el1 + 4
            return f"T05thread:{self.cur_tid:x};"
        self._send_console("[z52] Live camera cannot halt/single-step CPU; showing current snapshot/live view.")
        return f"T05thread:{self.cur_tid:x};"

    def _handle_monitor(self, cmd_str: str) -> str:
        """Handle `monitor <cmd>` (qRcmd) from GDB/IDA console."""
        toks = cmd_str.strip().split()
        out_lines: list[str] = []
        try:
            if not toks or toks[0] == "help":
                out_lines.append(
                    "z52 monitor commands: status | sysregs | crash [--clear] | tasks [N] | bt [tid] | "
                    "bp | wp | snap | live | probe [list|attach <va|sym>|detach <id|all>] | "
                    "trace [status|start|stop|reset|stats [sec]] | prop <id> [val] | "
                    "log | sd ls [path] | sym <pat> | disasm <va|sym> [N] | refresh"
                )
            elif toks[0] == "status":
                out_lines.append(format_status_line(self.client.status()))
            elif toks[0] == "sysregs":
                out_lines.append(format_sysregs_line(self.client.sysregs()))
            elif toks[0] == "crash":
                out_lines.append(format_crash_line(self.client.crash_dump(clear="--clear" in toks)))
            elif toks[0] in ("bt", "stack"):
                tid = int(toks[1], 0) if len(toks) >= 2 else self.cur_tid
                out_lines.extend(format_task_stack_lines(self.client.read_task_stack(tid), self.syms))
            elif toks[0] == "prop" and len(toks) >= 2:
                pid = int(toks[1], 0)
                get_va = self.syms.resolve("fw_prop_get")
                self.client.unlock_write()
                try:
                    if len(toks) == 2:
                        val = self.client.native_call(get_va, [pid]) & 0xFFFFFFFF
                        out_lines.append(f"prop[{pid:#06x}] = {val:#010x} ({val})")
                    else:
                        new_v = int(toks[2], 0) & 0xFFFFFFFF
                        set_va = self.syms.resolve("fw_prop_set")
                        old_v = self.client.native_call(get_va, [pid]) & 0xFFFFFFFF
                        self.client.native_call(set_va, [pid, new_v])
                        after_v = self.client.native_call(get_va, [pid]) & 0xFFFFFFFF
                        out_lines.append(f"prop[{pid:#06x}]: {old_v:#010x} -> {after_v:#010x}")
                finally:
                    try:
                        self.client.lock_write()
                    except Exception:
                        pass
            elif toks[0] == "live":
                self.active_snap = None
                self._snap_pc_override = None
                self._pending_wp_step = False
                out_lines.append("Switched register view back to live RTOS thread context.")
            elif toks[0] == "refresh":
                self._refresh_threads()
                out_lines.append(f"Refreshed {len(self.thread_ids)} live RTOS tasks.")
            elif toks[0] == "tasks":
                lim = int(toks[1], 0) if len(toks) >= 2 else 25
                self._refresh_threads()
                for tid in self.thread_ids[:lim]:
                    t = self.tasks.get(tid)
                    if t:
                        out_lines.append(
                            f"  tid={t.tid:<4d} {t.name:<14s} prio={t.prio:<3d} cpu={t.core} "
                            f"entry={t.entry:#010x} ({self.syms.format_va(t.entry)})"
                        )
            elif toks[0] in ("bp", "snap"):
                out_lines.extend(format_dbg_snap_lines(self.client.dbg_snap(), self.syms))
            elif toks[0] == "wp":
                out_lines.extend(format_wp_state_lines(self.client.wp_read(), self.syms, limit=10))
            elif toks[0] == "probe":
                sub = toks[1] if len(toks) >= 2 else "list"
                if sub == "list":
                    out_lines.extend(format_probe_list_lines(self.client.probe_list(), self.syms))
                elif sub == "attach" and len(toks) >= 3:
                    va = self.syms.resolve(toks[2]) & ~3
                    orig = struct.unpack("<I", self._mem_read_arbitrary(va, 4))[0]
                    auto_det = "--no-auto-detach" not in toks
                    self.client.unlock_write()
                    try:
                        res = self.client.probe_attach(va, orig, auto_detach=auto_det)
                    finally:
                        try:
                            self.client.lock_write()
                        except Exception:
                            pass
                    if auto_det:
                        self.probe_ids.add(res.probe_id)
                    out_lines.append(
                        f"Attached probe #{res.probe_id} at {va:#010x} "
                        f"(insn {res.orig_insn:#010x} -> {res.patched_insn:#010x})"
                    )
                elif sub == "detach" and len(toks) >= 3:
                    pid = 0xFFFFFFFF if toks[2] == "all" else int(toks[2], 0)
                    self.client.unlock_write()
                    try:
                        det, rem = self.client.probe_detach(pid)
                    finally:
                        try:
                            self.client.lock_write()
                        except Exception:
                            pass
                    if pid == 0xFFFFFFFF:
                        self.probe_ids.clear()
                    else:
                        self.probe_ids.discard(pid)
                    out_lines.append(f"Detached {det} probe(s), remaining={rem}")
                else:
                    out_lines.append("Usage: monitor probe [list|attach <va|sym>|detach <id|all>]")
            elif toks[0] == "trace":
                sub = toks[1] if len(toks) >= 2 else "status"
                if sub == "status":
                    out_lines.append(format_trace_status_line(self.client.trace_status()))
                elif sub == "start":
                    ts = self.client.trace_start(slot_mask=(1 << 128) - 1, probe_mask=0xFFFF)
                    out_lines.append(f"EventTrace started (write_seq={ts.write_seq})")
                elif sub == "stop":
                    ts = self.client.trace_stop()
                    out_lines.append(f"EventTrace stopped (write_seq={ts.write_seq}, dropped={ts.dropped_events})")
                elif sub == "reset":
                    ts = self.client.trace_reset()
                    out_lines.append(f"EventTrace reset (write_seq={ts.write_seq})")
                elif sub in ("stats", "dump"):
                    if len(toks) >= 3:
                        dur = max(0.01, min(float(toks[2]), 5.0))
                        self.client.trace_start(slot_mask=(1 << 128) - 1, probe_mask=0xFFFF)
                        time.sleep(dur)
                        self.client.trace_stop()
                    evs, lc, sha = self.client.trace_drain()
                    slot_names = {sid: s.name for sid, s in LOADER_SLOT_BY_ID.items()}
                    an = reconstruct_call_tree(evs, cntfrq_el0=lc.cntfrq_el0, slot_names=slot_names)
                    out_lines.append(
                        f"EventTrace: {len(evs)} events, paired={an['paired_calls']}, "
                        f"dropped={lc.dropped_events}, sha={sha[:12]}"
                    )
                    for sname, st in list(an["slot_stats"].items())[:20]:
                        out_lines.append(f"  {sname:<24s}: {st}")
                else:
                    out_lines.append("Usage: monitor trace [status|start|stop|reset|stats [sec]]")
            elif toks[0] == "log":
                for chk in self.client.log_stream(follow=False, max_bytes=2048):
                    if chk.text:
                        out_lines.append(chk.text.rstrip())
            elif toks[0] == "sd" and len(toks) >= 2 and toks[1] == "ls":
                path = toks[2] if len(toks) >= 3 else ""
                full_d, entries = self.sd.ls(path)
                out_lines.append(f"{full_d} ({len(entries)} entries):")
                for e in entries:
                    out_lines.append(f"  {'<DIR>' if e.is_dir else str(e.size):>10s}  {e.name}")
            elif toks[0] == "sym":
                pat = toks[1] if len(toks) >= 2 else ""
                for name, va in self.syms.search(pat, limit=25):
                    out_lines.append(f"  {va:#012x}  {name}")
            elif toks[0] == "disasm" and len(toks) >= 2:
                va = self.syms.resolve(toks[1]) & ~3
                cnt = int(toks[2], 0) if len(toks) >= 3 else 12
                code = self._mem_read_arbitrary(va, max(1, min(cnt, 64)) * 4)
                out_lines.append(disassemble_aarch64(va, code, self.syms))
            else:
                out_lines.append(f"Unknown monitor command: {cmd_str!r} (try 'monitor help')")
        except (ValueError, Fxp2Error, PtpError, SdCardError) as exc:
            out_lines.append(f"[!] {exc}")
        text = ("\n".join(out_lines) + "\n").encode("utf-8", "replace")
        return text.hex()

    def handle_packet(self, payload: bytes) -> tuple[str | bytes, bool]:
        """Process one RSP packet. Returns `(reply_payload, should_close)`."""
        if payload == b"\x03":
            self.active_snap = None
            return (f"T02thread:{self.cur_tid:x};", False)

        # Binary memory write X<addr>,<len>:<escaped-data>
        if payload.startswith(b"X"):
            if not self.allow_write:
                return ("E01", False)
            hdr, _, raw_body = payload[1:].partition(b":")
            addr_s, _, len_s = hdr.decode("ascii").partition(",")
            addr, length = int(addr_s, 16), int(len_s, 16)
            data = rsp_unescape_binary(raw_body)
            if len(data) != length:
                return ("E01", False)
            try:
                self._mem_write_arbitrary(addr, data)
                return ("OK", False)
            except (Fxp2Error, PtpError):
                return ("E14", False)

        pkt = payload.decode("ascii", "replace")
        if pkt == "?":
            return (f"T05thread:{self.cur_tid:x};", False)
        if pkt == "QStartNoAckMode":
            self.no_ack = True
            return ("OK", False)
        if pkt.startswith("qSupported"):
            return (
                "PacketSize=4096;QStartNoAckMode+;qXfer:features:read+;"
                "hwbreak+;swbreak-;vContSupported+;multiprocess-",
                False,
            )
        if pkt.startswith("qXfer:features:read:target.xml:"):
            off_s, len_s = pkt.split(":", 4)[4].split(",")
            off, want = int(off_s, 16), int(len_s, 16)
            xml = AARCH64_TARGET_XML.encode("utf-8")
            chunk = xml[off : off + want]
            prefix = b"l" if (off + len(chunk) >= len(xml)) else b"m"
            return (prefix + rsp_escape_binary(chunk), False)
        if pkt == "qAttached":
            return ("1", False)
        if pkt == "qC":
            return (f"QC{self.cur_tid:x}", False)
        if pkt == "qOffsets":
            return ("Text=0;Data=0;Bss=0", False)
        if pkt.startswith("qSymbol:"):
            return ("OK", False)
        if pkt == "qfThreadInfo":
            self._ensure_threads()
            self._thread_cursor = 0
            batch = self.thread_ids[:64]
            self._thread_cursor = len(batch)
            return ("m" + ",".join(f"{t:x}" for t in batch), False)
        if pkt == "qsThreadInfo":
            if self._thread_cursor >= len(self.thread_ids):
                return ("l", False)
            batch = self.thread_ids[self._thread_cursor : self._thread_cursor + 64]
            self._thread_cursor += len(batch)
            return ("m" + ",".join(f"{t:x}" for t in batch), False)
        if pkt.startswith("qThreadExtraInfo,"):
            self._ensure_threads()
            tid = int(pkt.split(",", 1)[1], 16)
            t = self.tasks.get(tid)
            if t is not None:
                desc = f"{t.name} (prio={t.prio} cpu={t.core} stat={t.tstat:#04x})"
            else:
                desc = f"task_{tid}"
            return (desc.encode("ascii", "replace").hex(), False)
        if pkt.startswith("qRcmd,"):
            cmd_txt = bytes.fromhex(pkt.split(",", 1)[1]).decode("utf-8", "replace")
            return (self._handle_monitor(cmd_txt), False)
        if pkt.startswith(("Hg", "Hc")):
            self._ensure_threads()
            tid_s = pkt[2:]
            tid = -1 if tid_s == "-1" else int(tid_s, 16)
            if tid > 0 and (tid in self.tasks or tid in self.thread_ids):
                self.cur_tid = tid
            return ("OK", False)
        if pkt.startswith("T"):
            self._ensure_threads()
            tid = int(pkt[1:], 16)
            return ("OK" if (tid in self.tasks or tid in self.thread_ids) else "E01", False)
        if pkt == "g":
            self._ensure_threads()
            return (self._encode_all_regs_hex(), False)
        if pkt.startswith("p"):
            self._ensure_threads()
            return (self._encode_single_reg_hex(int(pkt[1:], 16)), False)
        if pkt.startswith(("G", "P")):
            return ("E01", False)
        if pkt.startswith("m"):
            addr_s, len_s = pkt[1:].split(",")
            addr, length = int(addr_s, 16), int(len_s, 16)
            if length > 2000:
                length = 2000
            try:
                return (self._mem_read_arbitrary(addr, length).hex(), False)
            except (Fxp2Error, PtpError):
                return ("E14", False)
        if pkt.startswith("M"):
            if not self.allow_write:
                return ("E01", False)
            hdr, hex_data = pkt[1:].split(":", 1)
            addr_s, len_s = hdr.split(",")
            addr, length = int(addr_s, 16), int(len_s, 16)
            data = bytes.fromhex(hex_data)
            if len(data) != length:
                return ("E01", False)
            try:
                self._mem_write_arbitrary(addr, data)
                return ("OK", False)
            except (Fxp2Error, PtpError):
                return ("E14", False)
        if pkt.startswith("Z"):
            return (self._handle_z_packet(True, pkt[1:]), False)
        if pkt.startswith("z"):
            return (self._handle_z_packet(False, pkt[1:]), False)
        if pkt == "vCont?":
            return ("vCont;c;C;s;S", False)
        if pkt == "s" or pkt.startswith(("S", "vCont;s", "vCont;S")):
            return (self._handle_step(), False)
        if pkt == "c" or pkt.startswith(("C", "vCont;c", "vCont;C")):
            rep = self._handle_continue()
            return (rep, rep == "")
        if pkt == "D":
            self.cleanup()
            return ("OK", True)
        if pkt == "k":
            self.cleanup()
            return ("", True)
        # Unsupported packet -> empty reply per GDB RSP spec
        return ("", False)

    def cleanup(self) -> None:
        if self.bp_slots or self.wp_slots or self.probe_ids:
            try:
                self.client.unlock_write()
                try:
                    if self.bp_slots:
                        self.client.bp_clear(0xFFFFFFFF)
                    if self.wp_slots:
                        self.client.wp_clear(0xFFFFFFFF)
                    for pid in sorted(self.probe_ids):
                        self.client.probe_detach(pid)
                finally:
                    self.client.lock_write()
            except Exception:
                pass
            self.bp_slots.clear()
            self.wp_slots.clear()
            self.probe_ids.clear()

    def serve(self) -> None:
        try:
            while True:
                payload = self._recv_packet()
                if payload is None:
                    break
                reply, close = self.handle_packet(payload)
                if reply != "" or not close:
                    self._send(reply)
                if close:
                    break
        finally:
            self.cleanup()


def serve_gdb_stub(
    client: Fxp2Client,
    *,
    host: str = "127.0.0.1",
    port: int = 2345,
    allow_write: bool = False,
    manifests: list[Path] | None = None,
    once: bool = False,
) -> None:
    """Start TCP GDB RSP server listening on `host:port`."""
    syms = SymbolTable(manifests, target=getattr(client, "target", None))
    h = client.hello()
    # Preload RTOS thread table BEFORE listening so `target remote` never stalls past GDB's 2s remotetimeout!
    try:
        cached_tasks = client.read_tasks()
    except Exception:
        cached_tasks = []
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((host, port))
    srv.listen(1)
    mode_tag = "RW (Flash hard-forbidden)" if allow_write else "RO (pass --allow-write for M/X)"
    print(
        f"[+] Z5 II AArch64 GDB RSP live stub listening on {host}:{port} [{mode_tag}]\n"
        f"    Camera: loader_id={h.loader_id:#010x} caps={h.caps:#x} symbols={len(syms.name_to_va)} tasks={len(cached_tasks)}\n"
        f"    Connect with: gdb-multiarch -ex 'target remote {host}:{port}' (or IDA/Ghidra Remote GDB)"
    )
    sys.stdout.flush()
    try:
        while True:
            conn, addr = srv.accept()
            print(f"[+] GDB client connected from {addr[0]}:{addr[1]}")
            sys.stdout.flush()
            try:
                sess = GdbRspSession(
                    client, conn, allow_write=allow_write, syms=syms, initial_tasks=cached_tasks
                )
                sess.serve()
            finally:
                try:
                    conn.close()
                except Exception:
                    pass
                print(f"[*] GDB client disconnected ({addr[0]}:{addr[1]})")
                sys.stdout.flush()
            if once:
                break
    except KeyboardInterrupt:
        print("\n[*] GDB stub stopped.")
    finally:
        srv.close()
