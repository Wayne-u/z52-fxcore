#!/usr/bin/env python3
"""Headless QEMU USB/IP end-to-end verification for Stage 3 (EventTrace + FrameSample + Hot-Probe).

Verifies on live AArch64 QEMU (`--profile debug`):
  1. FXP2 HELLO advertises EVENT_TRACE | FRAME_SAMPLE | HOT_PROBE capabilities;
     SYSREGS returns ID_AA64DFR0_EL1 + OSLSR_EL1 (Stage 3C Watchpoint readiness probe).
  2. EventTrace captures real LiveView Slot 53 (lv_disp_task_submit) & Slot 5 (lv_window_0)
     before/after pairs (via opt-in Z52\\WL.OBS during active LiveView + live runtime
     TRACE_CTRL START/STOP over USB/IP), quiesces cleanly (callbacks==0), verifies CRC32
     per chunk, and reconstructs call tree + latency + SHA-256 offline on host.
  3. FrameSample captures a real LiveView 64x64 YUV ROI snapshot via z52_mem_to_cacheable()
     + dcache_inv with verified IEEE CRC32 and valid DRAM PA.
  4. Hot-Probe dynamically attaches over USB/IP to an UNHOOKED stock C1.20 BL
     (`0x4080426C -> 0x40357040`, word `0x97ED4B75` inside `fw_ptp_response`) in System DRAM
     `.text`, rejects read-only / non-branch / NOR Flash, triggers it live over PTP + MENU,
     captures real Hot-Probe hits (`slot_id=0x8000, stage=3`) in EventTrace without crashing,
     detaches with verified byte-for-byte restoration of `0x97ED4B75`, and verifies
     `auto_detach=True` on session close.
  5. CLI smoke for `z52_ptp.py sysregs`, `trace dump`, and `probe list`.
"""
from __future__ import annotations

import hashlib
import json
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.ptp import (  # noqa: E402
    FXP2_CMD_SAMPLE_READ,
    OBS_SAMPLE_OP_STATUS,
    OBS_SLOT_HOTPROBE_FLAG,
    Fxp2Client,
    Fxp2Error,
    GdbRspSession,
    QemuUsbIpTransport,
    reconstruct_call_tree,
)
from tools.ptp.gdb_stub import rsp_checksum, rsp_encode_packet  # noqa: E402
from tools.qemu_harness import (  # noqa: E402
    DEFAULT_USBIP_SOCK,
    RUN_DIR,
    QemuSession,
    vfs_stage_files,
)
from z52patch.slots import LOADER_SLOT_BY_ID, LOADER_SLOT_BY_VA  # noqa: E402

# Verified unhooked stock C1.20 BL inside fw_ptp_response (0x4080423C) -> 0x40357040
UNHOOKED_BL_VA = 0x4080426C
UNHOOKED_BL_INSN = 0x97ED4B75
UNHOOKED_BL_TARGET = 0x40357040


def _read_ready_sample(c: Fxp2Client) -> tuple[object, bytes, str]:
    hdr = c.sample_arm(op=OBS_SAMPLE_OP_STATUS)
    assert hdr.state == 3, f"Expected FrameSample state=3 (READY), got {hdr.state}"
    buf = bytearray()
    off = 0
    while off < hdr.total_bytes:
        raw = c.execute(FXP2_CMD_SAMPLE_READ, struct.pack("<II", off, 3840))
        r_off, clen, total_b, chunk_crc, sample_crc, st = struct.unpack_from("<6I", raw, 0)
        assert st == 3 and r_off == off and sample_crc == hdr.crc32
        chunk = raw[24 : 24 + clen]
        assert (zlib.crc32(chunk) & 0xFFFFFFFF) == chunk_crc, "Chunk CRC32 mismatch"
        buf.extend(chunk)
        off += clen
        if clen == 0 or off >= total_b:
            break
    data = bytes(buf)
    assert (zlib.crc32(data) & 0xFFFFFFFF) == hdr.crc32, "Full FrameSample CRC32 mismatch"
    return hdr, data, hashlib.sha256(data).hexdigest()


def main() -> int:
    assert UNHOOKED_BL_VA not in LOADER_SLOT_BY_VA, "Target BL must NOT be a pre-hooked Loader slot"

    loader_bi = ROOT / "build" / "loader_debug" / "eg2270_loader.bi"
    wl_patch = ROOT / "build" / "sd_card_debug" / "Z52" / "WL.PATCH"
    for p in (loader_bi, wl_patch):
        if not p.is_file():
            raise SystemExit(f"Missing debug build artifact: {p}")

    usbip_sock = DEFAULT_USBIP_SOCK
    log_path = RUN_DIR / "z52_observer_e2e.log"

    print(f"[*] Starting headless QEMU with --usbip {usbip_sock} ...")
    with QemuSession(loader_bi, log_path=log_path, usbip_sock=usbip_sock) as sess:
        assert sess.qmp is not None
        q = sess.qmp
        print("[+] LiveView reached; staging WL.PATCH + WL.DBG + WL.OBS ...")
        vfs_stage_files(
            {
                "Z52\\WL.PATCH": wl_patch.read_bytes(),
                "Z52\\WL.DBG": b"1",
                "Z52\\WL.OBS": b"1",
            },
            qmp=q,
            generation=1,
        )
        lst = q.wait_loader("OK", timeout=45.0)
        print(f"[+] Loader v3 OK: {lst}")
        # Let active LiveView stream real Slot 53 frames + capture FrameSample before USB/IP attaches
        time.sleep(1.0)

        with QemuUsbIpTransport(str(usbip_sock), timeout=15.0) as tr:
            c = Fxp2Client(tr)
            h = c.hello()
            assert (h.caps & (0x7 << 9)) == (0x7 << 9), f"Observer caps missing in HELLO: {h.caps:#x}"
            sr = c.sysregs()
            print(
                f"[+] [Stage 3C Prep] SYSREGS: ID_AA64DFR0_EL1={sr.id_aa64dfr0_el1:#018x}, "
                f"OSLSR_EL1={sr.oslsr_el1:#018x}"
            )

            # --- 1. Stage 3A: Drain real LiveView Slot 53 EventTrace + offline call-tree ---
            st_stop = c.trace_stop()
            assert not st_stop.running and st_stop.accepting == 2 and st_stop.callbacks == 0
            events, last_chunk, raw_sha = c.trace_drain()
            slot_names = {sid: s.name for sid, s in LOADER_SLOT_BY_ID.items()}
            analysis = reconstruct_call_tree(events, cntfrq_el0=last_chunk.cntfrq_el0, slot_names=slot_names)
            print(
                f"[+] [Stage 3A EventTrace] captured={len(events)} events, "
                f"paired={analysis['paired_calls']}, stats={analysis['slot_stats']}, "
                f"sha256={raw_sha[:16]}..."
            )
            assert len(events) >= 4, f"Expected >=4 LiveView trace events, got {len(events)}"
            assert int(analysis["paired_calls"]) >= 2, f"Expected >=2 paired calls, got {analysis['paired_calls']}"
            assert any(ev.slot_id == 53 for ev in events), "Expected Slot 53 (lv_disp_task_submit) events"

            # --- 2. Stage 3A: Read real LiveView FrameSample (64x64 Y+UV ROI, CRC32 verified) ---
            hdr, smp_bytes, smp_sha = _read_ready_sample(c)
            print(
                f"[+] [Stage 3A FrameSample] fmt={hdr.fmt} crop={hdr.crop_w}x{hdr.crop_h} "
                f"roi={hdr.roi_w}x{hdr.roi_h} y_pa={hdr.y_pa:#x} bytes={hdr.total_bytes} "
                f"(y={hdr.y_bytes}, uv={hdr.uv_bytes}) crc32={hdr.crc32:#010x} sha256={smp_sha[:16]}..."
            )
            assert (0x0840000000 <= hdr.y_pa < 0x0900000000) or (0x0A00000000 <= hdr.y_pa < 0x0A40000000), (
                f"Unexpected y_pa={hdr.y_pa:#x}"
            )
            assert hdr.y_bytes == 64 * 64 and hdr.total_bytes == len(smp_bytes)

            # --- 3. Stage 3B: Runtime Hot-Probe on UNHOOKED stock C1.20 BL (0x4080426C -> 0x40357040) ---
            orig_word = struct.unpack("<I", c.mem_read(UNHOOKED_BL_VA, 4, width=4))[0]
            assert orig_word == UNHOOKED_BL_INSN, f"Expected {UNHOOKED_BL_INSN:#010x}, got {orig_word:#010x}"

            # Redline: must reject without UNLOCK_WRITE
            try:
                c.probe_attach(UNHOOKED_BL_VA, UNHOOKED_BL_INSN)
                raise AssertionError("PROBE_ATTACH succeeded without UNLOCK_WRITE!")
            except Fxp2Error as exc:
                assert exc.status == 3, f"Expected ERR_READ_ONLY(3), got {exc}"

            c.unlock_write()
            try:
                # Redline: must reject NOR Flash address
                try:
                    c.probe_attach(0x45980000, UNHOOKED_BL_INSN)
                    raise AssertionError("PROBE_ATTACH allowed NOR Flash!")
                except Fxp2Error as exc:
                    assert exc.status == 7, f"Expected ERR_FLASH_FORBIDDEN(7), got {exc}"

                # Redline: must reject non-B/BL instruction (NOP)
                try:
                    c.probe_attach(UNHOOKED_BL_VA, 0xD503201F)
                    raise AssertionError("PROBE_ATTACH allowed NOP!")
                except Fxp2Error as exc:
                    assert exc.status == 2, f"Expected ERR_BAD_ARG(2), got {exc}"

                # Dynamically attach Hot-Probe #0
                att = c.probe_attach(UNHOOKED_BL_VA, UNHOOKED_BL_INSN)
                print(
                    f"[+] [Stage 3B Hot-Probe] Attached #{att.probe_id} at {att.callsite_va:#010x} "
                    f"(PA={att.phys_pa:#012x}) -> tramp={att.tramp_va:#010x}, "
                    f"orig_target={att.orig_target:#010x}, insn {att.orig_insn:#010x} -> {att.patched_insn:#010x}"
                )
                assert att.probe_id == 0 and att.is_link
                assert 0x0A00000000 <= att.phys_pa < 0x0A40000000
                assert att.orig_target == UNHOOKED_BL_TARGET
                live_patched = struct.unpack("<I", c.mem_read(UNHOOKED_BL_VA, 4, width=4))[0]
                assert live_patched == att.patched_insn and live_patched != UNHOOKED_BL_INSN

                # Start fresh ABA generation (accepting 2 -> 3) & trigger fw_ptp_response + MENU!
                st_hp = c.trace_start(slot_mask=(1 << 28) | (1 << 5), probe_mask=0xFFFF)
                assert st_hp.running and st_hp.accepting == 3
                c.status()
                c.status()
                q.key("menu", hold=0.60, delay=0.90)
                st_hp_stop = c.trace_stop()
                assert not st_hp_stop.running and st_hp_stop.accepting == 4 and st_hp_stop.callbacks == 0

                hp_events, hp_chunk, hp_sha = c.trace_drain()
                plist = c.probe_list()
                hp_only = [ev for ev in hp_events if ev.slot_id == (OBS_SLOT_HOTPROBE_FLAG | 0)]
                print(
                    f"[+] [Stage 3B Hot-Probe] Live MENU trigger: total_events={len(hp_events)}, "
                    f"probe0_events={len(hp_only)}, slot[0].hit_count={plist.slots[0].hit_count}, "
                    f"sha256={hp_sha[:16]}..."
                )
                assert plist.active_count == 1 and plist.slots[0].hit_count > 0
                assert len(hp_only) > 0 and all(ev.stage == 3 for ev in hp_only)

                # Detach Hot-Probe #0 and verify byte-for-byte restoration of stock instruction
                detached, rem = c.probe_detach(0)
                assert detached == 1 and rem == 0
                restored_word = struct.unpack("<I", c.mem_read(UNHOOKED_BL_VA, 4, width=4))[0]
                assert restored_word == UNHOOKED_BL_INSN, (
                    f"Instruction NOT restored! got {restored_word:#010x} != {UNHOOKED_BL_INSN:#010x}"
                )
                print(
                    f"[+] [Stage 3B Hot-Probe] Detached & verified byte-exact restore: "
                    f"{restored_word:#010x} == {UNHOOKED_BL_INSN:#010x}"
                )

                # Also verify auto_detach=True restores automatically on session close
                att2 = c.probe_attach(UNHOOKED_BL_VA, UNHOOKED_BL_INSN, auto_detach=True)
                assert struct.unpack("<I", c.mem_read(UNHOOKED_BL_VA, 4, width=4))[0] == att2.patched_insn
            finally:
                c.lock_write()

            tr.reopen_session(session_id=2)
            c.hello()
            auto_restored = struct.unpack("<I", c.mem_read(UNHOOKED_BL_VA, 4, width=4))[0]
            assert auto_restored == UNHOOKED_BL_INSN, f"Auto-detach failed: {auto_restored:#010x}"
            assert c.probe_list().active_count == 0
            print(f"[+] [Stage 3B Hot-Probe] Session close auto-detach verified: {auto_restored:#010x}")

            # --- 3C: Stage 3C Non-Halting Hardware Watchpoint (EC=0x35 -> single-step EC=0x33 re-arm) ---
            wp_addr = 0x0A165EFD00
            c.unlock_write()
            try:
                c.wp_clear(0xFFFFFFFF, reset_hits=True)
                am, _hs, sm = c.wp_set(wp_addr, width=4, mode="write", slot=0)
                assert am == 1 and sm != 0, f"WP set failed: active_mask={am:#x} synced={sm:#x}"
                # Trigger 2 consecutive writes to the watched 4B word
                c.mem_write(wp_addr, struct.pack("<I", 0x11223344), width=4)
                c.mem_write(wp_addr, struct.pack("<I", 0x55667788), width=4)
                ws = c.wp_read()
                print(
                    f"[+] [Stage 3C Watchpoint] active={ws.active_mask:#x} synced={ws.synced_cpu_mask:#x} "
                    f"hits={ws.hit_seq} step_rearms={ws.step_total} "
                    f"last_PC={ws.hits[-1].elr_el1:#x} FAR={ws.hits[-1].far_el1:#x}"
                    if ws.hits else
                    f"[!] [Stage 3C Watchpoint] hits={ws.hit_seq} step_rearms={ws.step_total}"
                )
                assert ws.hit_seq >= 2 and ws.step_total >= 2, (
                    f"Expected >=2 Watchpoint hits & single-step re-arms, got hits={ws.hit_seq} steps={ws.step_total}"
                )
                assert all(h.far_el1 == wp_addr and h.is_write for h in ws.hits[-2:])
                assert struct.unpack("<I", c.mem_read(wp_addr, 4, width=4))[0] == 0x55667788

                # Clear WP and verify subsequent write produces 0 new hits
                c.wp_clear(0xFFFFFFFF, reset_hits=False)
                c.mem_write(wp_addr, struct.pack("<I", 0x99AABBCC), width=4)
                ws2 = c.wp_read()
                assert ws2.active_mask == 0 and ws2.hit_seq == ws.hit_seq
                print(f"[+] [Stage 3C Watchpoint] Cleared & verified zero further hits (hit_seq={ws2.hit_seq})")

                # --- 3D. 6-slot HW Execution Breakpoint (DBGBVR0..5, EC=0x31) + Full 31-GPR Snapshot ---
                c.bp_clear(0xFFFFFFFF, reset_hits=True)
                # Verify safety redlines: Loader cave + stock VBAR + our .text.vbar must reject with BAD_ARG
                for _bad_va in (0x408D4000, 0x40168800, sr.vbar_el1 + 0x10):
                    try:
                        c.bp_set(_bad_va, slot=0)
                        raise AssertionError(f"Expected BAD_ARG for protected VA {_bad_va:#x}")
                    except Fxp2Error as _e:
                        assert _e.status == 0x0002, f"Unexpected status for {_bad_va:#x}: {_e}"
                am_bp, _hs_bp, sm_bp = c.bp_set(UNHOOKED_BL_VA, slot=0)
                assert (am_bp & (1 << 4)) != 0 and sm_bp != 0, f"BP set failed: am={am_bp:#x} sm={sm_bp:#x}"
                # Trigger fw_ptp_response via status() -> executes 0x4080426c -> EC=0x31!
                _ = c.status()
                ds = c.dbg_snap()
                assert ds.hit_seq >= 1 and ds.snap is not None, f"Expected BP hit & full snap, got {ds}"
                assert ds.snap.is_breakpoint and ds.snap.elr_el1 == UNHOOKED_BL_VA, (
                    f"Unexpected BP snap: {ds.snap}"
                )
                assert ds.snap.sp > 0x0A00000000 and len(ds.snap.regs) == 31
                print(
                    f"[+] [Stage 3C HW Breakpoint] active={ds.active_mask:#x} synced={ds.synced_cpu_mask:#x} "
                    f"hits={ds.hit_seq} snap_PC={ds.snap.elr_el1:#x} SP={ds.snap.sp:#x} LR={ds.snap.regs[30]:#x}"
                )
                c.bp_clear(0xFFFFFFFF, reset_hits=True)
            finally:
                try:
                    c.bp_clear(0xFFFFFFFF, reset_hits=False)
                    c.wp_clear(0xFFFFFFFF, reset_hits=False)
                except Exception:
                    pass
                c.lock_write()

            # --- 3E. Standard AArch64 GDB RSP Live Stub E2E over real TCP socketpair ---
            def _gdb_rpc(sock: socket.socket, pkt: str, no_ack: bool = False) -> list[bytes]:
                sock.sendall(rsp_encode_packet(pkt))
                buf = bytearray()
                out: list[bytes] = []
                while True:
                    while buf and buf[0] in (0x2B, 0x2D):
                        del buf[0]
                    st_i = buf.find(b"$")
                    if st_i >= 0:
                        en_i = buf.find(b"#", st_i + 1)
                        if en_i != -1 and len(buf) >= en_i + 3:
                            body = bytes(buf[st_i + 1 : en_i])
                            assert int(buf[en_i + 1 : en_i + 3], 16) == rsp_checksum(body)
                            del buf[: en_i + 3]
                            if not no_ack:
                                sock.sendall(b"+")
                            out.append(body)
                            if not (body.startswith(b"O") and body != b"OK"):
                                return out
                            continue
                    ck = sock.recv(4096)
                    assert ck, "GDB stub EOF"
                    buf.extend(ck)

            s_srv, s_cli = socket.socketpair()
            s_cli.settimeout(10.0)
            gsess = GdbRspSession(c, s_srv, allow_write=False, poll_interval=0.02)
            gt = threading.Thread(target=gsess.serve, daemon=True)
            gt.start()
            try:
                sup = _gdb_rpc(s_cli, "qSupported:hwbreak+")[0].decode()
                assert "QStartNoAckMode+" in sup and "hwbreak+" in sup
                assert _gdb_rpc(s_cli, "QStartNoAckMode")[0] == b"OK"
                xml_b = _gdb_rpc(s_cli, "qXfer:features:read:target.xml:0,1000", no_ack=True)[0]
                assert ET.fromstring(xml_b[1:].decode()).findtext("architecture") == "aarch64"
                tinfo = _gdb_rpc(s_cli, "qfThreadInfo", no_ack=True)[0].decode()
                assert tinfo.startswith("m")
                g_hex = _gdb_rpc(s_cli, "g", no_ack=True)[0].decode()
                assert len(g_hex) == (33 * 8 + 4) * 2
                mem4 = bytes.fromhex(_gdb_rpc(s_cli, f"m{UNHOOKED_BL_VA:x},4", no_ack=True)[0].decode())
                assert struct.unpack("<I", mem4)[0] == UNHOOKED_BL_INSN
                # Arm HW BP via standard GDB Z1, trigger via `c` (dbg_snap itself triggers fw_ptp_response!), verify T05hwbreak!
                assert _gdb_rpc(s_cli, f"Z1,{UNHOOKED_BL_VA:x},4", no_ack=True)[0] == b"OK"
                c_pkts = _gdb_rpc(s_cli, "c", no_ack=True)
                assert c_pkts[-1].startswith(b"T05hwbreak:;"), f"Expected T05hwbreak, got {c_pkts}"
                snap_pc = struct.unpack("<Q", bytes.fromhex(_gdb_rpc(s_cli, "p20", no_ack=True)[0].decode()))[0]
                assert snap_pc == UNHOOKED_BL_VA
                assert _gdb_rpc(s_cli, "D", no_ack=True)[0] == b"OK"
                print(f"[+] [Stage 3E GDB RSP Live Stub] target.xml + threads + mem + Z1 HW BP -> T05hwbreak (PC={snap_pc:#x}) ALL OK!")
            finally:
                s_cli.close()
                gt.join(timeout=5.0)
                s_srv.close()

        # --- 4. CLI smoke checks ---
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            sysregs_out = subprocess.check_output(
                [sys.executable, str(ROOT / "tools" / "z52_ptp.py"), "--usbip", str(usbip_sock), "sysregs"],
                text=True,
            )
            assert "id_aa64dfr0_el1" in sysregs_out and "oslsr_el1" in sysregs_out and "BRPs=" in sysregs_out

            dis_out = subprocess.check_output(
                [sys.executable, str(ROOT / "tools" / "z52_ptp.py"), "--usbip", str(usbip_sock), "disasm", f"{UNHOOKED_BL_VA:#x}", "4"],
                text=True,
            )
            assert "bl" in dis_out.lower()

            trace_json = td_p / "trace.json"
            subprocess.check_call(
                [
                    sys.executable, str(ROOT / "tools" / "z52_ptp.py"),
                    "--usbip", str(usbip_sock),
                    "trace", "dump", "--out", str(trace_json),
                ]
            )
            tdoc = json.loads(trace_json.read_text(encoding="utf-8"))
            assert len(tdoc["events"]) >= 1 and len(tdoc["raw_sha256"]) == 64

            plist_out = subprocess.check_output(
                [sys.executable, str(ROOT / "tools" / "z52_ptp.py"), "--usbip", str(usbip_sock), "probe", "list"],
                text=True,
            )
            assert "Hot-Probes: active=0/16" in plist_out
            print("[+] [Stage 3 CLI] `sysregs`, `trace dump`, `probe list` ALL OK!")

    print("[+] STAGE 3 QEMU USB/IP E2E ALL PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
