"""Minimal checked AArch64 ELF64 object compiler & relocating linker for Z5 II code caves.

Supports:
- Compiling .c or .S with host clang (--target=aarch64-none-elf -O2 -ffreestanding -fno-pic -c)
- Placing read-only PROGBITS sections (.text, .rodata*) into a target VA cave
- Resolving internal relocations and external firmware symbols named `original_<hex_va>`
"""
from __future__ import annotations

import struct
import subprocess
import tempfile
from pathlib import Path

from .image import require

# Reloc types (ELF AArch64)
R_AARCH64_ABS64 = 257
R_AARCH64_ABS32 = 258
R_AARCH64_PREL32 = 261
R_AARCH64_MOVW_UABS_G0 = 263
R_AARCH64_MOVW_UABS_G0_NC = 264
R_AARCH64_MOVW_UABS_G1 = 265
R_AARCH64_MOVW_UABS_G1_NC = 266
R_AARCH64_MOVW_UABS_G2 = 267
R_AARCH64_MOVW_UABS_G2_NC = 268
R_AARCH64_MOVW_UABS_G3 = 269
R_AARCH64_ADR_PREL_LO21 = 274
R_AARCH64_ADR_PREL_PG_HI21 = 275
R_AARCH64_ADD_ABS_LO12_NC = 277
R_AARCH64_LDST8_ABS_LO12_NC = 278
R_AARCH64_TSTBR14 = 279
R_AARCH64_CONDBR19 = 280
R_AARCH64_JUMP26 = 282
R_AARCH64_CALL26 = 283
R_AARCH64_LDST16_ABS_LO12_NC = 284
R_AARCH64_LDST32_ABS_LO12_NC = 285
R_AARCH64_LDST64_ABS_LO12_NC = 286
R_AARCH64_LDST128_ABS_LO12_NC = 299

_LDST_SHIFTS: dict[int, int] = {
    R_AARCH64_LDST8_ABS_LO12_NC: 0,
    R_AARCH64_LDST16_ABS_LO12_NC: 1,
    R_AARCH64_LDST32_ABS_LO12_NC: 2,
    R_AARCH64_LDST64_ABS_LO12_NC: 3,
    R_AARCH64_LDST128_ABS_LO12_NC: 4,
}
_MOVW_SHIFTS: dict[int, int] = {
    R_AARCH64_MOVW_UABS_G0: 0,
    R_AARCH64_MOVW_UABS_G0_NC: 0,
    R_AARCH64_MOVW_UABS_G1: 16,
    R_AARCH64_MOVW_UABS_G1_NC: 16,
    R_AARCH64_MOVW_UABS_G2: 32,
    R_AARCH64_MOVW_UABS_G2_NC: 32,
    R_AARCH64_MOVW_UABS_G3: 48,
}


def apply_aarch64_reloc(
    out: bytearray,
    buf_off: int,
    p: int,
    r_type: int,
    target_val: int,
    *,
    context: str = "",
) -> None:
    """Apply one checked AArch64 ELF64 RELA relocation in-place."""
    if r_type == R_AARCH64_ABS64:
        struct.pack_into("<Q", out, buf_off, target_val & 0xFFFFFFFFFFFFFFFF)
        return
    if r_type in (R_AARCH64_ABS32, R_AARCH64_PREL32):
        val = (target_val - p) if r_type == R_AARCH64_PREL32 else target_val
        struct.pack_into("<I", out, buf_off, val & 0xFFFFFFFF)
        return

    word = struct.unpack_from("<I", out, buf_off)[0]
    if r_type in (R_AARCH64_JUMP26, R_AARCH64_CALL26):
        d = target_val - p
        require(d % 4 == 0 and -(1 << 27) <= d < (1 << 27), f"Branch relocation out of range at {p:#x}")
        word = (word & 0xFC000000) | ((d // 4) & 0x3FFFFFF)
    elif r_type in (R_AARCH64_ADR_PREL_LO21, R_AARCH64_ADR_PREL_PG_HI21):
        d = (
            (target_val - p)
            if r_type == R_AARCH64_ADR_PREL_LO21
            else (((target_val & ~4095) - (p & ~4095)) >> 12)
        )
        require(-(1 << 20) <= d < (1 << 20), f"ADR/ADRP out of range at {p:#x}{context}")
        word = (word & ~0x60FFFFE0) | ((d & 3) << 29) | (((d >> 2) & 0x7FFFF) << 5)
    elif r_type == R_AARCH64_ADD_ABS_LO12_NC:
        word = (word & ~0x3FFC00) | ((target_val & 0xFFF) << 10)
    elif r_type in _LDST_SHIFTS:
        shift = _LDST_SHIFTS[r_type]
        require(target_val % (1 << shift) == 0, f"Unaligned LDST relocation at {p:#x}")
        word = (word & ~0x3FFC00) | (((target_val & 0xFFF) >> shift) << 10)
    elif r_type == R_AARCH64_CONDBR19:
        d = target_val - p
        require(d % 4 == 0 and -(1 << 20) <= d < (1 << 20), f"CONDBR19 out of range at {p:#x}")
        word = (word & ~(0x7FFFF << 5)) | (((d // 4) & 0x7FFFF) << 5)
    elif r_type == R_AARCH64_TSTBR14:
        d = target_val - p
        require(d % 4 == 0 and -(1 << 15) <= d < (1 << 15), f"TSTBR14 out of range at {p:#x}")
        word = (word & ~(0x3FFF << 5)) | (((d // 4) & 0x3FFF) << 5)
    elif r_type in _MOVW_SHIFTS:
        imm16 = (target_val >> _MOVW_SHIFTS[r_type]) & 0xFFFF
        word = (word & ~(0xFFFF << 5)) | (imm16 << 5)
    else:
        raise ValueError(f"Unsupported AArch64 relocation type{context}: {r_type}")

    struct.pack_into("<I", out, buf_off, word)


def _parse_elf(raw: bytes) -> tuple[list[tuple], bytes, list[dict]]:
    require(raw[:6] == b"\x7fELF\x02\x01", "Not a 64-bit little-endian ELF object")
    e_type, e_machine = struct.unpack_from("<HH", raw, 16)
    require((e_type, e_machine) == (1, 183), f"Expected ET_REL AArch64 ELF, got ({e_type}, {e_machine})")

    shoff = struct.unpack_from("<Q", raw, 40)[0]
    shentsize, shnum, shstrndx = struct.unpack_from("<HHH", raw, 58)
    require(shentsize == 64, "Unexpected section header size")
    sections = [struct.unpack_from("<IIQQQQIIQQ", raw, shoff + i * 64) for i in range(shnum)]
    strtab = raw[sections[shstrndx][4]:sections[shstrndx][4] + sections[shstrndx][5]]

    syms: list[dict] = []
    for s in sections:
        if s[1] != 2:  # SHT_SYMTAB
            continue
        sym_strs = raw[sections[s[6]][4]:sections[s[6]][4] + sections[s[6]][5]]
        for at in range(s[4], s[4] + s[5], s[9]):
            st_name, st_info, st_other, st_shndx, st_val, st_size = struct.unpack_from("<IBBHQQ", raw, at)
            name = sym_strs[st_name:sym_strs.index(0, st_name)].decode()
            syms.append({
                "name": name,
                "bind": st_info >> 4,
                "type": st_info & 0xF,
                "section": st_shndx,
                "val": st_val,
                "size": st_size,
            })
    return sections, strtab, syms


def _sec_name(strtab: bytes, s: tuple) -> str:
    return strtab[s[0]:strtab.index(0, s[0])].decode()


def link_elfs(
    raws: list[bytes],
    cave_va: int,
    limit_va: int,
    *,
    entry: str | None = None,
    external_symbols: dict[str, int] | None = None,
) -> tuple[bytes, dict[str, int], list[dict]]:
    """Link one or more ET_REL AArch64 ELF objects into a read-only code cave."""
    require(len(raws) > 0, "No ELF objects provided")
    ext_syms = dict(external_symbols or {})
    parsed = [_parse_elf(r) for r in raws]

    # Collect all allocatable PROGBITS sections across objects
    all_secs: list[tuple[int, int, tuple, str]] = []
    for obj_idx, (sections, strtab, _syms) in enumerate(parsed):
        for sec_idx, s in enumerate(sections):
            if (s[2] & 2) and s[5] > 0:
                name = _sec_name(strtab, s)
                all_secs.append((obj_idx, sec_idx, s, name))

    all_secs.sort(
        key=lambda item: (
            0 if item[3] == ".text.entry" else (1 if item[3].startswith(".text") else 2),
            item[0],
            item[1],
        )
    )

    out = bytearray()
    placed: dict[tuple[int, int], int] = {}
    for obj_idx, sec_idx, s, name in all_secs:
        sh_type, sh_flags, sh_off, sh_size, sh_align = s[1], s[2], s[4], s[5], s[8]
        require(sh_type == 1 and not (sh_flags & 1), f"Mutable or non-PROGBITS section not allowed: {name}")
        align = max(16, sh_align)
        pad = ((len(out) + align - 1) & -align) - len(out)
        out.extend(bytes(pad))
        placed[(obj_idx, sec_idx)] = cave_va + len(out)
        out.extend(raws[obj_idx][sh_off:sh_off + sh_size])

    require(cave_va + len(out) <= limit_va, f"Linked image ({len(out)}B) exceeds cave limit {limit_va:#x}")

    # Build global defined symbol table (STB_GLOBAL overrides STB_WEAK)
    global_defs: dict[str, tuple[int, int]] = {}  # name -> (va, bind)
    exported: dict[str, int] = {}
    for obj_idx, (_sections, _strtab, syms) in enumerate(parsed):
        for sym in syms:
            if (obj_idx, sym["section"]) in placed and sym["name"] and not sym["name"].startswith("$"):
                va = placed[(obj_idx, sym["section"])] + sym["val"]
                if sym["bind"] == 1:  # STB_GLOBAL (strong)
                    if sym["name"] in global_defs and global_defs[sym["name"]][1] == 1:
                        raise ValueError(f"Duplicate global symbol: {sym['name']}")
                    global_defs[sym["name"]] = (va, 1)
                    exported[sym["name"]] = va
                elif sym["bind"] == 2:  # STB_WEAK
                    if sym["name"] not in global_defs:
                        global_defs[sym["name"]] = (va, 2)
                        exported[sym["name"]] = va
                else:
                    exported.setdefault(sym["name"], va)

    relocations: list[dict] = []
    for obj_idx, (sections, _strtab, syms) in enumerate(parsed):
        raw = raws[obj_idx]
        for s in sections:
            if s[1] != 4 or s[5] == 0:  # SHT_RELA
                continue
            target_sec = s[7]
            if (obj_idx, target_sec) not in placed:
                continue
            for at in range(s[4], s[4] + s[5], s[9]):
                r_off, r_info, r_addend = struct.unpack_from("<QQq", raw, at)
                r_type, r_sym = r_info & 0xFFFFFFFF, r_info >> 32
                sym = syms[r_sym]
                if sym["bind"] == 2 and sym["name"] in global_defs and global_defs[sym["name"]][1] == 1:
                    sym_va = global_defs[sym["name"]][0]
                elif (obj_idx, sym["section"]) in placed:
                    sym_va = placed[(obj_idx, sym["section"])] + sym["val"]
                elif sym["section"] == 0 and sym["name"] in global_defs:
                    sym_va = global_defs[sym["name"]][0]
                elif sym["section"] == 0 and sym["name"] in ext_syms:
                    sym_va = ext_syms[sym["name"]]
                elif sym["section"] == 0 and sym["name"].startswith("original_"):
                    sym_va = int(sym["name"].removeprefix("original_"), 16)
                else:
                    raise ValueError(f"Unresolved external symbol: {sym['name']}")

                p = placed[(obj_idx, target_sec)] + r_off
                target_val = sym_va + r_addend
                buf_off = p - cave_va
                apply_aarch64_reloc(out, buf_off, p, r_type, target_val)
                relocations.append({"va": hex(p), "type": r_type, "symbol": sym["name"], "resolved": hex(target_val)})

    if entry is not None:
        require(entry in exported, f"Entry symbol not found: {entry}")
    return bytes(out), exported, relocations


def link_elf(
    raw: bytes,
    cave_va: int,
    limit_va: int,
    entry: str | None = None,
    external_symbols: dict[str, int] | None = None,
) -> tuple[bytes, dict[str, int], list[dict]]:
    return link_elfs([raw], cave_va, limit_va, entry=entry, external_symbols=external_symbols)


def compile_and_link(
    source_path: Path | list[Path],
    cave_va: int,
    limit_va: int,
    *,
    entry: str | None = None,
    external_symbols: dict[str, int] | None = None,
    include_dirs: list[Path] | None = None,
    compiler: str = "clang",
    extra_flags: list[str] | None = None,
) -> tuple[bytes, dict[str, int], list[dict]]:
    paths = [source_path] if isinstance(source_path, Path) else list(source_path)
    require(len(paths) > 0, "No source files provided")
    with tempfile.TemporaryDirectory() as td:
        raws: list[bytes] = []
        for idx, sp in enumerate(paths):
            obj = Path(td) / f"{idx}_{sp.stem}.o"
            cmd = [
                compiler,
                "--target=aarch64-none-elf",
                "-O2",
                "-ffreestanding",
                "-fno-pic",
                "-fno-asynchronous-unwind-tables",
                "-fno-unwind-tables",
                "-c",
                str(sp),
                "-o",
                str(obj),
            ]
            for inc in include_dirs or []:
                cmd.extend(["-I", str(inc)])
            if extra_flags:
                cmd.extend(extra_flags)
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode != 0:
                raise RuntimeError(f"Clang compile failed for {sp}:\n{res.stderr}")
            raws.append(obj.read_bytes())
        return link_elfs(raws, cave_va, limit_va, entry=entry, external_symbols=external_symbols)
