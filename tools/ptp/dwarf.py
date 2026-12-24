"""Host-side DWARF symbolization (`llvm-symbolizer`) and struct layout decoder (`llvm-dwarfdump`).

Reads the `debug_info` section map emitted in `--profile debug` `patch_manifest.json`
pointing to retained `debug_objs/*.o` ET_REL objects. Zero target-side footprint and
silent graceful degradation when DWARF objects or LLVM tools are absent.
"""
from __future__ import annotations

import bisect
import json
import re
import shutil
import struct
import subprocess
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class DebugSection:
    va_start: int
    va_end: int
    section: str
    obj_path: Path
    source: str


@dataclass(frozen=True)
class SourceLocation:
    func: str
    file: str
    line: int
    inlined_in: str = ""

    def format_short(self) -> str:
        loc = f"{self.file}:{self.line}" if self.line > 0 else self.file
        if self.inlined_in and self.inlined_in != self.func:
            return f"{self.func} inlined in {self.inlined_in} ({loc})"
        return f"{self.func} ({loc})" if self.func else loc


@dataclass(frozen=True)
class StructField:
    name: str
    type_name: str
    offset: int
    size: int


@dataclass(frozen=True)
class StructLayout:
    name: str
    size: int
    fields: tuple[StructField, ...]


def _shorten_path(raw: str) -> str:
    if not raw or raw == "??":
        return ""
    p = Path(raw)
    try:
        return str(p.resolve().relative_to(ROOT))
    except Exception:
        return p.name


def _find_tool(*candidates: str) -> str | None:
    for name in candidates:
        found = shutil.which(name)
        if found:
            return found
    return None


class DwarfResolver:
    """Lazy, cached PC -> `file:line` symbolizer and DWARF struct layout resolver."""

    def __init__(self) -> None:
        self._sections: list[DebugSection] = []
        self._starts: list[int] = []
        self._obj_paths: list[Path] = []
        self._sym_cache: dict[int, SourceLocation | None] = {}
        self._struct_cache: dict[str, StructLayout | None] = {}
        self._symbolizer = _find_tool("llvm-symbolizer-21", "llvm-symbolizer")
        self._dwarfdump = _find_tool("llvm-dwarfdump-21", "llvm-dwarfdump")

    @property
    def has_debug_info(self) -> bool:
        return bool(self._sections or self._obj_paths)

    def load_from_manifest(self, manifest_path: Path, doc: dict) -> int:
        dbg = doc.get("debug_info")
        if not isinstance(dbg, dict):
            return 0
        # Replace any prior WL.PATCH debug_info so an explicit manifest never mixes stale .o files
        self._sections.clear()
        self._starts.clear()
        self._obj_paths.clear()
        self._sym_cache.clear()
        self._struct_cache.clear()
        base_dir = manifest_path.parent
        secs = dbg.get("sections")
        added = 0
        seen_objs: set[Path] = set()
        if isinstance(secs, list):
            for rec in secs:
                if not isinstance(rec, dict):
                    continue
                obj_rel = rec.get("obj")
                if not isinstance(obj_rel, str):
                    continue
                obj_p = (base_dir / obj_rel).resolve()
                if not obj_p.is_file():
                    continue
                va_s = int(rec["va_start"], 0) if isinstance(rec["va_start"], str) else int(rec["va_start"])
                va_e = int(rec["va_end"], 0) if isinstance(rec["va_end"], str) else int(rec["va_end"])
                if va_e <= va_s:
                    continue
                self._sections.append(
                    DebugSection(
                        va_start=va_s,
                        va_end=va_e,
                        section=str(rec.get("section", ".text")),
                        obj_path=obj_p,
                        source=str(rec.get("source", "")),
                    )
                )
                if obj_p not in seen_objs:
                    seen_objs.add(obj_p)
                    self._obj_paths.append(obj_p)
                added += 1
        objs_dir_rel = dbg.get("objs_dir")
        if isinstance(objs_dir_rel, str):
            objs_dir = (base_dir / objs_dir_rel).resolve()
            if objs_dir.is_dir():
                for obj_p in sorted(objs_dir.glob("*.o")):
                    rp = obj_p.resolve()
                    if rp not in seen_objs:
                        seen_objs.add(rp)
                        self._obj_paths.append(rp)
        self._sections.sort(key=lambda s: s.va_start)
        self._starts = [s.va_start for s in self._sections]
        self._sym_cache.clear()
        return added

    def find_section(self, va: int) -> DebugSection | None:
        if not self._starts:
            return None
        idx = bisect.bisect_right(self._starts, va) - 1
        if idx >= 0:
            sec = self._sections[idx]
            if sec.va_start <= va < sec.va_end:
                return sec
        return None

    def symbolize(self, va: int) -> SourceLocation | None:
        if va in self._sym_cache:
            return self._sym_cache[va]
        sec = self.find_section(va)
        if sec is None or not self._symbolizer:
            self._sym_cache[va] = None
            return None
        rel_off = va - sec.va_start
        try:
            res = subprocess.run(
                [self._symbolizer, "--output-style=JSON", "-e", str(sec.obj_path), f"{rel_off:#x}"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if res.returncode != 0 or not res.stdout.strip():
                self._sym_cache[va] = None
                return None
            payload = json.loads(res.stdout)
            if isinstance(payload, list) and payload:
                entry = payload[0]
            elif isinstance(payload, dict):
                entry = payload
            else:
                self._sym_cache[va] = None
                return None
            frames = entry.get("Symbol") or []
            if not frames:
                self._sym_cache[va] = None
                return None
            top = frames[0]
            func = str(top.get("FunctionName") or "")
            if func == "??":
                func = ""
            fname = _shorten_path(str(top.get("FileName") or ""))
            line = int(top.get("Line") or 0)
            inlined_in = ""
            if len(frames) > 1:
                outer = str(frames[-1].get("FunctionName") or "")
                if outer and outer != "??":
                    inlined_in = outer
            loc = SourceLocation(func=func, file=fname, line=line, inlined_in=inlined_in) if (func or fname) else None
            self._sym_cache[va] = loc
            return loc
        except Exception:
            self._sym_cache[va] = None
            return None

    def resolve_struct(self, type_name: str) -> StructLayout | None:
        """Resolve a C struct or typedef layout directly from compiler DWARF in `debug_objs/*.o`."""
        key = type_name.strip()
        if key.startswith("struct "):
            key = key[len("struct ") :].strip()
        if key in self._struct_cache:
            return self._struct_cache[key]
        if not self._dwarfdump or not self._obj_paths:
            self._struct_cache[key] = None
            return None

        cmd = [self._dwarfdump, f"--name={key}", "--show-children", *(str(p) for p in self._obj_paths)]
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=False)
        except Exception:
            self._struct_cache[key] = None
            return None
        if res.returncode != 0 or not res.stdout:
            self._struct_cache[key] = None
            return None

        layout = _parse_dwarfdump_for_type(res.stdout, key, self._dwarfdump)
        self._struct_cache[key] = layout
        return layout


_FILE_HDR_RE = re.compile(r"^(.+?\.o):\s+file format\b")
_TAG_RE = re.compile(r"^(0x[0-9a-fA-F]+):\s+(DW_TAG_\w+)")
_ATTR_NAME_RE = re.compile(r'DW_AT_name\s+\("([^"]+)"\)')
_ATTR_SIZE_RE = re.compile(r"DW_AT_byte_size\s+\((0x[0-9a-fA-F]+|[0-9]+)\)")
_ATTR_LOC_RE = re.compile(r"DW_AT_data_member_location\s+\((0x[0-9a-fA-F]+|[0-9]+)\)")
_ATTR_TYPE_RE = re.compile(r'DW_AT_type\s+\((0x[0-9a-fA-F]+)\s+"([^"]+)"\)')


def _parse_struct_block(lines: list[str], fallback_name: str) -> StructLayout | None:
    struct_name = fallback_name
    byte_size = 0
    raw_members: list[tuple[str, str, int]] = []

    in_struct = False
    cur_member: dict[str, object] | None = None

    def _flush_member() -> None:
        nonlocal cur_member
        if cur_member is not None and "name" in cur_member and "offset" in cur_member:
            raw_members.append(
                (str(cur_member["name"]), str(cur_member.get("type", "unknown")), int(cur_member["offset"]))
            )
        cur_member = None

    for ln in lines:
        m_tag = _TAG_RE.match(ln.strip())
        if m_tag:
            tag = m_tag.group(2)
            if tag == "DW_TAG_structure_type":
                if in_struct and byte_size > 0 and raw_members:
                    break
                _flush_member()
                in_struct = True
                byte_size = 0
                raw_members = []
            elif tag == "DW_TAG_member" and in_struct:
                _flush_member()
                cur_member = {}
            elif in_struct and tag not in ("DW_TAG_member",):
                _flush_member()
                if byte_size > 0 and raw_members:
                    break
                in_struct = False
            continue
        if not in_struct:
            continue
        if cur_member is None:
            m_nm = _ATTR_NAME_RE.search(ln)
            if m_nm:
                struct_name = m_nm.group(1)
            m_sz = _ATTR_SIZE_RE.search(ln)
            if m_sz:
                byte_size = int(m_sz.group(1), 0)
        else:
            m_nm = _ATTR_NAME_RE.search(ln)
            if m_nm:
                cur_member["name"] = m_nm.group(1)
            m_tp = _ATTR_TYPE_RE.search(ln)
            if m_tp:
                cur_member["type"] = m_tp.group(2)
            m_loc = _ATTR_LOC_RE.search(ln)
            if m_loc:
                cur_member["offset"] = int(m_loc.group(1), 0)
    _flush_member()
    if byte_size <= 0 or not raw_members:
        return None

    fields: list[StructField] = []
    for idx, (fname, tname, off) in enumerate(raw_members):
        next_off = raw_members[idx + 1][2] if idx + 1 < len(raw_members) else byte_size
        span = max(1, next_off - off)
        fsize = min(span, _scalar_type_size(tname) or span)
        fields.append(StructField(name=fname, type_name=tname, offset=off, size=fsize))
    return StructLayout(name=struct_name, size=byte_size, fields=tuple(fields))


def _parse_dwarfdump_for_type(stdout: str, requested_name: str, dwarfdump_bin: str) -> StructLayout | None:
    cur_obj: str | None = None
    cur_lines: list[str] = []
    typedef_target: tuple[str, str] | None = None  # (obj_path, target_die_hex)

    def _try_section(obj_path: str | None, sec_lines: list[str]) -> StructLayout | None:
        nonlocal typedef_target
        layout = _parse_struct_block(sec_lines, requested_name)
        if layout is not None:
            return layout
        if obj_path is not None and typedef_target is None:
            in_td = False
            for ln in sec_lines:
                m_tag = _TAG_RE.match(ln.strip())
                if m_tag:
                    in_td = m_tag.group(2) == "DW_TAG_typedef"
                    continue
                if in_td:
                    m_tp = _ATTR_TYPE_RE.search(ln)
                    if m_tp:
                        typedef_target = (obj_path, m_tp.group(1))
                        break
        return None

    for ln in stdout.splitlines():
        m_hdr = _FILE_HDR_RE.match(ln)
        if m_hdr:
            if cur_lines:
                found = _try_section(cur_obj, cur_lines)
                if found is not None:
                    return found
            cur_obj = m_hdr.group(1)
            cur_lines = []
        else:
            cur_lines.append(ln)
    if cur_lines:
        found = _try_section(cur_obj, cur_lines)
        if found is not None:
            return found

    if typedef_target is not None:
        obj_path, die_hex = typedef_target
        try:
            res = subprocess.run(
                [dwarfdump_bin, f"--debug-info={die_hex}", "--show-children", obj_path],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            if res.returncode == 0 and res.stdout:
                layout = _parse_struct_block(res.stdout.splitlines(), requested_name)
                if layout is not None:
                    return StructLayout(name=requested_name, size=layout.size, fields=layout.fields)
        except Exception:
            return None
    return None


def _scalar_type_size(type_name: str) -> int | None:
    t = type_name.strip()
    if "[" in t:
        return None
    if "*" in t:
        return 8
    base = t.replace("const ", "").replace("volatile ", "").strip()
    sizes = {
        "uint8_t": 1,
        "int8_t": 1,
        "char": 1,
        "unsigned char": 1,
        "signed char": 1,
        "_Bool": 1,
        "bool": 1,
        "uint16_t": 2,
        "int16_t": 2,
        "short": 2,
        "unsigned short": 2,
        "uint32_t": 4,
        "int32_t": 4,
        "int": 4,
        "unsigned int": 4,
        "float": 4,
        "uint64_t": 8,
        "int64_t": 8,
        "long": 8,
        "unsigned long": 8,
        "long long": 8,
        "unsigned long long": 8,
        "size_t": 8,
        "uintptr_t": 8,
        "intptr_t": 8,
        "double": 8,
    }
    return sizes.get(base)


def decode_struct_fields(layout: StructLayout, raw: bytes) -> list[tuple[StructField, str]]:
    """Decode raw bytes according to a DWARF StructLayout into `(field, formatted_value)` pairs."""
    out: list[tuple[StructField, str]] = []
    for f in layout.fields:
        chunk = raw[f.offset : f.offset + f.size]
        if len(chunk) < f.size:
            out.append((f, "<truncated>"))
            continue
        t = f.type_name.strip()
        if "[" in t or _scalar_type_size(t) is None:
            preview = chunk[:16].hex()
            if len(chunk) > 16:
                preview += f"... ({len(chunk)}B)"
            out.append((f, f"[{preview}]"))
        elif f.size == 1:
            v = chunk[0]
            out.append((f, f"{v:#04x} ({v})"))
        elif f.size == 2:
            v = struct.unpack("<H", chunk)[0]
            out.append((f, f"{v:#06x} ({v})"))
        elif f.size == 4:
            if t.startswith("int") and not t.startswith("intptr"):
                sv = struct.unpack("<i", chunk)[0]
                uv = struct.unpack("<I", chunk)[0]
                out.append((f, f"{uv:#010x} ({sv})"))
            else:
                uv = struct.unpack("<I", chunk)[0]
                out.append((f, f"{uv:#010x} ({uv})"))
        elif f.size == 8:
            uv = struct.unpack("<Q", chunk)[0]
            if "*" in t:
                out.append((f, f"{uv:#018x}"))
            elif t.startswith("int64"):
                sv = struct.unpack("<q", chunk)[0]
                out.append((f, f"{uv:#018x} ({sv})"))
            else:
                out.append((f, f"{uv:#018x} ({uv})"))
        else:
            out.append((f, f"[{chunk[:16].hex()}]"))
    return out
