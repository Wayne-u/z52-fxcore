"""Declarative UI Page, Widget, and Bilingual Text schema (v3 Batch 6b).

Features declare menus with ``PageSpec`` + ``Text(zh, en)`` + typed widget specs
(``ChoiceWidget``, ``ToggleWidget``, ``PanelWidget``, ``ListWidget``,
``AssetManagerWidget``). Build-time validation enforces:
  - Non-empty ``zh`` and ``en`` strings
  - UTF-16LE length <= 24 BMP code units (C1.20 fw_text_store_utf8 51 B buffer)
  - Every character in non-ASCII ``zh`` strings exists in C1.20 face[2] cmap
    (zero missing-glyph tofu boxes on camera)
  - Globally unique page IDs and panel row IDs
  - Valid step sizes and numeric bounds on panel rows
"""
from __future__ import annotations

import functools
import struct
from dataclasses import dataclass
from pathlib import Path

from .image import ROOT, Image, require
from .target import load_target

_DEFAULT_TARGET = load_target()
MENU_VALID_TARGETS = _DEFAULT_TARGET.menu_valid_targets
STOCK_EG_PATH = ROOT / "local" / "unpacked_z52" / _DEFAULT_TARGET.stock_eg_filename
FACE2_VA = _DEFAULT_TARGET.budgets.face2_va
FACE2_SIZE = _DEFAULT_TARGET.budgets.face2_size
UTF16_MAX_CODE_UNITS = 24


@functools.lru_cache(maxsize=4)
def c120_face2_glyphs(
    eg_path: Path = STOCK_EG_PATH,
    *,
    face2_va: int = FACE2_VA,
    face2_size: int = FACE2_SIZE,
) -> frozenset[str] | None:
    """Decode target Simplified Chinese face[2] exact BMP glyph set."""
    if not eg_path.is_file() or face2_va == 0 or face2_size <= 0:
        return None
    raw = eg_path.read_bytes()[:-2]
    img = Image(raw)
    f2 = img.read(face2_va, face2_size)
    p = 0x57
    chars: set[str] = set()
    prev = -1
    while p + 6 <= len(f2):
        flag, cp, _gid, cnt = struct.unpack_from("<BHHB", f2, p)
        if flag != 0 or (cp <= prev and len(chars) > 10) or cnt == 0:
            break
        for k in range(cnt):
            chars.add(chr(cp + k))
        prev = cp + cnt - 1
        p += 6
    return frozenset(chars)


def validate_bilingual_string(s: str, *, field_name: str, check_face2: bool = False) -> None:
    require(isinstance(s, str) and len(s) > 0, f"{field_name} must be a non-empty string")
    u16_len = len(s.encode("utf-16-le")) // 2
    require(
        u16_len <= UTF16_MAX_CODE_UNITS,
        f"{field_name}={s!r} exceeds {UTF16_MAX_CODE_UNITS} UTF-16 code units ({u16_len})",
    )
    if check_face2 and any(ord(ch) >= 0x80 for ch in s):
        glyphs = c120_face2_glyphs()
        if glyphs is not None:
            missing = [ch for ch in s if ch not in glyphs]
            require(
                not missing,
                f"{field_name}={s!r} contains characters missing from C1.20 face[2]: {''.join(missing)!r}",
            )


@dataclass(frozen=True)
class Text:
    """Bilingual UI text entry (Simplified Chinese + English)."""

    zh: str
    en: str

    def __post_init__(self) -> None:
        validate_bilingual_string(self.en, field_name="Text.en", check_face2=False)
        validate_bilingual_string(self.zh, field_name="Text.zh", check_face2=True)


@dataclass(frozen=True)
class ChoiceWidget:
    """Declarative single-choice list widget (immediate commit, checkmark, parent right-value)."""

    options: tuple[Text, ...]
    get_fn: str
    pick_fn: str
    short_options: tuple[Text, ...] = ()
    get_short_label_fn: str | None = None
    setting_key: str | None = None
    confirm_prompt: Text | None = None
    row_bars: tuple[tuple[str, int, int], ...] = ()

    def __post_init__(self) -> None:
        require(1 <= len(self.options) <= 9, f"ChoiceWidget must have 1..9 options (got {len(self.options)})")
        if self.short_options:
            require(
                len(self.short_options) == len(self.options),
                f"ChoiceWidget short_options ({len(self.short_options)}) must match options ({len(self.options)})",
            )
        if self.row_bars:
            require(
                len(self.row_bars) == len(self.options),
                f"ChoiceWidget row_bars ({len(self.row_bars)}) must match options ({len(self.options)})",
            )
            for mode, val, cnt in self.row_bars:
                require(mode in ("none", "segments", "radio"), f"ChoiceWidget invalid row_bar mode: {mode!r}")
                if mode != "none":
                    require(2 <= cnt <= 8, f"ChoiceWidget row_bar count must be 2..8 (got {cnt})")
                    require(0 <= val <= cnt, f"ChoiceWidget row_bar value {val} out of range 0..{cnt}")
        require(self.get_fn.isidentifier(), f"ChoiceWidget invalid get_fn: {self.get_fn!r}")
        require(self.pick_fn.isidentifier(), f"ChoiceWidget invalid pick_fn: {self.pick_fn!r}")
        if self.get_short_label_fn is not None:
            require(
                self.get_short_label_fn.isidentifier(),
                f"ChoiceWidget invalid get_short_label_fn: {self.get_short_label_fn!r}",
            )


@dataclass(frozen=True)
class ToggleWidget:
    """Declarative 2-state binary switch (renders stock right-aligned toggle icon, omits ON/OFF text)."""

    options: tuple[Text, Text]
    get_fn: str
    pick_fn: str
    short_options: tuple[Text, Text] | tuple[()] = ()
    setting_key: str | None = None

    def __post_init__(self) -> None:
        require(len(self.options) == 2, "ToggleWidget must have exactly 2 options")
        if self.short_options:
            require(len(self.short_options) == 2, "ToggleWidget short_options must have 2 entries")
        require(self.get_fn.isidentifier(), f"ToggleWidget invalid get_fn: {self.get_fn!r}")
        require(self.pick_fn.isidentifier(), f"ToggleWidget invalid pick_fn: {self.pick_fn!r}")


@dataclass(frozen=True)
class PanelRowSpec:
    """Declarative row control inside a PanelWidget (STEPPER, RADIO, or stock-style TOGGLE)."""

    id: str
    label: Text
    values: tuple[Text, ...]
    get_fn: str
    set_fn: str
    kind: str = "stepper"  # "stepper" (clamped + SEGMENTS) | "radio" (cyclic + RADIO) | "toggle" (stock switch icon, no ON/OFF text)
    is_disabled_fn: str | None = None

    def __post_init__(self) -> None:
        require(bool(self.id), "PanelRowSpec.id must not be empty")
        require(self.kind in ("stepper", "radio", "toggle"), f"PanelRowSpec '{self.id}' invalid kind: {self.kind!r}")
        if self.kind == "toggle":
            require(
                len(self.values) in (0, 2),
                f"PanelRowSpec '{self.id}' toggle must have 0 or 2 values (got {len(self.values)})",
            )
        else:
            require(2 <= len(self.values) <= 8, f"PanelRowSpec '{self.id}' must have 2..8 values (got {len(self.values)})")
        require(self.get_fn.isidentifier(), f"PanelRowSpec '{self.id}' invalid get_fn: {self.get_fn!r}")
        require(self.set_fn.isidentifier(), f"PanelRowSpec '{self.id}' invalid set_fn: {self.set_fn!r}")
        if self.is_disabled_fn is not None:
            require(
                self.is_disabled_fn.isidentifier(),
                f"PanelRowSpec '{self.id}' invalid is_disabled_fn: {self.is_disabled_fn!r}",
            )


@dataclass(frozen=True)
class PanelWidget:
    """Declarative multi-row parameter panel composed of independent PanelRowSpec controls."""

    rows: tuple[PanelRowSpec, ...]
    get_fn: str
    short_options: tuple[Text, ...] = ()
    get_short_label_fn: str | None = None

    def __post_init__(self) -> None:
        require(1 <= len(self.rows) <= 6, f"PanelWidget must have 1..6 rows (got {len(self.rows)})")
        row_ids = [r.id for r in self.rows]
        require(len(set(row_ids)) == len(row_ids), f"Duplicate PanelRowSpec id in {row_ids}")
        require(self.get_fn.isidentifier(), f"PanelWidget invalid get_fn: {self.get_fn!r}")
        require(
            bool(self.short_options) or self.get_short_label_fn is not None,
            "PanelWidget requires either short_options or get_short_label_fn for parent right-value",
        )
        if self.get_short_label_fn is not None:
            require(
                self.get_short_label_fn.isidentifier(),
                f"PanelWidget invalid get_short_label_fn: {self.get_short_label_fn!r}",
            )


@dataclass(frozen=True)
class ListWidget:
    """Declarative dynamic scrolling selector list (e.g. 16-slot LUT / shutter sound)."""

    options: tuple[Text, ...]
    get_fn: str
    pick_fn: str
    on_open_fn: str
    get_option_label_fn: str
    short_options: tuple[Text, ...] = ()
    get_short_label_fn: str | None = None

    def __post_init__(self) -> None:
        require(1 <= len(self.options) <= 17, f"ListWidget must have 1..17 options (got {len(self.options)})")
        if self.short_options:
            require(len(self.short_options) == len(self.options), "ListWidget short_options length mismatch")
        for fname, val in (
            ("get_fn", self.get_fn),
            ("pick_fn", self.pick_fn),
            ("on_open_fn", self.on_open_fn),
            ("get_option_label_fn", self.get_option_label_fn),
        ):
            require(val.isidentifier(), f"ListWidget invalid {fname}: {val!r}")
        if self.get_short_label_fn is not None:
            require(
                self.get_short_label_fn.isidentifier(),
                f"ListWidget invalid get_short_label_fn: {self.get_short_label_fn!r}",
            )


@dataclass(frozen=True)
class AssetManagerWidget:
    """Declarative multi-layer ViewStack asset manager (Home -> FileBrowser -> [Options] -> Slots + Confirm)."""

    desc_sym: str
    capacity: int = 64

    def __post_init__(self) -> None:
        require(self.desc_sym.isidentifier(), f"AssetManagerWidget invalid desc_sym: {self.desc_sym!r}")
        require(1 <= self.capacity <= 64, f"AssetManagerWidget capacity must be 1..64 (got {self.capacity})")


WidgetSpec = ChoiceWidget | ToggleWidget | PanelWidget | ListWidget | AssetManagerWidget


@dataclass(frozen=True)
class PageSpec:
    """Declarative native menu entry + ViewStack root page specification."""

    id: str
    title: Text
    widget: WidgetSpec
    after_stock_row: int = 9
    target: str = "video"
    category: str = "video"
    on_parent_refresh_fn: str | None = None

    def __post_init__(self) -> None:
        require(bool(self.id), "PageSpec.id must not be empty")
        require(self.target in MENU_VALID_TARGETS, f"PageSpec '{self.id}' invalid target: {self.target!r}")
        if self.on_parent_refresh_fn is not None:
            require(
                self.on_parent_refresh_fn.isidentifier(),
                f"PageSpec '{self.id}' invalid on_parent_refresh_fn: {self.on_parent_refresh_fn!r}",
            )

    @property
    def widget_kind(self) -> str:
        if isinstance(self.widget, ChoiceWidget):
            return "choice"
        if isinstance(self.widget, ToggleWidget):
            return "toggle"
        if isinstance(self.widget, PanelWidget):
            return "panel"
        if isinstance(self.widget, ListWidget):
            return "list"
        if isinstance(self.widget, AssetManagerWidget):
            return "asset_manager"
        raise TypeError(f"Unsupported widget type: {type(self.widget)!r}")
