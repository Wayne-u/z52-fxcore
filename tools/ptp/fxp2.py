"""FXP2 protocol client and pure-MEM_READ RTOS diagnostics (tasks / stack / watch)."""
from __future__ import annotations

import hashlib
import os
import struct
import time
import zlib
from collections.abc import Iterator, Sequence

from z52patch.target import TargetProfile, Z52_C120_PROFILE

from .proto import (
    BreakpointSlot,
    DebugHitSnapshot,
    DebugSnapState,
    FXP2_CMD_BP_CLEAR,
    FXP2_CMD_BP_SET,
    FXP2_CMD_CRASH_DUMP,
    FXP2_CMD_DBG_SNAP,
    FXP2_CMD_FS_CLOSE,
    FXP2_CMD_FS_CRC32,
    FXP2_CMD_FS_LIST,
    FXP2_CMD_FS_OPEN,
    FXP2_CMD_FS_READ,
    FXP2_CMD_FS_WRITE,
    FXP2_CMD_IDENTITY,
    FXP2_CMD_LOG_READ,
    FXP2_CMD_MEM_READ,
    FXP2_CMD_MEM_WRITE,
    FXP2_CMD_NATIVE_CALL,
    FXP2_CMD_PROBE_ATTACH,
    FXP2_CMD_PROBE_DETACH,
    FXP2_CMD_PROBE_LIST,
    FXP2_CMD_SAMPLE_ARM,
    FXP2_CMD_SAMPLE_READ,
    FXP2_CMD_STATUS,
    FXP2_CMD_SYSREGS,
    FXP2_CMD_TRACE_CTRL,
    FXP2_CMD_TRACE_READ,
    FXP2_CMD_TRANSLATE,
    FXP2_CMD_WP_CLEAR,
    FXP2_CMD_WP_READ,
    FXP2_CMD_WP_SET,
    FXP2_CRASH_DUMP_FLAG_CLEAR,
    FXP2_CTRL_CANCEL,
    FXP2_CTRL_LOCK_WRITE,
    FXP2_CTRL_UNLOCK_WRITE,
    FXP2_FS_OPEN_FLAG_MKDIRS,
    FXP2_FS_OPEN_FLAG_PREFETCH,
    FXP2_FS_OPEN_MODE_RDONLY,
    FXP2_FS_WRITE_FLAG_ASYNC,
    FXP2_MAGIC,
    FXP2_MAX_MEM_READ,
    FXP2_MAX_MEM_WRITE,
    FXP2_OP_CONTROL,
    FXP2_OP_FETCH,
    FXP2_OP_HELLO,
    FXP2_OP_SUBMIT,
    FXP2_ST_OK,
    FXP2_UNLOCK_MAGIC,
    FrameSampleData,
    FrameSampleHeader,
    Fxp2CrashDump,
    Fxp2Error,
    Fxp2Hello,
    Fxp2Identity,
    Fxp2LogChunk,
    Fxp2Status,
    Fxp2Sysregs,
    Fxp2Translate,
    HotProbeAttachResult,
    HotProbeList,
    HotProbeSlot,
    OBS_FS_READY,
    OBS_PROBE_FLAG_COUNT_ONLY,
    OBS_PROBE_FLAG_FILTER_X0_EQ,
    OBS_PROBE_FLAG_FILTER_X0_NE,
    OBS_PROBE_FLAG_NO_AUTO_DETACH,
    OBS_PROBE_SKIP_MASK,
    OBS_PROBE_SKIP_SHIFT,
    FXP2_DBG_FLAG_COUNT_ONLY,
    FXP2_DBG_FLAG_ONCE,
    FXP2_DBG_SKIP_MASK,
    FXP2_DBG_SKIP_SHIFT,
    OBS_SAMPLE_OP_ARM,
    OBS_SAMPLE_OP_STATUS,
    OBS_TRACE_OP_RESET,
    OBS_TRACE_OP_START,
    OBS_TRACE_OP_STATUS,
    OBS_TRACE_OP_STOP,
    ObserverEvent,
    RtosStackInfo,
    RtosTaskInfo,
    SdDirEntry,
    SdDirPage,
    TraceChunk,
    TraceStatus,
    WatchpointHit,
    WatchpointSlot,
    WatchpointState,
    _BP_CLEAR_REQ_STRUCT,
    _BP_SET_REQ_STRUCT,
    _BP_SLOT_STRUCT,
    _CALL_REQ_STRUCT,
    _CALL_RESP_STRUCT,
    _CRASH_HDR_STRUCT,
    _CRASH_REQ_STRUCT,
    _DBG_SNAP_HDR_STRUCT,
    _DBG_SNAP_STRUCT,
    _FS_CLOSE_RESP_STRUCT,
    _FS_CRC32_REQ_STRUCT,
    _FS_CRC32_RESP_STRUCT,
    _FS_DIR_ENTRY_STRUCT,
    _FS_LIST_REQ_STRUCT,
    _FS_LIST_RESP_HDR_STRUCT,
    _FS_OPEN_REQ_STRUCT,
    _FS_OPEN_RESP_STRUCT,
    _FS_READ_REQ_STRUCT,
    _FS_READ_RESP_STRUCT,
    _FS_WRITE_REQ_STRUCT,
    _FS_WRITE_RESP_STRUCT,
    _HELLO_STRUCT,
    _IDENTITY_STRUCT,
    _LOG_REQ_STRUCT,
    _LOG_RESP_HDR_STRUCT,
    _MEM_REQ_STRUCT,
    _OBS_EVENT_STRUCT,
    _OBS_FRAME_HDR_STRUCT,
    _OBS_PROBE_ATTACH_REQ_STRUCT,
    _OBS_PROBE_ATTACH_RESP_STRUCT,
    _OBS_PROBE_DETACH_REQ_STRUCT,
    _OBS_PROBE_DETACH_RESP_STRUCT,
    _OBS_PROBE_LIST_HDR_STRUCT,
    _OBS_PROBE_SLOT_STRUCT,
    _OBS_SAMPLE_ARM_REQ_STRUCT,
    _OBS_SAMPLE_READ_REQ_STRUCT,
    _OBS_SAMPLE_READ_RESP_STRUCT,
    _OBS_TRACE_CTRL_REQ_STRUCT,
    _OBS_TRACE_CTRL_RESP_STRUCT,
    _OBS_TRACE_READ_REQ_STRUCT,
    _OBS_TRACE_READ_RESP_STRUCT,
    _REQ_HDR_STRUCT,
    _RESP_HDR_STRUCT,
    _STATUS_STRUCT,
    _SYSREGS_STRUCT,
    _TRANSLATE_REQ_STRUCT,
    _TRANSLATE_RESP_STRUCT,
    _WP_CLEAR_REQ_STRUCT,
    _WP_HIT_STRUCT,
    _WP_READ_HDR_STRUCT,
    _WP_SET_REQ_STRUCT,
    _WP_SLOT_STRUCT,
)
from .rtos import read_rtos_task_stack, read_rtos_tasks
from .transport import (
    PtpError,
    PtpTransport,
    RC_DEVICE_BUSY,
    RC_OK,
    RC_OP_NOT_SUPPORTED,
)

class Fxp2Client:
    """High-level FXP2 protocol client over any PtpTransport."""

    def __init__(self, transport: PtpTransport, *, target: TargetProfile | None = None) -> None:
        self.transport = transport
        self.target: TargetProfile = target or Z52_C120_PROFILE
        self.session_id = 0
        self.generation = 0
        # Non-zero seed avoids colliding with the camera's replay tombstone across
        # separate CLI invocations sharing a persistent Windows WPD session.
        seed = ((time.time_ns() >> 8) ^ (os.getpid() * 0x9E3779B1)) & 0x7FFFFFFF
        self._next_req_id = seed if seed != 0 else 1

    def hello(self) -> Fxp2Hello:
        resp = self.transport.transaction(FXP2_OP_HELLO, expect_data=True)
        if resp.code == RC_OP_NOT_SUPPORTED:
            raise PtpError("FXP2 gate is closed (Z52\\WL.DBG missing -> PTP 0x2005)", code=resp.code)
        if resp.code != RC_OK:
            raise PtpError(f"FXP2 HELLO failed: {resp.code:#06x}", code=resp.code)
        if len(resp.data) != _HELLO_STRUCT.size:
            raise PtpError(f"FXP2 HELLO bad length: {len(resp.data)}")
        vals = _HELLO_STRUCT.unpack(resp.data)
        if vals[0] != FXP2_MAGIC:
            raise PtpError(f"FXP2 HELLO bad magic: {vals[0]:#010x}")
        h = Fxp2Hello(*vals[1:])
        self.session_id = h.session_id
        self.generation = h.generation
        return h

    def _ensure_hello(self) -> None:
        if self.generation == 0 or self.session_id == 0:
            self.hello()

    def control(self, ctrl_op: int, arg0: int = 0, arg1: int = 0) -> tuple[int, int, int]:
        resp = self.transport.transaction(FXP2_OP_CONTROL, (ctrl_op, arg0, arg1))
        if resp.code != RC_OK:
            raise PtpError(f"FXP2 CONTROL({ctrl_op}) failed: {resp.code:#06x}", code=resp.code)
        if len(resp.params) >= 2:
            self.generation = resp.params[1]
        p0 = resp.params[0] if len(resp.params) > 0 else 0
        p1 = resp.params[1] if len(resp.params) > 1 else self.generation
        p2 = resp.params[2] if len(resp.params) > 2 else 0
        return (p0, p1, p2)

    def unlock_write(self) -> tuple[int, int, int]:
        self._ensure_hello()
        return self.control(FXP2_CTRL_UNLOCK_WRITE, FXP2_UNLOCK_MAGIC)

    def lock_write(self) -> tuple[int, int, int]:
        return self.control(FXP2_CTRL_LOCK_WRITE)

    def cancel(self) -> tuple[int, int, int]:
        return self.control(FXP2_CTRL_CANCEL)

    def execute(
        self,
        cmd: int,
        body: bytes = b"",
        *,
        flags: int = 0,
        request_id: int | None = None,
        poll_timeout: float = 5.0,
    ) -> bytes:
        self._ensure_hello()
        rid = self._next_req_id if request_id is None else request_id
        if request_id is None:
            self._next_req_id += 1
        pkt = _REQ_HDR_STRUCT.pack(
            FXP2_MAGIC, rid, self.session_id, self.generation, cmd, flags, len(body)
        ) + body
        sub = self.transport.transaction(FXP2_OP_SUBMIT, data=pkt)
        if sub.code == RC_DEVICE_BUSY:
            # Recover automatically if a previous CLI invocation exited after SUBMIT
            # without completing FETCH (leaving req_state == READY on the camera).
            self.cancel()
            pkt = _REQ_HDR_STRUCT.pack(
                FXP2_MAGIC, rid, self.session_id, self.generation, cmd, flags, len(body)
            ) + body
            sub = self.transport.transaction(FXP2_OP_SUBMIT, data=pkt)
        if sub.code != RC_OK:
            raise PtpError(f"FXP2 SUBMIT(cmd={cmd:#x}) failed: {sub.code:#06x}", code=sub.code)

        deadline = time.monotonic() + poll_timeout
        while True:
            fetch = self.transport.transaction(FXP2_OP_FETCH, (rid,), expect_data=True)
            if fetch.code == RC_DEVICE_BUSY:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"FXP2 FETCH(req={rid}) timed out waiting for RTOS task")
                time.sleep(0.002)
                continue
            if fetch.code != RC_OK:
                raise PtpError(f"FXP2 FETCH(req={rid}) failed: {fetch.code:#06x}", code=fetch.code)
            if len(fetch.data) < _RESP_HDR_STRUCT.size:
                raise PtpError(f"FXP2 FETCH short response: {len(fetch.data)} B")
            magic, r_rid, _r_sid, _r_gen, status, body_len = _RESP_HDR_STRUCT.unpack_from(fetch.data, 0)
            if magic != FXP2_MAGIC or r_rid != rid:
                raise PtpError(f"FXP2 FETCH header mismatch: magic={magic:#x} rid={r_rid}!= {rid}")
            if status != FXP2_ST_OK:
                raise Fxp2Error(status, f"cmd={cmd:#x} req={rid}")
            return fetch.data[_RESP_HDR_STRUCT.size : _RESP_HDR_STRUCT.size + body_len]

    def identity(self) -> Fxp2Identity:
        raw = self.execute(FXP2_CMD_IDENTITY)
        vals = _IDENTITY_STRUCT.unpack(raw)
        if vals[0] != FXP2_MAGIC:
            raise PtpError(f"Bad identity magic: {vals[0]:#x}")
        target = vals[10].split(b"\x00", 1)[0].decode("ascii", "replace")
        return Fxp2Identity(
            abi_version=vals[1],
            loader_id=vals[2],
            profile=vals[3],
            feature_mask=vals[4],
            task_id=vals[5],
            task_ticks=vals[6],
            max_tskid=vals[7],
            tcb_table_va=vals[8],
            state_ram_va=vals[9],
            target=target,
        )

    def status(self) -> Fxp2Status:
        raw = self.execute(FXP2_CMD_STATUS)
        v = _STATUS_STRUCT.unpack(raw)
        return Fxp2Status(
            session_id=v[0],
            generation=v[1],
            write_unlocked=bool(v[2]),
            dbg_gate_active=bool(v[3]),
            task_ticks=v[4],
            req_state=v[5],
            hello_cnt=v[6],
            submit_cnt=v[7],
            fetch_cnt=v[8],
            ctrl_cnt=v[9],
            exec_cnt=v[10],
            err_cnt=v[11],
            gate_reject_cnt=v[12],
            shoot_mode=v[13],
            disp_va_state=v[14],
            loader_loaded=bool(v[15]),
        )

    def sysregs(self) -> Fxp2Sysregs:
        raw = self.execute(FXP2_CMD_SYSREGS)
        return Fxp2Sysregs(*_SYSREGS_STRUCT.unpack(raw))

    def translate(self, va: int, *, write: bool = False) -> Fxp2Translate:
        raw = self.execute(FXP2_CMD_TRANSLATE, _TRANSLATE_REQ_STRUCT.pack(va, 1 if write else 0, 0))
        r_va, par, pa, fault, attr, is_dev, is_flash = _TRANSLATE_RESP_STRUCT.unpack(raw)
        return Fxp2Translate(
            va=r_va,
            par_el1=par,
            pa=pa,
            fault=bool(fault),
            attr=attr,
            is_device=bool(is_dev),
            is_flash=bool(is_flash),
        )

    def mem_read(self, va: int, length: int, *, width: int = 4, flags: int = 0) -> bytes:
        if width not in (1, 2, 4, 8):
            raise ValueError(f"Unsupported width: {width} (expected 1, 2, 4, or 8)")
        if length <= 0:
            raise ValueError("length must be positive")
        out = bytearray()
        chunk_cap = (FXP2_MAX_MEM_READ // width) * width
        off = 0
        while off < length:
            n = min(length - off, chunk_cap)
            req = _MEM_REQ_STRUCT.pack(va + off, n, width, flags, 0)
            out.extend(self.execute(FXP2_CMD_MEM_READ, req))
            off += n
        return bytes(out)

    def mem_write(self, va: int, data: bytes, *, width: int = 4, flags: int = 0) -> None:
        if width not in (1, 2, 4, 8):
            raise ValueError(f"Unsupported width: {width} (expected 1, 2, 4, or 8)")
        if not data:
            raise ValueError("data cannot be empty")
        chunk_cap = (FXP2_MAX_MEM_WRITE // width) * width
        off = 0
        while off < len(data):
            piece = data[off : off + chunk_cap]
            req = _MEM_REQ_STRUCT.pack(va + off, len(piece), width, flags, 0) + piece
            self.execute(FXP2_CMD_MEM_WRITE, req)
            off += len(piece)

    def native_call(self, fn_va: int, args: Sequence[int] = ()) -> int:
        if len(args) > 8:
            raise ValueError("native_call supports at most 8 arguments")
        padded = [int(a) & 0xFFFFFFFFFFFFFFFF for a in args] + [0] * (8 - len(args))
        raw = self.execute(FXP2_CMD_NATIVE_CALL, _CALL_REQ_STRUCT.pack(fn_va, *padded))
        return _CALL_RESP_STRUCT.unpack(raw)[0]

    def crash_dump(self, *, clear: bool = False) -> Fxp2CrashDump:
        flags = FXP2_CRASH_DUMP_FLAG_CLEAR if clear else 0
        raw = self.execute(FXP2_CMD_CRASH_DUMP, _CRASH_REQ_STRUCT.pack(flags, 0))
        if len(raw) != _CRASH_HDR_STRUCT.size:
            raise PtpError(f"FXP2 CRASH_DUMP bad length: {len(raw)} != {_CRASH_HDR_STRUCT.size}")
        vals = _CRASH_HDR_STRUCT.unpack(raw)
        stack_valid = vals[6]
        stack_bytes = vals[49][: min(stack_valid, 512)]
        return Fxp2CrashDump(
            magic=vals[0],
            version=vals[1],
            vbar_installed_mask=vals[2],
            crash_valid=bool(vals[3]),
            crash_count=vals[4],
            crash_cpu=vals[5],
            stack_valid=stack_valid,
            probe_fault_total=vals[7],
            vbar_active_va=vals[8],
            last_fault_esr=vals[9],
            last_fault_far=vals[10],
            last_fault_elr=vals[11],
            esr_el1=vals[12],
            far_el1=vals[13],
            elr_el1=vals[14],
            spsr_el1=vals[15],
            sp=vals[16],
            tpidr_el1=vals[17],
            regs=tuple(vals[18:49]),
            stack_dump=stack_bytes,
        )

    def log_read(self, from_seq: int = 0, *, max_bytes: int = 3800) -> Fxp2LogChunk:
        raw = self.execute(FXP2_CMD_LOG_READ, _LOG_REQ_STRUCT.pack(from_seq, max_bytes, 0))
        if len(raw) < _LOG_RESP_HDR_STRUCT.size:
            raise PtpError(f"FXP2 LOG_READ short response: {len(raw)} B")
        next_seq, total_written, dropped_bytes, chunk_len, entry_count = _LOG_RESP_HDR_STRUCT.unpack_from(raw, 0)
        payload = raw[_LOG_RESP_HDR_STRUCT.size : _LOG_RESP_HDR_STRUCT.size + chunk_len]
        return Fxp2LogChunk(
            next_seq=next_seq,
            total_written=total_written,
            dropped_bytes=dropped_bytes,
            entry_count=entry_count,
            text=payload.decode("utf-8", "replace"),
            raw=payload,
        )

    def log_stream(
        self,
        *,
        from_seq: int = 0,
        follow: bool = False,
        interval: float = 0.2,
        max_bytes: int = 3800,
    ) -> Iterator[Fxp2LogChunk]:
        cursor = from_seq
        snapshot_end: int | None = None
        while True:
            chunk = self.log_read(cursor, max_bytes=max_bytes)
            if not follow and snapshot_end is None:
                snapshot_end = chunk.total_written
            cursor = chunk.next_seq
            yield chunk
            if not follow:
                if not chunk.raw or len(chunk.raw) < max_bytes or (snapshot_end is not None and cursor >= snapshot_end):
                    break
            else:
                if not chunk.raw:
                    time.sleep(interval)

    # ---- Pure-MEM_READ RTOS Diagnostics (delegated to tools/ptp/rtos.py) ----
    def read_tasks(self, *, max_scan: int | None = None, limit: int | None = None) -> list[RtosTaskInfo]:
        """Enumerate live SOLID-OS/TOPPERS-FMP tasks via target RTOS TCB pointer table."""
        return read_rtos_tasks(self, target=self.target, max_scan=max_scan, limit=limit)

    def read_task_stack(self, tid: int, *, max_frames: int = 16) -> RtosStackInfo:
        """Inspect a task's stack watermark and AArch64 FP/LR backtrace via direct TCB lookup."""
        return read_rtos_task_stack(self, tid, target=self.target, max_frames=max_frames)

    def watch_memory(
        self,
        va: int,
        length: int,
        *,
        width: int = 4,
        interval: float = 0.5,
        count: int = 0,
    ) -> Iterator[tuple[int, float, bytes, list[tuple[int, bytes, bytes]]]]:
        """Poll [va, va + length) periodically and yield byte-range diffs."""
        prev: bytes | None = None
        i = 0
        while count <= 0 or i < count:
            cur = self.mem_read(va, length, width=width)
            diffs: list[tuple[int, bytes, bytes]] = []
            if prev is not None and cur != prev:
                for off in range(0, length, width):
                    old_w = prev[off : off + width]
                    new_w = cur[off : off + width]
                    if old_w != new_w:
                        diffs.append((off, old_w, new_w))
            yield i, time.time(), cur, diffs
            prev = cur
            i += 1
            if count <= 0 or i < count:
                time.sleep(interval)

    # ---- Stage 3: EventTrace, FrameSample, and Hot-Probe ----
    def trace_ctrl(
        self,
        op: int,
        *,
        slot_mask: int = 0,
        probe_mask: int = 0,
    ) -> TraceStatus:
        lo = slot_mask & 0xFFFFFFFFFFFFFFFF
        hi = (slot_mask >> 64) & 0xFFFFFFFFFFFFFFFF
        req = _OBS_TRACE_CTRL_REQ_STRUCT.pack(op, probe_mask & 0xFFFF, lo, hi)
        raw = self.execute(FXP2_CMD_TRACE_CTRL, req)
        if len(raw) != _OBS_TRACE_CTRL_RESP_STRUCT.size:
            raise PtpError(f"TRACE_CTRL bad length: {len(raw)}")
        return TraceStatus(*_OBS_TRACE_CTRL_RESP_STRUCT.unpack(raw))

    def trace_status(self) -> TraceStatus:
        return self.trace_ctrl(OBS_TRACE_OP_STATUS)

    def trace_start(self, *, slot_mask: int = 0, probe_mask: int = 0xFFFF) -> TraceStatus:
        return self.trace_ctrl(OBS_TRACE_OP_START, slot_mask=slot_mask, probe_mask=probe_mask)

    def trace_stop(self) -> TraceStatus:
        return self.trace_ctrl(OBS_TRACE_OP_STOP)

    def trace_reset(self) -> TraceStatus:
        return self.trace_ctrl(OBS_TRACE_OP_RESET)

    def trace_read(self, from_seq: int = 0, *, max_events: int = 60) -> TraceChunk:
        raw = self.execute(FXP2_CMD_TRACE_READ, _OBS_TRACE_READ_REQ_STRUCT.pack(from_seq, max_events))
        if len(raw) < _OBS_TRACE_READ_RESP_STRUCT.size:
            raise PtpError(f"TRACE_READ short response: {len(raw)} B")
        (
            next_seq,
            write_seq,
            oldest_seq,
            dropped_events,
            count,
            payload_crc32,
            accepting,
            cntfrq_el0,
        ) = _OBS_TRACE_READ_RESP_STRUCT.unpack_from(raw, 0)
        payload = raw[_OBS_TRACE_READ_RESP_STRUCT.size : _OBS_TRACE_READ_RESP_STRUCT.size + count * 64]
        if len(payload) != count * 64:
            raise PtpError(f"TRACE_READ truncated payload: {len(payload)} != {count * 64}")
        calc_crc = zlib.crc32(payload) & 0xFFFFFFFF
        if calc_crc != payload_crc32:
            raise PtpError(f"TRACE_READ CRC32 mismatch: calc={calc_crc:#010x} != hdr={payload_crc32:#010x}")
        events = tuple(
            ObserverEvent(*_OBS_EVENT_STRUCT.unpack_from(payload, i * 64))
            for i in range(count)
        )
        return TraceChunk(
            next_seq=next_seq,
            write_seq=write_seq,
            oldest_seq=oldest_seq,
            dropped_events=dropped_events,
            count=count,
            payload_crc32=payload_crc32,
            accepting=accepting,
            cntfrq_el0=cntfrq_el0,
            events=events,
            raw_bytes=payload,
            sha256=hashlib.sha256(payload).hexdigest(),
        )

    def trace_drain(self, *, from_seq: int = 0, max_events: int = 60) -> tuple[list[ObserverEvent], TraceChunk, str]:
        all_events: list[ObserverEvent] = []
        hasher = hashlib.sha256()
        cursor = from_seq
        last_chunk: TraceChunk | None = None
        while True:
            chunk = self.trace_read(cursor, max_events=max_events)
            last_chunk = chunk
            all_events.extend(chunk.events)
            hasher.update(chunk.raw_bytes)
            cursor = chunk.next_seq
            if chunk.count == 0 or cursor > chunk.write_seq:
                break
        assert last_chunk is not None
        return all_events, last_chunk, hasher.hexdigest()

    def sample_arm(
        self,
        *,
        op: int = OBS_SAMPLE_OP_ARM,
        roi_x: int = 0,
        roi_y: int = 0,
        roi_w: int = 64,
        roi_h: int = 64,
        include_uv: bool = True,
    ) -> FrameSampleHeader:
        req = _OBS_SAMPLE_ARM_REQ_STRUCT.pack(op, roi_x, roi_y, roi_w, roi_h, 1 if include_uv else 0)
        raw = self.execute(FXP2_CMD_SAMPLE_ARM, req)
        if len(raw) != _OBS_FRAME_HDR_STRUCT.size:
            raise PtpError(f"SAMPLE_ARM bad length: {len(raw)}")
        v = _OBS_FRAME_HDR_STRUCT.unpack(raw)
        return FrameSampleHeader(
            magic=v[0],
            state=v[1],
            frame_seq=v[2],
            disp_state=v[3],
            cntpct_el0=v[4],
            fmt=v[5],
            buf_w=v[6],
            buf_h=v[7],
            ystride=v[8],
            uvstride=v[9],
            crop_x0=v[10],
            crop_y0=v[11],
            crop_w=v[12],
            crop_h=v[13],
            roi_x=v[14],
            roi_y=v[15],
            roi_w=v[16],
            roi_h=v[17],
            include_uv=bool(v[18]),
            raw_y_va=v[19],
            raw_uv_va=v[20],
            y_pa=v[21],
            uv_pa=v[22],
            y_bytes=v[23],
            uv_bytes=v[24],
            total_bytes=v[25],
            crc32=v[26],
        )

    def sample_capture(
        self,
        *,
        roi_x: int = 0,
        roi_y: int = 0,
        roi_w: int = 64,
        roi_h: int = 64,
        include_uv: bool = True,
        timeout: float = 5.0,
    ) -> FrameSampleData:
        self.sample_arm(
            op=OBS_SAMPLE_OP_ARM,
            roi_x=roi_x,
            roi_y=roi_y,
            roi_w=roi_w,
            roi_h=roi_h,
            include_uv=include_uv,
        )
        deadline = time.monotonic() + timeout
        hdr: FrameSampleHeader
        while True:
            hdr = self.sample_arm(op=OBS_SAMPLE_OP_STATUS)
            if hdr.state == OBS_FS_READY:
                break
            if time.monotonic() >= deadline:
                raise TimeoutError(f"FrameSample timed out waiting for LiveView frame (state={hdr.state})")
            time.sleep(0.02)

        buf = bytearray()
        offset = 0
        while offset < hdr.total_bytes:
            raw = self.execute(FXP2_CMD_SAMPLE_READ, _OBS_SAMPLE_READ_REQ_STRUCT.pack(offset, 3840))
            if len(raw) < _OBS_SAMPLE_READ_RESP_STRUCT.size:
                raise PtpError(f"SAMPLE_READ short response: {len(raw)} B")
            r_off, clen, total_b, chunk_crc, _sample_crc, st = _OBS_SAMPLE_READ_RESP_STRUCT.unpack_from(raw, 0)
            if st != OBS_FS_READY or r_off != offset:
                raise PtpError(f"SAMPLE_READ state/offset mismatch: st={st} off={r_off}!={offset}")
            chunk = raw[_OBS_SAMPLE_READ_RESP_STRUCT.size : _OBS_SAMPLE_READ_RESP_STRUCT.size + clen]
            if (zlib.crc32(chunk) & 0xFFFFFFFF) != chunk_crc:
                raise PtpError(f"SAMPLE_READ chunk CRC32 mismatch at offset {offset}")
            buf.extend(chunk)
            offset += clen
            if clen == 0 or offset >= total_b:
                break

        data = bytes(buf)
        crc_ok = (zlib.crc32(data) & 0xFFFFFFFF) == hdr.crc32
        if not crc_ok:
            raise PtpError(
                f"FrameSample full CRC32 mismatch: calc={zlib.crc32(data) & 0xFFFFFFFF:#010x} != hdr={hdr.crc32:#010x}"
            )
        return FrameSampleData(
            header=hdr,
            data=data,
            crc32_ok=crc_ok,
            sha256=hashlib.sha256(data).hexdigest(),
        )

    def probe_attach(
        self,
        callsite_va: int,
        expected_orig_insn: int,
        *,
        auto_detach: bool = True,
        count_only: bool = False,
        skip_hits: int = 0,
        x0_eq: int | None = None,
        x0_ne: int | None = None,
    ) -> HotProbeAttachResult:
        if x0_eq is not None and x0_ne is not None:
            raise ValueError("Cannot specify both x0_eq and x0_ne on the same hot-probe")
        if skip_hits < 0 or skip_hits > OBS_PROBE_SKIP_MASK:
            raise ValueError(f"Hot-probe skip_hits out of range (0..{OBS_PROBE_SKIP_MASK}): {skip_hits}")
        flags = 0 if auto_detach else OBS_PROBE_FLAG_NO_AUTO_DETACH
        if count_only:
            flags |= OBS_PROBE_FLAG_COUNT_ONLY
        if x0_eq is not None:
            flags |= OBS_PROBE_FLAG_FILTER_X0_EQ
        elif x0_ne is not None:
            flags |= OBS_PROBE_FLAG_FILTER_X0_NE
        flags |= (skip_hits & OBS_PROBE_SKIP_MASK) << OBS_PROBE_SKIP_SHIFT
        req = _OBS_PROBE_ATTACH_REQ_STRUCT.pack(callsite_va, expected_orig_insn & 0xFFFFFFFF, flags)
        if x0_eq is not None or x0_ne is not None:
            fval = (x0_eq if x0_eq is not None else x0_ne) & 0xFFFFFFFFFFFFFFFF
            req += struct.pack("<Q", fval)
        raw = self.execute(FXP2_CMD_PROBE_ATTACH, req)
        if len(raw) != _OBS_PROBE_ATTACH_RESP_STRUCT.size:
            raise PtpError(f"PROBE_ATTACH bad length: {len(raw)}")
        pid, is_link, cva, ppa, tva, otgt, oinsn, pinsn = _OBS_PROBE_ATTACH_RESP_STRUCT.unpack(raw)
        return HotProbeAttachResult(
            probe_id=pid,
            is_link=bool(is_link),
            callsite_va=cva,
            phys_pa=ppa,
            tramp_va=tva,
            orig_target=otgt,
            orig_insn=oinsn,
            patched_insn=pinsn,
        )

    def probe_detach(self, probe_id: int = 0xFFFFFFFF) -> tuple[int, int]:
        raw = self.execute(FXP2_CMD_PROBE_DETACH, _OBS_PROBE_DETACH_REQ_STRUCT.pack(probe_id & 0xFFFFFFFF, 0))
        if len(raw) != _OBS_PROBE_DETACH_RESP_STRUCT.size:
            raise PtpError(f"PROBE_DETACH bad length: {len(raw)}")
        return _OBS_PROBE_DETACH_RESP_STRUCT.unpack(raw)

    def probe_list(self) -> HotProbeList:
        raw = self.execute(FXP2_CMD_PROBE_LIST)
        if len(raw) < _OBS_PROBE_LIST_HDR_STRUCT.size:
            raise PtpError(f"PROBE_LIST short response: {len(raw)} B")
        slot_count, active_count, attach_total, detach_total = _OBS_PROBE_LIST_HDR_STRUCT.unpack_from(raw, 0)
        slots: list[HotProbeSlot] = []
        off = _OBS_PROBE_LIST_HDR_STRUCT.size
        for i in range(slot_count):
            cva, rva, ppa, otgt, oinsn, pinsn, act, is_lnk, auto_d, infl, hits = _OBS_PROBE_SLOT_STRUCT.unpack_from(
                raw, off + i * _OBS_PROBE_SLOT_STRUCT.size
            )
            slots.append(
                HotProbeSlot(
                    probe_id=i,
                    callsite_va=cva,
                    rw_va=rva,
                    phys_pa=ppa,
                    orig_target=otgt,
                    orig_insn=oinsn,
                    patched_insn=pinsn,
                    active=bool(act),
                    is_link=bool(is_lnk),
                    auto_detach=bool(auto_d),
                    in_flight=infl,
                    hit_count=hits,
                )
            )
        return HotProbeList(
            slot_count=slot_count,
            active_count=active_count,
            attach_total=attach_total,
            detach_total=detach_total,
            slots=tuple(slots),
        )

    def wp_set(
        self,
        addr: int,
        *,
        width: int = 4,
        mode: str = "write",
        slot: int = 0,
        once: bool = False,
        count_only: bool = False,
        skip_hits: int = 0,
    ) -> tuple[int, int, int]:
        mode_map = {"read": 1, "r": 1, "write": 2, "w": 2, "rw": 3}
        if mode not in mode_map:
            raise ValueError(f"Unsupported watchpoint mode: {mode!r} (expected read/write/rw)")
        if skip_hits < 0 or skip_hits > FXP2_DBG_SKIP_MASK:
            raise ValueError(f"Watchpoint skip_hits out of range (0..{FXP2_DBG_SKIP_MASK}): {skip_hits}")
        flags = (
            (FXP2_DBG_FLAG_ONCE if once else 0)
            | (FXP2_DBG_FLAG_COUNT_ONLY if count_only else 0)
            | ((skip_hits & FXP2_DBG_SKIP_MASK) << FXP2_DBG_SKIP_SHIFT)
        )
        req = _WP_SET_REQ_STRUCT.pack(addr, slot, width, mode_map[mode], flags)
        raw = self.execute(FXP2_CMD_WP_SET, req)
        active_mask, hit_seq, synced_mask, _hc, _st, _res = _WP_READ_HDR_STRUCT.unpack(raw)
        return (active_mask, hit_seq, synced_mask)

    def wp_clear(self, slot: int = 0xFFFFFFFF, *, reset_hits: bool = False) -> tuple[int, int, int]:
        req = _WP_CLEAR_REQ_STRUCT.pack(slot & 0xFFFFFFFF, 1 if reset_hits else 0)
        raw = self.execute(FXP2_CMD_WP_CLEAR, req)
        active_mask, hit_seq, synced_mask, _hc, _st, _res = _WP_READ_HDR_STRUCT.unpack(raw)
        return (active_mask, hit_seq, synced_mask)

    def wp_read(self) -> WatchpointState:
        raw = self.execute(FXP2_CMD_WP_READ)
        active_mask, hit_seq, synced_mask, hit_count, step_total, _res = _WP_READ_HDR_STRUCT.unpack_from(raw, 0)
        off = _WP_READ_HDR_STRUCT.size
        slots: list[WatchpointSlot] = []
        for i in range(4):
            addr, wvr, wcr, width, mode, en = _WP_SLOT_STRUCT.unpack_from(raw, off + i * 32)
            slots.append(WatchpointSlot(i, addr, wvr, wcr, width, mode, bool(en)))
        off += 4 * 32
        hits: list[WatchpointHit] = []
        for i in range(hit_count):
            hits.append(WatchpointHit(*_WP_HIT_STRUCT.unpack_from(raw, off + i * 64)))
        return WatchpointState(
            active_mask=active_mask,
            hit_seq=hit_seq,
            synced_cpu_mask=synced_mask,
            step_total=step_total,
            slots=tuple(slots),
            hits=tuple(hits),
        )

    def fs_list_page(
        self,
        dir_path: str,
        *,
        start_index: int = 0,
        attr_mask: int = 0,
    ) -> SdDirPage:
        raw_path = dir_path.encode("ascii")
        if len(raw_path) >= 128:
            raise ValueError(f"Directory path too long ({len(raw_path)} >= 128): {dir_path!r}")
        req = _FS_LIST_REQ_STRUCT.pack(raw_path, start_index & 0xFFFFFFFF, attr_mask & 0xFFFFFFFF, 0, 0)
        raw = self.execute(FXP2_CMD_FS_LIST, req)
        if len(raw) < _FS_LIST_RESP_HDR_STRUCT.size:
            raise PtpError(f"FXP2 FS_LIST short response: {len(raw)} B")
        total_seen, returned, has_more, fs_rc, echoed_start, _res = _FS_LIST_RESP_HDR_STRUCT.unpack_from(raw, 0)
        if fs_rc != 0 and (fs_rc & 0xFFFFFFFF) != 0x80000030:
            raise PtpError(f"FXP2 FS_LIST fw_fs_enum_dir({dir_path!r}) failed: fs_rc={fs_rc:#x}")
        off = _FS_LIST_RESP_HDR_STRUCT.size
        entries: list[SdDirEntry] = []
        for _ in range(returned):
            if off + _FS_DIR_ENTRY_STRUCT.size > len(raw):
                break
            sz, attr, flags, sname_b, name_b = _FS_DIR_ENTRY_STRUCT.unpack_from(raw, off)
            off += _FS_DIR_ENTRY_STRUCT.size
            entries.append(
                SdDirEntry(
                    name=name_b.split(b"\x00", 1)[0].decode("ascii", "replace"),
                    short_name=sname_b.split(b"\x00", 1)[0].decode("ascii", "replace"),
                    size=sz,
                    attr=attr,
                    has_lfn=bool(flags & 1),
                )
            )
        return SdDirPage(
            total_seen=total_seen,
            returned=returned,
            has_more=bool(has_more),
            fs_rc=fs_rc,
            start_index=echoed_start,
            entries=tuple(entries),
        )

    def fs_list(
        self,
        dir_path: str,
        *,
        attr_mask: int = 0,
        max_entries: int = 2000,
    ) -> tuple[SdDirEntry, ...]:
        """Enumerate all entries in a camera SD directory via paginated FXP2_CMD_FS_LIST."""
        out: list[SdDirEntry] = []
        cursor = 0
        while len(out) < max_entries:
            page = self.fs_list_page(dir_path, start_index=cursor, attr_mask=attr_mask)
            out.extend(page.entries)
            if not page.has_more or page.returned == 0:
                break
            cursor += page.returned
        return tuple(out[:max_entries])

    def fs_open(
        self,
        path: str,
        *,
        mode: int = FXP2_FS_OPEN_MODE_RDONLY,
        mkdirs: bool = False,
        prefetch: bool = False,
    ) -> tuple[int, int, int]:
        """Open a camera SD file for high-speed bulk streaming. Returns `(fd, max_chunk, file_size)`."""
        raw_path = path.encode("ascii")
        if len(raw_path) >= 128:
            raise ValueError(f"Path too long ({len(raw_path)} >= 128): {path!r}")
        flags = (FXP2_FS_OPEN_FLAG_MKDIRS if mkdirs else 0) | (FXP2_FS_OPEN_FLAG_PREFETCH if prefetch else 0)
        req = _FS_OPEN_REQ_STRUCT.pack(raw_path, mode & 0xFFFFFFFF, flags, 0, 0)
        raw = self.execute(FXP2_CMD_FS_OPEN, req, poll_timeout=15.0)
        fd, max_chunk, fsz = _FS_OPEN_RESP_STRUCT.unpack(raw)
        return (fd, max_chunk, fsz)

    def fs_write_chunk(self, data: bytes, expected_off: int, *, poll_timeout: float = 15.0) -> tuple[int, int, int]:
        """Write up to `max_chunk` (256 KiB) bytes to the open SD stream. Returns `(written, crc32, new_off)`."""
        req = _FS_WRITE_REQ_STRUCT.pack(len(data), 0, expected_off) + data
        raw = self.execute(FXP2_CMD_FS_WRITE, req, poll_timeout=poll_timeout)
        return _FS_WRITE_RESP_STRUCT.unpack(raw)

    def fs_write_chunk_async(self, data: bytes, expected_off: int, *, timeout: float = 15.0) -> None:
        """Enqueue up to 256 KiB into camera 2x256 KiB ping-pong write pipeline (1 PTP tx, no FETCH)."""
        self._ensure_hello()
        rid = self._next_req_id
        self._next_req_id += 1
        body = _FS_WRITE_REQ_STRUCT.pack(len(data), 0, expected_off) + data
        pkt = _REQ_HDR_STRUCT.pack(
            FXP2_MAGIC,
            rid,
            self.session_id,
            self.generation,
            FXP2_CMD_FS_WRITE,
            FXP2_FS_WRITE_FLAG_ASYNC,
            len(body),
        ) + body
        deadline = time.monotonic() + timeout
        while True:
            sub = self.transport.transaction(FXP2_OP_SUBMIT, data=pkt)
            if sub.code == RC_OK:
                return
            if sub.code == RC_DEVICE_BUSY:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"FXP2 async FS_WRITE(off={expected_off}) timed out waiting for free slot")
                time.sleep(0.001)
                continue
            raise PtpError(f"FXP2 async FS_WRITE(off={expected_off}) failed: {sub.code:#06x}", code=sub.code)

    def fs_read_chunk(self, max_len: int, *, poll_timeout: float = 15.0) -> tuple[bytes, int, int]:
        """Read up to `max_len` (<= 256 KiB) bytes from the open SD stream. Returns `(data, crc32, new_off)`."""
        req = _FS_READ_REQ_STRUCT.pack(max_len, 0, 0)
        raw = self.execute(FXP2_CMD_FS_READ, req, poll_timeout=poll_timeout)
        if len(raw) < _FS_READ_RESP_STRUCT.size:
            raise PtpError(f"FXP2 FS_READ short response: {len(raw)} B")
        got, crc32, new_off = _FS_READ_RESP_STRUCT.unpack_from(raw, 0)
        payload = raw[_FS_READ_RESP_STRUCT.size : _FS_READ_RESP_STRUCT.size + got]
        if len(payload) != got:
            raise PtpError(f"FXP2 FS_READ truncated payload: got {len(payload)} != {got}")
        return (payload, crc32, new_off)

    def fs_close(self) -> tuple[int, int, int]:
        """Close the active SD stream. Returns `(close_rc, crc32, total_bytes)`."""
        raw = self.execute(FXP2_CMD_FS_CLOSE, poll_timeout=15.0)
        return _FS_CLOSE_RESP_STRUCT.unpack(raw)

    def fs_crc32(self, path: str, *, poll_timeout: float = 120.0) -> tuple[int, int, int]:
        """Compute full in-camera SD readback IEEE CRC32 without USB transfer. Returns `(file_size, crc32, fs_rc)`."""
        raw_path = path.encode("ascii")
        if len(raw_path) >= 128:
            raise ValueError(f"Path too long ({len(raw_path)} >= 128): {path!r}")
        req = _FS_CRC32_REQ_STRUCT.pack(raw_path)
        raw = self.execute(FXP2_CMD_FS_CRC32, req, poll_timeout=poll_timeout)
        return _FS_CRC32_RESP_STRUCT.unpack(raw)

    def bp_set(
        self,
        addr: int,
        *,
        slot: int = 0,
        once: bool = False,
        count_only: bool = False,
        skip_hits: int = 0,
    ) -> tuple[int, int, int]:
        """Arm a 3-core non-halting hardware execution breakpoint (slot 0..5, any ROM/DRAM 4B-aligned VA)."""
        if not (0 <= slot < 6):
            raise ValueError(f"Breakpoint slot out of range (0..5): {slot}")
        if addr == 0 or (addr & 3) != 0:
            raise ValueError(f"Breakpoint VA must be non-zero 4-byte aligned: {addr:#x}")
        if skip_hits < 0 or skip_hits > FXP2_DBG_SKIP_MASK:
            raise ValueError(f"Breakpoint skip_hits out of range (0..{FXP2_DBG_SKIP_MASK}): {skip_hits}")
        flags = (
            (FXP2_DBG_FLAG_ONCE if once else 0)
            | (FXP2_DBG_FLAG_COUNT_ONLY if count_only else 0)
            | ((skip_hits & FXP2_DBG_SKIP_MASK) << FXP2_DBG_SKIP_SHIFT)
        )
        raw = self.execute(FXP2_CMD_BP_SET, _BP_SET_REQ_STRUCT.pack(addr, slot, flags))
        active_mask, hit_seq, synced_mask, _hc, _st, _res = _WP_READ_HDR_STRUCT.unpack(raw)
        return (active_mask, hit_seq, synced_mask)

    def bp_clear(self, slot: int = 0xFFFFFFFF, *, reset_hits: bool = False) -> tuple[int, int, int]:
        """Clear hardware breakpoint slot (0..5 or 0xFFFFFFFF for all 6)."""
        raw = self.execute(FXP2_CMD_BP_CLEAR, _BP_CLEAR_REQ_STRUCT.pack(slot & 0xFFFFFFFF, 1 if reset_hits else 0))
        active_mask, hit_seq, synced_mask, _hc, _st, _res = _WP_READ_HDR_STRUCT.unpack(raw)
        return (active_mask, hit_seq, synced_mask)

    def dbg_snap(self) -> DebugSnapState:
        """Read hardware breakpoint slots (0..5) and latest full-GPR (x0..x30/sp/pc/spsr) hit snapshot."""
        raw = self.execute(FXP2_CMD_DBG_SNAP)
        need = _DBG_SNAP_HDR_STRUCT.size + 6 * _BP_SLOT_STRUCT.size + _DBG_SNAP_STRUCT.size
        if len(raw) < need:
            raise PtpError(f"FXP2 DBG_SNAP short response: {len(raw)} < {need}")
        active_mask, hit_seq, synced_mask, step_total = _DBG_SNAP_HDR_STRUCT.unpack_from(raw, 0)
        off = _DBG_SNAP_HDR_STRUCT.size
        bp_slots: list[BreakpointSlot] = []
        for i in range(6):
            addr, bcr, en = _BP_SLOT_STRUCT.unpack_from(raw, off + i * _BP_SLOT_STRUCT.size)
            bp_slots.append(BreakpointSlot(i, addr, bcr, bool(en)))
        off += 6 * _BP_SLOT_STRUCT.size
        vals = _DBG_SNAP_STRUCT.unpack_from(raw, off)
        seq = vals[0]
        snap: DebugHitSnapshot | None = None
        if seq != 0:
            snap = DebugHitSnapshot(
                seq=seq,
                cpu_id=vals[1],
                cntpct_el0=vals[2],
                elr_el1=vals[3],
                far_el1=vals[4],
                esr_el1=vals[5],
                spsr_el1=vals[6],
                sp=vals[7],
                tpidr_el1=vals[8],
                regs=tuple(vals[9:40]),
            )
        return DebugSnapState(
            active_mask=active_mask,
            hit_seq=hit_seq,
            synced_cpu_mask=synced_mask,
            step_total=step_total,
            bp_slots=tuple(bp_slots),
            snap=snap,
        )
