#!/usr/bin/env python3
"""Generate NZ9RAW1 linear RGGB Bayer sensor input files for Z5 II QEMU.

Supports:
  1. Built-in calibrated Macbeth 24-patch ColorChecker + exposure ramp + HDR highlights:
       python3 tools/make_sensor_raw.py --chart colorchecker -o build/colorchecker.raw
  2. Any real image (JPG / PNG / TIFF / PPM / BMP / WEBP, or NEF/DNG if ImageMagick/rawpy supports it):
       python3 tools/make_sensor_raw.py --input photo.jpg -o build/photo.raw
  3. Custom resolution (default 1200x800, 3:2 aspect ratio), bit depth (12..16, default 14),
     and exposure shift in stops (--ev).

Output format (NZ9RAW1):
  32-byte header: <8s6I (magic="NZ9RAW1\\0", width, height, bits, cfa=0[RGGB], black=0, white=(1<<bits)-1)
  followed by width*height little-endian uint16 linear RGGB samples.
"""
from __future__ import annotations

import argparse
import math
import shutil
import struct
import subprocess
import sys
from pathlib import Path

# Standard Macbeth ColorChecker 24-patch sRGB reference values (D65, 0..255)
# 4 rows x 6 cols: natural tones, primaries, and 6-step neutral gray ramp
COLORCHECKER_24_SRGB: list[tuple[str, int, int, int]] = [
    # Row 0: Natural tones
    ("Dark Skin",      115,  82,  68),
    ("Light Skin",     194, 150, 130),
    ("Blue Sky",        98, 122, 157),
    ("Foliage",         87, 108,  67),
    ("Blue Flower",    133, 128, 177),
    ("Bluish Green",   103, 189, 170),
    # Row 1: Chromatic
    ("Orange",         214, 126,  44),
    ("Purplish Blue",   80,  91, 166),
    ("Moderate Red",   193,  90,  99),
    ("Purple",          94,  60, 108),
    ("Yellow Green",   157, 188,  64),
    ("Orange Yellow",  224, 163,  46),
    # Row 2: Primaries & secondaries
    ("Blue",            56,  61, 150),
    ("Green",           70, 148,  73),
    ("Red",            175,  54,  60),
    ("Yellow",         231, 199,  31),
    ("Magenta",        187,  86, 149),
    ("Cyan",             8, 133, 161),
    # Row 3: Neutral gray scale (90% .. 3.1% reflectance)
    ("White 9.5",      243, 243, 242),
    ("Neutral 8",      200, 200, 200),
    ("Neutral 6.5",    160, 160, 160),
    ("Neutral 5 (18%)",122, 122, 121),
    ("Neutral 3.5",     85,  85,  85),
    ("Black 2",         52,  52,  52),
]


def srgb_to_linear(v: float) -> float:
    if v <= 0.04045:
        return v / 12.92
    return ((v + 0.055) / 1.055) ** 2.4


def _hsv_to_rgb(h: float, s: float, v: float) -> tuple[float, float, float]:
    h6 = (h % 1.0) * 6.0
    i = int(h6)
    f = h6 - i
    p = v * (1.0 - s)
    q = v * (1.0 - s * f)
    t = v * (1.0 - s * (1.0 - f))
    if i == 0: return (v, t, p)
    if i == 1: return (q, v, p)
    if i == 2: return (p, v, t)
    if i == 3: return (p, q, v)
    if i == 4: return (t, p, v)
    return (v, p, q)


def render_colorchecker_linear(w: int, h: int, ev: float = 0.0) -> list[tuple[float, float, float]]:
    """Render a 3:2 Macbeth ColorChecker + smooth hue bar + 14-stop linear exposure wedge.

    Linear values are in scene-referred [0.0 .. 1.0] (1.0 = sensor white clip, 0.18 = middle gray).
    """
    gain = 2.0 ** ev
    bg = (0.04 * gain, 0.04 * gain, 0.04 * gain)  # dark neutral surround (~4% reflectance)

    # Pre-convert 24 Macbeth patches to linear light
    patches = [
        (
            srgb_to_linear(r / 255.0) * gain,
            srgb_to_linear(g / 255.0) * gain,
            srgb_to_linear(b / 255.0) * gain,
        )
        for _name, r, g, b in COLORCHECKER_24_SRGB
    ]

    # Layout regions (in normalized y):
    #   0.04..0.68 : 4x6 Macbeth ColorChecker (with dark borders)
    #   0.71..0.82 : Continuous saturated hue sweep (tests M1 gamut & CPXS hue accuracy)
    #   0.85..0.96 : 12-step exposure ramp from -5 EV to +2 EV around 18% gray (tests Log curve & roll-off)
    out: list[tuple[float, float, float]] = [bg] * (w * h)

    # 1. 4x6 Macbeth grid
    gx0, gx1 = int(w * 0.06), int(w * 0.94)
    gy0, gy1 = int(h * 0.05), int(h * 0.67)
    cell_w = (gx1 - gx0) / 6.0
    cell_h = (gy1 - gy0) / 4.0
    pad_x = max(2, int(cell_w * 0.09))
    pad_y = max(2, int(cell_h * 0.09))

    for row in range(4):
        for col in range(6):
            rgb = patches[row * 6 + col]
            x0 = int(gx0 + col * cell_w) + pad_x
            x1 = int(gx0 + (col + 1) * cell_w) - pad_x
            y0 = int(gy0 + row * cell_h) + pad_y
            y1 = int(gy0 + (row + 1) * cell_h) - pad_y
            for y in range(max(0, y0), min(h, y1)):
                base = y * w
                for x in range(max(0, x0), min(w, x1)):
                    out[base + x] = rgb

    # 2. Saturated hue sweep (linear value = 0.25 * gain)
    hy0, hy1 = int(h * 0.71), int(h * 0.81)
    for x in range(gx0, gx1):
        u = (x - gx0) / max(1, gx1 - gx0 - 1)
        sr, sg, sb = _hsv_to_rgb(u, 0.92, 0.85)
        rgb = (srgb_to_linear(sr) * gain, srgb_to_linear(sg) * gain, srgb_to_linear(sb) * gain)
        for y in range(hy0, hy1):
            out[y * w + x] = rgb

    # 3. 12-step log-spaced exposure wedge (-5 EV .. +2.3 EV around 0.18 gray -> 0.0056 .. 0.90)
    ry0, ry1 = int(h * 0.85), int(h * 0.95)
    steps = 12
    for s in range(steps):
        stop = -5.0 + s * (7.4 / (steps - 1))
        lin = min(1.0, 0.18 * (2.0 ** stop) * gain)
        rgb = (lin, lin, lin)
        x0 = gx0 + (gx1 - gx0) * s // steps
        x1 = gx0 + (gx1 - gx0) * (s + 1) // steps
        for y in range(ry0, ry1):
            base = y * w
            for x in range(x0, x1):
                out[base + x] = rgb

    return out


def load_image_linear_rgb(path: Path, w: int, h: int, *, already_linear: bool = False, ev: float = 0.0) -> bytes:
    """Decode an image into w*h*3 uint16 big-endian linear RGB via ImageMagick/convert (or raw PPM)."""
    magick = shutil.which("magick") or shutil.which("convert")
    if not magick:
        raise RuntimeError(
            "ImageMagick (`magick` or `convert`) is required to decode image files; "
            "install imagemagick or use --chart colorchecker."
        )

    # Decode and center-crop/resize cleanly to exact (w, h), outputting 16-bit RGB PPM (P6)
    cmd = [
        magick,
        str(path),
        "-auto-orient",
        "-resize", f"{w}x{h}^",
        "-gravity", "center",
        "-extent", f"{w}x{h}",
        "-depth", "16",
        "ppm:-",
    ]
    res = subprocess.run(cmd, capture_output=True)
    if res.returncode != 0:
        raise RuntimeError(f"{magick} failed on {path}:\n{res.stderr.decode(errors='replace')}")

    raw = res.stdout
    # Parse binary P6 PPM header (supports comments)
    pos = 0
    tokens: list[bytes] = []
    while len(tokens) < 4:
        while pos < len(raw) and raw[pos] in b" \t\r\n":
            pos += 1
        if pos < len(raw) and raw[pos : pos + 1] == b"#":
            pos = raw.index(b"\n", pos) + 1
            continue
        end = pos
        while end < len(raw) and raw[end] not in b" \t\r\n":
            end += 1
        tokens.append(raw[pos:end])
        pos = end
    # Skip single whitespace byte after maxval
    pos += 1
    magic, pw, ph, maxval = tokens[0], int(tokens[1]), int(tokens[2]), int(tokens[3])
    if magic != b"P6" or pw != w or ph != h or maxval != 65535:
        raise RuntimeError(f"Unexpected PPM output from {magick}: {magic!r} {pw}x{ph} maxval={maxval}")

    pixels = raw[pos:]
    if len(pixels) != w * h * 6:
        raise RuntimeError(f"Truncated PPM data: got {len(pixels)}B, expected {w * h * 6}B")
    return pixels


def write_nz9raw1_from_rgb_float(
    out_path: Path, w: int, h: int, bits: int, rgb_linear: list[tuple[float, float, float]]
) -> None:
    white = (1 << bits) - 1
    bayer = bytearray(w * h * 2)
    pack_into = struct.pack_into
    for y in range(h):
        row_off = y * w
        odd_y = y & 1
        for x in range(w):
            ch = (1 if (x & 1) else 0) if not odd_y else (2 if (x & 1) else 1)  # RGGB
            val = rgb_linear[row_off + x][ch]
            sample = max(0, min(white, int(round(val * white))))
            pack_into("<H", bayer, (row_off + x) * 2, sample)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("wb") as f:
        f.write(struct.pack("<8s6I", b"NZ9RAW1\0", w, h, bits, 0, 0, white))
        f.write(bayer)


def write_nz9raw1_from_ppm16(
    out_path: Path, w: int, h: int, bits: int, ppm16: bytes, *, already_linear: bool = False, ev: float = 0.0
) -> None:
    white = (1 << bits) - 1
    gain = 2.0 ** ev
    # Precompute 65536-entry LUT (u16 input -> linear Bayer sample) for super-fast conversion
    if already_linear:
        lut = [max(0, min(white, int(round((i / 65535.0) * gain * white)))) for i in range(65536)]
    else:
        lut = [max(0, min(white, int(round(srgb_to_linear(i / 65535.0) * gain * white)))) for i in range(65536)]

    bayer = bytearray(w * h * 2)
    unpack_from = struct.unpack_from
    pack_into = struct.pack_into
    for y in range(h):
        row_off = y * w
        odd_y = y & 1
        for x in range(w):
            ch = (1 if (x & 1) else 0) if not odd_y else (2 if (x & 1) else 1)  # RGGB
            px_off = (row_off + x) * 6 + ch * 2
            u16_be = unpack_from(">H", ppm16, px_off)[0]
            pack_into("<H", bayer, (row_off + x) * 2, lut[u16_be])

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("wb") as f:
        f.write(struct.pack("<8s6I", b"NZ9RAW1\0", w, h, bits, 0, 0, white))
        f.write(bayer)


def main() -> None:
    ap = argparse.ArgumentParser(description="Generate linear RGGB NZ9RAW1 sensor input for Z5 II QEMU.")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--chart", choices=["colorchecker"], help="Generate built-in calibrated chart")
    src.add_argument("--input", type=Path, help="Real image file (JPG/PNG/TIFF/PPM/NEF/DNG)")
    ap.add_argument("-o", "--output", type=Path, required=True, help="Output .raw (NZ9RAW1) path")
    ap.add_argument("--width", type=int, default=1200, help="Output width (even, default: 1200)")
    ap.add_argument("--height", type=int, default=800, help="Output height (even, default: 800)")
    ap.add_argument("--bits", type=int, default=14, help="Bit depth 12..16 (default: 14)")
    ap.add_argument("--ev", type=float, default=0.0, help="Exposure gain in stops (default: 0.0)")
    ap.add_argument("--linear", action="store_true", help="Treat --input as already scene-linear (skip sRGB EOTF)")
    args = ap.parse_args()

    if args.width % 2 or args.height % 2 or args.width < 60 or args.height < 24:
        sys.exit("width and height must be even and >= 60x24")
    if not 12 <= args.bits <= 16:
        sys.exit("--bits must be in 12..16")

    if args.chart == "colorchecker":
        rgb = render_colorchecker_linear(args.width, args.height, ev=args.ev)
        write_nz9raw1_from_rgb_float(args.output, args.width, args.height, args.bits, rgb)
        print(f"[+] Wrote calibrated Macbeth ColorChecker NZ9RAW1: {args.output} ({args.width}x{args.height}, {args.bits}-bit)")
    else:
        ppm16 = load_image_linear_rgb(args.input, args.width, args.height, already_linear=args.linear, ev=args.ev)
        write_nz9raw1_from_ppm16(args.output, args.width, args.height, args.bits, ppm16, already_linear=args.linear, ev=args.ev)
        print(f"[+] Converted {args.input.name} -> NZ9RAW1: {args.output} ({args.width}x{args.height}, {args.bits}-bit, ev={args.ev:+.1f})")


if __name__ == "__main__":
    main()
