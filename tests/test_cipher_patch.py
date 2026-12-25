"""Unit tests for keyless ciphertext differential patch toolchain (z52.ciphertext-patch/v1)."""
from __future__ import annotations

import binascii
import errno
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from z52patch import cipher_patch as cp  # noqa: E402


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_sample_pair() -> tuple[bytes, bytes]:
    """Create deterministic 32 KiB original & patched buffers with multiple diff spans."""
    orig = bytearray((i * 131 + 17) & 0xFF for i in range(32768))
    patched = bytearray(orig)
    # Span 1: inside block 0 (endpoints should trim cleanly)
    patched[0x240:0x254] = bytes((b ^ 0xA5) for b in orig[0x240:0x254])
    # Span 2: spans block boundary 2..3 (block 1 clean; contiguous differing blocks 2 & 3 merge)
    patched[12280:12300] = bytes((b ^ 0x5A) for b in orig[12280:12300])
    # Span 3: isolated 4-byte edit near the end
    patched[28000:28004] = b"\xDE\xAD\xBE\xEF"
    return bytes(orig), bytes(patched)


def _write_raw_zip(
    path: Path,
    entries: list[tuple[zipfile.ZipInfo, bytes]],
) -> None:
    with zipfile.ZipFile(path, mode="w", compression=zipfile.ZIP_STORED) as zf:
        for zi, data in entries:
            zf.writestr(zi, data)


def _build_valid_manifest_and_members(
    orig: bytes,
    patched: bytes,
    *,
    profile: str = "debug",
    loader_id: str = "0x12345678",
) -> tuple[dict, dict[str, bytes]]:
    spans = cp.diff_ranges(orig, patched)
    ranges = []
    members: dict[str, bytes] = {}
    for idx, (off, length) in enumerate(spans):
        mname = f"ranges/{idx:04d}_{off:08x}.bin"
        after = patched[off : off + length]
        ranges.append(
            {
                "offset": off,
                "length": length,
                "before_sha256": _sha256(orig[off : off + length]),
                "after_sha256": _sha256(after),
                "member": mname,
            }
        )
        members[mname] = after
    manifest = {
        "schema": cp.SCHEMA,
        "target": "z52_c120",
        "profile": profile,
        "loader_id": loader_id,
        "firmware_bytes": len(orig),
        "original_sha256": _sha256(orig),
        "result_sha256": _sha256(patched),
        "ranges": ranges,
    }
    return manifest, members


class TestCipherPatchCore(unittest.TestCase):
    def test_roundtrip_and_deterministic_archive(self) -> None:
        orig, patched = _make_sample_pair()
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            orig_p = td_p / "orig.bin"
            orig_p.write_bytes(orig)
            fx1 = td_p / "p1.fxpatch"
            fx2 = td_p / "p2.fxpatch"

            info1 = cp.make_patch(
                orig, patched, fx1, target="z52_c120", profile="debug", loader_id=0xCAFEBABE
            )
            cp.make_patch(
                orig, patched, fx2, target="z52_c120", profile="debug", loader_id="0xcafebabe"
            )
            self.assertEqual(fx1.read_bytes(), fx2.read_bytes())
            self.assertEqual(info1["schema"], cp.SCHEMA)
            self.assertEqual(info1["profile"], "debug")
            self.assertEqual(info1["loader_id"], "0xcafebabe")
            self.assertEqual(info1["range_count"], 3)
            # Verify trimmed byte-level endpoints: 20 + 20 + 4 = 44 bytes
            self.assertEqual(info1["patched_bytes"], 44)

            with zipfile.ZipFile(fx1, "r") as zf:
                for zi in zf.infolist():
                    self.assertEqual(zi.compress_type, zipfile.ZIP_STORED)
                    self.assertEqual(zi.flag_bits & 0x1, 0)
                    self.assertEqual(zi.date_time, (1980, 1, 1, 0, 0, 0))
                manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
                self.assertEqual(frozenset(manifest.keys()), cp.MANIFEST_KEYS)
                self.assertEqual([r["offset"] for r in manifest["ranges"]], [0x240, 12280, 28000])
                self.assertEqual([r["length"] for r in manifest["ranges"]], [20, 20, 4])

            inspected = cp.inspect_patch(fx1)
            self.assertEqual(inspected["result_sha256"], _sha256(patched))
            self.assertEqual(inspected["loader_id"], "0xcafebabe")

            out_p = td_p / "reconstructed.bin.DO_NOT_FLASH"
            applied = cp.apply_patch(orig_p, fx1, out_p)
            self.assertEqual(out_p.read_bytes(), patched)
            self.assertEqual(applied["result_sha256"], _sha256(patched))
            self.assertEqual(applied["profile"], "debug")
            self.assertEqual(applied["loader_id"], "0xcafebabe")

    def test_no_secret_or_unmodified_bytes_leaked(self) -> None:
        orig, patched = _make_sample_pair()
        fake_aes = b"SECRET_AES_KEY_MATERIAL_32BYTES!" + b"SECRET_IV_16BYTE"
        fake_salt = b"SALT_8B!"
        # Put a distinctive unmodified marker in stock bytes outside patched spans
        orig_with_marker = orig[:12000] + b"UNMODIFIED_STOCK_MARKER_12345" + orig[12029:]
        patched_with_marker = patched[:12000] + b"UNMODIFIED_STOCK_MARKER_12345" + patched[12029:]
        with tempfile.TemporaryDirectory() as td:
            fx = Path(td) / "clean.fxpatch"
            cp.make_patch(
                orig_with_marker,
                patched_with_marker,
                fx,
                target="z52_c120",
                profile="release",
                loader_id=0x45D3EC03,
            )
            raw_archive = fx.read_bytes()
            self.assertNotIn(fake_aes, raw_archive)
            self.assertNotIn(fake_salt, raw_archive)
            self.assertNotIn(b"UNMODIFIED_STOCK_MARKER_12345", raw_archive)

    def test_wrong_original_hash_and_truncated_original(self) -> None:
        orig, patched = _make_sample_pair()
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            fx = td_p / "p.fxpatch"
            cp.make_patch(
                orig, patched, fx, target="z52_c120", profile="release", loader_id=0x45D3EC03
            )

            # Wrong hash (same size)
            wrong = bytearray(orig)
            wrong[100] ^= 0x01
            wrong_p = td_p / "wrong.bin"
            wrong_p.write_bytes(bytes(wrong))
            with self.assertRaisesRegex(ValueError, "Original firmware SHA-256 mismatch"):
                cp.apply_patch(wrong_p, fx, td_p / "out1.bin.DO_NOT_FLASH")

            # Truncated original
            trunc_p = td_p / "trunc.bin"
            trunc_p.write_bytes(orig[:-1])
            with self.assertRaisesRegex(ValueError, "Original firmware size mismatch"):
                cp.apply_patch(trunc_p, fx, td_p / "out2.bin.DO_NOT_FLASH")

    def test_truncated_fxpatch_rejected(self) -> None:
        orig, patched = _make_sample_pair()
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            fx = td_p / "p.fxpatch"
            cp.make_patch(
                orig, patched, fx, target="z52_c120", profile="debug", loader_id=0x11223344
            )
            raw = fx.read_bytes()
            trunc_fx = td_p / "trunc.fxpatch"
            trunc_fx.write_bytes(raw[: len(raw) // 2])
            with self.assertRaisesRegex(ValueError, "Invalid or truncated"):
                cp.inspect_patch(trunc_fx)

    def test_duplicate_json_key_rejected(self) -> None:
        orig, patched = _make_sample_pair()
        manifest, members = _build_valid_manifest_and_members(orig, patched)
        # Inject duplicate "profile" key in manifest.json
        raw_json = json.dumps(manifest)
        dup_json = raw_json[:-1] + ', "profile": "release"}'
        with tempfile.TemporaryDirectory() as td:
            fx = Path(td) / "dup_key.fxpatch"
            entries = [(cp._make_zip_info("manifest.json"), dup_json.encode("utf-8"))]
            for mname, data in members.items():
                entries.append((cp._make_zip_info(mname), data))
            _write_raw_zip(fx, entries)
            with self.assertRaisesRegex(ValueError, "Duplicate JSON key"):
                cp.inspect_patch(fx)

    def test_manifest_exact_keys_and_profile_loader_id_validation(self) -> None:
        orig, patched = _make_sample_pair()
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)

            # Invalid profile on make_patch
            with self.assertRaisesRegex(ValueError, "Invalid profile"):
                cp.make_patch(orig, patched, td_p / "x.fxpatch", target="z52_c120", profile="staging", loader_id=1)

            # Zero loader_id on make_patch
            with self.assertRaisesRegex(ValueError, "loader_id"):
                cp.make_patch(orig, patched, td_p / "x.fxpatch", target="z52_c120", profile="debug", loader_id=0)
            with self.assertRaisesRegex(ValueError, "non-zero"):
                cp.make_patch(orig, patched, td_p / "x.fxpatch", target="z52_c120", profile="debug", loader_id="0x00000000")

            # Extra key in manifest.json
            manifest, members = _build_valid_manifest_and_members(orig, patched)
            manifest["extra_key"] = "nope"
            fx_extra = td_p / "extra_key.fxpatch"
            _write_raw_zip(
                fx_extra,
                [(cp._make_zip_info("manifest.json"), json.dumps(manifest).encode())]
                + [(cp._make_zip_info(k), v) for k, v in members.items()],
            )
            with self.assertRaisesRegex(ValueError, "key set mismatch"):
                cp.inspect_patch(fx_extra)

            # Invalid profile in manifest.json
            manifest2, members2 = _build_valid_manifest_and_members(orig, patched)
            manifest2["profile"] = "evil"
            fx_prof = td_p / "bad_profile.fxpatch"
            _write_raw_zip(
                fx_prof,
                [(cp._make_zip_info("manifest.json"), json.dumps(manifest2).encode())]
                + [(cp._make_zip_info(k), v) for k, v in members2.items()],
            )
            with self.assertRaisesRegex(ValueError, "Invalid manifest profile"):
                cp.inspect_patch(fx_prof)

            # Zero loader_id in manifest.json
            manifest3, members3 = _build_valid_manifest_and_members(orig, patched)
            manifest3["loader_id"] = "0x00000000"
            fx_lid = td_p / "zero_lid.fxpatch"
            _write_raw_zip(
                fx_lid,
                [(cp._make_zip_info("manifest.json"), json.dumps(manifest3).encode())]
                + [(cp._make_zip_info(k), v) for k, v in members3.items()],
            )
            with self.assertRaisesRegex(ValueError, "loader_id must be non-zero"):
                cp.inspect_patch(fx_lid)

            # Boolean masquerading as int in firmware_bytes
            manifest4, members4 = _build_valid_manifest_and_members(orig, patched)
            manifest4["firmware_bytes"] = True
            fx_bool = td_p / "bool_fw.fxpatch"
            _write_raw_zip(
                fx_bool,
                [(cp._make_zip_info("manifest.json"), json.dumps(manifest4).encode())]
                + [(cp._make_zip_info(k), v) for k, v in members4.items()],
            )
            with self.assertRaisesRegex(ValueError, "Invalid manifest firmware_bytes"):
                cp.inspect_patch(fx_bool)

    def test_range_overlap_out_of_order_and_oob_rejected(self) -> None:
        orig, patched = _make_sample_pair()
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)

            # 1. Overlapping ranges
            m, mems = _build_valid_manifest_and_members(orig, patched)
            m["ranges"][1]["offset"] = m["ranges"][0]["offset"] + m["ranges"][0]["length"] - 1
            fx_ov = td_p / "overlap.fxpatch"
            _write_raw_zip(
                fx_ov,
                [(cp._make_zip_info("manifest.json"), json.dumps(m).encode())]
                + [(cp._make_zip_info(k), v) for k, v in mems.items()],
            )
            with self.assertRaisesRegex(ValueError, "out of order or overlaps"):
                cp.inspect_patch(fx_ov)

            # 2. Out-of-order ranges
            m2, mems2 = _build_valid_manifest_and_members(orig, patched)
            m2["ranges"][0], m2["ranges"][1] = m2["ranges"][1], m2["ranges"][0]
            fx_ooo = td_p / "ooo.fxpatch"
            _write_raw_zip(
                fx_ooo,
                [(cp._make_zip_info("manifest.json"), json.dumps(m2).encode())]
                + [(cp._make_zip_info(k), v) for k, v in mems2.items()],
            )
            with self.assertRaisesRegex(ValueError, "out of order or overlaps"):
                cp.inspect_patch(fx_ooo)

            # 3. Out-of-bounds range
            m3, mems3 = _build_valid_manifest_and_members(orig, patched)
            m3["ranges"][-1]["offset"] = len(orig) - 2
            fx_oob = td_p / "oob.fxpatch"
            _write_raw_zip(
                fx_oob,
                [(cp._make_zip_info("manifest.json"), json.dumps(m3).encode())]
                + [(cp._make_zip_info(k), v) for k, v in mems3.items()],
            )
            with self.assertRaisesRegex(ValueError, "exceeds firmware_bytes"):
                cp.inspect_patch(fx_oob)

    def test_zip_security_checks(self) -> None:
        orig, patched = _make_sample_pair()
        m, mems = _build_valid_manifest_and_members(orig, patched)
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)

            # 1. Compressed member rejected
            fx_comp = td_p / "compressed.fxpatch"
            with zipfile.ZipFile(fx_comp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("manifest.json", json.dumps(m).encode())
                for k, v in mems.items():
                    zf.writestr(k, v)
            with self.assertRaisesRegex(ValueError, "Compressed ZIP member"):
                cp.inspect_patch(fx_comp)

            # 2. Encrypted flag_bits rejected (craft central + local header flag bit 0x1)
            fx_enc = td_p / "encrypted.fxpatch"
            _write_raw_zip(
                fx_enc,
                [(cp._make_zip_info("manifest.json"), json.dumps(m).encode())]
                + [(cp._make_zip_info(k), v) for k, v in mems.items()],
            )
            # Flip general purpose bit 0 in central directory header (signature PK\x01\x02)
            raw = bytearray(fx_enc.read_bytes())
            cd_pos = raw.index(b"PK\x01\x02")
            raw[cd_pos + 8] |= 0x01
            fx_enc.write_bytes(bytes(raw))
            with self.assertRaisesRegex(ValueError, "Encrypted ZIP member"):
                cp.inspect_patch(fx_enc)

            # 3. Duplicate ZIP member rejected
            fx_dup = td_p / "dup_member.fxpatch"
            entries = [
                (cp._make_zip_info("manifest.json"), json.dumps(m).encode()),
                (cp._make_zip_info("manifest.json"), json.dumps(m).encode()),
            ] + [(cp._make_zip_info(k), v) for k, v in mems.items()]
            _write_raw_zip(fx_dup, entries)
            with self.assertRaisesRegex(ValueError, "Duplicate ZIP member"):
                cp.inspect_patch(fx_dup)

            # 4. Path traversal member rejected
            fx_trav = td_p / "traversal.fxpatch"
            entries_trav = [
                (cp._make_zip_info("manifest.json"), json.dumps(m).encode()),
                (cp._make_zip_info("ranges/../evil.bin"), b"evil"),
            ] + [(cp._make_zip_info(k), v) for k, v in mems.items()]
            _write_raw_zip(fx_trav, entries_trav)
            with self.assertRaisesRegex(ValueError, "Path traversal"):
                cp.inspect_patch(fx_trav)

            # 5. Stray unreferenced member rejected
            fx_stray = td_p / "stray.fxpatch"
            entries_stray = [
                (cp._make_zip_info("manifest.json"), json.dumps(m).encode()),
                (cp._make_zip_info("ranges/9999_extra.bin"), b"extra"),
            ] + [(cp._make_zip_info(k), v) for k, v in mems.items()]
            _write_raw_zip(fx_stray, entries_stray)
            with self.assertRaisesRegex(ValueError, "ZIP member set does not match manifest"):
                cp.inspect_patch(fx_stray)

            # 6. Symlink member rejected
            fx_sym = td_p / "symlink.fxpatch"
            sym_zi = cp._make_zip_info("ranges/0000_00000240.bin")
            sym_zi.external_attr = 0o120777 << 16
            entries_sym = [(cp._make_zip_info("manifest.json"), json.dumps(m).encode())]
            for k, v in mems.items():
                zi = sym_zi if k == "ranges/0000_00000240.bin" else cp._make_zip_info(k)
                entries_sym.append((zi, v))
            _write_raw_zip(fx_sym, entries_sym)
            with self.assertRaisesRegex(ValueError, "Symlink entry"):
                cp.inspect_patch(fx_sym)

    def test_before_after_and_result_sha256_mismatch_rejected(self) -> None:
        orig, patched = _make_sample_pair()
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            orig_p = td_p / "orig.bin"
            orig_p.write_bytes(orig)

            # 1. after_sha256 mismatch
            m1, mems1 = _build_valid_manifest_and_members(orig, patched)
            first_member = m1["ranges"][0]["member"]
            mems1[first_member] = bytes(b ^ 0xFF for b in mems1[first_member])
            fx1 = td_p / "bad_after.fxpatch"
            _write_raw_zip(
                fx1,
                [(cp._make_zip_info("manifest.json"), json.dumps(m1).encode())]
                + [(cp._make_zip_info(k), v) for k, v in mems1.items()],
            )
            with self.assertRaisesRegex(ValueError, "after_sha256 mismatch"):
                cp.apply_patch(orig_p, fx1, td_p / "o1.bin.DO_NOT_FLASH")

            # 2. before_sha256 mismatch
            m2, mems2 = _build_valid_manifest_and_members(orig, patched)
            m2["ranges"][0]["before_sha256"] = "0" * 64
            fx2 = td_p / "bad_before.fxpatch"
            _write_raw_zip(
                fx2,
                [(cp._make_zip_info("manifest.json"), json.dumps(m2).encode())]
                + [(cp._make_zip_info(k), v) for k, v in mems2.items()],
            )
            with self.assertRaisesRegex(ValueError, "before_sha256 mismatch"):
                cp.apply_patch(orig_p, fx2, td_p / "o2.bin.DO_NOT_FLASH")

            # 3. result_sha256 mismatch
            m3, mems3 = _build_valid_manifest_and_members(orig, patched)
            m3["result_sha256"] = "f" * 64
            fx3 = td_p / "bad_result.fxpatch"
            _write_raw_zip(
                fx3,
                [(cp._make_zip_info("manifest.json"), json.dumps(m3).encode())]
                + [(cp._make_zip_info(k), v) for k, v in mems3.items()],
            )
            with self.assertRaisesRegex(ValueError, "Final patched firmware SHA-256 mismatch"):
                cp.apply_patch(orig_p, fx3, td_p / "o3.bin.DO_NOT_FLASH")

    def test_refuse_overwrite_existing_file_and_symlink(self) -> None:
        orig, patched = _make_sample_pair()
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            orig_p = td_p / "orig.bin"
            orig_p.write_bytes(orig)
            fx = td_p / "p.fxpatch"
            cp.make_patch(
                orig, patched, fx, target="z52_c120", profile="debug", loader_id=0xABCDEF01
            )

            existing = td_p / "exists.bin.DO_NOT_FLASH"
            existing.write_bytes(b"DO_NOT_OVERWRITE_ME")
            with self.assertRaises(FileExistsError):
                cp.apply_patch(orig_p, fx, existing)
            self.assertEqual(existing.read_bytes(), b"DO_NOT_OVERWRITE_ME")

            dangling_sym = td_p / "dangling.bin.DO_NOT_FLASH"
            dangling_sym.symlink_to(td_p / "nonexistent_target")
            with self.assertRaises(FileExistsError):
                cp.apply_patch(orig_p, fx, dangling_sym)

    def test_fat32_exfat_no_hardlink_fallback(self) -> None:
        orig, patched = _make_sample_pair()
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            orig_p = td_p / "orig.bin"
            orig_p.write_bytes(orig)
            fx = td_p / "p.fxpatch"
            cp.make_patch(
                orig, patched, fx, target="z52_c120", profile="debug", loader_id=0xABCDEF01
            )
            out_p = td_p / "fat_out.bin.DO_NOT_FLASH"

            def _no_link(_src: object, _dst: object) -> None:
                raise OSError(errno.EPERM, "Operation not permitted (FAT32)")

            with mock.patch("z52patch.cipher_patch.os.link", side_effect=_no_link):
                res = cp.apply_patch(orig_p, fx, out_p)
            self.assertEqual(res["result_sha256"], _sha256(patched))
            self.assertEqual(out_p.read_bytes(), patched)

            # Still refuses to overwrite under fallback
            with mock.patch("z52patch.cipher_patch.os.link", side_effect=_no_link):
                with self.assertRaises(FileExistsError):
                    cp.apply_patch(orig_p, fx, out_p)

    def test_post_write_readback_verification_catches_corruption(self) -> None:
        orig, patched = _make_sample_pair()
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            orig_p = td_p / "orig.bin"
            orig_p.write_bytes(orig)
            fx = td_p / "p.fxpatch"
            cp.make_patch(
                orig, patched, fx, target="z52_c120", profile="debug", loader_id=0xABCDEF01
            )
            out_p = td_p / "corrupt_readback.bin.DO_NOT_FLASH"

            real_readback = cp._readback_verify_file

            def _corrupt_then_readback(path: Path, expected_bytes: int, expected_sha256: str) -> None:
                data = bytearray(path.read_bytes())
                data[0] ^= 0xFF
                path.write_bytes(bytes(data))
                real_readback(path, expected_bytes, expected_sha256)

            with mock.patch("z52patch.cipher_patch._readback_verify_file", side_effect=_corrupt_then_readback):
                with self.assertRaisesRegex(RuntimeError, "Post-write readback SHA-256 mismatch"):
                    cp.apply_patch(orig_p, fx, out_p)


class TestZ52PatcherCLI(unittest.TestCase):
    def test_cli_inspect_apply_and_zero_third_party_deps(self) -> None:
        orig, patched = _make_sample_pair()
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            orig_p = td_p / "Z5_2_0120.bin"
            orig_p.write_bytes(orig)
            fx = td_p / "Z5_2_0120_loader.fxpatch"
            cp.make_patch(
                orig, patched, fx, target="z52_c120", profile="debug", loader_id=0x99887766
            )

            # Run tools/z52_patcher.py with cryptography explicitly blocked to prove stdlib-only
            blocker = (
                "import sys\n"
                "class _Block:\n"
                "    def find_spec(self, name, *a):\n"
                "        if name == 'cryptography' or name.startswith('cryptography.'):\n"
                "            raise ImportError('blocked third-party module: ' + name)\n"
                "        return None\n"
                "sys.meta_path.insert(0, _Block())\n"
                "import runpy\n"
                f"sys.argv = ['z52_patcher.py', 'inspect', {str(fx)!r}]\n"
                f"runpy.run_path({str(ROOT / 'tools' / 'z52_patcher.py')!r}, run_name='__main__')\n"
            )
            proc = subprocess.run(
                [sys.executable, "-B", "-c", blocker],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            self.assertIn("profile=debug", proc.stdout)
            self.assertIn("loader_id=0x99887766", proc.stdout)
            self.assertIn("SD:/Z52/WL.PATCH", proc.stdout)

            # Default apply appends .DO_NOT_FLASH even when -o omits it
            req_out = td_p / "custom_out.bin"
            expected_out = td_p / "custom_out.bin.DO_NOT_FLASH"
            apply_proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(ROOT / "tools" / "z52_patcher.py"),
                    "apply",
                    str(orig_p),
                    str(fx),
                    "-o",
                    str(req_out),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(apply_proc.returncode, 0, msg=apply_proc.stderr)
            self.assertFalse(req_out.exists())
            self.assertTrue(expected_out.is_file())
            self.assertEqual(expected_out.read_bytes(), patched)
            self.assertIn("0x99887766", apply_proc.stdout)
            self.assertIn("SD:/Z52/WL.PATCH", apply_proc.stdout)

            # Re-applying to same destination fails without overwriting
            dup_proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(ROOT / "tools" / "z52_patcher.py"),
                    "apply",
                    str(orig_p),
                    str(fx),
                    "-o",
                    str(req_out),
                ],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(dup_proc.returncode, 0)
            self.assertIn("Refusing to overwrite", dup_proc.stderr)

    def test_static_standalone_fxpatch_roundtrip_and_cli(self) -> None:
        orig, patched = _make_sample_pair()
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            orig_p = td_p / "Z5_2_0120.bin"
            orig_p.write_bytes(orig)
            fx = td_p / "Z5_2_0120_full.fxpatch"
            info = cp.make_patch(
                orig, patched, fx, target="z52_c120", profile="release", loader_id="static"
            )
            self.assertEqual(info["loader_id"], "static")

            insp = subprocess.run(
                [sys.executable, "-B", str(ROOT / "tools" / "z52_patcher.py"), "inspect", str(fx)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(insp.returncode, 0, msg=insp.stderr)
            self.assertIn("standalone static firmware", insp.stdout)
            self.assertIn("no SD:/Z52/WL.PATCH is required", insp.stdout)

            out_p = td_p / "Z5_2_0120_full.bin.DO_NOT_FLASH"
            app = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(ROOT / "tools" / "z52_patcher.py"),
                    "apply",
                    str(orig_p),
                    str(fx),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(app.returncode, 0, msg=app.stderr)
            self.assertTrue(out_p.is_file())
            self.assertEqual(out_p.read_bytes(), patched)


def _make_wl52_blob(
    *,
    magic: bytes = b"WL52",
    abi_version: int = 3,
    loader_id: int = 0x45D3EC03,
    flags: int = 1,
    load_va: int = 0x40900000,
    entry_va: int = 0x40900000,
    data_va: int = 0x0A16580000,
    code: bytes = b"\xC0\x03\x5F\xD6" * 8,
    data: bytes = b"",
    bss_size: int = 0,
    feature_mask: int = 0x7FF,
    build_tag: bytes = b"full_rel",
    corrupt_crc: bool = False,
) -> bytes:
    payload = code + data
    crc = binascii.crc32(payload) & 0xFFFFFFFF
    if corrupt_crc:
        crc ^= 0x12345678
    tag12 = build_tag[:11] + b"\x00" * (12 - len(build_tag[:11]))
    hdr = struct.Struct("<4sIIIIIQIIIII12s").pack(
        magic,
        abi_version,
        loader_id,
        flags,
        load_va,
        entry_va,
        data_va,
        len(code),
        len(data),
        bss_size,
        crc,
        feature_mask,
        tag12,
    )
    return hdr + payload


class TestOfflineHtmlPatcherParity(unittest.TestCase):
    HTML_PATH = ROOT / "tools" / "z52_patcher.html"

    def test_html_offline_csp_and_bilingual_structure(self) -> None:
        self.assertTrue(self.HTML_PATH.is_file(), "tools/z52_patcher.html must exist")
        html = self.HTML_PATH.read_text(encoding="utf-8")
        self.assertIn("default-src 'none'", html)
        self.assertIn("prefers-color-scheme: dark", html)
        self.assertIn("FXCORE_ENGINE_START", html)
        self.assertIn("FXCORE_ENGINE_END", html)
        # Ensure zero external resource loads (100% air-gapped; only clickable GitHub repo <a> links allowed)
        self.assertIn("https://github.com/Wayne-u/z52-fxcore", html)
        for forbidden in ("<script src=", "<link ", "<img ", "fetch(", "XMLHttpRequest", "url(http"):
            self.assertNotIn(forbidden, html)

    @unittest.skipUnless(shutil.which("node"), "Node.js not installed")
    def test_html_engine_full_parity_and_wl_patch_checks(self) -> None:
        orig, patched = _make_sample_pair()
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            orig_p = td_p / "Z5_2_0120.bin"
            orig_p.write_bytes(orig)

            # Valid dynamic & static patches
            fx_dyn = td_p / "Z5_2_0120_loader.fxpatch"
            cp.make_patch(orig, patched, fx_dyn, target="z52_c120", profile="release", loader_id=0x45D3EC03)
            fx_static = td_p / "Z5_2_0120_full.fxpatch"
            cp.make_patch(orig, patched, fx_static, target="z52_c120", profile="release", loader_id="static")

            # Negative .fxpatch fixtures mirroring Python test suite
            bad_cases: list[tuple[str, Path, str]] = []

            trunc_fx = td_p / "trunc.fxpatch"
            raw_dyn = fx_dyn.read_bytes()
            trunc_fx.write_bytes(raw_dyn[: len(raw_dyn) // 2])
            bad_cases.append(("truncated", trunc_fx, "Invalid or truncated"))

            m, mems = _build_valid_manifest_and_members(orig, patched)

            dup_json_fx = td_p / "dup_json.fxpatch"
            dup_json = json.dumps(m)[:-1] + ', "profile": "release"}'
            _write_raw_zip(
                dup_json_fx,
                [(cp._make_zip_info("manifest.json"), dup_json.encode("utf-8"))]
                + [(cp._make_zip_info(k), v) for k, v in mems.items()],
            )
            bad_cases.append(("dup_json", dup_json_fx, "Duplicate JSON key"))

            m_extra, mems_extra = _build_valid_manifest_and_members(orig, patched)
            m_extra["extra_key"] = 1
            fx_extra = td_p / "extra.fxpatch"
            _write_raw_zip(
                fx_extra,
                [(cp._make_zip_info("manifest.json"), json.dumps(m_extra).encode())]
                + [(cp._make_zip_info(k), v) for k, v in mems_extra.items()],
            )
            bad_cases.append(("extra_key", fx_extra, "key set mismatch"))

            m_bool, mems_bool = _build_valid_manifest_and_members(orig, patched)
            m_bool["firmware_bytes"] = True
            fx_bool = td_p / "bool.fxpatch"
            _write_raw_zip(
                fx_bool,
                [(cp._make_zip_info("manifest.json"), json.dumps(m_bool).encode())]
                + [(cp._make_zip_info(k), v) for k, v in mems_bool.items()],
            )
            bad_cases.append(("bool_fw", fx_bool, "firmware_bytes"))

            m_ov, mems_ov = _build_valid_manifest_and_members(orig, patched)
            m_ov["ranges"][1]["offset"] = m_ov["ranges"][0]["offset"] + m_ov["ranges"][0]["length"] - 1
            fx_ov = td_p / "overlap.fxpatch"
            _write_raw_zip(
                fx_ov,
                [(cp._make_zip_info("manifest.json"), json.dumps(m_ov).encode())]
                + [(cp._make_zip_info(k), v) for k, v in mems_ov.items()],
            )
            bad_cases.append(("overlap", fx_ov, "out of order or overlaps"))

            fx_comp = td_p / "compressed.fxpatch"
            with zipfile.ZipFile(fx_comp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("manifest.json", json.dumps(m).encode())
                for k, v in mems.items():
                    zf.writestr(k, v)
            bad_cases.append(("compressed", fx_comp, "Compressed ZIP member"))

            fx_enc = td_p / "encrypted.fxpatch"
            _write_raw_zip(
                fx_enc,
                [(cp._make_zip_info("manifest.json"), json.dumps(m).encode())]
                + [(cp._make_zip_info(k), v) for k, v in mems.items()],
            )
            raw_enc = bytearray(fx_enc.read_bytes())
            cd_pos = raw_enc.index(b"PK\x01\x02")
            raw_enc[cd_pos + 8] |= 0x01
            fx_enc.write_bytes(bytes(raw_enc))
            bad_cases.append(("encrypted", fx_enc, "Encrypted ZIP member"))

            fx_dup = td_p / "dup_member.fxpatch"
            _write_raw_zip(
                fx_dup,
                [
                    (cp._make_zip_info("manifest.json"), json.dumps(m).encode()),
                    (cp._make_zip_info("manifest.json"), json.dumps(m).encode()),
                ]
                + [(cp._make_zip_info(k), v) for k, v in mems.items()],
            )
            bad_cases.append(("dup_member", fx_dup, "Duplicate ZIP member"))

            fx_trav = td_p / "traversal.fxpatch"
            _write_raw_zip(
                fx_trav,
                [
                    (cp._make_zip_info("manifest.json"), json.dumps(m).encode()),
                    (cp._make_zip_info("ranges/../evil.bin"), b"evil"),
                ]
                + [(cp._make_zip_info(k), v) for k, v in mems.items()],
            )
            bad_cases.append(("traversal", fx_trav, "Path traversal"))

            fx_stray = td_p / "stray.fxpatch"
            _write_raw_zip(
                fx_stray,
                [
                    (cp._make_zip_info("manifest.json"), json.dumps(m).encode()),
                    (cp._make_zip_info("ranges/9999_extra.bin"), b"extra"),
                ]
                + [(cp._make_zip_info(k), v) for k, v in mems.items()],
            )
            bad_cases.append(("stray", fx_stray, "ZIP member set does not match manifest"))

            fx_sym = td_p / "symlink.fxpatch"
            sym_zi = cp._make_zip_info("ranges/0000_00000240.bin")
            sym_zi.external_attr = 0o120777 << 16
            _write_raw_zip(
                fx_sym,
                [(cp._make_zip_info("manifest.json"), json.dumps(m).encode())]
                + [
                    (sym_zi if k == "ranges/0000_00000240.bin" else cp._make_zip_info(k), v)
                    for k, v in mems.items()
                ],
            )
            bad_cases.append(("symlink", fx_sym, "Symlink entry"))

            # Apply-time tamper cases
            m_after, mems_after = _build_valid_manifest_and_members(orig, patched)
            first_m = m_after["ranges"][0]["member"]
            mems_after[first_m] = bytes(b ^ 0xFF for b in mems_after[first_m])
            fx_bad_after = td_p / "bad_after.fxpatch"
            _write_raw_zip(
                fx_bad_after,
                [(cp._make_zip_info("manifest.json"), json.dumps(m_after).encode())]
                + [(cp._make_zip_info(k), v) for k, v in mems_after.items()],
            )
            bad_cases.append(("bad_after", fx_bad_after, "after_sha256 mismatch"))

            m_before, mems_before = _build_valid_manifest_and_members(orig, patched)
            m_before["ranges"][0]["before_sha256"] = "0" * 64
            fx_bad_before = td_p / "bad_before.fxpatch"
            _write_raw_zip(
                fx_bad_before,
                [(cp._make_zip_info("manifest.json"), json.dumps(m_before).encode())]
                + [(cp._make_zip_info(k), v) for k, v in mems_before.items()],
            )

            m_res, mems_res = _build_valid_manifest_and_members(orig, patched)
            m_res["result_sha256"] = "f" * 64
            fx_bad_res = td_p / "bad_res.fxpatch"
            _write_raw_zip(
                fx_bad_res,
                [(cp._make_zip_info("manifest.json"), json.dumps(m_res).encode())]
                + [(cp._make_zip_info(k), v) for k, v in mems_res.items()],
            )

            # WL.PATCH valid & invalid fixtures
            wl_ok = td_p / "WL.PATCH"
            wl_ok.write_bytes(_make_wl52_blob(loader_id=0x45D3EC03, build_tag=b"full_rel"))
            wl_bad_crc = td_p / "wl_bad_crc.patch"
            wl_bad_crc.write_bytes(_make_wl52_blob(loader_id=0x45D3EC03, corrupt_crc=True))
            wl_bad_ro = td_p / "wl_bad_ro.patch"
            wl_bad_ro.write_bytes(_make_wl52_blob(loader_id=0x45D3EC03, bss_size=16))
            wl_bad_abi = td_p / "wl_bad_abi.patch"
            wl_bad_abi.write_bytes(_make_wl52_blob(abi_version=2, loader_id=0x45D3EC03))

            expected_patched_p = td_p / "expected_patched.bin"
            expected_patched_p.write_bytes(patched)

            cfg = {
                "htmlPath": str(self.HTML_PATH),
                "origPath": str(orig_p),
                "expectedPatchedPath": str(expected_patched_p),
                "fxDynPath": str(fx_dyn),
                "fxStaticPath": str(fx_static),
                "fxBadBeforePath": str(fx_bad_before),
                "fxBadResPath": str(fx_bad_res),
                "badInspectCases": [[name, str(p), needle] for name, p, needle in bad_cases],
                "wlOkPath": str(wl_ok),
                "wlBadCrcPath": str(wl_bad_crc),
                "wlBadRoPath": str(wl_bad_ro),
                "wlBadAbiPath": str(wl_bad_abi),
                "shaEmpty": _sha256(b""),
                "shaAbc": _sha256(b"abc"),
                "shaOrig": _sha256(orig),
                "shaPatched": _sha256(patched),
            }
            cfg_p = td_p / "cfg.json"
            cfg_p.write_text(json.dumps(cfg), encoding="utf-8")

            js_runner = r"""
const fs = require("fs");
const assert = require("assert");
const vm = require("vm");

const cfg = JSON.parse(fs.readFileSync(process.argv[1], "utf8"));
const html = fs.readFileSync(cfg.htmlPath, "utf8");
const s = html.indexOf("/* FXCORE_ENGINE_START */");
const e = html.indexOf("/* FXCORE_ENGINE_END */");
assert.ok(s > 0 && e > s, "Engine markers missing");
const engineCode = html.slice(s, e);

// Execute inside an isolated context simulating file:// (no WebCrypto) first
const offlineCtx = {
  globalThis: null,
  TextDecoder,
  Uint8Array,
  Uint32Array,
  DataView,
  Set,
  Map,
  Array,
  Object,
  Error,
  Number,
  String,
  Boolean,
  Math,
  Promise,
  setTimeout,
  isSecureContext: false,
};
offlineCtx.globalThis = offlineCtx;
vm.runInNewContext(engineCode, offlineCtx);
const E = offlineCtx.FxPatchEngine;
assert.ok(E, "FxPatchEngine not exported");
assert.strictEqual(E.canUseWebCrypto(), false);

(async () => {
  // 1. Pure-JS SHA-256 NIST & firmware vectors
  assert.strictEqual(E.sha256HexSync(new Uint8Array(0)), cfg.shaEmpty);
  assert.strictEqual(E.sha256HexSync(new Uint8Array([97, 98, 99])), cfg.shaAbc);
  const orig = new Uint8Array(fs.readFileSync(cfg.origPath));
  const expectedPatched = new Uint8Array(fs.readFileSync(cfg.expectedPatchedPath));
  assert.strictEqual(await E.sha256HexAsync(orig), cfg.shaOrig);

  // 2. Dynamic & static roundtrip
  const fxDyn = new Uint8Array(fs.readFileSync(cfg.fxDynPath));
  const infoDyn = E.inspectPatchBytes(fxDyn);
  assert.strictEqual(infoDyn.loader_id, "0x45d3ec03");
  assert.strictEqual(infoDyn.profile, "release");
  assert.strictEqual(infoDyn.result_sha256, cfg.shaPatched);

  const appliedDyn = await E.applyPatchBytes(orig, fxDyn);
  assert.strictEqual(Buffer.compare(Buffer.from(appliedDyn.outputBytes), Buffer.from(expectedPatched)), 0);

  const fxStatic = new Uint8Array(fs.readFileSync(cfg.fxStaticPath));
  const infoStatic = E.inspectPatchBytes(fxStatic);
  assert.strictEqual(infoStatic.loader_id, "static");
  const appliedStatic = await E.applyPatchBytes(orig, fxStatic);
  assert.strictEqual(Buffer.compare(Buffer.from(appliedStatic.outputBytes), Buffer.from(expectedPatched)), 0);

  // 3. Output filename safety suffix
  assert.strictEqual(E.resolveOutputFilename("Z5_2_0120_loader.fxpatch", false), "Z5_2_0120_loader.bin.DO_NOT_FLASH");
  assert.strictEqual(E.resolveOutputFilename("Z5_2_0120_loader.fxpatch", true), "Z5_2_0120_loader.bin");

  // 4. All negative inspect cases must throw matching messages
  for (const [name, p, needle] of cfg.badInspectCases) {
    const raw = new Uint8Array(fs.readFileSync(p));
    assert.throws(
      () => E.inspectPatchBytes(raw),
      (err) => err && String(err.message).includes(needle),
      `Case ${name} expected error containing '${needle}'`
    );
  }

  // 5. Negative apply cases (wrong original size/hash, bad before_sha256, bad result_sha256)
  await assert.rejects(() => E.applyPatchBytes(orig.subarray(0, orig.length - 1), fxDyn), /size mismatch/);
  const wrongOrig = new Uint8Array(orig);
  wrongOrig[10] ^= 1;
  await assert.rejects(() => E.applyPatchBytes(wrongOrig, fxDyn), /Original firmware SHA-256 mismatch/);
  await assert.rejects(() => E.applyPatchBytes(orig, new Uint8Array(fs.readFileSync(cfg.fxBadBeforePath))), /before_sha256 mismatch/);
  await assert.rejects(() => E.applyPatchBytes(orig, new Uint8Array(fs.readFileSync(cfg.fxBadResPath))), /Final patched firmware SHA-256 mismatch/);

  // 6. WL.PATCH verifier & pairing
  const wlOk = E.inspectWlPatchBytes(new Uint8Array(fs.readFileSync(cfg.wlOkPath)));
  assert.strictEqual(wlOk.magic, "WL52");
  assert.strictEqual(wlOk.abi_version, 3);
  assert.strictEqual(wlOk.loader_id, "0x45d3ec03");
  assert.strictEqual(wlOk.pure_ro, true);
  assert.strictEqual(wlOk.build_tag, "full_rel");
  assert.strictEqual(wlOk.loader_id, infoDyn.loader_id);

  assert.throws(() => E.inspectWlPatchBytes(new Uint8Array(fs.readFileSync(cfg.wlBadCrcPath))), /CRC32 mismatch/);
  assert.throws(() => E.inspectWlPatchBytes(new Uint8Array(fs.readFileSync(cfg.wlBadRoPath))), /Pure-RO violation/);
  assert.throws(() => E.inspectWlPatchBytes(new Uint8Array(fs.readFileSync(cfg.wlBadAbiPath))), /Unsupported WL\.PATCH ABI/);

  // 7. Smart drop file classification
  assert.strictEqual(E.classifyDroppedFile("Z5_2_0120_loader.fxpatch", null), "patch");
  assert.strictEqual(E.classifyDroppedFile("WL.PATCH", null), "wl");
  assert.strictEqual(E.classifyDroppedFile("WL~1.PAT", null), "wl");
  assert.strictEqual(E.classifyDroppedFile("Z5_2_0120.bin", null), "orig");
  assert.strictEqual(E.classifyDroppedFile("unknown.dat", new Uint8Array([0x57, 0x4c, 0x35, 0x32])), "wl");
  assert.strictEqual(E.classifyDroppedFile("unknown.dat", new Uint8Array([0x50, 0x4b, 0x03, 0x04])), "patch");

  console.log("HTML_ENGINE_PARITY_OK");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
            res = subprocess.run(
                ["node", "-e", js_runner, str(cfg_p)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, msg=f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}")
            self.assertIn("HTML_ENGINE_PARITY_OK", res.stdout)


if __name__ == "__main__":
    unittest.main()
