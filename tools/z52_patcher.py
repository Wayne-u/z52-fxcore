#!/usr/bin/env python3
"""Standalone stdlib-only CLI for Nikon Z5 II C1.20 keyless ciphertext patches (.fxpatch).

Zero third-party dependencies: loads z52patch/cipher_patch.py directly without
importing z52patch.__init__ (which pulls in cryptography for build-side repack).

Examples:
  python3 tools/z52_patcher.py inspect build/loader_debug/Z5_2_0120_loader.fxpatch
  python3 tools/z52_patcher.py apply Z5_2_0120.bin build/loader_debug/Z5_2_0120_loader.fxpatch
  python3 tools/z52_patcher.py apply Z5_2_0120.bin build/loader_debug/Z5_2_0120_loader.fxpatch -o out.bin
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

DO_NOT_FLASH_SUFFIX = ".DO_NOT_FLASH"


def _load_cipher_patch_module() -> Any:
    """Load z52patch/cipher_patch.py directly using only Python stdlib."""
    mod_path = Path(__file__).resolve().parents[1] / "z52patch" / "cipher_patch.py"
    if not mod_path.is_file():
        raise RuntimeError(f"Cannot locate cipher_patch.py at {mod_path}")
    spec = importlib.util.spec_from_file_location("_z52_cipher_patch", mod_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Failed to load module spec from {mod_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _resolve_output_path(patch_path: Path, out_arg: Path | None, allow_flash: bool) -> Path:
    if out_arg is None:
        base_name = f"{patch_path.stem}.bin"
        out_path = patch_path.with_name(base_name)
    else:
        out_path = out_arg

    if not allow_flash and not out_path.name.endswith(DO_NOT_FLASH_SUFFIX):
        out_path = out_path.with_name(out_path.name + DO_NOT_FLASH_SUFFIX)
    return out_path


def _print_pairing_reminder(info: dict[str, Any]) -> None:
    profile = info["profile"]
    loader_id = info["loader_id"]
    if loader_id == "static":
        print(f"    Mode:            standalone static firmware (profile={profile}, loader_id=static)")
        print(
            "    SD card note:    All selected features are built into this firmware; "
            "no SD:/Z52/WL.PATCH is required (works across card swaps/formats)."
        )
        return
    print(f"    Pairing:         profile={profile}, loader_id={loader_id}")
    print(
        f"    SD card note:    Pair this resident Loader with SD:/Z52/WL.PATCH built for "
        f"the exact same profile ({profile}) and loader_id ({loader_id})."
    )
    if profile == "debug":
        print(
            "    [DBG] Note:      This is a debug-profile Loader (version page 0x2ED shows [DBG]); "
            "it will NOT load release-profile WL.PATCH."
        )


def cmd_inspect(cp: Any, args: argparse.Namespace) -> int:
    info = cp.inspect_patch(args.patch)
    if args.json:
        print(json.dumps(info, indent=2))
        return 0

    print(f"[*] Patch:           {info['patch_path']}")
    print(f"    Schema:          {info['schema']}")
    print(f"    Target:          {info['target']}")
    print(f"    Profile:         {info['profile']}")
    print(f"    Loader ID:       {info['loader_id']}")
    print(f"    Firmware bytes:  {info['firmware_bytes']}")
    print(f"    Original SHA256: {info['original_sha256']}")
    print(f"    Result SHA256:   {info['result_sha256']}")
    print(
        f"    Ranges / Bytes:  {info['range_count']} ranges, "
        f"{info['patched_bytes']} patched bytes ({info['archive_bytes']}B archive)"
    )
    _print_pairing_reminder(info)
    return 0


def cmd_apply(cp: Any, args: argparse.Namespace) -> int:
    out_path = _resolve_output_path(args.patch, args.output, args.allow_flash)
    info = cp.apply_patch(args.original, args.patch, out_path)
    if args.json:
        print(json.dumps(info, indent=2))
        return 0

    print(f"[+] Reconstructed & readback-verified: {info['output_path']}")
    print(f"    Schema:          {info['schema']}")
    print(f"    Target:          {info['target']}")
    print(f"    Profile:         {info['profile']}")
    print(f"    Loader ID:       {info['loader_id']}")
    print(f"    Firmware bytes:  {info['firmware_bytes']}")
    print(f"    Original SHA256: {info['original_sha256']}")
    print(f"    Result SHA256:   {info['result_sha256']}")
    print(
        f"    Ranges / Bytes:  {info['range_count']} ranges, "
        f"{info['patched_bytes']} patched bytes"
    )
    _print_pairing_reminder(info)
    if not args.allow_flash:
        print(
            "    Safety suffix:   Output keeps .DO_NOT_FLASH by default; verify SHA-256 and "
            "rename only when ready to flash."
        )
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="Keyless ciphertext differential patcher for Nikon Z5 II C1.20 (.fxpatch)."
    )
    sub = ap.add_subparsers(dest="command", required=True)

    p_inspect = sub.add_parser("inspect", help="Verify and display metadata of a .fxpatch archive")
    p_inspect.add_argument("patch", type=Path, help="Path to .fxpatch archive")
    p_inspect.add_argument("--json", action="store_true", help="Output JSON summary")

    p_apply = sub.add_parser("apply", help="Apply a .fxpatch archive to an official stock .bin")
    p_apply.add_argument("original", type=Path, help="Path to official stock Z5_2_0120.bin")
    p_apply.add_argument("patch", type=Path, help="Path to .fxpatch archive")
    p_apply.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="Output firmware path (defaults to <patch_stem>.bin.DO_NOT_FLASH; never overwrites)",
    )
    p_apply.add_argument(
        "--allow-flash",
        action="store_true",
        help="Do not append .DO_NOT_FLASH suffix to output filename",
    )
    p_apply.add_argument("--json", action="store_true", help="Output JSON summary")
    return ap


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    cp = _load_cipher_patch_module()
    try:
        if args.command == "inspect":
            return cmd_inspect(cp, args)
        if args.command == "apply":
            return cmd_apply(cp, args)
        raise ValueError(f"Unknown command: {args.command}")
    except (ValueError, FileNotFoundError, FileExistsError, RuntimeError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
