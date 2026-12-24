"""Target-parameterized SOLID-OS / TOPPERS-FMP RTOS task & stack inspection over FXP2."""
from __future__ import annotations

import struct
from collections.abc import Sequence
from typing import TYPE_CHECKING, Protocol

from z52patch.target import TargetProfile, Z52_C120_PROFILE

from .proto import FXP2_MAX_MEM_READ, Fxp2Error, RtosStackInfo, RtosTaskInfo
from .transport import PtpError

if TYPE_CHECKING:
    from .analysis import SymbolTable


class _MemReader(Protocol):
    def mem_read(self, va: int, length: int, *, width: int = 4, flags: int = 0) -> bytes: ...


def read_batch(
    client: _MemReader,
    ranges: Sequence[tuple[int, int]],
    *,
    width: int = 8,
    max_gap: int = 256,
) -> dict[int, bytes]:
    """Coalesce nearby `(va, size)` reads into <=4000B bulk MEM_READs to minimize USB round-trips."""
    if not ranges:
        return {}
    uniq: dict[int, int] = {}
    for va, sz in ranges:
        if va in uniq:
            if sz > uniq[va]:
                uniq[va] = sz
        else:
            uniq[va] = sz
    items = sorted(uniq.items())
    chunk_cap = (FXP2_MAX_MEM_READ // width) * width
    mask = ~(width - 1)

    groups: list[tuple[int, int, list[tuple[int, int]]]] = []
    g_start = 0
    g_end = 0
    g_items: list[tuple[int, int]] = []
    for va, sz in items:
        a_start = va & mask
        a_end = (va + sz + width - 1) & mask
        if not g_items:
            g_start, g_end, g_items = a_start, a_end, [(va, sz)]
        elif a_start <= g_end + max_gap and (max(g_end, a_end) - g_start) <= chunk_cap:
            g_end = max(g_end, a_end)
            g_items.append((va, sz))
        else:
            groups.append((g_start, g_end, g_items))
            g_start, g_end, g_items = a_start, a_end, [(va, sz)]
    if g_items:
        groups.append((g_start, g_end, g_items))

    out: dict[int, bytes] = {}
    for g_start, g_end, g_items in groups:
        try:
            blob = client.mem_read(g_start, g_end - g_start, width=width)
            for va, sz in g_items:
                off = va - g_start
                out[va] = blob[off : off + sz]
        except (Fxp2Error, PtpError):
            # Fallback per-item if a merged gap crossed an unmapped page
            for va, sz in g_items:
                try:
                    out[va] = client.mem_read(va, sz, width=width)
                except (Fxp2Error, PtpError):
                    pass
    return out


def _rtos_bounds(target: TargetProfile) -> tuple[int, int, int, int, int, int]:
    max_tskid_va = int(target.require_data("RTOS_MAX_TSKID_VA"))
    tcb_table_va = int(target.require_data("RTOS_TCB_PTR_TABLE_VA"))
    dram_base = int(target.require_data("DRAM_BASE"))
    dram_limit = int(target.require_data("DRAM_LIMIT"))
    rom_base = int(target.require_data("ROM_TEXT_BASE"))
    rom_limit = int(target.require_data("ROM_TEXT_LIMIT"))
    return max_tskid_va, tcb_table_va, dram_base, dram_limit, rom_base, rom_limit


def _parse_exinf_obj(
    tid: int,
    obj: bytes | None,
    *,
    entry: int,
    prio: int,
    stk_sz: int,
) -> tuple[str, int, int, int, int]:
    name = ""
    core = 0
    if obj and len(obj) >= 0x30:
        obj_tid, obj_entry, obj_prio, obj_stk, obj_core = struct.unpack_from("<QQIII", obj, 0)
        if obj_tid == tid or obj_tid == tid + 1:
            raw_name = obj[0x1D:].split(b"\x00", 1)[0]
            if raw_name and all(32 <= b < 127 for b in raw_name):
                name = raw_name.decode("ascii")
                entry = obj_entry
                prio = obj_prio
                core = obj_core
                if stk_sz == 0:
                    stk_sz = obj_stk
    return name, entry, prio, core, stk_sz


def read_rtos_tasks(
    client: _MemReader,
    *,
    target: TargetProfile | None = None,
    max_scan: int | None = None,
    limit: int | None = None,
) -> list[RtosTaskInfo]:
    """Enumerate live SOLID-OS / TOPPERS-FMP tasks via target RTOS TCB pointer table."""
    tgt = target or Z52_C120_PROFILE
    max_tskid_va, tcb_table_va, dram_base, dram_limit, _, _ = _rtos_bounds(tgt)

    max_tskid = struct.unpack("<I", client.mem_read(max_tskid_va, 4, width=4))[0]
    count = min(max_tskid, max_scan) if max_scan is not None else min(max_tskid, 513)
    if count <= 0:
        return []
    ptrs_raw = client.mem_read(tcb_table_va, count * 8, width=8)
    tcb_ptrs = struct.unpack(f"<{count}Q", ptrs_raw)

    valid_tcbs: list[tuple[int, int]] = []
    for idx, tcb_va in enumerate(tcb_ptrs):
        if dram_base <= tcb_va < dram_limit:
            valid_tcbs.append((idx + 1, tcb_va))
            if limit is not None and limit > 0 and len(valid_tcbs) >= limit:
                break
    if not valid_tcbs:
        return []

    # Pass 1: batch-read all TCB headers + saved context (0x50 B each: sp@+0x38, pc@+0x40)
    tcb_map = read_batch(client, [(tcb_va, 0x50) for _, tcb_va in valid_tcbs], width=8)
    stage1: list[tuple[int, int, int, int, int, int, int]] = []
    tinib_reqs: list[tuple[int, int]] = []
    for tid, tcb_va in valid_tcbs:
        tcb = tcb_map.get(tcb_va)
        if not tcb or len(tcb) < 0x50:
            continue
        wait_q, tinib_va, st_word = struct.unpack_from("<QQQ", tcb, 8)
        if not (dram_base <= tinib_va < dram_limit):
            continue
        saved_sp, saved_pc = struct.unpack_from("<QQ", tcb, 0x38)
        stage1.append((tid, tcb_va, wait_q, tinib_va, st_word & 0xFF, saved_sp, saved_pc))
        tinib_reqs.append((tinib_va, 0x30))

    # Pass 2: batch-read all TINIB structs (0x30 B each)
    tinib_map = read_batch(client, tinib_reqs, width=8)
    stage2: list[tuple[int, int, int, int, int, int, int, int, int, int, int, int]] = []
    exinf_reqs: list[tuple[int, int]] = []
    for tid, tcb_va, wait_q, tinib_va, tstat, saved_sp, saved_pc in stage1:
        tinib = tinib_map.get(tinib_va)
        if not tinib or len(tinib) < 0x30:
            continue
        exinf = struct.unpack_from("<Q", tinib, 0x08)[0]
        tinib_entry = struct.unpack_from("<Q", tinib, 0x10)[0]
        tinib_prio = struct.unpack_from("<I", tinib, 0x18)[0]
        tinib_stksz = struct.unpack_from("<Q", tinib, 0x20)[0]
        tinib_stk = struct.unpack_from("<Q", tinib, 0x28)[0]
        stage2.append(
            (tid, tcb_va, wait_q, tinib_va, tstat, exinf, tinib_entry, tinib_prio, tinib_stksz, tinib_stk, saved_sp, saved_pc)
        )
        if dram_base <= exinf < dram_limit:
            exinf_reqs.append((exinf, 0x30))

    # Pass 3: batch-read all exinf task descriptor objects (0x30 B each)
    exinf_map = read_batch(client, exinf_reqs, width=4)
    tasks: list[RtosTaskInfo] = []
    for tid, tcb_va, wait_q, tinib_va, tstat, exinf, tinib_entry, tinib_prio, tinib_stksz, tinib_stk, saved_sp, saved_pc in stage2:
        name, entry, prio, core, stk_sz = _parse_exinf_obj(
            tid,
            exinf_map.get(exinf),
            entry=tinib_entry,
            prio=tinib_prio,
            stk_sz=tinib_stksz,
        )
        tasks.append(
            RtosTaskInfo(
                tid=tid,
                name=name or f"task_{tid}",
                tstat=tstat,
                prio=prio,
                core=core,
                entry=entry,
                wait_queue=wait_q,
                tcb_va=tcb_va,
                tinib_va=tinib_va,
                stack_va=tinib_stk,
                stack_size=stk_sz,
                saved_sp=saved_sp,
                saved_pc=saved_pc,
            )
        )
    return tasks


def read_rtos_task_stack(
    client: _MemReader,
    tid: int,
    *,
    target: TargetProfile | None = None,
    max_frames: int = 16,
) -> RtosStackInfo:
    """Inspect a task's stack watermark and AArch64 FP/LR backtrace via direct TCB lookup."""
    if tid <= 0:
        raise ValueError(f"Invalid task ID: {tid}")
    tgt = target or Z52_C120_PROFILE
    max_tskid_va, tcb_table_va, dram_base, dram_limit, rom_base, rom_limit = _rtos_bounds(tgt)

    max_tskid = struct.unpack("<I", client.mem_read(max_tskid_va, 4, width=4))[0]
    if tid > max_tskid:
        raise ValueError(f"Task ID {tid} out of range (max_tskid={max_tskid})")
    tcb_va = struct.unpack("<Q", client.mem_read(tcb_table_va + (tid - 1) * 8, 8, width=8))[0]
    if not (dram_base <= tcb_va < dram_limit):
        raise ValueError(f"Task ID {tid} not found in TCB pointer table")
    tcb_ctx = client.mem_read(tcb_va, 0x50, width=8)
    wait_q, tinib_va, st_word = struct.unpack_from("<QQQ", tcb_ctx, 8)
    tstat = st_word & 0xFF
    if not (dram_base <= tinib_va < dram_limit):
        raise ValueError(f"Task ID {tid} has invalid TINIB pointer {tinib_va:#x}")
    tinib = client.mem_read(tinib_va, 0x30, width=8)
    exinf = struct.unpack_from("<Q", tinib, 0x08)[0]
    entry = struct.unpack_from("<Q", tinib, 0x10)[0]
    prio = struct.unpack_from("<I", tinib, 0x18)[0]
    stk_sz_raw = struct.unpack_from("<Q", tinib, 0x20)[0]
    stk_va = struct.unpack_from("<Q", tinib, 0x28)[0]

    exinf_obj: bytes | None = None
    if dram_base <= exinf < dram_limit:
        try:
            exinf_obj = client.mem_read(exinf, 0x30, width=4)
        except (Fxp2Error, PtpError):
            exinf_obj = None
    name, entry, prio, core, stk_sz_raw = _parse_exinf_obj(
        tid, exinf_obj, entry=entry, prio=prio, stk_sz=stk_sz_raw
    )
    match = RtosTaskInfo(
        tid=tid,
        name=name or f"task_{tid}",
        tstat=tstat,
        prio=prio,
        core=core,
        entry=entry,
        wait_queue=wait_q,
        tcb_va=tcb_va,
        tinib_va=tinib_va,
        stack_va=stk_va,
        stack_size=stk_sz_raw,
    )
    # TOPPERS/FMP TCB saved context: sp at +0x38, pc at +0x40 (fallback scan if 0)
    saved_sp = struct.unpack_from("<Q", tcb_ctx, 0x38)[0]
    saved_pc = struct.unpack_from("<Q", tcb_ctx, 0x40)[0]

    stk_sz = min(match.stack_size, 32768) if match.stack_size > 0 else 0
    used_bytes = 0
    high_water = 0
    backtrace: list[int] = []

    if dram_base <= stk_va < dram_limit and stk_sz >= 16:
        stk_top = stk_va + stk_sz
        if stk_va <= saved_sp <= stk_top:
            used_bytes = stk_top - saved_sp
        raw_stk = client.mem_read(stk_va, stk_sz, width=8)
        # High-water mark: first non-zero / non-0xA5 byte from stack bottom (low VA)
        first_used = stk_sz
        for i in range(0, stk_sz, 8):
            word = raw_stk[i : i + 8]
            if word not in (b"\x00" * 8, b"\xa5" * 8, b"\xcc" * 8):
                first_used = i
                break
        high_water = stk_sz - first_used

        # Walk AArch64 frame pointers if saved_sp is inside stack
        if stk_va <= saved_sp <= stk_top - 16:
            fp = 0
            off0 = saved_sp - stk_va
            for probe in range(off0, min(off0 + 160, stk_sz - 16), 8):
                cand_fp, cand_lr = struct.unpack_from("<QQ", raw_stk, probe)
                if (
                    stk_va <= cand_fp < stk_top
                    and (cand_fp & 7) == 0
                    and cand_fp > saved_sp
                    and rom_base <= cand_lr < rom_limit
                    and (cand_lr & 3) == 0
                ):
                    fp = cand_fp
                    backtrace.append(cand_lr)
                    break
            seen: set[int] = set()
            while fp and len(backtrace) < max_frames and fp not in seen:
                seen.add(fp)
                if not (stk_va <= fp <= stk_top - 16) or (fp & 7) != 0:
                    break
                next_fp, lr = struct.unpack_from("<QQ", raw_stk, fp - stk_va)
                if rom_base <= lr < rom_limit and (lr & 3) == 0:
                    backtrace.append(lr)
                if next_fp <= fp:
                    break
                fp = next_fp

    return RtosStackInfo(
        task=match,
        saved_sp=saved_sp,
        saved_pc=saved_pc,
        used_bytes=used_bytes,
        high_water_bytes=high_water,
        backtrace=tuple(backtrace),
    )


def format_task_stack_lines(info: RtosStackInfo, syms: SymbolTable) -> list[str]:
    """Format compact plain-text RTOS task stack summary + backtrace lines."""
    t = info.task
    lines = [
        f"Task {t.tid} ({t.name}): prio={t.prio} cpu={t.core} stat={t.tstat:#04x} "
        f"hwm={info.high_water_bytes}/{t.stack_size} B saved_pc={info.saved_pc:#010x}"
    ]
    for idx, pc in enumerate(info.backtrace):
        lines.append(f"  #{idx}: {pc:#010x}  {syms.format_va(pc)}")
    return lines
