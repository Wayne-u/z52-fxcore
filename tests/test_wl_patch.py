"""Unit, AArch64 compile, and Unicorn execution tests for Loader v3 & Z52/WL.PATCH."""
from __future__ import annotations

import hashlib
import json
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from features import PRESETS, resolve_features
from firmware.z52_c120.symbols import (
    CAVE_CODE_START,
    FW_FUNCS,
    LOADER_RAM_VA,
    LUT_POOL_VA,
    STATE_RAM_VA,
)
from tests.helpers import (
    RELEASE_LOADER_ID,
    assert_aarch64_pure_ro,
    get_cached_loader_dir,
    prepare_target_gen_dir,
)
from z52patch.hooks import HookSpec, generate_hooks_source, is_aarch64_pc_relative
from z52patch.image import Image
from z52patch.linker import compile_and_link
from z52patch.manifest import (
    check_loader_reflash_needed,
    compute_loader_abi_hash,
    verify_loader_manifest,
    verify_wl_patch_against_manifest,
    write_loader_manifest,
)
from z52patch.slots import (
    DEFAULT_PROFILE,
    LOADER_ABI_VERSION,
    LOADER_API_STRUCT_SIZE,
    LOADER_BEFORE_ONLY_MASK,
    LOADER_CALL_SITES,
    LOADER_HOOK_SLOTS,
    LOADER_MANIFEST_SCHEMA_VERSION,
    LOADER_MAX_SLOTS,
    LOADER_SLOT_BY_ID,
    LOADER_SLOT_BY_NAME,
    LOADER_SLOT_BY_VA,
    LOADER_TARGET,
    LOADER_VALID_SLOT_MASK,
    REQUIRED_LOADER_SYMBOLS,
    CallSiteSpec,
    LoaderSlotSpec,
    compute_before_only_mask,
    compute_slot_valid_mask,
    format_mask128,
    generate_loader_slots_header,
    generate_loader_tramps_source,
    group_single_entry_hook_regs,
    loader_capabilities_for_profile,
    parse_loader_slots,
    resolve_dynamic_hook_registrations,
    resolve_hook_specs_to_slots,
    slots_for_profile,
    verify_loader_slots_against_image,
)
from z52patch.wl_patch import (
    WL_CODE_MAX,
    WL_DATA_MAX,
    WL_DATA_SAFE_LIMIT,
    WL_DATA_VA,
    WL_FILE_MAX,
    WL_HEADER_STRUCT,
    WL_LOAD_VA,
    WL_MAGIC,
    RuntimeDataPatcher,
    SymbolicSymMap,
    build_wl_patch,
    emit_wl_entry_source,
    pack_wl_patch,
    unpack_wl_patch,
    validate_wl_patch,
)

try:
    import unicorn
    import unicorn.arm64_const as uc_arm64

    _HAS_UNICORN = True
except ImportError:
    _HAS_UNICORN = False

ROOT = Path(__file__).resolve().parents[1]
RUNTIME_DIR = ROOT / "runtime"
RUNTIME_INC_DIRS = [
    RUNTIME_DIR / "core",
    RUNTIME_DIR / "services",
    RUNTIME_DIR / "drivers",
    RUNTIME_DIR / "ui",
    RUNTIME_DIR / "codecs",
]
RUNTIME_INC_FLAGS = [f"-I{d}" for d in RUNTIME_INC_DIRS]
FW_DIR = ROOT / "firmware" / "z52_c120"
LOG_LUT_DIR = ROOT / "features" / "video" / "log_lut"
STOCK_MAIN_BI = ROOT / "local" / "unpacked_z52" / "eg2270_0120i0.bi"


_RET = b"\xC0\x03\x5F\xD6"


class TestWlPatchFormat(unittest.TestCase):
    @staticmethod
    def _pack(code: bytes = _RET * 4, **kwargs: object) -> bytes:
        kwargs.setdefault("entry_va", WL_LOAD_VA)
        kwargs.setdefault("loader_id", 0x12345678)
        return pack_wl_patch(code, **kwargs)  # type: ignore[arg-type]

    def test_pack_unpack_and_crc32(self) -> None:
        code = _RET * 8  # 32B of AArch64 RET (strict Pure-RO in Loader v3)
        raw = self._pack(code, feature_mask=0x1F, build_tag="2026-12-22")
        self.assertEqual(len(raw), WL_HEADER_STRUCT.size + len(code))
        hdr = validate_wl_patch(raw, expected_abi=LOADER_ABI_VERSION, expected_loader_id=0x12345678)
        self.assertEqual(
            (hdr.magic, hdr.abi_version, hdr.load_va, hdr.entry_va, hdr.data_va),
            (WL_MAGIC, LOADER_ABI_VERSION, WL_LOAD_VA, WL_LOAD_VA, WL_DATA_VA),
        )
        self.assertEqual(
            (hdr.code_size, hdr.data_size, hdr.bss_size, hdr.feature_mask, hdr.build_tag),
            (len(code), 0, 0, 0x1F, "2026-12-22"),
        )
        _, got_code, got_data = unpack_wl_patch(raw)
        self.assertEqual((got_code, got_data), (code, b""))

    def test_pure_ro_and_data_safe_limit_protects_lut_pool(self) -> None:
        self.assertEqual(WL_DATA_SAFE_LIMIT, 0x20000)
        self.assertEqual(WL_DATA_VA + WL_DATA_SAFE_LIMIT, LUT_POOL_VA)
        self.assertEqual(WL_FILE_MAX, WL_CODE_MAX)
        with self.assertRaisesRegex(ValueError, "Pure-RO violation"):
            self._pack(data_bytes=b"\x01\x02\x03\x04", loader_id=1)
        with self.assertRaisesRegex(ValueError, "Pure-RO violation"):
            self._pack(bss_size=4, loader_id=1)

    def test_validation_rejections(self) -> None:
        self.assertEqual(LOADER_ABI_VERSION, 3)
        base = self._pack(_RET * 8, loader_id=0x12345678, build_tag="v3-sample")
        hdr_ok = validate_wl_patch(base, expected_abi=LOADER_ABI_VERSION, expected_loader_id=0x12345678)
        self.assertEqual((hdr_ok.abi_version, hdr_ok.data_size, hdr_ok.bss_size), (3, 0, 0))

        _fields = (
            "magic", "abi_version", "loader_id", "flags", "load_va", "entry_va",
            "data_va", "code_size", "data_size", "bss_size", "crc32", "feature_mask", "build_tag",
        )

        def mutate(raw: bytes, field: str, val: object) -> bytes:
            vals = list(WL_HEADER_STRUCT.unpack_from(raw, 0))
            vals[_fields.index(field)] = val
            return WL_HEADER_STRUCT.pack(*vals) + raw[WL_HEADER_STRUCT.size:]

        corrupt_crc = bytearray(base)
        corrupt_crc[-1] ^= 0x01
        nonzero_data = mutate(base, "data_size", 4) + b"\x01\x02\x03\x04"
        nonzero_bss = mutate(base, "bss_size", 4)
        cases: list[tuple[str, bytes, dict[str, object], str]] = [
            ("crc", bytes(corrupt_crc), {"expected_loader_id": 0x12345678}, "CRC32 mismatch"),
            ("v2_rejected", mutate(base, "abi_version", 2), {"expected_loader_id": 0x12345678}, "ABI version mismatch"),
            ("v4_rejected", mutate(base, "abi_version", 4), {"expected_loader_id": 0x12345678}, "ABI version mismatch"),
            ("expected_v2_rejected", base, {"expected_abi": 2, "expected_loader_id": 0x12345678}, "Unsupported expected_abi"),
            ("bad_id", mutate(base, "loader_id", 0xAABBCCDD), {"expected_loader_id": 0x11223344}, "loader_id mismatch"),
            ("zero_id_bound", mutate(base, "loader_id", 0), {"expected_loader_id": 0x11223344}, "non-zero"),
            ("zero_id_unbound", mutate(base, "loader_id", 0), {}, "non-zero"),
            ("bad_magic", b"NOPE" + base[4:], {}, "Bad WL.PATCH magic"),
            ("truncated", base[:-4], {}, "size mismatch"),
            ("misaligned_entry", mutate(base, "entry_va", WL_LOAD_VA + 2), {}, "Invalid WL.PATCH entry_va"),
            ("oob_entry", mutate(base, "entry_va", WL_LOAD_VA + 0x100), {}, "Invalid WL.PATCH entry_va"),
            ("nonzero_data", nonzero_data, {"expected_loader_id": 0x12345678}, "Pure-RO violation"),
            ("nonzero_bss", nonzero_bss, {"expected_loader_id": 0x12345678}, "Pure-RO violation"),
            ("oversized_code", mutate(base, "code_size", WL_CODE_MAX), {}, "exceeds"),
        ]
        for label, raw, kwargs, pattern in cases:
            with self.subTest(case=label):
                with self.assertRaisesRegex(ValueError, pattern):
                    validate_wl_patch(raw, **kwargs)  # type: ignore[arg-type]

        # Exact max total size (64 B header + code == WL_FILE_MAX) must pass
        max_code = _RET * ((WL_FILE_MAX - WL_HEADER_STRUCT.size) // 4)
        max_raw = self._pack(max_code, loader_id=0x12345678)
        self.assertEqual(len(max_raw), WL_FILE_MAX)
        max_hdr = validate_wl_patch(max_raw, expected_abi=LOADER_ABI_VERSION, expected_loader_id=0x12345678)
        self.assertEqual(max_hdr.code_size, WL_FILE_MAX - WL_HEADER_STRUCT.size)

    def test_baseline_wl_patch_pure_ro_and_manifest_pairing(self) -> None:
        loader_manifest = ROOT / "build" / "loader" / "loader_manifest.json"
        sd_patch_bin = ROOT / "build" / "sd_card" / "Z52" / "WL.PATCH"
        sd_patch_manifest = ROOT / "build" / "sd_card" / "patch_manifest.json"
        if not (loader_manifest.exists() and sd_patch_bin.exists() and sd_patch_manifest.exists()):
            self.skipTest("baseline loader/patch artifacts not present")
        loader_info = verify_loader_manifest(loader_manifest)
        raw_patch = sd_patch_bin.read_bytes()
        hdr = validate_wl_patch(raw_patch, expected_abi=LOADER_ABI_VERSION, expected_loader_id=loader_info.loader_id)
        _hdr2, _code, data = unpack_wl_patch(raw_patch)
        self.assertEqual((hdr.data_size, hdr.bss_size, len(data)), (0, 0, 0))
        pdoc = json.loads(sd_patch_manifest.read_text(encoding="utf-8"))
        self.assertEqual((pdoc["header"]["data_size"], pdoc["header"]["bss_size"]), (0, 0))
        self.assertEqual(int(pdoc["header"]["loader_id"], 16), loader_info.loader_id)


class TestLoaderV3SlotsAndGroupResolution(unittest.TestCase):
    def test_parse_loader_slots_rejects_dup_va_oob_id_and_pc_relative_cond_skip(self) -> None:
        # 1. Duplicate physical VA across slots rejected
        bad_dup_va_hooks = {
            "h0": (0x40C9C89C, FW_FUNCS["fw_jpeg_kick"]),
            "h1": (0x40C9C89C, FW_FUNCS["fw_jpeg_kick"]),
        }
        with self.assertRaisesRegex(ValueError, "Duplicate physical call_va"):
            parse_loader_slots(
                [
                    {"id": 0, "name": "s0", "mode": "single", "tramp_kind": "call", "orig_sym": "fw_jpeg_kick", "hooks": ("h0",)},
                    {"id": 1, "name": "s1", "mode": "single", "tramp_kind": "call", "orig_sym": "fw_jpeg_kick", "hooks": ("h1",)},
                ],
                fw_hooks=bad_dup_va_hooks,
            )

        # 2. Slot ID 128 (OOB) rejected (while 64..127 are valid in Loader v3)
        parsed_hi = parse_loader_slots(
            [{"id": 127, "name": "hi_slot", "mode": "single", "tramp_kind": "call", "orig_sym": "fw_settings_save", "hooks": ("settings_save",)}]
        )
        self.assertEqual(parsed_hi[0].id, 127)
        with self.assertRaisesRegex(ValueError, "id out of range"):
            parse_loader_slots(
                [{"id": 128, "name": "oob", "mode": "single", "tramp_kind": "call", "orig_sym": "fw_settings_save", "hooks": ("settings_save",)}]
            )

        # 3. PC-relative orig_insn (cbz x0, +0xc = 0xB4000060 at 0x40E719F4) rejected
        self.assertTrue(is_aarch64_pc_relative(0xB4000060))
        self.assertTrue(is_aarch64_pc_relative(0x9406BFAA))
        self.assertFalse(is_aarch64_pc_relative(0xF94362E0))
        self.assertFalse(is_aarch64_pc_relative(0xF9436260))
        bad_pcr_hooks = {
            "pcr": (0x40E719F4, 0x40E719F8, "b_cond_skip", 0x40E71A00, 0xB4000060),
        }
        bad_pcr_funcs = dict(FW_FUNCS)
        bad_pcr_funcs["fw_pcr_ft"] = 0x40E719F8
        bad_pcr_funcs["fw_pcr_sk"] = 0x40E71A00
        with self.assertRaisesRegex(ValueError, "PC-relative"):
            parse_loader_slots(
                [{"id": 31, "name": "bad_pcr", "mode": "single", "tramp_kind": "cond_skip",
                  "orig_sym": "fw_pcr_ft", "skip_sym": "fw_pcr_sk", "hooks": ("pcr",)}],
                fw_hooks=bad_pcr_hooks,
                fw_funcs=bad_pcr_funcs,
            )

    @unittest.skipUnless(STOCK_MAIN_BI.exists(), "unpacked stock eg2270_0120i0.bi not present")
    def test_verify_all_73_physical_sites_against_stock_main_and_reject_wrong_insn_or_target(self) -> None:
        img = Image(STOCK_MAIN_BI.read_bytes()[:-2])
        # All 73 canonical sites match stock ROM bit-for-bit
        verify_loader_slots_against_image(img, LOADER_HOOK_SLOTS)

        # Wrong branch target on a BL site -> rejected
        bad_bl = LoaderSlotSpec(
            id=62,
            name="bad_save",
            mode="single",
            orig_callee=0x40D6F95C,
            orig_sym="fw_settings_save",
            tramp_kind="call",
            tramp_sym="z52_tramp_bad_save",
            sites=(CallSiteSpec("settings_save", 0x40FE6AB8, 0x40D6F95C, "bl"),),
        )
        with self.assertRaisesRegex(ValueError, "Stock branch mismatch"):
            verify_loader_slots_against_image(img, (bad_bl,))

        # Wrong stock instruction on a b_cond_skip site -> rejected
        bad_cs = LoaderSlotSpec(
            id=30,
            name="bad_tdec",
            mode="single",
            orig_callee=0x40E765E0,
            orig_sym="fw_tdec_e_rel_fallthrough",
            tramp_kind="cond_skip",
            tramp_sym="z52_tramp_bad_tdec",
            sites=(CallSiteSpec("tdec_e_rel", 0x40E765DC, 0x40E765E0, "b_cond_skip", 0x40E765E8, 0xF94362E1),),
            skip_va=0x40E765E8,
            skip_sym="fw_tdec_e_rel_skip",
            orig_insn=0xF94362E1,
        )
        with self.assertRaisesRegex(ValueError, "Stock instruction mismatch"):
            verify_loader_slots_against_image(img, (bad_cs,))

    def test_group_subscription_resolution_invariants(self) -> None:
        # 1. Full preset resolves 161 feature HookSpecs + 4 common Slot 43 PNG service HookSpecs -> 85 logical registrations
        full_feats = resolve_features(list(PRESETS["full"]))
        phys_count = sum(len(f.hooks()) for f in full_feats)
        self.assertEqual(phys_count, 173)
        png_count = sum(len(f.png_overrides()) for f in full_feats)
        self.assertEqual(png_count, 3)
        used_slots, hook_regs = resolve_dynamic_hook_registrations(full_feats, slots=LOADER_HOOK_SLOTS)
        self.assertEqual(len(hook_regs), 93)
        self.assertIn("png_asset_get", used_slots)
        self.assertIn("og_cls", used_slots)
        self.assertIn("og_plan", used_slots)
        self.assertIn("og_plan_type_mov", used_slots)
        self.assertIn("settings_save", used_slots)
        self.assertIn("tdec_e_rel", used_slots)

        # 2. All 7 new still slots resolve cleanly when subscribed properly
        still_specs = [
            HookSpec(0x40E765DC, 0x40E765E0, "cb_p1", stage="before", kind="b_cond_skip", skip_va=0x40E765E8, orig_insn=0xF94362E0),
            HookSpec(0x40E719F0, 0x40E719F4, "cb_p5", stage="before", kind="b_cond_skip", skip_va=0x40E71A00, orig_insn=0xF9436260),
            HookSpec(0x40F66554, 0x40F57710, "cb_p2", stage="before"),
            HookSpec(0x40E7EAE0, 0x406D49C4, "cb_p3_b", stage="before"),
            HookSpec(0x40E7F104, 0x406D49C4, "cb_p3_b", stage="before"),
            HookSpec(0x40E7EAE0, 0x406D49C4, "cb_p3_a", stage="after"),
            HookSpec(0x40E7F104, 0x406D49C4, "cb_p3_a", stage="after"),
            HookSpec(0x40E70CA0, 0x406D49C8, "cb_p4_a", stage="after"),
            HookSpec(0x40E70E84, 0x406D49C8, "cb_p4_a", stage="after"),
            HookSpec(0x40F431B8, 0x41031CB8, "cb_p6a", stage="after"),
            HookSpec(0x40F436CC, 0x40F663B0, "cb_p6b", stage="before"),
            HookSpec(0x40F43774, 0x40F663B0, "cb_p6b", stage="before"),
        ]
        s_used, s_regs = resolve_hook_specs_to_slots(still_specs)
        self.assertEqual(s_used, [
            "tdec_e_rel", "frame_dtor_e", "still_reserve", "file_prep", "file_write", "fe_be_handoff", "precap_submit",
        ])
        self.assertEqual(s_regs, [
            (30, 0, "cb_p1"),
            (31, 0, "cb_p5"),
            (32, 0, "cb_p2"),
            (33, 0, "cb_p3_b"),
            (33, 1, "cb_p3_a"),
            (34, 1, "cb_p4_a"),
            (35, 1, "cb_p6a"),
            (36, 0, "cb_p6b"),
        ])

        # 3-5. Partial group, reordered same-priority, and multiplicity mismatch across shared sites rejected
        bad_groups: list[tuple[str, list[HookSpec]]] = [
            ("partial_group", [HookSpec(0x40E7EAE0, 0x406D49C4, "cb_only_g1", stage="before")]),
            ("reordered_priority", [
                HookSpec(0x40E7EAE0, 0x406D49C4, "fn_a", stage="before", priority=50),
                HookSpec(0x40E7EAE0, 0x406D49C4, "fn_b", stage="before", priority=50),
                HookSpec(0x40E7F104, 0x406D49C4, "fn_b", stage="before", priority=50),
                HookSpec(0x40E7F104, 0x406D49C4, "fn_a", stage="before", priority=50),
            ]),
            ("multiplicity_mismatch", [
                HookSpec(0x40E7EAE0, 0x406D49C4, "fn_a", stage="before", priority=50),
                HookSpec(0x40E7EAE0, 0x406D49C4, "fn_a", stage="before", priority=50),
                HookSpec(0x40E7F104, 0x406D49C4, "fn_a", stage="before", priority=50),
            ]),
        ]
        for label, bad_specs in bad_groups:
            with self.subTest(group_case=label):
                with self.assertRaisesRegex(ValueError, "inconsistent subscriptions"):
                    resolve_hook_specs_to_slots(bad_specs)

        # 6. Loader v3 single-entry allows >3 subscribers via generated patch-side sequential dispatcher!
        og_cls_sites = LOADER_SLOT_BY_NAME["og_cls"].sites
        four_subs = [
            HookSpec(site.call_va, site.orig_callee, f"fn_{k}", stage="after", priority=10 + k)
            for k in range(4)
            for site in og_cls_sites
        ]
        u4, r4 = resolve_hook_specs_to_slots(four_subs)
        self.assertEqual(
            (u4, r4),
            (["og_cls"], [(28, 1, "fn_0"), (28, 1, "fn_1"), (28, 1, "fn_2"), (28, 1, "fn_3")]),
        )
        grouped4 = group_single_entry_hook_regs(r4)
        self.assertEqual(grouped4, [(28, 1, ("fn_0", "fn_1", "fn_2", "fn_3"))])
        src4, entries4 = emit_wl_entry_source(tick_fns=(), hook_regs=r4)
        self.assertEqual(len(entries4), 1)
        self.assertEqual(entries4[0]["entry_fn"], "z52_wl_dispatch_s28_after")
        self.assertIn("static void z52_wl_dispatch_s28_after(uint64_t *regs)", src4)
        self.assertIn("api->register_hook(28u, 1u, z52_wl_dispatch_s28_after)", src4)

        # 7. after on b_tail_regs & b_cond_skip rejected by HookSpec itself
        for kind, kw in (
            ("b_tail_regs", dict(target_va=0x4103D638, orig_callee=0x4103DB28)),
            ("b_cond_skip", dict(target_va=0x40E765DC, orig_callee=0x40E765E0, skip_va=0x40E765E8, orig_insn=0xF94362E0)),
        ):
            with self.subTest(before_only_kind=kind):
                with self.assertRaisesRegex(ValueError, "only supports stage='before'"):
                    HookSpec(fn="fn_bad", stage="after", kind=kind, **kw)  # type: ignore[arg-type]


class TestLoaderReflashDetection(unittest.TestCase):
    def test_reflash_banners(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            manifest = Path(td) / "loader_manifest.json"
            h1, crc1 = compute_loader_abi_hash(b"loader-binary-v2-a")
            lid1 = 1 if crc1 == 0 else crc1
            h2, _crc2 = compute_loader_abi_hash(b"loader-binary-v2-b")

            # 1. No manifest yet -> must flash once
            needed, banner = check_loader_reflash_needed(manifest, h1)
            self.assertTrue(needed)
            self.assertIn("ACTION REQUIRED", banner)

            # 2-5. Write v2 manifest and check all banner transitions
            write_loader_manifest(manifest, loader_hash=h1, loader_id=lid1, pre_backfill_crc32=crc1)
            cases: list[tuple[str, str, dict[str, object], bool, tuple[str, ...]]] = [
                ("unchanged", h1, {"required_slots": ["jpeg_kick_0", "nraw_rate", "tdec_e_rel"]}, False,
                 ("ONLY copy SD/Z52/WL.PATCH", "NO firmware reflash needed")),
                ("hash_changed", h2, {}, True, ("REFLASH", "loader hash changed")),
                ("abi_changed", h1, {"current_abi_version": LOADER_ABI_VERSION + 1}, True, ("ABI version changed",)),
                ("missing_slot", h1, {"required_slots": ["future_slot_99"]}, True, ("missing trampoline slot",)),
            ]
            for label, h_cur, kw, exp_needed, needles in cases:
                with self.subTest(case=label):
                    needed, banner = check_loader_reflash_needed(manifest, h_cur, **kw)  # type: ignore[arg-type]
                    self.assertEqual(needed, exp_needed)
                    for needle in needles:
                        self.assertIn(needle, banner)

    def test_runtime_data_patcher_safety_and_codegen(self) -> None:
        if not STOCK_MAIN_BI.is_file():
            self.skipTest(f"Stock EG missing: {STOCK_MAIN_BI}")
        from firmware.z52_c120.symbols import FW_DATA

        img = Image(STOCK_MAIN_BI.read_bytes()[:-2])
        rec = RuntimeDataPatcher(img)
        syms = SymbolicSymMap()

        rec.put_u64(FW_DATA.VIDEO_ENTRY_PTR_VA, syms["z52_menu_video_entry"], "video entry", expected=FW_FUNCS["fw_video_entry"])
        rec.put_u16(FW_DATA.VIDEO_COUNT_VA, 49, "video count", expected=FW_DATA.STOCK_VIDEO_COUNT)
        self.assertEqual(rec.referenced_symbols(), ["z52_menu_video_entry"])
        stmts = "\n".join(rec.emit_c_apply_stmts())
        self.assertIn("z52_menu_video_entry", stmts)
        self.assertIn("dmb ishst", stmts)

        with self.assertRaisesRegex(ValueError, "outside writable .data"):
            rec.put_u32(0x40C9C89C, 0, "illegal text write")

        with self.assertRaisesRegex(ValueError, "expected mismatch"):
            rec.put_u16(FW_DATA.VIDEO_COUNT_VA, 49, "bad expected", expected=999)


@unittest.skipUnless(shutil.which("clang"), "clang is required for AArch64 compile tests")
class TestAArch64CompileAndBuild(unittest.TestCase):
    def test_missing_generated_slots_header_fails_compile(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = prepare_target_gen_dir(Path(td))
            for label, create_empty, inc_extra in (
                ("missing", False, [f"-I{td_p}"]),
                ("empty_malformed", True, [f"-I{td_p}"]),
            ):
                with self.subTest(case=label):
                    if create_empty:
                        (td_p / "z52_loader_slots_gen.h").write_text("/* empty */\n", encoding="utf-8")
                    res = subprocess.run(
                        [
                            "clang", "--target=aarch64-none-elf", "-O2", "-ffreestanding", "-fno-pic",
                            *inc_extra, *RUNTIME_INC_FLAGS, f"-I{FW_DIR}",
                            "-c", str(RUNTIME_DIR / "core" / "z52_loader.c"), "-o", str(td_p / f"{label}.o"),
                        ],
                        capture_output=True, text=True,
                    )
                    self.assertNotEqual(res.returncode, 0, f"z52_loader.c MUST fail to compile ({label})")

    def test_compile_runtime_tramps_and_log_lut_clean_and_ro(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            generate_loader_slots_header(td_p / "z52_loader_slots_gen.h")
            from features.video.log_lut.feature import VideoLogLutFeature
            from z52patch.settings_gen import collect_and_validate_settings, generate_settings_header
            from z52patch.target import Z52_C120_PROFILE
            generate_settings_header(
                collect_and_validate_settings([VideoLogLutFeature()], target=Z52_C120_PROFILE),
                td_p / "z52_settings_gen.h",
            )
            tramps_c = generate_loader_tramps_source(td_p / "z52_loader_tramps_gen.c")

            sources = [
                RUNTIME_DIR / "services" / "z52_fs.c",
                RUNTIME_DIR / "core" / "z52_loader.c",
                tramps_c,
                RUNTIME_DIR / "services" / "z52_lut_io.c",
                RUNTIME_DIR / "services" / "z52_persist.c",
                RUNTIME_DIR / "drivers" / "z52_osd.c",
                RUNTIME_DIR / "core" / "z52_gate.c",
                RUNTIME_DIR / "drivers" / "z52_disp_va.c",
                RUNTIME_DIR / "drivers" / "z52_isp_mipu.c",
                RUNTIME_DIR / "drivers" / "z52_isp_mipu_still.c",
                LOG_LUT_DIR / "z52_log_lut.c",
            ]
            assert_aarch64_pure_ro(
                self,
                sources,
                include_dirs=[td_p, *RUNTIME_INC_DIRS, FW_DIR, LOG_LUT_DIR],
                ram_slots={"gate": (0x0A165F0100, 0x640), "log_lut": (0x0A165F0E00, 1024)},
            )

    def test_build_wl_patch_end_to_end_and_pure_ro_enforcement(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = prepare_target_gen_dir(Path(td))
            generate_loader_slots_header(td_p / "z52_loader_slots_gen.h")
            # 1. Pure-RO sample passes Loader v3 build
            sample_c = td_p / "sample_patch.c"
            sample_c.write_text(
                '#include "z52_loader_api.h"\n'
                "static void sample_tick(void) {}\n"
                "static void sample_hook(uint64_t *regs) { if (regs) regs[0] ^= 1ULL; }\n"
                '__attribute__((section(".text.entry")))\n'
                "int wl_patch_init(const z52_loader_api_t *api) {\n"
                "    if (!api || api->abi_version != Z52_LOADER_ABI_VERSION) return -1;\n"
                "    if (api->struct_size < sizeof(z52_loader_api_t) || api->loader_id == 0u) return -1;\n"
                "    if (api->register_tick(sample_tick) != 0) return -2;\n"
                "    if (api->register_hook(Z52_HOOK_JPEG_KICK_0, Z52_HOOK_STAGE_BEFORE, sample_hook) != 0) return -3;\n"
                "    return 0;\n"
                "}\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "non-zero uint32"):
                build_wl_patch([sample_c], include_dirs=[td_p, *RUNTIME_INC_DIRS, FW_DIR], loader_id=0)
            with self.assertRaisesRegex(ValueError, "only Loader ABI v3"):
                build_wl_patch([sample_c], include_dirs=[td_p, *RUNTIME_INC_DIRS, FW_DIR], abi_version=2, loader_id=0x12345678)
            out_patch = td_p / "SD" / "Z52" / "WL.PATCH"
            patch_bytes, hdr, syms = build_wl_patch(
                [sample_c],
                include_dirs=[td_p, *RUNTIME_INC_DIRS, FW_DIR],
                loader_id=0x12345678,
                feature_mask=0x5,
                build_tag="test-v3",
                out_path=out_patch,
            )
            self.assertTrue(out_patch.exists())
            self.assertEqual(out_patch.read_bytes(), patch_bytes)
            self.assertEqual(hdr.magic, WL_MAGIC)
            self.assertEqual(hdr.abi_version, 3)
            self.assertEqual(hdr.loader_id, 0x12345678)
            self.assertEqual(hdr.load_va, WL_LOAD_VA)
            self.assertEqual(hdr.entry_va, WL_LOAD_VA)
            self.assertEqual(syms["wl_patch_init"], WL_LOAD_VA)
            self.assertGreater(hdr.code_size, 0)
            self.assertEqual(hdr.data_size, 0)
            self.assertEqual(hdr.bss_size, 0)
            self.assertEqual(hdr.feature_mask, 0x5)
            self.assertEqual(hdr.build_tag, "test-v3")

            # 2. Writable .data/.bss sample MUST be rejected by Loader v3 Pure-RO check
            dirty_c = td_p / "dirty_patch.c"
            dirty_c.write_text(
                '#include "z52_loader_api.h"\n'
                "static volatile uint32_t g_bad_data = 0x13572468u;\n"
                '__attribute__((section(".text.entry")))\n'
                "int wl_patch_init(const z52_loader_api_t *api) { (void)api; g_bad_data++; return 0; }\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "Pure-RO violation"):
                build_wl_patch([dirty_c], include_dirs=[td_p, *RUNTIME_INC_DIRS, FW_DIR], loader_id=0x12345678)


def _make_valid_v3_manifest_dict(profile: str = DEFAULT_PROFILE) -> dict[str, object]:
    """Synthesize a clean, valid v3 structured loader_manifest.json dict for host pairing tests."""
    prof_slots = slots_for_profile(profile)
    caps = loader_capabilities_for_profile(profile)
    pre_sha, pre_crc = compute_loader_abi_hash(
        b"synthetic-loader-v3", hook_slots=prof_slots, profile=profile, capabilities=caps
    )
    loader_id = 1 if pre_crc == 0 else pre_crc
    syms: dict[str, str] = {}
    va = CAVE_CODE_START
    for sname in REQUIRED_LOADER_SYMBOLS:
        syms[sname] = hex(va)
        va += 0x40
    for slot in prof_slots:
        syms[slot.tramp_sym] = hex(va)
        va += 0x40
    return {
        "schema_version": LOADER_MANIFEST_SCHEMA_VERSION,
        "target": LOADER_TARGET,
        "profile": profile,
        "capabilities": f"{caps:#010x}",
        "abi_version": LOADER_ABI_VERSION,
        "api_size": LOADER_API_STRUCT_SIZE,
        "loader_id": f"{loader_id:#010x}",
        "loader_hash": pre_sha,
        "pre_backfill_sha256": pre_sha,
        "pre_backfill_crc32": f"{pre_crc:#010x}",
        "post_backfill_main_sha256": None,
        "slot_count": len(prof_slots),
        "max_slots": LOADER_MAX_SLOTS,
        "physical_site_count": sum(len(s.sites) for s in prof_slots),
        "slot_valid_mask": format_mask128(compute_slot_valid_mask(prof_slots)),
        "before_only_mask": format_mask128(compute_before_only_mask(prof_slots)),
        "load_va": f"{WL_LOAD_VA:#010x}",
        "code_max": f"{WL_CODE_MAX:#x}",
        "data_va": f"{WL_DATA_VA:#012x}",
        "data_max": f"{WL_DATA_MAX:#x}",
        "state_ram_va": f"{STATE_RAM_VA:#012x}",
        "loader_ram_va": f"{LOADER_RAM_VA:#012x}",
        "slots": [s.to_manifest_dict() for s in prof_slots],
        "symbols": syms,
    }


class TestH1AndV3ManifestPairingAndAtomicPublish(unittest.TestCase):
    """H1 + Loader v3: Strict pre-build structured manifest pairing checks, v2/v4 rejection, profile isolation, and atomic publish."""

    def _write_doc(self, td: str, doc: dict[str, object], name: str = "loader_manifest.json") -> Path:
        p = Path(td) / name
        p.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        return p

    def _assert_mutated_rejected(self, td: str, mutator: object, pattern: str) -> None:
        doc = _make_valid_v3_manifest_dict()
        mutator(doc)  # type: ignore[operator]
        p = self._write_doc(td, doc)
        with self.assertRaisesRegex(ValueError, pattern):
            verify_loader_manifest(p)

    def test_valid_v3_structured_manifest_and_non_v3_rejection(self) -> None:
        import tools.z52_ctl as z52_ctl

        with tempfile.TemporaryDirectory() as td:
            p_v3 = self._write_doc(td, _make_valid_v3_manifest_dict("release"), "v3.json")
            res = verify_loader_manifest(
                p_v3,
                expected_profile="release",
                required_slots=["jpeg_kick_0", "og_cls", "tdec_e_rel", "settings_save"],
            )
            rel_valid_mask = compute_slot_valid_mask(slots_for_profile("release"))
            self.assertEqual(
                (res.schema_version, res.abi_version, res.profile, res.api_size, res.slot_count, res.slot_valid_mask, res.baseline_source),
                (3, 3, "release", LOADER_API_STRUCT_SIZE, 62, rel_valid_mask, "manifest_only"),
            )
            ctl_meta = z52_ctl._read_loader_manifest_meta(p_v3)
            self.assertIsNotNone(ctl_meta)
            assert ctl_meta is not None
            self.assertEqual((ctl_meta[1], ctl_meta[2]), (3, res.loader_id))

            # Release rejects debug manifest
            p_dbg = self._write_doc(td, _make_valid_v3_manifest_dict("debug"), "v3_dbg.json")
            with self.assertRaisesRegex(ValueError, "Release build refuses non-release"):
                verify_loader_manifest(p_dbg, expected_profile="release")

            # Non-v3 (abi_version=2 or 4) manifest MUST be cleanly rejected by both wl_patch and z52_ctl
            for bad_abi in (2, 4):
                bad_doc = _make_valid_v3_manifest_dict()
                bad_doc["abi_version"] = bad_abi
                p_bad = self._write_doc(td, bad_doc, f"v{bad_abi}.json")
                with self.assertRaisesRegex(ValueError, "ABI version mismatch"):
                    verify_loader_manifest(p_bad)
                with self.assertRaisesRegex(ValueError, "only Loader v3 is supported"):
                    z52_ctl._read_loader_manifest_meta(p_bad)

    def test_reject_tampered_invalid_and_oob_manifests(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaisesRegex(ValueError, "not found"):
                verify_loader_manifest(Path(td) / "does_not_exist.json")

            def _mut_call_va(d: dict) -> None:
                d["slots"][0]["sites"][0]["call_va"] = "0x40000000"

            def _mut_cond_insn(d: dict) -> None:
                next(s for s in d["slots"] if s["name"] == "tdec_e_rel")["orig_insn"] = "0xf94362e1"

            def _mut_trunc(d: dict) -> None:
                d["slots"] = d["slots"][:31]
                d["slot_count"] = 31

            def _mut_dup(d: dict) -> None:
                d["slots"][-1] = d["slots"][0]

            def _mut_unk(d: dict) -> None:
                d["slots"][-1]["name"] = "totally_unknown_slot"

            cases: list[tuple[str, object, str]] = [
                ("call_va", _mut_call_va, "call_va mismatch"),
                ("slot_valid_mask", lambda d: d.__setitem__("slot_valid_mask", format_mask128(LOADER_VALID_SLOT_MASK | (1 << 10))), "slot_valid_mask mismatch"),
                ("api_size", lambda d: d.__setitem__("api_size", 144), "api_size mismatch"),
                ("bad_profile", lambda d: d.__setitem__("profile", "staging"), "invalid 'profile'"),
                ("bad_caps", lambda d: d.__setitem__("capabilities", "0x00000007"), "capabilities mismatch"),
                ("cond_skip_orig_insn", _mut_cond_insn, "orig_insn mismatch"),
                ("flat_v1_slots", lambda d: d.__setitem__("slots", [s["name"] for s in d["slots"]]), "flat string list rejected"),
                ("trunc_31_slots", _mut_trunc, "slot_count mismatch"),
                ("dup_slot", _mut_dup, "duplicate hook slot"),
                ("unknown_slot", _mut_unk, "unknown hook slot"),
                ("missing_core_sym", lambda d: d["symbols"].pop("z52_fs_read_file_gen"), "missing required exported symbol.*z52_fs_read_file_gen"),
                ("missing_sd_mount_sym", lambda d: d["symbols"].pop("z52_loader_sd_mount_trampoline"), "missing required exported symbol.*z52_loader_sd_mount_trampoline"),
                ("missing_tramp_sym", lambda d: d["symbols"].pop("z52_tramp_tdec_e_rel"), "missing required exported symbol.*z52_tramp_tdec_e_rel"),
                ("zero_sym", lambda d: d["symbols"].__setitem__("z52_is_armed", "0x0"), "invalid/unaligned"),
                ("tampered_fw_sym", lambda d: d["symbols"].__setitem__("fw_save_settings", hex(FW_FUNCS["fw_save_settings"] + 4)), "tampered"),
                *((f"loader_id={v!r}", lambda d, v=v: d.__setitem__("loader_id", v), ".") for v in ("0x0", "0x00000000", 0, None, True, "not-a-hex", 0x1_0000_0000)),
                *((f"abi={v!r}", lambda d, v=v: d.__setitem__("abi_version", v), "ABI|abi_version") for v in (0, 1, 2, 4, True, "3")),
                *((f"target={v!r}", lambda d, v=v: d.__setitem__("target", v), "target mismatch") for v in ("z63", "z52_c110", "", 123)),
                *((f"oob_sym={va:#x}", lambda d, va=va: d["symbols"].__setitem__("z52_is_armed", hex(va)), "outside resident loader cave") for va in (CAVE_CODE_START - 4, WL_LOAD_VA, 0x0A165F0000, 0xDEADBEE0)),
                *(
                    (f"{k}={v}", lambda d, k=k, v=v: d.__setitem__(k, v), f"{k} out of bounds")
                    for k, v in (
                        ("load_va", hex(WL_LOAD_VA + 0x1000)),
                        ("code_max", "0x0"),
                        ("code_max", hex(WL_CODE_MAX + 4)),
                        ("data_va", hex(WL_DATA_VA + 0x1000)),
                        ("data_max", "0x0"),
                        ("data_max", hex(WL_DATA_MAX + 4)),
                        ("state_ram_va", hex(STATE_RAM_VA + 0x1000)),
                    )
                ),
            ]
            for label, mutator, pattern in cases:
                with self.subTest(case=label):
                    self._assert_mutated_rejected(td, mutator, pattern)

            # Reordered slots must fail BOTH verify_loader_manifest AND check_loader_reflash_needed
            doc_reord = _make_valid_v3_manifest_dict()
            slots = list(doc_reord["slots"])  # type: ignore[arg-type]
            slots[0], slots[1] = slots[1], slots[0]
            doc_reord["slots"] = slots
            p_reord = self._write_doc(td, doc_reord, "reord.json")
            with self.assertRaisesRegex(ValueError, "order mismatch at index #0"):
                verify_loader_manifest(p_reord)
            needed, banner = check_loader_reflash_needed(p_reord, str(doc_reord["pre_backfill_sha256"]))
            self.assertTrue(needed)
            self.assertIn("order mismatch", banner)

            # Tight code_max manifest rejects zero loader_id and oversized WL.PATCH
            doc_tight = _make_valid_v3_manifest_dict()
            doc_tight["code_max"] = "0x100"
            m_tight = verify_loader_manifest(self._write_doc(td, doc_tight, "tight.json"))
            with self.assertRaisesRegex(ValueError, "non-zero"):
                verify_wl_patch_against_manifest(pack_wl_patch(_RET * 4, entry_va=WL_LOAD_VA, loader_id=0), m_tight)
            with self.assertRaisesRegex(ValueError, "exceeds"):
                verify_wl_patch_against_manifest(
                    pack_wl_patch(_RET * 64, entry_va=WL_LOAD_VA, loader_id=m_tight.loader_id), m_tight
                )

    @unittest.skipUnless(
        STOCK_MAIN_BI.is_file() and shutil.which("clang"),
        "stock MAIN and clang required for CLI end-to-end Loader v3 tests",
    )
    def test_cli_v3_loader_build_deterministic_pairing_and_atomic_preservation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            loader_out = get_cached_loader_dir("release", td_p / "loader")
            built_manifest = loader_out / "loader_manifest.json"
            built_doc = json.loads(built_manifest.read_text(encoding="utf-8"))
            self.assertEqual(built_doc["schema_version"], 3)
            self.assertEqual(built_doc["abi_version"], 3)
            self.assertEqual(built_doc["profile"], "release")
            self.assertEqual(int(built_doc["capabilities"], 16), loader_capabilities_for_profile("release"))
            self.assertEqual(built_doc["api_size"], LOADER_API_STRUCT_SIZE)
            self.assertEqual(built_doc["target"], LOADER_TARGET)
            self.assertEqual(built_doc["slot_count"], 62)
            self.assertEqual(built_doc["max_slots"], 128)
            self.assertEqual(built_doc["physical_site_count"], 109)
            self.assertEqual(int(built_doc["slot_valid_mask"], 16), compute_slot_valid_mask(slots_for_profile("release")))
            self.assertEqual(int(built_doc["loader_id"], 16), RELEASE_LOADER_ID)
            self.assertIn("z52_loader_sd_mount_trampoline", built_doc["symbols"])
            for sym in built_doc["symbols"]:
                self.assertFalse(
                    sym.startswith(("z52_still_", "z52_hud_", "z52_ui_", "z52_raw_precap_", "z52_menu_", "z52_lv_pipe_")),
                    f"Leaked symbol in loader: {sym}",
                )
            self.assertEqual(
                built_doc["post_backfill_main_sha256"],
                hashlib.sha256((loader_out / "eg2270_loader.bi").read_bytes()).hexdigest(),
            )
            # Re-running check_loader_reflash_needed with same hash reports no reflash needed
            needed, banner = check_loader_reflash_needed(built_manifest, built_doc["pre_backfill_sha256"])
            self.assertFalse(needed, banner)

            # Companion tamper check: corrupting a trampoline symbol fails companion verification
            tampered_dir = td_p / "loader_tampered"
            tampered_dir.mkdir()
            shutil.copy2(loader_out / "eg2270_loader.bi", tampered_dir / "eg2270_loader.bi")
            tampered_doc = json.loads(built_manifest.read_text(encoding="utf-8"))
            tampered_doc["symbols"]["z52_tramp_tdec_e_rel"] = hex(
                int(tampered_doc["symbols"]["z52_tramp_tdec_e_rel"], 16) + 4
            )
            tampered_manifest = tampered_dir / "loader_manifest.json"
            tampered_manifest.write_text(json.dumps(tampered_doc, indent=2), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Companion loader MAIN slot 'tdec_e_rel'"):
                verify_loader_manifest(tampered_manifest)

            # Clean --build-patch build produces valid Pure-RO v3 WL.PATCH with single-entry dispatchers
            sd_a = td_p / "sd_a"
            res_p = subprocess.run(
                [
                    sys.executable, "-B", str(ROOT / "patch.py"),
                    "--build-patch", "--preset", "full",
                    "--loader-manifest", str(built_manifest),
                    "--out-dir", str(sd_a),
                ],
                capture_output=True, text=True,
            )
            self.assertEqual(res_p.returncode, 0, res_p.stderr + res_p.stdout)

            patch_a = (sd_a / "Z52" / "WL.PATCH").read_bytes()
            pm_a = json.loads((sd_a / "patch_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(pm_a["profile"], "release")
            self.assertEqual(pm_a["header"]["abi_version"], 3)
            self.assertEqual(pm_a["header"]["loader_id"], built_doc["loader_id"])
            self.assertEqual(pm_a["header"]["data_size"], 0)
            self.assertEqual(pm_a["header"]["bss_size"], 0)
            self.assertEqual(len(pm_a["hooks"]), 93)
            self.assertEqual(len(pm_a["single_entry_hooks"]), 86)
            self.assertTrue(pm_a["pairing"]["verified_against_loader_main"])
            entry = (sd_a / "gen" / "z52_wl_entry.c").read_text(encoding="utf-8")
            # Multi-subscriber slots (17 before/after, 37 before, 53 before) use generated single-entry dispatchers;
            # Slot 43 collapses all PNG consumers into one common z52_png_service before/after pair.
            self.assertIn("static void z52_wl_dispatch_s17_after(uint64_t *regs)", entry)
            self.assertIn("api->register_hook(17u, 1u, z52_wl_dispatch_s17_after)", entry)
            self.assertNotIn("z52_wl_dispatch_s43_after", entry)
            self.assertIn("api->register_hook(43u, 0u, z52_png_service_before)", entry)
            self.assertIn("api->register_hook(43u, 1u, z52_png_service_after)", entry)
            self.assertIn("z52_menu_photo_entry", entry)
            self.assertNotIn("z52_menu_refresh_all_texts(", entry)
            self.assertNotIn("fw_text_store(", entry)
            init = entry.index("    z52_nraw_opengate_init();")
            self.assertLess(entry.rindex("api->register_hook("), init)
            self.assertLess(init, entry.index("/* Verified runtime .data hooks"))
            from tools.research.release_key_control import build_control
            control_dir = td_p / "key_control"
            reference = sd_a / "Z52" / "WL.PATCH"
            build_control(built_manifest, reference, control_dir)
            control = (control_dir / "Z52" / "WL.PATCH").read_bytes()
            self.assertEqual(len(control), reference.stat().st_size)
            verified = verify_wl_patch_against_manifest(control, verify_loader_manifest(built_manifest))
            self.assertEqual(verified.feature_mask, 0)
            self.assertEqual(verified.entry_va, verified.load_va)
            self.assertEqual(unpack_wl_patch(control)[1][:8], bytes.fromhex("00008052 c0035fd6"))
            with self.assertRaises(ValueError):
                build_control(built_manifest, reference, sd_a)
            if _HAS_UNICORN:
                # A valid TIFF header alone does not guarantee that G1 can
                # still read the strip through the deployed P3/P4 callbacks.
                r4 = subprocess.run(
                    [sys.executable, "-B", str(ROOT / "tools/research/r4_nef_desc.py"),
                     "--patch-manifest", str(sd_a / "patch_manifest.json")],
                    capture_output=True, text=True,
                )
                self.assertEqual(r4.returncode, 0, r4.stderr + r4.stdout)
                self.assertEqual(r4.stdout.count("frees before write=0"), 2)
            rp_ram = pm_a["ram_slots"]["raw_precapture"]
            self.assertLessEqual(rp_ram["offset"] + rp_ram["size"], 0xD000)

            # Failed rebuilds MUST preserve pre-existing valid WL.PATCH & patch_manifest.json byte-for-byte
            orig_patch = patch_a
            orig_pm = (sd_a / "patch_manifest.json").read_bytes()
            bad_manifest = td_p / "bad_manifest.json"
            bad_doc = json.loads(built_manifest.read_text(encoding="utf-8"))
            bad_doc["loader_id"] = "0x0"
            bad_manifest.write_text(json.dumps(bad_doc, indent=2), encoding="utf-8")

            tight_manifest = td_p / "tight_manifest.json"
            tight_doc = json.loads(built_manifest.read_text(encoding="utf-8"))
            tight_doc["code_max"] = "0x100"
            tight_manifest.write_text(json.dumps(tight_doc, indent=2), encoding="utf-8")

            for bad_cmd in (
                [sys.executable, "-B", str(ROOT / "patch.py"), "--build-patch", "--preset", "full", "--out-dir", str(sd_a)],
                [sys.executable, "-B", str(ROOT / "patch.py"), "--build-patch", "--preset", "full", "--loader-manifest", str(bad_manifest), "--out-dir", str(sd_a)],
                [sys.executable, "-B", str(ROOT / "patch.py"), "--build-patch", "--preset", "full", "--loader-manifest", str(tampered_manifest), "--out-dir", str(sd_a)],
                [sys.executable, "-B", str(ROOT / "patch.py"), "--build-patch", "--preset", "full", "--loader-manifest", str(tight_manifest), "--out-dir", str(sd_a)],
            ):
                r = subprocess.run(bad_cmd, capture_output=True, text=True)
                self.assertNotEqual(r.returncode, 0)
                self.assertEqual((sd_a / "Z52" / "WL.PATCH").read_bytes(), orig_patch)
                self.assertEqual((sd_a / "patch_manifest.json").read_bytes(), orig_pm)

            fresh_out = td_p / "never_created"
            r_fresh = subprocess.run(
                [sys.executable, "-B", str(ROOT / "patch.py"), "--build-patch", "--preset", "full",
                 "--loader-manifest", str(bad_manifest), "--out-dir", str(fresh_out)],
                capture_output=True, text=True,
            )
            self.assertNotEqual(r_fresh.returncode, 0)
            self.assertFalse(fresh_out.exists())


@unittest.skipUnless(_HAS_UNICORN and shutil.which("clang"), "Unicorn 2.1.4 and clang required for AArch64 emulation tests")
class TestLoaderV3UnicornExecution(unittest.TestCase):
    """Real AArch64 Unicorn execution tests for b_cond_skip (dynamic & static) and Loader v3 single-entry runtime."""

    STACK_BASE = 0x0A16700000
    STACK_TOP = 0x0A16708000

    def _make_uc(self, blob: bytes, extra_maps: list[tuple[int, int]]) -> object:
        mu = unicorn.Uc(unicorn.UC_ARCH_ARM64, unicorn.UC_MODE_ARM)
        # Enable FP/SIMD (CPACR_EL1.FPEN = 0b11) so q0..q8 instructions execute in EL1
        mu.reg_write(uc_arm64.UC_ARM64_REG_CPACR_EL1, 3 << 20)
        mu.mem_map(CAVE_CODE_START, WL_LOAD_VA - CAVE_CODE_START)
        mu.mem_write(CAVE_CODE_START, blob)
        mu.mem_map(self.STACK_BASE, 0x10000)
        for base, size in extra_maps:
            mu.mem_map(base, size)
        return mu

    def _run_until(self, mu: object, start_va: int, targets: tuple[int, int]) -> int:
        end_pc = [0]

        def stop_hook(uc_inst: object, address: int, size: int, user_data: object) -> None:
            if address in targets:
                end_pc[0] = address
                uc_inst.emu_stop()

        h = mu.hook_add(unicorn.UC_HOOK_CODE, stop_hook, begin=0x40E70000, end=0x40E80000)
        try:
            mu.emu_start(start_va, 0x40E80000, count=2000)
        finally:
            mu.hook_del(h)
        return end_pc[0]

    def _build_loader_test_blob(self, td_p: Path, extra_c: str, *, loader_id: int = 0xCAFE1234) -> tuple[bytes, dict[str, int]]:
        prepare_target_gen_dir(td_p)
        generate_loader_slots_header(td_p / "z52_loader_slots_gen.h")
        tramps_c = generate_loader_tramps_source(td_p / "z52_loader_tramps_gen.c")
        stubs_c = td_p / "stubs.c"
        stubs_c.write_text(
            '#include "z52_loader.h"\n#include "z52_fs.h"\n#include "z52_persist.h"\n#include "z52_osd.h"\n'
            "int z52_fs_is_mounted(void) { return 1; }\n"
            "int32_t z52_fs_mkdir(const char *p, char d) { (void)p;(void)d; return 0; }\n"
            "int32_t z52_fs_write_file(const char *p, const void *s, uint32_t l, char d) { (void)p;(void)s;(void)l;(void)d; return 0; }\n"
            "int32_t z52_fs_write_file_gen(char d, uint32_t g, const char *p, const void *s, uint32_t l) { (void)d;(void)g;(void)p;(void)s;(void)l; return 0; }\n"
            "void z52_fs_dcache_clean(const void *b, uint32_t l) { (void)b;(void)l; }\n"
            "void z52_fs_dcache_inv(void *b, uint32_t l) { (void)b;(void)l; }\n"
            "uint32_t z52_persist_get_field(uint32_t s, uint32_t m, uint32_t d) { (void)s;(void)m; return d; }\n"
            "void z52_persist_set_field(uint32_t s, uint32_t m, uint32_t v) { (void)s;(void)m;(void)v; }\n"
            "int z52_osd_acquire(z52_osd_surface_t *o, uint32_t w, uint32_t h) { (void)o;(void)w;(void)h; return 0; }\n"
            "void z52_osd_fill_box(const z52_osd_surface_t *s, uint32_t x, uint32_t y, uint32_t w, uint32_t h, z52_yuva_t f, z52_yuva_t b) { (void)s;(void)x;(void)y;(void)w;(void)h;(void)f;(void)b; }\n"
            "void z52_osd_clear_rect(const z52_osd_surface_t *s, uint32_t x, uint32_t y, uint32_t w, uint32_t h) { (void)s;(void)x;(void)y;(void)w;(void)h; }\n"
            "void z52_osd_draw_text_2x(const z52_osd_surface_t *s, uint32_t x, uint32_t y, const char *t, z52_yuva_t c) { (void)s;(void)x;(void)y;(void)t;(void)c; }\n"
            + extra_c,
            encoding="utf-8",
        )
        blob, syms, _ = compile_and_link(
            [RUNTIME_DIR / "core" / "z52_loader.c", tramps_c, stubs_c],
            CAVE_CODE_START,
            WL_LOAD_VA,
            external_symbols=FW_FUNCS,
            include_dirs=[td_p, *RUNTIME_INC_DIRS, FW_DIR],
            extra_flags=[f"-DZ52_LOADER_ID_VALUE={loader_id:#010x}u"],
        )
        return blob, syms

    def test_unicorn_dynamic_b_cond_skip_p1_p5_all_paths_and_reg_nzcv_preservation(self) -> None:
        test_ram, fake_r, expected_e = 0x0A16600000, 0x0A16601000, 0xDEADBEEF12345678
        extra_c = f"""
        uint32_t z52_fs_mount_gen(char d) {{ return (d == 'Q') ? 1u : 0u; }}
        int z52_fs_exists(const char *p) {{ (void)p; return 0; }}
        int z52_fs_exists_on_drive(char d, const char *p) {{ (void)d;(void)p; return 0; }}
        int32_t z52_fs_read_file(const char *p, void *d, uint32_t m, uint32_t *o, char *dr) {{
            (void)p;(void)d;(void)m;(void)o;(void)dr; return -1;
        }}
        int32_t z52_fs_read_file_gen(char d, uint32_t g, const char *p, void *dst, uint32_t m, uint32_t *o) {{
            (void)d;(void)g;(void)p;(void)dst;(void)m;(void)o; return -1;
        }}
        void test_cb1_p1(uint64_t *regs) {{
            volatile uint64_t *t = (volatile uint64_t *)(uintptr_t){test_ram:#x}ULL;
            t[1]++; t[3] = regs[23]; t[4] = regs[29]; t[5] = (t[5] << 4) | 1ULL;
        }}
        void test_cb2_p1(uint64_t *regs) {{
            volatile uint64_t *t = (volatile uint64_t *)(uintptr_t){test_ram:#x}ULL;
            t[2]++; t[5] = (t[5] << 4) | 2ULL;
            if (t[0] != 0ULL) regs[Z52_COND_SKIP_REG_IDX] = 1ULL;
        }}
        /* Loader v3 single-entry multi-subscriber dispatcher */
        void test_p1_dispatch_2subs(uint64_t *regs) {{
            test_cb1_p1(regs);
            test_cb2_p1(regs);
        }}
        void test_cb_p5(uint64_t *regs) {{
            volatile uint64_t *t = (volatile uint64_t *)(uintptr_t){test_ram:#x}ULL;
            t[1]++; t[3] = regs[19]; t[4] = regs[29];
            if (t[0] != 0ULL) regs[Z52_COND_SKIP_REG_IDX] = 1ULL;
        }}
        """
        with tempfile.TemporaryDirectory() as td:
            blob, syms = self._build_loader_test_blob(Path(td), extra_c)

        mu = self._make_uc(blob, [(0x40E70000, 0x10000), (LOADER_RAM_VA, 0x10000)])
        mu.mem_write(fake_r + 0x6C0, struct.pack("<Q", expected_e))
        gpr_ids = [getattr(uc_arm64, f"UC_ARM64_REG_X{i}") for i in range(31)]
        q_ids = [getattr(uc_arm64, f"UC_ARM64_REG_Q{i}") for i in range(9)]
        init_x0 = 0x1000_0000_0000_0000
        init_nzcv = 0xB0000000  # N=1, Z=0, C=1, V=1

        def run_case(
            tramp_va: int, ft_va: int, skip_va: int, base_reg_idx: int,
            loaded: int, entry_cb: int, want_skip: int,
        ) -> tuple[int, int]:
            mu.mem_write(LOADER_RAM_VA, bytes(0x1000))
            mu.mem_write(test_ram, struct.pack("<Q", want_skip) + bytes(0xF8))
            mu.mem_write(LOADER_RAM_VA, struct.pack("<III", 0x5A353244, 3, loaded))
            slot_id = 30 if base_reg_idx == 23 else 31
            # Single-entry hooks[slot_id][0] at offset 0x0C0 + slot_id * 16
            mu.mem_write(LOADER_RAM_VA + 0x0C0 + slot_id * 16, struct.pack("<Q", entry_cb))

            init_gprs = {
                i: (fake_r if i == base_reg_idx else init_x0 + i * 0x1111_2222_3333)
                for i in range(31)
            }
            for i, val in init_gprs.items():
                mu.reg_write(gpr_ids[i], val)
            init_qs = {i: (0xA0 + i) | ((0xB0 + i) << 64) for i in range(9)}
            for i, qval in init_qs.items():
                mu.reg_write(q_ids[i], qval)
            mu.reg_write(uc_arm64.UC_ARM64_REG_SP, self.STACK_TOP)
            mu.reg_write(uc_arm64.UC_ARM64_REG_NZCV, init_nzcv)

            pc = self._run_until(mu, tramp_va, (ft_va, skip_va))
            self.assertEqual(mu.reg_read(uc_arm64.UC_ARM64_REG_SP), self.STACK_TOP)
            self.assertEqual(mu.reg_read(uc_arm64.UC_ARM64_REG_NZCV) & 0xF0000000, init_nzcv)
            for i in range(1, 31):
                self.assertEqual(mu.reg_read(gpr_ids[i]), init_gprs[i], f"x{i} clobbered!")
            for i in range(9):
                self.assertEqual(mu.reg_read(q_ids[i]), init_qs[i], f"q{i} clobbered!")
            return pc, mu.reg_read(uc_arm64.UC_ARM64_REG_X0)

        p1, p5 = syms["z52_tramp_tdec_e_rel"], syms["z52_tramp_frame_dtor_e"]
        p1_disp = syms["test_p1_dispatch_2subs"]
        cases = [
            ("p1_loaded0", p1, 0x40E765E0, 0x40E765E8, 23, 0, syms["test_cb1_p1"], 1, 0x40E765E0, expected_e, (0, 0)),
            ("p1_no_subs", p1, 0x40E765E0, 0x40E765E8, 23, 1, 0, 1, 0x40E765E0, expected_e, None),
            ("p1_2subs_ft", p1, 0x40E765E0, 0x40E765E8, 23, 1, p1_disp, 0, 0x40E765E0, expected_e, (1, 1)),
            ("p1_2subs_skip", p1, 0x40E765E0, 0x40E765E8, 23, 1, p1_disp, 1, 0x40E765E8, init_x0, (1, 1)),
            ("p5_ft", p5, 0x40E719F4, 0x40E71A00, 19, 1, syms["test_cb_p5"], 0, 0x40E719F4, expected_e, None),
            ("p5_skip", p5, 0x40E719F4, 0x40E71A00, 19, 1, syms["test_cb_p5"], 1, 0x40E71A00, init_x0, None),
        ]
        for label, tramp, ft, sk, breg, loaded, entry_cb, want_skip, exp_pc, exp_x0, exp_hits in cases:
            with self.subTest(case=label):
                pc, x0 = run_case(tramp, ft, sk, breg, loaded, entry_cb, want_skip)
                self.assertEqual((pc, x0), (exp_pc, exp_x0))
                if exp_hits is not None:
                    _, h1, h2, seen_r, seen_nzcv, order = struct.unpack("<6Q", mu.mem_read(test_ram, 48))
                    self.assertEqual((h1, h2), exp_hits)
                    if exp_hits == (1, 1):
                        self.assertEqual((seen_r, seen_nzcv & 0xF0000000, order), (fake_r, init_nzcv, 0x12))

    def test_unicorn_static_b_cond_skip_both_paths_and_reg_nzcv_preservation(self) -> None:
        test_ram, fake_r, expected_e = 0x0A16600000, 0x0A16601000, 0xCAFEBABE87654321
        specs = [
            HookSpec(0x40E765DC, 0x40E765E0, "static_cb", stage="before", kind="b_cond_skip",
                     skip_va=0x40E765E8, orig_insn=0xF94362E0),
        ]
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            hooks_c, cb_c = td_p / "z52_hooks.c", td_p / "cb.c"
            rec = generate_hooks_source(specs, hooks_c)[0]
            cb_c.write_text(
                f"#include <stdint.h>\nvoid static_cb(uint64_t *regs) {{\n"
                f"    volatile uint64_t *t = (volatile uint64_t *)(uintptr_t){test_ram:#x}ULL;\n"
                f"    t[1] = regs[23]; if (t[0] != 0ULL) regs[30] = 1ULL;\n}}\n",
                encoding="utf-8",
            )
            blob, syms, _ = compile_and_link(
                [hooks_c, cb_c], CAVE_CODE_START, WL_LOAD_VA,
                external_symbols={rec["orig_sym"]: rec["orig_callee"], rec["skip_sym"]: rec["skip_va"]},
            )

        mu = self._make_uc(blob, [(0x40E70000, 0x10000), (test_ram, 0x10000)])
        mu.mem_write(fake_r + 0x6C0, struct.pack("<Q", expected_e))
        for want_skip, exp_pc, exp_x0 in ((0, 0x40E765E0, expected_e), (1, 0x40E765E8, 0x123456789ABCDEF0)):
            with self.subTest(want_skip=want_skip):
                mu.mem_write(test_ram, struct.pack("<QQ", want_skip, 0))
                mu.reg_write(uc_arm64.UC_ARM64_REG_SP, self.STACK_TOP)
                mu.reg_write(uc_arm64.UC_ARM64_REG_X0, 0x123456789ABCDEF0)
                mu.reg_write(uc_arm64.UC_ARM64_REG_X23, fake_r)
                mu.reg_write(uc_arm64.UC_ARM64_REG_NZCV, 0x50000000)
                pc = self._run_until(mu, syms[rec["trampoline_sym"]], (0x40E765E0, 0x40E765E8))
                self.assertEqual((pc, mu.reg_read(uc_arm64.UC_ARM64_REG_X0)), (exp_pc, exp_x0))
                self.assertEqual(mu.reg_read(uc_arm64.UC_ARM64_REG_X23), fake_r)
                self.assertEqual(mu.reg_read(uc_arm64.UC_ARM64_REG_NZCV) & 0xF0000000, 0x50000000)
                self.assertEqual(mu.reg_read(uc_arm64.UC_ARM64_REG_SP), self.STACK_TOP)
                self.assertEqual(struct.unpack("<Q", mu.mem_read(test_ram + 8, 8))[0], fake_r)

    def test_unicorn_register_hook_sparse_holes_before_only_and_init_rollback(self) -> None:
        mock_sz_va, mock_buf_va, loader_id = 0x0A16601000, 0x0A16602000, 0xCAFE1234
        mock_exists_va, mock_rrc_va = mock_sz_va + 4, mock_sz_va + 8
        extra_c = f"""
        uint32_t z52_fs_mount_gen(char d) {{ return (d == 'Q') ? 1u : 0u; }}
        int z52_fs_exists(const char *p) {{
            if (*(volatile uint32_t *)(uintptr_t){mock_exists_va:#x}ULL == 0u) return 0;
            return p[4]=='W' && p[5]=='L' && p[6]=='.' && p[7]=='P';
        }}
        int z52_fs_exists_on_drive(char d, const char *p) {{
            if (d != 'Q') return 0;
            return z52_fs_exists(p);
        }}
        int32_t z52_fs_read_file(const char *p, void *dst, uint32_t max_len, uint32_t *out_len, char *out_drive) {{
            (void)p;
            int32_t forced_rc = *(volatile int32_t *)(uintptr_t){mock_rrc_va:#x}ULL;
            if (forced_rc != 0) {{
                if (out_drive) *out_drive = 'Q';
                return forced_rc;
            }}
            uint32_t n = *(volatile uint32_t *)(uintptr_t){mock_sz_va:#x}ULL;
            if (n > max_len) return -3;
            const uint8_t *src = (const uint8_t *)(uintptr_t){mock_buf_va:#x}ULL;
            uint8_t *d = (uint8_t *)dst;
            for (uint32_t i = 0; i < n; i++) d[i] = src[i];
            if (out_len) *out_len = n;
            if (out_drive) *out_drive = 'Q';
            return 0;
        }}
        int32_t z52_fs_read_file_gen(char d, uint32_t g, const char *p, void *dst, uint32_t max_len, uint32_t *out_len) {{
            if (d != 'Q' || g != 1u) return -8;
            return z52_fs_read_file(p, dst, max_len, out_len, NULL);
        }}
        void dummy_cb(uint64_t *r) {{ (void)r; }}
        """
        with tempfile.TemporaryDirectory() as td:
            blob, syms = self._build_loader_test_blob(Path(td), extra_c, loader_id=loader_id)

        rw_base = WL_LOAD_VA + 0x09D5A00000
        mu = self._make_uc(
            blob,
            [(WL_LOAD_VA, 0x10000), (rw_base, 0x10000), (WL_DATA_VA, 0x10000), (STATE_RAM_VA, 0x10000), (0x0A16600000, 0x10000)],
        )

        def mirror_rw(uc_inst: object, access: int, addr: int, size: int, val: int, ud: object) -> None:
            uc_inst.mem_write(addr - 0x09D5A00000, (val & ((1 << (size * 8)) - 1)).to_bytes(size, "little"))

        mu.hook_add(unicorn.UC_HOOK_MEM_WRITE, mirror_rw, begin=rw_base, end=rw_base + 0x10000)
        sentinel_lr = WL_LOAD_VA - 0x10

        def call_fn(fn_va: int, *args: int) -> int:
            mu.reg_write(uc_arm64.UC_ARM64_REG_SP, self.STACK_TOP)
            mu.reg_write(uc_arm64.UC_ARM64_REG_X30, sentinel_lr)
            for idx, a in enumerate(args):
                mu.reg_write(getattr(uc_arm64, f"UC_ARM64_REG_X{idx}"), a)
            mu.emu_start(fn_va, sentinel_lr, count=200000)
            val = mu.reg_read(uc_arm64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            return val - 0x100000000 if val >= 0x80000000 else val

        # 1. z52_loader_register_hook: HUD/settings slots, all 75 unassigned IDs (incl. 64..127), OOB 128/999,
        #    before-only rejection, and single-entry duplicate rejection!
        mu.mem_write(LOADER_RAM_VA, bytes(0x1000))
        reg_fn, cb = syms["z52_loader_register_hook"], syms["dummy_cb"]
        reg_cases = [
            (43, 0, 0), (62, 0, 0), (62, 1, 0), (63, 0, 0),
            *((hole, 0, -1) for hole in range(LOADER_MAX_SLOTS) if hole not in LOADER_SLOT_BY_ID),
            (128, 0, -1), (999, 0, -1),
            *((s, 1, -1) for s in (26, 30, 31, 37, 39, 40)),
            *((s, 0, 0) for s in (26, 30, 31, 37, 39, 40)),
            (0, 0, 0), (0, 0, -1),  # Duplicate single-entry registration strictly rejected!
        ]
        for slot_id, stage, expected_rc in reg_cases:
            with self.subTest(slot_id=slot_id, stage=stage):
                self.assertEqual(call_fn(reg_fn, slot_id, stage, cb), expected_rc)

        # 2. z52_loader_try_load: v3 fixture negative matrix (v2, v4, zero/wrong ID, bad CRC, non-zero data/bss)
        try_load = syms["z52_loader_try_load"]
        ret_code = b"\x00\x00\x80\x52" + _RET  # mov w0, #0; ret

        def run_try_load(raw_patch: bytes) -> tuple[int, int, int, int]:
            mu.mem_write(LOADER_RAM_VA, bytes(0x1000))
            mu.mem_write(mock_exists_va, struct.pack("<I", 1))
            mu.mem_write(mock_rrc_va, struct.pack("<i", 0))
            mu.mem_write(mock_sz_va, struct.pack("<I", len(raw_patch)))
            mu.mem_write(mock_buf_va, raw_patch)
            st = call_fn(try_load)
            hdr_words = struct.unpack("<9I", mu.mem_read(LOADER_RAM_VA, 36))
            return st, hdr_words[2], hdr_words[7], hdr_words[8]

        base_v3 = make_v3_wl_patch_sample(code=ret_code, loader_id=loader_id)
        bad_crc = bytearray(base_v3)
        bad_crc[-1] ^= 0xFF
        for label, raw_sample, exp_st in (
            ("abi_v2", mutate_v3_wl_header(base_v3, field="abi_version", value=2), 0x05),
            ("abi_v4", mutate_v3_wl_header(base_v3, field="abi_version", value=4), 0x05),
            ("zero_id", mutate_v3_wl_header(base_v3, field="loader_id", value=0), 0x06),
            ("wrong_id", mutate_v3_wl_header(base_v3, field="loader_id", value=0xDEADBEEF), 0x06),
            ("bad_crc", bytes(bad_crc), 0x07),
            ("nonzero_data", make_v3_wl_patch_sample(code=ret_code, data_bytes=b"\x11\x22\x33\x44", loader_id=loader_id), 0x04),
            ("nonzero_bss", make_v3_wl_patch_sample(code=ret_code, bss_size=4, loader_id=loader_id), 0x04),
            ("bad_magic", b"NOPE" + base_v3[4:], 0x04),
        ):
            with self.subTest(try_load_case=label):
                st, loaded, _, _ = run_try_load(raw_sample)
                self.assertEqual((st, loaded), (exp_st, 0))

        # 3. Init-failure atomic rollback: compiled WL.PATCH registers 1 tick + 2 hooks then returns -9
        with tempfile.TemporaryDirectory() as td:
            fail_c = Path(td) / "fail_init.c"
            fail_c.write_text(
                '#include "z52_loader_api.h"\n'
                "static void t_fn(void) {}\nstatic void h_fn(uint64_t *r) { (void)r; }\n"
                '__attribute__((section(".text.entry")))\n'
                "int wl_patch_init(const z52_loader_api_t *api) {\n"
                "    if (api->register_tick(t_fn) != 0) return -1;\n"
                "    if (api->register_hook(0u, 0u, h_fn) != 0) return -2;\n"
                "    if (api->register_hook(62u, 0u, h_fn) != 0) return -3;\n"
                "    return -9;\n}\n",
                encoding="utf-8",
            )
            fail_patch, _, _ = build_wl_patch([fail_c], include_dirs=[*RUNTIME_INC_DIRS, FW_DIR], loader_id=loader_id)
        self.assertEqual(run_try_load(fail_patch), (0x0E, 0, 0, 0))
        # Verify single-entry hooks[0][0] (+0xC0) and hooks[62][0] (+0xC0 + 62*16) are cleared to NULL
        self.assertEqual(struct.unpack("<Q", mu.mem_read(LOADER_RAM_VA + 0xC0, 8))[0], 0)
        self.assertEqual(struct.unpack("<Q", mu.mem_read(LOADER_RAM_VA + 0xC0 + 62 * 16, 8))[0], 0)

        # 4. Bounded retry on NO_FILE (mount/VFS lag) and transient READ_ERR
        good_patch = make_v3_wl_patch_sample(code=ret_code, loader_id=loader_id)
        mu.mem_write(mock_sz_va, struct.pack("<I", len(good_patch)))
        mu.mem_write(mock_buf_va, good_patch)
        # The mirrored RW alias above uses host mem_write. Unicorn can keep
        # executing the previous failing init block at the same RX address.
        mu.ctl_remove_cache(WL_LOAD_VA, WL_LOAD_VA + 0x10000)

        # 4a. 9 consecutive NO_FILE stay done=0; 10th finalizes done=1
        mu.mem_write(LOADER_RAM_VA, bytes(0x1000))
        mu.mem_write(mock_exists_va, struct.pack("<I", 0))
        mu.mem_write(mock_rrc_va, struct.pack("<i", 0))
        for attempt in range(1, 11):
            st = call_fn(try_load)
            done_val = struct.unpack("<I", mu.mem_read(LOADER_RAM_VA + 0x34, 4))[0]
            self.assertEqual(st, 0x02)
            self.assertEqual(done_val, 1 if attempt == 10 else 0)

        # 4b. Delayed VFS visibility: 3 NO_FILE then patch appears -> loads OK
        mu.mem_write(LOADER_RAM_VA, bytes(0x1000))
        mu.mem_write(mock_exists_va, struct.pack("<I", 0))
        for _ in range(3):
            self.assertEqual(call_fn(try_load), 0x02)
            self.assertEqual(struct.unpack("<I", mu.mem_read(LOADER_RAM_VA + 0x34, 4))[0], 0)
        mu.mem_write(mock_exists_va, struct.pack("<I", 1))
        self.assertEqual(call_fn(try_load), 0x01)
        st_words = struct.unpack("<14I", mu.mem_read(LOADER_RAM_VA, 56))
        self.assertEqual((st_words[2], st_words[13]), (1, 1))  # loaded=1, done=1

        # 4c. Transient READ_ERR: 2 failures stay done=0, 3rd succeeds -> loads OK
        mu.mem_write(LOADER_RAM_VA, bytes(0x1000))
        mu.mem_write(mock_exists_va, struct.pack("<I", 1))
        mu.mem_write(mock_rrc_va, struct.pack("<i", -1))
        for _ in range(2):
            self.assertEqual(call_fn(try_load), 0x03)
            self.assertEqual(struct.unpack("<I", mu.mem_read(LOADER_RAM_VA + 0x34, 4))[0], 0)
        mu.mem_write(mock_rrc_va, struct.pack("<i", 0))
        self.assertEqual(call_fn(try_load), 0x01)
        st_words = struct.unpack("<14I", mu.mem_read(LOADER_RAM_VA, 56))
        self.assertEqual((st_words[2], st_words[13]), (1, 1))


if __name__ == "__main__":
    unittest.main()
