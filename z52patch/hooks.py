"""Build-time shared BL / B-tail / b_cond_skip call-site hook bus for Z5 II C1.20.

Multiple features can subscribe to the same stock site via HookSpec.
At build time, hooks targeting the same VA are grouped and compiled into a
single AArch64 trampoline supporting four generic hook kinds:

  1. kind="bl" (default, link=True):
     Replaces stock `BL orig_callee` with `BL tramp`. Saves x29/x30 and x0..x7
     into regs[0..7], runs `before` subscribers, calls `BL orig_callee`, saves
     x0..x1, runs `after` subscribers, reloads x0..x1, and returns.

  2. kind="b_call" (link=False):
     Replaces stock tail-call `B orig_callee` with `B tramp`. Uses the exact
     same call-and-return trampoline body (caller's x30 is preserved and used
     by `ret` to return to the caller's caller).

  3. kind="b_tail_regs" (link=False):
     Replaces stock intra-function block-tail `B orig_target` with `B tramp`.
     Saves x29/x30, all GPRs x0..x28 into regs[0..28], and FP/SIMD q0..q8,
     runs `before` subscribers (which may inspect/modify any regs[0..28]),
     reloads q0..q8 and x0..x28, restores x29/x30, and jumps via `B orig_target`.

  4. kind="b_cond_skip" (link=False):
     Replaces a single position-independent stock instruction `orig_insn` with
     `B tramp`. Saves x29/x30, x0..x28 into regs[0..28], PSTATE.NZCV into
     regs[29], skip=0 into regs[30], and q0..q8; runs `before` subscribers in
     order; restores q0..q8, NZCV, x0..x28, x29/x30, and SP; if regs[30] != 0
     branches to `skip_va`, else executes `.inst orig_insn` and branches to
     `orig_callee` (`fallthrough_va == target_va + 4`).
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .image import require

VALID_STAGES = ("before", "after")
VALID_KINDS = ("bl", "b_call", "b_tail_regs", "b_cond_skip")


def is_aarch64_pc_relative(insn: int) -> bool:
    """Return True if a 32-bit AArch64 instruction encoding is PC-relative and unsafe to relocate."""
    w = insn & 0xFFFFFFFF
    # B / BL
    if (w & 0x7C000000) == 0x14000000:
        return True
    # B.cond
    if (w & 0xFF000010) == 0x54000000:
        return True
    # CBZ / CBNZ
    if (w & 0x7E000000) == 0x34000000:
        return True
    # TBZ / TBNZ
    if (w & 0x7E000000) == 0x36000000:
        return True
    # ADR / ADRP
    if (w & 0x1F000000) == 0x10000000:
        return True
    # LDR (literal) / LDRSW (literal) / PRFM (literal) / LDR SIMD&FP (literal)
    if (w & 0x3B000000) == 0x18000000:
        return True
    return False


@dataclass(frozen=True)
class HookSpec:
    """Declarative subscription to a stock BL, B, or b_cond_skip site."""

    target_va: int
    orig_callee: int
    fn: str
    stage: str = "before"
    priority: int = 50
    purpose: str = ""
    kind: str = "bl"
    skip_va: int | None = None
    orig_insn: int | None = None

    def __post_init__(self) -> None:
        require(self.stage in VALID_STAGES, f"Invalid HookSpec stage '{self.stage}' (expected {VALID_STAGES})")
        require(self.kind in VALID_KINDS, f"Invalid HookSpec kind '{self.kind}' (expected {VALID_KINDS})")
        if self.kind in ("b_tail_regs", "b_cond_skip"):
            require(
                self.stage == "before",
                f"HookSpec kind='{self.kind}' at {self.target_va:#x} only supports stage='before'",
            )
        require(bool(self.fn) and self.fn.isidentifier(), f"Invalid HookSpec C symbol name: {self.fn!r}")
        require((self.target_va & 3) == 0, f"HookSpec target_va must be 4-byte aligned: {self.target_va:#x}")
        require((self.orig_callee & 3) == 0, f"HookSpec orig_callee must be 4-byte aligned: {self.orig_callee:#x}")
        if self.kind == "b_cond_skip":
            require(
                self.orig_callee == self.target_va + 4,
                f"HookSpec kind='b_cond_skip' at {self.target_va:#x} requires fallthrough orig_callee="
                f"{self.target_va + 4:#x}, got {self.orig_callee:#x}",
            )
            require(
                self.skip_va is not None and (self.skip_va & 3) == 0 and self.skip_va != self.target_va,
                f"HookSpec kind='b_cond_skip' at {self.target_va:#x} requires valid 4B-aligned skip_va",
            )
            require(
                self.orig_insn is not None and 0 <= self.orig_insn <= 0xFFFFFFFF,
                f"HookSpec kind='b_cond_skip' at {self.target_va:#x} requires 32-bit orig_insn",
            )
            require(
                not is_aarch64_pc_relative(int(self.orig_insn)),
                f"HookSpec kind='b_cond_skip' at {self.target_va:#x} forbids PC-relative orig_insn "
                f"{int(self.orig_insn):#010x}",
            )
        else:
            require(
                self.skip_va is None and self.orig_insn is None,
                f"HookSpec kind='{self.kind}' at {self.target_va:#x} must not set skip_va/orig_insn",
            )

    @property
    def link(self) -> bool:
        return self.kind == "bl"


def _emit_call_trampoline_c(
    tramp_sym: str,
    orig_sym: str,
    before_fns: list[str],
    after_fns: list[str],
) -> list[str]:
    """Emit a self-contained AArch64 naked trampoline for a BL or tail-call B site."""
    asm_lines = [
        '        "sub sp, sp, #80\\n"',
        '        "stp x29, x30, [sp, #0]\\n"',
        '        "mov x29, sp\\n"',
        '        "stp x0, x1, [sp, #16]\\n"',
        '        "stp x2, x3, [sp, #32]\\n"',
        '        "stp x4, x5, [sp, #48]\\n"',
        '        "stp x6, x7, [sp, #64]\\n"',
    ]
    for fn in before_fns:
        asm_lines.append('        "add x0, sp, #16\\n"')
        asm_lines.append(f'        "bl {fn}\\n"')

    asm_lines.extend([
        '        "ldp x0, x1, [sp, #16]\\n"',
        '        "ldp x2, x3, [sp, #32]\\n"',
        '        "ldp x4, x5, [sp, #48]\\n"',
        '        "ldp x6, x7, [sp, #64]\\n"',
        f'        "bl {orig_sym}\\n"',
        '        "stp x0, x1, [sp, #16]\\n"',
    ])

    for fn in after_fns:
        asm_lines.append('        "add x0, sp, #16\\n"')
        asm_lines.append(f'        "bl {fn}\\n"')

    asm_lines.extend([
        '        "ldp x0, x1, [sp, #16]\\n"',
        '        "ldp x29, x30, [sp, #0]\\n"',
        '        "add sp, sp, #80\\n"',
        '        "ret\\n"',
    ])

    return [
        f"__attribute__((naked)) void {tramp_sym}(void) {{",
        "    __asm__ volatile(",
        *asm_lines,
        "    );",
        "}",
    ]


def _gpr_save_asm() -> list[str]:
    return [f'        "stp x{r}, x{r + 1}, [sp, #{16 + r * 8}]\\n"' for r in range(0, 28, 2)]


def _gpr_restore_asm(min_reg: int = 0) -> list[str]:
    return [f'        "ldp x{r}, x{r + 1}, [sp, #{16 + r * 8}]\\n"' for r in range(26, min_reg - 1, -2)]


def _fp_save_asm(base_off: int) -> list[str]:
    return [
        *(f'        "stp q{q}, q{q + 1}, [sp, #{base_off + q * 16}]\\n"' for q in range(0, 8, 2)),
        f'        "str q8, [sp, #{base_off + 128}]\\n"',
    ]


def _fp_restore_asm(base_off: int) -> list[str]:
    return [
        f'        "ldr q8, [sp, #{base_off + 128}]\\n"',
        *(f'        "ldp q{q}, q{q + 1}, [sp, #{base_off + q * 16}]\\n"' for q in range(6, -1, -2)),
    ]


def _wrap_naked_trampoline(tramp_sym: str, asm_lines: list[str]) -> list[str]:
    return [
        f"__attribute__((naked)) void {tramp_sym}(void) {{",
        "    __asm__ volatile(",
        *asm_lines,
        "    );",
        "}",
    ]


def _emit_tail_regs_trampoline_c(
    tramp_sym: str,
    orig_sym: str,
    before_fns: list[str],
) -> list[str]:
    """Emit a register-preserving AArch64 naked trampoline for an intra-function tail B."""
    asm_lines = [
        '        "sub sp, sp, #400\\n"',
        '        "stp x29, x30, [sp, #0]\\n"',
        '        "mov x29, sp\\n"',
        *_gpr_save_asm(),
        '        "str x28, [sp, #240]\\n"',
        *_fp_save_asm(256),
    ]
    for fn in before_fns:
        asm_lines.append('        "add x0, sp, #16\\n"')
        asm_lines.append(f'        "bl {fn}\\n"')

    asm_lines.extend([
        *_fp_restore_asm(256),
        '        "ldr x28, [sp, #240]\\n"',
        *_gpr_restore_asm(0),
        '        "ldp x29, x30, [sp, #0]\\n"',
        '        "add sp, sp, #400\\n"',
        f'        "b {orig_sym}\\n"',
    ])
    return _wrap_naked_trampoline(tramp_sym, asm_lines)


def _emit_cond_skip_trampoline_c(
    tramp_sym: str,
    orig_sym: str,
    skip_sym: str,
    orig_insn: int,
    before_fns: list[str],
) -> list[str]:
    """Emit a generic register- & NZCV-preserving conditional-skip trampoline.

    Matches Z52_DEFINE_COND_SKIP_TRAMPOLINE ABI identically:
      regs[0..28] = x0..x28, regs[29] = nzcv, regs[30] = skip (initialized to 0).
    """
    insn_hex = f"{orig_insn:#010x}"
    asm_lines = [
        '        "sub sp, sp, #416\\n"',
        '        "stp x29, x30, [sp, #0]\\n"',
        '        "mov x29, sp\\n"',
        *_gpr_save_asm(),
        '        "mrs x0, nzcv\\n"',
        '        "stp x28, x0, [sp, #240]\\n"',
        '        "stp xzr, xzr, [sp, #256]\\n"',
        *_fp_save_asm(272),
    ]
    for fn in before_fns:
        asm_lines.append('        "add x0, sp, #16\\n"')
        asm_lines.append(f'        "bl {fn}\\n"')

    asm_lines.extend([
        *_fp_restore_asm(272),
        '        "ldr x0, [sp, #248]\\n"',
        '        "msr nzcv, x0\\n"',
        '        "ldr x28, [sp, #240]\\n"',
        *_gpr_restore_asm(2),
        '        "ldr x0, [sp, #256]\\n"',
        '        "cbnz x0, 2f\\n"',
        '        "ldp x0, x1, [sp, #16]\\n"',
        '        "ldp x29, x30, [sp, #0]\\n"',
        '        "add sp, sp, #416\\n"',
        f'        ".inst {insn_hex}\\n"',
        f'        "b {orig_sym}\\n"',
        '        "2:\\n"',
        '        "ldp x0, x1, [sp, #16]\\n"',
        '        "ldp x29, x30, [sp, #0]\\n"',
        '        "add sp, sp, #416\\n"',
        f'        "b {skip_sym}\\n"',
    ])
    return _wrap_naked_trampoline(tramp_sym, asm_lines)


def generate_hooks_source(hooks: list[HookSpec], out_c: Path) -> list[dict]:
    """Group HookSpecs by target_va, emit gen/z52_hooks.c, and return patch metadata."""
    require(len(hooks) > 0, "generate_hooks_source called with no hooks")

    grouped: dict[int, list[tuple[int, HookSpec]]] = {}
    for order_idx, spec in enumerate(hooks):
        grouped.setdefault(spec.target_va, []).append((order_idx, spec))

    all_extern_fns: list[str] = []
    seen_fns: set[str] = set()
    records: list[dict] = []
    tramp_blocks: list[list[str]] = []

    for target_va in sorted(grouped):
        entries = grouped[target_va]
        orig_callee = entries[0][1].orig_callee
        kind = entries[0][1].kind
        skip_va = entries[0][1].skip_va
        orig_insn = entries[0][1].orig_insn
        for _, spec in entries[1:]:
            for attr, exp in (
                ("orig_callee", orig_callee),
                ("kind", kind),
                ("skip_va", skip_va),
                ("orig_insn", orig_insn),
            ):
                got = getattr(spec, attr)
                require(
                    got == exp,
                    f"HookSpec {attr} mismatch at {target_va:#x}: {got!r} != {exp!r}",
                )

        before = sorted(
            ((spec.priority, order_idx, spec) for order_idx, spec in entries if spec.stage == "before"),
            key=lambda t: (t[0], t[1]),
        )
        after = sorted(
            ((spec.priority, order_idx, spec) for order_idx, spec in entries if spec.stage == "after"),
            key=lambda t: (t[0], t[1]),
        )

        before_fns = [t[2].fn for t in before]
        after_fns = [t[2].fn for t in after]
        for fn in before_fns + after_fns:
            if fn not in seen_fns:
                seen_fns.add(fn)
                all_extern_fns.append(fn)

        va_tag = f"{target_va:08x}"
        tramp_sym = f"z52_hook_chain_{va_tag}"
        orig_sym = f"z52_hook_orig_{va_tag}"
        skip_sym = f"z52_hook_skip_{va_tag}" if kind == "b_cond_skip" else None

        if kind == "b_tail_regs":
            tramp_blocks.append(_emit_tail_regs_trampoline_c(tramp_sym, orig_sym, before_fns))
        elif kind == "b_cond_skip":
            assert skip_sym is not None and orig_insn is not None and skip_va is not None
            tramp_blocks.append(_emit_cond_skip_trampoline_c(tramp_sym, orig_sym, skip_sym, orig_insn, before_fns))
        else:
            tramp_blocks.append(_emit_call_trampoline_c(tramp_sym, orig_sym, before_fns, after_fns))

        rec: dict = {
            "target_va": target_va,
            "target_va_hex": hex(target_va),
            "orig_callee": orig_callee,
            "orig_callee_hex": hex(orig_callee),
            "kind": kind,
            "link": (kind == "bl"),
            "trampoline_sym": tramp_sym,
            "orig_sym": orig_sym,
            "before": [
                {"fn": t[2].fn, "priority": t[2].priority, "purpose": t[2].purpose}
                for t in before
            ],
            "after": [
                {"fn": t[2].fn, "priority": t[2].priority, "purpose": t[2].purpose}
                for t in after
            ],
        }
        if kind == "b_cond_skip":
            assert skip_va is not None and orig_insn is not None and skip_sym is not None
            rec["skip_va"] = skip_va
            rec["skip_va_hex"] = hex(skip_va)
            rec["skip_sym"] = skip_sym
            rec["orig_insn"] = orig_insn
            rec["orig_insn_hex"] = f"{orig_insn:#010x}"
        records.append(rec)

    lines: list[str] = [
        "/* Auto-generated shared BL/B-tail/b_cond_skip call-site hook chains. Do not edit. */",
        "#include <stdint.h>",
        "",
    ]
    for fn in all_extern_fns:
        lines.append(f"extern void {fn}(uint64_t *regs);")
    lines.append("")
    for rec in records:
        lines.append(f"extern void {rec['orig_sym']}(void);")
        if rec.get("skip_sym"):
            lines.append(f"extern void {rec['skip_sym']}(void);")
    lines.append("")
    for block in tramp_blocks:
        lines.extend(block)
        lines.append("")

    out_c.parent.mkdir(parents=True, exist_ok=True)
    out_c.write_text("\n".join(lines), encoding="utf-8")
    return records
