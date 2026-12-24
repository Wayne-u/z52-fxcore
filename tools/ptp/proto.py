"""FXP2 wire protocol constants, binary struct layouts, and response dataclasses."""
from __future__ import annotations

import struct
from dataclasses import dataclass

# Wire protocol constants matching features/debug/ptp_debug/z52_ptp_proto.h
FXP2_MAGIC = 0x32505846  # "FXP2"
FXP2_PROTO_VERSION = 1

FXP2_OP_HELLO = 0x95E0
FXP2_OP_SUBMIT = 0x95E1
FXP2_OP_FETCH = 0x95E2
FXP2_OP_CONTROL = 0x95E3

FXP2_CTRL_UNLOCK_WRITE = 1
FXP2_CTRL_LOCK_WRITE = 2
FXP2_CTRL_CANCEL = 3
FXP2_UNLOCK_MAGIC = 0x57524954  # "WRIT"

FXP2_CMD_IDENTITY = 0x0001
FXP2_CMD_STATUS = 0x0002
FXP2_CMD_SYSREGS = 0x0003
FXP2_CMD_TRANSLATE = 0x0004
FXP2_CMD_MEM_READ = 0x0005
FXP2_CMD_MEM_WRITE = 0x0006
FXP2_CMD_NATIVE_CALL = 0x0007
FXP2_CMD_CRASH_DUMP = 0x0008
FXP2_CMD_LOG_READ = 0x0009
FXP2_CMD_WP_SET = 0x000A
FXP2_CMD_WP_CLEAR = 0x000B
FXP2_CMD_WP_READ = 0x000C
FXP2_CMD_FS_LIST = 0x000D
FXP2_CMD_FS_OPEN = 0x000E
FXP2_CMD_FS_WRITE = 0x000F
FXP2_CMD_TRACE_CTRL = 0x0010
FXP2_CMD_TRACE_READ = 0x0011
FXP2_CMD_SAMPLE_ARM = 0x0012
FXP2_CMD_SAMPLE_READ = 0x0013
FXP2_CMD_PROBE_ATTACH = 0x0014
FXP2_CMD_PROBE_DETACH = 0x0015
FXP2_CMD_PROBE_LIST = 0x0016
FXP2_CMD_FS_READ = 0x0018
FXP2_CMD_FS_CLOSE = 0x0019
FXP2_CMD_FS_CRC32 = 0x001A
FXP2_CMD_BP_SET = 0x001B
FXP2_CMD_BP_CLEAR = 0x001C
FXP2_CMD_DBG_SNAP = 0x001D

FXP2_CAP_WATCHPOINT = 1 << 12
FXP2_CAP_FS_LIST = 1 << 13
FXP2_CAP_FS_STREAM = 1 << 14
FXP2_CAP_HW_BREAKPOINT = 1 << 15
FXP2_CAP_FS_PIPELINE = 1 << 16

FXP2_FS_OPEN_MODE_RDONLY = 0
FXP2_FS_OPEN_MODE_REPLACE = 1
FXP2_FS_OPEN_FLAG_MKDIRS = 1 << 0
FXP2_FS_OPEN_FLAG_PREFETCH = 1 << 1
FXP2_FS_WRITE_FLAG_ASYNC = 1 << 0

OBS_TRACE_OP_STATUS = 0
OBS_TRACE_OP_START = 1
OBS_TRACE_OP_STOP = 2
OBS_TRACE_OP_RESET = 3

OBS_SAMPLE_OP_STATUS = 0
OBS_SAMPLE_OP_ARM = 1
OBS_SAMPLE_OP_CANCEL = 2

OBS_FS_IDLE = 0
OBS_FS_ARMED = 1
OBS_FS_CAPTURING = 2
OBS_FS_READY = 3

OBS_PROBE_FLAG_NO_AUTO_DETACH = 1 << 0
OBS_PROBE_FLAG_COUNT_ONLY = 1 << 1
OBS_PROBE_FLAG_FILTER_X0_EQ = 1 << 2
OBS_PROBE_FLAG_FILTER_X0_NE = 1 << 3
OBS_PROBE_SKIP_SHIFT = 8
OBS_PROBE_SKIP_MASK = 0x00FFFFFF
OBS_SLOT_HOTPROBE_FLAG = 0x8000

FXP2_DBG_FLAG_ONCE = 1 << 0
FXP2_DBG_FLAG_COUNT_ONLY = 1 << 1
FXP2_DBG_SKIP_SHIFT = 8
FXP2_DBG_SKIP_MASK = 0x00FFFFFF

FXP2_ST_OK = 0
FXP2_ST_NAMES: dict[int, str] = {
    0: "OK",
    1: "ERR_BAD_CMD",
    2: "ERR_BAD_ARG",
    3: "ERR_READ_ONLY",
    4: "ERR_FAULT",
    5: "ERR_ALIGN",
    6: "ERR_WIDTH",
    7: "ERR_FLASH_FORBIDDEN",
    8: "ERR_DEVICE_FORBID",
    9: "ERR_OVERFLOW",
}

FXP2_MEM_FLAG_ALLOW_DEV8 = 1 << 0
FXP2_MEM_FLAG_ALLOW_DEV_WRITE = 1 << 1
FXP2_MEM_FLAG_DC_CLEAN = 1 << 2
FXP2_MEM_FLAG_BYPASS_TRANSLATE = 1 << 3
FXP2_CRASH_DUMP_FLAG_CLEAR = 1 << 0

FXP2_MAX_MEM_READ = 4000
FXP2_MAX_MEM_WRITE = 1984

_HELLO_STRUCT = struct.Struct("<10I")
_REQ_HDR_STRUCT = struct.Struct("<IIIIHHI")
_RESP_HDR_STRUCT = struct.Struct("<6I")
_IDENTITY_STRUCT = struct.Struct("<8IQQ16s")
_STATUS_STRUCT = struct.Struct("<16I")
_SYSREGS_STRUCT = struct.Struct("<12Q")
_TRANSLATE_REQ_STRUCT = struct.Struct("<QII")
_TRANSLATE_RESP_STRUCT = struct.Struct("<QQQ4I")
_MEM_REQ_STRUCT = struct.Struct("<Q4I")
_CALL_REQ_STRUCT = struct.Struct("<9Q")
_CALL_RESP_STRUCT = struct.Struct("<Q")
_CRASH_REQ_STRUCT = struct.Struct("<II")
_CRASH_HDR_STRUCT = struct.Struct("<8I10Q31Q512s")
_LOG_REQ_STRUCT = struct.Struct("<QII")
_LOG_RESP_HDR_STRUCT = struct.Struct("<QQQII")

_OBS_EVENT_STRUCT = struct.Struct("<IHBB7Q")
_OBS_TRACE_CTRL_REQ_STRUCT = struct.Struct("<IIQQ")
_OBS_TRACE_CTRL_RESP_STRUCT = struct.Struct("<6IQQII")
_OBS_TRACE_READ_REQ_STRUCT = struct.Struct("<II")
_OBS_TRACE_READ_RESP_STRUCT = struct.Struct("<8I")
_OBS_SAMPLE_ARM_REQ_STRUCT = struct.Struct("<6I")
_OBS_FRAME_HDR_STRUCT = struct.Struct("<4IQ6Ii7I4Q4I")
_OBS_SAMPLE_READ_REQ_STRUCT = struct.Struct("<II")
_OBS_SAMPLE_READ_RESP_STRUCT = struct.Struct("<6I")
_OBS_PROBE_ATTACH_REQ_STRUCT = struct.Struct("<QII")
_OBS_PROBE_ATTACH_RESP_STRUCT = struct.Struct("<II4QII")
_OBS_PROBE_DETACH_REQ_STRUCT = struct.Struct("<II")
_OBS_PROBE_DETACH_RESP_STRUCT = struct.Struct("<II")
_OBS_PROBE_LIST_HDR_STRUCT = struct.Struct("<4I")
_OBS_PROBE_SLOT_STRUCT = struct.Struct("<4Q6IQ")
_WP_SET_REQ_STRUCT = struct.Struct("<Q4I")
_WP_CLEAR_REQ_STRUCT = struct.Struct("<II")
_WP_READ_HDR_STRUCT = struct.Struct("<6I")
_WP_SLOT_STRUCT = struct.Struct("<QQ4I")
_WP_HIT_STRUCT = struct.Struct("<II7Q")
_FS_LIST_REQ_STRUCT = struct.Struct("<128sIIII")
_FS_LIST_RESP_HDR_STRUCT = struct.Struct("<IIIiII")
_FS_DIR_ENTRY_STRUCT = struct.Struct("<QII16s48s")
_FS_OPEN_REQ_STRUCT = struct.Struct("<128sIIII")
_FS_OPEN_RESP_STRUCT = struct.Struct("<iIQ")
_FS_WRITE_REQ_STRUCT = struct.Struct("<IIQ")
_FS_WRITE_RESP_STRUCT = struct.Struct("<IIQ")
_FS_READ_REQ_STRUCT = struct.Struct("<IIQ")
_FS_READ_RESP_STRUCT = struct.Struct("<IIQ")
_FS_CLOSE_RESP_STRUCT = struct.Struct("<iIQ")
_FS_CRC32_REQ_STRUCT = struct.Struct("<128s")
_FS_CRC32_RESP_STRUCT = struct.Struct("<QIi")
_BP_SET_REQ_STRUCT = struct.Struct("<QII")
_BP_CLEAR_REQ_STRUCT = struct.Struct("<II")
_DBG_SNAP_HDR_STRUCT = struct.Struct("<4I")
_BP_SLOT_STRUCT = struct.Struct("<QII")
_DBG_SNAP_STRUCT = struct.Struct("<2I7Q31QQ")

assert _WP_SLOT_STRUCT.size == 32
assert _WP_HIT_STRUCT.size == 64
assert _BP_SET_REQ_STRUCT.size == 16
assert _BP_CLEAR_REQ_STRUCT.size == 8
assert _DBG_SNAP_HDR_STRUCT.size == 16
assert _BP_SLOT_STRUCT.size == 16
assert _DBG_SNAP_STRUCT.size == 320
assert _FS_LIST_REQ_STRUCT.size == 144
assert _FS_LIST_RESP_HDR_STRUCT.size == 24
assert _FS_DIR_ENTRY_STRUCT.size == 80
assert _FS_OPEN_REQ_STRUCT.size == 144
assert _FS_OPEN_RESP_STRUCT.size == 16
assert _FS_WRITE_REQ_STRUCT.size == 16
assert _FS_READ_REQ_STRUCT.size == 16
assert _FS_CRC32_RESP_STRUCT.size == 16

assert _OBS_EVENT_STRUCT.size == 64
assert _OBS_FRAME_HDR_STRUCT.size == 128
assert _OBS_PROBE_SLOT_STRUCT.size == 64


class Fxp2Error(RuntimeError):
    """Raised when an FXP2 monitor command returns a non-zero status code."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"{FXP2_ST_NAMES.get(status, f'STATUS_{status}')}: {message}")
        self.status = status


@dataclass(frozen=True)
class Fxp2Hello:
    proto_ver: int
    flags: int
    session_id: int
    generation: int
    max_req_bytes: int
    max_resp_bytes: int
    loader_id: int
    task_ticks: int
    caps: int

    @property
    def write_unlocked(self) -> bool:
        return bool(self.flags & 1)

    @property
    def task_running(self) -> bool:
        return bool(self.flags & 2)

    @property
    def gate_active(self) -> bool:
        return bool(self.flags & 4)


@dataclass(frozen=True)
class Fxp2Identity:
    abi_version: int
    loader_id: int
    profile: int
    feature_mask: int
    task_id: int
    task_ticks: int
    max_tskid: int
    tcb_table_va: int
    state_ram_va: int
    target: str


@dataclass(frozen=True)
class Fxp2Status:
    session_id: int
    generation: int
    write_unlocked: bool
    dbg_gate_active: bool
    task_ticks: int
    req_state: int
    hello_cnt: int
    submit_cnt: int
    fetch_cnt: int
    ctrl_cnt: int
    exec_cnt: int
    err_cnt: int
    gate_reject_cnt: int
    shoot_mode: int
    disp_va_state: int
    loader_loaded: bool


@dataclass(frozen=True)
class Fxp2Sysregs:
    current_el: int
    sctlr_el1: int
    tcr_el1: int
    ttbr0_el1: int
    ttbr1_el1: int
    mair_el1: int
    vbar_el1: int
    midr_el1: int
    mpidr_el1: int
    tpidr_el1: int
    id_aa64dfr0_el1: int
    oslsr_el1: int


@dataclass(frozen=True)
class Fxp2Translate:
    va: int
    par_el1: int
    pa: int
    fault: bool
    attr: int
    is_device: bool
    is_flash: bool


@dataclass(frozen=True)
class Fxp2CrashDump:
    magic: int
    version: int
    vbar_installed_mask: int
    crash_valid: bool
    crash_count: int
    crash_cpu: int
    stack_valid: int
    probe_fault_total: int
    vbar_active_va: int
    last_fault_esr: int
    last_fault_far: int
    last_fault_elr: int
    esr_el1: int
    far_el1: int
    elr_el1: int
    spsr_el1: int
    sp: int
    tpidr_el1: int
    regs: tuple[int, ...]
    stack_dump: bytes


@dataclass(frozen=True)
class Fxp2LogChunk:
    next_seq: int
    total_written: int
    dropped_bytes: int
    entry_count: int
    text: str
    raw: bytes


@dataclass(frozen=True)
class RtosTaskInfo:
    tid: int
    name: str
    tstat: int
    prio: int
    core: int
    entry: int
    wait_queue: int
    tcb_va: int
    tinib_va: int
    stack_va: int
    stack_size: int
    saved_sp: int = 0
    saved_pc: int = 0


@dataclass(frozen=True)
class RtosStackInfo:
    task: RtosTaskInfo
    saved_sp: int
    saved_pc: int
    used_bytes: int
    high_water_bytes: int
    backtrace: tuple[int, ...]


@dataclass(frozen=True)
class ObserverEvent:
    seq: int
    slot_id: int
    stage: int
    cpu_id: int
    cntpct_el0: int
    tpidr_el1: int
    sp_approx: int
    arg0: int
    arg1: int
    arg2: int
    arg3: int

    @property
    def is_hotprobe(self) -> bool:
        return bool(self.slot_id & OBS_SLOT_HOTPROBE_FLAG)

    @property
    def probe_id(self) -> int | None:
        return (self.slot_id & 0x7FFF) if self.is_hotprobe else None

    def to_dict(self) -> dict[str, object]:
        return {
            "seq": self.seq,
            "slot_id": self.slot_id,
            "is_hotprobe": self.is_hotprobe,
            "probe_id": self.probe_id,
            "stage": self.stage,
            "cpu_id": self.cpu_id,
            "cntpct_el0": self.cntpct_el0,
            "tpidr_el1": f"{self.tpidr_el1:#018x}",
            "sp_approx": f"{self.sp_approx:#018x}",
            "arg0": f"{self.arg0:#018x}",
            "arg1": f"{self.arg1:#018x}",
            "arg2": f"{self.arg2:#018x}",
            "arg3": f"{self.arg3:#018x}",
        }


@dataclass(frozen=True)
class TraceStatus:
    accepting: int
    callbacks: int
    write_seq: int
    dropped_events: int
    capacity: int
    cntfrq_el0: int
    slot_mask_lo: int
    slot_mask_hi: int
    probe_mask: int
    quiesce_timeouts: int

    @property
    def running(self) -> bool:
        return bool(self.accepting & 1)


@dataclass(frozen=True)
class TraceChunk:
    next_seq: int
    write_seq: int
    oldest_seq: int
    dropped_events: int
    count: int
    payload_crc32: int
    accepting: int
    cntfrq_el0: int
    events: tuple[ObserverEvent, ...]
    raw_bytes: bytes
    sha256: str


@dataclass(frozen=True)
class FrameSampleHeader:
    magic: int
    state: int
    frame_seq: int
    disp_state: int
    cntpct_el0: int
    fmt: int
    buf_w: int
    buf_h: int
    ystride: int
    uvstride: int
    crop_x0: int
    crop_y0: int
    crop_w: int
    crop_h: int
    roi_x: int
    roi_y: int
    roi_w: int
    roi_h: int
    include_uv: bool
    raw_y_va: int
    raw_uv_va: int
    y_pa: int
    uv_pa: int
    y_bytes: int
    uv_bytes: int
    total_bytes: int
    crc32: int

    def to_dict(self) -> dict[str, object]:
        return {
            "magic": f"{self.magic:#010x}",
            "state": self.state,
            "frame_seq": self.frame_seq,
            "disp_state": self.disp_state,
            "cntpct_el0": self.cntpct_el0,
            "fmt": self.fmt,
            "buf_w": self.buf_w,
            "buf_h": self.buf_h,
            "ystride": self.ystride,
            "uvstride": self.uvstride,
            "crop": [self.crop_x0, self.crop_y0, self.crop_w, self.crop_h],
            "roi": [self.roi_x, self.roi_y, self.roi_w, self.roi_h],
            "include_uv": self.include_uv,
            "raw_y_va": f"{self.raw_y_va:#018x}",
            "raw_uv_va": f"{self.raw_uv_va:#018x}",
            "y_pa": f"{self.y_pa:#012x}",
            "uv_pa": f"{self.uv_pa:#012x}",
            "y_bytes": self.y_bytes,
            "uv_bytes": self.uv_bytes,
            "total_bytes": self.total_bytes,
            "crc32": f"{self.crc32:#010x}",
        }


@dataclass(frozen=True)
class FrameSampleData:
    header: FrameSampleHeader
    data: bytes
    crc32_ok: bool
    sha256: str


@dataclass(frozen=True)
class HotProbeAttachResult:
    probe_id: int
    is_link: bool
    callsite_va: int
    phys_pa: int
    tramp_va: int
    orig_target: int
    orig_insn: int
    patched_insn: int


@dataclass(frozen=True)
class HotProbeSlot:
    probe_id: int
    callsite_va: int
    rw_va: int
    phys_pa: int
    orig_target: int
    orig_insn: int
    patched_insn: int
    active: bool
    is_link: bool
    auto_detach: bool
    in_flight: int
    hit_count: int


@dataclass(frozen=True)
class HotProbeList:
    slot_count: int
    active_count: int
    attach_total: int
    detach_total: int
    slots: tuple[HotProbeSlot, ...]


@dataclass(frozen=True)
class WatchpointSlot:
    slot: int
    addr: int
    wvr: int
    wcr: int
    width: int
    mode: int
    enabled: bool


@dataclass(frozen=True)
class WatchpointHit:
    seq: int
    cpu_id: int
    cntpct_el0: int
    elr_el1: int
    far_el1: int
    esr_el1: int
    tpidr_el1: int
    lr: int
    x0: int

    @property
    def is_write(self) -> bool:
        return bool((self.esr_el1 >> 6) & 1)


@dataclass(frozen=True)
class WatchpointState:
    active_mask: int
    hit_seq: int
    synced_cpu_mask: int
    step_total: int
    slots: tuple[WatchpointSlot, ...]
    hits: tuple[WatchpointHit, ...]


@dataclass(frozen=True)
class BreakpointSlot:
    slot: int
    addr: int
    bcr: int
    enabled: bool


@dataclass(frozen=True)
class DebugHitSnapshot:
    seq: int
    cpu_id: int
    cntpct_el0: int
    elr_el1: int
    far_el1: int
    esr_el1: int
    spsr_el1: int
    sp: int
    tpidr_el1: int
    regs: tuple[int, ...]

    @property
    def ec(self) -> int:
        return (self.esr_el1 >> 26) & 0x3F

    @property
    def is_breakpoint(self) -> bool:
        return self.ec == 0x31

    @property
    def is_write(self) -> bool:
        return bool((self.esr_el1 >> 6) & 1)


@dataclass(frozen=True)
class DebugSnapState:
    active_mask: int
    hit_seq: int
    synced_cpu_mask: int
    step_total: int
    bp_slots: tuple[BreakpointSlot, ...]
    snap: DebugHitSnapshot | None


@dataclass(frozen=True)
class SdDirEntry:
    name: str
    short_name: str
    size: int
    attr: int
    has_lfn: bool

    @property
    def is_dir(self) -> bool:
        return bool(self.attr & 0x10)

    @property
    def is_hidden(self) -> bool:
        return bool(self.attr & 0x02)

    @property
    def is_readonly(self) -> bool:
        return bool(self.attr & 0x01)


@dataclass(frozen=True)
class SdDirPage:
    total_seen: int
    returned: int
    has_more: bool
    fs_rc: int
    start_index: int
    entries: tuple[SdDirEntry, ...]


