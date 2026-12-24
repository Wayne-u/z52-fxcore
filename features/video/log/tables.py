"""Build-time LUT & View Assist matrix generator for Z5 II C1.20 Multi-Log."""
from __future__ import annotations

import math
import struct
from pathlib import Path

from z52patch.image import Image
from z52patch.target import TargetProfile, load_target


def _slog3_c10(x: float) -> float:
    if x >= 0.01125:
        return 420.0 + math.log10((x + 0.01) / (0.18 + 0.01)) * 261.5
    return (x * (171.2102946929 - 95.0) / 0.01125) + 95.0


def _log3g10_c10(x: float) -> float:
    xp = x + 0.01
    y = xp * 15.1927 if xp < 0.0 else 0.224282 * math.log10(xp * 155.975327 + 1.0)
    return max(0.0, min(1.0, y)) * 1023.0


def _inv3(m: list[list[float]]) -> list[list[float]]:
    a, b, c = m[0]
    d, e, f = m[1]
    g, h, i = m[2]
    det = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    return [
        [(e * i - f * h) / det, (c * h - b * i) / det, (b * f - c * e) / det],
        [(f * g - d * i) / det, (a * i - c * g) / det, (c * d - a * f) / det],
        [(d * h - e * g) / det, (b * g - a * h) / det, (a * e - b * d) / det],
    ]


def _matmul(a: list[list[float]], b: list[list[float]]) -> list[list[float]]:
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def _rgb_to_xyz(rx: float, ry: float, gx: float, gy: float, bx: float, by: float) -> list[list[float]]:
    wx, wy = 0.3127, 0.3290
    m = [
        [rx / ry, gx / gy, bx / by],
        [1.0, 1.0, 1.0],
        [(1.0 - rx - ry) / ry, (1.0 - gx - gy) / gy, (1.0 - bx - by) / by],
    ]
    w = [wx / wy, 1.0, (1.0 - wx - wy) / wy]
    mi = _inv3(m)
    s = [sum(mi[r][c] * w[c] for c in range(3)) for r in range(3)]
    return [[m[r][c] * s[c] for c in range(3)] for r in range(3)]


def _quantize_q10(mat: list[list[float]]) -> list[int]:
    out: list[int] = []
    for row in mat:
        q = [int(round(v * 1024.0)) for v in row]
        diff = 1024 - sum(q)
        idx = max(range(3), key=lambda k: abs(q[k]))
        q[idx] += diff
        out.extend(q)
    return out


def _pack_va_mat(q10: list[int]) -> bytes:
    for v in q10:
        if v < -2048 or v > 2047:
            raise ValueError(f"EXPEED 7 DISP VA 12-bit signed Q10 overflow: {v} not in [-2048, 2047]")
    return b"\x01\x01" + struct.pack("<9h", *q10) + b"\x01\x00\x00\x00"


def _rescale_va_mat_and_curb(
    mat: list[list[float]],
    curb_128: bytes,
    max_q10: int = 2040,
) -> tuple[list[int], bytes]:
    """Scale a 3x3 DISP VA matrix into 12-bit signed Q10 [-2048, +2047] and compensate
    Curve B by v -> v / alpha so CurveB'(alpha * M * a) == CurveB(M * a) with zero color shift."""
    peak = max(abs(v) for row in mat for v in row)
    limit = max_q10 / 1024.0
    if peak <= limit:
        return _quantize_q10(mat), curb_128

    alpha = limit / peak
    scaled_mat = [[v * alpha for v in row] for row in mat]
    q10: list[int] = []
    for row in scaled_mat:
        q = [max(-2048, min(2047, int(round(v * 1024.0)))) for v in row]
        q10.extend(q)

    ys = list(struct.unpack_from("<33H", curb_128, 0))
    xs = [0] + list(struct.unpack_from("<31H", curb_128, 66)) + [8192]

    def eval_curb(xv: float) -> int:
        if xv <= 0.0:
            return ys[0]
        if xv >= 8192.0:
            return ys[32]
        for j in range(32):
            if xs[j] <= xv <= xs[j + 1]:
                dx = xs[j + 1] - xs[j]
                t = (xv - xs[j]) / dx if dx > 0 else 0.0
                return max(0, min(8190, int(round(ys[j] + t * (ys[j + 1] - ys[j])))))
        return ys[32]

    new_ys = [eval_curb(x / alpha) for x in xs]
    new_curb = struct.pack("<33H", *new_ys) + curb_128[66:]
    return q10, new_curb


VA_CURVEB_SLOG3_LCD = bytes([
    0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x01,0x00,
    0x01,0x00,0x09,0x00,0x61,0x00,0x15,0x01,0xa7,0x01,0x8b,0x02,0x4b,0x03,0xd9,0x04,
    0x68,0x06,0x79,0x09,0xd9,0x0c,0xfd,0x12,0x5a,0x17,0xf0,0x19,0xb4,0x1b,0xe3,0x1c,
    0xb8,0x1d,0x4f,0x1e,0xc0,0x1e,0xfb,0x1e,0xc3,0x1f,0xcc,0x1f,0xcc,0x1f,0xcc,0x1f,
    0xcc,0x1f,0x02,0x00,0x04,0x00,0x06,0x00,0x08,0x00,0x0c,0x00,0x10,0x00,0x18,0x00,
    0x20,0x00,0x30,0x00,0x40,0x00,0x60,0x00,0x80,0x00,0xc0,0x00,0x00,0x01,0x80,0x01,
    0x00,0x02,0x00,0x03,0x00,0x04,0x00,0x06,0x00,0x08,0x00,0x0a,0x00,0x0c,0x00,0x0e,
    0x00,0x10,0x00,0x12,0x00,0x14,0x00,0x16,0x00,0x18,0x00,0x1a,0x00,0x1c,0x00,0x1e,
])

VA_CURVEB_SLOG3_EVF = bytes([
    0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x01,0x00,0x01,0x00,0x19,0x00,
    0x50,0x00,0x1f,0x01,0x3d,0x02,0x44,0x03,0xcd,0x03,0xbb,0x04,0x95,0x05,0x38,0x07,
    0xd5,0x08,0xf0,0x0b,0x49,0x0f,0x84,0x14,0x43,0x18,0x85,0x1a,0x0f,0x1c,0x1c,0x1d,
    0xd9,0x1d,0x5f,0x1e,0xc9,0x1e,0xfe,0x1e,0xc3,0x1f,0xcc,0x1f,0xcc,0x1f,0xcc,0x1f,
    0xcc,0x1f,0x02,0x00,0x04,0x00,0x06,0x00,0x08,0x00,0x0c,0x00,0x10,0x00,0x18,0x00,
    0x20,0x00,0x30,0x00,0x40,0x00,0x60,0x00,0x80,0x00,0xc0,0x00,0x00,0x01,0x80,0x01,
    0x00,0x02,0x00,0x03,0x00,0x04,0x00,0x06,0x00,0x08,0x00,0x0a,0x00,0x0c,0x00,0x0e,
    0x00,0x10,0x00,0x12,0x00,0x14,0x00,0x16,0x00,0x18,0x00,0x1a,0x00,0x1c,0x00,0x1e,
])

VA_CURVEB_LOG3G10_LCD = bytes([
    0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,
    0x00,0x00,0x1c,0x00,0x60,0x00,0x3c,0x01,0x1e,0x02,0x84,0x03,0xce,0x04,0x5a,0x07,
    0xd6,0x09,0xf2,0x0e,0x6c,0x13,0xd8,0x18,0xa6,0x1b,0x3c,0x1d,0x2c,0x1e,0xc4,0x1e,
    0x24,0x1f,0x66,0x1f,0x94,0x1f,0xb4,0x1f,0xcc,0x1f,0xde,0x1f,0xea,0x1f,0xf6,0x1f,
    0xfe,0x1f,0x02,0x00,0x04,0x00,0x06,0x00,0x08,0x00,0x0c,0x00,0x10,0x00,0x18,0x00,
    0x20,0x00,0x30,0x00,0x40,0x00,0x60,0x00,0x80,0x00,0xc0,0x00,0x00,0x01,0x80,0x01,
    0x00,0x02,0x00,0x03,0x00,0x04,0x00,0x06,0x00,0x08,0x00,0x0a,0x00,0x0c,0x00,0x0e,
    0x00,0x10,0x00,0x12,0x00,0x14,0x00,0x16,0x00,0x18,0x00,0x1a,0x00,0x1c,0x00,0x1e,
])

VA_CURVEB_LOG3G10_EVF = bytes([
    0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x18,0x00,
    0x90,0x00,0x82,0x01,0x3c,0x02,0x62,0x03,0x4a,0x04,0xd0,0x05,0x2c,0x07,0xcc,0x09,
    0x4c,0x0c,0x1a,0x11,0xee,0x14,0x96,0x19,0x04,0x1c,0x6c,0x1d,0x40,0x1e,0xcc,0x1e,
    0x26,0x1f,0x66,0x1f,0x94,0x1f,0xb4,0x1f,0xcc,0x1f,0xde,0x1f,0xea,0x1f,0xf6,0x1f,
    0xfe,0x1f,0x02,0x00,0x04,0x00,0x06,0x00,0x08,0x00,0x0c,0x00,0x10,0x00,0x18,0x00,
    0x20,0x00,0x30,0x00,0x40,0x00,0x60,0x00,0x80,0x00,0xc0,0x00,0x00,0x01,0x80,0x01,
    0x00,0x02,0x00,0x03,0x00,0x04,0x00,0x06,0x00,0x08,0x00,0x0a,0x00,0x0c,0x00,0x0e,
    0x00,0x10,0x00,0x12,0x00,0x14,0x00,0x16,0x00,0x18,0x00,0x1a,0x00,0x1c,0x00,0x1e,
])


def _fmt_u16_array(name: str, vals: list[int], per_line: int = 12) -> str:
    lines = [f"static const uint16_t {name}[{len(vals)}] = {{"]
    for i in range(0, len(vals), per_line):
        chunk = ", ".join(f"0x{v:04X}u" for v in vals[i : i + per_line])
        lines.append(f"    {chunk},")
    lines.append("};")
    return "\n".join(lines)


def _fmt_u8_array(name: str, vals: bytes, per_line: int = 16) -> str:
    lines = [f"static const uint8_t {name}[{len(vals)}] = {{"]
    for i in range(0, len(vals), per_line):
        chunk = ", ".join(f"0x{b:02X}u" for b in vals[i : i + per_line])
        lines.append(f"    {chunk},")
    lines.append("};")
    return "\n".join(lines)


def generate_log_tables_header(img: Image, out_path: Path, *, target: TargetProfile | None = None) -> None:
    """Derive S-Log3 / Log3G10 LUTs and target View Assist matrices from stock MAIN image."""
    fw_data = (target or img.target or load_target()).fw_data
    raw_nodes = list(struct.unpack("<229H", img.read(fw_data.DATA_NODES_VA, 229 * 2)))
    nodes = list(raw_nodes)
    for i in range(204, 229):
        nodes[i] = min(65535, int(round(32768 + (65535 - 32768) * (i - 204) / 24.0)))
    xs = [0.00045 * n for n in nodes]

    slog3_rgb15 = [min(32736, max(0, int(math.floor(32.0 * _slog3_c10(x) + 0.5)))) for x in xs]
    slog3_nlg12 = [(v + 4) >> 3 for v in slog3_rgb15]

    log3g10_rgb15 = [min(24693, max(0, int(math.floor(32.0 * _log3g10_c10(x) + 0.5)))) for x in xs]
    log3g10_nlg12 = [(v + 4) >> 3 for v in log3g10_rgb15]

    assert slog3_rgb15[0] == 0x0BE0 and slog3_rgb15[-1] == 31775
    assert log3g10_rgb15[0] == 0x0BB5 and log3g10_rgb15[-1] == 24693

    def read_stock_va_mat(va: int) -> list[list[float]]:
        m = struct.unpack("<9h", img.read(va + 2, 18))
        return [
            [m[0] / 1024.0, m[1] / 1024.0, m[2] / 1024.0],
            [m[3] / 1024.0, m[4] / 1024.0, m[5] / 1024.0],
            [m[6] / 1024.0, m[7] / 1024.0, m[8] / 1024.0],
        ]

    xyz_2020 = _rgb_to_xyz(0.708, 0.292, 0.170, 0.797, 0.131, 0.046)
    xyz_sg3c = _rgb_to_xyz(0.766, 0.275, 0.225, 0.800, 0.089, -0.087)
    xyz_rwg = _rgb_to_xyz(0.780308, 0.304253, 0.121595, 1.493994, 0.095612, -0.084589)
    sg3c_to_2020 = _matmul(_inv3(xyz_2020), xyz_sg3c)
    rwg_to_2020 = _matmul(_inv3(xyz_2020), xyz_rwg)

    m_lcd = read_stock_va_mat(fw_data.DATA_VA_MAT_LCD_VA)
    m_evf = read_stock_va_mat(fw_data.DATA_VA_MAT_EVF_VA)

    va_mat_slog3_lcd_q10, va_curb_slog3_lcd = _rescale_va_mat_and_curb(
        _matmul(m_lcd, sg3c_to_2020), VA_CURVEB_SLOG3_LCD
    )
    va_mat_slog3_evf_q10, va_curb_slog3_evf = _rescale_va_mat_and_curb(
        _matmul(m_evf, sg3c_to_2020), VA_CURVEB_SLOG3_EVF
    )
    va_mat_log3g10_lcd_q10, va_curb_log3g10_lcd = _rescale_va_mat_and_curb(
        _matmul(m_lcd, rwg_to_2020), VA_CURVEB_LOG3G10_LCD
    )
    va_mat_log3g10_evf_q10, va_curb_log3g10_evf = _rescale_va_mat_and_curb(
        _matmul(m_evf, rwg_to_2020), VA_CURVEB_LOG3G10_EVF
    )

    va_mat_slog3_lcd = _pack_va_mat(va_mat_slog3_lcd_q10)
    va_mat_slog3_evf = _pack_va_mat(va_mat_slog3_evf_q10)
    va_mat_log3g10_lcd = _pack_va_mat(va_mat_log3g10_lcd_q10)
    va_mat_log3g10_evf = _pack_va_mat(va_mat_log3g10_evf_q10)

    header = f"""/* Auto-generated at build time by features/log/tables.py. Do not commit. */
#ifndef Z52_LOG_TABLES_H
#define Z52_LOG_TABLES_H

#include <stdint.h>

/* Z5 II real-hardware CIEDE2000-calibrated M1 (40-patch vs stock N-Log, Q10, row-sum=1024) */
static const int16_t k_z52_m1_slog3[9] = {{
    1036,   92, -104,
      62,  985,  -23,
      28, -187, 1183,
}};

static const int16_t k_z52_m1_log3g10[9] = {{
     843,  282, -101,
      39, 1019,  -34,
      40,  103,  881,
}};

static const int16_t k_z52_m2_bt709[9] = {{
     109,  366,   37,
     -59, -197,  256,
     256, -233,  -23,
}};

static const int16_t k_z52_cpxs_const[6] = {{
     253,  -28,  -19,  252,   26,   50,
}};

{_fmt_u16_array("k_z52_slog3_rgb15", slog3_rgb15)}

{_fmt_u16_array("k_z52_slog3_nlg12", slog3_nlg12)}

{_fmt_u16_array("k_z52_log3g10_rgb15", log3g10_rgb15)}

{_fmt_u16_array("k_z52_log3g10_nlg12", log3g10_nlg12)}

{_fmt_u8_array("k_z52_va_mat_slog3_lcd", va_mat_slog3_lcd, 12)}

{_fmt_u8_array("k_z52_va_mat_slog3_evf", va_mat_slog3_evf, 12)}

{_fmt_u8_array("k_z52_va_mat_log3g10_lcd", va_mat_log3g10_lcd, 12)}

{_fmt_u8_array("k_z52_va_mat_log3g10_evf", va_mat_log3g10_evf, 12)}

{_fmt_u8_array("k_z52_va_curb_slog3_lcd", va_curb_slog3_lcd, 16)}

{_fmt_u8_array("k_z52_va_curb_slog3_evf", va_curb_slog3_evf, 16)}

{_fmt_u8_array("k_z52_va_curb_log3g10_lcd", va_curb_log3g10_lcd, 16)}

{_fmt_u8_array("k_z52_va_curb_log3g10_evf", va_curb_log3g10_evf, 16)}

#endif /* Z52_LOG_TABLES_H */
"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(header, encoding="utf-8")
