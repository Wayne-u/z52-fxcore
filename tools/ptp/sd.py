"""Host-side Nikon Z5 II (C1.20) SD Card File I/O Toolchain over FXP2 USB/PTP.

Uses camera-side 256 KiB bulk streaming (`FXP2_CMD_FS_OPEN/WRITE/READ/CLOSE/CRC32`,
advertised via `FXP2_CAP_FS_STREAM` / `FXP2_CAP_FS_PIPELINE`) plus paginated read-only
`FXP2_CMD_FS_LIST` (0x000D) for `ls`, and minimal stock FS metadata IPC
(`slots/stat/mkdir/mv/rm`) via the reserved 512 KiB (2×256 KiB ping-pong) staging
window in `layout.toml` (`SD_STAGING_RAM_VA = 0x0A16500000`).

Safety invariants:
  - Never touches NOR/NAND Flash (all staging I/O stays inside validated Normal DRAM).
  - Refuses all SD mutating operations while movie recording is active
    (`FW_MOVIE_REC_STATE_VA >= 2`).
  - `write_file()` / `push()` / `push_patch()` stage to an 8.3 sibling temp file
    and run full in-camera physical readback CRC32 verification before atomic rename.
  - `push_patch()` validates the local `WL.PATCH` header (`WL52`, ABI v3,
    `WL_EFFECTIVE_CODE_MAX`, CRC32) and live camera `loader_id` before writing.
"""
from __future__ import annotations

import hashlib
import struct
import time
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from z52patch.target import TargetProfile, Z52_C120_PROFILE
from z52patch.wl_patch import validate_wl_patch

from .fxp2 import Fxp2Client
from .proto import (
    FXP2_CAP_FS_LIST,
    FXP2_CAP_FS_PIPELINE,
    FXP2_CAP_FS_STREAM,
    FXP2_FS_OPEN_MODE_RDONLY,
    FXP2_FS_OPEN_MODE_REPLACE,
    FXP2_MEM_FLAG_DC_CLEAN,
    Fxp2Error,
    SdDirEntry,
)

# Reserved 512 KiB (2x256 KiB ping-pong) staging window from TargetProfile
# (camera bulk I/O uses two 256 KiB slots; host metadata IPC uses the first 4 KiB).
SD_CHUNK_SIZE = 256 * 1024
DEFAULT_SD_STAGING_VA = Z52_C120_PROFILE.budgets.sd_staging_ram_va

_OFF_PATH1 = 0x0000      # 256 B
_OFF_PATH2 = 0x0100      # 256 B
_OFF_STAT = 0x0200       # 640 B (holds 0x240-byte stat_buf)
_OFF_OUT_U32 = 0x0480    # 64 B  (holds &mounted)


class SdCardError(RuntimeError):
    """Raised when an SD card file operation fails or violates a safety guard."""


@dataclass(frozen=True)
class SdSlotsInfo:
    active_slot: int          # 0 = A:\ (Slot 1), 1 = B:\ (Slot 2)
    slot1_init_done: bool
    slot1_mounted: bool
    slot2_init_done: bool
    slot2_mounted: bool

    @property
    def active_drive(self) -> str:
        return "B" if self.active_slot == 1 else "A"

    def mounted_drives(self) -> tuple[str, ...]:
        out: list[str] = []
        if self.slot1_mounted:
            out.append("A")
        if self.slot2_mounted:
            out.append("B")
        return tuple(out)


@dataclass(frozen=True)
class SdStat:
    path: str
    exists: bool
    is_dir: bool
    size: int


@dataclass(frozen=True)
class SdTransferResult:
    remote_path: str
    size: int
    crc32: int
    sha256: str
    verified: bool
    elapsed_s: float

    @property
    def kib_per_s(self) -> float:
        return (self.size / 1024.0) / self.elapsed_s if self.elapsed_s > 0 else 0.0


def _s32(val: int) -> int:
    v = val & 0xFFFFFFFF
    return v - 0x100000000 if (v & 0x80000000) else v


def normalize_sd_path(path: str, *, drive: str | None = None) -> tuple[str | None, str]:
    """Normalize slashes and extract optional drive letter ('A'/'B') and relative path.

    Returns `(drive_letter_or_None, relative_without_leading_backslash)`.
    For root paths like `'A:\\'`, `relative` is `""`.
    Rejects non-ASCII characters and `..` traversal segments.
    """
    if not path or not path.strip():
        raise ValueError("SD path cannot be empty")
    try:
        path.encode("ascii")
    except UnicodeEncodeError as exc:
        raise ValueError(f"SD path must be pure ASCII: {path!r}") from exc
    s = path.strip().replace("/", "\\")
    explicit_drive: str | None = None
    if len(s) >= 2 and s[1] == ":":
        d = s[0].upper()
        if d not in ("A", "B"):
            raise ValueError(f"Unsupported SD drive {s[0]!r} in {path!r} (expected A: or B:)")
        explicit_drive = d
        s = s[2:]
    if drive is not None:
        d_arg = drive.strip().rstrip(":").upper()
        if d_arg not in ("A", "B"):
            raise ValueError(f"Unsupported --drive {drive!r} (expected A or B)")
        if explicit_drive is not None and explicit_drive != d_arg:
            raise ValueError(f"Conflicting drives: path has {explicit_drive}: but --drive is {d_arg}")
        explicit_drive = d_arg
    rel = s.lstrip("\\")
    while rel.endswith("\\"):
        rel = rel[:-1]
    while "\\\\" in rel:
        rel = rel.replace("\\\\", "\\")
    if rel:
        for seg in rel.split("\\"):
            if seg in (".", ".."):
                raise ValueError(f"Path traversal segment {seg!r} is forbidden in SD path: {path!r}")
    return explicit_drive, rel


def _temp_sibling_path(full_path: str) -> str:
    """Derive an 8.3-compliant sibling temporary path in the same directory for atomic write."""
    drv, rel = normalize_sd_path(full_path)
    assert drv is not None and rel
    if "\\" in rel:
        parent, base = rel.rsplit("\\", 1)
    else:
        parent, base = "", rel
    upper = base.upper()
    tmp_name = "_Z52TMP2.TMP" if upper == "_Z52TMP1.TMP" else "_Z52TMP1.TMP"
    tmp_rel = f"{parent}\\{tmp_name}" if parent else tmp_name
    return format_sd_path(drv, tmp_rel)


def format_sd_path(drive: str, rel: str) -> str:
    d = drive.upper()
    if d not in ("A", "B"):
        raise ValueError(f"Invalid drive: {drive!r}")
    return f"{d}:\\{rel}" if rel else f"{d}:\\"


class SdCardFs:
    """High-level SD card file I/O client built on top of `Fxp2Client`."""

    def __init__(
        self,
        client: Fxp2Client,
        *,
        staging_va: int | None = None,
        target: TargetProfile | None = None,
    ) -> None:
        self.client = client
        self.target: TargetProfile = target or getattr(client, "target", None) or Z52_C120_PROFILE
        resolved_staging = self.target.budgets.sd_staging_ram_va if staging_va is None else staging_va
        if resolved_staging == 0 or (resolved_staging & 63):
            raise ValueError(f"staging_va must be non-zero and 64-byte aligned: {resolved_staging:#x}")
        self.staging_va = resolved_staging
        self._staging_verified = False
        self._caps_cache: int | None = None

        # Target-injected firmware bindings (zero hardcoded C1.20 addresses)
        t = self.target
        self._fw_fs_rename = t.require_func("fw_fs_rename")
        self._fw_fs_unlink = t.require_func("fw_fs_unlink")
        self._fw_fs_stat = t.require_func("fw_fs_stat")
        self._fw_fs_mkdir = t.require_func("fw_fs_mkdir")
        self._fw_fs_rmdir = t.require_func("fw_fs_rmdir")
        self._fw_fs_dir_exists = t.require_func("fw_fs_dir_exists")
        self._fw_fs_file_exists = t.require_func("fw_fs_file_exists")
        self._fw_sd_active_slot = t.require_func("fw_sd_active_slot")
        self._fw_sd_slot_is_mounted = t.require_func("fw_sd_slot_is_mounted")
        self._sd_slot_init_done_va = int(t.require_data("SD_SLOT_INIT_DONE_VA"))
        self._movie_rec_state_va = int(t.require_data("MOVIE_REC_STATE_VA"))
        self._loader_mount_gen_va = t.budgets.loader_ram_va + int(t.require_data("LOADER_MOUNT_GEN_OFFSET"))
        self._sd_status_ok = int(t.require_data("SD_STATUS_OK"))
        self._fs_stat_size_off = int(t.require_data("FS_STAT_SIZE_OFF"))

    def capabilities(self) -> int:
        if self._caps_cache is None:
            self._caps_cache = self.client.hello().caps
        return self._caps_cache

    def _require_stream(self) -> None:
        if not (self.capabilities() & FXP2_CAP_FS_STREAM):
            raise SdCardError(
                "Running camera WL.PATCH does not advertise FXP2_CAP_FS_STREAM. "
                "Update SD:/Z52/WL.PATCH to the current debug build and power-cycle."
            )

    # ---- Low-level aligned staging RAM helpers (metadata IPC only) ----
    def _ensure_staging_ready(self) -> None:
        if self._staging_verified:
            return
        tr = self.client.translate(self.staging_va, write=True)
        if tr.fault or tr.is_device or tr.is_flash:
            raise SdCardError(
                f"Staging VA {self.staging_va:#x} is not writable Normal DRAM "
                f"(fault={tr.fault}, device={tr.is_device}, flash={tr.is_flash})"
            )
        self._staging_verified = True

    def _write_bytes(self, va: int, data: bytes, *, dc_clean: bool = False) -> None:
        if not data:
            return
        flags = FXP2_MEM_FLAG_DC_CLEAN if dc_clean else 0
        aligned = len(data) & ~7
        if aligned:
            self.client.mem_write(va, data[:aligned], width=8, flags=flags)
        if aligned < len(data):
            self.client.mem_write(va + aligned, data[aligned:], width=1, flags=flags)

    def _write_cstr(self, slot_off: int, text: str) -> int:
        raw = text.encode("ascii") + b"\x00"
        if len(raw) > 256:
            raise ValueError(f"Path exceeds 255 bytes: {text!r}")
        va = self.staging_va + slot_off
        self._write_bytes(va, raw, dc_clean=True)
        return va

    def _check_not_recording(self) -> None:
        rec_raw = self.client.mem_read(self._movie_rec_state_va, 4, width=4)
        rec_state = struct.unpack("<I", rec_raw)[0]
        if rec_state >= 2:
            raise SdCardError(
                f"Refusing SD modification while movie recording is active "
                f"(FW_MOVIE_REC_STATE={rec_state})"
            )

    # ---- Slot & Path Resolution ----
    def slots(self) -> SdSlotsInfo:
        """Query Slot 1 (A:) and Slot 2 (B:) init/mount status and active slot.

        Requires write-unlocked session because it invokes stock read-only FS
        query functions via NATIVE_CALL.
        """
        self._ensure_staging_ready()
        init_bytes = self.client.mem_read(self._sd_slot_init_done_va, 2, width=1)
        s1_init = init_bytes[0] != 0
        s2_init = init_bytes[1] != 0
        active = int(self.client.native_call(self._fw_sd_active_slot)) & 0xFFFFFFFF

        out_va = self.staging_va + _OFF_OUT_U32
        mounted = [False, False]
        for idx, ready in enumerate((s1_init, s2_init)):
            if not ready:
                continue
            self._write_bytes(out_va, b"\x00\x00\x00\x00", dc_clean=True)
            rc = int(self.client.native_call(self._fw_sd_slot_is_mounted, (idx, 0, out_va))) & 0xFFFFFFFF
            if rc == self._sd_status_ok:
                val = self.client.mem_read(out_va, 1, width=1)[0]
                mounted[idx] = val != 0
        return SdSlotsInfo(
            active_slot=active,
            slot1_init_done=s1_init,
            slot1_mounted=mounted[0],
            slot2_init_done=s2_init,
            slot2_mounted=mounted[1],
        )

    def _file_exists_full(self, full_path: str) -> bool:
        p_va = self._write_cstr(_OFF_PATH1, full_path)
        return _s32(self.client.native_call(self._fw_fs_file_exists, (p_va,))) >= 0

    def _dir_exists_full(self, full_path: str) -> bool:
        p_va = self._write_cstr(_OFF_PATH1, full_path)
        return _s32(self.client.native_call(self._fw_fs_dir_exists, (p_va,))) == 0

    def _stat_full(self, full_path: str) -> int | None:
        p_va = self._write_cstr(_OFF_PATH1, full_path)
        stat_va = self.staging_va + _OFF_STAT
        # Zero the 8-byte size field before calling fw_fs_stat
        self._write_bytes(stat_va + self._fs_stat_size_off, b"\x00" * 8, dc_clean=True)
        rc = _s32(self.client.native_call(self._fw_fs_stat, (p_va, stat_va)))
        if rc != 0:
            return None
        raw_sz = self.client.mem_read(stat_va + self._fs_stat_size_off, 8, width=8)
        return struct.unpack("<Q", raw_sz)[0]

    def resolve_path(self, path: str, *, drive: str | None = None, for_write: bool = False) -> str:
        """Resolve a user path (`Z52/WL.PATCH` or `A:\\Z52\\WL.PATCH`) to a canonical `X:\\...` path."""
        self._ensure_staging_ready()
        explicit, rel = normalize_sd_path(path, drive=drive)
        if explicit is not None:
            return format_sd_path(explicit, rel)

        info = self.slots()
        mounted = info.mounted_drives()
        if not mounted:
            raise SdCardError("No SD card is mounted in Slot 1 (A:) or Slot 2 (B:)")

        # Check A: before B: to match camera Loader/z52_fs search order
        if rel:
            for drv in mounted:
                cand = format_sd_path(drv, rel)
                if self._file_exists_full(cand) or self._dir_exists_full(cand):
                    return cand

        if for_write:
            pref = info.active_drive if info.active_drive in mounted else mounted[0]
            return format_sd_path(pref, rel)

        return format_sd_path(mounted[0], rel)

    # ---- Metadata & Directory Listing ----
    def stat(self, path: str, *, drive: str | None = None) -> SdStat:
        full = self.resolve_path(path, drive=drive, for_write=False)
        _, rel = normalize_sd_path(full)
        if not rel:
            return SdStat(path=full, exists=self._dir_exists_full(full), is_dir=True, size=0)
        if self._dir_exists_full(full):
            return SdStat(path=full, exists=True, is_dir=True, size=0)
        sz = self._stat_full(full)
        if sz is not None:
            return SdStat(path=full, exists=True, is_dir=False, size=sz)
        if self._file_exists_full(full):
            return SdStat(path=full, exists=True, is_dir=False, size=0)
        return SdStat(path=full, exists=False, is_dir=False, size=0)

    def ls(
        self,
        path: str = "",
        *,
        drive: str | None = None,
        attr_mask: int = 0,
        show_dots: bool = False,
    ) -> tuple[str, tuple[SdDirEntry, ...]]:
        """List directory contents via read-only `FXP2_CMD_FS_LIST` (no write unlock needed)."""
        hello = self.client.hello()
        if not (hello.caps & FXP2_CAP_FS_LIST):
            raise SdCardError(
                "Running camera WL.PATCH does not advertise FXP2_CAP_FS_LIST (0x000D). "
                "Push the latest WL.PATCH with `sd push-patch --confirm-write` and reboot the camera."
            )
        if not path or path in ("/", "\\"):
            explicit, rel = (drive.strip().rstrip(":").upper() if drive else None), ""
        else:
            explicit, rel = normalize_sd_path(path, drive=drive)

        # H9: When no drive is explicitly given, probe A: then fall back to B: (pure read-only)
        candidates = (explicit,) if explicit is not None else ("A", "B")
        last_exc: Exception | None = None
        for drv in candidates:
            full = format_sd_path(drv, rel)
            try:
                entries = self.client.fs_list(full, attr_mask=attr_mask)
                if not show_dots:
                    entries = tuple(e for e in entries if e.name not in (".", ".."))
                return full, entries
            except Fxp2Error as exc:
                last_exc = exc
                if explicit is not None:
                    raise
        assert last_exc is not None
        raise last_exc

    def crc32(self, remote_path: str, *, drive: str | None = None) -> tuple[str, int, int]:
        """Compute full physical SD readback CRC32 in-camera (read-only, zero USB data traffic).

        Returns `(resolved_path, file_size, ieee_crc32)`.
        """
        self._require_stream()
        explicit, rel = normalize_sd_path(remote_path, drive=drive)
        if not rel:
            raise ValueError(f"Cannot compute CRC32 of drive root: {remote_path!r}")
        candidates = (explicit,) if explicit is not None else ("A", "B")
        last_exc: Exception | None = None
        for drv in candidates:
            full = format_sd_path(drv, rel)
            try:
                fsz, crc_val, fs_rc = self.client.fs_crc32(full)
                if fs_rc != 0:
                    raise SdCardError(f"In-camera CRC32 failed for {full}: fs_rc={fs_rc}")
                return full, fsz, crc_val
            except Fxp2Error as exc:
                last_exc = exc
                if explicit is not None:
                    raise
        assert last_exc is not None
        raise last_exc

    # ---- Streaming Read / Pull ----
    def _read_stream_to_sink(
        self,
        remote_path: str,
        sink: Callable[[bytes], None],
        *,
        drive: str | None = None,
        progress_cb: Callable[[int, int], None] | None = None,
    ) -> SdTransferResult:
        t0 = time.monotonic()
        explicit, rel = normalize_sd_path(remote_path, drive=drive)
        if not rel:
            raise SdCardError(f"Cannot read drive root as file: {remote_path!r}")
        candidates = (explicit,) if explicit is not None else ("A", "B")
        full = ""
        max_chunk = SD_CHUNK_SIZE
        file_sz = 0
        last_exc: Exception | None = None
        use_prefetch = bool(self.capabilities() & FXP2_CAP_FS_PIPELINE)
        for drv in candidates:
            cand = format_sd_path(drv, rel)
            try:
                _fd, max_chunk, file_sz = self.client.fs_open(
                    cand, mode=FXP2_FS_OPEN_MODE_RDONLY, prefetch=use_prefetch
                )
                full = cand
                break
            except Fxp2Error as exc:
                last_exc = exc
                if explicit is not None:
                    raise
        if not full:
            assert last_exc is not None
            raise SdCardError(f"File not found on SD card: {remote_path!r}") from last_exc

        h_sha = hashlib.sha256()
        crc_val = 0
        got_total = 0
        read_ok = False
        try:
            if file_sz == 0:
                if progress_cb is not None:
                    progress_cb(0, 0)
            else:
                while got_total < file_sz:
                    want = max_chunk if use_prefetch else min(max_chunk, file_sz - got_total)
                    chunk, _cam_crc, _off = self.client.fs_read_chunk(want)
                    if not chunk:
                        raise SdCardError(f"Unexpected EOF reading {full} at {got_total}/{file_sz}")
                    sink(chunk)
                    h_sha.update(chunk)
                    crc_val = zlib.crc32(chunk, crc_val) & 0xFFFFFFFF
                    got_total += len(chunk)
                    if progress_cb is not None:
                        progress_cb(got_total, file_sz)
            read_ok = True
        finally:
            try:
                close_rc, cam_crc, cam_total = self.client.fs_close()
            except BaseException:
                if read_ok:
                    raise
                close_rc, cam_crc, cam_total = -1, 0, 0
            if read_ok and close_rc != 0:
                raise SdCardError(f"fs_close({full}) failed: rc={close_rc}")

        if got_total != file_sz or cam_total != file_sz or cam_crc != crc_val:
            raise SdCardError(
                f"Stream read integrity mismatch for {full}: "
                f"got={got_total}/{file_sz} B, crc={crc_val:#010x} vs camera={cam_crc:#010x}"
            )
        return SdTransferResult(
            remote_path=full,
            size=got_total,
            crc32=crc_val,
            sha256=h_sha.hexdigest(),
            verified=True,
            elapsed_s=time.monotonic() - t0,
        )

    def read_file(
        self,
        remote_path: str,
        *,
        drive: str | None = None,
        progress_cb: Callable[[int, int], None] | None = None,
    ) -> tuple[bytes, SdTransferResult]:
        self._require_stream()
        buf = bytearray()
        res = self._read_stream_to_sink(
            remote_path, buf.extend, drive=drive, progress_cb=progress_cb
        )
        return bytes(buf), res

    def pull(
        self,
        remote_path: str,
        local_path: str | Path,
        *,
        drive: str | None = None,
        overwrite: bool = False,
        progress_cb: Callable[[int, int], None] | None = None,
    ) -> SdTransferResult:
        self._require_stream()
        dst = Path(local_path)
        if dst.exists() and not overwrite:
            raise FileExistsError(f"Local file already exists (pass --overwrite to replace): {dst}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp_dst = dst.with_name(f".{dst.name}.part")
        try:
            with tmp_dst.open("wb") as fh:
                res = self._read_stream_to_sink(
                    remote_path, fh.write, drive=drive, progress_cb=progress_cb
                )
            tmp_dst.replace(dst)
            return res
        except BaseException:
            tmp_dst.unlink(missing_ok=True)
            raise

    # ---- Streaming Write / Push / Push-Patch ----
    def mkdir(self, path: str, *, drive: str | None = None, parents: bool = False, check_recording: bool = True) -> str:
        self._ensure_staging_ready()
        if check_recording:
            self._check_not_recording()
        full = self.resolve_path(path, drive=drive, for_write=True)
        drv, rel = normalize_sd_path(full)
        assert drv is not None
        if not rel:
            return full
        parts = rel.split("\\")
        targets = (
            [format_sd_path(drv, "\\".join(parts[: i + 1])) for i in range(len(parts))]
            if parents
            else [full]
        )
        for t in targets:
            if self._dir_exists_full(t):
                continue
            p_va = self._write_cstr(_OFF_PATH1, t)
            rc = _s32(self.client.native_call(self._fw_fs_mkdir, (p_va,)))
            if rc != 0 and not self._dir_exists_full(t):
                raise SdCardError(f"fw_fs_mkdir({t}) failed: rc={rc}")
        return full

    def _atomic_replace(self, tmp_full: str, dst_full: str) -> bool:
        """Unlink live `dst_full` (if present) and rename verified `tmp_full` into place.

        Returns True once `dst_full` has been unlinked so error handlers preserve `tmp_full`.
        """
        self._ensure_staging_ready()
        unlinked_live = False
        if self._file_exists_full(dst_full):
            p_old = self._write_cstr(_OFF_PATH1, dst_full)
            urc = _s32(self.client.native_call(self._fw_fs_unlink, (p_old,)))
            if urc != 0:
                raise SdCardError(f"fw_fs_unlink({dst_full}) failed before atomic rename: rc={urc}")
            unlinked_live = True
        p1 = self._write_cstr(_OFF_PATH1, tmp_full)
        p2 = self._write_cstr(_OFF_PATH2, dst_full)
        rrc = _s32(self.client.native_call(self._fw_fs_rename, (p1, p2)))
        if rrc != 0:
            err = SdCardError(
                f"fw_fs_rename({tmp_full} -> {dst_full}) failed: rc={rrc} "
                f"(verified temp file preserved at {tmp_full})"
            )
            setattr(err, "_unlinked_live", unlinked_live)
            raise err
        return unlinked_live

    def _read_mount_gen(self, drive: str) -> int | None:
        idx = 1 if drive.upper() == "B" else 0
        try:
            raw = self.client.mem_read(self._loader_mount_gen_va + idx * 4, 4, width=4)
            return struct.unpack("<I", raw)[0]
        except Exception:
            return None

    def _cleanup_temp_if_safe(
        self,
        tmp_full: str,
        *,
        unlinked_live: bool,
        expected_mount_gen: int | None = None,
    ) -> None:
        if unlinked_live:
            return
        try:
            # H1: Never unlink temp files while movie recording is active or after SD card swap/eject
            self._check_not_recording()
            if expected_mount_gen is not None:
                cur_gen = self._read_mount_gen(tmp_full[0])
                if cur_gen is None or cur_gen != expected_mount_gen:
                    return
                if expected_mount_gen != 0 and (cur_gen & 1) == 0:
                    return
            self._ensure_staging_ready()
            if self._file_exists_full(tmp_full):
                p_tmp = self._write_cstr(_OFF_PATH1, tmp_full)
                self.client.native_call(self._fw_fs_unlink, (p_tmp,))
        except Exception:
            pass

    def _write_bulk_stream(
        self,
        full: str,
        total: int,
        chunk_iter: Callable[[int], bytes],
        *,
        verify: bool = True,
        atomic: bool = True,
        mkdirs: bool = False,
        check_recording: bool = True,
        progress_cb: Callable[[int, int], None] | None = None,
    ) -> SdTransferResult:
        """High-speed 256 KiB bulk SD upload + in-camera physical readback CRC32 verification."""
        t0 = time.monotonic()
        if check_recording:
            self._check_not_recording()
        target_for_stream = _temp_sibling_path(full) if atomic else full
        start_mount_gen = self._read_mount_gen(full[0]) if atomic else None
        h_sha = hashlib.sha256()
        want_crc = 0
        sent = 0
        opened = False
        unlinked_live = False
        use_pipeline = bool(self.capabilities() & FXP2_CAP_FS_PIPELINE)
        try:
            _fd, max_chunk, _fsz = self.client.fs_open(
                target_for_stream, mode=FXP2_FS_OPEN_MODE_REPLACE, mkdirs=mkdirs
            )
            opened = True
            while sent < total:
                piece = chunk_iter(min(max_chunk, total - sent))
                if not piece:
                    raise SdCardError(f"Source stream ended early at {sent}/{total}")
                h_sha.update(piece)
                want_crc = zlib.crc32(piece, want_crc) & 0xFFFFFFFF
                if use_pipeline:
                    self.client.fs_write_chunk_async(piece, sent)
                    sent += len(piece)
                else:
                    written, cam_crc, new_off = self.client.fs_write_chunk(piece, sent)
                    if written != len(piece) or new_off != sent + written or cam_crc != want_crc:
                        raise SdCardError(
                            f"Bulk write mismatch at {sent}/{total}: written={written}/{len(piece)}, "
                            f"off={new_off}, crc={cam_crc:#010x} vs {want_crc:#010x}"
                        )
                    sent += written
                if progress_cb is not None:
                    progress_cb(sent, total)
            if total == 0 and progress_cb is not None:
                progress_cb(0, 0)
            close_rc, final_crc, final_total = self.client.fs_close()
            opened = False
            if close_rc != 0 or final_total != total or final_crc != want_crc:
                raise SdCardError(
                    f"fs_close({target_for_stream}) mismatch: rc={close_rc}, "
                    f"total={final_total}/{total}, crc={final_crc:#010x} vs {want_crc:#010x}"
                )

            if verify:
                # Full in-camera SD physical readback CRC32 (zero USB data round-trip!)
                rb_sz, rb_crc, rb_rc = self.client.fs_crc32(target_for_stream)
                if rb_rc != 0 or rb_sz != total or rb_crc != want_crc:
                    raise SdCardError(
                        f"Post-write in-camera readback verification FAILED for {target_for_stream}: "
                        f"rc={rb_rc}, got {rb_sz} B (crc={rb_crc:#010x}), "
                        f"expected {total} B (crc={want_crc:#010x})"
                    )

            if atomic:
                unlinked_live = self._atomic_replace(target_for_stream, full)
        except BaseException as exc:
            if opened:
                try:
                    self.client.fs_close()
                except Exception:
                    pass
            if atomic:
                self._cleanup_temp_if_safe(
                    target_for_stream,
                    unlinked_live=unlinked_live or bool(getattr(exc, "_unlinked_live", False)),
                    expected_mount_gen=start_mount_gen,
                )
            raise

        return SdTransferResult(
            remote_path=full,
            size=total,
            crc32=want_crc,
            sha256=h_sha.hexdigest(),
            verified=verify,
            elapsed_s=time.monotonic() - t0,
        )

    def write_file(
        self,
        remote_path: str,
        data: bytes,
        *,
        drive: str | None = None,
        verify: bool = True,
        atomic: bool = True,
        mkdirs: bool = False,
        check_recording: bool = True,
        progress_cb: Callable[[int, int], None] | None = None,
    ) -> SdTransferResult:
        self._require_stream()
        self._ensure_staging_ready()
        if check_recording:
            self._check_not_recording()

        full = self.resolve_path(remote_path, drive=drive, for_write=True)
        _, rel = normalize_sd_path(full)
        if not rel:
            raise ValueError(f"Cannot write to drive root: {full}")

        pos = 0

        def _next_slice(n: int) -> bytes:
            nonlocal pos
            piece = data[pos : pos + n]
            pos += len(piece)
            return piece

        return self._write_bulk_stream(
            full,
            len(data),
            _next_slice,
            verify=verify,
            atomic=atomic,
            mkdirs=mkdirs,
            check_recording=False,
            progress_cb=progress_cb,
        )

    def push(
        self,
        local_path: str | Path,
        remote_path: str,
        *,
        drive: str | None = None,
        verify: bool = True,
        atomic: bool = True,
        mkdirs: bool = False,
        check_recording: bool = True,
        progress_cb: Callable[[int, int], None] | None = None,
    ) -> SdTransferResult:
        self._require_stream()
        src = Path(local_path)
        if not src.is_file():
            raise FileNotFoundError(f"Local file not found: {src}")
        self._ensure_staging_ready()
        if check_recording:
            self._check_not_recording()
        full = self.resolve_path(remote_path, drive=drive, for_write=True)
        _, rel = normalize_sd_path(full)
        if not rel:
            raise ValueError(f"Cannot write to drive root: {full}")
        total = src.stat().st_size
        with src.open("rb") as fh:
            return self._write_bulk_stream(
                full,
                total,
                fh.read,
                verify=verify,
                atomic=atomic,
                mkdirs=mkdirs,
                check_recording=False,
                progress_cb=progress_cb,
            )

    def push_patch(
        self,
        local_path: str | Path,
        *,
        drive: str | None = None,
        verify: bool = True,
        check_loader_id: bool = True,
        progress_cb: Callable[[int, int], None] | None = None,
    ) -> tuple[SdTransferResult, int, int]:
        """Validate and atomically push a `WL.PATCH` binary to `<drive>:\\Z52\\WL.PATCH`.

        Enforces `WL_EFFECTIVE_CODE_MAX` (2.0 MiB, protecting `patch_ext` and SD staging)
        and `loader_id` pairing before writing. Returns `(transfer_result, loader_id, patch_crc32)`.
        """
        src = Path(local_path)
        if not src.is_file():
            raise FileNotFoundError(f"WL.PATCH file not found: {src}")
        raw = src.read_bytes()
        expected_loader_id = 0
        if check_loader_id:
            hello = self.client.hello()
            expected_loader_id = hello.loader_id
        max_code = self.target.budgets.effective_wl_code_max
        hdr = validate_wl_patch(
            raw,
            expected_loader_id=expected_loader_id,
            max_code_size=max_code,
            max_file_size=max_code,
        )
        res = self.write_file(
            "Z52\\WL.PATCH",
            raw,
            drive=drive,
            verify=verify,
            atomic=True,
            mkdirs=True,
            check_recording=True,
            progress_cb=progress_cb,
        )
        return res, hdr.loader_id, hdr.crc32

    # ---- Rename / Remove ----
    def mv(self, old_path: str, new_path: str, *, drive: str | None = None, check_recording: bool = True) -> tuple[str, str]:
        self._ensure_staging_ready()
        if check_recording:
            self._check_not_recording()
        full_old = self.resolve_path(old_path, drive=drive, for_write=False)
        old_drv, old_rel = normalize_sd_path(full_old)
        if not old_rel:
            raise SdCardError(f"Refusing to rename drive root: {full_old}")
        new_explicit, _ = normalize_sd_path(new_path, drive=drive)
        full_new = self.resolve_path(new_path, drive=drive if new_explicit else old_drv, for_write=True)
        new_drv, new_rel = normalize_sd_path(full_new)
        if not new_rel:
            raise SdCardError(f"Refusing to rename onto drive root: {full_new}")
        if old_drv != new_drv:
            raise SdCardError(f"Cross-drive rename is forbidden: {full_old} -> {full_new}")
        p1_va = self._write_cstr(_OFF_PATH1, full_old)
        p2_va = self._write_cstr(_OFF_PATH2, full_new)
        rc = _s32(self.client.native_call(self._fw_fs_rename, (p1_va, p2_va)))
        if rc != 0:
            raise SdCardError(f"fw_fs_rename({full_old} -> {full_new}) failed: rc={rc}")
        return full_old, full_new

    def rm(self, path: str, *, drive: str | None = None, rmdir: bool = False, check_recording: bool = True) -> str:
        self._ensure_staging_ready()
        if check_recording:
            self._check_not_recording()
        full = self.resolve_path(path, drive=drive, for_write=False)
        _, rel = normalize_sd_path(full)
        if not rel:
            raise SdCardError(f"Refusing to remove drive root: {full}")
        p_va = self._write_cstr(_OFF_PATH1, full)
        fn_va = self._fw_fs_rmdir if rmdir else self._fw_fs_unlink
        rc = _s32(self.client.native_call(fn_va, (p_va,)))
        if rc != 0:
            op = "fw_fs_rmdir" if rmdir else "fw_fs_unlink"
            raise SdCardError(f"{op}({full}) failed: rc={rc}")
        return full
