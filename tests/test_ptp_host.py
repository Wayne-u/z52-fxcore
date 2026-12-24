"""Host-side FXP2 client, RTOS inspection, SD card toolchain, and WPD transport unit tests."""
from __future__ import annotations

import io
import struct
import tempfile
import unittest
import zlib
from pathlib import Path

from tools.ptp import (
    DEFAULT_SD_STAGING_VA,
    FXP2_CAP_FS_LIST,
    FXP2_CAP_FS_PIPELINE,
    FXP2_CAP_FS_STREAM,
    FXP2_CMD_CRASH_DUMP,
    FXP2_CMD_IDENTITY,
    FXP2_CMD_LOG_READ,
    FXP2_CMD_MEM_READ,
    FXP2_CMD_STATUS,
    FXP2_CTRL_CANCEL,
    FXP2_CTRL_UNLOCK_WRITE,
    FXP2_MAGIC,
    FXP2_OP_CONTROL,
    FXP2_OP_FETCH,
    FXP2_OP_HELLO,
    FXP2_OP_SUBMIT,
    FXP2_ST_OK,
    Fxp2Client,
    Fxp2Error,
    Fxp2Hello,
    Fxp2LogChunk,
    Fxp2Translate,
    PtpResponse,
    PtpTransport,
    RC_DEVICE_BUSY,
    RC_OK,
    SdCardError,
    SdCardFs,
    SdDirEntry,
    SymbolTable,
    normalize_sd_path,
)
from tools.ptp.sd import _temp_sibling_path
from tools.ptp.wpd_bridge import WslWpdTransport
from z52patch.target import TargetProfile, Z52_C120_PROFILE, load_target, make_mock_target_profile
from z52patch.wl_patch import WL_DATA_VA, WL_EFFECTIVE_CODE_MAX, WL_LOAD_VA, pack_wl_patch


class _MockTransport(PtpTransport):
    def __init__(self) -> None:
        super().__init__()
        self.mem: dict[int, bytes] = {}
        self.pending: tuple[int, int, bytes] | None = None
        self.poll_busy_left = 0
        self.unlocked = 0
        self.gen = 7

    def open(self) -> None:
        self._session_open = True

    def close(self) -> None:
        self._session_open = False

    def transaction(self, opcode, params=(), *, data=None, expect_data=False) -> PtpResponse:
        if opcode == FXP2_OP_HELLO:
            return PtpResponse(
                RC_OK,
                data=struct.pack("<10I", FXP2_MAGIC, 1, 6 | self.unlocked, 1, self.gen, 2048, 4096, 0x4EDF0C8E, 99, 0x7F),
            )
        if opcode == FXP2_OP_CONTROL:
            if params[0] == FXP2_CTRL_UNLOCK_WRITE:
                self.unlocked = 1
            elif params[0] == FXP2_CTRL_CANCEL:
                self.gen += 1
            return PtpResponse(RC_OK, params=(self.unlocked, self.gen, 100))
        if opcode == FXP2_OP_SUBMIT:
            assert data is not None
            magic, rid, sid, gen, cmd, _fl, blen = struct.unpack_from("<IIIIHHI", data, 0)
            assert magic == FXP2_MAGIC and sid == 1 and gen == self.gen
            self.pending = (rid, cmd, data[24 : 24 + blen])
            self.poll_busy_left = 1
            return PtpResponse(RC_OK, params=(rid,))
        if opcode == FXP2_OP_FETCH:
            if self.poll_busy_left > 0:
                self.poll_busy_left -= 1
                return PtpResponse(RC_DEVICE_BUSY)
            assert self.pending is not None
            rid, cmd, body = self.pending
            self.pending = None
            if cmd == FXP2_CMD_MEM_READ:
                va, ln, _w, _f, _r = struct.unpack("<Q4I", body)
                resp_body = self.mem.get(va, b"\x00" * ln)[:ln]
                hdr = struct.pack("<6I", FXP2_MAGIC, rid, 1, self.gen, FXP2_ST_OK, len(resp_body))
                return PtpResponse(RC_OK, data=hdr + resp_body)
            if cmd == FXP2_CMD_IDENTITY:
                resp_body = struct.pack("<8IQQ16s", FXP2_MAGIC, 3, 0x4EDF0C8E, 1, 0xFF, 42, 100, 513, 0x0A04C31110, 0x0A165F0000, b"z52_c120")
                hdr = struct.pack("<6I", FXP2_MAGIC, rid, 1, self.gen, FXP2_ST_OK, len(resp_body))
                return PtpResponse(RC_OK, data=hdr + resp_body)
            if cmd == FXP2_CMD_STATUS:
                resp_body = struct.pack("<16I", 1, self.gen, self.unlocked, 1, 100, 0, 1, 1, 1, 0, 1, 0, 0, 0, 1, 1)
                hdr = struct.pack("<6I", FXP2_MAGIC, rid, 1, self.gen, FXP2_ST_OK, len(resp_body))
                return PtpResponse(RC_OK, data=hdr + resp_body)
            if cmd == FXP2_CMD_CRASH_DUMP:
                regs = tuple(range(31))
                resp_body = struct.pack(
                    "<8I10Q31Q512s",
                    0x4242355A, 1, 0xF, 0, 0, 0, 0, 2,
                    0x40900800, 0x96000004, 0xDEADBEEF0000, 0x40901000,
                    0, 0, 0, 0, 0, 0,
                    *regs,
                    b"\x00" * 512,
                )
                hdr = struct.pack("<6I", FXP2_MAGIC, rid, 1, self.gen, FXP2_ST_OK, len(resp_body))
                return PtpResponse(RC_OK, data=hdr + resp_body)
            if cmd == FXP2_CMD_LOG_READ:
                from_seq, _max_b, _fl = struct.unpack("<QII", body)
                msg = b"[t1 204] boot ok\n" if from_seq == 0 else b""
                resp_body = struct.pack("<QQQII", from_seq + len(msg), 17, 0, len(msg), 1) + msg
                hdr = struct.pack("<6I", FXP2_MAGIC, rid, 1, self.gen, FXP2_ST_OK, len(resp_body))
                return PtpResponse(RC_OK, data=hdr + resp_body)
        raise AssertionError(f"Unexpected opcode {opcode:#x}")


class TestFxp2PythonClient(unittest.TestCase):
    def test_fxp2_client_poll_retry_identity_status_and_read(self) -> None:
        tr = _MockTransport()
        tr.mem[0x0A165F0000] = b"Z52G" + b"\x01\x00\x00\x00"
        with tr:
            c = Fxp2Client(tr)
            h = c.hello()
            self.assertEqual((h.session_id, h.generation, h.write_unlocked), (1, 7, False))
            ident = c.identity()
            self.assertEqual((ident.target, ident.loader_id, ident.task_id), ("z52_c120", 0x4EDF0C8E, 42))
            st = c.status()
            self.assertTrue(st.dbg_gate_active and st.loader_loaded)
            raw = c.mem_read(0x0A165F0000, 8, width=4)
            self.assertEqual(raw[:4], b"Z52G")
            self.assertEqual(c.unlock_write()[0], 1)
            cd = c.crash_dump()
            self.assertEqual(cd.vbar_active_va, 0x40900800)
            self.assertEqual(cd.vbar_installed_mask, 0xF)
            self.assertEqual(cd.probe_fault_total, 2)
            self.assertEqual(cd.last_fault_far, 0xDEADBEEF0000)
            chunks = list(c.log_stream(follow=False))
            self.assertEqual(len(chunks), 1)
            self.assertIn("boot ok", chunks[0].text)

        # Calling cancel() before hello() must still populate session_id on the next RPC
        tr2 = _MockTransport()
        with tr2:
            c2 = Fxp2Client(tr2)
            _w, gen, _t = c2.cancel()
            self.assertEqual(gen, 8)
            st2 = c2.status()
            self.assertEqual(c2.session_id, 1)
            self.assertTrue(st2.dbg_gate_active)

    def test_target_profile_injection_for_rtos_sd_and_symbols(self) -> None:
        mock_target = make_mock_target_profile(
            Z52_C120_PROFILE,
            id="mock_ptp",
            fw_funcs={"fw_prop_get": 0x41234560},
            fw_data_overrides={
                "RTOS_MAX_TSKID_VA": 0x0A05000000,
                "RTOS_TCB_PTR_TABLE_VA": 0x0A05000100,
            },
            budget_overrides={"sd_staging_ram_va": 0x0A16510000},
        )
        # SymbolTable with a non-C1.20 target must NOT pull C1.20 build/ manifests
        syms = SymbolTable(target=mock_target)
        self.assertEqual(syms.resolve("fw_prop_get"), 0x41234560)
        self.assertNotIn("ram.ptp_debug", syms.name_to_va)
        self.assertNotIn("z52_fs_exists_on_drive", syms.name_to_va)
        # Explicit empty manifest_paths=[] must also suppress default manifests even for Z52_C120
        syms_bare = SymbolTable(manifest_paths=[], target=Z52_C120_PROFILE)
        self.assertNotIn("ram.ptp_debug", syms_bare.name_to_va)

        tr = _MockTransport()
        tr.mem[0x0A05000000] = struct.pack("<I", 2)
        tr.mem[0x0A05000100] = struct.pack("<QQ", 0, 0)
        with tr:
            cli = Fxp2Client(tr, target=mock_target)
            self.assertEqual(cli.read_tasks(), [])
            sd = SdCardFs(cli)
            self.assertEqual(sd.staging_va, 0x0A16510000)

            bad_target = make_mock_target_profile(
                Z52_C120_PROFILE,
                id="mock_zero_staging",
                budget_overrides={"sd_staging_ram_va": 0},
            )
            with self.assertRaisesRegex(ValueError, "non-zero and 64-byte aligned"):
                SdCardFs(cli, target=bad_target)

    def test_rtos_stack_backtrace_rejects_unaligned_rodata_ptrs(self) -> None:
        tr = _MockTransport()
        tcb_va = 0x0A05001000
        tinib_va = 0x0A05001100
        stk_va = 0x0A05002000
        stk_sz = 256
        saved_sp = stk_va + 0x20

        tr.mem[int(Z52_C120_PROFILE.require_data("RTOS_MAX_TSKID_VA"))] = struct.pack("<I", 4)
        tr.mem[int(Z52_C120_PROFILE.require_data("RTOS_TCB_PTR_TABLE_VA"))] = struct.pack("<Q", tcb_va)
        tcb = bytearray(0x50)
        struct.pack_into("<QQQ", tcb, 8, 0, tinib_va, 0x02)
        struct.pack_into("<QQ", tcb, 0x38, saved_sp, 0x40357040)
        tr.mem[tcb_va] = bytes(tcb)

        tinib = bytearray(0x30)
        struct.pack_into("<QQIIQQ", tinib, 0x08, 0, 0x40357000, 10, 0, stk_sz, stk_va)
        tr.mem[tinib_va] = bytes(tinib)

        stk = bytearray(stk_sz)
        # First candidate pair has an unaligned rodata pointer (0x43001231) -> must be skipped!
        struct.pack_into("<QQ", stk, 0x20, stk_va + 0x80, 0x43001231)
        # Second candidate pair has a valid 4B-aligned AArch64 LR (0x40357088) -> must be picked!
        struct.pack_into("<QQ", stk, 0x30, stk_va + 0x60, 0x40357088)
        struct.pack_into("<QQ", stk, 0x60, 0, 0x40357104)
        tr.mem[stk_va] = bytes(stk)

        with tr:
            cli = Fxp2Client(tr)
            info = cli.read_task_stack(1)
            self.assertEqual(info.backtrace, (0x40357088, 0x40357104))


class _FakeSdFxp2Client:
    """In-memory mock of Fxp2Client simulating 256 KiB FXP2 bulk SD streaming + metadata IPC."""

    def __init__(
        self,
        *,
        loader_id: int = 0x71C6FE73,
        caps: int = FXP2_CAP_FS_LIST | FXP2_CAP_FS_STREAM,
        max_chunk: int = 4096,
        target: TargetProfile | None = None,
    ) -> None:
        self.target = target or load_target()
        self.loader_id = loader_id
        self.caps = caps
        self.max_chunk = max_chunk
        self.dram: dict[int, int] = {}
        self.files: dict[str, bytearray] = {}
        self.dirs: set[str] = {"A:\\", "A:\\Z52"}
        self.stream: tuple[str, int, int, int] | None = None  # (path, mode, off, crc)
        self.active_slot = 0
        self.mounted = [True, False]
        self.recording_state = 0
        self.corrupt_next_crc32 = False
        self.translated_vas: list[int] = []
        self.ls_fail_drives: set[str] = set()

    def _put(self, va: int, data: bytes) -> None:
        for i, b in enumerate(data):
            self.dram[va + i] = b

    def _get(self, va: int, length: int) -> bytes:
        return bytes(self.dram.get(va + i, 0) for i in range(length))

    def _cstr(self, va: int) -> str:
        out = bytearray()
        i = 0
        while i < 256:
            b = self.dram.get(va + i, 0)
            if b == 0:
                break
            out.append(b)
            i += 1
        return out.decode("ascii")

    def hello(self) -> Fxp2Hello:
        return Fxp2Hello(1, 7, 1, 1, 2048, 4096, self.loader_id, 100, self.caps)

    def translate(self, va: int, *, write: bool = False) -> Fxp2Translate:
        self.translated_vas.append(va)
        return Fxp2Translate(va=va, par_el1=0, pa=va, fault=False, attr=0xFF, is_device=False, is_flash=False)

    def mem_read(self, va: int, length: int, *, width: int = 4, flags: int = 0) -> bytes:
        assert (va & (width - 1)) == 0 and (length & (width - 1)) == 0
        if va == int(self.target.require_data("SD_SLOT_INIT_DONE_VA")):
            return bytes([1, 1])[:length]
        if va == int(self.target.require_data("MOVIE_REC_STATE_VA")):
            return struct.pack("<I", self.recording_state)[:length]
        return self._get(va, length)

    def mem_write(self, va: int, data: bytes, *, width: int = 4, flags: int = 0) -> None:
        assert (va & (width - 1)) == 0 and (len(data) & (width - 1)) == 0
        self._put(va, data)

    def native_call(self, fn_va: int, args=()) -> int:
        a = list(args) + [0] * (8 - len(args))
        t = self.target
        if fn_va == t.require_func("fw_sd_active_slot"):
            return self.active_slot
        if fn_va == t.require_func("fw_sd_slot_is_mounted"):
            slot, _flag, out_va = a[0], a[1], a[2]
            self._put(out_va, bytes([1 if self.mounted[slot] else 0]))
            return int(t.require_data("SD_STATUS_OK"))
        if fn_va == t.require_func("fw_fs_file_exists"):
            p = self._cstr(a[0])
            return 0 if p in self.files else (-1 & 0xFFFFFFFF)
        if fn_va == t.require_func("fw_fs_dir_exists"):
            p = self._cstr(a[0])
            return 0 if p in self.dirs else (-1 & 0xFFFFFFFF)
        if fn_va == t.require_func("fw_fs_stat"):
            p, st_va = self._cstr(a[0]), a[1]
            if p not in self.files:
                return -1 & 0xFFFFFFFF
            off = int(t.require_data("FS_STAT_SIZE_OFF"))
            self._put(st_va + off, struct.pack("<Q", len(self.files[p])))
            return 0
        if fn_va == t.require_func("fw_fs_mkdir"):
            self.dirs.add(self._cstr(a[0]))
            return 0
        if fn_va == t.require_func("fw_fs_rmdir"):
            p = self._cstr(a[0])
            if p in self.dirs:
                self.dirs.remove(p)
                return 0
            return -1 & 0xFFFFFFFF
        if fn_va == t.require_func("fw_fs_unlink"):
            p = self._cstr(a[0])
            if p in self.files:
                del self.files[p]
                return 0
            return -1 & 0xFFFFFFFF
        if fn_va == t.require_func("fw_fs_rename"):
            p1, p2 = self._cstr(a[0]), self._cstr(a[1])
            if p1 not in self.files:
                return -1 & 0xFFFFFFFF
            self.files[p2] = self.files.pop(p1)
            return 0
        raise AssertionError(f"Unexpected native_call {fn_va:#x}")

    def fs_open(self, path: str, *, mode: int = 0, mkdirs: bool = False, prefetch: bool = False) -> tuple[int, int, int]:
        _ = prefetch
        if mode == 0:
            if path not in self.files:
                raise Fxp2Error(4, f"missing {path}")
            self.stream = (path, 0, 0, 0)
            return (10, self.max_chunk, len(self.files[path]))
        parent = path.rsplit("\\", 1)[0]
        if ":" in parent and "\\" not in parent:
            parent += "\\"
        if mkdirs:
            parts = parent.split("\\")
            for i in range(1, len(parts) + 1):
                d = "\\".join(parts[:i])
                if d.endswith(":"):
                    d += "\\"
                self.dirs.add(d)
        if parent not in self.dirs:
            raise Fxp2Error(4, f"missing parent {parent}")
        self.files[path] = bytearray()
        self.stream = (path, 1, 0, 0)
        return (11, self.max_chunk, 0)

    def fs_write_chunk(self, data: bytes, expected_off: int, *, poll_timeout: float = 15.0) -> tuple[int, int, int]:
        assert self.stream is not None
        path, mode, off, crc = self.stream
        assert mode == 1 and off == expected_off
        self.files[path].extend(data)
        crc = zlib.crc32(data, crc) & 0xFFFFFFFF
        off += len(data)
        self.stream = (path, mode, off, crc)
        return (len(data), crc, off)

    def fs_write_chunk_async(self, data: bytes, expected_off: int, *, timeout: float = 15.0) -> None:
        _ = timeout
        self.fs_write_chunk(data, expected_off)

    def fs_read_chunk(self, max_len: int, *, poll_timeout: float = 15.0) -> tuple[bytes, int, int]:
        assert self.stream is not None
        path, mode, off, crc = self.stream
        assert mode == 0
        chunk = bytes(self.files[path][off : off + max_len])
        crc = zlib.crc32(chunk, crc) & 0xFFFFFFFF
        off += len(chunk)
        self.stream = (path, mode, off, crc)
        return (chunk, crc, off)

    def fs_close(self) -> tuple[int, int, int]:
        assert self.stream is not None
        _path, _mode, off, crc = self.stream
        self.stream = None
        return (0, crc, off)

    def fs_crc32(self, path: str, *, poll_timeout: float = 120.0) -> tuple[int, int, int]:
        if path not in self.files:
            raise Fxp2Error(4, f"missing {path}")
        raw = bytes(self.files[path])
        crc = zlib.crc32(raw) & 0xFFFFFFFF
        if self.corrupt_next_crc32:
            crc ^= 0x1
            self.corrupt_next_crc32 = False
        return (len(raw), crc, 0)

    def fs_list(self, dir_path: str, *, attr_mask: int = 0, max_entries: int = 2000) -> tuple[SdDirEntry, ...]:
        if dir_path[0].upper() in self.ls_fail_drives:
            raise Fxp2Error(4, f"slot {dir_path[0]} not mounted")
        return (
            SdDirEntry(".", ".", 0, 0x10, False),
            SdDirEntry("..", "..", 0, 0x10, False),
            SdDirEntry("WL.PATCH", "WL.PATCH", 380920, 0x20, False),
            SdDirEntry("LUTS", "LUTS", 0, 0x10, False),
        )


class TestSdCardToolchain(unittest.TestCase):
    def test_path_normalization_and_validation(self) -> None:
        self.assertEqual(normalize_sd_path("Z52/WL.PATCH"), (None, "Z52\\WL.PATCH"))
        self.assertEqual(normalize_sd_path("a:/Z52//WL.PATCH/"), ("A", "Z52\\WL.PATCH"))
        self.assertEqual(normalize_sd_path("B:\\"), ("B", ""))
        self.assertEqual(normalize_sd_path("Z52/WL.PATCH", drive="b"), ("B", "Z52\\WL.PATCH"))
        with self.assertRaises(ValueError):
            normalize_sd_path("C:\\Z52\\WL.PATCH")
        with self.assertRaises(ValueError):
            normalize_sd_path("A:\\Z52\\WL.PATCH", drive="B")
        with self.assertRaises(ValueError):
            normalize_sd_path("Z52/../WL.PATCH")
        with self.assertRaises(ValueError):
            normalize_sd_path("Z52/中文.BIN")

    def test_streaming_push_pull_unaligned_and_safety_guards(self) -> None:
        fake = _FakeSdFxp2Client(max_chunk=4096)  # small chunks to exercise multi-chunk streaming
        sd = SdCardFs(fake)  # type: ignore[arg-type]

        si = sd.slots()
        self.assertEqual(si.active_drive, "A")
        self.assertEqual(si.mounted_drives(), ("A",))
        self.assertEqual(fake.translated_vas, [DEFAULT_SD_STAGING_VA])

        # Non-8-byte-aligned multi-chunk payload (10,003 bytes) + atomic staging + in-camera CRC32
        payload = bytes((i * 37 + 11) & 0xFF for i in range(10003))
        res = sd.write_file("Z52/SUB/TEST.BIN", payload, verify=True, mkdirs=True)
        self.assertEqual(res.remote_path, "A:\\Z52\\SUB\\TEST.BIN")
        self.assertEqual(res.size, len(payload))
        self.assertTrue(res.verified)
        self.assertIsNone(fake.stream)  # no leaked open stream
        self.assertNotIn("A:\\Z52\\SUB\\_Z52TMP1.TMP", fake.files)

        # 0-byte sentinel file (e.g. WL.DBG) round-trip
        res0 = sd.write_file("Z52/WL.DBG", b"", verify=True)
        self.assertEqual(res0.size, 0)
        got0, _ = sd.read_file("Z52/WL.DBG")
        self.assertEqual(got0, b"")

        st = sd.stat("Z52/SUB/TEST.BIN")
        self.assertTrue(st.exists and not st.is_dir and st.size == len(payload))

        full_c, sz_c, crc_c = sd.crc32("Z52/SUB/TEST.BIN")
        self.assertEqual((full_c, sz_c, crc_c), ("A:\\Z52\\SUB\\TEST.BIN", len(payload), res.crc32))

        got, pull_res = sd.read_file("Z52/SUB/TEST.BIN")
        self.assertEqual(got, payload)
        self.assertEqual(pull_res.crc32, res.crc32)

        # In-camera readback CRC32 mismatch on atomic overwrite must preserve original file intact!
        fake.corrupt_next_crc32 = True
        with self.assertRaisesRegex(SdCardError, "readback verification FAILED"):
            sd.write_file("Z52/SUB/TEST.BIN", b"NEW_DATA_SHOULD_NOT_REPLACE", verify=True, atomic=True)
        self.assertEqual(bytes(fake.files["A:\\Z52\\SUB\\TEST.BIN"]), payload)
        self.assertNotIn("A:\\Z52\\SUB\\_Z52TMP1.TMP", fake.files)

        # Recording guard must block all writes/renames/deletes
        fake.recording_state = 2
        with self.assertRaisesRegex(SdCardError, "movie recording is active"):
            sd.write_file("Z52/SUB/TEST.BIN", b"abc")
        with self.assertRaisesRegex(SdCardError, "movie recording is active"):
            sd.rm("Z52/SUB/TEST.BIN")
        fake.recording_state = 0

        # Rename, cross-drive & drive-root rename guards, remove
        self.assertEqual(sd.mv("Z52/SUB/TEST.BIN", "Z52/SUB/RENAMED.BIN"), ("A:\\Z52\\SUB\\TEST.BIN", "A:\\Z52\\SUB\\RENAMED.BIN"))
        with self.assertRaisesRegex(SdCardError, "Cross-drive"):
            sd.mv("A:\\Z52\\SUB\\RENAMED.BIN", "B:\\Z52\\RENAMED.BIN")
        with self.assertRaisesRegex(SdCardError, "drive root"):
            sd.mv("A:\\Z52\\SUB\\RENAMED.BIN", "A:\\")
        sd.rm("Z52/SUB/RENAMED.BIN")
        self.assertFalse(sd.stat("Z52/SUB/RENAMED.BIN").exists)

        # ls filters dots, falls back A: -> B: (H9), and rejects old firmware without caps
        full_dir, entries = sd.ls("Z52")
        self.assertEqual(full_dir, "A:\\Z52")
        self.assertEqual([e.name for e in entries], ["WL.PATCH", "LUTS"])
        fake.ls_fail_drives.add("A")
        full_dir_b, _ = sd.ls("Z52")
        self.assertEqual(full_dir_b, "B:\\Z52")
        fake.ls_fail_drives.clear()
        fake.caps = 0
        sd._caps_cache = None
        with self.assertRaisesRegex(SdCardError, "FXP2_CAP_FS_LIST"):
            sd.ls("Z52")
        with self.assertRaisesRegex(SdCardError, "FXP2_CAP_FS_STREAM"):
            sd.crc32("Z52/WL.DBG")

    def test_push_patch_validates_wl_patch_header_loader_id_and_2mib_cap(self) -> None:
        fake = _FakeSdFxp2Client(loader_id=0x71C6FE73, max_chunk=4096)
        sd = SdCardFs(fake)  # type: ignore[arg-type]
        good_patch = pack_wl_patch(
            b"\xc0\x03\x5f\xd6" * 64,
            data_bytes=b"",
            bss_size=0,
            entry_va=WL_LOAD_VA,
            load_va=WL_LOAD_VA,
            data_va=WL_DATA_VA,
            loader_id=0x71C6FE73,
            build_tag="test",
        )
        wrong_id_patch = pack_wl_patch(
            b"\xc0\x03\x5f\xd6" * 64,
            data_bytes=b"",
            bss_size=0,
            entry_va=WL_LOAD_VA,
            load_va=WL_LOAD_VA,
            data_va=WL_DATA_VA,
            loader_id=0x45D3EC03,
            build_tag="release",
        )
        oversized_patch = pack_wl_patch(
            b"\xc0\x03\x5f\xd6" * ((WL_EFFECTIVE_CODE_MAX // 4) + 16),
            data_bytes=b"",
            bss_size=0,
            entry_va=WL_LOAD_VA,
            load_va=WL_LOAD_VA,
            data_va=WL_DATA_VA,
            loader_id=0x71C6FE73,
            build_tag="oversized",
        )
        with tempfile.TemporaryDirectory() as td:
            p_good = Path(td) / "WL_GOOD.PATCH"
            p_wrong = Path(td) / "WL_WRONG.PATCH"
            p_big = Path(td) / "WL_BIG.PATCH"
            p_good.write_bytes(good_patch)
            p_wrong.write_bytes(wrong_id_patch)
            p_big.write_bytes(oversized_patch)

            with self.assertRaisesRegex(ValueError, "loader_id mismatch"):
                sd.push_patch(p_wrong)
            with self.assertRaisesRegex(ValueError, "code_size"):
                sd.push_patch(p_big)

            res, lid, _crc = sd.push_patch(p_good)
            self.assertEqual(res.remote_path, "A:\\Z52\\WL.PATCH")
            self.assertEqual(lid, 0x71C6FE73)
            self.assertEqual(bytes(fake.files["A:\\Z52\\WL.PATCH"]), good_patch)

    def test_log_stream_non_follow_stops_at_initial_snapshot(self) -> None:
        class _GrowingLogClient(Fxp2Client):
            def __init__(self) -> None:
                self.calls = 0
                self.live_written = 2048

            def log_read(self, from_seq: int = 0, *, max_bytes: int = 3800) -> Fxp2LogChunk:
                self.calls += 1
                self.live_written += max_bytes
                end = from_seq + max_bytes
                raw = b"L" * max_bytes
                return Fxp2LogChunk(
                    next_seq=end,
                    total_written=self.live_written,
                    dropped_bytes=0,
                    entry_count=1,
                    text=raw.decode("ascii"),
                    raw=raw,
                )

        cli = _GrowingLogClient()
        chunks = list(cli.log_stream(from_seq=0, follow=False, max_bytes=1024))
        self.assertEqual(len(chunks), 3)
        self.assertEqual(cli.calls, 3)

    def test_cleanup_temp_skips_unlink_when_recording_or_card_swapped(self) -> None:
        mount_gen_va = Z52_C120_PROFILE.budgets.loader_ram_va + int(
            Z52_C120_PROFILE.require_data("LOADER_MOUNT_GEN_OFFSET")
        )

        # Case 1: Recording starts mid-stream -> temp file must NOT be unlinked
        fake = _FakeSdFxp2Client(
            caps=FXP2_CAP_FS_LIST | FXP2_CAP_FS_STREAM | FXP2_CAP_FS_PIPELINE,
            max_chunk=1024,
        )
        fake._put(mount_gen_va, struct.pack("<I", 1))
        sd = SdCardFs(fake)  # type: ignore[arg-type]
        tmp_path = _temp_sibling_path("A:\\Z52\\TEST.BIN")

        orig_async = fake.fs_write_chunk_async
        calls = 0

        def fail_on_second_chunk_recording(data: bytes, expected_off: int, *args, **kwargs) -> None:
            nonlocal calls
            calls += 1
            if calls == 2:
                fake.recording_state = 2
                raise Fxp2Error(4, "recording started")
            orig_async(data, expected_off, *args, **kwargs)

        fake.fs_write_chunk_async = fail_on_second_chunk_recording  # type: ignore[method-assign]
        with self.assertRaises(Fxp2Error):
            sd.write_file("A:\\Z52\\TEST.BIN", b"A" * 2048)
        self.assertIn(tmp_path, fake.files)

        # Case 2: Card swap (mount_gen changes 1 -> 3) mid-stream -> temp file must NOT be unlinked
        fake2 = _FakeSdFxp2Client(
            caps=FXP2_CAP_FS_LIST | FXP2_CAP_FS_STREAM | FXP2_CAP_FS_PIPELINE,
            max_chunk=1024,
        )
        fake2._put(mount_gen_va, struct.pack("<I", 1))
        sd2 = SdCardFs(fake2)  # type: ignore[arg-type]
        orig_async2 = fake2.fs_write_chunk_async
        calls2 = 0

        def fail_on_second_chunk_swap(data: bytes, expected_off: int, *args, **kwargs) -> None:
            nonlocal calls2
            calls2 += 1
            if calls2 == 2:
                fake2._put(mount_gen_va, struct.pack("<I", 3))
                raise Fxp2Error(4, "card swapped")
            orig_async2(data, expected_off, *args, **kwargs)

        fake2.fs_write_chunk_async = fail_on_second_chunk_swap  # type: ignore[method-assign]
        with self.assertRaises(Fxp2Error):
            sd2.write_file("A:\\Z52\\TEST.BIN", b"B" * 2048)
        self.assertIn(tmp_path, fake2.files)

    def test_wpd_transport_closes_pipe_on_keyboard_interrupt(self) -> None:
        class _InterruptingProc:
            def __init__(self) -> None:
                self.stdin = io.BytesIO()
                self.stdout = self
                self.stderr = io.BytesIO()
                self.waited = False

            def read(self, _n: int) -> bytes:
                raise KeyboardInterrupt()

            def close(self) -> None:
                pass

            def wait(self, timeout: float = 3.0) -> int:
                self.waited = True
                return 0

            def kill(self) -> None:
                pass

        tr = WslWpdTransport()
        proc = _InterruptingProc()
        tr._proc = proc  # type: ignore[assignment]
        tr._session_open = True
        with self.assertRaises(KeyboardInterrupt):
            tr.transaction(0x95E0, expect_data=True)
        self.assertIsNone(tr._proc)
        self.assertFalse(tr._session_open)
        self.assertTrue(proc.waited)


if __name__ == "__main__":
    unittest.main()
