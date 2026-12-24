#!/usr/bin/env python3
"""Offline EXPEED 7 color pipeline simulator, 16-bit PNG exporter & Macbeth ΔE evaluator.

Reads stock Z5 II C1.20 N-Log tables from eg2270_0120i0.bi alongside our S-Log3 / Log3G10
tables from features/video/log/tables.py, then:
  1. Evaluates 24-patch Macbeth ColorChecker accuracy (CIE L*a*b* ΔE) after applying the
     official Nikon N-Log / Sony S-Log3 / RED Log3G10 CST inverse back to Rec.709/sRGB.
  2. Optionally renders any NZ9RAW1 sensor image (from tools/make_sensor_raw.py) into:
       - <mode>_log_16bit.png  : 16-bit RGB Log output ready for DaVinci Resolve CST
       - <mode>_cst_rec709.png : 8-bit sRGB preview after official CST inverse
       - <mode>_va_preview.png : 8-bit View Assist LCD monitoring preview

Examples:
  python3 tools/color_eval.py
  python3 tools/color_eval.py --raw build/colorchecker.raw --out-dir build/color_eval
"""
from __future__ import annotations

import argparse
import json
import math
import struct
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from features.video.log.tables import (  # noqa: E402
    VA_CURVEB_LOG3G10_LCD,
    VA_CURVEB_SLOG3_LCD,
    _inv3,
    _log3g10_c10,
    _matmul,
    _quantize_q10,
    _rgb_to_xyz,
    _slog3_c10,
)
from tools.make_sensor_raw import COLORCHECKER_24_SRGB, srgb_to_linear  # noqa: E402
from z52patch.image import DATA_OFFSET, DATA_VA  # noqa: E402
from z52patch.target import load_target  # noqa: E402

FW_DATA = load_target().fw_data

# Standard D65 RGB->XYZ primaries
XYZ_709 = _rgb_to_xyz(0.6400, 0.3300, 0.3000, 0.6000, 0.1500, 0.0600)
XYZ_2020 = _rgb_to_xyz(0.7080, 0.2920, 0.1700, 0.7970, 0.1310, 0.0460)
XYZ_SG3C = _rgb_to_xyz(0.7660, 0.2750, 0.2250, 0.8000, 0.0890, -0.0870)
XYZ_RWG = _rgb_to_xyz(0.780308, 0.304253, 0.121595, 1.493994, 0.095612, -0.084589)

M_709_TO_2020 = _matmul(_inv3(XYZ_2020), XYZ_709)
M_2020_TO_709 = _matmul(_inv3(XYZ_709), XYZ_2020)
M_SG3C_TO_709 = _matmul(_inv3(XYZ_709), XYZ_SG3C)
M_RWG_TO_709 = _matmul(_inv3(XYZ_709), XYZ_RWG)

# Z5 II real-hardware CIEDE2000-calibrated M1 matrices matching features/video/log/tables.py (Q10)
M1_SLOG3_Q10 = (1036, 92, -104, 62, 985, -23, 28, -187, 1183)
M1_LOG3G10_Q10 = (843, 282, -101, 39, 1019, -34, 40, 103, 881)


def _apply3x3(m: list[list[float]], v: tuple[float, float, float]) -> tuple[float, float, float]:
    return (
        m[0][0] * v[0] + m[0][1] * v[1] + m[0][2] * v[2],
        m[1][0] * v[0] + m[1][1] * v[1] + m[1][2] * v[2],
        m[2][0] * v[0] + m[2][1] * v[1] + m[2][2] * v[2],
    )


def _q10_to_mat(q: tuple[int, ...]) -> list[list[float]]:
    return [
        [q[0] / 1024.0, q[1] / 1024.0, q[2] / 1024.0],
        [q[3] / 1024.0, q[4] / 1024.0, q[5] / 1024.0],
        [q[6] / 1024.0, q[7] / 1024.0, q[8] / 1024.0],
    ]


def linear_to_srgb(v: float) -> float:
    v = max(0.0, min(1.0, v))
    if v <= 0.0031308:
        return 12.92 * v
    return 1.055 * (v ** (1.0 / 2.4)) - 0.055


def nlog_eotf(y: float) -> float:
    c = max(0.0, min(1.0, y)) * 1023.0
    if c < 452.0:
        return max(0.0, (c / 650.0) ** 3.0 - 0.0075)
    return math.exp((c - 619.0) / 150.0)


def slog3_eotf(y: float) -> float:
    c = max(0.0, min(1.0, y)) * 1023.0
    if c >= 171.2102946929:
        return (10.0 ** ((c - 420.0) / 261.5)) * (0.18 + 0.01) - 0.01
    return (c - 95.0) * 0.01125 / (171.2102946929 - 95.0)


def log3g10_eotf(y: float) -> float:
    y = max(0.0, min(1.0, y))
    return ((10.0 ** (y / 0.224282)) - 1.0) / 155.975327 - 0.01


def xyz_to_lab_d65(xyz: tuple[float, float, float]) -> tuple[float, float, float]:
    xn, yn, zn = 0.95047, 1.00000, 1.08883
    def f(t: float) -> float:
        return t ** (1.0 / 3.0) if t > 0.008856 else 7.787 * t + 16.0 / 116.0
    fx, fy, fz = f(max(0.0, xyz[0]) / xn), f(max(0.0, xyz[1]) / yn), f(max(0.0, xyz[2]) / zn)
    return (116.0 * fy - 16.0, 500.0 * (fx - fy), 200.0 * (fy - fz))


def delta_e76(rgb709_a: tuple[float, float, float], rgb709_b: tuple[float, float, float]) -> float:
    la = xyz_to_lab_d65(_apply3x3(XYZ_709, tuple(max(0.0, c) for c in rgb709_a)))
    lb = xyz_to_lab_d65(_apply3x3(XYZ_709, tuple(max(0.0, c) for c in rgb709_b)))
    return math.sqrt((la[0] - lb[0]) ** 2 + (la[1] - lb[1]) ** 2 + (la[2] - lb[2]) ** 2)


def interp_rgb15(nodes: list[float], lut: list[int], x_lin: float) -> float:
    n = x_lin / 0.00045
    if n <= nodes[0]:
        return lut[0] / 32768.0
    if n >= nodes[-1]:
        return lut[-1] / 32768.0
    lo, hi = 0, len(nodes) - 1
    while lo + 1 < hi:
        mid = (lo + hi) >> 1
        if nodes[mid] <= n:
            lo = mid
        else:
            hi = mid
    span = nodes[hi] - nodes[lo]
    t = (n - nodes[lo]) / span if span > 0 else 0.0
    return (lut[lo] + t * (lut[hi] - lut[lo])) / 32768.0


def interp_va_curb(curb_bytes: bytes, x: float) -> float:
    w = struct.unpack("<64H", curb_bytes)
    outs = w[:33]
    nodes = (0,) + w[33:] + (0x2000,)
    v = max(0.0, min(8192.0, x * 8192.0))
    for i in range(32):
        if v <= nodes[i + 1]:
            span = nodes[i + 1] - nodes[i]
            t = (v - nodes[i]) / span if span > 0 else 0.0
            return (outs[i] + t * (outs[i + 1] - outs[i])) / 8192.0
    return outs[32] / 8192.0


def load_mode_tables(eg_path: Path) -> dict[str, dict]:
    data = eg_path.read_bytes()
    def rd(va: int, fmt: str):
        return struct.unpack_from(fmt, data, DATA_OFFSET + (va - DATA_VA))

    raw_nodes = list(rd(FW_DATA.DATA_NODES_VA, "<229H"))
    nodes = [float(n) for n in raw_nodes]
    for i in range(204, 229):
        nodes[i] = 32768.0 + (65535.0 - 32768.0) * (i - 204) / 24.0
    xs = [0.00045 * n for n in nodes]

    stock_m1 = _q10_to_mat(rd(FW_DATA.DATA_M1_NLOG_VA, "<9h"))
    stock_rgb15 = list(rd(FW_DATA.DATA_RGB15_NLOG_VA, "<229H"))
    stock_va_mat = _q10_to_mat(rd(FW_DATA.DATA_VA_MAT_LCD_VA + 2, "<9h"))
    va_curb_off = DATA_OFFSET + (FW_DATA.DATA_VA_CURB_LCD_VA - DATA_VA)
    stock_va_curb = data[va_curb_off : va_curb_off + 128]

    sg3c_to_2020 = _matmul(_inv3(XYZ_2020), XYZ_SG3C)
    rwg_to_2020 = _matmul(_inv3(XYZ_2020), XYZ_RWG)

    slog3_rgb15 = [min(32736, max(0, int(math.floor(32.0 * _slog3_c10(x) + 0.5)))) for x in xs]
    log3g10_rgb15 = [min(24693, max(0, int(math.floor(32.0 * _log3g10_c10(x) + 0.5)))) for x in xs]

    return {
        "nlog": {
            "label": "N-Log / BT.2020 (Stock)",
            "nodes": nodes,
            "m1": stock_m1,
            "rgb15": stock_rgb15,
            "va_mat": stock_va_mat,
            "va_curb": stock_va_curb,
            "eotf": nlog_eotf,
            "to_709": M_2020_TO_709,
            "mid_gray_spec_10b": 376.0,
        },
        "slog3": {
            "label": "S-Log3 / S-Gamut3.Cine",
            "nodes": nodes,
            "m1": _q10_to_mat(M1_SLOG3_Q10),
            "rgb15": slog3_rgb15,
            "va_mat": _q10_to_mat(tuple(_quantize_q10(_matmul(stock_va_mat, sg3c_to_2020)))),
            "va_curb": VA_CURVEB_SLOG3_LCD,
            "eotf": slog3_eotf,
            "to_709": M_SG3C_TO_709,
            "mid_gray_spec_10b": 420.0,
        },
        "log3g10": {
            "label": "Log3G10 / REDWideGamutRGB",
            "nodes": nodes,
            "m1": _q10_to_mat(M1_LOG3G10_Q10),
            "rgb15": log3g10_rgb15,
            "va_mat": _q10_to_mat(tuple(_quantize_q10(_matmul(stock_va_mat, rwg_to_2020)))),
            "va_curb": VA_CURVEB_LOG3G10_LCD,
            "eotf": log3g10_eotf,
            "to_709": M_RWG_TO_709,
            "mid_gray_spec_10b": 341.0,
        },
    }


def evaluate_macbeth(tables: dict[str, dict], modes: list[str]) -> dict:
    report: dict = {}
    for mode in modes:
        t = tables[mode]
        m_comb = _matmul(t["m1"], M_709_TO_2020)
        des: list[tuple[str, float]] = []
        for name, sr, sg, sb in COLORCHECKER_24_SRGB:
            ref709 = (srgb_to_linear(sr / 255.0), srgb_to_linear(sg / 255.0), srgb_to_linear(sb / 255.0))
            gm = _apply3x3(m_comb, ref709)
            log_rgb = tuple(interp_rgb15(t["nodes"], t["rgb15"], max(0.0, c)) for c in gm)
            rec_gm = tuple(t["eotf"](c) for c in log_rgb)
            rec709 = _apply3x3(t["to_709"], rec_gm)
            des.append((name, delta_e76(ref709, rec709)))

        # 18% neutral gray check
        gm18 = _apply3x3(m_comb, (0.18, 0.18, 0.18))
        code18 = [interp_rgb15(t["nodes"], t["rgb15"], max(0.0, c)) * 1024.0 for c in gm18]
        mean_de = sum(d for _, d in des) / len(des)
        worst_name, worst_de = max(des, key=lambda x: x[1])
        report[mode] = {
            "label": t["label"],
            "mid_gray_10bit_actual": round(sum(code18) / 3.0, 2),
            "mid_gray_10bit_spec": t["mid_gray_spec_10b"],
            "macbeth24_mean_deltaE76": round(mean_de, 3),
            "macbeth24_max_deltaE76": round(worst_de, 3),
            "macbeth24_worst_patch": worst_name,
        }
    return report


def write_png(path: Path, w: int, h: int, rows_bytes: bytes, *, bit_depth: int = 8) -> None:
    def chunk(tag: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)

    stride = w * 3 * (2 if bit_depth == 16 else 1)
    raw = b"".join(b"\x00" + rows_bytes[y * stride : (y + 1) * stride] for y in range(h))
    ihdr = struct.pack(">IIBBBBB", w, h, bit_depth, 2, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)


def render_nz9raw1(raw_path: Path, tables: dict[str, dict], modes: list[str], out_dir: Path) -> None:
    blob = raw_path.read_bytes()
    magic, w, h, bits, cfa, black, white = struct.unpack_from("<8s6I", blob, 0)
    if magic != b"NZ9RAW1\0" or cfa != 0:
        raise ValueError(f"Unsupported RAW file: {raw_path}")

    # Demosaic to half-res 2x2 RGGB cells -> crisp (w/2 x h/2) linear RGB (fast & clean)
    ow, oh = w // 2, h // 2
    inv_rng = 1.0 / max(1, white - black)
    samples = struct.unpack_from(f"<{w * h}H", blob, 32)
    lin_rgb: list[tuple[float, float, float]] = []
    for y in range(oh):
        r0 = (2 * y) * w
        r1 = r0 + w
        for x in range(ow):
            sx = 2 * x
            r = max(0.0, (samples[r0 + sx] - black) * inv_rng)
            g = max(0.0, (0.5 * (samples[r0 + sx + 1] + samples[r1 + sx]) - black) * inv_rng)
            b = max(0.0, (samples[r1 + sx + 1] - black) * inv_rng)
            lin_rgb.append((r, g, b))

    for mode in modes:
        t = tables[mode]
        m_comb = _matmul(t["m1"], M_709_TO_2020)
        # Precompute 4096-entry LUTs for fast Python rendering
        N = 4096
        rgb15_lut = [interp_rgb15(t["nodes"], t["rgb15"], i * (2.0 / (N - 1))) for i in range(N)]
        curb_lut = [interp_va_curb(t["va_curb"], i / (N - 1)) for i in range(N)]
        scale = (N - 1) / 2.0

        log16 = bytearray(ow * oh * 6)
        cst8 = bytearray(ow * oh * 3)
        va8 = bytearray(ow * oh * 3)
        pack16 = struct.pack_into
        eotf = t["eotf"]
        to_709 = t["to_709"]
        va_mat = t["va_mat"]

        for idx, px in enumerate(lin_rgb):
            gm0 = max(0.0, min(2.0, m_comb[0][0] * px[0] + m_comb[0][1] * px[1] + m_comb[0][2] * px[2]))
            gm1 = max(0.0, min(2.0, m_comb[1][0] * px[0] + m_comb[1][1] * px[1] + m_comb[1][2] * px[2]))
            gm2 = max(0.0, min(2.0, m_comb[2][0] * px[0] + m_comb[2][1] * px[1] + m_comb[2][2] * px[2]))

            lr = rgb15_lut[int(gm0 * scale + 0.5)]
            lg = rgb15_lut[int(gm1 * scale + 0.5)]
            lb = rgb15_lut[int(gm2 * scale + 0.5)]

            # 1. 16-bit Log output (for DaVinci Resolve)
            pack16(">3H", log16, idx * 6,
                   min(65535, int(round(lr * 65535.0))),
                   min(65535, int(round(lg * 65535.0))),
                   min(65535, int(round(lb * 65535.0))))

            # 2. Official CST inverse -> Rec.709/sRGB preview
            er, eg, eb = eotf(lr), eotf(lg), eotf(lb)
            c0 = to_709[0][0] * er + to_709[0][1] * eg + to_709[0][2] * eb
            c1 = to_709[1][0] * er + to_709[1][1] * eg + to_709[1][2] * eb
            c2 = to_709[2][0] * er + to_709[2][1] * eg + to_709[2][2] * eb
            p3 = idx * 3
            cst8[p3]     = int(round(linear_to_srgb(c0) * 255.0))
            cst8[p3 + 1] = int(round(linear_to_srgb(c1) * 255.0))
            cst8[p3 + 2] = int(round(linear_to_srgb(c2) * 255.0))

            # 3. View Assist LCD preview
            a0, a1, a2 = nlog_eotf(lr) * 0.5, nlog_eotf(lg) * 0.5, nlog_eotf(lb) * 0.5
            v0 = max(0.0, min(1.0, va_mat[0][0] * a0 + va_mat[0][1] * a1 + va_mat[0][2] * a2))
            v1 = max(0.0, min(1.0, va_mat[1][0] * a0 + va_mat[1][1] * a1 + va_mat[1][2] * a2))
            v2 = max(0.0, min(1.0, va_mat[2][0] * a0 + va_mat[2][1] * a1 + va_mat[2][2] * a2))
            va8[p3]     = int(round(curb_lut[int(v0 * (N - 1) + 0.5)] * 255.0))
            va8[p3 + 1] = int(round(curb_lut[int(v1 * (N - 1) + 0.5)] * 255.0))
            va8[p3 + 2] = int(round(curb_lut[int(v2 * (N - 1) + 0.5)] * 255.0))

        write_png(out_dir / f"{mode}_log_16bit.png", ow, oh, bytes(log16), bit_depth=16)
        write_png(out_dir / f"{mode}_cst_rec709.png", ow, oh, bytes(cst8), bit_depth=8)
        write_png(out_dir / f"{mode}_va_preview.png", ow, oh, bytes(va8), bit_depth=8)
        print(f"[+] Rendered {mode}: {out_dir}/{mode}_{{log_16bit,cst_rec709,va_preview}}.png ({ow}x{oh})")


def main() -> None:
    ap = argparse.ArgumentParser(description="Offline Z5 II EXPEED 7 color pipeline evaluator & 16-bit PNG renderer.")
    ap.add_argument("--eg", type=Path, default=ROOT / "local" / "unpacked_z52" / "eg2270_0120i0.bi", help="Stock eg2270 image")
    ap.add_argument("--raw", type=Path, help="Optional NZ9RAW1 file to render into Log/CST/VA PNGs")
    ap.add_argument("--modes", default="nlog,slog3,log3g10", help="Comma-separated modes (default: nlog,slog3,log3g10)")
    ap.add_argument("--out-dir", type=Path, default=ROOT / "build" / "color_eval", help="Output directory")
    args = ap.parse_args()

    modes = [m.strip().lower() for m in args.modes.split(",") if m.strip()]
    tables = load_mode_tables(args.eg)
    report = evaluate_macbeth(tables, modes)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print("=== Macbeth 24-Patch Color Accuracy (ISP -> Official CST -> Rec.709) ===")
    print(json.dumps(report, indent=2))

    if args.raw:
        render_nz9raw1(args.raw, tables, modes, args.out_dir)


if __name__ == "__main__":
    main()
