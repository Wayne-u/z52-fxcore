"""Pure-stdlib build-time generator for adaptive small-block & stock toggle GRAY8 PNGs (v3).

Generates crisp 108x36 8-bit grayscale (color_type=0) PNGs for Nikon's native
right-column menu icon slot (Slot 43 png_service, flags=FW_PNG_ASSET_FLAGS_GRAY8).
Width 108px fits completely inside Nikon's fast Up/Down highlight redraw clip box
(~104px in 720p), preventing any left-edge block clipping on cursor movement while
keeping bars and right-aligned stock pill toggle switches pixel-aligned.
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

# Clean 5x9 bitmap glyphs for stock-style "O", "N", "F" inside toggle pill (scaled 2x -> 10x18)
_GLYPHS_5X9: dict[str, tuple[str, ...]] = {
    "O": (
        ".###.",
        "#...#",
        "#...#",
        "#...#",
        "#...#",
        "#...#",
        "#...#",
        "#...#",
        ".###.",
    ),
    "N": (
        "#...#",
        "##..#",
        "##..#",
        "#.#.#",
        "#.#.#",
        "#..##",
        "#..##",
        "#...#",
        "#...#",
    ),
    "F": (
        "#####",
        "#....",
        "#....",
        "#....",
        "####.",
        "#....",
        "#....",
        "#....",
        "#....",
    ),
}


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


def _rrect_sdf(px: float, py: float, x0: float, y0: float, x1: float, y1: float, r: float) -> float:
    """Signed distance to axis-aligned rounded rectangle (negative = inside, positive = outside)."""
    cx = (x0 + x1) * 0.5
    cy = (y0 + y1) * 0.5
    hx = (x1 - x0) * 0.5 - r
    hy = (y1 - y0) * 0.5 - r
    dx = max(abs(px - cx) - hx, 0.0)
    dy = max(abs(py - cy) - hy, 0.0)
    if dx > 0.0 or dy > 0.0:
        return (dx * dx + dy * dy) ** 0.5 - r
    return max(abs(px - cx) - (x1 - x0) * 0.5, abs(py - cy) - (y1 - y0) * 0.5)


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


def _draw_text_2x(pixels: bytearray, w: int, h: int, text: str, x0: int, y0: int, val: int) -> None:
    """Draw crisp 2x-scaled 5x9 bitmap glyphs with 2px letter spacing."""
    cx = x0
    for ch in text:
        g = _GLYPHS_5X9.get(ch)
        if g is None:
            cx += 6
            continue
        for ry, row in enumerate(g):
            for rx, bit in enumerate(row):
                if bit != "#":
                    continue
                for sy in range(2):
                    py = y0 + ry * 2 + sy
                    if py < 0 or py >= h:
                        continue
                    for sx in range(2):
                        px = cx + rx * 2 + sx
                        if 0 <= px < w:
                            pixels[py * w + px] = val
        cx += 10 + 3  # 10px glyph + 3px tracking


def render_toggle_png(on: bool) -> bytes:
    """Render stock Nikon right-aligned pill toggle switch (108x36 GRAY8).

    Matches Nikon Z5 II native toggle style (e.g. page 0x02E 'Enable DX image size'):
      - OFF: right-aligned hollow pill capsule + left vertical oval knob + crisp 'OFF'
      - ON:  right-aligned solid bright pill capsule + knocked-out 'ON' + right framed vertical oval knob
    """
    pixels = bytearray(PNG_W * PNG_H)
    pill_w = 96.0
    pill_h = 30.0
    x1 = float(PNG_W - 4)  # right-aligned with 4px right padding (matches bars)
    x0 = x1 - pill_w
    y0 = (PNG_H - pill_h) * 0.5
    y1 = y0 + pill_h
    r_pill = 15.0

    # Vertical oval knob dimensions inside capsule
    knob_w = 18.0
    knob_h = 22.0
    knob_r = 8.5
    ky0 = (PNG_H - knob_h) * 0.5
    ky1 = ky0 + knob_h
    if on:
        kx1 = x1 - 5.0
        kx0 = kx1 - knob_w
    else:
        kx0 = x0 + 5.0
        kx1 = kx0 + knob_w

    for py in range(PNG_H):
        fy = py + 0.5
        for px in range(PNG_W):
            fx = px + 0.5
            dp = _rrect_sdf(fx, fy, x0, y0, x1, y1, r_pill)
            if dp > 0.75:
                continue
            cov_p = max(0.0, min(1.0, 0.75 - dp))
            dk = _rrect_sdf(fx, fy, kx0, ky0, kx1, ky1, knob_r)

            if on:
                # Bright solid capsule; knob has a crisp dark ring separating it from the filled track
                val = 255.0 * cov_p
                if dk <= 2.2:
                    if dk >= -0.2:
                        # 2.4px dark separation ring around knob
                        ring_cov = max(0.0, min(1.0, min(2.2 - dk, dk + 0.8)))
                        val = val * (1.0 - ring_cov)
                    else:
                        # Solid bright inner knob
                        val = 255.0
                pixels[py * PNG_W + px] = int(round(max(0.0, min(255.0, val))))
            else:
                # Hollow capsule with 2px border; left vertical oval knob with 2px border + soft tint
                val = 0.0
                if dp >= -2.2:
                    border_cov = min(cov_p, max(0.0, min(1.0, dp + 2.4)))
                    val = max(val, 175.0 * border_cov)
                if dk <= 0.75:
                    cov_k = max(0.0, min(1.0, 0.75 - dk))
                    if dk >= -2.0:
                        val = max(val, 195.0 * cov_k)
                    else:
                        val = max(val, 80.0 * cov_k)
                pixels[py * PNG_W + px] = int(round(max(0.0, min(255.0, val))))

    # Text inside capsule: 'ON' on left (knocked out to 0) when ON; 'OFF' on right (bright 210) when OFF
    ty = (PNG_H - 18) // 2
    if on:
        # 'ON' = 2*10 + 3 = 23px wide, centered in left track [x0+10 .. kx0-4]
        _draw_text_2x(pixels, PNG_W, PNG_H, "ON", int(x0 + 20), ty, 0)
    else:
        # 'OFF' = 3*10 + 6 = 36px wide, centered in right track [kx1+4 .. x1-8]
        _draw_text_2x(pixels, PNG_W, PNG_H, "OFF", int(kx1 + 12), ty, 210)

    return _encode_gray8_png(PNG_W, PNG_H, pixels)


def render_bar_png(mode: int, value: int, count: int) -> bytes:
    """Render an adaptive N-block rounded bar PNG or stock toggle switch PNG (108x36 GRAY8).

    mode == 1 (SEGMENTS): blocks 0..value-1 filled (value=0 -> all dim)
    mode == 2 (RADIO):    only block `value` filled (0..count-1)
    mode == 3 (TOGGLE):   stock Nikon right-aligned pill switch (0=OFF, 1=ON)
    """
    if mode == 3:
        return render_toggle_png(value != 0)
    pixels = bytearray(PNG_W * PNG_H)
    gap = 5 if count <= 4 else 3
    usable_w = 98
    bw = (usable_w - (count - 1) * gap) // count
    bh = 18
    r = 4 if bw >= 14 else 2
    total_w = count * bw + (count - 1) * gap
    start_x = (PNG_W - 4) - total_w  # right-aligned with 4px right padding (matches toggle pill)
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
    """Emit gen/z52_ui_bar_pngs_gen.h with adaptive small-block & stock toggle GRAY8 PNGs."""
    unique_counts = sorted({c for c in counts if 2 <= c <= 8})
    if not unique_counts:
        unique_counts = [3, 4]

    lines: list[str] = [
        "/* Auto-generated adaptive small-block & stock toggle GRAY8 PNG icons. Do not edit. */",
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

    # Mode 3: TOGGLE (stock right-aligned pill switch: value 0=OFF, 1=ON, count=2)
    for val in (0, 1):
        sym = f"k_z52_bar_tog_v{val}"
        png = render_toggle_png(val != 0)
        hex_bytes = ", ".join(f"0x{b:02x}u" for b in png)
        lines.append(f"static const uint8_t {sym}[{len(png)}] = {{ {hex_bytes} }};")
        entries.append((3, val, 2, sym, len(png)))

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
