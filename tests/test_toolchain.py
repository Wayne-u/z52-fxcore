"""Host unit tests for feature resolution, allocators, shared hook bus, and menu_gen."""
from __future__ import annotations

import binascii
import hashlib
import itertools
import json
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from features import ALL_FEATURES, FEATURE_ORDER, PRESETS, REGISTRY, resolve_features
from firmware.z52_c120.symbols import (
    CAVE_CODE_LIMIT,
    CAVE_CODE_START,
    CAVE_COPY_END,
    CORE_RAM_SIZE,
    DISP_VA_RAM_SIZE,
    DISP_VA_RAM_VA,
    FEATURE_RAM_LIMIT_VA,
    ISP_MIPU_RAM_SIZE,
    ISP_MIPU_RAM_VA,
    LOADER_RAM_SIZE,
    LOADER_RAM_VA,
    LUT_POOL_SIZE,
    LUT_POOL_VA,
    STATE_RAM_SIZE,
    STATE_RAM_VA,
)
from tests.helpers import prepare_target_gen_dir
from tools.verify_reverse_restore import verify_reverse_restore
from z52patch.builder import CaveAllocator, Feature, RamAllocator
from z52patch.hooks import HookSpec, generate_hooks_source
from z52patch.image import MAIN_SHA256, Image
from z52patch.linker import compile_and_link
from z52patch.menu_gen import (
    MENU_ITEM_ID_BASE,
    MENU_MAX_OPTIONS,
    MENU_SLOT_ITEM_BASE,
    MENU_SLOT_SUB_OPT_BASE,
    allocate_menu_items,
)
from z52patch.ui_schema import ChoiceWidget, ListWidget, PageSpec, Text, ToggleWidget
from z52patch.verify import verify_package_pair

ROOT = Path(__file__).resolve().parents[1]
STOCK_MAIN_BI = ROOT / "local" / "unpacked_z52" / "eg2270_0120i0.bi"
STOCK_PKG_BIN = ROOT / "local" / "origin_bin" / "Z5_2_0120.bin"
AES_KEY_BIN = ROOT / "local" / "keys_backup" / "z52_aes_48b.bin"
SALT_BIN = ROOT / "local" / "keys_backup" / "z52_sha1_salt_8b.bin"
LOADER_BUILD_MANIFEST = ROOT / "build" / "loader" / "manifest.json"
LOADER_EG_BI = ROOT / "build" / "loader" / "eg2270_loader.bi"
LOADER_PKG_DNF = ROOT / "build" / "loader" / "Z5_2_0120_loader.bin.DO_NOT_FLASH"
_AARCH64_RET = b"\xC0\x03\x5F\xD6"


class TestFeatureRegistry(unittest.TestCase):
    def test_deterministic_order_and_dedup(self) -> None:
        a = [f.name for f in resolve_features(["ui_zh", "log", "ui_zh"])]
        b = [f.name for f in resolve_features(["gate", "log", "ui_zh"])]
        self.assertEqual(a, ["gate", "log", "ui_zh"])
        self.assertEqual(a, b)
        full_rev = [f.name for f in resolve_features(list(reversed(FEATURE_ORDER)))]
        self.assertEqual(tuple(full_rev), FEATURE_ORDER)

    def test_presets_resolve_cleanly(self) -> None:
        for pname, feats in PRESETS.items():
            resolved = [f.name for f in resolve_features(list(feats))]
            self.assertGreaterEqual(len(resolved), len(feats), f"preset {pname}")
            for req in feats:
                self.assertIn(req, resolved)

    def test_unknown_feature_rejected(self) -> None:
        with self.assertRaises(ValueError):
            resolve_features(["nonexistent_feature"])

    def test_circular_dependency_rejected(self) -> None:
        class A(Feature):
            name = "a"
            requires = ("b",)

        class B(Feature):
            name = "b"
            requires = ("a",)

        with self.assertRaises(ValueError):
            resolve_features(["a"], registry={"a": A, "b": B})

    def test_conflict_detection(self) -> None:
        class Base(Feature):
            name = "base"

        class ModeA(Feature):
            name = "mode_a"
            requires = ("base",)
            conflicts = ("mode_b",)

        class ModeB(Feature):
            name = "mode_b"
            requires = ("base",)

        reg = {"base": Base, "mode_a": ModeA, "mode_b": ModeB}
        with self.assertRaises(ValueError):
            resolve_features(["mode_a", "mode_b"], registry=reg)
        # Order-independent symmetric conflict check
        with self.assertRaises(ValueError):
            resolve_features(["mode_b", "mode_a"], registry=reg)
        self.assertEqual([f.name for f in resolve_features(["mode_a"], registry=reg)], ["base", "mode_a"])

    def test_domains_present(self) -> None:
        self.assertEqual(REGISTRY["gate"].domain, "core")
        self.assertEqual(REGISTRY["ui_zh"].domain, "core")
        self.assertEqual(REGISTRY["log"].domain, "video")

    def test_dynamic_feature_combinations_are_order_independent(self) -> None:
        dynamic_candidates = [cls.name for cls in ALL_FEATURES if cls.name not in ("gate", "ui_zh")]
        self.assertGreater(len(dynamic_candidates), 0)

        unique_resolved: set[tuple[str, ...]] = set()
        for r in range(1, len(dynamic_candidates) + 1):
            for combo in itertools.combinations(dynamic_candidates, r):
                fwd = tuple(f.name for f in resolve_features(list(combo)))
                rev = tuple(f.name for f in resolve_features(list(reversed(combo)) + list(combo)))
                self.assertEqual(fwd, rev, f"Order/duplicate sensitivity for {combo}")
                unique_resolved.add(fwd)

        self.assertGreater(len(unique_resolved), len(dynamic_candidates))
        for name in dynamic_candidates:
            self.assertTrue(any(name in grp for grp in unique_resolved), f"{name} missing from combinations")


class TestAllocators(unittest.TestCase):
    def test_cave_allocator_alignment_and_bounds(self) -> None:
        cave = CaveAllocator(start_va=0x408D4000, limit_va=0x408D4100)
        va1 = cave.reserve(12, "a", align=64)
        va2 = cave.reserve(32, "b", align=64)
        self.assertEqual(va1, 0x408D4000)
        self.assertEqual(va2, 0x408D4040)
        self.assertEqual(cave.used_bytes, 0x60)
        with self.assertRaises(ValueError):
            cave.reserve(0x100, "too_big", align=64)
        with self.assertRaises(ValueError):
            cave.reserve(16, "bad_align", align=48)

    def test_cave_code_limit_protects_lut_pool(self) -> None:
        # CAVE_CODE_LIMIT (0x40B80000) keeps static code/rodata strictly below
        # the 256 KB LUT pool alias (0x40BA0000..0x40BDFFFF -> 0x0A165A0000..0x0A165DFFFF)
        self.assertEqual(CAVE_CODE_LIMIT, 0x40B80000)
        self.assertEqual(CAVE_COPY_END, 0x40BF0000)
        self.assertEqual(LUT_POOL_VA, 0x0A165A0000)
        self.assertEqual(LUT_POOL_SIZE, 0x40000)
        self.assertLess(CAVE_CODE_START, CAVE_CODE_LIMIT)
        self.assertLess(CAVE_CODE_LIMIT, CAVE_COPY_END)

        cave = CaveAllocator()
        self.assertEqual(cave.limit_va, CAVE_CODE_LIMIT)

    def test_ram_allocator_duplicates_bounds_and_top_4kb_loader_reservation(self) -> None:
        ram = RamAllocator(start_va=0x0A165F0100, limit_va=0x0A165F0300)
        va1 = ram.reserve("feat1", 100, align=64)
        self.assertEqual(va1, 0x0A165F0100)
        self.assertEqual(ram.slots["feat1"]["offset"], 0x100)
        with self.assertRaises(ValueError):
            ram.reserve("feat1", 64)
        with self.assertRaises(ValueError):
            ram.reserve("feat2", 0x300)

        # Default RamAllocator MUST reserve the top 12 KB (+0xD000..+0xFFFF) for fixed
        # Layer-2 driver slots (ISP_MIPU +0xD000, DISP_VA +0xE000) and resident loader (+0xF000)
        self.assertEqual(ISP_MIPU_RAM_VA, 0x0A165FD000)
        self.assertEqual(ISP_MIPU_RAM_SIZE, 0x1000)
        self.assertEqual(DISP_VA_RAM_VA, 0x0A165FE000)
        self.assertEqual(DISP_VA_RAM_SIZE, 0x1000)
        self.assertEqual(LOADER_RAM_VA, STATE_RAM_VA + STATE_RAM_SIZE - LOADER_RAM_SIZE)
        self.assertEqual(LOADER_RAM_VA, 0x0A165FF000)
        self.assertEqual(LOADER_RAM_SIZE, 0x1000)
        self.assertEqual(FEATURE_RAM_LIMIT_VA, ISP_MIPU_RAM_VA)
        default_ram = RamAllocator()
        self.assertEqual(default_ram.start_va, STATE_RAM_VA + CORE_RAM_SIZE)
        self.assertEqual(default_ram.limit_va, FEATURE_RAM_LIMIT_VA)
        avail = FEATURE_RAM_LIMIT_VA - (STATE_RAM_VA + CORE_RAM_SIZE)
        default_ram.reserve("max_fit", avail, align=64)
        with self.assertRaises(ValueError):
            default_ram.reserve("spills_into_driver_ram", 64, align=64)
        with self.assertRaises(ValueError):
            RamAllocator(limit_va=LOADER_RAM_VA)

    @unittest.skipUnless(shutil.which("clang"), "clang is required for loader_id compile check")
    def test_loader_id_const_in_rodata_and_overridable(self) -> None:
        loader_c = ROOT / "runtime" / "core" / "z52_loader.c"
        src = loader_c.read_text(encoding="utf-8")
        self.assertIn("Z52_LOADER_ID_VALUE", src)
        self.assertIn("z52_loader_id_const", src)

        with tempfile.TemporaryDirectory() as td:
            from z52patch.slots import generate_loader_slots_header

            td_p = prepare_target_gen_dir(Path(td))
            generate_loader_slots_header(td_p / "z52_loader_slots_gen.h")
            obj = td_p / "z52_loader_id.o"
            cmd = [
                "clang",
                "--target=aarch64-none-elf",
                "-O2",
                "-ffreestanding",
                "-fno-pic",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-DZ52_LOADER_ID_VALUE=0xCAFEBABEu",
                f"-I{td_p}",
                f"-I{ROOT / 'runtime' / 'core'}",
                f"-I{ROOT / 'runtime' / 'services'}",
                f"-I{ROOT / 'runtime' / 'drivers'}",
                f"-I{ROOT / 'firmware' / 'z52_c120'}",
                "-c",
                str(loader_c),
                "-o",
                str(obj),
            ]
            res = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, f"clang failed with Z52_LOADER_ID_VALUE:\n{res.stderr}")
            self.assertIn(b"\xBE\xBA\xFE\xCA", obj.read_bytes())


class TestHookBus(unittest.TestCase):
    def test_hook_spec_validation(self) -> None:
        with self.assertRaises(ValueError):
            HookSpec(0x40E00000, 0x40D00000, "fn_a", stage="middle")
        with self.assertRaises(ValueError):
            HookSpec(0x40E00002, 0x40D00000, "fn_a")
        with self.assertRaises(ValueError):
            HookSpec(0x40E00000, 0x40D00000, "bad-name")

    def test_orig_callee_mismatch_rejected(self) -> None:
        specs = [
            HookSpec(0x40E00000, 0x40D00000, "fn_a", stage="before", priority=10),
            HookSpec(0x40E00000, 0x40D00004, "fn_b", stage="after", priority=20),
        ]
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(ValueError):
                generate_hooks_source(specs, Path(td) / "z52_hooks.c")

    def test_shared_hook_codegen_priority_and_aarch64_link(self) -> None:
        specs = [
            HookSpec(0x40E00000, 0x40D00000, "hook_before_late", stage="before", priority=80),
            HookSpec(0x40E00000, 0x40D00000, "hook_before_early", stage="before", priority=10),
            HookSpec(0x40E00000, 0x40D00000, "hook_after_one", stage="after", priority=50),
        ]
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            hooks_c = td_path / "z52_hooks.c"
            records = generate_hooks_source(specs, hooks_c)
            self.assertEqual(len(records), 1)
            rec = records[0]
            self.assertEqual([h["fn"] for h in rec["before"]], ["hook_before_early", "hook_before_late"])
            self.assertEqual([h["fn"] for h in rec["after"]], ["hook_after_one"])

            # Verify generated C compiles & links cleanly for AArch64
            stubs_c = td_path / "stubs.c"
            stubs_c.write_text(
                "#include <stdint.h>\n"
                "void hook_before_early(uint64_t *r) { r[0] += 1; }\n"
                "void hook_before_late(uint64_t *r)  { r[0] += 2; }\n"
                "void hook_after_one(uint64_t *r)    { r[0] += 3; }\n",
                encoding="utf-8",
            )
            blob, syms, _ = compile_and_link(
                [hooks_c, stubs_c],
                cave_va=0x408D4000,
                limit_va=0x408E0000,
                external_symbols={rec["orig_sym"]: rec["orig_callee"]},
            )
            self.assertGreater(len(blob), 0)
            self.assertIn(rec["trampoline_sym"], syms)

    def test_cond_skip_hook_validation_and_static_link(self) -> None:
        bad_cases = (
            ("after_stage", 0x40E765DC, 0x40E765E0, "after", 0x40E765E8, 0xF94362E0),
            ("pc_relative", 0x40E719F4, 0x40E719F8, "before", 0x40E71A00, 0xB4000060),
            ("bad_fallthrough", 0x40E765DC, 0x40E765E4, "before", 0x40E765E8, 0xF94362E0),
        )
        for label, tva, ft, stg, sk, insn in bad_cases:
            with self.subTest(case=label):
                with self.assertRaises(ValueError):
                    HookSpec(tva, ft, "fn_a", stage=stg, kind="b_cond_skip", skip_va=sk, orig_insn=insn)
        # Valid b_cond_skip compiles & links cleanly for AArch64
        specs = [
            HookSpec(0x40E765DC, 0x40E765E0, "cond_cb", stage="before", priority=20,
                     kind="b_cond_skip", skip_va=0x40E765E8, orig_insn=0xF94362E0),
        ]
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            hooks_c = td_path / "z52_hooks.c"
            records = generate_hooks_source(specs, hooks_c)
            self.assertEqual(len(records), 1)
            rec = records[0]
            self.assertEqual(rec["kind"], "b_cond_skip")
            self.assertFalse(rec["link"])
            self.assertEqual(rec["skip_va"], 0x40E765E8)
            self.assertEqual(rec["orig_insn"], 0xF94362E0)
            stubs_c = td_path / "stubs.c"
            stubs_c.write_text(
                "#include <stdint.h>\nvoid cond_cb(uint64_t *r) { r[30] = 1ULL; }\n",
                encoding="utf-8",
            )
            blob, syms, _ = compile_and_link(
                [hooks_c, stubs_c],
                cave_va=0x408D4000,
                limit_va=0x408E0000,
                external_symbols={
                    rec["orig_sym"]: rec["orig_callee"],
                    rec["skip_sym"]: rec["skip_va"],
                },
            )
            self.assertGreater(len(blob), 0)
            self.assertIn(rec["trampoline_sym"], syms)


class TestMenuGen(unittest.TestCase):
    def test_spec_validation(self) -> None:
        self.assertEqual(MENU_MAX_OPTIONS, 9)
        self.assertEqual(MENU_SLOT_SUB_OPT_BASE + MENU_MAX_OPTIONS, MENU_SLOT_ITEM_BASE)
        ab = (Text("A", "A"), Text("B", "B"))
        self.assertEqual(len(ChoiceWidget(tuple(Text(str(i), str(i)) for i in range(9)), "g", "p").options), 9)
        for bad in (
            lambda: ToggleWidget((*ab, Text("C", "C")), "g", "p"),  # type: ignore[arg-type]
            lambda: ChoiceWidget(tuple(Text(str(i), str(i)) for i in range(10)), "g", "p"),
            lambda: PageSpec("bad", Text("T", "T"), ToggleWidget(ab, get_fn="g", pick_fn="p"), target="invalid"),
            lambda: ListWidget(ab, "g", "p", "bad-ident", "ok_cb"),
            lambda: ListWidget(ab, "g", "p", "ok_open", "1bad"),
            lambda: ChoiceWidget(ab, "g", "p", get_short_label_fn="a b"),
        ):
            with self.assertRaises(ValueError):
                bad()

    def test_multi_item_allocation_and_slot_budget(self) -> None:
        from z52patch.menu_gen import MENU_SLOT_MAX
        t2 = ToggleWidget((Text("关", "OFF"), Text("开", "ON")), get_fn="g", pick_fn="p")
        specs = [
            PageSpec("log", Text("Log", "Log"), ChoiceWidget((Text("A", "A"), Text("B", "B"), Text("C", "C")), "g1", "p1")),
            PageSpec("fc", Text("FC", "FC"), t2),
        ]
        alloc = allocate_menu_items(specs, stock_count=46)
        self.assertEqual((alloc[0]["label_slot"], alloc[0]["value_slot"], alloc[0]["parent_item_id"]),
                         (MENU_SLOT_ITEM_BASE, MENU_SLOT_ITEM_BASE + 1, MENU_ITEM_ID_BASE))
        self.assertEqual((alloc[1]["label_slot"], alloc[1]["value_slot"], alloc[1]["parent_item_id"]),
                         (MENU_SLOT_ITEM_BASE + 2, MENU_SLOT_ITEM_BASE + 3, MENU_ITEM_ID_BASE + 4))
        with self.assertRaises(ValueError):
            allocate_menu_items([specs[0], specs[0]], stock_count=46)
        max_items = (MENU_SLOT_MAX - MENU_SLOT_ITEM_BASE + 1) // 2
        with self.assertRaises(ValueError):
            allocate_menu_items([PageSpec(f"item_{i}", Text(f"P{i}", f"P{i}"), t2) for i in range(max_items + 1)], stock_count=46)


class TestReverseRestoreAndBaselinePackages(unittest.TestCase):
    """Verify reverse-restore against stock MAIN and baseline loader package verification."""

    @unittest.skipUnless(STOCK_MAIN_BI.exists(), "unpacked stock eg2270_0120i0.bi not present")
    def test_reverse_restore_synthetic_positive_and_negative_cases(self) -> None:
        stock_payload = STOCK_MAIN_BI.read_bytes()[:-2]
        img = Image(stock_payload)
        img.put(0x408D4000, _AARCH64_RET * 4, "synthetic cave probe", zero=True)
        patched_payload = img.finalize()
        patched_sha = hashlib.sha256(patched_payload).hexdigest()

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            eg_path = td_path / "eg2270_synth.bi"
            eg_path.write_bytes(patched_payload)
            base_manifest = {
                "eg_output": str(eg_path),
                "eg_sha256": patched_sha,
                "edits": img.edits,
            }
            m_ok = td_path / "manifest.json"
            m_ok.write_text(json.dumps(base_manifest), encoding="utf-8")

            rep = verify_reverse_restore(m_ok, None, STOCK_MAIN_BI)
            self.assertEqual(rep["status"], "VERIFIED")
            self.assertEqual(rep["restored_sha256"], MAIN_SHA256)
            self.assertEqual(rep["edit_count"], 1)

            patched_crc = binascii.crc_hqx(patched_payload, 0)
            eg_crc_path = td_path / "eg2270_synth_crc.bi"
            eg_crc_path.write_bytes(patched_payload + struct.pack(">H", patched_crc))
            rep_crc = verify_reverse_restore(m_ok, eg_crc_path, STOCK_MAIN_BI)
            self.assertEqual(rep_crc["status"], "VERIFIED")

            eg_bad_crc = td_path / "eg2270_bad_crc.bi"
            eg_bad_crc.write_bytes(patched_payload + struct.pack(">H", patched_crc ^ 0xFFFF))
            with self.assertRaisesRegex(ValueError, "trailing CRC16 mismatch"):
                verify_reverse_restore(m_ok, eg_bad_crc, STOCK_MAIN_BI)

            tampered_eg = bytearray(patched_payload)
            tampered_eg[0] ^= 0xFF
            tampered_eg_path = td_path / "tampered_undeclared.bi"
            tampered_eg_path.write_bytes(bytes(tampered_eg))
            m_undec = dict(base_manifest, eg_sha256=hashlib.sha256(tampered_eg).hexdigest())
            m1 = td_path / "m_undeclared.json"
            m1.write_text(json.dumps(m_undec), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Undeclared byte modification"):
                verify_reverse_restore(m1, tampered_eg_path, STOCK_MAIN_BI)

            for fname, mutate_fn, pattern in (
                ("m_bad_after.json", lambda d: d["edits"][0].__setitem__("after_sha256", "0" * 64), "Patched bytes mismatch"),
                ("m_bad_before.json", lambda d: d["edits"][0].__setitem__("before_sha256", "f" * 64), "Stock bytes mismatch"),
                ("m_overlap.json", lambda d: d["edits"].append(dict(d["edits"][0])), "Overlapping manifest edits"),
                ("m_va_mismatch.json", lambda d: d["edits"][0].__setitem__("offset", d["edits"][0]["offset"] + 4), "disagrees with offset"),
                ("m_no_eg_sha.json", lambda d: d.pop("eg_sha256"), "missing valid 'eg_sha256'"),
                ("m_no_addr.json", lambda d: d["edits"][0].pop("address"), "missing valid 'address'"),
            ):
                doc = json.loads(json.dumps(base_manifest))
                mutate_fn(doc)
                mp = td_path / fname
                mp.write_text(json.dumps(doc), encoding="utf-8")
                with self.subTest(case=fname):
                    with self.assertRaisesRegex(ValueError, pattern):
                        verify_reverse_restore(mp, eg_path, STOCK_MAIN_BI)

    @unittest.skipUnless(
        STOCK_MAIN_BI.exists() and LOADER_BUILD_MANIFEST.exists() and LOADER_EG_BI.exists(),
        "stock MAIN or build/loader artifacts not present",
    )
    def test_loader_reverse_restore_matches_stock_sha256(self) -> None:
        report = verify_reverse_restore(LOADER_BUILD_MANIFEST, LOADER_EG_BI, STOCK_MAIN_BI)
        self.assertEqual(report["status"], "VERIFIED")
        self.assertEqual(report["restored_sha256"], MAIN_SHA256)
        self.assertEqual(report["stock_sha256"], MAIN_SHA256)
        self.assertGreater(int(report["edit_count"]), 0)

    @unittest.skipUnless(
        STOCK_PKG_BIN.exists()
        and AES_KEY_BIN.exists()
        and SALT_BIN.exists()
        and LOADER_PKG_DNF.exists()
        and LOADER_BUILD_MANIFEST.exists(),
        "stock firmware, keys, or loader package not present",
    )
    def test_baseline_loader_package_pair_verification(self) -> None:
        manifest = json.loads(LOADER_BUILD_MANIFEST.read_text(encoding="utf-8"))
        allowed = [(e["offset"], e["offset"] + e["bytes"]) for e in manifest["edits"]]
        report = verify_package_pair(
            STOCK_PKG_BIN.read_bytes(),
            LOADER_PKG_DNF.read_bytes(),
            AES_KEY_BIN.read_bytes(),
            SALT_BIN.read_bytes(),
            allowed_main_ranges=allowed,
        )
        self.assertEqual(report["status"], "VERIFIED")
        self.assertEqual(report["output_sha256"], manifest["package_sha256"])


if __name__ == "__main__":
    unittest.main()
