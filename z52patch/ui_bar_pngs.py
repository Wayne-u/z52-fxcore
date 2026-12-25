"""Pure-stdlib build-time generator for adaptive small-block GRAY8 PNGs (v3).

Generates crisp 108x36 8-bit grayscale (color_type=0) PNGs for Nikon's native
right-column menu icon slot (Slot 43 png_service, flags=FW_PNG_ASSET_FLAGS_GRAY8).
Width 108px fits completely inside Nikon's fast Up/Down highlight redraw clip box
(~104px in 720p), preventing any left-edge block clipping on cursor movement.
Binary toggle rows (Z52_UI_BAR_TOGGLE) do not embed synthetic PNGs: they resolve
directly to Nikon's genuine 4-state stock ROM toggle PNGs at runtime via
z52_png_lookup_stock_asset().
"""
from __future__ import annotations

import struct
import zlib
from pathlib import Path

# 6 valid stock 108x36 GRAY8 icon slots (native 108x36 matches PNG_W=108 1:1 so Nikon's
# highlight-move layout cache NEVER shifts rows even after visiting other stock menus)
UI_BAR_ICON_IDS: tuple[int, ...] = (0x1324, 0x1325, 0x1326, 0x1327, 0x1328, 0x1329)
UI_BAR_ICON_SLOTS = len(UI_BAR_ICON_IDS)

PNG_W = 108
PNG_H = 36


def _png_chunk(tag: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)


def _encode_gray8_png(w: int, h: int, pixels: bytearray) -> bytes:
    raw = bytearray()
    for y in range(h):
        raw.append(0)  # filter type 0 (None)
        raw.extend(pixels[y * w : (y + 1) * w])
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + _png_chunk(b"IEND", b"")
    )


def _draw_rounded_block(
    pixels: bytearray,
    w: int,
    h: int,
    x0: int,
    y0: int,
    bw: int,
    bh: int,
    r: int,
    filled: bool,
) -> None:
    """Draw a crisp anti-aliased rounded small block (solid when filled, crisp frame+tint when unfilled)."""
    for dy in range(bh):
        py = y0 + dy
        if py < 0 or py >= h:
            continue
        cy = min(dy, bh - 1 - dy)
        for dx in range(bw):
            px = x0 + dx
            if px < 0 or px >= w:
                continue
            cx = min(dx, bw - 1 - dx)
            if cx < r and cy < r:
                ox = r - 0.5 - cx
                oy = r - 0.5 - cy
                dist = (ox * ox + oy * oy) ** 0.5
                if dist > r + 0.35:
                    continue
                edge_cov = max(0.0, min(1.0, (r + 0.35 - dist) / 0.9))
                is_border = dist >= (r - 1.6)
            else:
                edge_cov = 1.0
                is_border = (cx < 2) or (cy < 2)

            if filled:
                val = int(round(255.0 * edge_cov))
            else:
                base = 175.0 if is_border else 44.0
                val = int(round(base * edge_cov))
            if val > pixels[py * w + px]:
                pixels[py * w + px] = val


def render_bar_png(mode: int, value: int, count: int) -> bytes:
    """Render an adaptive N-block rounded bar PNG (108x36 GRAY8).

    mode == 1 (SEGMENTS): blocks 0..value-1 filled (value=0 -> all dim)
    mode == 2 (RADIO):    only block `value` filled (0..count-1)
    """
    pixels = bytearray(PNG_W * PNG_H)
    gap = 5 if count <= 4 else 3
    usable_w = 98
    bw = (usable_w - (count - 1) * gap) // count
    bh = 18
    r = 4 if bw >= 14 else 2
    total_w = count * bw + (count - 1) * gap
    start_x = (PNG_W - 4) - total_w  # right-aligned with 4px right padding
    y0 = (PNG_H - bh) // 2

    for k in range(count):
        if mode == 1:
            lit = k < value
        elif mode == 2:
            lit = (k == value)
        else:
            lit = False
        bx = start_x + k * (bw + gap)
        _draw_rounded_block(pixels, PNG_W, PNG_H, bx, y0, bw, bh, r, filled=lit)
    return _encode_gray8_png(PNG_W, PNG_H, pixels)


def generate_ui_bar_pngs_header(out_path: Path, counts: tuple[int, ...] = (3, 4)) -> None:
    """Emit gen/z52_ui_bar_pngs_gen.h with adaptive small-block GRAY8 PNGs."""
    unique_counts = sorted({c for c in counts if 2 <= c <= 8})
    if not unique_counts:
        unique_counts = [3, 4]

    lines: list[str] = [
        "/* Auto-generated adaptive small-block GRAY8 PNG icons. Do not edit. */",
        "#ifndef Z52_UI_BAR_PNGS_GEN_H",
        "#define Z52_UI_BAR_PNGS_GEN_H",
        "",
        "#include <stdint.h>",
        "",
        f"#define Z52_UI_BAR_ICON_SLOTS {UI_BAR_ICON_SLOTS}u",
        f"static const uint16_t k_z52_ui_bar_icon_ids[{UI_BAR_ICON_SLOTS}] = {{ "
        + ", ".join(f"{iid:#x}u" for iid in UI_BAR_ICON_IDS)
        + " };",
        "",
        "typedef struct z52_ui_bar_png_entry {",
        "    uint8_t        mode;",
        "    uint8_t        value;",
        "    uint8_t        count;",
        "    uint8_t        _pad;",
        "    uint32_t       size;",
        "    const uint8_t *data;",
        "} z52_ui_bar_png_entry_t;",
        "",
    ]

    entries: list[tuple[int, int, int, str, int]] = []
    for cnt in unique_counts:
        # Mode 1: SEGMENTS (value 0..cnt)
        for val in range(0, cnt + 1):
            sym = f"k_z52_bar_seg_c{cnt}_v{val}"
            png = render_bar_png(1, val, cnt)
            hex_bytes = ", ".join(f"0x{b:02x}u" for b in png)
            lines.append(f"static const uint8_t {sym}[{len(png)}] = {{ {hex_bytes} }};")
            entries.append((1, val, cnt, sym, len(png)))
        # Mode 2: RADIO (value 0..cnt-1; active index block lit)
        for val in range(0, cnt):
            sym = f"k_z52_bar_rad_c{cnt}_v{val}"
            png = render_bar_png(2, val, cnt)
            hex_bytes = ", ".join(f"0x{b:02x}u" for b in png)
            lines.append(f"static const uint8_t {sym}[{len(png)}] = {{ {hex_bytes} }};")
            entries.append((2, val, cnt, sym, len(png)))

    lines.extend([
        "",
        f"static const z52_ui_bar_png_entry_t k_z52_ui_bar_pngs[{len(entries)}] = {{",
    ])
    for mode, val, cnt, sym, sz in entries:
        lines.append(f"    {{{mode}u, {val}u, {cnt}u, 0u, {sz}u, {sym}}},")
    lines.extend([
        "};",
        "",
        "static inline int z52_ui_bar_lookup_png(",
        "    uint8_t mode, uint8_t value, uint8_t count,",
        "    const uint8_t **out_data, uint32_t *out_size) {",
        f"    for (uint32_t i = 0u; i < {len(entries)}u; i++) {{",
        "        const z52_ui_bar_png_entry_t *e = &k_z52_ui_bar_pngs[i];",
        "        if (e->mode == mode && e->value == value && e->count == count) {",
        "            *out_data = e->data;",
        "            *out_size = e->size;",
        "            return 1;",
        "        }",
        "    }",
        "    return 0;",
        "}",
        "",
        "#endif /* Z52_UI_BAR_PNGS_GEN_H */",
    ])

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
