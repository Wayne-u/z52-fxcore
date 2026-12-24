"""Offline analysis helpers: EventTrace call-tree reconstruction, symbols, hexdump, and AArch64 disasm."""
from __future__ import annotations

import bisect
import hashlib
import json
import shutil
import struct
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path

from z52patch.target import TargetProfile, Z52_C120_PROFILE

from .dwarf import DwarfResolver, SourceLocation, StructLayout, decode_struct_fields
from .proto import (
    DebugSnapState,
    Fxp2CrashDump,
    Fxp2Status,
    Fxp2Sysregs,
    HotProbeList,
    ObserverEvent,
    TraceStatus,
    WatchpointState,
    _OBS_EVENT_STRUCT,
)

ROOT = Path(__file__).resolve().parents[2]

def hexdump(va: int, data: bytes) -> str:
    lines: list[str] = []
    for off in range(0, len(data), 16):
        chunk = data[off : off + 16]
        hex_part = " ".join(f"{b:02x}" for b in chunk)
        ascii_part = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        lines.append(f"{va + off:010x}: {hex_part:<47s}  |{ascii_part}|")
    return "\n".join(lines)


class SymbolTable:
    """Bidirectional symbol table built from stock symbols.py + optional build manifests."""

    def __init__(
        self,
        manifest_paths: list[Path] | None = None,
        *,
        target: TargetProfile | None = None,
    ) -> None:
        self.name_to_va: dict[str, int] = {}
        self._sorted_vas: list[int] = []
        self._va_to_name: dict[int, str] = {}
        self.dwarf = DwarfResolver()

        tgt = target or Z52_C120_PROFILE
        for name, va in tgt.fw_funcs.items():
            if isinstance(va, int):
                self.name_to_va[name] = va
        for name, va in vars(tgt.fw_data).items():
            if isinstance(va, int):
                self.name_to_va[name] = va

        if manifest_paths is None or len(manifest_paths) > 0:
            default_manifests = [
                ROOT / "build" / "loader_debug" / "loader_manifest.json",
                ROOT / "build" / "sd_card_debug" / "patch_manifest.json",
            ]
            for p in default_manifests:
                if p.is_file():
                    self.load_manifest(p, expected_target=tgt.id)
        if manifest_paths:
            for p in manifest_paths:
                if p.is_file():
                    self.load_manifest(p)
        self._rebuild_index()

    def load_manifest(self, path: Path, *, expected_target: str | None = None) -> int:
        added = 0
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return 0
        if expected_target is not None:
            manifest_target = doc.get("target")
            if isinstance(manifest_target, str) and manifest_target and manifest_target != expected_target:
                return 0
        # Load linker symbols if present
        syms = doc.get("symbols")
        if isinstance(syms, dict):
            for k, v in syms.items():
                if isinstance(v, int):
                    self.name_to_va[str(k)] = v
                    added += 1
                elif isinstance(v, str) and v.startswith("0x"):
                    try:
                        self.name_to_va[str(k)] = int(v, 16)
                        added += 1
                    except ValueError:
                        pass
        # Load RAM slot VAs from build_plan / ram_slots
        ram_slots = doc.get("ram_slots")
        if not isinstance(ram_slots, dict) and isinstance(doc.get("build_plan"), dict):
            ram_slots = doc["build_plan"].get("ram_slots")
        if isinstance(ram_slots, dict):
            for k, entry in ram_slots.items():
                if isinstance(entry, dict) and "va" in entry:
                    raw_va = entry["va"]
                    va = int(raw_va, 0) if isinstance(raw_va, str) else int(raw_va)
                    self.name_to_va[f"ram.{k}"] = va
                    added += 1
        self.dwarf.load_from_manifest(path, doc)
        self._rebuild_index()
        return added

    def _rebuild_index(self) -> None:
        self._va_to_name.clear()
        for name, va in self.name_to_va.items():
            # Prefer shorter/stock symbol name on exact collision
            prev = self._va_to_name.get(va)
            if prev is None or len(name) < len(prev):
                self._va_to_name[va] = name
        self._sorted_vas = sorted(self._va_to_name.keys())

    def resolve(self, expr: str) -> int:
        """Resolve hex/decimal integer or `symbol[+|-offset]` expression to a 64-bit VA."""
        s = expr.strip()
        if not s:
            raise ValueError("Empty address/symbol expression")
        # Direct integer?
        try:
            return int(s, 0)
        except ValueError:
            pass
        # Split trailing +offset or -offset
        sign = 1
        off = 0
        base_str = s
        for sep, sgn in (("+", 1), ("-", -1)):
            if sep in s:
                lhs, rhs = s.rsplit(sep, 1)
                if lhs:
                    base_str = lhs.strip()
                    off = int(rhs.strip(), 0)
                    sign = sgn
                    break
        if base_str in self.name_to_va:
            return (self.name_to_va[base_str] + sign * off) & 0xFFFFFFFFFFFFFFFF
        # Case-insensitive fallback
        low = base_str.lower()
        for k, v in self.name_to_va.items():
            if k.lower() == low:
                return (v + sign * off) & 0xFFFFFFFFFFFFFFFF
        raise ValueError(f"Unknown address or symbol: {expr!r}")

    def format_va(self, va: int, *, max_offset: int = 0x10000) -> str:
        """Format VA as `symbol+0xoff` when within `max_offset` of a known symbol."""
        if not self._sorted_vas:
            return f"{va:#010x}"
        idx = bisect.bisect_right(self._sorted_vas, va) - 1
        if idx >= 0:
            base = self._sorted_vas[idx]
            delta = va - base
            if 0 <= delta <= max_offset:
                name = self._va_to_name[base]
                return name if delta == 0 else f"{name}+{delta:#x}"
        return f"{va:#010x}"

    def symbolize(self, va: int) -> SourceLocation | None:
        return self.dwarf.symbolize(va)

    def resolve_struct(self, type_name: str) -> StructLayout | None:
        return self.dwarf.resolve_struct(type_name)

    def format_va_loc(self, va: int, *, max_offset: int = 0x10000) -> str:
        """Format VA with DWARF `file:line` (and inlined function if applicable) when available."""
        base = self.format_va(va, max_offset=max_offset)
        loc = self.dwarf.symbolize(va)
        if loc is None:
            return base
        file_line = f"{loc.file}:{loc.line}" if loc.line > 0 else loc.file
        if loc.inlined_in and loc.func and loc.func != loc.inlined_in:
            return f"{base} [{loc.func} @ {file_line}]"
        if loc.func and base.startswith("0x"):
            return f"{loc.func} [{file_line}]" if file_line else loc.func
        return f"{base} [{file_line}]" if file_line else base

    def search(self, pattern: str = "", *, limit: int = 40) -> list[tuple[str, int]]:
        pat = pattern.strip().lower()
        matches = [
            (name, va)
            for name, va in self.name_to_va.items()
            if not pat or pat in name.lower()
        ]
        matches.sort(key=lambda kv: (kv[1], kv[0]))
        return matches[:limit]

    def complete_names(self, prefix: str) -> list[str]:
        low = prefix.lower()
        return sorted(k for k in self.name_to_va if k.lower().startswith(low))[:60]


def disassemble_aarch64(base_va: int, code: bytes, syms: SymbolTable | None = None) -> str:
    """Disassemble AArch64 machine code at `base_va` using ELF64 ET_EXEC + llvm-objdump-21."""
    objdump = (
        shutil.which("llvm-objdump-21")
        or shutil.which("llvm-objdump")
        or shutil.which("aarch64-linux-gnu-objdump")
    )
    if not objdump:
        return hexdump(base_va, code) + "\n(llvm-objdump not found in PATH)"
    size = len(code)
    header = struct.pack(
        "<16sHHIQQQIHHHHHH",
        b"\x7fELF\x02\x01\x01" + bytes(9),
        2, 183, 1, base_va, 64, 120 + size, 0, 64, 56, 1, 64, 2, 0,
    )
    segment = struct.pack("<IIQQQQQQ", 1, 5, 120, base_va, base_va, size, size, 0x1000)
    section = struct.pack("<IIQQQQIIQQ", 0, 1, 6, base_va, 120, size, 0, 0, 4, 0)
    with tempfile.NamedTemporaryFile(suffix=".elf") as fh:
        Path(fh.name).write_bytes(header + segment + code + bytes(64) + section)
        res = subprocess.run([objdump, "-d", fh.name], capture_output=True, text=True, check=False)
    if res.returncode != 0:
        return res.stderr.strip() or hexdump(base_va, code)
    lines: list[str] = []
    last_src: str = ""
    for ln in res.stdout.splitlines():
        s = ln.strip()
        if not s or "file format" in s or s.startswith("Disassembly of"):
            continue
        if s.startswith(("00000000", "0000000a")) and s.endswith(":"):
            continue
        if ":" in s:
            addr_tok = s.split(":", 1)[0].strip()
            try:
                pc = int(addr_tok, 16)
            except ValueError:
                lines.append(ln)
                continue
            label = ""
            if syms is not None:
                sym_str = syms.format_va(pc, max_offset=0)
                if not sym_str.startswith("0x"):
                    lines.append(f"<{sym_str}>:")
            # Annotate branch targets like `0x40357040`
            if syms is not None and "0x" in s:
                for tok in s.split():
                    t = tok.rstrip(",>")
                    if t.startswith("0x") and len(t) >= 8:
                        try:
                            tgt = int(t, 16)
                            sym_t = syms.format_va(tgt, max_offset=0x2000)
                            if not sym_t.startswith("0x"):
                                label = f"  ; {sym_t}"
                                break
                        except ValueError:
                            pass
            if syms is not None:
                loc = syms.symbolize(pc)
                if loc is not None and loc.file:
                    src_tag = f"{loc.file}:{loc.line}" if loc.line > 0 else loc.file
                    if src_tag != last_src:
                        last_src = src_tag
                        label = f"{label}  [{src_tag}]" if label else f"  ; {src_tag}"
            lines.append(f"  {s}{label}")
    return "\n".join(lines) if lines else res.stdout.strip()



def reconstruct_call_tree(
    events: Sequence[ObserverEvent],
    *,
    cntfrq_el0: int = 0,
    slot_names: Mapping[int, str] | None = None,
) -> dict[str, object]:
    """Host-side offline call-tree pairing, latency stats, and SHA-256 digest over EventTrace."""
    freq = cntfrq_el0 if cntfrq_el0 > 0 else 24_000_000
    stacks: dict[tuple[int, int], list[dict[str, object]]] = {}
    calls: list[dict[str, object]] = []
    hotprobe_hits: dict[int, int] = {}
    per_slot_us: dict[str, list[float]] = {}
    per_slot_total: dict[str, int] = {}

    h = hashlib.sha256()
    for ev in events:
        h.update(
            _OBS_EVENT_STRUCT.pack(
                ev.seq,
                ev.slot_id,
                ev.stage,
                ev.cpu_id,
                ev.cntpct_el0,
                ev.tpidr_el1,
                ev.sp_approx,
                ev.arg0,
                ev.arg1,
                ev.arg2,
                ev.arg3,
            )
        )
        if ev.is_hotprobe:
            pid = ev.probe_id if ev.probe_id is not None else 0
            hotprobe_hits[pid] = hotprobe_hits.get(pid, 0) + 1
            label = f"probe_{pid}"
            per_slot_total[label] = per_slot_total.get(label, 0) + 1
            continue

        label = (slot_names or {}).get(ev.slot_id, f"slot_{ev.slot_id}")
        per_slot_total[label] = per_slot_total.get(label, 0) + 1
        ctx_key = (ev.tpidr_el1, ev.cpu_id)
        stk = stacks.setdefault(ctx_key, [])

        if ev.stage == 0:
            parent_seq = int(stk[-1]["enter_seq"]) if stk else None
            node: dict[str, object] = {
                "slot_id": ev.slot_id,
                "slot_name": label,
                "enter_seq": ev.seq,
                "exit_seq": None,
                "parent_seq": parent_seq,
                "depth": len(stk),
                "cpu_id": ev.cpu_id,
                "tpidr_el1": f"{ev.tpidr_el1:#018x}",
                "enter_cntpct": ev.cntpct_el0,
                "duration_ticks": None,
                "duration_us": None,
                "arg0": f"{ev.arg0:#018x}",
                "ret_x0": None,
            }
            stk.append(node)
            calls.append(node)
        elif ev.stage == 1:
            # Find matching innermost open frame for this slot_id
            match_idx = -1
            for i in range(len(stk) - 1, -1, -1):
                if stk[i]["slot_id"] == ev.slot_id:
                    match_idx = i
                    break
            if match_idx >= 0:
                node = stk.pop(match_idx)
                del stk[match_idx:]
                dt = max(0, ev.cntpct_el0 - int(node["enter_cntpct"]))
                dur_us = (dt * 1_000_000.0) / float(freq)
                node["exit_seq"] = ev.seq
                node["duration_ticks"] = dt
                node["duration_us"] = round(dur_us, 3)
                node["ret_x0"] = f"{ev.arg0:#018x}"
                per_slot_us.setdefault(label, []).append(dur_us)

    slot_stats: dict[str, dict[str, object]] = {}
    for label, total_cnt in sorted(per_slot_total.items()):
        durs = sorted(per_slot_us.get(label, ()))
        entry: dict[str, object] = {
            "events": total_cnt,
            "paired_calls": len(durs),
        }
        if durs:
            p95_idx = min(len(durs) - 1, int(len(durs) * 0.95))
            entry.update({
                "min_us": round(durs[0], 3),
                "avg_us": round(sum(durs) / len(durs), 3),
                "p95_us": round(durs[p95_idx], 3),
                "max_us": round(durs[-1], 3),
            })
        slot_stats[label] = entry

    return {
        "event_count": len(events),
        "cntfrq_el0": freq,
        "events_sha256": h.hexdigest(),
        "slot_stats": slot_stats,
        "hotprobe_hits": {str(k): v for k, v in sorted(hotprobe_hits.items())},
        "paired_calls": sum(1 for c in calls if c["exit_seq"] is not None),
        "unpaired_enters": sum(1 for c in calls if c["exit_seq"] is None),
        "calls": calls,
    }


# ---- Diagnostic helpers (decode_debug_features / format_wp_hit_kind shared with shell;
#      plain-text summary formatters used by gdb_stub monitor commands) ----

def decode_debug_features(sr: Fxp2Sysregs) -> tuple[int, int, int]:
    """Decode `(brp_count, wrp_count, oslk)` from ID_AA64DFR0_EL1 & OSLSR_EL1."""
    dfr0 = sr.id_aa64dfr0_el1
    brps = ((dfr0 >> 12) & 0xF) + 1
    wrps = ((dfr0 >> 20) & 0xF) + 1
    oslk = (sr.oslsr_el1 >> 1) & 1
    return brps, wrps, oslk


def format_status_line(st: Fxp2Status) -> str:
    return (
        f"sid={st.session_id} gen={st.generation} ticks={st.task_ticks} "
        f"exec={st.exec_cnt} err={st.err_cnt} write_unlocked={st.write_unlocked}"
    )


def format_sysregs_line(sr: Fxp2Sysregs) -> str:
    brps, wrps, oslk = decode_debug_features(sr)
    return (
        f"EL={sr.current_el >> 2} VBAR={sr.vbar_el1:#010x} TTBR0={sr.ttbr0_el1:#012x} "
        f"TPIDR={sr.tpidr_el1:#012x} BRPs={brps} WRPs={wrps} OSLK={oslk}"
    )


def format_crash_line(cd: Fxp2CrashDump) -> str:
    return (
        f"VBAR={cd.vbar_active_va:#010x} mask={cd.vbar_installed_mask:#x} "
        f"probe_faults={cd.probe_fault_total} crash_valid={cd.crash_valid} count={cd.crash_count}"
    )


def format_dbg_snap_lines(ds: DebugSnapState, syms: SymbolTable) -> list[str]:
    lines = [
        f"active_mask={ds.active_mask:#x} synced={ds.synced_cpu_mask:#x} "
        f"hit_seq={ds.hit_seq} step_total={ds.step_total}"
    ]
    for s in ds.bp_slots:
        if s.enabled:
            lines.append(f"  BP#{s.slot}: {s.addr:#010x} ({syms.format_va(s.addr)})")
    if ds.snap is not None:
        sn = ds.snap
        lines.append(
            f"  last_snap #{sn.seq}: cpu={sn.cpu_id} PC={sn.elr_el1:#010x} "
            f"({syms.format_va(sn.elr_el1)}) FAR={sn.far_el1:#012x} SP={sn.sp:#012x}"
        )
    return lines


def format_wp_hit_kind(esr_el1: int, is_write: bool) -> str:
    if ((esr_el1 >> 26) & 0x3F) == 0x31:
        return "BP"
    return "W" if is_write else "R"


def format_wp_state_lines(wp: WatchpointState, syms: SymbolTable, *, limit: int = 10) -> list[str]:
    lines = [
        f"active_mask={wp.active_mask:#x} synced={wp.synced_cpu_mask:#x} "
        f"hit_seq={wp.hit_seq} step_total={wp.step_total} retained={len(wp.hits)}"
    ]
    hits = wp.hits[-limit:] if limit > 0 else wp.hits
    for h in hits:
        kind = format_wp_hit_kind(h.esr_el1, h.is_write)
        lines.append(
            f"  #{h.seq:<4d} cpu={h.cpu_id} {kind:<2s} PC={h.elr_el1:#010x} "
            f"({syms.format_va(h.elr_el1)}) FAR={h.far_el1:#012x}"
        )
    return lines


def format_probe_list_lines(pl: HotProbeList, syms: SymbolTable) -> list[str]:
    lines = [f"Hot-Probes: active={pl.active_count}/{pl.slot_count}"]
    for s in pl.slots:
        if s.active or s.hit_count:
            lines.append(
                f"  [{s.probe_id}] {s.callsite_va:#010x} ({syms.format_va(s.callsite_va)}) "
                f"-> {s.orig_target:#010x} hits={s.hit_count}"
            )
    return lines


def format_trace_status_line(ts: TraceStatus) -> str:
    return (
        f"EventTrace: running={ts.running} write_seq={ts.write_seq} "
        f"dropped={ts.dropped_events} cntfrq={ts.cntfrq_el0}"
    )


_PROP_DEF_RE_CACHE: dict[str, dict[int, str]] = {}


def load_known_target_props(target: TargetProfile | None = None) -> dict[int, str]:
    """Discover known FW_PROP_* scalar property IDs from `target.firmware_dir/*.h`."""
    import re  # noqa: PLC0415

    tgt = target or Z52_C120_PROFILE
    cache_key = str(tgt.firmware_dir or tgt.id)
    if cache_key in _PROP_DEF_RE_CACHE:
        return dict(_PROP_DEF_RE_CACHE[cache_key])

    props: dict[int, str] = {}
    fw_dir = tgt.firmware_dir
    if fw_dir is not None and fw_dir.is_dir():
        pat = re.compile(r"^\s*#define\s+(FW_PROP_[A-Z0-9_]+)\s+(0x[0-9A-Fa-f]+|[0-9]+)[uUlL]*\b")
        for hdr in sorted(fw_dir.glob("*.h")):
            try:
                text = hdr.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for line in text.splitlines():
                m = pat.match(line)
                if not m:
                    continue
                name, raw_val = m.group(1), m.group(2)
                if name.endswith("_VA") or name.endswith("_BASE") or name.endswith("_LIMIT"):
                    continue
                val = int(raw_val, 0)
                if 0 <= val <= 0xFFFFFFFF:
                    props.setdefault(val, name)
    _PROP_DEF_RE_CACHE[cache_key] = dict(props)
    return props


def parse_prop_specs(
    specs: Sequence[str],
    *,
    target: TargetProfile | None = None,
    max_ids: int = 4096,
) -> list[int]:
    """Parse prop ID specs: empty (known target props), `0x2000..0x20ff`, `0x2000:64`, or single IDs/names."""
    known = load_known_target_props(target)
    name_to_id = {v.lower(): k for k, v in known.items()}
    if not specs:
        return sorted(known.keys())

    out: list[int] = []
    seen: set[int] = set()

    def _add(pid: int) -> None:
        if pid < 0 or pid > 0xFFFFFFFF:
            raise ValueError(f"Property ID out of uint32 range: {pid:#x}")
        if pid not in seen:
            seen.add(pid)
            out.append(pid)
            if len(out) > max_ids:
                raise ValueError(f"Property snapshot exceeds safety limit ({max_ids} IDs); narrow the range")

    for tok in specs:
        s = tok.strip()
        if not s:
            continue
        if ".." in s:
            lo_s, hi_s = s.split("..", 1)
            lo = int(lo_s, 0)
            hi = int(hi_s, 0)
            if hi < lo:
                raise ValueError(f"Invalid prop range (end < start): {s!r}")
            for pid in range(lo, hi + 1):
                _add(pid)
        elif ":" in s:
            base_s, cnt_s = s.split(":", 1)
            base = int(base_s, 0)
            cnt = int(cnt_s, 0)
            if cnt <= 0:
                raise ValueError(f"Invalid prop count in {s!r}")
            for pid in range(base, base + cnt):
                _add(pid)
        elif s.lower() in name_to_id:
            _add(name_to_id[s.lower()])
        else:
            _add(int(s, 0))
    return out


def diff_prop_snapshots(
    snap_a: Mapping[int, int],
    snap_b: Mapping[int, int],
) -> list[tuple[int, int | None, int | None]]:
    """Return sorted list of `(prop_id, old_val, new_val)` for all added/removed/changed props."""
    diffs: list[tuple[int, int | None, int | None]] = []
    for pid in sorted(set(snap_a.keys()) | set(snap_b.keys())):
        va = snap_a.get(pid)
        vb = snap_b.get(pid)
        if va != vb:
            diffs.append((pid, va, vb))
    return diffs



