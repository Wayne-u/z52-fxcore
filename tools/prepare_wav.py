#!/usr/bin/env python3
"""Convert user WAV files or synthesize built-in Nikon Z5 II shutter sound PCM presets.

Nikon Z5 II (C1.20) Slot 8 shutter sound buffer format:
  - 48,000 Hz sample rate
  - 16-bit signed little-endian stereo PCM (L, R interleaved; 4 bytes/frame)
  - 7,712 bytes = 1,928 stereo frames (~40.17 ms)

Usage:
  # Generate built-in presets into features/audio/shutter_sound/shutter_pcm.h
  python3 tools/prepare_wav.py --gen-builtin

  # Convert a user .wav to raw 48 kHz 16-bit stereo PCM binary and/or C header
  python3 tools/prepare_wav.py input.wav --out-bin custom.pcm --out-header custom_pcm.h --symbol k_custom_pcm
"""
from __future__ import annotations

import argparse
import math
import random
import struct
import sys
import wave
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BUILTIN_HEADER = ROOT / "features" / "audio" / "shutter_sound" / "shutter_pcm.h"

TARGET_SAMPLE_RATE = 48_000
TARGET_CHANNELS = 2
TARGET_SAMPLE_WIDTH = 2  # 16-bit signed PCM
TARGET_FRAME_BYTES = TARGET_CHANNELS * TARGET_SAMPLE_WIDTH  # 4 bytes
SLOT8_MAX_BYTES = 7_712  # 0x1E20 bytes
SLOT8_MAX_FRAMES = SLOT8_MAX_BYTES // TARGET_FRAME_BYTES  # 1,928 frames (~40.17 ms)


def _clamp_i16(x: float) -> int:
    v = int(round(x))
    if v < -32768:
        return -32768
    if v > 32767:
        return 32767
    return v


def _decode_wav_to_stereo_float(wav_path: Path) -> tuple[int, list[tuple[float, float]]]:
    """Read an uncompressed PCM WAV file (8/16/24/32-bit, mono/stereo/multi) into [-1.0, 1.0] stereo frames."""
    with wave.open(str(wav_path), "rb") as wf:
        n_channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        framerate = wf.getframerate()
        n_frames = wf.getnframes()
        comptype = wf.getcomptype()
        if comptype != "NONE":
            raise ValueError(f"Unsupported compressed WAV format: {comptype}")
        if n_channels < 1:
            raise ValueError(f"Invalid channel count: {n_channels}")
        if sampwidth not in (1, 2, 3, 4):
            raise ValueError(f"Unsupported WAV sample width: {sampwidth * 8}-bit (supported: 8, 16, 24, 32)")
        if framerate <= 0:
            raise ValueError(f"Invalid WAV sample rate: {framerate}")
        raw = wf.readframes(n_frames)

    frame_stride = n_channels * sampwidth
    actual_frames = len(raw) // frame_stride
    samples: list[tuple[float, float]] = []

    if sampwidth == 1:
        # 8-bit WAV PCM is unsigned [0..255], center at 128
        for i in range(actual_frames):
            base = i * frame_stride
            ch0 = (raw[base] - 128.0) / 128.0
            ch1 = (raw[base + 1] - 128.0) / 128.0 if n_channels >= 2 else ch0
            samples.append((ch0, ch1))
    elif sampwidth == 2:
        fmt = f"<{n_channels}h"
        for i in range(actual_frames):
            vals = struct.unpack_from(fmt, raw, i * frame_stride)
            ch0 = vals[0] / 32768.0
            ch1 = vals[1] / 32768.0 if n_channels >= 2 else ch0
            samples.append((ch0, ch1))
    elif sampwidth == 3:
        for i in range(actual_frames):
            base = i * frame_stride
            b0 = raw[base : base + 3]
            v0 = int.from_bytes(b0, "little", signed=True)
            ch0 = v0 / 8388608.0
            if n_channels >= 2:
                b1 = raw[base + 3 : base + 6]
                v1 = int.from_bytes(b1, "little", signed=True)
                ch1 = v1 / 8388608.0
            else:
                ch1 = ch0
            samples.append((ch0, ch1))
    else:  # sampwidth == 4
        fmt = f"<{n_channels}i"
        for i in range(actual_frames):
            vals = struct.unpack_from(fmt, raw, i * frame_stride)
            ch0 = vals[0] / 2147483648.0
            ch1 = vals[1] / 2147483648.0 if n_channels >= 2 else ch0
            samples.append((ch0, ch1))

    return framerate, samples


def _resample_stereo(
    frames: list[tuple[float, float]],
    src_rate: int,
    dst_rate: int = TARGET_SAMPLE_RATE,
) -> list[tuple[float, float]]:
    """Resample stereo float frames from src_rate to dst_rate via linear interpolation."""
    if not frames:
        return []
    if src_rate == dst_rate:
        return list(frames)

    n_src = len(frames)
    n_dst = max(1, int(round(n_src * (dst_rate / src_rate))))
    ratio = src_rate / dst_rate
    out: list[tuple[float, float]] = []
    last_idx = n_src - 1

    for i in range(n_dst):
        pos = i * ratio
        idx = int(pos)
        if idx >= last_idx:
            out.append(frames[last_idx])
        else:
            frac = pos - idx
            l0, r0 = frames[idx]
            l1, r1 = frames[idx + 1]
            out.append((l0 + (l1 - l0) * frac, r0 + (r1 - r0) * frac))
    return out


def _fit_to_slot(
    frames: list[tuple[float, float]],
    *,
    max_frames: int = SLOT8_MAX_FRAMES,
    pad: bool = True,
    fade_out_ms: float = 2.0,
    normalize_peak: float | None = None,
) -> bytes:
    """Fit stereo float frames to the Nikon Z5 II 7,712-byte shutter slot and pack as 16-bit LE stereo PCM."""
    truncated = len(frames) > max_frames
    work = list(frames[:max_frames])

    # Apply a smooth cosine fade-out on the tail if truncated to avoid pops
    if truncated and fade_out_ms > 0.0:
        fade_len = min(len(work), max(1, int(round(TARGET_SAMPLE_RATE * fade_out_ms / 1000.0))))
        start = len(work) - fade_len
        for i in range(fade_len):
            gain = 0.5 * (1.0 + math.cos(math.pi * (i + 1) / fade_len))
            l, r = work[start + i]
            work[start + i] = (l * gain, r * gain)

    # Optional peak normalization
    if normalize_peak is not None and work:
        peak = max(max(abs(l), abs(r)) for l, r in work)
        if peak > 1e-6:
            scale = normalize_peak / peak
            work = [(l * scale, r * scale) for l, r in work]

    if pad and len(work) < max_frames:
        work.extend([(0.0, 0.0)] * (max_frames - len(work)))

    buf = bytearray(len(work) * TARGET_FRAME_BYTES)
    for i, (l, r) in enumerate(work):
        struct.pack_into("<hh", buf, i * 4, _clamp_i16(l * 32767.0), _clamp_i16(r * 32767.0))

    if len(buf) > SLOT8_MAX_BYTES:
        raise ValueError(f"Output PCM exceeds {SLOT8_MAX_BYTES} bytes ({len(buf)} bytes)")
    if len(buf) % TARGET_FRAME_BYTES != 0:
        raise ValueError(f"Output PCM length {len(buf)} is not a multiple of {TARGET_FRAME_BYTES}")
    return bytes(buf)


def convert_wav_to_pcm(
    wav_path: Path,
    *,
    pad: bool = True,
    fade_out_ms: float = 2.0,
    normalize_peak: float | None = None,
) -> tuple[bytes, dict]:
    """Convert any supported WAV file into validated 48 kHz 16-bit signed stereo PCM bytes."""
    src_rate, frames = _decode_wav_to_stereo_float(wav_path)
    resampled = _resample_stereo(frames, src_rate, TARGET_SAMPLE_RATE)
    pcm = _fit_to_slot(
        resampled,
        max_frames=SLOT8_MAX_FRAMES,
        pad=pad,
        fade_out_ms=fade_out_ms,
        normalize_peak=normalize_peak,
    )
    crc = zlib.crc32(pcm) & 0xFFFFFFFF
    meta = {
        "src_rate": src_rate,
        "src_frames": len(frames),
        "out_rate": TARGET_SAMPLE_RATE,
        "out_frames": len(pcm) // TARGET_FRAME_BYTES,
        "out_bytes": len(pcm),
        "crc32": crc,
    }
    return pcm, meta


def _remove_dc_and_pack_mono_to_stereo(
    mono: list[float],
    peak_target: float = 0.88,
    drive: float = 1.0,
) -> bytes:
    """DC-remove, optionally soft-saturate for loudness, normalize to peak_target, and pack L==R stereo PCM."""
    if len(mono) != SLOT8_MAX_FRAMES:
        raise ValueError(f"Expected {SLOT8_MAX_FRAMES} samples, got {len(mono)}")
    mean = sum(mono) / len(mono)
    centered = [x - mean for x in mono]
    # Enforce zero at final 16 samples for clean silence boundary
    for i in range(16):
        gain = (15 - i) / 15.0
        centered[-16 + i] *= gain
    peak = max(abs(x) for x in centered)
    if peak > 1e-6 and drive > 1.0:
        inv_peak = 1.0 / peak
        norm = 1.0 / math.tanh(drive)
        centered = [math.tanh((x * inv_peak) * drive) * norm for x in centered]
        peak = max(abs(x) for x in centered)
    scale = (peak_target / peak) if peak > 1e-6 else 1.0
    buf = bytearray(SLOT8_MAX_BYTES)
    for i, x in enumerate(centered):
        s = _clamp_i16(x * scale * 32767.0)
        struct.pack_into("<hh", buf, i * 4, s, s)
    return bytes(buf)


def synthesize_leica_m() -> bytes:
    """Preset 1: Leica M — soft, damped cloth-curtain mechanical shutter click."""
    rng = random.Random(0x4C454943)  # "LEIC"
    n = SLOT8_MAX_FRAMES
    sr = float(TARGET_SAMPLE_RATE)
    out = [0.0] * n
    lp = 0.0
    for i in range(n):
        t = i / sr
        # Soft damped cloth-curtain body thump (220 Hz -> 140 Hz pitch drop)
        f_body = 140.0 + 95.0 * math.exp(-t / 0.004)
        body = math.sin(2.0 * math.pi * f_body * t) * math.exp(-t / 0.0065) * 0.72
        # Subtle first-curtain rubberized release click at t = 0..5 ms
        noise = rng.uniform(-1.0, 1.0)
        lp = 0.72 * lp + 0.28 * noise
        click1 = lp * math.exp(-t / 0.0022) * 0.55
        # Gentle second-curtain settle at t = 14 ms
        t2 = t - 0.014
        curtain2 = 0.0
        if t2 >= 0.0:
            curtain2 = (
                math.sin(2.0 * math.pi * 520.0 * t2) * math.exp(-t2 / 0.0032) * 0.34
                + lp * math.exp(-t2 / 0.0028) * 0.25
            )
        # Smooth attack ramp (0.4 ms) so it sounds damped rather than harsh
        attack = min(1.0, t / 0.0004)
        out[i] = attack * (body + click1 + curtain2)
    return _remove_dc_and_pack_mono_to_stereo(out, peak_target=0.98, drive=2.6)


def synthesize_mech_dslr() -> bytes:
    """Preset 2: Mech DSLR — crisp mirror-slap + dual-curtain mechanical transient."""
    rng = random.Random(0x44534C52)  # "DSLR"
    n = SLOT8_MAX_FRAMES
    sr = float(TARGET_SAMPLE_RATE)
    out = [0.0] * n
    bp_prev = 0.0
    for i in range(n):
        t = i / sr
        noise = rng.uniform(-1.0, 1.0)
        hp = noise - 0.5 * bp_prev
        bp_prev = noise

        # Stage 1 (0..14 ms): Mirror slap (low-mid impact + metallic chassis ring)
        slap_thud = math.sin(2.0 * math.pi * (175.0 + 140.0 * math.exp(-t / 0.002)) * t) * math.exp(-t / 0.0055)
        slap_ring = math.sin(2.0 * math.pi * 1650.0 * t) * math.exp(-t / 0.0030) * 0.42
        slap_snap = hp * math.exp(-t / 0.0016) * 0.85

        # Stage 2 (16..34 ms): Second curtain + mirror return crisp snap
        t2 = t - 0.0165
        stage2 = 0.0
        if t2 >= 0.0:
            stage2 = (
                math.sin(2.0 * math.pi * 310.0 * t2) * math.exp(-t2 / 0.0045) * 0.65
                + math.sin(2.0 * math.pi * 2450.0 * t2) * math.exp(-t2 / 0.0024) * 0.48
                + hp * math.exp(-t2 / 0.0018) * 0.78
            )

        out[i] = slap_thud * 0.90 + slap_ring + slap_snap + stage2
    return _remove_dc_and_pack_mono_to_stereo(out, peak_target=0.98, drive=3.0)


def synthesize_film_click() -> bytes:
    """Preset 3: Film Click — sharp, bright rangefinder leaf/shutter blade click."""
    rng = random.Random(0x46494C4D)  # "FILM"
    n = SLOT8_MAX_FRAMES
    sr = float(TARGET_SAMPLE_RATE)
    out = [0.0] * n
    prev = 0.0
    for i in range(n):
        t = i / sr
        noise = rng.uniform(-1.0, 1.0)
        bright = noise - 0.75 * prev
        prev = noise

        # Crisp metallic escapement / leaf blade tick at t = 0
        tick = (
            math.sin(2.0 * math.pi * 3400.0 * t) * math.exp(-t / 0.0015) * 0.65
            + math.sin(2.0 * math.pi * 1950.0 * t) * math.exp(-t / 0.0028) * 0.55
            + bright * math.exp(-t / 0.0011) * 0.95
        )
        # Compact body resonance
        body = math.sin(2.0 * math.pi * 680.0 * t) * math.exp(-t / 0.0038) * 0.40
        # Subtle escapement double-click at t = 7.5 ms
        t2 = t - 0.0075
        click2 = 0.0
        if t2 >= 0.0:
            click2 = (
                math.sin(2.0 * math.pi * 4100.0 * t2) * math.exp(-t2 / 0.0012) * 0.45
                + bright * math.exp(-t2 / 0.0009) * 0.55
            )
        out[i] = tick + body + click2
    return _remove_dc_and_pack_mono_to_stereo(out, peak_target=0.98, drive=3.2)


def _format_c_byte_array(symbol: str, data: bytes, indent: str = "    ") -> list[str]:
    lines = [f"_Alignas(16) static const uint8_t {symbol}[{len(data)}] = {{"]
    for off in range(0, len(data), 16):
        chunk = data[off : off + 16]
        hex_vals = ", ".join(f"0x{b:02X}u" for b in chunk)
        lines.append(f"{indent}{hex_vals},")
    lines.append("};")
    return lines


def generate_single_header(symbol: str, pcm: bytes, out_path: Path) -> None:
    """Write a standalone C header containing one validated shutter PCM array."""
    crc = zlib.crc32(pcm) & 0xFFFFFFFF
    guard = f"Z52_{symbol.upper()}_H"
    lines = [
        "/* Auto-generated by tools/prepare_wav.py. Do not edit manually. */",
        f"#ifndef {guard}",
        f"#define {guard}",
        "",
        "#include <stdint.h>",
        "",
        f"#define {symbol.upper()}_BYTES  {len(pcm)}u",
        f"#define {symbol.upper()}_FRAMES {len(pcm) // TARGET_FRAME_BYTES}u",
        f"#define {symbol.upper()}_CRC32  0x{crc:08X}u",
        "",
        *_format_c_byte_array(symbol, pcm),
        "",
        f"#endif /* {guard} */",
    ]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def generate_builtin_header(out_path: Path = DEFAULT_BUILTIN_HEADER) -> dict[str, int]:
    """Synthesize all 3 built-in shutter presets and write features/audio/shutter_sound/shutter_pcm.h."""
    presets = [
        ("leica", "Leica M (soft damped cloth-curtain mechanical click)", synthesize_leica_m()),
        ("dslr",  "Mech DSLR (crisp mirror-slap + dual-curtain transient)", synthesize_mech_dslr()),
        ("film",  "Film Click (sharp rangefinder shutter click)", synthesize_film_click()),
    ]
    crcs: dict[str, int] = {}
    lines = [
        "/* Auto-generated by tools/prepare_wav.py --gen-builtin. Do not edit manually. */",
        "#ifndef Z52_SHUTTER_PCM_H",
        "#define Z52_SHUTTER_PCM_H",
        "",
        "#include <stdint.h>",
        "",
        f"#define Z52_SHUTTER_PCM_RATE    {TARGET_SAMPLE_RATE}u",
        f"#define Z52_SHUTTER_PCM_FRAMES  {SLOT8_MAX_FRAMES}u",
        f"#define Z52_SHUTTER_PCM_BYTES   {SLOT8_MAX_BYTES}u",
        "#define Z52_SHUTTER_PRESET_COUNT 3u",
        "",
    ]

    for key, _desc, data in presets:
        crc = zlib.crc32(data) & 0xFFFFFFFF
        crcs[key] = crc
        lines.append(f"#define Z52_SHUTTER_CRC_{key.upper():5s}   0x{crc:08X}u")

    lines.append("")
    for key, desc, data in presets:
        lines.append(f"/* Preset: {desc} */")
        lines.extend(_format_c_byte_array(f"k_z52_shutter_pcm_{key}", data))
        lines.append("")

    lines.extend([
        "static const uint8_t *const k_z52_shutter_presets[Z52_SHUTTER_PRESET_COUNT] = {",
        "    k_z52_shutter_pcm_leica,",
        "    k_z52_shutter_pcm_dslr,",
        "    k_z52_shutter_pcm_film,",
        "};",
        "",
        "#endif /* Z52_SHUTTER_PCM_H */",
    ])
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return crcs


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Convert user WAV files or synthesize built-in Nikon Z5 II shutter PCM presets."
    )
    ap.add_argument("input_wav", nargs="?", type=Path, help="Input .wav file to convert")
    ap.add_argument(
        "--gen-builtin",
        action="store_true",
        help=f"Synthesize 3 built-in presets into {DEFAULT_BUILTIN_HEADER.relative_to(ROOT)}",
    )
    ap.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_BUILTIN_HEADER,
        help="Output header path for --gen-builtin",
    )
    ap.add_argument("--out-bin", type=Path, help="Output raw 48 kHz 16-bit stereo PCM binary path")
    ap.add_argument("--out-header", type=Path, help="Output C header path for converted WAV")
    ap.add_argument("--symbol", default="k_z52_shutter_pcm_custom", help="C array symbol name for --out-header")
    ap.add_argument("--no-pad", action="store_true", help="Do not zero-pad short clips up to 7,712 bytes")
    ap.add_argument("--fade-ms", type=float, default=2.0, help="Tail fade-out duration (ms) when truncated")
    ap.add_argument("--normalize", type=float, default=None, help="Optional peak normalization target (0.0..1.0)")
    args = ap.parse_args(argv)

    if args.gen_builtin:
        crcs = generate_builtin_header(args.out)
        print(f"Generated {args.out} ({SLOT8_MAX_BYTES} B x 3 presets):")
        for k, crc in crcs.items():
            print(f"  {k:6s}: crc32=0x{crc:08X}")
        return 0

    if args.input_wav is None:
        ap.error("Provide an input_wav path or pass --gen-builtin")

    pcm, meta = convert_wav_to_pcm(
        args.input_wav,
        pad=not args.no_pad,
        fade_out_ms=args.fade_ms,
        normalize_peak=args.normalize,
    )
    if args.out_bin:
        args.out_bin.parent.mkdir(parents=True, exist_ok=True)
        args.out_bin.write_bytes(pcm)
        print(f"Wrote PCM binary: {args.out_bin} ({meta['out_bytes']} B)")
    if args.out_header:
        generate_single_header(args.symbol, pcm, args.out_header)
        print(f"Wrote C header:   {args.out_header} (symbol={args.symbol})")

    print(
        f"Converted {args.input_wav}: {meta['src_rate']} Hz ({meta['src_frames']} frames) -> "
        f"{meta['out_rate']} Hz stereo 16-bit ({meta['out_frames']} frames, {meta['out_bytes']} B, "
        f"crc32=0x{meta['crc32']:08X})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
