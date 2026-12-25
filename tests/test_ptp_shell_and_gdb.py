"""Host unit tests for Stage 3C HW Breakpoints, interactive Shell, and standard AArch64 GDB RSP stub."""
from __future__ import annotations

import io
import socket
import struct
import tempfile
import threading
import unittest
import xml.etree.ElementTree as ET
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from tools.ptp import (
    FXP2_CAP_FS_LIST,
    FXP2_CAP_FS_STREAM,
    FXP2_CAP_HW_BREAKPOINT,
    FXP2_CAP_WATCHPOINT,
    BreakpointSlot,
    DebugHitSnapshot,
    DebugSnapState,
    Fxp2Error,
    Fxp2Hello,
    Fxp2Status,
    GdbRspSession,
    RtosStackInfo,
    RtosTaskInfo,
    SdDirEntry,
    SymbolTable,
    WatchpointSlot,
    WatchpointState,
    Z52PtpShell,
    disassemble_aarch64,
)
from tools.ptp.gdb_stub import rsp_checksum, rsp_encode_packet


class _MockFxp2ForShellGdb:
    """In-memory mock Fxp2Client exercising Shell & GDB RSP without real hardware."""

    def __init__(self) -> None:
        self.unlocked = False
        self.mem: dict[int, int] = {}
        # Seed a real AArch64 `bl 0x40357040` (0x97ed4b75) + `ret` (0xd65f03c0) at 0x4080426c
        code = struct.pack("<II", 0x97ED4B75, 0xD65F03C0)
        for i, b in enumerate(code):
            self.mem[0x4080426C + i] = b
        for i, b in enumerate(b"Z52_HELLO_STR\x00\x00\x00"):
            self.mem[0x40804280 + i] = b
        self.props: dict[int, int] = {0x0F0B: 0xA0001234}
        self._fs_data: bytes = b"line1\nline2\n"
        self._fs_pos: int = 0
        self.bp_slots: dict[int, int] = {}
        self.wp_slots: dict[int, tuple[int, int, str]] = {}
        self.pending_snap: DebugHitSnapshot | None = None
        self.hit_seq = 0
        self.tasks = [
            RtosTaskInfo(1, "task_1", 0x02, 0, 0, 0x40D6C344, 0, 0x0A04C30000, 0x0A04C30100, 0x0A06C01000, 8192),
            RtosTaskInfo(310, "ptp_dbg", 0x01, 180, 1, 0x40930000, 0, 0x0A04C30200, 0x0A04C30300, 0x0A16581700, 8192),
        ]

    def hello(self) -> Fxp2Hello:
        caps = FXP2_CAP_WATCHPOINT | FXP2_CAP_FS_LIST | FXP2_CAP_FS_STREAM | FXP2_CAP_HW_BREAKPOINT
        return Fxp2Hello(1, 1, 1, 1, 2048, 4096, 0x71C6FE73, 42, caps)

    def identity(self):
        from types import SimpleNamespace
        return SimpleNamespace(target="z52_c120", abi_version=3, profile=1, max_tskid=513, task_id=310)

    def status(self) -> Fxp2Status:
        return Fxp2Status(1, 1, self.unlocked, True, 42, 0, 1, 1, 1, 1, 10, 0, 0, 0, 0, True)

    def unlock_write(self) -> tuple[int, int, int]:
        self.unlocked = True
        return (1, 1, 0)

    def lock_write(self) -> tuple[int, int, int]:
        self.unlocked = False
        return (0, 1, 0)

    def mem_read(self, va: int, length: int, *, width: int = 4, flags: int = 0) -> bytes:
        assert (va & (width - 1)) == 0 and (length & (width - 1)) == 0
        if va >= 0xDEAD00000000:
            raise Fxp2Error(4, "unmapped")
        return bytes(self.mem.get(va + i, 0) for i in range(length))

    def mem_write(self, va: int, data: bytes, *, width: int = 4, flags: int = 0) -> None:
        if not self.unlocked:
            raise Fxp2Error(3, "read-only")
        if 0x45000000 <= va < 0x46000000:
            raise Fxp2Error(7, "flash forbidden")
        for i, b in enumerate(data):
            self.mem[va + i] = b

    def read_tasks(self, *, limit: int | None = None) -> list[RtosTaskInfo]:
        return self.tasks[:limit] if limit else list(self.tasks)

    def read_task_stack(self, tid: int, *, max_frames: int = 16) -> RtosStackInfo:
        t = next(x for x in self.tasks if x.tid == tid)
        return RtosStackInfo(t, t.stack_va + 4096, t.entry + 8, 4096, 2048, (t.entry + 8, 0x4080426C))

    def native_call(self, fn_va: int, args: list[int]) -> int:
        if not self.unlocked:
            raise Fxp2Error(3, "read-only")
        if fn_va == 0x403F8D44:  # fw_prop_get
            return self.props.get(args[0], 0)
        if fn_va == 0x403F8D48:  # fw_prop_set
            self.props[args[0]] = args[1]
            return 0
        return 0

    def fs_open(self, path: str, *, mode: int = 0, mkdirs: bool = False) -> tuple[int, int, int]:
        self._fs_pos = 0
        return (1, 262144, len(self._fs_data))

    def fs_read_chunk(self, max_len: int) -> tuple[bytes, int, int]:
        chunk = self._fs_data[self._fs_pos : self._fs_pos + max_len]
        self._fs_pos += len(chunk)
        return (chunk, 0, self._fs_pos)

    def fs_close(self) -> tuple[int, int, int]:
        return (0, 0, self._fs_pos)

    def bp_set(self, addr: int, *, slot: int = 0, **_kw: object) -> tuple[int, int, int]:
        if not self.unlocked:
            raise Fxp2Error(3, "read-only")
        self.bp_slots[slot] = addr
        am = sum(1 << (4 + s) for s in self.bp_slots) | sum(1 << s for s in self.wp_slots)
        return (am, self.hit_seq, 0x7)

    def bp_clear(self, slot: int = 0xFFFFFFFF, *, reset_hits: bool = False) -> tuple[int, int, int]:
        if not self.unlocked:
            raise Fxp2Error(3, "read-only")
        if slot == 0xFFFFFFFF:
            self.bp_slots.clear()
        else:
            self.bp_slots.pop(slot, None)
        if reset_hits:
            self.hit_seq = 0
            self.pending_snap = None
        am = sum(1 << (4 + s) for s in self.bp_slots) | sum(1 << s for s in self.wp_slots)
        return (am, self.hit_seq, 0x7)

    def wp_set(self, addr: int, *, width: int = 4, mode: str = "write", slot: int = 0, **_kw: object) -> tuple[int, int, int]:
        if not self.unlocked:
            raise Fxp2Error(3, "read-only")
        self.wp_slots[slot] = (addr, width, mode)
        am = sum(1 << (4 + s) for s in self.bp_slots) | sum(1 << s for s in self.wp_slots)
        return (am, self.hit_seq, 0x7)

    def wp_clear(self, slot: int = 0xFFFFFFFF, *, reset_hits: bool = False) -> tuple[int, int, int]:
        if not self.unlocked:
            raise Fxp2Error(3, "read-only")
        if slot == 0xFFFFFFFF:
            self.wp_slots.clear()
        else:
            self.wp_slots.pop(slot, None)
        am = sum(1 << (4 + s) for s in self.bp_slots) | sum(1 << s for s in self.wp_slots)
        return (am, self.hit_seq, 0x7)

    def wp_read(self) -> WatchpointState:
        slots = tuple(
            WatchpointSlot(i, *(self.wp_slots[i][0], self.wp_slots[i][0] & ~7, 0x1E7, self.wp_slots[i][1], 2, True))
            if i in self.wp_slots
            else WatchpointSlot(i, 0, 0, 0, 0, 0, False)
            for i in range(4)
        )
        am = sum(1 << (4 + s) for s in self.bp_slots) | sum(1 << s for s in self.wp_slots)
        return WatchpointState(am, self.hit_seq, 0x7, self.hit_seq, slots, ())

    def dbg_snap(self) -> DebugSnapState:
        bps = tuple(
            BreakpointSlot(i, self.bp_slots[i], 0x1E7, True) if i in self.bp_slots else BreakpointSlot(i, 0, 0, False)
            for i in range(6)
        )
        am = sum(1 << (4 + s) for s in self.bp_slots) | sum(1 << s for s in self.wp_slots)
        return DebugSnapState(am, self.hit_seq, 0x7, self.hit_seq, bps, self.pending_snap)

    def fs_list(self, dir_path: str, *, attr_mask: int = 0, max_entries: int = 2000) -> tuple[SdDirEntry, ...]:
        return (
            SdDirEntry("WL.PATCH", "WL.PATCH", 395240, 0x20, False),
            SdDirEntry("Z52", "Z52", 0, 0x10, False),
        )

    def cancel(self) -> tuple[int, int, int]:
        return (int(self.unlocked), 8, 43)

    def sysregs(self):
        from tools.ptp.proto import Fxp2Sysregs
        return Fxp2Sysregs(
            current_el=4, sctlr_el1=0, tcr_el1=0, ttbr0_el1=0xA04E20000, ttbr1_el1=0,
            mair_el1=0, vbar_el1=0x4093A000, midr_el1=0, mpidr_el1=0,
            tpidr_el1=0xA04C16F98, id_aa64dfr0_el1=0x10305106, oslsr_el1=0x8,
        )

    def crash_dump(self, *, clear: bool = False):
        from tools.ptp.proto import Fxp2CrashDump
        return Fxp2CrashDump(
            magic=0x4242355A, version=1, vbar_installed_mask=0x7, crash_valid=False,
            crash_count=0, crash_cpu=0, stack_valid=0, probe_fault_total=0,
            vbar_active_va=0x4093A000, last_fault_esr=0, last_fault_far=0, last_fault_elr=0,
            esr_el1=0, far_el1=0, elr_el1=0, spsr_el1=0, sp=0, tpidr_el1=0,
            regs=(0,) * 31, stack_dump=b"",
        )

    def sample_arm(self, *, op: int = 1, **_kw):
        from tools.ptp.proto import FrameSampleHeader
        self.last_sample_op = op
        return FrameSampleHeader(
            magic=0x5346355A, state=0, frame_seq=0, disp_state=0, cntpct_el0=0,
            fmt=4, buf_w=1024, buf_h=682, ystride=1024, uvstride=1024,
            crop_x0=0, crop_y0=0, crop_w=1024, crop_h=682,
            roi_x=0, roi_y=0, roi_w=64, roi_h=64, include_uv=True,
            raw_y_va=0, raw_uv_va=0, y_pa=0, uv_pa=0, y_bytes=0, uv_bytes=0, total_bytes=0, crc32=0,
        )

    def probe_attach(self, va: int, orig_insn: int, *, auto_detach: bool = True, **_kw: object):
        from tools.ptp.proto import HotProbeAttachResult
        assert self.unlocked
        self.probes = getattr(self, "probes", {})
        pid = len(self.probes)
        self.probes[pid] = va
        return HotProbeAttachResult(pid, va, va, va, 0x40357040, orig_insn, 0x94000001, 0x4093C000)

    def probe_detach(self, probe_id: int) -> tuple[int, int]:
        assert self.unlocked
        self.probes = getattr(self, "probes", {})
        if probe_id == 0xFFFFFFFF:
            n = len(self.probes)
            self.probes.clear()
            return (n, 0)
        n = 1 if self.probes.pop(probe_id, None) is not None else 0
        return (n, len(self.probes))

    def probe_list(self):
        from tools.ptp.proto import HotProbeList, HotProbeSlot
        self.probes = getattr(self, "probes", {})
        slots = tuple(
            HotProbeSlot(i, True, True, True, va, va, va, 0x40357040, 0x97ED4B75, 0x94000001, 0x4093C000, 7)
            for i, va in self.probes.items()
        )
        return HotProbeList(len(slots), 16, len(slots), 0, slots)

    def trace_status(self):
        from tools.ptp.proto import TraceStatus
        return TraceStatus(1, 0, 2, 0, 0, 0, 0xFFFF, 24000000, 100, 0)

    def trace_start(self, *, slot_mask: int = 0, probe_mask: int = 0xFFFF):
        self.last_trace_slot_mask = slot_mask
        return self.trace_status()

    def trace_stop(self):
        return self.trace_status()

    def trace_reset(self):
        return self.trace_status()

    def trace_drain(self, *, from_seq: int = 0, max_events: int = 60):
        from tools.ptp.proto import ObserverEvent, TraceChunk
        evs = [
            ObserverEvent(1, 53, 0, 0, 1000, 0xA04C16F98, 0xA16582000, 1, 2, 3, 4),
            ObserverEvent(2, 53, 1, 0, 1240, 0xA04C16F98, 0xA16582000, 0, 0, 0, 0),
        ]
        chk = TraceChunk(3, 2, 1, 0, 2, 0, 1, 24000000, tuple(evs), b"", "0" * 64)
        return evs, chk, "0" * 64


def _rsp_rpc(sock: socket.socket, payload: str, *, no_ack: bool = False) -> list[bytes]:
    """Send one RSP packet and collect reply packets (including any preceding `O` console packets)."""
    sock.sendall(rsp_encode_packet(payload))
    buf = bytearray()
    replies: list[bytes] = []
    while True:
        while buf and buf[0] in (0x2B, 0x2D):
            del buf[0]
        start = buf.find(b"$")
        if start >= 0:
            end = buf.find(b"#", start + 1)
            if end != -1 and len(buf) >= end + 3:
                body = bytes(buf[start + 1 : end])
                chk = int(buf[end + 1 : end + 3], 16)
                assert chk == rsp_checksum(body), f"Bad RSP checksum on {body!r}"
                del buf[: end + 3]
                if not no_ack:
                    sock.sendall(b"+")
                replies.append(body)
                if not (body.startswith(b"O") and body != b"OK"):
                    return replies
                continue
        chunk = sock.recv(4096)
        assert chunk, "Unexpected EOF from GDB stub"
        buf.extend(chunk)


class TestSymbolShellAndGdbStub(unittest.TestCase):
    def test_symbol_table_and_live_elf64_disassembly(self) -> None:
        syms = SymbolTable()
        self.assertGreater(len(syms.name_to_va), 50)
        va = syms.resolve("fw_prop_get")
        self.assertEqual(va, 0x403F8D44)
        self.assertEqual(syms.resolve("fw_prop_get+0x10"), 0x403F8D54)
        self.assertEqual(syms.resolve("fw_prop_get-4"), 0x403F8D40)
        self.assertEqual(syms.format_va(0x403F8D44), "fw_prop_get")
        self.assertEqual(syms.format_va(0x403F8D54), "fw_prop_set+0xc")

        # Real llvm-objdump-21 disassembly via ELF64 ET_EXEC
        code = struct.pack("<II", 0x97ED4B75, 0xD65F03C0)
        asm = disassemble_aarch64(0x4080426C, code, syms)
        self.assertIn("bl", asm.lower())
        self.assertIn("ret", asm.lower())

    def test_interactive_shell_commands_and_auto_relock(self) -> None:
        mock = _MockFxp2ForShellGdb()
        sh = Z52PtpShell(mock)  # type: ignore[arg-type]
        buf = io.StringIO()
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as td:
            dump_p = Path(td) / "code.bin"
            with redirect_stdout(buf), redirect_stderr(err):
                rc = sh.run_commands([
                    f"cd Z52; pwd; disasm 0x4080426c 2; bp set 0x4080426c 1; bp list; bp clear all --reset-hits",
                    f"write 0x40804274 11223344; dump 0x4080426c 8 {dump_p}",
                    'find 0x40804280 16 "Z52_HELLO"; strings 0x40804280 16; prop 0x0f0b; prop 0x0f0b 0xa0005678; cat WL.LOG',
                    "cancel; sample status; sample cancel; trace start --slots 53,68",
                ])
                self.assertEqual(rc, 0)
                self.assertEqual(mock.last_trace_slot_mask, (1 << 53) | (1 << 68))
                self.assertEqual(mock.last_sample_op, 2)
                self.assertIn("fw_prop_get", sh.complete_bp("fw_prop", "bp set fw_prop"))
                self.assertIn("fw_prop_get", sh.complete_wp("fw_prop", "wp set fw_prop"))
                self.assertIn("fw_prop_get", sh.complete_probe("fw_prop", "probe attach fw_prop"))
                self.assertEqual(dump_p.read_bytes(), struct.pack("<II", 0x97ED4B75, 0xD65F03C0))
                # Unknown command in batch mode returns non-zero fail-fast exit code
                rc_bad = sh.run_commands(["nonexistent_cmd; pwd"])
                self.assertEqual(rc_bad, 1)
                # Bare `cd` must report Usage error instead of silently succeeding
                rc_cd_empty = sh.run_commands(["cd"])
                self.assertEqual(rc_cd_empty, 1)
                # `cd -` switches back to previous directory; categorized `help` works
                rc_cd_prev = sh.run_commands(["cd /; cd Z52; cd -; help; help bt"])
                self.assertEqual(rc_cd_prev, 0)
        out = buf.getvalue()
        self.assertIn("A:\\Z52", out)
        self.assertIn("Usage: cd <dir>", err.getvalue())
        self.assertIn("Session & Info", out)
        self.assertIn("alias for stack", out)
        self.assertNotIn("\033[", out)  # non-TTY output stays clean plain text
        # Color mode wraps prompt ANSI codes in readline \x01..\x02 markers and aligns banner / tables
        sh_col = Z52PtpShell(mock, color=True)  # type: ignore[arg-type]
        self.assertIn("\x01\033[", sh_col.prompt)
        self.assertIn("❯", sh_col.prompt)
        self.assertIn("status", sh_col.complete_trace("st", "trace st"))
        self.assertIn("cancel", sh_col.complete_sample("ca", "sample ca"))
        self.assertIn("push-patch", sh_col.complete_help("push-"))

        import re
        ansi_re = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
        col_out, col_err = io.StringIO(), io.StringIO()
        with redirect_stdout(col_out), redirect_stderr(col_err):
            sh_col._render_banner()
            rc_c = sh_col.run_commands([
                "status; ls; x 0x4080426c 16; disasm 0x4080426c 2; trace status; trace dump; help; cls"
            ])
            self.assertEqual(rc_c, 0)
            rc_bad_c = sh_col.run_commands(["cd; disasm; stat; mv onlyone"], fail_fast=False)
            self.assertEqual(rc_bad_c, 1)
        plain_c = ansi_re.sub("", col_out.getvalue())
        box = [ln for ln in plain_c.splitlines()[:10] if ln.startswith(("╭", "│", "├", "╰"))]
        self.assertEqual(len(box), 7)
        self.assertEqual(len({len(ln) for ln in box}), 1)
        self.assertIn("FXP2 Runtime Status", plain_c)
        self.assertIn("SLOT / PROBE", plain_c)
        self.assertNotIn("file format", plain_c)
        self.assertNotIn("…", plain_c)
        self.assertIn("\x01\033[1;31m\x02❯", sh_col.prompt)  # red prompt after error
        self.assertIn("ret", out.lower())
        self.assertIn("Armed BP#1", out)
        self.assertIn("0x0040804280", out)
        self.assertIn("Z52_HELLO_STR", out)
        self.assertIn("0xa0001234", out)
        self.assertIn("0xa0005678", out)
        self.assertIn("line1\nline2", out)
        self.assertFalse(mock.unlocked)  # auto-relocked after every mutating command!
        self.assertEqual(mock.bp_slots, {})
        # Offline help summary works without a camera
        help_txt = Z52PtpShell.command_help_summary()
        self.assertIn("push-patch", help_txt)
        self.assertIn("dump", help_txt)
        self.assertIn("prop", help_txt)

    def test_standard_aarch64_gdb_rsp_protocol_threads_memory_hwbreak_and_t05_hit(self) -> None:
        mock = _MockFxp2ForShellGdb()
        s_srv, s_cli = socket.socketpair()
        s_cli.settimeout(5.0)
        sess = GdbRspSession(mock, s_srv, allow_write=False, poll_interval=0.01)  # type: ignore[arg-type]
        t = threading.Thread(target=sess.serve, daemon=True)
        t.start()
        try:
            # 1. Standard handshake + QStartNoAckMode + vMustReplyEmpty (must not stall before handshake)
            sup = _rsp_rpc(s_cli, "qSupported:multiprocess+;swbreak+;hwbreak+")[0].decode()
            self.assertIn("QStartNoAckMode+", sup)
            self.assertIn("qXfer:features:read+", sup)
            self.assertIn("hwbreak+", sup)
            self.assertEqual(_rsp_rpc(s_cli, "vMustReplyEmpty")[0], b"")
            self.assertEqual(_rsp_rpc(s_cli, "QStartNoAckMode")[0], b"OK")

            # 2. Valid standard AArch64 target.xml
            xml_pkt = _rsp_rpc(s_cli, "qXfer:features:read:target.xml:0,1000", no_ack=True)[0]
            self.assertTrue(xml_pkt.startswith(b"l"))
            root = ET.fromstring(xml_pkt[1:].decode("utf-8"))
            self.assertEqual(root.findtext("architecture"), "aarch64")
            reg_names = [r.attrib["name"] for r in root.findall(".//reg")]
            self.assertEqual(len(reg_names), 34)  # x0..x30 + sp + pc + cpsr
            self.assertEqual(reg_names[31:], ["sp", "pc", "cpsr"])

            # 3. Multi-thread listing & thread extra info
            tf = _rsp_rpc(s_cli, "qfThreadInfo", no_ack=True)[0].decode()
            self.assertEqual(tf, "m1,136")  # 1 and 310 (0x136)
            self.assertEqual(_rsp_rpc(s_cli, "qsThreadInfo", no_ack=True)[0], b"l")
            extra = bytes.fromhex(_rsp_rpc(s_cli, "qThreadExtraInfo,136", no_ack=True)[0].decode()).decode()
            self.assertIn("ptp_dbg", extra)
            self.assertEqual(_rsp_rpc(s_cli, "Hg136", no_ack=True)[0], b"OK")

            # 4. Exact 268-byte AArch64 `g` register reply & `p` single reg
            g_hex = _rsp_rpc(s_cli, "g", no_ack=True)[0].decode()
            self.assertEqual(len(g_hex), (33 * 8 + 4) * 2)
            p_pc = struct.unpack("<Q", bytes.fromhex(_rsp_rpc(s_cli, "p20", no_ack=True)[0].decode()))[0]
            self.assertEqual(p_pc, 0x40930008)

            # 5. Memory read (aligned + unaligned + fault -> E14) & read-only write reject (E01)
            m_ok = bytes.fromhex(_rsp_rpc(s_cli, "m4080426d,6", no_ack=True)[0].decode())
            self.assertEqual(m_ok, struct.pack("<II", 0x97ED4B75, 0xD65F03C0)[1:7])
            self.assertEqual(_rsp_rpc(s_cli, "mdead00000000,4", no_ack=True)[0], b"E14")
            self.assertEqual(_rsp_rpc(s_cli, "M4080426c,4:00000000", no_ack=True)[0], b"E01")

            # 6. Monitor commands (status, sysregs, crash, bt, prop, observer probe/trace) & qSymbol::
            self.assertEqual(_rsp_rpc(s_cli, "qSymbol::", no_ack=True)[0], b"OK")
            mon = bytes.fromhex(_rsp_rpc(s_cli, "qRcmd," + b"status".hex(), no_ack=True)[0].decode()).decode()
            self.assertIn("ticks=42", mon)
            mon_sr = bytes.fromhex(_rsp_rpc(s_cli, "qRcmd," + b"sysregs".hex(), no_ack=True)[0].decode()).decode()
            self.assertIn("BRPs=6 WRPs=4", mon_sr)
            mon_cr = bytes.fromhex(_rsp_rpc(s_cli, "qRcmd," + b"crash".hex(), no_ack=True)[0].decode()).decode()
            self.assertIn("mask=0x7", mon_cr)
            mon_bt = bytes.fromhex(_rsp_rpc(s_cli, "qRcmd," + b"bt 310".hex(), no_ack=True)[0].decode()).decode()
            self.assertIn("Task 310 (ptp_dbg)", mon_bt)
            mon_pr = bytes.fromhex(_rsp_rpc(s_cli, "qRcmd," + b"prop 0x0f0b".hex(), no_ack=True)[0].decode()).decode()
            self.assertIn("0xa0001234", mon_pr)
            mon_pa = bytes.fromhex(_rsp_rpc(s_cli, "qRcmd," + b"probe attach 0x4080426c".hex(), no_ack=True)[0].decode()).decode()
            self.assertIn("Attached probe #0", mon_pa)
            mon_ts = bytes.fromhex(_rsp_rpc(s_cli, "qRcmd," + b"trace status".hex(), no_ack=True)[0].decode()).decode()
            self.assertIn("running=True", mon_ts)
            mon_tr = bytes.fromhex(_rsp_rpc(s_cli, "qRcmd," + b"trace stats".hex(), no_ack=True)[0].decode()).decode()
            self.assertIn("2 events, paired=1", mon_tr)

            # 7. Standard HW Breakpoint Z1 + non-halting `c` -> T05hwbreak + full 31-GPR snapshot!
            self.assertEqual(_rsp_rpc(s_cli, "Z0,4080426c,4", no_ack=True)[0], b"")  # SW BP unsupported
            self.assertEqual(_rsp_rpc(s_cli, "Z1,4080426c,4", no_ack=True)[0], b"OK")
            self.assertIn(0x4080426C, mock.bp_slots.values())

            # Inject a live hit snapshot slightly after `c` starts
            def _fire_hit() -> None:
                regs = tuple(0x1000 + i for i in range(31))
                mock.hit_seq = 1
                mock.pending_snap = DebugHitSnapshot(
                    seq=1, cpu_id=1, cntpct_el0=9999,
                    elr_el1=0x4080426C, far_el1=0x4080426C, esr_el1=(0x31 << 26),
                    spsr_el1=0x60000004, sp=0x0A16582000, tpidr_el1=0x0A04C16F98, regs=regs,
                )

            threading.Timer(0.03, _fire_hit).start()
            pkts = _rsp_rpc(s_cli, "c", no_ack=True)
            self.assertTrue(any(p.startswith(b"O") for p in pkts))
            self.assertTrue(pkts[-1].startswith(b"T05hwbreak:;"))

            # Verify `g` now exposes the EXACT 31-GPR + SP + PC + SPSR hit snapshot!
            snap_blob = bytes.fromhex(_rsp_rpc(s_cli, "g", no_ack=True)[0].decode())
            vals = struct.unpack("<33QI", snap_blob)
            self.assertEqual(vals[0], 0x1000)
            self.assertEqual(vals[30], 0x101E)
            self.assertEqual(vals[31], 0x0A16582000)  # sp
            self.assertEqual(vals[32], 0x4080426C)    # pc
            self.assertEqual(vals[33], 0x60000004)    # cpsr

            # 7b. AArch64 HW Access Watchpoint (Z4 -> T05awatch) + post-watchpoint `vCont;s` virtual step-over
            self.assertEqual(_rsp_rpc(s_cli, "vCont?", no_ack=True)[0], b"vCont;c;C;s;S")
            self.assertEqual(_rsp_rpc(s_cli, "Z4,a04a1c06c,4", no_ack=True)[0], b"OK")

            def _fire_wp_hit() -> None:
                regs = tuple(0x2000 + i for i in range(31))
                mock.hit_seq = 2
                mock.pending_snap = DebugHitSnapshot(
                    seq=2, cpu_id=1, cntpct_el0=12345,
                    elr_el1=0x40802398, far_el1=0x0A04A1C06C, esr_el1=(0x35 << 26) | (1 << 6),
                    spsr_el1=0x60000004, sp=0x0A06DD3F30, tpidr_el1=0x0A04C16F98, regs=regs,
                )

            threading.Timer(0.03, _fire_wp_hit).start()
            wp_pkts = _rsp_rpc(s_cli, "vCont;c", no_ack=True)
            self.assertTrue(wp_pkts[-1].startswith(b"T05awatch:a04a1c06c;"))
            # GDB AArch64 sends vCont;s:1 to step over the watched store instruction; verify PC view advances +4
            step_pkts = _rsp_rpc(s_cli, "vCont;s:1", no_ack=True)
            self.assertTrue(step_pkts[-1].startswith(b"T05thread:"))
            p_pc_after = struct.unpack("<Q", bytes.fromhex(_rsp_rpc(s_cli, "p20", no_ack=True)[0].decode()))[0]
            self.assertEqual(p_pc_after, 0x4080239C)
            # Explicit user `si` (no pending WP step) emits console hint & returns T05 cleanly without hanging
            si_pkts = _rsp_rpc(s_cli, "s", no_ack=True)
            self.assertTrue(any(p.startswith(b"O") for p in si_pkts))
            self.assertTrue(si_pkts[-1].startswith(b"T05thread:"))

            # 8. Detach cleanly disarms all HW breakpoints & watchpoints!
            self.assertEqual(_rsp_rpc(s_cli, "D", no_ack=True)[0], b"OK")
        finally:
            s_cli.close()
            t.join(timeout=3.0)
            s_srv.close()
        self.assertEqual(mock.bp_slots, {})
        self.assertEqual(getattr(mock, "probes", {}), {})  # auto-detached on GDB disconnect!
        self.assertFalse(mock.unlocked)

    def test_process_transport_stdio_bridge_roundtrip(self) -> None:
        import sys
        from tools.ptp import ProcessTransport, PtpError

        peer_code = (
            "from tools.ptp.transport import PtpResponse\n"
            "from tools.z52_ptp import _run_stdio_bridge\n"
            "class FakeTr:\n"
            "    def transaction(self, op, params=(), *, data=None, expect_data=False):\n"
            "        if op == 0x9999:\n"
            "            raise RuntimeError('boom')\n"
            "        return PtpResponse(0x2001, (op, len(data or b'')), (data or b'') + b'!')\n"
            "raise SystemExit(_run_stdio_bridge(FakeTr()))\n"
        )
        with ProcessTransport([sys.executable, "-c", peer_code]) as tr:
            r = tr.transaction(0x95E0, (1, 2), data=b"abc", expect_data=True)
            self.assertEqual(r.code, 0x2001)
            self.assertEqual(r.params, (0x95E0, 3))
            self.assertEqual(r.data, b"abc!")
            with self.assertRaises(PtpError):
                tr.transaction(0x9999)

    def test_prop_snapshot_and_diff_in_memory_json_and_live(self) -> None:
        import io
        import json
        import tempfile
        from contextlib import redirect_stdout
        from pathlib import Path
        from tools.ptp.analysis import diff_prop_snapshots, parse_prop_specs

        self.assertEqual(parse_prop_specs(["0x2000..0x2002", "0x2005:2"]), [0x2000, 0x2001, 0x2002, 0x2005, 0x2006])
        self.assertEqual(diff_prop_snapshots({1: 10, 2: 20}, {1: 10, 2: 25, 3: 1}), [(2, 20, 25), (3, None, 1)])

        props = {0x2000: 1, 0x2001: 0xAA, 0x2002: 0xBB}

        class _PropMockClient(_MockFxp2ForShellGdb):
            def native_call(self, fn_va: int, args: list[int]) -> int:
                return props.get(args[0], 0)

        cli = _PropMockClient()
        sh = Z52PtpShell(cli, color=False)
        with tempfile.TemporaryDirectory() as td:
            out_json = Path(td) / "s1.json"
            buf = io.StringIO()
            with redirect_stdout(buf):
                sh.onecmd(f"prop snapshot s1 0x2000..0x2002 --out {out_json}")
                sh.onecmd("prop list")
            self.assertIn("Captured 3 prop(s)", buf.getvalue())
            self.assertIn("s1: 3 prop(s)", buf.getvalue())
            self.assertTrue(out_json.is_file())
            doc = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(doc["count"], 3)

            # Mutate live prop and diff against both in-memory name and JSON file
            props[0x2001] = 0xCC
            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                sh.onecmd("prop diff s1 live")
                sh.onecmd(f"prop diff {out_json} live")
            out2 = buf2.getvalue()
            self.assertIn("0x00002001", out2)
            self.assertIn("0x000000aa -> 0x000000cc", out2)

    def test_dwarf_symbolization_and_watch_struct_end_to_end(self) -> None:
        import io
        import json
        import struct
        import tempfile
        from contextlib import redirect_stdout
        from pathlib import Path
        from tools.ptp.analysis import SymbolTable
        from z52patch.wl_patch import build_wl_patch

        src_code = (
            "#include <stdint.h>\n"
            "typedef struct z52_test_state {\n"
            "    uint32_t magic;\n"
            "    uint32_t flags;\n"
            "    uint64_t counter;\n"
            "} z52_test_state_t;\n"
            "static uint32_t local_helper(uint32_t x) { return x + 7u; }\n"
            "__attribute__((section(\".text.entry\")))\n"
            "int wl_patch_init(const z52_test_state_t *st) {\n"
            "    return (int)local_helper(st ? st->flags : 0u);\n"
            "}\n"
        )
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            src_c = td_p / "mini.c"
            src_c.write_text(src_code, encoding="utf-8")
            dbg_dir = td_p / "debug_objs"
            dbg_secs: list[dict[str, object]] = []
            _patch, _hdr, syms = build_wl_patch(
                [src_c],
                entry="wl_patch_init",
                loader_id=0x71C6FE73,
                debug_objs_dir=dbg_dir,
                debug_sections_out=dbg_secs,
            )
            self.assertTrue(dbg_secs)
            manifest_p = td_p / "patch_manifest.json"
            manifest_p.write_text(
                json.dumps(
                    {
                        "target": "z52_c120",
                        "symbols": {k: f"{v:#010x}" for k, v in syms.items()},
                        "debug_info": {"objs_dir": "debug_objs", "sections": dbg_secs},
                    }
                ),
                encoding="utf-8",
            )

            st = SymbolTable([manifest_p])
            init_va = st.resolve("wl_patch_init")
            loc = st.symbolize(init_va)
            self.assertIsNotNone(loc)
            assert loc is not None
            self.assertEqual(loc.func, "wl_patch_init")
            self.assertIn("mini.c", loc.file)
            self.assertGreater(loc.line, 0)
            self.assertIn("mini.c:", st.format_va_loc(init_va))

            layout = st.resolve_struct("z52_test_state_t")
            self.assertIsNotNone(layout)
            assert layout is not None
            self.assertEqual(layout.size, 16)
            self.assertEqual([f.name for f in layout.fields], ["magic", "flags", "counter"])

            # Verify `watch --struct` prints all fields on #0 and highlights changed fields on #1
            sample0 = struct.pack("<IIQ", 0x5A353200, 1, 100)
            sample1 = struct.pack("<IIQ", 0x5A353200, 3, 100)

            class _WatchMockClient(_MockFxp2ForShellGdb):
                def watch_memory(self, va: int, length: int, *, interval: float = 0.5, count: int = 0):
                    yield 0, 0.0, sample0[:length], []
                    yield 1, 0.1, sample1[:length], [(4, sample0[4:8], sample1[4:8])]

            sh = Z52PtpShell(_WatchMockClient(), manifests=[manifest_p], color=False)
            buf = io.StringIO()
            with redirect_stdout(buf):
                sh.onecmd("watch 0x0a165f0000 --struct z52_test_state_t --count 2")
            out = buf.getvalue()
            self.assertIn("z52_test_state_t (16 B)", out)
            self.assertIn("magic", out)
            self.assertIn("flags", out)
            self.assertIn("0x00000001 (1) -> 0x00000003 (3)", out)

            buf_flt = io.StringIO()
            with redirect_stdout(buf_flt):
                sh.onecmd("watch 0x0a165f0000 --struct z52_test_state_t --grep flags --count 1")
            out_flt = buf_flt.getvalue()
            self.assertIn("flags", out_flt)
            self.assertNotIn("magic", out_flt)
            self.assertNotIn("counter", out_flt)

            # Silent graceful degradation when debug_objs is removed
            for obj_f in dbg_dir.glob("*.o"):
                obj_f.unlink()
            st_missing = SymbolTable([manifest_p])
            self.assertIsNone(st_missing.symbolize(init_va))
            self.assertIsNone(st_missing.resolve_struct("z52_test_state_t"))

    def test_bp_wp_probe_filter_flags_wire_encoding(self) -> None:
        import struct
        from tools.ptp.fxp2 import Fxp2Client
        from tools.ptp.proto import (
            FXP2_CMD_BP_SET,
            FXP2_CMD_PROBE_ATTACH,
            FXP2_CMD_WP_SET,
            FXP2_DBG_FLAG_COUNT_ONLY,
            FXP2_DBG_FLAG_ONCE,
            FXP2_DBG_SKIP_SHIFT,
            OBS_PROBE_FLAG_FILTER_X0_EQ,
            OBS_PROBE_SKIP_SHIFT,
        )

        sent: list[tuple[int, bytes]] = []

        class _WireCaptureClient(Fxp2Client):
            def __init__(self) -> None:
                pass

            def execute(self, cmd: int, payload: bytes = b"", **_kw: object) -> bytes:
                sent.append((cmd, payload))
                if cmd in (FXP2_CMD_BP_SET, FXP2_CMD_WP_SET):
                    return struct.pack("<6I", 0x10, 0, 0x7, 0, 0, 0)
                if cmd == FXP2_CMD_PROBE_ATTACH:
                    return struct.pack("<II4QII", 0, 1, 0x4080426C, 0x0A10000000, 0x40910000, 0x40804300, 0x94000010, 0x94001000)
                raise AssertionError(f"Unexpected cmd {cmd:#x}")

        cli = _WireCaptureClient()
        cli.bp_set(0x4080426C, slot=2, once=True, skip_hits=59)
        cli.wp_set(0x0A165F001C, width=4, mode="write", slot=1, count_only=True, skip_hits=10)
        cli.probe_attach(0x4080426C, 0x94000010, skip_hits=3, x0_eq=0xCAFE)

        cmd0, p0 = sent[0]
        self.assertEqual(cmd0, FXP2_CMD_BP_SET)
        self.assertEqual(struct.unpack("<QII", p0), (0x4080426C, 2, FXP2_DBG_FLAG_ONCE | (59 << FXP2_DBG_SKIP_SHIFT)))

        cmd1, p1 = sent[1]
        self.assertEqual(cmd1, FXP2_CMD_WP_SET)
        self.assertEqual(
            struct.unpack("<Q4I", p1),
            (0x0A165F001C, 1, 4, 2, FXP2_DBG_FLAG_COUNT_ONLY | (10 << FXP2_DBG_SKIP_SHIFT)),
        )

        cmd2, p2 = sent[2]
        self.assertEqual(cmd2, FXP2_CMD_PROBE_ATTACH)
        self.assertEqual(len(p2), 24)
        self.assertEqual(
            struct.unpack("<QIIQ", p2),
            (0x4080426C, 0x94000010, OBS_PROBE_FLAG_FILTER_X0_EQ | (3 << OBS_PROBE_SKIP_SHIFT), 0xCAFE),
        )

    def test_shell_grep_filters_for_log_tasks_and_watch_struct(self) -> None:
        import io
        from contextlib import redirect_stdout
        from tools.ptp.proto import Fxp2LogChunk, RtosTaskInfo

        class _FilterMockClient(_MockFxp2ForShellGdb):
            def read_tasks(self, limit: int | None = None):
                all_t = [
                    RtosTaskInfo(10, "usb_main", 0x01, 100, 0, 0x40100000, 0, 0xA01000000, 0xA01000100, 0xA01010000, 4096),
                    RtosTaskInfo(20, "lv_disp", 0x04, 120, 1, 0x40200000, 0, 0xA02000000, 0xA02000100, 0xA02010000, 8192),
                    RtosTaskInfo(310, "z52_ptp", 0x01, 180, 0, 0x40932288, 0, 0xA164C0000, 0xA164C0100, 0xA164C0000, 8192),
                ]
                return all_t if limit is None else all_t[:limit]

            def log_stream(self, *, follow: bool = False, max_bytes: int = 3800):
                t1 = "[mod ts=1] noise\n[FX] hel"
                t2 = "lo=42\n[mod ts=2] more\n"
                yield Fxp2LogChunk(40, 40, 0, 2, t1, t1.encode())
                yield Fxp2LogChunk(80, 80, 0, 3, t2, t2.encode())

        sh = Z52PtpShell(_FilterMockClient(), color=False)
        buf = io.StringIO()
        with redirect_stdout(buf):
            sh.onecmd("tasks --grep lv_disp")
            sh.onecmd("tasks --core 0 --stat 0x01")
            sh.onecmd('log --grep "[FX]"')
            sh.onecmd('log --exclude "[mod "')
        out = buf.getvalue()
        self.assertIn("lv_disp", out)
        self.assertIn("1 matching task(s) (scanned 3)", out)
        self.assertIn("2 matching task(s) (scanned 3)", out)
        self.assertEqual(out.count("[FX] hello=42\n"), 2)
        self.assertNotIn("[mod ts=", out)


if __name__ == "__main__":
    unittest.main()
