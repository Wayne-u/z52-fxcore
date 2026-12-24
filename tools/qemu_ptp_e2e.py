#!/usr/bin/env python3
"""Headless QEMU USB/IP end-to-end verification for Stage 2 (`--profile debug` FXP2).

Verifies:
  1. Without Z52\\WL.DBG: 100% stock passthrough (130 PTP ops, FXP2 HELLO -> 0x2005).
  2. With Z52\\WL.DBG staged in QSD2: 134 PTP ops (0x95E0..0x95E3), HELLO, IDENTITY,
     STATUS, SYSREGS, TRANSLATE, MEM_READ, invalid-VA fault rejection, read-only default,
     UNLOCK_WRITE + RAM write/readback + Flash write hard-rejection, disconnect/reopen
     session auto-revoking write lock, `tasks` enumeration, and `stack <tid>` inspection.
  3. Menu state (where periodic_tick 0x41013668 does NOT run): proves independent RTOS
     task stays alive (`task_ticks` advances) and `SYSREGS`/`TRANSLATE`/`MEM_READ`/`tasks`
     work cleanly in Menu as well as LiveView.
"""
from __future__ import annotations

import json
import struct
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.ptp import (  # noqa: E402
    FXP2_MEM_FLAG_BYPASS_TRANSLATE,
    FXP2_OP_HELLO,
    Fxp2Client,
    Fxp2Error,
    QemuUsbIpTransport,
    RC_OP_NOT_SUPPORTED,
)
from tools.qemu_harness import (  # noqa: E402
    DEFAULT_USBIP_SOCK,
    RUN_DIR,
    QemuSession,
    vfs_stage_files,
)


def main() -> int:
    loader_bi = ROOT / "build" / "loader_debug" / "eg2270_loader.bi"
    loader_manifest = ROOT / "build" / "loader_debug" / "loader_manifest.json"
    wl_patch = ROOT / "build" / "sd_card_debug" / "Z52" / "WL.PATCH"
    for p in (loader_bi, loader_manifest, wl_patch):
        if not p.is_file():
            raise SystemExit(f"Missing debug build artifact: {p}")
    expected_loader_id = int(json.loads(loader_manifest.read_text(encoding="utf-8"))["loader_id"], 16)

    usbip_sock = DEFAULT_USBIP_SOCK
    log_path = RUN_DIR / "z52_ptp_e2e.log"

    print(f"[*] Starting headless QEMU with --usbip {usbip_sock} ...")
    with QemuSession(loader_bi, log_path=log_path, usbip_sock=usbip_sock) as sess:
        assert sess.qmp is not None
        q = sess.qmp
        print("[+] LiveView reached; staging debug WL.PATCH (no WL.DBG yet) ...")
        vfs_stage_files({"Z52\\WL.PATCH": wl_patch.read_bytes()}, qmp=q, generation=1)
        lst = q.wait_loader("OK", timeout=45.0)
        print(f"[+] Loader v3 OK: {lst}")
        time.sleep(0.5)

        # --- Phase 1: No WL.DBG -> stock 130 ops & HELLO returns 0x2005 ---
        with QemuUsbIpTransport(str(usbip_sock), timeout=15.0) as tr:
            di_off = tr.get_device_info()
            print(f"[+] [No WL.DBG] Device={di_off.manufacturer} {di_off.model} ops={len(di_off.operations)}")
            assert len(di_off.operations) == 130, f"Expected 130 stock ops, got {len(di_off.operations)}"
            assert FXP2_OP_HELLO not in di_off.operations
            resp_off = tr.transaction(FXP2_OP_HELLO, expect_data=True)
            assert resp_off.code == RC_OP_NOT_SUPPORTED, f"Expected 0x2005, got {resp_off.code:#06x}"
            print("[+] [No WL.DBG] Verified 130 stock ops and 0x2005 gate rejection")

        # --- Phase 2: Stage Z52\WL.DBG -> 134 ops & full LiveView FXP2 monitor ---
        vfs_stage_files({"Z52\\WL.PATCH": wl_patch.read_bytes(), "Z52\\WL.DBG": b"1"}, qmp=q, generation=2)
        time.sleep(0.4)  # let background RTOS task refresh gate (~50ms period)

        with QemuUsbIpTransport(str(usbip_sock), timeout=15.0) as tr:
            di_on = tr.get_device_info()
            print(f"[+] [WL.DBG ON] ops={len(di_on.operations)} (0x95E0 present={FXP2_OP_HELLO in di_on.operations})")
            assert len(di_on.operations) == 134, f"Expected 134 ops, got {len(di_on.operations)}"
            assert all(op in di_on.operations for op in (0x95E0, 0x95E1, 0x95E2, 0x95E3))

            c = Fxp2Client(tr)
            h = c.hello()
            assert h.gate_active and h.task_running and not h.write_unlocked
            assert h.loader_id == expected_loader_id
            ident = c.identity()
            assert ident.target == "z52_c120" and ident.task_id > 0 and ident.task_ticks > 0
            print(f"[+] [LiveView] HELLO + IDENTITY OK (task_id={ident.task_id}, ticks={ident.task_ticks})")

            sr = c.sysregs()
            assert sr.current_el == 0x4, f"Unexpected CurrentEL={sr.current_el:#x}"
            assert sr.ttbr0_el1 != 0
            assert 0x40900000 <= sr.vbar_el1 < 0x40B80000 and (sr.vbar_el1 & 0x7FF) == 0, (
                f"Expected 2 KiB-aligned wrapper VBAR_EL1 in WL.PATCH RX, got {sr.vbar_el1:#x}"
            )
            print(f"[+] [LiveView] SYSREGS OK (TTBR0={sr.ttbr0_el1:#x}, VBAR={sr.vbar_el1:#x}, OSLSR={sr.oslsr_el1:#x})")

            cd0 = c.crash_dump()
            assert cd0.magic == 0x4242355A and cd0.vbar_active_va == sr.vbar_el1
            assert cd0.vbar_installed_mask != 0 and not cd0.crash_valid
            print(f"[+] [LiveView] VBAR_EL1 Blackbox OK (installed_mask={cd0.vbar_installed_mask:#x})")

            tr_ram = c.translate(0x0A165F0000)
            assert not tr_ram.fault and not tr_ram.is_device and not tr_ram.is_flash
            tr_flash = c.translate(0x45980000)
            assert tr_flash.is_flash
            tr_bad = c.translate(0xDEADBEEF0000)
            assert tr_bad.fault
            print(f"[+] [LiveView] TRANSLATE OK (RAM PA={tr_ram.pa:#x}, flash={tr_flash.is_flash}, bad_fault={tr_bad.fault})")

            gate_hdr = c.mem_read(0x0A165F0000, 16, width=4)
            assert gate_hdr[:4] == b"G25Z" or gate_hdr[:4] == b"Z52G" or struct.unpack("<I", gate_hdr[:4])[0] == 0x5A353247
            print(f"[+] [LiveView] MEM_READ OK (gate magic={struct.unpack('<I', gate_hdr[:4])[0]:#010x})")

            # Illegal address must fail cleanly with FXP2_ST_ERR_FAULT (4)
            try:
                c.mem_read(0xDEADBEEF0000, 4, width=4)
                raise AssertionError("Expected Fxp2Error on unmapped address")
            except Fxp2Error as exc:
                assert exc.status == 4, f"Expected ERR_FAULT(4), got {exc}"
            print("[+] [LiveView] Illegal address rejected cleanly (ERR_FAULT)")

            # Stage 2B: Deliberately bypass AT S1E1R pre-check to trigger a REAL CPU Data Abort (EC=0x25)
            # and verify VBAR_EL1 +0x200 recovers gracefully without crashing the camera!
            try:
                c.mem_read(0xDEADBEEF0000, 4, width=4, flags=FXP2_MEM_FLAG_BYPASS_TRANSLATE)
                raise AssertionError("Expected Fxp2Error on bypassed unmapped address Data Abort")
            except Fxp2Error as exc:
                assert exc.status == 4, f"Expected ERR_FAULT(4) after Data Abort, got {exc}"
            cd1 = c.crash_dump()
            assert cd1.probe_fault_total >= 1, f"Expected probe_fault_total>=1, got {cd1.probe_fault_total}"
            assert cd1.last_fault_far == 0xDEADBEEF0000, f"Unexpected fault FAR={cd1.last_fault_far:#x}"
            assert ((cd1.last_fault_esr >> 26) & 0x3F) == 0x25, f"Unexpected fault ESR={cd1.last_fault_esr:#x}"
            assert not cd1.crash_valid, "Probe Data Abort must NOT trigger crash blackbox"
            # Camera must still be completely alive and responsive after Data Abort recovery
            assert struct.unpack("<I", c.mem_read(0x0A165F0000, 4, width=4))[0] == 0x5A353247
            print(
                f"[+] [Stage 2B] Real CPU Data Abort recovered cleanly! "
                f"(probe_faults={cd1.probe_fault_total}, ESR={cd1.last_fault_esr:#x}, FAR={cd1.last_fault_far:#x})"
            )

            # Read-only default -> MEM_WRITE must fail with ERR_READ_ONLY (3)
            scratch_va = 0x0A165EFD00  # unused tail of QSD2 page
            try:
                c.mem_write(scratch_va, struct.pack("<I", 0x12345678), width=4)
                raise AssertionError("Expected ERR_READ_ONLY before unlock")
            except Fxp2Error as exc:
                assert exc.status == 3, f"Expected ERR_READ_ONLY(3), got {exc}"

            # Unlock write -> safe RAM write works, Flash write STILL hard-rejected (7)
            unlocked, _gen, _ticks = c.unlock_write()
            assert unlocked == 1
            c.mem_write(scratch_va, struct.pack("<I", 0xA55A1234), width=4)
            rb = struct.unpack("<I", c.mem_read(scratch_va, 4, width=4))[0]
            assert rb == 0xA55A1234, f"Write readback mismatch: {rb:#x}"
            try:
                c.mem_write(0x45980000, struct.pack("<I", 0xDEADBEEF), width=4)
                raise AssertionError("Expected ERR_FLASH_FORBIDDEN on SNOR_USER")
            except Fxp2Error as exc:
                assert exc.status == 7, f"Expected ERR_FLASH_FORBIDDEN(7), got {exc}"
            print("[+] [LiveView] UNLOCK_WRITE + RAM write/readback + Flash hard-forbid OK")

            # Enumerate live RTOS tasks & inspect stack
            tasks = c.read_tasks()
            assert len(tasks) >= 20, f"Expected >=20 RTOS tasks, got {len(tasks)}"
            dbg_task = next((t for t in tasks if t.tid == ident.task_id), None)
            assert dbg_task is not None, f"Debug task tid={ident.task_id} not in TCB table"
            stk = c.read_task_stack(ident.task_id)
            assert stk.task.stack_size == 8192 and stk.high_water_bytes > 0
            print(f"[+] [LiveView] tasks={len(tasks)}, debug task tid={dbg_task.tid} stack_hwm={stk.high_water_bytes}/{stk.task.stack_size}B")

            # Disconnect/reopen session MUST auto-revoke write lock
            tr.reopen_session(session_id=2)
            h2 = c.hello()
            assert not h2.write_unlocked, "Write unlock was NOT revoked across session reopen!"
            try:
                c.mem_write(scratch_va, struct.pack("<I", 0xCAFEBABE), width=4)
                raise AssertionError("Write succeeded after session reopen!")
            except Fxp2Error as exc:
                assert exc.status == 3, f"Expected ERR_READ_ONLY(3), got {exc}"
            print("[+] [LiveView] Session close/reopen auto-revoked write lock OK")

            # --- Phase 3: Enter Menu (periodic_tick stopped!) and verify FXP2 stays online ---
            for attempt in range(4):
                q.key("menu", hold=0.45, delay=1.20)
                t0 = time.monotonic()
                while time.monotonic() - t0 < 5.0:
                    if q.menu_state() is not None:
                        break
                    time.sleep(0.2)
                if q.menu_state() is not None:
                    break
            ms = q.menu_state()
            assert ms is not None, "Camera did not enter Menu after pressing MENU"
            st_m1 = c.status()
            time.sleep(0.25)
            st_m2 = c.status()
            assert st_m1.disp_va_state == 2, f"Expected menu disp_va_state=2, got {st_m1.disp_va_state}"
            assert st_m2.task_ticks > st_m1.task_ticks, (
                f"RTOS debug task stalled in Menu: {st_m1.task_ticks} -> {st_m2.task_ticks}"
            )
            sr_m = c.sysregs()
            assert sr_m.vbar_el1 == sr.vbar_el1
            tr_m = c.translate(0x0A165F0000)
            assert not tr_m.fault
            rd_m = c.mem_read(0x0A165F0000, 4, width=4)
            assert struct.unpack("<I", rd_m)[0] == 0x5A353247
            tasks_m = c.read_tasks()
            assert len(tasks_m) >= 20
            print(
                f"[+] [Menu page={ms.page:#x}] Independent RTOS task alive "
                f"(ticks {st_m1.task_ticks} -> {st_m2.task_ticks}), SYSREGS/TRANSLATE/MEM_READ/tasks OK!"
            )

            # Stage 2B: Pull real stock runtime logs via FXP2_CMD_LOG_READ
            lchunk = c.log_read(0, max_bytes=3800)
            print(
                f"[+] [Stage 2B] stock log ring: entries={lchunk.entry_count}, "
                f"written={lchunk.total_written}B, dropped={lchunk.dropped_bytes}B, chunk={len(lchunk.raw)}B"
            )
            if lchunk.text:
                for line in lchunk.text.splitlines()[:5]:
                    print(f"    | {line}")
            assert lchunk.entry_count > 0 and lchunk.total_written > 0 and len(lchunk.raw) > 0, (
                "Expected real stock runtime log entries in ring buffer!"
            )

            # Also verify Slot 68 (fw_rtos_printf 0x40C05710 AAPCS64 va_list capture) live on AArch64!
            c.unlock_write()
            fmt_va = 0x0A165EFD20
            c.mem_write(fmt_va, b"stage2b_printf=%d hex=0x%x\x00\x00\x00\x00\x00\x00", width=4)
            # Snapshot cursor right before calling fw_rtos_printf so we don't have to wade through old mod logs
            pre_seq = c.log_read(0, max_bytes=16).total_written
            c.native_call(0x40C05710, [fmt_va, 2026, 0xBEEF])
            c.lock_write()
            collected = ""
            cur_seq = pre_seq
            for _ in range(8):
                ch = c.log_read(cur_seq, max_bytes=3800)
                collected += ch.text
                cur_seq = ch.next_seq
                if "stage2b_printf=2026 hex=0xbeef" in collected or cur_seq >= ch.total_written:
                    break
            assert "stage2b_printf=2026 hex=0xbeef" in collected, (
                f"Expected fw_rtos_printf formatted line in log ring, got: {collected[:400]!r}"
            )
            print("[+] [Stage 2B] Live fw_rtos_printf (0x40C05710) AAPCS64 va_list capture verified!")

        # CLI smoke for `z52_ptp.py crash-dump` and `z52_ptp.py log`
        cd_cli = subprocess.check_output(
            [sys.executable, str(ROOT / "tools" / "z52_ptp.py"), "--usbip", str(usbip_sock), "crash-dump"],
            text=True,
        )
        assert "VBAR_EL1:" in cd_cli and "probe_faults=" in cd_cli, f"Unexpected crash-dump CLI output: {cd_cli}"
        log_cli = subprocess.check_output(
            [sys.executable, str(ROOT / "tools" / "z52_ptp.py"), "--usbip", str(usbip_sock), "log"],
            text=True,
        )
        assert len(log_cli.strip()) > 0, "Expected non-empty output from `z52_ptp.py log`"
        print("[+] [Stage 2B] CLI `z52_ptp.py crash-dump` & `z52_ptp.py log` OK!")

    print("[+] STAGE 2 QEMU USB/IP E2E ALL PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
