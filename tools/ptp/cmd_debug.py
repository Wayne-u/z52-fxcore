"""Memory, reversing, RTOS, HW debug, and Observer command mixin for `Z52PtpShell`."""
from __future__ import annotations

import json
import re
import struct
import sys
import time
from pathlib import Path
from typing import Any

from z52patch.slots import LOADER_SLOT_BY_ID

from .analysis import disassemble_aarch64, format_wp_hit_kind, reconstruct_call_tree
from .proto import (
    FXP2_MEM_FLAG_ALLOW_DEV8,
    FXP2_MEM_FLAG_ALLOW_DEV_WRITE,
    FXP2_MEM_FLAG_BYPASS_TRANSLATE,
    FXP2_MEM_FLAG_DC_CLEAN,
    OBS_SAMPLE_OP_CANCEL,
    OBS_SAMPLE_OP_STATUS,
)

_ASCII_RUN_RE = re.compile(rb"[\x20-\x7e]{4,}")


class DebugCommandsMixin:
    """Zero-wrapper Mixin providing memory, RTOS, HW BP/WP, and Observer commands."""

    def complete_va_or_sym(self, text: str, *_args: Any) -> list[str]:
        return self.syms.complete_names(text)

    # ---- Symbols & Live Disassembly ----
    def do_sym(self, arg: str) -> None:
        """Search symbols: sym [pattern]"""
        toks = self._split(arg)
        pat = toks[0] if toks else ""
        matches = self.syms.search(pat, limit=50)
        for name, va in matches:
            print(f"  {self.st.cyan(f'{va:#012x}')}  {self.st.yellow(name)}")
        print(f"({len(matches)} match(es); total loaded={len(self.syms.name_to_va)})")

    def do_disasm(self, arg: str) -> None:
        """Disassemble live camera instructions (with DWARF file:line): disasm <va|sym> [count=16]"""
        toks = self._split(arg)
        if not toks:
            raise ValueError("Usage: disasm <va|sym> [count=16]")
        va = self.syms.resolve(toks[0]) & ~3
        count = int(toks[1], 0) if len(toks) >= 2 else 16
        count = max(1, min(count, 256))
        code = self.client.mem_read(va, count * 4, width=4)
        print(
            f"{self.st.bold('Disassembly at')} {self.st.cyan(f'{va:#010x}')} "
            f"({self.st.yellow(self.syms.format_va_loc(va))}), {count} insns:"
        )
        asm = disassemble_aarch64(va, code, self.syms)
        if not self.st.enabled:
            print(asm)
            return
        for line in asm.splitlines():
            m = re.match(r"^(\s*[0-9a-fA-F]+:)(\s+[0-9a-fA-F]{8}\s+)(\S+)(.*)$", line)
            if m:
                addr_s, word_s, mnem, rest = m.groups()
                if ";" in rest:
                    ops_s, cmt_s = rest.split(";", 1)
                    rest_s = f"{ops_s}{self.st.yellow(';' + cmt_s)}"
                else:
                    rest_s = rest
                print(f"{self.st.cyan(addr_s)}{word_s}{self.st.bold_green(mnem)}{rest_s}")
            elif line.startswith("<") and line.endswith(">:"):
                print(self.st.bold_yellow(line))
            else:
                print(line)

    complete_disasm = complete_va_or_sym

    # ---- Memory, MMU, Native Call ----
    def do_translate(self, arg: str) -> None:
        """Translate VA via AT S1E1R/W: translate <va|sym> [--write]"""
        toks = self._split(arg)
        if not toks:
            raise ValueError("Usage: translate <va|sym> [--write]")
        va = self.syms.resolve(toks[0])
        is_w = "--write" in toks[1:]
        tr = self.client.translate(va, write=is_w)
        fault_s = self.st.bold_red(str(tr.fault)) if tr.fault else self.st.green(str(tr.fault))
        print(
            f"VA={self.st.cyan(f'{tr.va:#012x}')} ({self.st.yellow(self.syms.format_va(tr.va))}) -> "
            f"PA={self.st.bold_cyan(f'{tr.pa:#012x}')} "
            f"fault={fault_s} attr={tr.attr:#04x} device={tr.is_device} flash={tr.is_flash}"
        )

    complete_translate = complete_va_or_sym

    def do_read(self, arg: str) -> None:
        """Read EL1 memory (alias: x): read <va|sym> [length=64] [--width 1|2|4|8] [--out file] [--raw] [--bypass-translate] [--allow-dev8]"""
        toks = self._split(arg)
        if not toks:
            raise ValueError("Usage: read <va|sym> [length=64] [--width 1|2|4|8] [--out file] [--raw]")
        va = self.syms.resolve(toks[0])
        length = 64
        width = 4
        flags = 0
        out_path: str | None = None
        raw_stdout = False
        i = 1
        if i < len(toks) and not toks[i].startswith("-"):
            length = int(toks[i], 0)
            i += 1
        while i < len(toks):
            t = toks[i]
            if t == "--width" and i + 1 < len(toks):
                width = int(toks[i + 1], 0)
                i += 2
            elif t == "--out" and i + 1 < len(toks):
                out_path = toks[i + 1]
                i += 2
            elif t == "--raw":
                raw_stdout = True
                i += 1
            elif t == "--bypass-translate":
                flags |= FXP2_MEM_FLAG_BYPASS_TRANSLATE
                i += 1
            elif t == "--allow-dev8":
                flags |= FXP2_MEM_FLAG_ALLOW_DEV8
                i += 1
            else:
                raise ValueError(f"Unknown option: {t}")
        data = self.client.mem_read(va, length, width=width, flags=flags)
        if out_path:
            Path(out_path).write_bytes(data)
            self._ok(f"Dumped {len(data):,} B from {va:#x} -> {out_path}")
        elif raw_stdout:
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()
        else:
            self._print_hexdump(va, data)

    do_x = do_read
    complete_read = complete_va_or_sym
    complete_x = complete_va_or_sym

    def do_dump(self, arg: str) -> None:
        """Dump live camera RAM/ROM to local file: dump <va|sym> <length> <out_file> [--width 1|2|4|8]"""
        toks = self._split(arg)
        if len(toks) < 3:
            raise ValueError("Usage: dump <va|sym> <length> <out_file> [--width 1|2|4|8]")
        va = self.syms.resolve(toks[0])
        length = int(toks[1], 0)
        out_file = Path(toks[2])
        width = 4
        if "--width" in toks[3:]:
            idx = toks.index("--width", 3)
            width = int(toks[idx + 1], 0)
        t0 = time.monotonic()
        data = self.client.mem_read(va, length, width=width)
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_bytes(data)
        dt = time.monotonic() - t0
        self._ok(f"Dumped {len(data):,} B from {va:#010x} ({self.syms.format_va(va)}) -> {out_file} ({dt:.2f}s)")

    complete_dump = complete_va_or_sym

    def do_find(self, arg: str) -> None:
        """Search bytes/ASCII in live memory: find <va|sym> <length> <hex|hex:...|ascii> [--max 32]"""
        toks = self._split(arg)
        if len(toks) < 3:
            raise ValueError('Usage: find <va|sym> <length> <hex_or_ascii> [--max 32]')
        va = self.syms.resolve(toks[0])
        length = int(toks[1], 0)
        pat_tok = toks[2]
        max_hits = 32
        if "--max" in toks[3:]:
            max_hits = int(toks[toks.index("--max", 3) + 1], 0)
        if pat_tok.startswith(("0x", "0X")):
            hx = pat_tok[2:]
            if len(hx) % 2:
                hx = "0" + hx
            needle = bytes.fromhex(hx)
        elif pat_tok.startswith("hex:"):
            needle = bytes.fromhex(pat_tok[4:])
        else:
            needle = pat_tok.encode("utf-8")
        if not needle:
            raise ValueError("Empty search pattern")
        data = self.client.mem_read(va, length, width=4)
        hits: list[int] = []
        pos = 0
        while len(hits) < max_hits:
            idx = data.find(needle, pos)
            if idx < 0:
                break
            hits.append(va + idx)
            pos = idx + 1
        for h in hits:
            ctx_off = h - va
            preview = data[ctx_off : ctx_off + min(32, len(data) - ctx_off)]
            print(f"  {self.st.cyan(f'{h:#012x}')} ({self.st.yellow(self.syms.format_va(h))}): {preview.hex()}")
        print(f"({len(hits)} match(es) for {needle!r} in {length:,} B from {va:#x})")

    complete_find = complete_va_or_sym

    def do_strings(self, arg: str) -> None:
        """Extract printable ASCII strings from live memory: strings <va|sym> [length=4096] [min_len=4]"""
        toks = self._split(arg)
        if not toks:
            raise ValueError("Usage: strings <va|sym> [length=4096] [min_len=4]")
        va = self.syms.resolve(toks[0])
        length = int(toks[1], 0) if len(toks) >= 2 else 4096
        min_len = int(toks[2], 0) if len(toks) >= 3 else 4
        data = self.client.mem_read(va, length, width=4)
        rx = _ASCII_RUN_RE if min_len == 4 else re.compile(rb"[\x20-\x7e]{" + str(max(1, min_len)).encode() + rb",}")
        found = 0
        for m in rx.finditer(data):
            print(f"  {self.st.cyan(f'{va + m.start():#012x}')}: {self.st.green(m.group().decode('ascii', 'replace'))}")
            found += 1
        print(f"({found} string(s) in {length:,} B)")

    complete_strings = complete_va_or_sym

    def _load_prop_snapshot(self, ref: str) -> dict[int, int]:
        snaps: dict[str, dict[int, int]] = getattr(self, "_prop_snapshots", {})
        if ref in snaps:
            return dict(snaps[ref])
        p = Path(ref)
        if p.is_file():
            doc = json.loads(p.read_text(encoding="utf-8"))
            raw_props = doc.get("props", doc) if isinstance(doc, dict) else {}
            if not isinstance(raw_props, dict):
                raise ValueError(f"Invalid snapshot JSON format: {ref}")
            return {int(k, 0): int(v, 0) if isinstance(v, str) else int(v) for k, v in raw_props.items()}
        raise ValueError(f"Unknown property snapshot or file: {ref!r} (use `prop list` to see in-memory snapshots)")

    def do_prop(self, arg: str) -> None:
        """Nikon property get/set/snapshot/diff: prop <id|FW_PROP_*> [val] | prop snapshot <name> [lo..hi|base:cnt|id...] [--out file] | prop diff <a> [b|live] | prop list"""
        from .analysis import diff_prop_snapshots, load_known_target_props, parse_prop_specs  # noqa: PLC0415

        toks = self._split(arg)
        if not toks:
            raise ValueError(
                "Usage: prop <id> [new_u32] | prop snapshot <name> [0x2000..0x20ff | 0x2000:64 | id...] [--out file.json] "
                "| prop diff <snap_a> [snap_b|live] | prop list"
            )
        target = getattr(self.client, "target", None)
        known = load_known_target_props(target)
        sub = toks[0].lower()

        if sub == "list":
            snaps: dict[str, dict[int, int]] = getattr(self, "_prop_snapshots", {})
            if not snaps:
                print("(no in-memory property snapshots; run `prop snapshot <name> [spec...]`)")
                return
            for name, data in snaps.items():
                print(f"  {self.st.bold_cyan(name)}: {len(data)} prop(s)")
            return

        if sub in ("snapshot", "snap"):
            if len(toks) < 2:
                raise ValueError("Usage: prop snapshot <name> [spec...] [--out file.json]")
            name = toks[1]
            out_path: str | None = None
            specs: list[str] = []
            i = 2
            while i < len(toks):
                if toks[i] == "--out" and i + 1 < len(toks):
                    out_path = toks[i + 1]
                    i += 2
                else:
                    specs.append(toks[i])
                    i += 1
            pids = parse_prop_specs(specs, target=target)
            if not pids:
                raise ValueError("No property IDs resolved; specify a range like `0x2000..0x203f` or explicit IDs")
            get_va = self.syms.resolve("fw_prop_get")
            t0 = time.monotonic()

            def _read_all() -> dict[int, int]:
                res: dict[int, int] = {}
                for pid in pids:
                    res[pid] = self.client.native_call(get_va, [pid]) & 0xFFFFFFFF
                return res

            vals = self._with_write(_read_all)
            dt = time.monotonic() - t0
            if not hasattr(self, "_prop_snapshots"):
                self._prop_snapshots = {}
            self._prop_snapshots[name] = vals
            if out_path:
                payload = {
                    "name": name,
                    "count": len(vals),
                    "props": {f"{k:#010x}": f"{v:#010x}" for k, v in sorted(vals.items())},
                }
                Path(out_path).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
                self._ok(f"Captured {len(vals)} prop(s) in {dt:.2f}s -> snapshot '{name}' & {out_path}")
            else:
                self._ok(f"Captured {len(vals)} prop(s) in {dt:.2f}s -> snapshot '{name}'")
            return

        if sub == "diff":
            if len(toks) < 2:
                raise ValueError("Usage: prop diff <snap_a> [snap_b|live]")
            snap_a = self._load_prop_snapshot(toks[1])
            rhs = toks[2] if len(toks) >= 3 else "live"
            if rhs == "live":
                get_va = self.syms.resolve("fw_prop_get")
                pids = sorted(snap_a.keys())
                snap_b = self._with_write(
                    lambda: {pid: self.client.native_call(get_va, [pid]) & 0xFFFFFFFF for pid in pids}
                )
            else:
                snap_b = self._load_prop_snapshot(rhs)
            diffs = diff_prop_snapshots(snap_a, snap_b)
            if not diffs:
                print(f"No property differences ({toks[1]} vs {rhs}; {len(snap_a)} checked)")
                return
            print(f"{self.st.bold_cyan('Property diff')} ({toks[1]} -> {rhs}): {len(diffs)} change(s)")
            for pid, old_v, new_v in diffs:
                pname = known.get(pid, "")
                name_s = f" {self.st.yellow(pname)}" if pname else ""
                old_s = f"{old_v:#010x}" if old_v is not None else "<missing>"
                new_s = f"{new_v:#010x}" if new_v is not None else "<missing>"
                dec_s = ""
                if old_v is not None and new_v is not None:
                    dec_s = f"  ({old_v} -> {new_v}, xor={(old_v ^ new_v):#x})"
                print(f"  {self.st.cyan(f'{pid:#010x}')}{name_s}: {old_s} -> {self.st.bold_green(new_s)}{dec_s}")
            return

        name_to_id = {v.lower(): k for k, v in known.items()}
        pid = name_to_id[sub] if sub in name_to_id else int(toks[0], 0)
        get_va = self.syms.resolve("fw_prop_get")
        if len(toks) == 1:
            val = self._with_write(lambda: self.client.native_call(get_va, [pid])) & 0xFFFFFFFF
            pname = known.get(pid, "")
            name_s = f" ({self.st.yellow(pname)})" if pname else ""
            print(f"prop[{self.st.yellow(f'{pid:#010x}')}]{name_s} = {self.st.bold_cyan(f'{val:#010x}')} ({val})")
        else:
            new_val = int(toks[1], 0) & 0xFFFFFFFF
            set_va = self.syms.resolve("fw_prop_set")

            def _do_set() -> tuple[int, int]:
                old = self.client.native_call(get_va, [pid]) & 0xFFFFFFFF
                self.client.native_call(set_va, [pid, new_val])
                after = self.client.native_call(get_va, [pid]) & 0xFFFFFFFF
                return old, after

            old_v, after_v = self._with_write(_do_set)
            print(
                f"prop[{self.st.yellow(f'{pid:#010x}')}]: {old_v:#010x} -> "
                f"{self.st.bold_green(f'{after_v:#010x}')} (requested {new_val:#010x})"
            )

    def complete_prop(self, text: str, line: str, *_args: Any) -> list[str]:
        from .analysis import load_known_target_props  # noqa: PLC0415

        parts = line.split()
        if len(parts) <= 1 or (len(parts) == 2 and not line.endswith(" ")):
            subs = ["snapshot", "diff", "list"]
            known = sorted(load_known_target_props(getattr(self.client, "target", None)).values())
            low = text.lower()
            return [c for c in subs + known if c.lower().startswith(low)][:40]
        if len(parts) >= 2 and parts[1] == "diff":
            snaps = sorted(getattr(self, "_prop_snapshots", {}).keys()) + ["live"]
            return [s for s in snaps if s.startswith(text)]
        return []

    def do_write(self, arg: str) -> None:
        """Write EL1 memory (Flash hard-forbidden): write <va|sym> <hex_bytes> [--width 1|2|4|8] [--dc-clean] [--allow-dev-write]"""
        toks = self._split(arg)
        if len(toks) < 2:
            raise ValueError("Usage: write <va|sym> <hex_bytes> [--width 1|2|4|8] [--dc-clean] [--allow-dev-write]")
        va = self.syms.resolve(toks[0])
        raw = bytes.fromhex(toks[1])
        width = 4
        flags = 0
        i = 2
        while i < len(toks):
            t = toks[i]
            if t == "--width" and i + 1 < len(toks):
                width = int(toks[i + 1], 0)
                i += 2
            elif t == "--dc-clean":
                flags |= FXP2_MEM_FLAG_DC_CLEAN
                i += 1
            elif t == "--allow-dev-write":
                flags |= FXP2_MEM_FLAG_ALLOW_DEV_WRITE
                i += 1
            else:
                raise ValueError(f"Unknown option: {t}")
        self._with_write(lambda: self.client.mem_write(va, raw, width=width, flags=flags))
        self._ok(f"Wrote {len(raw)} B to {va:#x} (width={width})")

    complete_write = complete_va_or_sym

    def do_call(self, arg: str) -> None:
        """Call native EL1 function (up to 8 args): call <va|sym> [arg0 ... arg7]"""
        toks = self._split(arg)
        if not toks:
            raise ValueError("Usage: call <va|sym> [arg0 ...]")
        fn_va = self.syms.resolve(toks[0])
        call_args = [self.syms.resolve(a) for a in toks[1:]]
        ret = self._with_write(lambda: self.client.native_call(fn_va, call_args))
        print(f"ret x0 = {self.st.bold_cyan(f'{ret:#018x}')} ({ret})")

    complete_call = complete_va_or_sym

    def do_watch(self, arg: str) -> None:
        """Poll memory diff (or DWARF struct): watch <va|sym> [len=16|sizeof] [--struct <type>] [--grep <pat>] [--interval 0.5] [--count 0=forever]"""
        from .dwarf import decode_struct_fields  # noqa: PLC0415

        toks = self._split(arg)
        if not toks:
            raise ValueError(
                "Usage: watch <va|sym> [len=16|sizeof] [--struct <type>] [--grep <pat>] [--interval 0.5] [--count 0=forever]"
            )
        struct_name: str | None = None
        grep_pat: str | None = None
        length: int | None = None
        interval = 0.5
        count = 0
        pos: list[str] = []
        i = 0
        while i < len(toks):
            t = toks[i]
            if t == "--struct" and i + 1 < len(toks):
                struct_name = toks[i + 1]
                i += 2
            elif t == "--grep" and i + 1 < len(toks):
                grep_pat = toks[i + 1].lower()
                i += 2
            elif t == "--interval" and i + 1 < len(toks):
                interval = float(toks[i + 1])
                i += 2
            elif t == "--count" and i + 1 < len(toks):
                count = int(toks[i + 1], 0)
                i += 2
            elif t.startswith("-"):
                raise ValueError(f"Unknown option: {t}")
            else:
                pos.append(t)
                i += 1
        if not pos:
            raise ValueError("Missing <va|sym> argument for watch")
        va = self.syms.resolve(pos[0])
        if len(pos) >= 2:
            length = int(pos[1], 0)

        if struct_name is not None:
            layout = self.syms.resolve_struct(struct_name)
            if layout is None:
                raise ValueError(
                    f"Struct type {struct_name!r} not found in DWARF debug objects "
                    "(build `--profile debug` WL.PATCH first)"
                )
            read_len = length if length is not None else layout.size
            prev_vals: dict[str, str] = {}
            for it, _ts, data, diffs in self.client.watch_memory(va, read_len, interval=interval, count=count):
                decoded = decode_struct_fields(layout, data)
                if grep_pat is not None:
                    decoded = [
                        (fld, val_s)
                        for fld, val_s in decoded
                        if grep_pat in fld.name.lower() or grep_pat in fld.type_name.lower()
                    ]
                if it == 0:
                    flt_s = f" [grep={grep_pat!r}]" if grep_pat is not None else ""
                    print(
                        f"{self.st.bold_cyan('[watch #0]')} {self.st.bold(layout.name)} ({layout.size} B){flt_s} @ "
                        f"{self.st.cyan(f'{va:#x}')} ({self.st.yellow(self.syms.format_va(va))}):"
                    )
                    for fld, val_s in decoded:
                        print(
                            f"  +{fld.offset:#05x}  {self.st.dim(f'{fld.type_name:<18s}')} "
                            f"{self.st.yellow(f'{fld.name:<24s}')} = {self.st.cyan(val_s)}"
                        )
                        prev_vals[fld.name] = val_s
                elif diffs:
                    changed = [
                        (fld, prev_vals.get(fld.name, ""), val_s)
                        for fld, val_s in decoded
                        if prev_vals.get(fld.name) != val_s
                    ]
                    if changed:
                        print(f"{self.st.bold_yellow(f'[watch #{it}]')} {layout.name} ({len(changed)} field(s) changed):")
                        for fld, old_s, new_s in changed:
                            print(
                                f"  +{fld.offset:#05x}  {self.st.yellow(fld.name)}: "
                                f"{old_s} -> {self.st.bold_green(new_s)}"
                            )
                            prev_vals[fld.name] = new_s
            return

        read_len = length if length is not None else 16
        for it, _ts, data, diffs in self.client.watch_memory(va, read_len, interval=interval, count=count):
            if it == 0:
                print(f"{self.st.bold_cyan('[watch #0]')} {self.st.cyan(f'{va:#x}')} ({self.st.yellow(self.syms.format_va(va))}):")
                self._print_hexdump(va, data)
            elif diffs:
                print(f"{self.st.bold_yellow(f'[watch #{it}]')} {len(diffs)} change(s):")
                for off, old_b, new_b in diffs:
                    print(
                        f"  +{off:#04x} ({self.st.cyan(f'{va + off:#x}')}): "
                        f"{old_b.hex()} -> {self.st.bold_green(new_b.hex())}"
                    )

    complete_watch = complete_va_or_sym

    # ---- RTOS, Logs & Blackbox ----
    def do_tasks(self, arg: str) -> None:
        """List RTOS tasks: tasks [limit=30] (0=all) [--grep <pat>] [--core <0..2>] [--stat <hex>]"""
        toks = self._split(arg)
        limit: int | None = None
        grep_pat: str | None = None
        core_flt: int | None = None
        stat_flt: int | None = None
        i = 0
        while i < len(toks):
            t = toks[i]
            if t == "--grep" and i + 1 < len(toks):
                grep_pat = toks[i + 1].lower()
                i += 2
            elif t == "--core" and i + 1 < len(toks):
                core_flt = int(toks[i + 1], 0)
                i += 2
            elif t == "--stat" and i + 1 < len(toks):
                stat_flt = int(toks[i + 1], 0)
                i += 2
            elif t.startswith("-"):
                raise ValueError(f"Unknown option: {t}")
            else:
                limit = int(t, 0)
                i += 1
        filtered = grep_pat is not None or core_flt is not None or stat_flt is not None
        if limit is None:
            limit = 0 if filtered else 30
        all_tasks = self.client.read_tasks(limit=limit if limit > 0 else None)
        tasks = []
        for t in all_tasks:
            if core_flt is not None and t.core != core_flt:
                continue
            if stat_flt is not None and t.tstat != stat_flt:
                continue
            if grep_pat is not None:
                ent_sym = self.syms.format_va(t.entry)
                hay = f"{t.tid} {t.name} {t.entry:#010x} {ent_sym}".lower()
                if grep_pat not in hay:
                    continue
            tasks.append(t)
        hdr = f"{'TID':<5s} {'NAME':<14s} {'STAT':<6s} {'PRI':<5s} {'CORE':<5s} {'ENTRY':<28s} {'STACK':<14s} {'SIZE':<7s}"
        print(self.st.bold_cyan(hdr))
        if self.st.enabled:
            print(self._hr(len(hdr)))
        for t in tasks:
            ent_plain = f"{t.entry:#010x} ({self.syms.format_va(t.entry)})"
            pad = " " * max(1, 29 - len(ent_plain))
            print(
                f"{self.st.cyan(f'{t.tid:<5d}')} {self.st.bold(f'{t.name:<14s}')} {t.tstat:#04x}   "
                f"{t.prio:<5d} {t.core:<5d} "
                f"{self.st.yellow(ent_plain)}{pad}{t.stack_va:#012x}   {t.stack_size:<7d}"
            )
        if filtered:
            print(f"\n{len(tasks)} matching task(s) (scanned {len(all_tasks)})")
        else:
            print(f"\n{len(tasks)} live task(s)")

    def do_stack(self, arg: str) -> None:
        """Inspect task stack watermark and symbolic backtrace (alias: bt): stack <tid>"""
        toks = self._split(arg)
        if not toks:
            raise ValueError("Usage: stack <tid>  (alias: bt <tid>)")
        info = self.client.read_task_stack(int(toks[0], 0))
        t = info.task
        print(
            f"{self.st.bold_cyan(f'Task {t.tid}')} ({self.st.bold(t.name)}): prio={t.prio} core={t.core} stat={t.tstat:#04x} "
            f"stack={t.stack_va:#012x} ({t.stack_size} B)"
        )
        print(
            f"  saved_sp={self.st.cyan(f'{info.saved_sp:#012x}')} saved_pc={self.st.cyan(f'{info.saved_pc:#010x}')} "
            f"({self.st.yellow(self.syms.format_va_loc(info.saved_pc))}) "
            f"used={info.used_bytes} B high_water={info.high_water_bytes} B"
        )
        if info.backtrace:
            print(f"  {self.st.bold('backtrace:')}")
            for idx, pc in enumerate(info.backtrace):
                print(f"    #{idx}: {self.st.cyan(f'{pc:#010x}')}  {self.st.yellow(self.syms.format_va_loc(pc))}")
        else:
            print("  backtrace: (no frame-pointer chain found)")

    do_bt = do_stack

    def do_log(self, arg: str) -> None:
        """Read rtos_printf & [FX] debug log snapshot or stream: log [-f|--follow] [--max-bytes 3800] [--grep <pat>] [--exclude <pat>]"""
        toks = self._split(arg)
        follow = False
        max_b = 3800
        grep_pat: str | None = None
        excl_pat: str | None = None
        i = 0
        while i < len(toks):
            t = toks[i]
            if t in ("-f", "--follow"):
                follow = True
                i += 1
            elif t == "--max-bytes" and i + 1 < len(toks):
                max_b = int(toks[i + 1], 0)
                i += 2
            elif t == "--grep" and i + 1 < len(toks):
                grep_pat = toks[i + 1].lower()
                i += 2
            elif t == "--exclude" and i + 1 < len(toks):
                excl_pat = toks[i + 1].lower()
                i += 2
            else:
                raise ValueError(f"Unknown option: {t}")

        if grep_pat is None and excl_pat is None:
            for chunk in self.client.log_stream(follow=follow, max_bytes=max_b):
                if chunk.text:
                    sys.stdout.write(chunk.text)
                    sys.stdout.flush()
            if not follow:
                print()
            return

        def _emit_line(line: str) -> None:
            low = line.lower()
            if grep_pat is not None and grep_pat not in low:
                return
            if excl_pat is not None and excl_pat in low:
                return
            sys.stdout.write(line)
            sys.stdout.flush()

        pending = ""
        for chunk in self.client.log_stream(follow=follow, max_bytes=max_b):
            if not chunk.text:
                continue
            buf = pending + chunk.text
            lines = buf.splitlines(keepends=True)
            if lines and not lines[-1].endswith("\n"):
                pending = lines.pop()
            else:
                pending = ""
            for ln in lines:
                _emit_line(ln)
        if pending:
            _emit_line(pending + "\n")

    def do_crash(self, arg: str) -> None:
        """Inspect VBAR_EL1 status and Crash Blackbox: crash [--clear] [--json]"""
        toks = self._split(arg)
        clear = "--clear" in toks
        as_json = "--json" in toks
        cd = self.client.crash_dump(clear=clear)
        if as_json:
            print(json.dumps({**cd.__dict__, "stack_dump": cd.stack_dump.hex()}, indent=2))
            return
        faults_s = self.st.bold_red(str(cd.probe_fault_total)) if cd.probe_fault_total else self.st.green("0")
        valid_s = self.st.bold_red("True") if cd.crash_valid else self.st.green("False")
        print(
            f"{self.st.bold('VBAR_EL1:')} active={self.st.cyan(f'{cd.vbar_active_va:#010x}')} "
            f"installed_mask={self.st.cyan(f'{cd.vbar_installed_mask:#x}')} "
            f"probe_faults={faults_s}"
        )
        print(f"{self.st.bold('Blackbox:')} valid={valid_s} count={cd.crash_count} cpu={cd.crash_cpu} stack={cd.stack_valid}B")
        if cd.crash_valid:
            print(
                f"  ELR={self.st.bold_red(f'{cd.elr_el1:#010x}')} ({self.st.yellow(self.syms.format_va_loc(cd.elr_el1))}) "
                f"FAR={cd.far_el1:#018x} ESR={cd.esr_el1:#018x}"
            )

    # ---- Hardware Breakpoints (DBGBVR0..5) & Watchpoints (DBGWVR0..3) ----
    def do_bp(self, arg: str) -> None:
        """Hardware execution breakpoints (6 slots): bp set <va|sym> [--slot 0..5] [--once] [--count-only] [--skip N] | bp clear [0..5|all] [--reset-hits] | bp list | bp snap"""
        toks = self._split(arg)
        if not toks or toks[0] in ("list", "snap", "read"):
            st = self.client.dbg_snap()
            print(
                f"{self.st.bold_cyan('HW Breakpoints/Snap:')} active_mask={self.st.cyan(f'{st.active_mask:#x}')} "
                f"synced_cpus={self.st.cyan(f'{st.synced_cpu_mask:#x}')} "
                f"hit_seq={st.hit_seq} step_total={st.step_total}"
            )
            for s in st.bp_slots:
                if s.enabled or s.addr:
                    tag = self.st.bold_green("ON ") if s.enabled else self.st.dim("OFF")
                    line = (
                        f"  [BP#{s.slot}] en={int(s.enabled)} addr={self.st.cyan(f'{s.addr:#010x}')} "
                        f"({self.st.yellow(self.syms.format_va(s.addr))}) BCR={s.bcr:#010x}"
                    )
                    if self.st.enabled:
                        line = (
                            f"  [{tag}] {self.st.bold(f'BP#{s.slot}')}  "
                            f"{self.st.cyan(f'{s.addr:#010x}')} ({self.st.yellow(self.syms.format_va(s.addr))})  "
                            f"BCR={s.bcr:#010x}"
                        )
                    print(line)
            if st.snap is not None:
                sn = st.snap
                kind = "BP" if sn.is_breakpoint else ("WP-W" if sn.is_write else "WP-R")
                kind_s = self.st.magenta(kind) if sn.is_breakpoint else (self.st.bold_yellow(kind) if sn.is_write else self.st.cyan(kind))
                print(
                    f"  {self.st.bold(f'Latest Full Snapshot #{sn.seq}')} [{kind_s}] cpu={sn.cpu_id} "
                    f"PC={self.st.bold_cyan(f'{sn.elr_el1:#010x}')} ({self.st.yellow(self.syms.format_va_loc(sn.elr_el1))}) "
                    f"FAR={self.st.cyan(f'{sn.far_el1:#012x}')} SP={self.st.cyan(f'{sn.sp:#012x}')} "
                    f"SPSR={sn.spsr_el1:#010x} tpidr={sn.tpidr_el1:#012x}"
                )
                for i in range(0, 31, 4):
                    cells: list[str] = []
                    for j in range(i, min(i + 4, 31)):
                        v = sn.regs[j]
                        if self.st.enabled:
                            rn = self.st.bold_yellow(f"x{j:<2d}") if j in (29, 30) else f"x{j:<2d}"
                            rv = self.st.dim(f"{v:016x}") if v == 0 else self.st.cyan(f"{v:016x}")
                            cells.append(f"{rn}={rv}")
                        else:
                            cells.append(f"x{j:<2d}={v:016x}")
                    print("    " + " ".join(cells))
            return
        act = toks[0]
        if act == "set" and len(toks) >= 2:
            addr = self.syms.resolve(toks[1])
            slot = 0
            once = "--once" in toks
            count_only = "--count-only" in toks
            skip_hits = 0
            if "--slot" in toks:
                slot = int(toks[toks.index("--slot") + 1], 0)
            elif len(toks) >= 3 and not toks[2].startswith("-"):
                slot = int(toks[2], 0)
            if "--skip" in toks:
                skip_hits = int(toks[toks.index("--skip") + 1], 0)
            am, hs, sm = self._with_write(
                lambda: self.client.bp_set(addr, slot=slot, once=once, count_only=count_only, skip_hits=skip_hits)
            )
            mode_tags = [t for t, f in (("once", once), ("count-only", count_only)) if f]
            if skip_hits:
                mode_tags.append(f"skip={skip_hits}")
            tag_s = f" [{', '.join(mode_tags)}]" if mode_tags else ""
            self._ok(
                f"Armed BP#{slot} at {self.st.cyan(f'{addr:#010x}')} ({self.st.yellow(self.syms.format_va_loc(addr))}){tag_s}: "
                f"active_mask={am:#x} synced_cpus={sm:#x} hit_seq={hs}"
            )
        elif act == "clear":
            tgt = toks[1] if len(toks) >= 2 and not toks[1].startswith("-") else "all"
            slot = 0xFFFFFFFF if tgt == "all" else int(tgt, 0)
            rst = "--reset-hits" in toks
            am, hs, sm = self._with_write(lambda: self.client.bp_clear(slot, reset_hits=rst))
            self._ok(f"Cleared BP ({tgt}): active_mask={am:#x} synced_cpus={sm:#x} hit_seq={hs}")
        else:
            raise ValueError("Usage: bp set <va|sym> [--slot 0..5] | bp clear [0..5|all] [--reset-hits] | bp list | bp snap")

    def complete_bp(self, text: str, line: str, *_args: Any) -> list[str]:
        parts = line.split()
        if len(parts) <= 1 or (len(parts) == 2 and not line.endswith(" ")):
            return [c for c in ("set", "clear", "list", "snap") if c.startswith(text)]
        if len(parts) >= 2 and parts[1] == "set":
            return self.syms.complete_names(text)
        return []

    def do_wp(self, arg: str) -> None:
        """Hardware watchpoints (4 slots): wp set <va|sym> [--width 1|2|4|8] [--mode write|read|rw] [--slot 0..3] [--once] [--count-only] [--skip N] | wp clear [0..3|all] [--reset-hits] | wp read|list"""
        toks = self._split(arg)
        if not toks or toks[0] in ("read", "list"):
            st = self.client.wp_read()
            print(
                f"{self.st.bold_cyan('Watchpoints:')} active_mask={self.st.cyan(f'{st.active_mask:#x}')} "
                f"synced_cpus={self.st.cyan(f'{st.synced_cpu_mask:#x}')} "
                f"hit_seq={st.hit_seq} step_rearms={st.step_total} retained={len(st.hits)}"
            )
            for s in st.slots:
                if s.enabled or s.addr:
                    mstr = {1: "R", 2: "W", 3: "RW"}.get(s.mode, str(s.mode))
                    if self.st.enabled:
                        tag = self.st.bold_green("ON ") if s.enabled else self.st.dim("OFF")
                        print(
                            f"  [{tag}] {self.st.bold(f'WP#{s.slot}')}  {self.st.cyan(f'{s.addr:#012x}')} "
                            f"({s.width}B {self.st.yellow(mstr)})  WCR={s.wcr:#010x}"
                        )
                    else:
                        print(f"  [WP#{s.slot}] en={int(s.enabled)} addr={s.addr:#012x} ({s.width}B {mstr}) WCR={s.wcr:#010x}")
            for h in st.hits:
                kind = format_wp_hit_kind(h.esr_el1, h.is_write)
                kind_s = (
                    self.st.magenta(f"{kind:<2s}")
                    if kind == "BP"
                    else (self.st.bold_yellow(f"{kind:<2s}") if h.is_write else self.st.cyan(f"{kind:<2s}"))
                )
                print(
                    f"  #{h.seq:<4d} cpu={h.cpu_id} {kind_s} "
                    f"PC={self.st.cyan(f'{h.elr_el1:#010x}')} ({self.st.yellow(self.syms.format_va_loc(h.elr_el1))}) "
                    f"LR={h.lr:#010x} FAR={self.st.cyan(f'{h.far_el1:#012x}')} "
                    f"x0={h.x0:#018x}"
                )
            return
        act = toks[0]
        if act == "set" and len(toks) >= 2:
            addr = self.syms.resolve(toks[1])
            width, mode, slot = 4, "write", 0
            once = "--once" in toks
            count_only = "--count-only" in toks
            skip_hits = 0
            if "--width" in toks:
                width = int(toks[toks.index("--width") + 1], 0)
            if "--mode" in toks:
                mode = toks[toks.index("--mode") + 1]
            if "--slot" in toks:
                slot = int(toks[toks.index("--slot") + 1], 0)
            if "--skip" in toks:
                skip_hits = int(toks[toks.index("--skip") + 1], 0)
            am, hs, sm = self._with_write(
                lambda: self.client.wp_set(
                    addr, width=width, mode=mode, slot=slot, once=once, count_only=count_only, skip_hits=skip_hits
                )
            )
            mode_tags = [t for t, f in (("once", once), ("count-only", count_only)) if f]
            if skip_hits:
                mode_tags.append(f"skip={skip_hits}")
            tag_s = f" [{', '.join(mode_tags)}]" if mode_tags else ""
            self._ok(
                f"Armed WP#{slot} at {self.st.cyan(f'{addr:#012x}')} ({width}B {mode}){tag_s}: "
                f"active_mask={am:#x} synced_cpus={sm:#x} hit_seq={hs}"
            )
        elif act == "clear":
            tgt = toks[1] if len(toks) >= 2 and not toks[1].startswith("-") else "all"
            slot = 0xFFFFFFFF if tgt == "all" else int(tgt, 0)
            rst = "--reset-hits" in toks
            am, hs, sm = self._with_write(lambda: self.client.wp_clear(slot, reset_hits=rst))
            self._ok(f"Cleared WP ({tgt}): active_mask={am:#x} synced_cpus={sm:#x} hit_seq={hs}")
        else:
            raise ValueError("Usage: wp set <va|sym> [--width 4] [--mode write|read|rw] [--slot 0..3] | wp clear [0..3|all] [--reset-hits] | wp read")

    def complete_wp(self, text: str, line: str, *_args: Any) -> list[str]:
        parts = line.split()
        if len(parts) <= 1 or (len(parts) == 2 and not line.endswith(" ")):
            return [c for c in ("set", "clear", "read", "list") if c.startswith(text)]
        if len(parts) >= 2 and parts[1] == "set":
            return self.syms.complete_names(text)
        return []

    # ---- Observer & Hot-Probe ----
    def do_probe(self, arg: str) -> None:
        """Hot-Probes: probe list | probe attach <va|sym> [orig_insn] [--count-only] [--skip N] [--x0-eq V|--x0-ne V] [--no-auto-detach] | probe detach <id|all>"""
        toks = self._split(arg)
        if not toks or toks[0] == "list":
            pl = self.client.probe_list()
            print(
                f"{self.st.bold_cyan('Hot-Probes:')} active={self.st.bold_green(str(pl.active_count)) if pl.active_count else '0'}/{pl.slot_count} "
                f"(attach={pl.attach_total}, detach={pl.detach_total})"
            )
            for s in pl.slots:
                if s.active or s.hit_count:
                    kind = "BL" if s.is_link else "B "
                    if self.st.enabled:
                        dot = self.st.bold_green("●") if s.active else self.st.dim("○")
                        print(
                            f"  {dot} [{s.probe_id:2d}] {self.st.bold(kind)} {self.st.cyan(f'{s.callsite_va:#010x}')} "
                            f"({self.st.yellow(self.syms.format_va(s.callsite_va))}) -> {s.orig_target:#010x} "
                            f"hits={self.st.bold_green(str(s.hit_count)) if s.hit_count else '0'}"
                        )
                    else:
                        print(
                            f"  [{s.probe_id:2d}] active={int(s.active)} {kind} {s.callsite_va:#010x} "
                            f"({self.syms.format_va(s.callsite_va)}) -> {s.orig_target:#010x} hits={s.hit_count}"
                        )
            return
        if toks[0] == "attach" and len(toks) >= 2:
            va = self.syms.resolve(toks[1])
            if len(toks) >= 3 and not toks[2].startswith("-"):
                orig = int(toks[2], 0)
            else:
                orig = struct.unpack("<I", self.client.mem_read(va, 4, width=4))[0]
            auto_det = "--no-auto-detach" not in toks
            count_only = "--count-only" in toks
            skip_hits = int(toks[toks.index("--skip") + 1], 0) if "--skip" in toks else 0
            x0_eq = int(toks[toks.index("--x0-eq") + 1], 0) if "--x0-eq" in toks else None
            x0_ne = int(toks[toks.index("--x0-ne") + 1], 0) if "--x0-ne" in toks else None
            res = self._with_write(
                lambda: self.client.probe_attach(
                    va, orig, auto_detach=auto_det, count_only=count_only, skip_hits=skip_hits, x0_eq=x0_eq, x0_ne=x0_ne
                )
            )
            ftags: list[str] = []
            if count_only:
                ftags.append("count-only")
            if skip_hits:
                ftags.append(f"skip={skip_hits}")
            if x0_eq is not None:
                ftags.append(f"x0=={x0_eq:#x}")
            if x0_ne is not None:
                ftags.append(f"x0!={x0_ne:#x}")
            tag_s = f" [{', '.join(ftags)}]" if ftags else ""
            self._ok(
                f"Attached probe #{res.probe_id} at {self.st.cyan(f'{va:#010x}')} "
                f"(insn {res.orig_insn:#010x} -> {res.patched_insn:#010x}){tag_s}"
            )
        elif toks[0] == "detach" and len(toks) >= 2:
            pid = 0xFFFFFFFF if toks[1] == "all" else int(toks[1], 0)
            det, rem = self._with_write(lambda: self.client.probe_detach(pid))
            self._ok(f"Detached {det} probe(s), remaining={rem}")
        else:
            raise ValueError("Usage: probe list | probe attach <va|sym> [orig_insn] | probe detach <id|all>")

    def complete_probe(self, text: str, line: str, *_args: Any) -> list[str]:
        parts = line.split()
        if len(parts) <= 1 or (len(parts) == 2 and not line.endswith(" ")):
            return [c for c in ("list", "attach", "detach") if c.startswith(text)]
        if len(parts) >= 2 and parts[1] == "attach":
            return self.syms.complete_names(text)
        return []

    def _print_trace_status(self, ts: Any, *, as_json: bool) -> None:
        if as_json or not self.st.enabled:
            print(json.dumps(ts.__dict__, indent=2))
            return
        run_s = self.st.bold_green("RUNNING") if ts.running else "STOPPED"
        drop_s = self.st.bold_yellow(str(ts.dropped_events)) if ts.dropped_events else self.st.green("0")
        print(
            f"{self.st.bold_cyan('EventTrace:')} state={run_s}  "
            f"events={self.st.cyan(str(ts.write_seq))}/{ts.capacity}  dropped={drop_s}  "
            f"cntfrq={ts.cntfrq_el0:,} Hz  probes={ts.probe_mask:#06x}"
        )

    def do_trace(self, arg: str) -> None:
        """EventTrace: trace [status]|start|stop|reset|dump [--slots 5,53,68 (default: all)] [--probes 0xffff] [--duration 0.5] [--out file.json] [--json]"""
        toks = self._split(arg)
        act = toks[0] if toks else "status"
        as_json = "--json" in toks
        if act == "status":
            self._print_trace_status(self.client.trace_status(), as_json=as_json)
            return
        if act == "start":
            slot_mask = (1 << 128) - 1
            probe_mask = 0xFFFF
            if "--slots" in toks:
                slot_mask = 0
                for s in toks[toks.index("--slots") + 1].split(","):
                    if s.strip():
                        slot_mask |= 1 << int(s.strip(), 0)
            if "--probes" in toks:
                probe_mask = int(toks[toks.index("--probes") + 1], 0)
            self._print_trace_status(self.client.trace_start(slot_mask=slot_mask, probe_mask=probe_mask), as_json=as_json)
            return
        if act == "stop":
            self._print_trace_status(self.client.trace_stop(), as_json=as_json)
            return
        if act == "reset":
            self._print_trace_status(self.client.trace_reset(), as_json=as_json)
            return
        if act == "dump":
            dur: float | None = None
            out_path: str | None = None
            slot_mask = (1 << 128) - 1
            probe_mask = 0xFFFF
            if "--duration" in toks:
                dur = float(toks[toks.index("--duration") + 1])
            elif len(toks) >= 2 and not toks[1].startswith("-"):
                dur = float(toks[1])
            if "--out" in toks:
                out_path = toks[toks.index("--out") + 1]
            if "--slots" in toks:
                slot_mask = 0
                for s in toks[toks.index("--slots") + 1].split(","):
                    if s.strip():
                        slot_mask |= 1 << int(s.strip(), 0)
            if "--probes" in toks:
                probe_mask = int(toks[toks.index("--probes") + 1], 0)
            if dur is not None and dur > 0:
                self.client.trace_start(slot_mask=slot_mask, probe_mask=probe_mask)
                time.sleep(dur)
                self.client.trace_stop()
            evs, lc, sha = self.client.trace_drain()
            slot_names = {sid: s.name for sid, s in LOADER_SLOT_BY_ID.items()}
            analysis = reconstruct_call_tree(evs, cntfrq_el0=lc.cntfrq_el0, slot_names=slot_names)
            if out_path:
                payload = {
                    "raw_sha256": sha,
                    "dropped_events": lc.dropped_events,
                    "cntfrq_el0": lc.cntfrq_el0,
                    "analysis": analysis,
                    "events": [e.__dict__ for e in evs],
                }
                Path(out_path).write_text(json.dumps(payload, indent=2), encoding="utf-8")
                self._ok(f"Wrote {len(evs)} events to {out_path} (paired={analysis['paired_calls']}, sha256={sha[:16]}...)")
                return
            paired_cnt = analysis["paired_calls"]
            print(
                f"{self.st.bold_cyan('Captured')} {self.st.bold(str(len(evs)))} events "
                f"(dropped={lc.dropped_events}, paired={paired_cnt}, sha={sha[:12]})"
            )
            if self.st.enabled and analysis["slot_stats"]:
                hdr = f"  {'SLOT / PROBE':<26s} {'EVENTS':>7s} {'PAIRED':>7s} {'MIN us':>9s} {'AVG us':>9s} {'P95 us':>9s} {'MAX us':>9s}"
                print(self.st.bold_cyan(hdr))
                print("  " + self._hr(len(hdr) - 2))
                for sname, st in analysis["slot_stats"].items():
                    ev_n = st.get("events", 0)
                    pr_n = st.get("paired_calls", 0)
                    if "avg_us" in st:
                        min_s = f"{st['min_us']:9.2f}"
                        avg_s = f"{st['avg_us']:9.2f}"
                        p95_s = f"{st['p95_us']:9.2f}"
                        max_v = st["max_us"]
                        max_s = self.st.bold_yellow(f"{max_v:9.2f}") if max_v >= 100.0 else f"{max_v:9.2f}"
                    else:
                        min_s = avg_s = p95_s = max_s = self.st.dim(f"{'-':>9s}")
                    print(f"  {self.st.yellow(f'{sname:<26s}')} {ev_n:7d} {pr_n:7d} {min_s} {avg_s} {p95_s} {max_s}")
            else:
                for sname, st in analysis["slot_stats"].items():
                    print(f"  {sname:<26s}: {st}")
            return
        raise ValueError("Usage: trace status|start|stop|reset|dump [--duration 0.5] [--out file.json]")

    def complete_trace(self, text: str, line: str, *_args: Any) -> list[str]:
        parts = line.split()
        if len(parts) <= 1 or (len(parts) == 2 and not line.endswith(" ")):
            return [c for c in ("status", "start", "stop", "reset", "dump") if c.startswith(text)]
        return []

    def do_sample(self, arg: str) -> None:
        """Capture LiveView FrameSample ROI: sample [x,y,w,h|--roi x,y,w,h|status|cancel] [--no-uv] [--out roi.bin] [--meta meta.json]"""
        toks = self._split(arg)
        if toks and toks[0] in ("status", "cancel"):
            op = OBS_SAMPLE_OP_STATUS if toks[0] == "status" else OBS_SAMPLE_OP_CANCEL
            hdr = self.client.sample_arm(op=op)
            print(json.dumps(hdr.to_dict(), indent=2))
            return
        roi_str = "0,0,64,64"
        if toks and not toks[0].startswith("-"):
            roi_str = toks[0]
        elif "--roi" in toks:
            roi_str = toks[toks.index("--roi") + 1]
        roi = [int(x, 0) for x in roi_str.split(",")]
        include_uv = "--no-uv" not in toks
        smp = self.client.sample_capture(roi_x=roi[0], roi_y=roi[1], roi_w=roi[2], roi_h=roi[3], include_uv=include_uv)
        meta = {**smp.header.to_dict(), "crc32_ok": smp.crc32_ok, "sha256": smp.sha256}
        if "--out" in toks:
            out_p = Path(toks[toks.index("--out") + 1])
            out_p.write_bytes(smp.data)
            self._ok(f"Wrote {len(smp.data):,} B ROI -> {out_p}")
        if "--meta" in toks:
            meta_p = Path(toks[toks.index("--meta") + 1])
            meta_p.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        print(json.dumps({**meta, "sha256": smp.sha256[:16]}, indent=2))

    def complete_sample(self, text: str, line: str, *_args: Any) -> list[str]:
        parts = line.split()
        if len(parts) <= 1 or (len(parts) == 2 and not line.endswith(" ")):
            return [c for c in ("status", "cancel") if c.startswith(text)]
        return []
