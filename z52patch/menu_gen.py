"""Generic data-driven native menu table & sub-page generator (zero feature coupling).

Architecture:
- Target firmware menu descriptors live in `firmware/z52_c120/menu_catalog.py`.
- Dynamic text slots (180..267) are managed via `TextSlotAllocator` on `BuildContext`,
  so both declarative `PageSpec` rows and feature-owned native sub-page extensions
  (such as 0x111/0x113, Tone mode, or Image area) share the pool without hardcoded IDs.
- Generic helpers (`read_page_rows_events`, `read_event_table`, `emit_c_event_table`,
  `fmt_c_row`) are exported for any feature extending a native Nikon sub-page.
"""
from __future__ import annotations

import json
import struct
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from .image import Image, require
from .target import TargetProfile, load_target
from .ui_bar_pngs import UI_BAR_ICON_IDS, UI_BAR_ICON_SLOTS, generate_ui_bar_pngs_header
from .ui_schema import (
    AssetManagerWidget,
    ChoiceWidget,
    ListWidget,
    PageSpec,
    PanelRowSpec,
    PanelWidget,
    Text,
    ToggleWidget,
    WidgetSpec,
)

if TYPE_CHECKING:
    from .builder import BuildContext, PatchBuilder

_DEFAULT_TARGET = load_target()
MENU_SUB_DOMAINS = _DEFAULT_TARGET.menu_sub_domains
MENU_TARGET_CODES = _DEFAULT_TARGET.menu_target_codes
MENU_TARGET_META = _DEFAULT_TARGET.menu_target_meta
MENU_VALID_TARGETS = _DEFAULT_TARGET.menu_valid_targets
FW_DATA = _DEFAULT_TARGET.fw_data
FW_FUNCS = _DEFAULT_TARGET.fw_funcs

# Nikon EXPEED 7 dynamic text slot pool (0..299 total; stock uses 0..24;
# 268..269 reserved for z52_fwver.c; 105..267 reserved for patch menu UI)
MENU_SLOT_SUB_TITLE = 170
MENU_SLOT_SUB_OPT_BASE = 171   # 171..179: shared across leaf sub-pages (max 9 options)
MENU_MAX_OPTIONS = 9
MENU_SLOT_ITEM_BASE = 180      # 180..267: dynamically allocated by TextSlotAllocator (88 slots = 44 items)
MENU_SLOT_MAX = 267
assert MENU_SLOT_MAX < 268, "Dynamic menu slots must not collide with fwver (268..269) or FSFR (271..273)"
MENU_ITEM_ID_BASE = 12181      # 0x2F95+, guaranteed unused on Z5 II C1.20

MENU_LIST_CAPACITY = 64


class TextSlotAllocator:
    """Bump allocator for Nikon's dynamic text slot pool (mirrors RamAllocator)."""

    def __init__(self, start: int = MENU_SLOT_ITEM_BASE, limit: int = MENU_SLOT_MAX) -> None:
        self.start = start
        self.limit = limit
        self.cursor = start
        self.allocations: list[dict] = []

    @classmethod
    def from_target(cls, target: TargetProfile) -> TextSlotAllocator:
        return cls(start=target.budgets.text_slot_item_base, limit=target.budgets.text_slot_max)

    @property
    def remaining(self) -> int:
        return max(0, self.limit - self.cursor + 1)

    def reserve(self, owner: str, count: int) -> int:
        require(count > 0, f"TextSlotAllocator.reserve({owner!r}) requires count > 0")
        first = self.cursor
        last = first + count - 1
        if last > self.limit:
            avail = max(0, self.limit - first + 1)
            shortfall = count - avail
            raise ValueError(
                f"Dynamic text slot pool exhausted by '{owner}': need {count} slots at {first}..{last} "
                f"(available {avail}, shortfall {shortfall}, max {self.limit})"
            )
        self.cursor = last + 1
        self.allocations.append({"owner": owner, "start": first, "count": count})
        return first


# ---- Generic reusable native-page table extraction helpers for features ----

def read_event_table(img: Image, at: int) -> list[tuple[int, int, int, int]]:
    """Read a 0x3F7-terminated 32-byte-per-entry Nikon menu event transition table."""
    term_code = img.target.fw_data.EVENT_TERM_CODE
    out: list[tuple[int, int, int, int]] = []
    for i in range(120):
        r = struct.unpack("<4Q", img.read(at + i * 32, 32))
        out.append(r)
        if r[0] == term_code:
            return out
    raise ValueError(f"Unterminated event table at {at:#x}")


def read_page_rows_events(
    img: Image, rows_va: int, events_va: int, count: int
) -> tuple[list[tuple[int, ...]], list[int]]:
    """Read a Nikon menu page's 44-byte row descriptors and 8-byte event table pointers."""
    rows = [struct.unpack("<11I", img.read(rows_va + i * 44, 44)) for i in range(count)]
    events = list(struct.unpack(f"<{count}Q", img.read(events_va, count * 8)))
    return rows, events


def fmt_c_row(vals: Iterable[int]) -> str:
    return "{" + ", ".join(f"{v:#x}u" for v in vals) + "}"


def emit_c_event_table(
    name: str,
    trans: list[tuple[int, int, int, int]],
    replace_handlers: dict[int, str],
    *,
    guard_2ae: int | None = None,
) -> list[str]:
    """Emit a C static event transition table replacing specific stock handler VAs."""
    g2ae = FW_FUNCS["fw_event_guard_2ae"] if guard_2ae is None else guard_2ae
    out = [f"static const uint64_t {name}[{len(trans)}][4] = {{"]
    for e, h, g, f in trans:
        h_expr = f"((uint64_t)(uintptr_t)({replace_handlers[h]}))" if h in replace_handlers else f"{h:#x}ull"
        g_expr = f"{g2ae:#x}ull" if e == 0x2AE else f"{g:#x}ull"
        out.append(f"    {{{e:#x}ull, {h_expr}, {g_expr}, {f:#x}ull}},")
    out.append("};")
    return out


# ---- Declarative PageSpec & generic generator ----


def _c_bilingual(t: Text) -> str:
    return f"{{{json.dumps(t.zh, ensure_ascii=False)}, {json.dumps(t.en, ensure_ascii=False)}}}"


def allocate_menu_items(
    specs: Sequence[PageSpec],
    stock_count: int | None = None,
    slot_allocator: TextSlotAllocator | None = None,
    *,
    target: TargetProfile | None = None,
    feature_owners: Sequence[str] | None = None,
) -> list[dict]:
    """Deterministically allocate globally unique item IDs and dynamic text slots."""
    require(len(specs) > 0, "allocate_menu_items called with no menu specs")
    if feature_owners is not None:
        require(
            len(feature_owners) == len(specs),
            f"feature_owners length ({len(feature_owners)}) must match specs ({len(specs)})",
        )

    valid_targets = target.menu_valid_targets if target is not None else MENU_VALID_TARGETS
    target_meta_map = target.menu_target_meta if target is not None else MENU_TARGET_META
    item_id_base = target.budgets.menu_item_id_base if target is not None else MENU_ITEM_ID_BASE
    list_capacity = target.budgets.menu_list_capacity if target is not None else MENU_LIST_CAPACITY

    if slot_allocator is not None:
        alloc_pool = slot_allocator
    elif target is not None:
        alloc_pool = TextSlotAllocator.from_target(target)
    else:
        alloc_pool = TextSlotAllocator()

    seen_ids: set[str] = set()
    next_item_id = item_id_base
    hidden_cursor: dict[str, int] = {t: 0 for t in valid_targets}
    allocated: list[dict] = []

    for idx, spec in enumerate(specs):
        require(isinstance(spec, PageSpec), f"Expected PageSpec at index {idx}, got {type(spec).__name__}")
        owner = feature_owners[idx] if feature_owners is not None else None
        require(spec.id not in seen_ids, f"Duplicate PageSpec id: '{spec.id}'")
        seen_ids.add(spec.id)

        if target is not None:
            target.require_capability("native_menu", feature=owner or spec.id)
            meta = target.require_menu_target(spec.target, feature=owner or spec.id)
        else:
            meta = target_meta_map[spec.target]

        target_stock_count = (
            stock_count
            if (stock_count is not None and spec.target == "video")
            else int(meta["stock_count"])  # type: ignore[arg-type]
        )
        require(
            0 <= spec.after_stock_row < target_stock_count,
            f"Invalid after_stock_row {spec.after_stock_row} for {spec.id} "
            f"(target='{spec.target}' has {target_stock_count} stock rows)",
        )

        slot_owner = f"{owner}:menu:{spec.id}" if owner else f"menu:{spec.id}"
        label_slot = alloc_pool.reserve(slot_owner, 2)
        value_slot = label_slot + 1

        w = spec.widget
        if isinstance(w, AssetManagerWidget):
            capacity = min(list_capacity, w.capacity)
        elif isinstance(w, ListWidget):
            capacity = len(w.options)
        elif isinstance(w, PanelWidget):
            capacity = len(w.rows)
        elif isinstance(w, ToggleWidget):
            capacity = 1
        else:
            capacity = len(w.options)

        reuse_pool = meta.get("reuse_hidden_items", ())
        r_idx = hidden_cursor[spec.target]
        reused_stock_row: int | None = None
        if r_idx < len(reuse_pool):  # type: ignore[arg-type]
            reused_stock_row, parent_id = reuse_pool[r_idx]  # type: ignore[index]
            hidden_cursor[spec.target] = r_idx + 1
            opt_base = next_item_id
            next_item_id = opt_base + capacity
        else:
            parent_id = next_item_id
            opt_base = parent_id + 1
            next_item_id = opt_base + capacity
        sub_domain = str(meta["sub_domain"])

        rec: dict = {
            "index": idx,
            "capacity": capacity,
            "id": spec.id,
            "title": spec.title.en,
            "title_zh": spec.title.zh,
            "kind": spec.widget_kind,
            "category": spec.category,
            "target": spec.target,
            "sub_domain": sub_domain,
            "after_stock_row": spec.after_stock_row,
            "reused_stock_row": reused_stock_row,
            "parent_item_id": parent_id,
            "opt_item_base": opt_base,
            "label_slot": label_slot,
            "value_slot": value_slot,
            "on_parent_refresh_fn": spec.on_parent_refresh_fn,
        }
        if owner is not None:
            rec["feature"] = owner
        allocated.append(rec)

    return allocated


def active_sub_domains(
    specs: Iterable[PageSpec],
    *,
    target: TargetProfile | None = None,
) -> list[str]:
    """Return ordered list of active leaf sub-page domains required by specs."""
    meta_map = target.menu_target_meta if target is not None else MENU_TARGET_META
    seen: list[str] = []
    for spec in specs:
        dom = str(meta_map[spec.target]["sub_domain"])
        if dom not in seen:
            seen.append(dom)
    return seen


def _fmt_parent_trans(
    tpl_trans: list[tuple[int, int, int, int]],
    tpl_open_page: int,
    target_sub_page: int,
    open_fn: str,
    g0: str,
    gp: str,
    guard_2ae: int,
) -> list[str]:
    out: list[str] = []
    for e, h, g, f in tpl_trans:
        is_open = f == tpl_open_page
        h_expr = f"Z52_FN({open_fn})" if is_open else f"{h:#x}ull"
        f_val = target_sub_page if is_open else f
        if e == 0x2AE:
            g_expr = f"{guard_2ae:#x}ull"
        elif is_open:
            g_expr = gp if g else g0
        else:
            g_expr = f"{g:#x}ull"
        out.append(f"    {{{e:#x}ull, {h_expr}, {g_expr}, {f_val:#x}ull}},")
    return out


def _extract_stock_menu_tables(
    img: Image,
    *,
    fw_data: object,
    fw_funcs: dict[str, int],
    valid_targets: tuple[str, ...],
    by_target: dict[str, list[dict]],
    target_meta_map: dict[str, dict],
    sub_domains_map: dict[str, dict],
    used_domains: list[str],
) -> tuple[
    list[tuple[int, ...]],
    tuple[int, ...],
    dict[str, tuple[list[tuple[int, ...]], list[int], list[tuple[int, int, int, int]]]],
    list[tuple[int, int, int, int]],
    int,
]:
    def u64(va: int) -> int:
        return struct.unpack("<Q", img.read(va, 8))[0]

    def u16(va: int) -> int:
        return struct.unpack("<H", img.read(va, 2))[0]

    require(u64(fw_data.SUB_ELEMENTS_VA) == fw_data.STOCK_SUB_ELEMENTS, "Unexpected SUB_ELEMENTS")  # type: ignore[attr-defined]
    require(u64(fw_data.SUB_ITEMS_VA) == fw_data.STOCK_SUB_ITEMS, "Unexpected SUB_ITEMS")  # type: ignore[attr-defined]
    require(u64(fw_data.SUB_EVENTS_VA) == fw_data.STOCK_SUB_EVENTS, "Unexpected SUB_EVENTS")  # type: ignore[attr-defined]
    require(u16(fw_data.SUB_COUNT_VA) == fw_data.STOCK_SUB_COUNT, "Unexpected SUB_COUNT")  # type: ignore[attr-defined]
    require(u64(fw_data.SUB_ENTRY_PTR_VA) == fw_funcs["fw_sub_entry"], "Unexpected SUB_ENTRY")  # type: ignore[attr-defined]

    elements = [struct.unpack("<17I", img.read(fw_data.STOCK_SUB_ELEMENTS + i * 68, 68)) for i in range(4)]  # type: ignore[attr-defined]
    require(sum(1 for e in elements if e[1] == 1) == 1, "Expected exactly 1 title element in SUB_ELEMENTS")
    sub_item0 = struct.unpack("<11I", img.read(fw_data.STOCK_SUB_ITEMS, 44))  # type: ignore[attr-defined]

    target_stock_tables: dict[str, tuple[list[tuple[int, ...]], list[int], list[tuple[int, int, int, int]]]] = {}
    for t_key in valid_targets:
        if not by_target[t_key]:
            continue
        meta = target_meta_map[t_key]
        require(u64(meta["rows_ptr_va"]) == meta["stock_rows"], f"Unexpected {t_key} ROWS pointer")
        require(u64(meta["events_ptr_va"]) == meta["stock_events"], f"Unexpected {t_key} EVENTS pointer")
        require(u16(meta["count_va"]) == meta["stock_count"], f"Unexpected {t_key} COUNT")
        require(u64(meta["entry_ptr_va"]) == fw_funcs[meta["fw_entry_key"]], f"Unexpected {t_key} ENTRY handler")
        require(u64(meta["refresh_ptr_va"]) == fw_funcs[meta["fw_refresh_key"]], f"Unexpected {t_key} REFRESH handler")
        t_rows, t_events = read_page_rows_events(
            img, meta["stock_rows"], meta["stock_events"], meta["stock_count"]
        )
        tpl_idx = meta["tpl_row_idx"]
        tpl_trans = read_event_table(img, t_events[tpl_idx])
        tpl_open_page = meta["tpl_open_page"]
        require(
            any(r[3] == tpl_open_page for r in tpl_trans),
            f"Template row {tpl_idx} in {t_key} has no transitions to {tpl_open_page:#x}",
        )
        target_stock_tables[t_key] = (t_rows, t_events, tpl_trans)

    for dom in used_domains:
        dm = sub_domains_map[dom]
        require(u64(dm["entry_ptr_va"]) == fw_funcs[dm["fw_entry_key"]], f"Unexpected {dom} sub-page entry handler")
    sub_ev0 = u64(fw_data.STOCK_SUB_EVENTS)  # type: ignore[attr-defined]
    canonical_sub_tr = read_event_table(img, sub_ev0)
    canonical_ok_fn = fw_funcs["fw_sub_ok"]
    require(
        any(r[0] == fw_data.OK_EVENT_CODE and r[1] == canonical_ok_fn for r in canonical_sub_tr),  # type: ignore[attr-defined]
        f"Expected stock OK handler {canonical_ok_fn:#x} on canonical sub-page 0x114",
    )
    return elements, sub_item0, target_stock_tables, canonical_sub_tr, canonical_ok_fn


def _emit_callback_declarations(page_specs: Sequence[PageSpec], allocated: Sequence[dict]) -> list[str]:
    lines: list[str] = ["", "/* Feature menu callbacks & asset manager descriptors */"]
    declared_cbs: set[str] = set()

    def _decl(sym: str | None, decl: str) -> None:
        if sym and sym not in declared_cbs:
            declared_cbs.add(sym)
            lines.append(decl)

    for pspec in page_specs:
        w = pspec.widget
        if isinstance(w, (ChoiceWidget, ToggleWidget)):
            _decl(w.get_fn, f"extern uint32_t    {w.get_fn}(void);")
            _decl(w.pick_fn, f"extern void        {w.pick_fn}(uint32_t idx);")
            if isinstance(w, ChoiceWidget) and w.get_short_label_fn:
                _decl(w.get_short_label_fn, f"extern const char *{w.get_short_label_fn}(uint32_t idx);")
        elif isinstance(w, PanelWidget):
            _decl(w.get_fn, f"extern uint32_t    {w.get_fn}(void);")
            if w.get_short_label_fn:
                _decl(w.get_short_label_fn, f"extern const char *{w.get_short_label_fn}(uint32_t val);")
            for row in w.rows:
                _decl(row.get_fn, f"extern uint32_t    {row.get_fn}(void);")
                _decl(row.set_fn, f"extern void        {row.set_fn}(uint32_t val);")
                if row.is_disabled_fn:
                    _decl(row.is_disabled_fn, f"extern uint8_t     {row.is_disabled_fn}(void);")
        elif isinstance(w, ListWidget):
            _decl(w.get_fn, f"extern uint32_t    {w.get_fn}(void);")
            _decl(w.pick_fn, f"extern void        {w.pick_fn}(uint32_t row);")
            _decl(w.on_open_fn, f"extern void        {w.on_open_fn}(void);")
            _decl(w.get_option_label_fn, f"extern const char *{w.get_option_label_fn}(uint32_t row);")
            _decl(w.get_short_label_fn, f"extern const char *{w.get_short_label_fn}(uint32_t val);")
        elif isinstance(w, AssetManagerWidget):
            _decl(w.desc_sym, f"extern const z52_asset_mgr_desc_t {w.desc_sym};")
        _decl(
            pspec.on_parent_refresh_fn,
            f"extern void        {pspec.on_parent_refresh_fn}(void *window);" if pspec.on_parent_refresh_fn else "",
        )

    lines.extend(["", "/* Per-item open trampoline declarations */"])
    for item in allocated:
        lines.append(f"static void z52_menu_open_item_{item['index']}(struct z52_nav *n);")
    return lines


def _emit_parent_tables(
    *,
    valid_targets: tuple[str, ...],
    by_target: dict[str, list[dict]],
    target_meta_map: dict[str, dict],
    sub_domains_map: dict[str, dict],
    target_stock_tables: dict[str, tuple[list[tuple[int, ...]], list[int], list[tuple[int, int, int, int]]]],
    allocated: Sequence[dict],
    guard_2ae: int,
    parent_guard: int,
) -> list[str]:
    lines: list[str] = ["", "/* Parent transition tables (strictly domain-isolated) */"]
    for t_key in valid_targets:
        if not by_target[t_key]:
            continue
        meta = target_meta_map[t_key]
        if meta.get("restore_stock_sub_row") is not None:
            _, _, tpl_trans = target_stock_tables[t_key]
            dm = sub_domains_map[meta["sub_domain"]]
            lines.extend([
                f"static const uint64_t z52_menu_trans_stock_{t_key}[{len(tpl_trans)}][4] = {{",
                *_fmt_parent_trans(
                    tpl_trans,
                    meta["tpl_open_page"],
                    dm["page_id"],
                    "z52_menu_restore_stock_sub",
                    "0ull",
                    f"{parent_guard:#x}ull",
                    guard_2ae,
                ),
                "};",
            ])

    for item in allocated:
        idx = item["index"]
        t_key = item["target"]
        meta = target_meta_map[t_key]
        dm = sub_domains_map[item["sub_domain"]]
        _, _, tpl_trans = target_stock_tables[t_key]
        lines.extend([
            f"static const uint64_t z52_menu_trans_item_{idx}[{len(tpl_trans)}][4] = {{",
            *_fmt_parent_trans(
                tpl_trans,
                meta["tpl_open_page"],
                dm["page_id"],
                f"z52_menu_open_item_{idx}",
                "Z52_FN(z52_menu_guard_custom)",
                "Z52_FN(z52_menu_guard_parent)",
                guard_2ae,
            ),
            "};",
        ])

    for t_key in valid_targets:
        t_items = by_target[t_key]
        if not t_items:
            continue
        meta = target_meta_map[t_key]
        t_rows, t_events, _ = target_stock_tables[t_key]
        row_tpl = t_rows[meta["tpl_row_idx"]]
        r10 = meta.get("force_r10", row_tpl[10])
        restore_row = meta.get("restore_stock_sub_row")
        consumed_rows = {it["reused_stock_row"] for it in t_items if it["reused_stock_row"] is not None}
        total_rows = meta["stock_count"] + len(t_items) - len(consumed_rows)

        inserts_after: dict[int, list[dict]] = {}
        for item in t_items:
            inserts_after.setdefault(item["after_stock_row"], []).append(item)

        lines.extend([
            "",
            f"/* Expanded {total_rows}-row {meta['label']} table */",
            f"const uint32_t {meta['rows_sym']}[{total_rows}][11] = {{",
        ])
        for i, r in enumerate(t_rows):
            if i not in consumed_rows:
                lines.append(f"    {fmt_c_row(r)}, /* stock {i} */")
            for item in inserts_after.get(i, ()):
                custom_row = (
                    item["label_slot"],
                    0xFFFF,
                    0xFFFF,
                    row_tpl[3],
                    row_tpl[4] | 0x2000 | 0x0D,  # mode=4 UTF-16LE dynamic label slot + right-column value widget
                    item["value_slot"],
                    item["parent_item_id"],
                    row_tpl[7],
                    row_tpl[8],
                    row_tpl[9],
                    r10,
                )
                lines.append(f"    {fmt_c_row(custom_row)}, /* custom: {item['id']} */")
        lines.append("};")
        lines.append(f'_Static_assert(sizeof({meta["rows_sym"]}) == {total_rows}u * 44u, "{t_key} row table size");')

        lines.extend([
            "",
            f"/* Expanded {total_rows}-entry {meta['label']} event-table pointer array */",
            f"const uint64_t {meta['events_sym']}[{total_rows}] = {{",
        ])
        for i, ev in enumerate(t_events):
            if i not in consumed_rows:
                if restore_row is not None and i == restore_row:
                    lines.append(f"    Z52_FN(z52_menu_trans_stock_{t_key}), /* stock {i} */")
                else:
                    lines.append(f"    {ev:#x}ull, /* stock {i} */")
            for item in inserts_after.get(i, ()):
                lines.append(f"    Z52_FN(z52_menu_trans_item_{item['index']}), /* custom: {item['id']} */")
        lines.append("};")
    return lines


def _emit_sub_transitions_and_elements(
    *,
    canonical_sub_tr: list[tuple[int, int, int, int]],
    canonical_ok_fn: int,
    guard_2ae: int,
    panel_guard_va: int,
    list_capacity: int,
    elements: list[tuple[int, ...]],
    slot_sub_title: int,
    subtitle: int,
) -> list[str]:
    stay_sub_tr = [(e, h, g, 0x6E2 if h == canonical_ok_fn else f) for (e, h, g, f) in canonical_sub_tr]
    panel_sub_tr: list[tuple[int, int, int, int]] = []
    for e, h, g, f in stay_sub_tr:
        if e == 0x2AF:
            panel_sub_tr.append((e, 0x3, 0, 0x6E2))
        elif e == 0x2B0:
            panel_sub_tr.append((e, 0x4, 0, 0x6E2))
        elif e in (0x2B1, 0x2C9, 0x2CB):
            panel_sub_tr.append((e, 0x1, 0, 0x6E2))
        elif e in (0x2B2, 0x2CA, 0x2CC):
            panel_sub_tr.append((e, 0x2, 0, 0x6E2))
        elif e in (0x2B7, 0x2DA):
            panel_sub_tr.append((e, 0x5, 0, 0x6E2))
        else:
            panel_sub_tr.append((e, h, g, f))

    left_handler = next(h for e, h, g, f in stay_sub_tr if e == 0x2B1 and f == 0x6E3)
    nested_sub_tr = [(e, h, g, 0x6E2 if h == left_handler else f) for (e, h, g, f) in stay_sub_tr]

    lines: list[str] = [
        "",
        "/* Canonical leaf sub-page OK transition table (0x2b2/0x2b7/0x2da -> z52_menu_pick_custom -> 0x6e3) */",
        *emit_c_event_table(
            "z52_menu_ok_trans",
            canonical_sub_tr,
            {canonical_ok_fn: "z52_menu_pick_custom"},
            guard_2ae=guard_2ae,
        ),
        "",
        "/* Stay-on-pick transition table (OK/Right/Touch stays on page; Left exits to parent) */",
        *emit_c_event_table(
            "z52_menu_stay_trans",
            stay_sub_tr,
            {canonical_ok_fn: "z52_menu_pick_custom"},
            guard_2ae=guard_2ae,
        ),
        "",
        "/* Parameter panel transition table (Up/Down skip disabled rows; OK/Touch stays on disabled row) */",
        *emit_c_event_table(
            "z52_menu_panel_trans",
            panel_sub_tr,
            {
                canonical_ok_fn: "z52_menu_pick_custom",
                0x1: "z52_menu_dial_dec_custom",
                0x2: "z52_menu_dial_inc_custom",
                0x3: "z52_menu_panel_up_custom",
                0x4: "z52_menu_panel_down_custom",
                0x5: "z52_menu_panel_ok_custom",
            },
            guard_2ae=guard_2ae,
        ),
        "",
        "/* Nested ViewStack transition table (Left/Back routes to z52_menu_back_custom -> pop/cancel) */",
        *emit_c_event_table(
            "z52_menu_nested_trans",
            nested_sub_tr,
            {canonical_ok_fn: "z52_menu_pick_custom", left_handler: "z52_menu_back_custom"},
            guard_2ae=guard_2ae,
        ),
        "",
        f"static const uint64_t z52_menu_ev_ok_exit[{list_capacity}] = {{",
        *(["    Z52_FN(z52_menu_ok_trans),"] * list_capacity),
        "};",
        f"static const uint64_t z52_menu_ev_stay[{list_capacity}] = {{",
        *(["    Z52_FN(z52_menu_stay_trans),"] * list_capacity),
        "};",
        f"static const uint64_t z52_menu_ev_panel[{list_capacity}] = {{",
        *(["    Z52_FN(z52_menu_panel_trans),"] * list_capacity),
        "};",
        f"static const uint64_t z52_menu_ev_nested[{list_capacity}] = {{",
        *(["    Z52_FN(z52_menu_nested_trans),"] * list_capacity),
        "};",
        "",
        "/* Shared clean leaf sub-page visual elements (title bound to Z52_SLOT_SUB_TITLE) */",
        "static const uint32_t z52_menu_sub_elements[4][17] = {",
    ]
    for e in elements:
        patched = (slot_sub_title if e[1] == 1 else e[0], 2 if e[1] == 1 else e[1], *e[2:])
        lines.append(f"    {fmt_c_row(patched)},")
    lines.append("};")

    sub_title_el = list(next(e for e in elements if e[1] == 1))
    sub_title_el[0], sub_title_el[1], sub_title_el[14] = subtitle, 2, 0x7FC
    for off in (6, 8):
        sub_title_el[off] += 58 << 16
        sub_title_el[off + 1] = ((sub_title_el[off + 1] + (58 << 16)) & 0xFFFF0000) | 704
    lines.append("static const uint32_t z52_menu_sub_elements_sub[5][17] = {")
    for e in elements[:-1]:
        patched = (slot_sub_title, 2, *e[2:]) if e[1] == 1 else e
        lines.append(f"    {fmt_c_row(patched)},")
    lines.extend([f"    {fmt_c_row(sub_title_el)},", "    {0},", "};"])

    footer_bg_el = list(next(e for e in elements if e[1] == 6))
    footer_bg_el[14] = 0x7FD
    f0, f1 = (430 << 16) | 76, (480 << 16) | 720
    footer_bg_el[6], footer_bg_el[7], footer_bg_el[8], footer_bg_el[9] = f0, f1, f0, f1

    panel_hint_el = list(next(e for e in elements if e[1] == 1))
    panel_hint_el[0], panel_hint_el[1], panel_hint_el[14] = subtitle, 2, 0x7FC
    p0, p1 = (434 << 16) | 300, (474 << 16) | 708
    panel_hint_el[6], panel_hint_el[7], panel_hint_el[8], panel_hint_el[9] = p0, p1, p0, p1
    lines.append("static const uint32_t z52_menu_sub_elements_panel[6][17] = {")
    for e in elements[:-1]:
        patched = (slot_sub_title, 2, *e[2:]) if e[1] == 1 else e
        lines.append(f"    {fmt_c_row(patched)},")
    lines.extend([f"    {fmt_c_row(footer_bg_el)},", f"    {fmt_c_row(panel_hint_el)},", "    {0},", "};"])
    return lines


def _emit_widget_descriptors(
    *,
    allocated: Sequence[dict],
    page_specs: Sequence[PageSpec],
    sub_item0: tuple[int, ...],
    list_base: int,
    slot_sub_opt_base: int,
    out_dir: Path,
) -> tuple[list[str], list[tuple[str, str, str, int, int]]]:
    bar_counts: set[int] = set()
    has_any_bars = False
    for pspec in page_specs:
        w = pspec.widget
        if isinstance(w, ChoiceWidget) and w.row_bars:
            has_any_bars = True
            for bmode, _bval, bcnt in w.row_bars:
                if bmode != "none":
                    bar_counts.add(bcnt)
        elif isinstance(w, PanelWidget):
            has_any_bars = True
            for r in w.rows:
                if r.kind != "toggle":
                    bar_counts.add(len(r.values))
        elif isinstance(w, ToggleWidget):
            has_any_bars = True
    if has_any_bars:
        generate_ui_bar_pngs_header(out_dir / "z52_ui_bar_pngs_gen.h", counts=tuple(sorted(bar_counts)) or (3, 4))

    lines: list[str] = []
    entry_bindings: list[tuple[str, str, str, int, int]] = []
    for item, pspec in zip(allocated, page_specs):
        idx = item["index"]
        n_opt = item["capacity"]
        w = pspec.widget
        is_mgr = isinstance(w, AssetManagerWidget)
        is_list = isinstance(w, ListWidget)
        is_panel = isinstance(w, (PanelWidget, ToggleWidget))
        has_bars = bool((isinstance(w, ChoiceWidget) and w.row_bars) or is_panel)
        base = list_base if (is_list or is_mgr) else slot_sub_opt_base
        lines.append("")
        lines.append(
            f"/* Custom item {idx}: {pspec.id} "
            f"(target={pspec.target}, domain={item['sub_domain']}, widget={pspec.widget_kind}) */"
        )
        lines.append(f"static const uint32_t z52_menu_items_item_{idx}[{n_opt}][11] = {{")
        for oi in range(n_opt):
            row_flags = sub_item0[4] | 0x2000 | (0x40 if is_mgr else (0x05 if has_bars else 0))
            if is_panel:
                row_flags &= ~0x1000
            row_icon = UI_BAR_ICON_IDS[oi % UI_BAR_ICON_SLOTS] if has_bars else sub_item0[5]
            opt_row = (
                base + oi,
                sub_item0[1],
                sub_item0[2],
                sub_item0[3],
                row_flags,
                row_icon,
                item["opt_item_base"] + oi,
                0x40004 if (is_mgr or has_bars) else sub_item0[7],
                sub_item0[8],
                sub_item0[9],
                sub_item0[10],
            )
            lines.append(f"    {fmt_c_row(opt_row)},")
        lines.append("};")

        if isinstance(w, ChoiceWidget):
            sopts = w.short_options if w.short_options else w.options
            lines.append(f"static const z52_bilingual_text_t z52_w_opts_{idx}[{len(w.options)}] = {{")
            lines.extend(f"    {_c_bilingual(t)}," for t in w.options)
            lines.append("};")
            lines.append(f"static const z52_bilingual_text_t z52_w_shorts_{idx}[{len(sopts)}] = {{")
            lines.extend(f"    {_c_bilingual(t)}," for t in sopts)
            lines.append("};")
            gsl = w.get_short_label_fn if w.get_short_label_fn else "NULL"
            cfm = _c_bilingual(w.confirm_prompt) if w.confirm_prompt else "{NULL, NULL}"
            bars_sym = "NULL"
            if w.row_bars:
                mode_map = {"none": "Z52_UI_BAR_NONE", "segments": "Z52_UI_BAR_SEGMENTS", "radio": "Z52_UI_BAR_RADIO"}
                lines.append(f"static const z52_ui_row_bar_t z52_w_bars_{idx}[{len(w.row_bars)}] = {{")
                lines.extend(f"    {{{mode_map[bm]}, {bv}u, {bc}u, 0u}}," for bm, bv, bc in w.row_bars)
                lines.append("};")
                bars_sym = f"z52_w_bars_{idx}"
            lines.extend([
                f"static const z52_widget_choice_t z52_w_ctx_{idx} = {{",
                f"    .title           = {_c_bilingual(pspec.title)},",
                f"    .options         = z52_w_opts_{idx},",
                f"    .short_options   = z52_w_shorts_{idx},",
                f"    .option_count    = {len(w.options)}u,",
                f"    .get_value       = {w.get_fn},",
                f"    .on_pick         = {w.pick_fn},",
                f"    .get_short_label = {gsl},",
                f"    .confirm_prompt  = {cfm},",
                f"    .row_bars        = {bars_sym},",
                "};",
            ])
            entry_bindings.append(("&k_z52_widget_choice_page", f"&z52_w_ctx_{idx}", "z52_widget_choice_parent_value", base, 0))
        elif isinstance(w, ToggleWidget):
            sopts = w.short_options if w.short_options else w.options
            lines.append(f"static const z52_panel_row_desc_t z52_w_prows_{idx}[1] = {{")
            lines.append(
                f"    {{{_c_bilingual(pspec.title)}, NULL, Z52_PANEL_ROW_TOGGLE, 2u, "
                f"{{0u, 0u}}, {w.get_fn}, {w.pick_fn}, NULL}},"
            )
            lines.append("};")
            lines.append(f"static const z52_bilingual_text_t z52_w_shorts_{idx}[{len(sopts)}] = {{")
            lines.extend(f"    {_c_bilingual(t)}," for t in sopts)
            lines.append("};")
            lines.extend([
                f"static const z52_widget_panel_t z52_w_ctx_{idx} = {{",
                f"    .title           = {_c_bilingual(pspec.title)},",
                f"    .rows            = z52_w_prows_{idx},",
                f"    .short_options   = z52_w_shorts_{idx},",
                f"    .row_count       = 1u,",
                f"    .short_count     = {len(sopts)}u,",
                f"    .get_value       = {w.get_fn},",
                f"    .get_short_label = NULL,",
                "};",
            ])
            entry_bindings.append(("&k_z52_widget_panel_page", f"&z52_w_ctx_{idx}", "z52_widget_panel_parent_value", base, 2))
        elif isinstance(w, PanelWidget):
            for ri, row in enumerate(w.rows):
                if row.kind != "toggle" and row.values:
                    lines.append(f"static const z52_bilingual_text_t z52_w_pvals_{idx}_{ri}[{len(row.values)}] = {{")
                    lines.extend(f"    {_c_bilingual(vt)}," for vt in row.values)
                    lines.append("};")
            lines.append(f"static const z52_panel_row_desc_t z52_w_prows_{idx}[{len(w.rows)}] = {{")
            for ri, row in enumerate(w.rows):
                kind_macro = {
                    "stepper": "Z52_PANEL_ROW_STEPPER",
                    "radio": "Z52_PANEL_ROW_RADIO",
                    "toggle": "Z52_PANEL_ROW_TOGGLE",
                }[row.kind]
                v_sym = "NULL" if row.kind == "toggle" else f"z52_w_pvals_{idx}_{ri}"
                v_cnt = 2 if row.kind == "toggle" else len(row.values)
                lines.append(
                    f"    {{{_c_bilingual(row.label)}, {v_sym}, {kind_macro}, {v_cnt}u, "
                    f"{{0u, 0u}}, {row.get_fn}, {row.set_fn}, {row.is_disabled_fn or 'NULL'}}},"
                )
            lines.append("};")
            shorts_sym = "NULL"
            if w.short_options:
                lines.append(f"static const z52_bilingual_text_t z52_w_shorts_{idx}[{len(w.short_options)}] = {{")
                lines.extend(f"    {_c_bilingual(t)}," for t in w.short_options)
                lines.append("};")
                shorts_sym = f"z52_w_shorts_{idx}"
            lines.extend([
                f"static const z52_widget_panel_t z52_w_ctx_{idx} = {{",
                f"    .title           = {_c_bilingual(pspec.title)},",
                f"    .rows            = z52_w_prows_{idx},",
                f"    .short_options   = {shorts_sym},",
                f"    .row_count       = {len(w.rows)}u,",
                f"    .short_count     = {len(w.short_options)}u,",
                f"    .get_value       = {w.get_fn},",
                f"    .get_short_label = {w.get_short_label_fn or 'NULL'},",
                "};",
            ])
            entry_bindings.append(("&k_z52_widget_panel_page", f"&z52_w_ctx_{idx}", "z52_widget_panel_parent_value", base, 2))
        elif isinstance(w, ListWidget):
            sopts = w.short_options if w.short_options else w.options
            lines.append(f"static const z52_bilingual_text_t z52_w_opts_{idx}[{len(w.options)}] = {{")
            lines.extend(f"    {_c_bilingual(t)}," for t in w.options)
            lines.append("};")
            lines.append(f"static const z52_bilingual_text_t z52_w_shorts_{idx}[{len(sopts)}] = {{")
            lines.extend(f"    {_c_bilingual(t)}," for t in sopts)
            lines.append("};")
            lines.extend([
                f"static const z52_widget_list_t z52_w_ctx_{idx} = {{",
                f"    .title            = {_c_bilingual(pspec.title)},",
                f"    .fallback_options = z52_w_opts_{idx},",
                f"    .fallback_shorts  = z52_w_shorts_{idx},",
                f"    .capacity         = {len(w.options)}u,",
                f"    .get_value        = {w.get_fn},",
                f"    .on_pick          = {w.pick_fn},",
                f"    .on_open          = {w.on_open_fn},",
                f"    .get_option_label = {w.get_option_label_fn},",
                f"    .get_short_label  = {w.get_short_label_fn or 'NULL'},",
                "};",
            ])
            entry_bindings.append(("&k_z52_widget_list_page", f"&z52_w_ctx_{idx}", "z52_widget_list_parent_value", base, 0))
        elif isinstance(w, AssetManagerWidget):
            lines.extend([
                f"static const z52_widget_asset_mgr_t z52_w_ctx_{idx} = {{",
                f"    .title = {_c_bilingual(pspec.title)},",
                f"    .desc  = &{w.desc_sym},",
                "};",
            ])
            entry_bindings.append(("&k_z52_widget_am_home_page", f"&z52_w_ctx_{idx}", "z52_widget_am_parent_value", base, 1))
    return lines, entry_bindings


def _emit_master_entries_and_trampolines(
    *,
    allocated: Sequence[dict],
    page_specs: Sequence[PageSpec],
    entry_bindings: Sequence[tuple[str, str, str, int, int]],
    valid_targets: tuple[str, ...],
    by_target: dict[str, list[dict]],
    target_codes: dict[str, str],
    target_meta_map: dict[str, dict],
    sub_domains_map: dict[str, dict],
    used_domains: list[str],
) -> list[str]:
    lines: list[str] = [
        "",
        "/* Master uniform entry table for all registered custom menu items (ZERO kind= branches) */",
        f"static const z52_menu_entry_t k_z52_menu_entries[{len(allocated)}] = {{",
    ]
    for item, pspec, (root_pg, ctx_sym, pval_fn, rbase, has_sub) in zip(allocated, page_specs, entry_bindings):
        idx = item["index"]
        lines.extend([
            "    {",
            f"        .title               = {_c_bilingual(pspec.title)},",
            f"        .target              = {target_codes[item['target']]},",
            f"        .sub_domain          = {sub_domains_map[item['sub_domain']]['code']},",
            f"        .parent_item_id      = {item['parent_item_id']}u,",
            f"        .opt_item_base       = {item['opt_item_base']}u,",
            f"        .label_slot          = {item['label_slot']}u,",
            f"        .value_slot          = {item['value_slot']}u,",
            f"        .capacity            = {item['capacity']}u,",
            f"        .row_slot_base       = {rbase}u,",
            f"        .has_subtitle        = {has_sub}u,",
            "        ._pad                = {0u, 0u, 0u},",
            f"        .sub_items           = z52_menu_items_item_{idx},",
            f"        .root_page           = {root_pg},",
            f"        .page_ctx            = {ctx_sym},",
            f"        .format_parent_value = {pval_fn},",
            f"        .on_parent_refresh   = {pspec.on_parent_refresh_fn or 'NULL'},",
            "    },",
        ])
    lines.extend(["};", "", "/* Active parent menu entry/refresh trampolines */"])
    for t_key in valid_targets:
        if not by_target[t_key]:
            continue
        meta = target_meta_map[t_key]
        t_macro = target_codes[t_key]
        unhide_flag = 1 if meta.get("unhide_custom_on_entry") else 0
        lines.append(
            f"uint64_t {meta['hook_entry_sym']}(void *window) "
            f"{{ return z52_menu_parent_entry(window, {t_macro}, {meta['fw_entry_key']}, {unhide_flag}u); }}"
        )
        lines.append(
            f"uint64_t {meta['hook_refresh_sym']}(void *window) "
            f"{{ return z52_menu_parent_refresh(window, {t_macro}, {meta['fw_refresh_key']}); }}"
        )

    lines.extend(["", "/* Active domain leaf sub-page entry trampolines */"])
    for dom in used_domains:
        dm = sub_domains_map[dom]
        lines.append(
            f"uint64_t {dm['hook_entry_sym']}(void *window) "
            f"{{ return z52_menu_sub_entry_domain(window, {dm['code']}, {dm['fw_entry_key']}); }}"
        )

    lines.append("")
    for item in allocated:
        idx = item["index"]
        lines.append(
            f"static void z52_menu_open_item_{idx}(struct z52_nav *n) "
            f"{{ (void)n; z52_menu_open_custom({idx}u); }}"
        )
    lines.append("")
    return lines


def _emit_confirm_dialog_tables(img: Image, fw_data: object, guard_2ae: int) -> list[str]:
    if not (hasattr(fw_data, "CONFIRM_YES_EVENTS_VA") and hasattr(fw_data, "CONFIRM_NO_EVENTS_VA")):
        return []
    yes_tr = read_event_table(img, fw_data.CONFIRM_YES_EVENTS_VA)  # type: ignore[attr-defined]
    no_tr = read_event_table(img, fw_data.CONFIRM_NO_EVENTS_VA)  # type: ignore[attr-defined]
    cfm_eva = struct.unpack("<Q", img.read(fw_data.CONFIRM_DESC_VA + 0x08, 8))[0]  # type: ignore[attr-defined]
    cfm_elems = [struct.unpack("<17I", img.read(cfm_eva + i * 68, 68)) for i in range(5)]
    lines: list[str] = [
        "/* Native Yes/No confirmation popup (Page 0x021) dynamic-text elements & event tables */",
        f"#define Z52_CONFIRM_STOCK_ELEMS_VA {cfm_eva:#x}ULL",
        f"#define Z52_CONFIRM_DESC_VA        {fw_data.CONFIRM_DESC_VA:#x}ULL",  # type: ignore[attr-defined]
        "static const uint32_t z52_confirm_elements[5][17] = {",
    ]
    for idx_e, el in enumerate(cfm_elems):
        patched_el = (0, 0x26, el[2], 0, *el[4:]) if idx_e == 1 else el
        lines.append(f"    {fmt_c_row(patched_el)},")
    lines.append("};")
    lines.append(f"static const uint64_t z52_confirm_yes_trans[{len(yes_tr)}][4] = {{")
    for e, h, g, f in yes_tr:
        if e in (0x2B2, 0x2B7, 0x2DA):
            h_expr, f_val = "Z52_FN(z52_menu_confirm_yes)", 0x6E2
        elif e in (0x2B1, 0x2CC):
            h_expr, f_val = "Z52_FN(z52_menu_confirm_no)", 0x6E2
        else:
            h_expr, f_val = f"{h:#x}ull", f
        g_expr = f"{guard_2ae:#x}ull" if e == 0x2AE else f"{g:#x}ull"
        lines.append(f"    {{{e:#x}ull, {h_expr}, {g_expr}, {f_val:#x}ull}},")
    lines.append("};")
    lines.append(f"static const uint64_t z52_confirm_no_trans[{len(no_tr)}][4] = {{")
    for e, h, g, f in no_tr:
        if e in (0x2B1, 0x2B2, 0x2B7, 0x2CC, 0x2DA):
            h_expr, f_val = "Z52_FN(z52_menu_confirm_no)", 0x6E2
        else:
            h_expr, f_val = f"{h:#x}ull", f
        g_expr = f"{guard_2ae:#x}ull" if e == 0x2AE else f"{g:#x}ull"
        lines.append(f"    {{{e:#x}ull, {h_expr}, {g_expr}, {f_val:#x}ull}},")
    lines.extend([
        "};",
        "const uint64_t z52_confirm_events[2] = {",
        "    Z52_FN(z52_confirm_yes_trans),",
        "    Z52_FN(z52_confirm_no_trans),",
        "};",
        "",
    ])
    return lines


def generate_menu_tables_header(
    img: Image,
    specs: Sequence[PageSpec],
    out_path: Path,
    slot_allocator: TextSlotAllocator | None = None,
    *,
    target: TargetProfile | None = None,
    allocated_items: Sequence[dict] | None = None,
) -> list[dict]:
    """Extract stock menu tables from target catalog and emit build-time gen/z52_menu_gen.h.

    When ``allocated_items`` is supplied (from a frozen BuildPlan), the generator consumes
    the pre-allocated slots and IDs verbatim without re-allocating or reordering.
    """
    require(len(specs) > 0, "generate_menu_tables_header called with no menu specs")

    tp = target or _DEFAULT_TARGET
    fw_data = tp.fw_data
    fw_funcs = tp.fw_funcs
    valid_targets = tp.menu_valid_targets
    target_codes = tp.menu_target_codes
    target_meta_map = tp.menu_target_meta
    sub_domains_map = tp.menu_sub_domains
    slot_sub_title = tp.budgets.text_slot_sub_title
    slot_sub_opt_base = tp.budgets.text_slot_sub_opt_base
    slot_max = tp.budgets.text_slot_max
    list_capacity = tp.budgets.menu_list_capacity

    if allocated_items is not None:
        require(
            len(allocated_items) == len(specs),
            f"Pre-allocated menu items count ({len(allocated_items)}) disagrees with specs ({len(specs)})",
        )
        allocated = [dict(it) for it in allocated_items]
    else:
        allocated = allocate_menu_items(specs, slot_allocator=slot_allocator, target=target)

    by_target: dict[str, list[dict]] = {t: [] for t in valid_targets}
    for item in allocated:
        by_target[item["target"]].append(item)
    used_domains = active_sub_domains(specs, target=target)

    elements, sub_item0, target_stock_tables, canonical_sub_tr, canonical_ok_fn = _extract_stock_menu_tables(
        img,
        fw_data=fw_data,
        fw_funcs=fw_funcs,
        valid_targets=valid_targets,
        by_target=by_target,
        target_meta_map=target_meta_map,
        sub_domains_map=sub_domains_map,
        used_domains=used_domains,
    )

    guard_2ae = fw_funcs["fw_event_guard_2ae"]
    parent_guard = fw_funcs["fw_parent_guard"]
    leaf_slots = TextSlotAllocator(slot_sub_title - list_capacity - 1, slot_sub_title - 1)
    subtitle = leaf_slots.reserve("menu:subtitle", 1)
    list_base = leaf_slots.reserve("menu:scroll", list_capacity)

    spec_by_id = {s.id: s for s in specs}
    page_specs: list[PageSpec] = []
    for item in allocated:
        pspec = item.get("page_spec")
        if isinstance(pspec, PageSpec):
            page_specs.append(pspec)
        else:
            item_id = item["id"]
            require(item_id in spec_by_id, f"Allocated menu item '{item_id}' not found in menu_specs")
            page_specs.append(spec_by_id[item_id])

    lines: list[str] = [
        f"#define Z52_LIST_BASE {list_base}u",
        f"#define Z52_LIST_SUBTITLE {subtitle}u",
        "#define Z52_LIST_SUBTITLE_WIDGET 0x7fcu",
        "/* Auto-generated at build time from stock eg2270_0120i0.bi. Do not edit or commit. */",
        "#ifndef Z52_MENU_GEN_H",
        "#define Z52_MENU_GEN_H",
        "",
        f"#define Z52_MENU_ITEM_COUNT      {len(allocated)}u",
        f"#define Z52_SLOT_SUB_TITLE       {slot_sub_title}u",
        f"#define Z52_SLOT_SUB_OPT_BASE    {slot_sub_opt_base}u",
        f"#define Z52_MENU_SLOT_FONT_FIRST {subtitle}u",
        f"#define Z52_MENU_SLOT_FONT_LAST  {slot_max}u",
    ]
    for t_key in valid_targets:
        meta = target_meta_map[t_key]
        has_t = 1 if by_target[t_key] else 0
        reused_cnt = sum(1 for it in by_target[t_key] if it["reused_stock_row"] is not None)
        total_t = meta["stock_count"] + len(by_target[t_key]) - reused_cnt
        lines.append(f"#define {meta['has_macro']:<28} {has_t}u")
        lines.append(f"#define {meta['total_macro']:<28} {total_t}u")

    lines.extend(_emit_callback_declarations(page_specs, allocated))
    lines.extend(
        _emit_parent_tables(
            valid_targets=valid_targets,
            by_target=by_target,
            target_meta_map=target_meta_map,
            sub_domains_map=sub_domains_map,
            target_stock_tables=target_stock_tables,
            allocated=allocated,
            guard_2ae=guard_2ae,
            parent_guard=parent_guard,
        )
    )
    lines.extend(
        _emit_sub_transitions_and_elements(
            canonical_sub_tr=canonical_sub_tr,
            canonical_ok_fn=canonical_ok_fn,
            guard_2ae=guard_2ae,
            panel_guard_va=tp.budgets.panel_guard_va,
            list_capacity=list_capacity,
            elements=elements,
            slot_sub_title=slot_sub_title,
            subtitle=subtitle,
        )
    )
    widget_lines, entry_bindings = _emit_widget_descriptors(
        allocated=allocated,
        page_specs=page_specs,
        sub_item0=sub_item0,
        list_base=list_base,
        slot_sub_opt_base=slot_sub_opt_base,
        out_dir=out_path.parent,
    )
    lines.extend(widget_lines)
    lines.extend(
        _emit_master_entries_and_trampolines(
            allocated=allocated,
            page_specs=page_specs,
            entry_bindings=entry_bindings,
            valid_targets=valid_targets,
            by_target=by_target,
            target_codes=target_codes,
            target_meta_map=target_meta_map,
            sub_domains_map=sub_domains_map,
            used_domains=used_domains,
        )
    )
    lines.extend(_emit_confirm_dialog_tables(img, fw_data, guard_2ae))
    lines.append("#endif /* Z52_MENU_GEN_H */")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return allocated


def apply_menu_hooks(
    builder: PatchBuilder,
    ctx: BuildContext,
    menu_specs: Sequence[PageSpec],
    *,
    target: TargetProfile | None = None,
) -> None:
    """Install .data menu descriptor & handler hooks for all active targets and domains."""
    if not menu_specs:
        return
    valid_targets = target.menu_valid_targets if target is not None else MENU_VALID_TARGETS
    target_meta_map = target.menu_target_meta if target is not None else MENU_TARGET_META
    sub_domains_map = target.menu_sub_domains if target is not None else MENU_SUB_DOMAINS
    fw_funcs = target.fw_funcs if target is not None else FW_FUNCS

    counts_by_target = {t: 0 for t in valid_targets}
    for spec in menu_specs:
        counts_by_target[spec.target] += 1

    for t_key in valid_targets:
        added = counts_by_target[t_key]
        if added == 0:
            continue
        meta = target_meta_map[t_key]
        reused = min(added, len(meta.get("reuse_hidden_items", ())))
        total_rows = meta["stock_count"] + added - reused
        builder.put_u64(
            meta["rows_ptr_va"],
            ctx.symbols[meta["rows_sym"]],
            f"{t_key} menu rows pointer -> {meta['rows_sym']} ({total_rows} rows)",
            expected=meta["stock_rows"],
        )
        builder.put_u64(
            meta["events_ptr_va"],
            ctx.symbols[meta["events_sym"]],
            f"{t_key} menu events pointer -> {meta['events_sym']} ({total_rows} rows)",
            expected=meta["stock_events"],
        )
        if total_rows != meta["stock_count"]:
            builder.put_u16(
                meta["count_va"],
                total_rows,
                f"{t_key} menu row count: {meta['stock_count']} -> {total_rows}",
                expected=meta["stock_count"],
            )
        builder.put_u64(
            meta["entry_ptr_va"],
            ctx.symbols[meta["hook_entry_sym"]],
            f"{t_key} menu entry handler -> {meta['hook_entry_sym']}",
            expected=fw_funcs[meta["fw_entry_key"]],
        )
        builder.put_u64(
            meta["refresh_ptr_va"],
            ctx.symbols[meta["hook_refresh_sym"]],
            f"{t_key} menu refresh handler -> {meta['hook_refresh_sym']}",
            expected=fw_funcs[meta["fw_refresh_key"]],
        )

    for dom in active_sub_domains(menu_specs, target=target):
        dm = sub_domains_map[dom]
        builder.put_u64(
            dm["entry_ptr_va"],
            ctx.symbols[dm["hook_entry_sym"]],
            f"{dom} leaf sub-page {dm['page_id']:#x} entry handler -> {dm['hook_entry_sym']}",
            expected=fw_funcs[dm["fw_entry_key"]],
        )

    fw_data = target.fw_data if target is not None else FW_DATA
    if (
        hasattr(fw_data, "CONFIRM_ENTRY_PTR_VA")
        and hasattr(fw_data, "CONFIRM_EVENTS_PTR_VA")
    ):
        builder.put_u64(
            fw_data.CONFIRM_ENTRY_PTR_VA,
            ctx.symbols["z52_menu_confirm_entry"],
            "Native Yes/No confirm dialog (0x021) entry handler -> z52_menu_confirm_entry",
            expected=fw_funcs["fw_confirm_entry"],
        )
        builder.put_u64(
            fw_data.CONFIRM_EVENTS_PTR_VA,
            ctx.symbols["z52_confirm_events"],
            "Native Yes/No confirm dialog (0x021) events table -> z52_confirm_events",
            expected=fw_data.CONFIRM_STOCK_EVENTS,
        )
