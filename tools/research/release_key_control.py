"""Build a same-length inert WL.PATCH for isolating release-mode overlay failures."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from z52patch.manifest import verify_loader_manifest, verify_wl_patch_against_manifest  # noqa: E402
from z52patch.wl_patch import atomic_write_bytes, pack_wl_patch  # noqa: E402


def build_control(loader_manifest: Path, reference: Path, out_dir: Path) -> None:
    loader = verify_loader_manifest(loader_manifest)
    raw = reference.read_bytes()
    header = verify_wl_patch_against_manifest(raw, loader)
    dest = out_dir / "Z52" / "WL.PATCH"
    if dest.resolve() == reference.resolve() or dest.exists():
        raise ValueError(f"Use a fresh output directory, refusing to replace {dest}")
    # AArch64: mov w0, #0; ret. No callbacks, menu edits or feature state.
    entry = bytes.fromhex("00008052 c0035fd6")
    if header.code_size < len(entry) or header.data_size or header.bss_size:
        raise ValueError("Expected a pure-RO reference with at least 8 code bytes")
    control = pack_wl_patch(
        entry.ljust(header.code_size, b"\0"), entry_va=loader.load_va,
        loader_id=loader.loader_id, load_va=loader.load_va, data_va=loader.data_va,
        flags=header.flags, feature_mask=0, build_tag="key-control",
    )
    result = verify_wl_patch_against_manifest(control, loader)
    if len(control) != len(raw):
        raise ValueError("Control file length differs from the reference")
    atomic_write_bytes(dest, control)
    print(f"{dest}  {len(control)} B  loader={loader.loader_id:#010x}  CRC={result.crc32:#010x}  0T/0H")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("loader_manifest", type=Path)
    parser.add_argument("reference", type=Path)
    parser.add_argument("out_dir", type=Path)
    args = parser.parse_args()
    build_control(args.loader_manifest, args.reference, args.out_dir)
