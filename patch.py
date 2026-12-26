#!/usr/bin/env python3
"""Unified Nikon Z5 II (C1.20) custom firmware patch builder.

Examples:
  python3 patch.py --list
  python3 patch.py --preset default
  python3 patch.py --preset full
  python3 patch.py --build-loader
  python3 patch.py --build-patch --loader-manifest build/loader/loader_manifest.json
  python3 patch.py --build-patch --loader-manifest build/loader/loader_manifest.json --features log,log_lut,photo_lut
"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from features import PRESETS, REGISTRY  # noqa: E402
from z52patch import PatchBuilder  # noqa: E402
from z52patch.builder import (  # noqa: E402
    RUNTIME_INCLUDE_DIRS,
    BuildContext,
    CaveAllocator,
    emit_target_headers,
    write_ram_slots_header,
)
from z52patch.cipher_patch import make_patch  # noqa: E402
from z52patch.menu_gen import (  # noqa: E402
    TextSlotAllocator,
    apply_menu_hooks,
    generate_menu_tables_header,
)
from z52patch.plan import plan_build  # noqa: E402
from z52patch.png_gen import generate_png_overrides_header  # noqa: E402
from z52patch.settings_gen import generate_settings_header  # noqa: E402
from z52patch.target import DEFAULT_TARGET_ID, TargetProfile, load_target  # noqa: E402
from z52patch.image import branch, movk, movz  # noqa: E402
from z52patch.linker import compile_and_link  # noqa: E402
from z52patch.manifest import (  # noqa: E402
    check_loader_reflash_needed,
    compute_loader_abi_hash,
    verify_loader_manifest,
    verify_wl_patch_against_manifest,
    write_loader_manifest,
)
from z52patch.slots import (  # noqa: E402
    DEFAULT_PROFILE,
    LOADER_ABI_VERSION,
    LOADER_API_STRUCT_SIZE,
    LOADER_CORE_SERVICE_HOOKS,
    LOADER_MANIFEST_SCHEMA_VERSION,
    LOADER_MAX_SLOTS,
    LOADER_PROFILE_IDS,
    RESIDENT_LOADER_SOURCES,
    VALID_PROFILES,
    assert_resident_symbols_clean,
    compute_before_only_mask,
    compute_slot_valid_mask,
    format_mask128,
    generate_loader_slots_header,
    generate_loader_tramps_source,
    loader_capabilities_for_profile,
    slots_for_profile,
    verify_loader_slots_against_image,
)
from z52patch.wl_patch import (  # noqa: E402
    RuntimeDataPatcher,
    SymbolicSymMap,
    atomic_write_bytes,
    build_wl_patch,
    emit_wl_entry_source,
)

RUNTIME_DIR = ROOT / "runtime"
DEFAULT_LOADER_DIR = ROOT / "build" / "loader"
DEFAULT_LOADER_DEBUG_DIR = ROOT / "build" / "loader_debug"
DEFAULT_SD_DIR = ROOT / "build" / "sd_card"
DEFAULT_SD_DEBUG_DIR = ROOT / "build" / "sd_card_debug"


def _collect_requested_features(args: argparse.Namespace, default_preset: str) -> list[str]:
    requested: list[str] = []
    use_full = (args.preset == "full") or (not args.preset and not args.features and default_preset == "full")
    if args.preset:
        requested.extend(PRESETS[args.preset])
    if args.features:
        requested.extend(tok.strip() for tok in args.features.split(",") if tok.strip())
    if not requested:
        requested.extend(PRESETS[default_preset])
    if use_full and getattr(args, "profile", "release") == "debug":
        for name, cls in REGISTRY.items():
            if cls.debug_only and name not in requested:
                requested.append(name)
    return requested


def cmd_list() -> None:
    print("Available features:")
    for name, cls in REGISTRY.items():
        deps = f" (requires: {', '.join(cls.requires)})" if cls.requires else ""
        confl = f" (conflicts: {', '.join(cls.conflicts)})" if cls.conflicts else ""
        print(f"  - [{cls.domain:<7}] {name:<12} {cls.description}{deps}{confl}")
    print("\nPresets:")
    for pname, feats in PRESETS.items():
        extra = " (+ debug_only under --profile debug)" if pname == "full" else ""
        print(f"  - {pname:<12} {', '.join(feats)}{extra}")


def cmd_build_loader(args: argparse.Namespace, target: TargetProfile) -> None:
    target.assert_flashable("build a flashable resident Loader")
    profile = args.profile
    if profile not in VALID_PROFILES:
        raise SystemExit(f"ERROR: Unsupported --profile {profile!r} (expected {VALID_PROFILES})")
    if args.emit_fxpatch and (args.dry_run or args.eg_only):
        raise SystemExit(
            "ERROR: --emit-fxpatch cannot be used with --dry-run or --eg-only "
            "(verify_package_pair must succeed before emitting .fxpatch)"
        )
    out_dir = args.out_dir or (DEFAULT_LOADER_DIR if profile == "release" else DEFAULT_LOADER_DEBUG_DIR)
    builder = PatchBuilder(target=target)
    if builder.pkg is None and not (args.dry_run or args.eg_only):
        raise SystemExit(
            "ERROR: Encrypted .bin repack requires local/keys_backup/ and stock .bin "
            "(use --eg-only or --dry-run for QEMU eg2270 output)"
        )
    gen_dir = out_dir / "gen"
    gen_dir.mkdir(parents=True, exist_ok=True)
    eg_prefix = target.eg_prefix or "eg2270"
    eg_version = target.eg_version or "0120"
    eg_name = f"{eg_prefix}_{eg_version}{args.eg_tag}0.bi"
    stock_stem = Path(target.stock_filename or "Z5_2_0120.bin").stem
    cave_start = target.budgets.cave_code_start
    wl_load_va = target.budgets.wl_load_va
    sdk_dir = target.firmware_dir or (ROOT / "firmware" / target.id)

    active_slots = slots_for_profile(profile, target=target)
    active_sites = tuple(site for s in active_slots for site in s.sites)
    valid_mask = compute_slot_valid_mask(active_slots)
    before_only_mask = compute_before_only_mask(active_slots)
    capabilities = loader_capabilities_for_profile(profile)
    profile_id = LOADER_PROFILE_IDS[profile]

    print(
        f"[*] Mode:     Flash-Once Resident Loader (ABI v{LOADER_ABI_VERSION}, profile={profile}, "
        f"{len(active_slots)}/{LOADER_MAX_SLOTS} logical slots, {len(active_sites)} physical sites + "
        f"{len(LOADER_CORE_SERVICE_HOOKS)} core service sites)"
    )
    print(f"[*] Target:   {target.name} ({eg_name})")
    print(f"[*] Cave:     {cave_start:#x}..{wl_load_va:#x} ({(wl_load_va - cave_start) // 1024} KB)")
    print(f"[*] Output:   {out_dir}")

    emit_target_headers(target, gen_dir)
    generate_loader_slots_header(gen_dir / "z52_loader_slots_gen.h", active_slots)
    tramps_c = generate_loader_tramps_source(gen_dir / "z52_loader_tramps_gen.c", active_slots)

    dispatch_c = gen_dir / "z52_dispatch.c"
    dispatch_c.write_text(
        "/* Auto-generated resident loader tick bridge. */\n"
        '#include "z52_loader.h"\n\n'
        "void z52_modules_tick(void) {\n"
        "    z52_loader_tick();\n"
        "}\n",
        encoding="utf-8",
    )

    # Resident loader stays strictly minimal and menu-agnostic: when Z52/WL.PATCH is absent
    # or Z52/WL.SKIP is present, zero feature menus are modified (only the Firmware Version
    # page 0x2ED bottom status row identifies the Loader / WL.PATCH state).
    sources = [
        *RESIDENT_LOADER_SOURCES,
        tramps_c,
        dispatch_c,
    ]

    builder.cave = CaveAllocator(start_va=cave_start, limit_va=wl_load_va)
    verify_loader_slots_against_image(builder.img, active_slots)

    blob_pre, syms, _relocs = compile_and_link(
        sources,
        cave_start,
        wl_load_va,
        entry="z52_gate_periodic_trampoline",
        external_symbols=dict(target.fw_funcs),
        include_dirs=[gen_dir, *RUNTIME_INCLUDE_DIRS, sdk_dir],
        extra_flags=[
            f"-DZ52_LOADER_PROFILE_VALUE={profile_id}u",
            f"-DZ52_LOADER_CAPS_VALUE={capabilities:#x}u",
        ],
    )
    assert_resident_symbols_clean(syms)

    # Compute deterministic non-zero loader_id from the linked loader binary, profile, & ABI,
    # then patch z52_loader_id_const in .rodata so validate_header() enforces Z52_LOADER_ST_BAD_ID.
    loader_hash, pre_crc32 = compute_loader_abi_hash(
        blob_pre,
        hook_slots=active_slots,
        target=target.id,
        profile=profile,
        capabilities=capabilities,
    )
    loader_id = 1 if pre_crc32 == 0 else pre_crc32
    if "z52_loader_id_const" not in syms:
        raise RuntimeError("Missing z52_loader_id_const symbol in resident loader")
    id_off = syms["z52_loader_id_const"] - cave_start
    if id_off < 0 or id_off + 4 > len(blob_pre):
        raise RuntimeError(f"z52_loader_id_const offset out of range: {id_off:#x}")
    if struct.unpack_from("<I", blob_pre, id_off)[0] != 0:
        raise RuntimeError("Expected z52_loader_id_const to be 0 before build-time patch")
    blob_ba = bytearray(blob_pre)
    struct.pack_into("<I", blob_ba, id_off, loader_id)
    blob = bytes(blob_ba)

    cave_va = builder.cave.reserve(
        len(blob),
        f"resident loader v{LOADER_ABI_VERSION} ({profile}) runtime + {len(active_slots)} logical trampolines",
        align=64,
    )
    if cave_va != cave_start:
        raise RuntimeError(f"Expected loader at {cave_start:#x}, got {cave_va:#x}")
    builder.img.put(cave_va, blob, "resident flash-once loader code & rodata", expected=bytes(len(blob)))

    # Extend .text cold-boot loader copy boundary ONLY to wl_load_va,
    # leaving patch code + STATE_RAM_VA untouched.
    orig_insn = target.loader_boundary_orig_insn
    expected_bnd = struct.pack(f"<{len(orig_insn)}I", *orig_insn) if orig_insn else None
    builder.img.put(
        target.loader_boundary_va,
        movz(8, wl_load_va & 0xFFFF) + movk(8, (wl_load_va >> 16) & 0xFFFF, 16),
        f"extend .text loader boundary to {wl_load_va:#x} (resident loader only)",
        expected=expected_bnd,
    )

    # Core 0-logical-slot passive services (early reset, periodic tick, early boot init, sd_mount_state_0..5)
    for hook_key, sym_name in LOADER_CORE_SERVICE_HOOKS:
        h_va, h_orig = target.fw_hooks[hook_key][:2]
        builder.hook_bl(int(h_va), int(h_orig), syms[sym_name], f"loader core service {hook_key} -> {sym_name}")  # type: ignore[arg-type]

    # Firmware Version page (0x2ED) status badge
    builder.img.put(
        int(target.require_data("FWVER_ENTRY_PTR_VA")),  # type: ignore[arg-type]
        struct.pack("<Q", syms["z52_fwver_entry"]),
        "loader Firmware Version page (0x2ED) entry -> z52_fwver_entry",
        expected=struct.pack("<Q", target.require_func("fw_fwver_entry")),
    )

    # Install ROM branches for all active physical sites -> logical trampolines (100% stock passthrough when loaded=0).
    for slot in active_slots:
        tramp_va = syms[slot.tramp_sym]
        for site in slot.sites:
            desc = f"loader v{LOADER_ABI_VERSION} slot {slot.id} ({slot.name}/{site.hook_name}, {site.kind})"
            if site.kind == "b_cond_skip":
                assert site.orig_insn is not None
                builder.img.put(
                    site.call_va,
                    branch(site.call_va, tramp_va, link=False),
                    desc,
                    expected=struct.pack("<I", site.orig_insn),
                )
            else:
                builder.hook_bl(
                    site.call_va,
                    site.orig_callee,
                    tramp_va,
                    desc,
                    link=site.link,
                )

    exported_loader_syms = {
        k: hex(v) for k, v in sorted(syms.items()) if k.startswith("z52_")
    }

    manifest_path = out_dir / "loader_manifest.json"
    reflash_needed, banner = check_loader_reflash_needed(
        manifest_path,
        loader_hash,
        expected_target=target.id,
        expected_profile=profile,
        expected_slots=active_slots,
    )

    result = builder.build_and_verify(
        out_dir,
        name="loader",
        new_eg_name=eg_name,
        do_not_flash_suffix=not args.allow_flash,
        dry_run=args.dry_run,
        eg_only=args.eg_only,
        extra_manifest={
            "mode": "loader",
            "profile": profile,
            "capabilities": f"{capabilities:#010x}",
            "schema_version": LOADER_MANIFEST_SCHEMA_VERSION,
            "target": target.id,
            "abi_version": LOADER_ABI_VERSION,
            "api_size": LOADER_API_STRUCT_SIZE,
            "loader_hash": loader_hash,
            "pre_backfill_sha256": loader_hash,
            "pre_backfill_crc32": f"{pre_crc32:#010x}",
            "loader_id": f"{loader_id:#010x}",
            "slot_count": len(active_slots),
            "max_slots": LOADER_MAX_SLOTS,
            "physical_site_count": len(active_sites),
            "core_service_site_count": len(LOADER_CORE_SERVICE_HOOKS),
            "slot_valid_mask": format_mask128(valid_mask),
            "before_only_mask": format_mask128(before_only_mask),
            "resident_sources": [str(p.relative_to(ROOT)) for p in RESIDENT_LOADER_SOURCES],
            "slots": [s.to_manifest_dict() for s in active_slots],
            "symbols": exported_loader_syms,
        },
    )

    write_loader_manifest(
        manifest_path,
        loader_hash=loader_hash,
        loader_id=loader_id,
        hook_slots=active_slots,
        profile=profile,
        capabilities=capabilities,
        target=target.id,
        pre_backfill_crc32=pre_crc32,
        post_backfill_main_sha256=result["eg_sha256"],
        loader_symbols=exported_loader_syms,
        target_profile=target,
    )

    fxpatch_info: dict | None = None
    if args.emit_fxpatch:
        ver = result.get("verification")
        pkg_out_str = result.get("package_output")
        if ver is None or ver.get("status") != "VERIFIED" or not pkg_out_str:
            raise RuntimeError(
                "Refusing to emit .fxpatch: verify_package_pair did not pass"
            )
        patched_raw = Path(pkg_out_str).read_bytes()
        fxpatch_path = out_dir / f"{stock_stem}_loader.fxpatch"
        fxpatch_info = make_patch(
            builder.stock_raw,
            patched_raw,
            fxpatch_path,
            target=target.id,
            profile=profile,
            loader_id=loader_id,
        )

    if result["verification"] is not None:
        print(json.dumps(result["verification"], indent=2))
        print(f"\n[+] Built & verified loader: {result['eg_output']}")
        print(f"    Package:                 {result['package_output']}")
    else:
        skip_flag = "--eg-only" if args.eg_only and not args.dry_run else "--dry-run"
        skip_lbl = "eg-only" if args.eg_only and not args.dry_run else "dry-run"
        print(f"\n[+] Built loader ({skip_lbl}; .bin repack & verify_package_pair skipped): {result['eg_output']}")
        print(f"    Package:                 (skipped {skip_flag})")
    if fxpatch_info is not None:
        print(
            f"    Ciphertext patch:        {fxpatch_info['output_path']} "
            f"({fxpatch_info['range_count']} ranges, {fxpatch_info['patched_bytes']}B patched, "
            f"{fxpatch_info['archive_bytes']}B archive)"
        )
    print(f"    Loader manifest:         {manifest_path}")
    print(
        f"    Loader ID / ABI:         {loader_id:#010x} (ABI v{LOADER_ABI_VERSION}, "
        f"profile={profile}, caps={capabilities:#010x}, api_size={LOADER_API_STRUCT_SIZE}B)"
    )
    print(
        f"    Logical / Physical:      {len(active_slots)}/{LOADER_MAX_SLOTS} logical slots, "
        f"{len(active_sites)} physical sites + {len(LOADER_CORE_SERVICE_HOOKS)} core service sites"
    )
    print(f"    Loader cave used:        {len(blob)} / {wl_load_va - cave_start} bytes")
    print(f"\n{banner}")
    if not reflash_needed:
        print("    (Existing camera loader already matches this ABI & binary.)")


def _publish_wl_patch_outputs(
    *,
    out_dir: Path,
    patch_bytes: bytes,
    patch_manifest_bytes: bytes,
    stage_gen_dir: Path,
    stage_debug_objs_dir: Path | None = None,
) -> tuple[Path, Path]:
    """Atomically publish verified WL.PATCH, patch_manifest.json, gen/, and optional debug_objs/ into out_dir."""
    out_patch = out_dir / "Z52" / "WL.PATCH"
    out_manifest = out_dir / "patch_manifest.json"
    out_gen = out_dir / "gen"

    # Publish generated headers/sources first, then metadata, then WL.PATCH atomically.
    for src_file in sorted(stage_gen_dir.rglob("*")):
        if src_file.is_file():
            rel = src_file.relative_to(stage_gen_dir)
            atomic_write_bytes(out_gen / rel, src_file.read_bytes())

    if stage_debug_objs_dir is not None and stage_debug_objs_dir.is_dir():
        out_dbg = out_dir / "debug_objs"
        if out_dbg.is_dir():
            for old_f in out_dbg.glob("*.o"):
                old_f.unlink(missing_ok=True)
        for obj_file in sorted(stage_debug_objs_dir.glob("*.o")):
            atomic_write_bytes(out_dbg / obj_file.name, obj_file.read_bytes())

    atomic_write_bytes(out_manifest, patch_manifest_bytes)
    atomic_write_bytes(out_patch, patch_bytes)
    return out_patch, out_manifest


def cmd_build_patch(args: argparse.Namespace, target: TargetProfile) -> None:
    target.assert_flashable("build a dynamic SD card WL.PATCH")
    profile = args.profile
    if profile not in VALID_PROFILES:
        raise SystemExit(f"ERROR: Unsupported --profile {profile!r} (expected {VALID_PROFILES})")
    if args.loader_manifest is None:
        raise SystemExit(
            "ERROR: --build-patch requires explicit --loader-manifest <path> for the target resident loader "
            "(refusing to auto-select build/loader/loader_manifest.json or build with loader_id=0)."
        )
    loader_manifest_path = args.loader_manifest
    out_dir = args.out_dir or (DEFAULT_SD_DIR if profile == "release" else DEFAULT_SD_DEBUG_DIR)

    requested = _collect_requested_features(args, "full")

    # Strict pre-build manifest pairing validation FIRST (enforces release refusing debug loader!)
    try:
        validated = verify_loader_manifest(
            loader_manifest_path,
            expected_abi=LOADER_ABI_VERSION,
            expected_target=target.id,
            expected_profile=profile,
            target_profile=target,
        )
    except ValueError as exc:
        raise SystemExit(f"ERROR: Loader manifest pairing check failed: {exc}")

    # Resolve features, validate bindings/profile/capabilities, allocate RAM & text slots ONCE via BuildPlan
    builder = PatchBuilder(target=target)
    try:
        plan = plan_build(
            requested,
            mode="dynamic",
            profile=profile,
            target=target,
            img=builder.img,
            loader_manifest=validated,
        )
    except ValueError as exc:
        raise SystemExit(f"ERROR: {exc}")

    dyn_features = list(plan.active_feature_instances)
    used_slots = list(plan.dynamic_used_slots)
    hook_regs = list(plan.dynamic_hook_regs)
    ram_slots_dict = plan.ram_slots_dict
    menu_specs = list(plan.menu_specs)

    # Stage ALL generated headers, C entry code, WL.PATCH, and patch_manifest.json in a temp dir first
    build_tag = args.name or ("z52-sd" if profile == "release" else "z52-sd-dbg")
    with tempfile.TemporaryDirectory(prefix="z52_wl_stage_") as stage_td:
        stage_dir = Path(stage_td)
        stage_gen = stage_dir / "gen"
        stage_gen.mkdir(parents=True, exist_ok=True)
        generate_loader_slots_header(stage_gen / "z52_loader_slots_gen.h", validated.slots)

        # Write pre-allocated RAM slots & SSOT target headers from BuildPlan (no secondary allocation)
        write_ram_slots_header(ram_slots_dict, stage_gen / "z52_ram_slots.h")
        emit_target_headers(target, stage_gen)

        seeded_text_alloc = TextSlotAllocator.from_target(target)
        seeded_text_alloc.cursor = plan.text_slot_item_next
        ctx = BuildContext(
            builder=builder,
            gen_dir=stage_gen,
            enabled_features=plan.enabled_feature_names,
            profile=plan.profile,
            target=target,
            plan=plan,
            ram_slots=dict(ram_slots_dict),
            text_slots=seeded_text_alloc,
            allocated_text_slots=plan.text_slot_map,
        )
        if menu_specs:
            ctx.menu_items = generate_menu_tables_header(
                builder.img,
                menu_specs,
                stage_gen / "z52_menu_gen.h",
                target=target,
                allocated_items=plan.allocated_menu_dicts,
            )
        if plan.png_overrides:
            ctx.png_overrides = generate_png_overrides_header(
                list(plan.png_overrides),
                stage_gen / "z52_png_overrides_gen.h",
            )
        generate_settings_header(plan.settings, stage_gen / "z52_settings_gen.h")
        ctx.settings = [s.to_manifest_dict() for s in plan.settings]
        ctx.lv_pipeline = [r.to_manifest_dict() for r in plan.lv_pipeline]
        for feat in dyn_features:
            feat.generate_headers(ctx)

        # Record verified runtime .data hooks (menus + feature apply_hooks) via RuntimeDataPatcher
        recorder = RuntimeDataPatcher(builder.img)
        rec_ctx = BuildContext(
            builder=recorder,  # type: ignore[arg-type]
            gen_dir=stage_gen,
            enabled_features=ctx.enabled_features,
            profile=plan.profile,
            target=target,
            plan=plan,
            ram_slots=ctx.ram_slots,
            text_slots=ctx.text_slots,
            allocated_text_slots=ctx.allocated_text_slots,
            menu_items=ctx.menu_items,
            symbols=SymbolicSymMap(),
        )
        if menu_specs:
            apply_menu_hooks(recorder, rec_ctx, menu_specs, target=target)  # type: ignore[arg-type]
        for feat in dyn_features:
            feat.apply_hooks(rec_ctx)

        # Generate gen/z52_wl_entry.c with Loader v3 single-entry direct or chained dispatchers
        init_fns = [i.fn for i in plan.init_fns]
        tick_fns = [t.fn for t in plan.ticks]
        patch_ext_zero_ranges: list[tuple[int, int]] = []
        pext_limit = target.budgets.patch_ext_ram_limit_va
        for info in ctx.ram_slots.values():
            if info.get("arena") == "patch_ext" and int(info["size"]) > 0:
                pva = int(info["va"])
                psz = (int(info["size"]) + 7) & ~7
                if (pva & 7) != 0 or pva + psz > pext_limit:
                    raise ValueError(
                        f"patch_ext slot {pva:#x}+{psz:#x} violates 8B alignment or "
                        f"patch_ext_ram_limit_va ({pext_limit:#x})"
                    )
                patch_ext_zero_ranges.append((pva, psz))
        entry_src, single_entry_hooks = emit_wl_entry_source(
            tick_fns=tick_fns,
            hook_regs=hook_regs,
            init_fns=init_fns,
            recorder=recorder,
            observer_trace=(plan.profile == "debug" and "observer" in ctx.enabled_features),
            zero_ram_ranges=patch_ext_zero_ranges,
        )
        entry_c = stage_gen / "z52_wl_entry.c"
        entry_c.write_text(entry_src, encoding="utf-8")

        # Consume frozen linked C sources & include dirs verbatim from BuildPlan
        c_sources: list[Path] = [entry_c, *plan.linked_sources]
        sdk_dir = target.firmware_dir or (ROOT / "firmware" / target.id)
        inc_dirs: list[Path] = [stage_gen, *RUNTIME_INCLUDE_DIRS, sdk_dir]
        seen_inc_dirs: set[Path] = {p.resolve() for p in inc_dirs}
        for inc in plan.include_dirs:
            rinc = inc.resolve()
            if rinc not in seen_inc_dirs:
                seen_inc_dirs.add(rinc)
                inc_dirs.append(inc)

        ext_syms = dict(target.fw_funcs)
        ext_syms.update(validated.symbols)

        stage_patch = stage_dir / "Z52" / "WL.PATCH"
        stage_debug_objs = (stage_dir / "debug_objs") if plan.profile == "debug" else None
        debug_sections: list[dict[str, object]] = []
        wl_extra_flags: list[str] | None = None
        if plan.profile == "debug":
            wl_extra_flags = ["-DZ52_PROFILE_DEBUG=1"]
            if "ptp_debug" in plan.enabled_feature_names:
                wl_extra_flags.append("-DZ52_HAS_DBG_LOG=1")
        eff_code_max = min(validated.code_max, target.budgets.effective_wl_code_max)
        eff_data_max = min(target.budgets.wl_data_safe_limit, validated.data_max)
        patch_bytes, _hdr, _syms = build_wl_patch(
            c_sources,
            include_dirs=inc_dirs,
            external_symbols=ext_syms,
            entry="wl_patch_init",
            loader_id=validated.loader_id,
            feature_mask=0xFFFFFFFF,
            build_tag=build_tag,
            out_path=stage_patch,
            extra_flags=wl_extra_flags,
            load_va=validated.load_va,
            code_max=eff_code_max,
            data_va=validated.data_va,
            data_max=eff_data_max,
            debug_objs_dir=stage_debug_objs,
            debug_sections_out=debug_sections if stage_debug_objs is not None else None,
        )

        # Re-read staged artifact and verify WL header/CRC/bounds against the validated loader manifest
        staged_bytes = stage_patch.read_bytes()
        hdr = verify_wl_patch_against_manifest(
            staged_bytes,
            validated,
            max_code_size=target.budgets.effective_wl_code_max,
            max_data_size=target.budgets.wl_data_safe_limit,
        )

        patch_manifest_doc = {
            "mode": "wl_patch",
            "profile": plan.profile,
            "target": validated.target,
            "build_tag": hdr.build_tag,
            "features": [f.name for f in dyn_features],
            "resolved_features": [f.name for f in plan.resolved_feature_instances],
            "wl_patch_file": "Z52/WL.PATCH",
            "wl_patch_bytes": len(staged_bytes),
            "wl_patch_sha256": hashlib.sha256(staged_bytes).hexdigest(),
            "header": {
                "magic": hdr.magic.decode("ascii"),
                "abi_version": hdr.abi_version,
                "loader_id": f"{hdr.loader_id:#010x}",
                "flags": f"{hdr.flags:#x}",
                "load_va": f"{hdr.load_va:#010x}",
                "entry_va": f"{hdr.entry_va:#010x}",
                "data_va": f"{hdr.data_va:#012x}",
                "code_size": hdr.code_size,
                "data_size": hdr.data_size,
                "bss_size": hdr.bss_size,
                "crc32": f"{hdr.crc32:#010x}",
                "feature_mask": f"{hdr.feature_mask:#010x}",
                "build_tag": hdr.build_tag,
            },
            "pairing": {
                "baseline_source": validated.baseline_source,
                "loader_manifest": str(validated.manifest_path),
                "loader_schema_version": validated.schema_version,
                "loader_profile": validated.profile,
                "loader_capabilities": f"{validated.capabilities:#010x}",
                "loader_abi_version": validated.abi_version,
                "loader_api_size": validated.api_size,
                "loader_id": f"{validated.loader_id:#010x}",
                "loader_hash": validated.loader_hash,
                "loader_slot_count": validated.slot_count,
                "loader_slot_valid_mask": format_mask128(validated.slot_valid_mask),
                "used_slots": used_slots,
                "verified_against_loader_main": validated.verified_loader_main,
                "loader_main_sha256": validated.loader_main_sha256,
                "camera_installed_state": "unknown",
            },
            "ram_slots": ram_slots_dict,
            "png_overrides": ctx.png_overrides,
            "settings": ctx.settings,
            "lv_pipeline": ctx.lv_pipeline,
            "ticks": tick_fns,
            "single_entry_hooks": single_entry_hooks,
            "hooks": [
                {"slot_id": sid, "stage": "before" if st == 0 else "after", "fn": hfn}
                for sid, st, hfn in hook_regs
            ],
            "runtime_data_patch_count": len(recorder.ops),
            "menu_count": len(menu_specs),
            "symbols": {k: f"{v:#010x}" for k, v in sorted(_syms.items())},
            **(
                {"debug_info": {"objs_dir": "debug_objs", "sections": debug_sections}}
                if debug_sections
                else {}
            ),
            "build_plan": plan.to_manifest_dict(),
        }
        stage_manifest_bytes = (json.dumps(patch_manifest_doc, indent=2) + "\n").encode("utf-8")

        # Atomically publish into out_dir ONLY after every check passes
        out_patch, out_manifest = _publish_wl_patch_outputs(
            out_dir=out_dir,
            patch_bytes=staged_bytes,
            patch_manifest_bytes=stage_manifest_bytes,
            stage_gen_dir=stage_gen,
            stage_debug_objs_dir=stage_debug_objs,
        )

    print(f"[*] Mode:     Dynamic SD Patch (Z52/WL.PATCH)")
    print(f"[*] Features: {', '.join(f.name for f in dyn_features)}")
    print(f"[+] Built:    {out_patch} ({len(staged_bytes)} bytes)")
    print(f"    Manifest: {out_manifest}")
    print(f"    Header:   magic={hdr.magic.decode()} abi=v{hdr.abi_version} loader_id={hdr.loader_id:#010x}")
    print(f"    Layout:   load_va={hdr.load_va:#x} entry_va={hdr.entry_va:#x} data_va={hdr.data_va:#x}")
    print(f"    Sizes:    code={hdr.code_size}B data={hdr.data_size}B bss={hdr.bss_size}B crc32={hdr.crc32:#010x}")
    print(
        f"    Dynamic:  {len(tick_fns)} ticks, {len(hook_regs)} hooks, "
        f"{len(menu_specs)} menus, {len(recorder.ops)} runtime .data patches"
    )
    print(
        f"    Pairing:  baseline={validated.baseline_source} loader_id={validated.loader_id:#010x} "
        f"abi=v{validated.abi_version} slots={len(validated.hook_slots)} "
        f"(file pairing verified; camera installed state unknown)"
    )


def main() -> None:
    ap = argparse.ArgumentParser(description="Build & verify modular FXCore custom firmware.")
    ap.add_argument(
        "--target",
        default=DEFAULT_TARGET_ID,
        help=f"Firmware target profile ID under firmware/<target>/ (default: {DEFAULT_TARGET_ID})",
    )
    ap.add_argument("--list", action="store_true", help="List available features and presets")
    ap.add_argument("--show-layout", action="store_true", help="Show memory map & budgets from layout.toml SSOT")
    ap.add_argument("--build-loader", action="store_true", help="Build flash-once resident loader (eg2270_loader.bi)")
    ap.add_argument("--build-patch", action="store_true", help="Build dynamic SD card patch (SD:/Z52/WL.PATCH)")
    ap.add_argument("--loader-manifest", type=Path, help="Path to flashed loader_manifest.json (for --build-patch)")
    ap.add_argument("--preset", choices=sorted(PRESETS), help="Named feature preset")
    ap.add_argument("--features", help="Comma-separated feature names (e.g. log,ui_zh)")
    ap.add_argument("--name", help="Output build directory & filename tag (default: preset or feature list)")
    ap.add_argument("--eg-tag", default="p", help="Single lowercase letter/digit for eg2270_0120<tag>0.bi (default: p)")
    ap.add_argument("--out-dir", type=Path, help="Override output directory (default: build/<name>)")
    ap.add_argument(
        "--profile",
        choices=VALID_PROFILES,
        default=DEFAULT_PROFILE,
        help="Build profile: release (default, strict production) or debug (enables debug_only features/slots & [DBG] badge)",
    )
    ap.add_argument("--dry-run", action="store_true", help="Compile, link, and check edits without repacking .bin")
    ap.add_argument(
        "--eg-only",
        action="store_true",
        help="Emit patched eg2270_<name>.bi + manifest.json for QEMU without encrypted .bin repack",
    )
    ap.add_argument(
        "--allow-flash",
        action="store_true",
        help="Omit .DO_NOT_FLASH suffix from encrypted package output (use only after QEMU verification!)",
    )
    ap.add_argument(
        "--emit-fxpatch",
        action="store_true",
        help="Emit keyless ciphertext differential patch (.fxpatch) alongside verified loader or static firmware output",
    )
    args = ap.parse_args()

    if args.emit_fxpatch and args.build_patch:
        raise SystemExit("ERROR: --emit-fxpatch is not applicable to --build-patch (WL.PATCH only)")
    if args.eg_only and args.build_patch:
        raise SystemExit("ERROR: --eg-only is not applicable to --build-patch (WL.PATCH only)")
    if args.emit_fxpatch and (args.dry_run or args.eg_only):
        raise SystemExit(
            "ERROR: --emit-fxpatch cannot be used with --dry-run or --eg-only "
            "(verify_package_pair must succeed before emitting .fxpatch)"
        )

    if args.list:
        cmd_list()
        return

    try:
        target = load_target(args.target)
    except ValueError as exc:
        raise SystemExit(f"ERROR: {exc}")

    if args.show_layout:
        print(target.format_layout_table())
        return
    if args.build_loader:
        cmd_build_loader(args, target)
        return
    if args.build_patch:
        cmd_build_patch(args, target)
        return

    requested = _collect_requested_features(args, "default")
    builder = PatchBuilder(target=target)
    try:
        plan = plan_build(
            requested,
            mode="static",
            profile=args.profile,
            target=target,
            img=builder.img,
        )
    except ValueError as exc:
        raise SystemExit(f"ERROR: {exc}")

    features = list(plan.active_feature_instances)
    base_name = args.name or args.preset or "_".join(f.name for f in features)
    build_name = f"{base_name}_debug" if (args.profile == "debug" and not args.name and not args.out_dir) else base_name
    out_dir = args.out_dir or (ROOT / "build" / build_name)
    eg_prefix = target.eg_prefix or "eg2270"
    eg_version = target.eg_version or "0120"
    eg_name = f"{eg_prefix}_{eg_version}{args.eg_tag}0.bi"
    stock_stem = Path(target.stock_filename or "Z5_2_0120.bin").stem

    print(f"[*] Target:   {target.name} ({eg_name})")
    print(f"[*] Features: {', '.join(f.name for f in features)}")
    print(f"[*] Output:   {out_dir}")

    result = builder.build_features(
        features,
        out_dir=out_dir,
        name=build_name,
        new_eg_name=eg_name,
        do_not_flash_suffix=not args.allow_flash,
        dry_run=args.dry_run,
        eg_only=args.eg_only,
        profile=args.profile,
        plan=plan,
    )

    if args.dry_run:
        print(json.dumps(result, indent=2))
        print("\n[+] Dry-run PASSED!")
        return

    if args.eg_only:
        print(f"\n[+] Built eg2270 (--eg-only; .bin repack skipped): {result['eg_output']}")
        print(f"    Package:          (skipped --eg-only)")
        print(f"    Cave used:        {result['cave_used_bytes']} bytes")
        return

    fxpatch_info: dict | None = None
    if args.emit_fxpatch:
        ver = result.get("verification")
        pkg_out_str = result.get("package_output")
        if ver is None or ver.get("status") != "VERIFIED" or not pkg_out_str:
            raise RuntimeError("Refusing to emit .fxpatch: verify_package_pair did not pass")
        patched_raw = Path(pkg_out_str).read_bytes()
        fxpatch_path = out_dir / f"{stock_stem}_{build_name}.fxpatch"
        fxpatch_info = make_patch(
            builder.stock_raw,
            patched_raw,
            fxpatch_path,
            target=target.id,
            profile=args.profile,
            loader_id="static",
        )

    print(json.dumps(result["verification"], indent=2))
    print(f"\n[+] Built & verified: {result['eg_output']}")
    print(f"    Package:          {result['package_output']}")
    if fxpatch_info is not None:
        print(
            f"    Ciphertext patch: {fxpatch_info['output_path']} "
            f"({fxpatch_info['range_count']} ranges, {fxpatch_info['patched_bytes']}B patched, "
            f"{fxpatch_info['archive_bytes']}B archive)"
        )
    print(f"    Cave used:        {result['cave_used_bytes']} bytes")
    print(f"    State RAM used:   {result['ram_used_bytes']} / {result['state_ram_size']} bytes")
    if result.get("menu_items"):
        titles = ", ".join(f"{m['title']} (target={m.get('target', 'video')}, id={m['parent_item_id']})" for m in result["menu_items"])
        print(f"    Menu items:       {titles}")


if __name__ == "__main__":
    main()
