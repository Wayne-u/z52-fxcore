"""FXCore Resident Loader (ABI v3) Manifest Validation, Pairing Verification & Reflash Detection."""
from __future__ import annotations

import binascii
import hashlib
import json
import struct
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from .image import MAIN_BYTES, ROOT, branch, movk, movz, va_to_offset
from .slots import (
    DEFAULT_PROFILE,
    LOADER_ABI_VERSION,
    LOADER_API_STRUCT_SIZE,
    LOADER_CORE_SERVICE_HOOKS,
    LOADER_HOOK_SLOTS,
    LOADER_MANIFEST_SCHEMA_VERSION,
    LOADER_MAX_SLOTS,
    LOADER_PROFILE_IDS,
    LOADER_TARGET,
    REQUIRED_LOADER_SYMBOLS,
    VALID_PROFILES,
    LoaderSlotSpec,
    _is_int,
    assert_resident_symbols_clean,
    compute_before_only_mask,
    compute_slot_valid_mask,
    format_mask128,
    loader_capabilities_for_profile,
    slots_for_profile,
)
from .target import TargetProfile, load_target
from .wl_patch import (
    WL_DATA_SAFE_LIMIT,
    WL_EFFECTIVE_CODE_MAX,
    WL_FILE_MAX,
    WlPatchHeader,
    atomic_write_bytes,
    validate_wl_patch,
)

_DEFAULT_TARGET = load_target()
_DEFAULT_BUDGETS = _DEFAULT_TARGET.budgets
CAVE_CODE_START = _DEFAULT_BUDGETS.cave_code_start
FW_DATA = _DEFAULT_TARGET.fw_data
FW_HOOKS = _DEFAULT_TARGET.fw_hooks
LOADER_BOUNDARY_VA = _DEFAULT_TARGET.loader_boundary_va
PACKAGE_JSON = _DEFAULT_TARGET.package_json or (ROOT / "firmware" / _DEFAULT_TARGET.id / "package.json")

_PACKAGE_LAYOUT = json.loads(PACKAGE_JSON.read_text(encoding="utf-8"))["main_layout"]
ROM_TEXT_VA = int(_PACKAGE_LAYOUT["text_va"], 16)
ROM_TEXT_END_VA = ROM_TEXT_VA + int(_PACKAGE_LAYOUT["text_bytes"], 16)


@dataclass(frozen=True)
class ValidatedLoaderManifest:
    manifest_path: Path
    schema_version: int
    target: str
    profile: str
    capabilities: int
    abi_version: int
    api_size: int
    loader_id: int
    loader_hash: str
    pre_backfill_sha256: str
    pre_backfill_crc32: int
    post_backfill_main_sha256: str | None
    slot_count: int
    slot_valid_mask: int
    before_only_mask: int
    load_va: int
    code_max: int
    data_va: int
    data_max: int
    state_ram_va: int
    loader_ram_va: int
    hook_slots: tuple[str, ...]
    slots: tuple[LoaderSlotSpec, ...]
    symbols: dict[str, int]
    baseline_source: str
    verified_loader_main: bool
    loader_main_sha256: str | None = None


def _parse_uint(raw: object, field_name: str) -> int:
    if isinstance(raw, bool) or raw is None:
        raise ValueError(f"Invalid {field_name}: expected integer or hex string, got {raw!r}")
    if isinstance(raw, int):
        val = raw
    elif isinstance(raw, str):
        s = raw.strip()
        if not s:
            raise ValueError(f"Invalid {field_name}: empty string")
        try:
            val = int(s, 0)
        except ValueError as exc:
            raise ValueError(f"Invalid {field_name}: cannot parse {raw!r} as integer") from exc
    else:
        raise ValueError(f"Invalid {field_name}: expected integer or hex string, got {type(raw).__name__}")
    if val < 0:
        raise ValueError(f"Invalid {field_name}: negative value {val}")
    return val


def _is_sha256_hex(raw: object) -> bool:
    if not isinstance(raw, str) or len(raw) != 64:
        return False
    return all(ch in "0123456789abcdefABCDEF" for ch in raw)


def _extract_structured_slots(doc: Mapping[str, object]) -> tuple[list[str], list[dict[str, object]]]:
    """Extract structured v3 `slots` dicts and names (rejecting flat `hook_slots` string lists)."""
    raw_slots = doc.get("slots")
    if not isinstance(raw_slots, list) or len(raw_slots) == 0:
        raise ValueError("Loader v3 manifest must provide a non-empty structured 'slots' list")
    names: list[str] = []
    structured: list[dict[str, object]] = []
    for idx, item in enumerate(raw_slots):
        if not isinstance(item, dict):
            raise ValueError(f"Loader v3 manifest slots[{idx}] must be an object (flat string list rejected)")
        sname = item.get("name")
        if not isinstance(sname, str) or not sname.strip():
            raise ValueError(f"Loader manifest slots[{idx}] missing valid 'name'")
        names.append(sname)
        structured.append(item)
    return names, structured


def _validate_structured_slots(
    doc: Mapping[str, object],
    *,
    expected_slots: tuple[LoaderSlotSpec, ...] = LOADER_HOOK_SLOTS,
    required_slots: Iterable[str] | None = None,
) -> tuple[tuple[str, ...], int, int]:
    """Strictly validate v3 structured `slots`, `slot_count`, `slot_valid_mask`, and every physical site."""
    got_names, structured = _extract_structured_slots(doc)
    expected_names = [s.name for s in expected_slots]
    expected_set = set(expected_names)
    expected_valid_mask = compute_slot_valid_mask(expected_slots)
    expected_before_only_mask = compute_before_only_mask(expected_slots)

    declared_count = doc.get("slot_count")
    if not _is_int(declared_count):
        raise ValueError(f"Loader manifest 'slot_count' must be an integer, got {declared_count!r}")
    if declared_count <= 0 or declared_count > LOADER_MAX_SLOTS:
        raise ValueError(f"Loader manifest 'slot_count' out of range: {declared_count}")
    if declared_count != len(got_names) or declared_count != len(expected_slots):
        raise ValueError(
            f"Loader manifest slot_count mismatch: declared={declared_count}, list={len(got_names)}, "
            f"expected={len(expected_slots)}"
        )

    if "slot_valid_mask" not in doc:
        raise ValueError("Loader v3 manifest missing required 'slot_valid_mask'")
    got_valid_mask = _parse_uint(doc["slot_valid_mask"], "slot_valid_mask")
    if got_valid_mask != expected_valid_mask:
        raise ValueError(
            f"Loader manifest slot_valid_mask mismatch: got {format_mask128(got_valid_mask)}, "
            f"expected {format_mask128(expected_valid_mask)}"
        )

    if "before_only_mask" not in doc:
        raise ValueError("Loader v3 manifest missing required 'before_only_mask'")
    got_before_only_mask = _parse_uint(doc["before_only_mask"], "before_only_mask")
    if got_before_only_mask != expected_before_only_mask:
        raise ValueError(
            f"Loader manifest before_only_mask mismatch: got {format_mask128(got_before_only_mask)}, "
            f"expected {format_mask128(expected_before_only_mask)}"
        )

    seen_names: set[str] = set()
    dups = [s for s in got_names if s in seen_names or seen_names.add(s)]  # type: ignore[func-returns-value]
    if dups:
        raise ValueError(f"Loader manifest has duplicate hook slot(s): {', '.join(dict.fromkeys(dups))}")
    unknown = [s for s in got_names if s not in expected_set]
    if unknown:
        raise ValueError(f"Loader manifest has unknown hook slot(s): {', '.join(unknown[:8])}")
    for idx, (got_n, exp_n) in enumerate(zip(got_names, expected_names)):
        if got_n != exp_n:
            raise ValueError(
                f"Loader manifest slots order mismatch at index #{idx}: manifest has '{got_n}', expected '{exp_n}'"
            )

    seen_ids: set[int] = set()
    seen_vas: set[int] = set()
    for idx, (entry, exp) in enumerate(zip(structured, expected_slots)):
        ctx = f"Loader manifest slots[{idx}] ('{exp.name}')"
        eid = entry.get("id")
        if not _is_int(eid) or eid != exp.id:
            raise ValueError(f"{ctx} id mismatch: got {eid!r}, expected {exp.id}")
        if eid in seen_ids:
            raise ValueError(f"Duplicate slot id {eid} in manifest")
        seen_ids.add(eid)

        for field, exp_val in (
            ("mode", exp.mode),
            ("tramp_kind", exp.tramp_kind),
            ("tramp_sym", exp.tramp_sym),
            ("orig_sym", exp.orig_sym),
        ):
            if entry.get(field) != exp_val:
                raise ValueError(f"{ctx} {field} mismatch: got {entry.get(field)!r}, expected {exp_val!r}")
        if _parse_uint(entry.get("orig_callee"), f"slots[{idx}].orig_callee") != exp.orig_callee:
            raise ValueError(f"{ctx} orig_callee mismatch")
        if exp.tramp_kind == "cond_skip":
            assert exp.skip_va is not None and exp.orig_insn is not None and exp.skip_sym is not None
            if entry.get("skip_sym") != exp.skip_sym:
                raise ValueError(f"{ctx} skip_sym mismatch")
            for ufield, uexp in (("skip_va", exp.skip_va), ("orig_insn", exp.orig_insn)):
                if _parse_uint(entry.get(ufield), f"slots[{idx}].{ufield}") != uexp:
                    raise ValueError(f"{ctx} {ufield} mismatch")

        raw_sites = entry.get("sites")
        if not isinstance(raw_sites, list) or len(raw_sites) != len(exp.sites):
            raise ValueError(f"{ctx} sites count mismatch: expected {len(exp.sites)}")
        for sidx, (gs, es) in enumerate(zip(raw_sites, exp.sites)):
            sctx = f"Loader manifest slots[{idx}].sites[{sidx}]"
            if not isinstance(gs, dict):
                raise ValueError(f"{sctx} must be an object")
            for sfield, sexp in (("hook_name", es.hook_name), ("kind", es.kind)):
                if gs.get(sfield) != sexp:
                    raise ValueError(f"{sctx} {sfield} mismatch: got {gs.get(sfield)!r}, expected {sexp!r}")
            cva = _parse_uint(gs.get("call_va"), f"slots[{idx}].sites[{sidx}].call_va")
            if cva != es.call_va:
                raise ValueError(f"{sctx} call_va mismatch: got {cva:#x}, expected {es.call_va:#x}")
            if cva in seen_vas:
                raise ValueError(f"Duplicate physical call_va {cva:#x} in loader manifest")
            seen_vas.add(cva)
            if _parse_uint(gs.get("orig_callee"), f"slots[{idx}].sites[{sidx}].orig_callee") != es.orig_callee:
                raise ValueError(f"{sctx} orig_callee mismatch")
            if es.kind == "b_cond_skip":
                assert es.skip_va is not None and es.orig_insn is not None
                for ufield, uexp in (("skip_va", es.skip_va), ("orig_insn", es.orig_insn)):
                    if _parse_uint(gs.get(ufield), f"slots[{idx}].sites[{sidx}].{ufield}") != uexp:
                        raise ValueError(f"{sctx} b_cond_skip {ufield} mismatch")

    if required_slots is not None:
        missing_req = [s for s in required_slots if s not in seen_names]
        if missing_req:
            raise ValueError(f"Loader manifest missing required hook slot(s): {', '.join(missing_req)}")

    return tuple(got_names), got_valid_mask, got_before_only_mask


def _verify_companion_loader_artifacts(
    manifest_path: Path,
    *,
    profile: str,
    capabilities: int,
    abi_version: int,
    api_size: int,
    loader_id: int,
    pre_backfill_sha256: str,
    post_backfill_main_sha256: str | None,
    load_va: int,
    hook_slots: tuple[str, ...],
    symbols: dict[str, int],
    expected_slots: tuple[LoaderSlotSpec, ...],
    loader_main_path: Path | str | None = None,
) -> tuple[str, bool, str | None]:
    """Cross-verify manifest against sibling eg2270_loader.bi & manifest.json when present."""
    if loader_main_path is not None:
        main_path = Path(loader_main_path)
        if not main_path.is_file():
            raise ValueError(f"Specified loader MAIN binary not found: {main_path}")
    else:
        candidate = manifest_path.parent / "eg2270_loader.bi"
        main_path = candidate if candidate.is_file() else None

    build_manifest_path = (main_path.parent if main_path is not None else manifest_path.parent) / "manifest.json"
    build_doc: dict[str, object] | None = None
    if build_manifest_path.is_file():
        try:
            raw_bdoc = json.loads(build_manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"Companion loader build manifest is unreadable: {build_manifest_path}: {exc}") from exc
        if isinstance(raw_bdoc, dict) and raw_bdoc.get("mode") == "loader":
            build_doc = raw_bdoc

    if build_doc is not None:
        if build_doc.get("schema_version") != LOADER_MANIFEST_SCHEMA_VERSION:
            raise ValueError(
                f"Companion manifest.json schema_version ({build_doc.get('schema_version')!r}) "
                f"disagrees with Loader v{LOADER_ABI_VERSION} schema ({LOADER_MANIFEST_SCHEMA_VERSION})"
            )
        if build_doc.get("abi_version") != abi_version:
            raise ValueError(
                f"Companion manifest.json abi_version ({build_doc.get('abi_version')!r}) "
                f"disagrees with loader_manifest.json ({abi_version})"
            )
        if build_doc.get("profile") != profile:
            raise ValueError(
                f"Companion manifest.json profile ({build_doc.get('profile')!r}) "
                f"disagrees with loader_manifest.json ({profile!r})"
            )
        b_caps = _parse_uint(build_doc.get("capabilities"), "manifest.json capabilities")
        if b_caps != capabilities:
            raise ValueError(
                f"Companion manifest.json capabilities ({b_caps:#010x}) disagrees with "
                f"loader_manifest.json ({capabilities:#010x})"
            )
        b_lid = _parse_uint(build_doc.get("loader_id"), "manifest.json loader_id")
        if b_lid != loader_id:
            raise ValueError(
                f"Companion manifest.json loader_id ({b_lid:#010x}) disagrees with "
                f"loader_manifest.json ({loader_id:#010x})"
            )
        if build_doc.get("pre_backfill_sha256") != pre_backfill_sha256:
            raise ValueError("Companion manifest.json pre_backfill_sha256 disagrees with loader_manifest.json")
        b_names, _ = _extract_structured_slots(build_doc)
        if tuple(b_names) != hook_slots:
            raise ValueError("Companion manifest.json slots disagrees with loader_manifest.json")
        b_syms = build_doc.get("symbols")
        if isinstance(b_syms, dict):
            for k, v in b_syms.items():
                b_va = _parse_uint(v, f"manifest.json symbol '{k}'")
                if k not in symbols or symbols[k] != b_va:
                    raise ValueError(
                        f"Companion manifest.json symbol '{k}' ({b_va:#x}) disagrees with loader_manifest.json"
                    )

    if main_path is None:
        src = "manifest+build_manifest" if build_doc is not None else "manifest_only"
        return src, False, None

    raw_main = main_path.read_bytes()
    if len(raw_main) != MAIN_BYTES:
        raise ValueError(f"Companion loader MAIN size mismatch: got {len(raw_main)}B, expected {MAIN_BYTES}B")
    main_sha = hashlib.sha256(raw_main).hexdigest()

    if post_backfill_main_sha256 is not None and main_sha != post_backfill_main_sha256:
        raise ValueError(
            f"Companion loader MAIN SHA-256 ({main_sha[:12]}) does not match manifest "
            f"post_backfill_main_sha256 ({post_backfill_main_sha256[:12]})"
        )

    id_va = symbols["z52_loader_id_const"]
    actual_id = struct.unpack_from("<I", raw_main, va_to_offset(id_va))[0]
    if actual_id != loader_id:
        raise ValueError(
            f"Companion loader MAIN z52_loader_id_const at {id_va:#x} is {actual_id:#010x}, "
            f"expected {loader_id:#010x}"
        )

    prof_va = symbols["z52_loader_profile_const"]
    actual_prof = struct.unpack_from("<I", raw_main, va_to_offset(prof_va))[0]
    expected_prof_id = LOADER_PROFILE_IDS[profile]
    if actual_prof != expected_prof_id:
        raise ValueError(
            f"Companion loader MAIN z52_loader_profile_const at {prof_va:#x} is {actual_prof}, "
            f"expected {expected_prof_id} ({profile})"
        )

    caps_va = symbols["z52_loader_caps_const"]
    actual_caps = struct.unpack_from("<I", raw_main, va_to_offset(caps_va))[0]
    if actual_caps != capabilities:
        raise ValueError(
            f"Companion loader MAIN z52_loader_caps_const at {caps_va:#x} is {actual_caps:#010x}, "
            f"expected {capabilities:#010x}"
        )

    bnd_off = va_to_offset(LOADER_BOUNDARY_VA)
    expected_bnd = movz(8, load_va & 0xFFFF) + movk(8, (load_va >> 16) & 0xFFFF, 16)
    if raw_main[bnd_off : bnd_off + 8] != expected_bnd:
        raise ValueError(
            f"Companion loader MAIN boundary at {LOADER_BOUNDARY_VA:#x} does not match load_va {load_va:#x}"
        )

    for hook_key, sym_name in LOADER_CORE_SERVICE_HOOKS:
        h_va = int(FW_HOOKS[hook_key][0])
        h_off = va_to_offset(h_va)
        exp_insn = branch(h_va, symbols[sym_name], link=True)
        if raw_main[h_off : h_off + 4] != exp_insn:
            raise ValueError(
                f"Companion loader MAIN core hook '{hook_key}' at {h_va:#x} does not branch to "
                f"{sym_name} ({symbols[sym_name]:#x})"
            )

    fwver_off = va_to_offset(FW_DATA.FWVER_ENTRY_PTR_VA)
    actual_fwver = struct.unpack_from("<Q", raw_main, fwver_off)[0]
    if actual_fwver != symbols["z52_fwver_entry"]:
        raise ValueError(
            f"Companion loader MAIN FWVER_ENTRY_PTR_VA is {actual_fwver:#x}, "
            f"expected z52_fwver_entry ({symbols['z52_fwver_entry']:#x})"
        )

    for slot in expected_slots:
        tsym = slot.tramp_sym
        tramp_va = symbols[tsym]
        for site in slot.sites:
            exp_insn = branch(site.call_va, tramp_va, link=site.link)
            c_off = va_to_offset(site.call_va)
            if raw_main[c_off : c_off + 4] != exp_insn:
                raise ValueError(
                    f"Companion loader MAIN slot '{slot.name}' site '{site.hook_name}' at "
                    f"{site.call_va:#x} does not branch to {tsym} ({tramp_va:#x})"
                )

    if build_doc is not None:
        if build_doc.get("eg_sha256") != main_sha:
            raise ValueError(
                f"Companion loader MAIN SHA-256 ({main_sha[:12]}) does not match manifest.json "
                f"({str(build_doc.get('eg_sha256', ''))[:12]})"
            )
        cave_used = build_doc.get("cave_used_bytes")
        if _is_int(cave_used):
            max_cave = load_va - CAVE_CODE_START
            if cave_used <= 0 or cave_used > max_cave:
                raise ValueError(f"Companion manifest.json cave_used_bytes out of range: {cave_used}")
            cave_off = va_to_offset(CAVE_CODE_START)
            blob_pre = bytearray(raw_main[cave_off : cave_off + cave_used])
            rel_id_off = id_va - CAVE_CODE_START
            if rel_id_off < 0 or rel_id_off + 4 > len(blob_pre):
                raise ValueError(f"z52_loader_id_const ({id_va:#x}) outside loader blob ({cave_used}B)")
            struct.pack_into("<I", blob_pre, rel_id_off, 0)
            calc_hash, calc_crc = compute_loader_abi_hash(
                bytes(blob_pre),
                abi_version=abi_version,
                hook_slots=expected_slots,
                api_size=api_size,
                profile=profile,
                capabilities=capabilities,
            )
            calc_id = 1 if calc_crc == 0 else calc_crc
            if calc_hash != pre_backfill_sha256 or calc_id != loader_id:
                raise ValueError(
                    f"Companion loader MAIN cave digest mismatch: computed id={calc_id:#010x} "
                    f"hash={calc_hash[:12]}, manifest has id={loader_id:#010x} hash={pre_backfill_sha256[:12]}"
                )
        return "manifest+loader_main+build_manifest", True, main_sha

    return "manifest+loader_main", True, main_sha


def verify_loader_manifest(
    loader_manifest_path: Path | str,
    *,
    expected_abi: int = LOADER_ABI_VERSION,
    expected_target: str | None = None,
    expected_profile: str | None = None,
    expected_slots: tuple[LoaderSlotSpec, ...] | None = None,
    expected_api_size: int = LOADER_API_STRUCT_SIZE,
    required_slots: Iterable[str] | None = None,
    required_symbols: Iterable[str] | None = None,
    verify_companion: bool = True,
    loader_main_path: Path | str | None = None,
    target_profile: TargetProfile | None = None,
) -> ValidatedLoaderManifest:
    """Strictly validate a resident Loader (ABI v3) manifest before building/pairing `Z52/WL.PATCH`."""
    tp = target_profile or _DEFAULT_TARGET
    tp_b = tp.budgets
    exp_target_id = expected_target if expected_target is not None else tp.id
    path = Path(loader_manifest_path)
    if not path.is_file():
        raise ValueError(
            f"Loader manifest not found: {path}. "
            "Pass --loader-manifest <path> for the flashed loader or run `python3 patch.py --build-loader`."
        )

    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Failed to parse loader manifest {path}: {exc}") from exc
    if not isinstance(doc, dict):
        raise ValueError(f"Loader manifest must be a JSON object: {path}")

    if expected_abi != LOADER_ABI_VERSION:
        raise ValueError(
            f"Unsupported expected_abi={expected_abi} (only Loader ABI v{LOADER_ABI_VERSION} is supported)"
        )
    if "abi_version" not in doc:
        raise ValueError("Loader manifest missing required 'abi_version'")
    abi_val = doc["abi_version"]
    if not _is_int(abi_val):
        raise ValueError(f"Loader manifest 'abi_version' must be an integer, got {abi_val!r}")
    if abi_val != expected_abi:
        raise ValueError(
            f"Loader manifest ABI version mismatch: manifest has v{abi_val}, expected v{expected_abi} "
            f"(only Loader v{LOADER_ABI_VERSION} is supported; reflash matching eg2270_loader.bi)"
        )

    sv = doc.get("schema_version")
    if not _is_int(sv) or sv != LOADER_MANIFEST_SCHEMA_VERSION:
        raise ValueError(
            f"Unsupported loader manifest schema_version: {sv!r} (expected {LOADER_MANIFEST_SCHEMA_VERSION})"
        )
    schema_version = sv

    raw_target = doc.get("target")
    if not isinstance(raw_target, str) or raw_target != exp_target_id:
        raise ValueError(
            f"Loader manifest target mismatch: got {raw_target!r}, expected {exp_target_id!r}"
        )
    target = raw_target

    raw_profile = doc.get("profile")
    if not isinstance(raw_profile, str) or raw_profile not in VALID_PROFILES:
        raise ValueError(
            f"Loader v3 manifest missing or invalid 'profile': got {raw_profile!r} (expected {VALID_PROFILES})"
        )
    profile = raw_profile
    if expected_profile is not None:
        if expected_profile not in VALID_PROFILES:
            raise ValueError(f"Unsupported expected_profile: {expected_profile!r}")
        if expected_profile == "release" and profile != "release":
            raise ValueError(
                f"Release build refuses non-release Loader manifest (profile={profile!r})"
            )

    if "capabilities" not in doc:
        raise ValueError("Loader v3 manifest missing required 'capabilities'")
    capabilities = _parse_uint(doc["capabilities"], "capabilities")
    expected_caps = loader_capabilities_for_profile(profile)
    if capabilities != expected_caps:
        raise ValueError(
            f"Loader manifest capabilities mismatch for profile '{profile}': "
            f"got {capabilities:#010x}, expected {expected_caps:#010x}"
        )

    resolved_expected_slots = (
        expected_slots if expected_slots is not None else slots_for_profile(profile, target=tp)
    )

    if "api_size" not in doc:
        raise ValueError("Loader v3 manifest missing required 'api_size'")
    api_size = _parse_uint(doc["api_size"], "api_size")
    if api_size != expected_api_size:
        raise ValueError(
            f"Loader manifest api_size mismatch: got {api_size}, expected {expected_api_size}"
        )

    if "loader_id" not in doc:
        raise ValueError("Loader manifest missing required 'loader_id'")
    loader_id = _parse_uint(doc["loader_id"], "loader_id")
    if loader_id == 0 or loader_id > 0xFFFFFFFF:
        raise ValueError(
            f"Loader manifest 'loader_id' must be a non-zero uint32 (1..0xFFFFFFFF), got {loader_id:#x}"
        )

    pre_sha = doc.get("pre_backfill_sha256")
    if not _is_sha256_hex(pre_sha):
        raise ValueError(f"Loader manifest 'pre_backfill_sha256' must be a 64-char hex SHA-256, got {pre_sha!r}")
    assert isinstance(pre_sha, str)

    loader_hash = doc.get("loader_hash", pre_sha)
    if not _is_sha256_hex(loader_hash) or loader_hash != pre_sha:
        raise ValueError("Loader manifest 'loader_hash' disagrees with 'pre_backfill_sha256'")
    assert isinstance(loader_hash, str)

    if "pre_backfill_crc32" not in doc:
        raise ValueError("Loader v3 manifest missing required 'pre_backfill_crc32'")
    pre_crc32 = _parse_uint(doc["pre_backfill_crc32"], "pre_backfill_crc32")
    if pre_crc32 > 0xFFFFFFFF:
        raise ValueError(f"Loader manifest 'pre_backfill_crc32' out of uint32 range: {pre_crc32:#x}")
    expected_lid_from_crc = 1 if pre_crc32 == 0 else pre_crc32
    if loader_id != expected_lid_from_crc:
        raise ValueError(
            f"Loader manifest loader_id ({loader_id:#010x}) disagrees with pre_backfill_crc32 ({pre_crc32:#010x})"
        )

    post_main_sha: str | None = None
    if "post_backfill_main_sha256" in doc and doc["post_backfill_main_sha256"] is not None:
        raw_post = doc["post_backfill_main_sha256"]
        if not _is_sha256_hex(raw_post):
            raise ValueError(
                f"Loader manifest 'post_backfill_main_sha256' must be a 64-char hex SHA-256, got {raw_post!r}"
            )
        assert isinstance(raw_post, str)
        post_main_sha = raw_post

    fixed_vas: dict[str, int] = {}
    for field, expected_va in (
        ("load_va", tp_b.wl_load_va),
        ("data_va", tp_b.wl_data_va),
        ("state_ram_va", tp_b.state_ram_va),
        ("loader_ram_va", tp_b.loader_ram_va),
    ):
        if field not in doc:
            raise ValueError(f"Loader v3 manifest missing required '{field}'")
        val = _parse_uint(doc[field], field)
        if val != expected_va:
            raise ValueError(f"Loader manifest {field} out of bounds: got {val:#x}, expected {expected_va:#x}")
        fixed_vas[field] = val
    load_va = fixed_vas["load_va"]
    data_va = fixed_vas["data_va"]
    state_ram_va = fixed_vas["state_ram_va"]
    loader_ram_va = fixed_vas["loader_ram_va"]

    if "code_max" not in doc:
        raise ValueError("Loader v3 manifest missing required 'code_max'")
    code_max = _parse_uint(doc["code_max"], "code_max")
    if code_max == 0 or code_max > tp_b.wl_code_max or (code_max & 3) != 0 or load_va + code_max > tp_b.wl_load_va + tp_b.wl_code_max:
        raise ValueError(f"Loader manifest code_max out of bounds: got {code_max:#x} (allowed 4..{tp_b.wl_code_max:#x})")

    if "data_max" not in doc:
        raise ValueError("Loader v3 manifest missing required 'data_max'")
    data_max = _parse_uint(doc["data_max"], "data_max")
    if data_max == 0 or data_max > tp_b.wl_data_max or (data_max & 3) != 0:
        raise ValueError(f"Loader manifest data_max out of bounds: got {data_max:#x} (allowed 4..{tp_b.wl_data_max:#x})")

    hook_slots, slot_valid_mask, before_only_mask = _validate_structured_slots(
        doc,
        expected_slots=resolved_expected_slots,
        required_slots=required_slots,
    )

    raw_syms = doc.get("symbols")
    if not isinstance(raw_syms, dict) or len(raw_syms) == 0:
        raise ValueError("Loader manifest missing required non-empty 'symbols' dictionary")

    if tp is _DEFAULT_TARGET:
        rom_text_start, rom_text_end = ROM_TEXT_VA, ROM_TEXT_END_VA
    else:
        rom_text_start, rom_text_end = tp_b.rom_text_base, tp_b.rom_text_limit

    parsed_syms: dict[str, int] = {}
    for sym_name, raw_va in raw_syms.items():
        if not isinstance(sym_name, str) or not sym_name.isidentifier():
            raise ValueError(f"Loader manifest 'symbols' has invalid symbol name: {sym_name!r}")
        va = _parse_uint(raw_va, f"symbols['{sym_name}']")
        if va == 0 or (va & 3) != 0:
            raise ValueError(f"Loader manifest symbol '{sym_name}' has invalid/unaligned address: {va:#x}")
        if sym_name.startswith("z52_"):
            if not (tp_b.cave_code_start <= va < tp_b.wl_load_va):
                raise ValueError(
                    f"Loader manifest symbol '{sym_name}' ({va:#x}) outside resident loader cave "
                    f"[{tp_b.cave_code_start:#x}, {tp_b.wl_load_va:#x})"
                )
        elif sym_name.startswith("fw_") and sym_name in tp.fw_funcs:
            if va != tp.fw_funcs[sym_name]:
                raise ValueError(
                    f"Loader manifest FW symbol '{sym_name}' tampered: got {va:#x}, expected {tp.fw_funcs[sym_name]:#x}"
                )
        elif not (rom_text_start <= va < rom_text_end):
            raise ValueError(
                f"Loader manifest symbol '{sym_name}' ({va:#x}) outside ROM .text [{rom_text_start:#x}, {rom_text_end:#x})"
            )
        parsed_syms[sym_name] = va

    assert_resident_symbols_clean(parsed_syms)

    needed_syms: list[str] = list(REQUIRED_LOADER_SYMBOLS)
    for slot in resolved_expected_slots:
        if slot.tramp_sym not in needed_syms:
            needed_syms.append(slot.tramp_sym)
    if required_symbols is not None:
        for extra in required_symbols:
            if extra not in needed_syms:
                needed_syms.append(extra)

    missing_syms = [s for s in needed_syms if s not in parsed_syms]
    if missing_syms:
        suffix = ", ..." if len(missing_syms) > 8 else ""
        raise ValueError(
            f"Loader manifest missing required exported symbol(s): {', '.join(missing_syms[:8])}{suffix}"
        )

    baseline_source = "manifest_only"
    verified_loader_main = False
    loader_main_sha256: str | None = None
    if verify_companion:
        baseline_source, verified_loader_main, loader_main_sha256 = _verify_companion_loader_artifacts(
            path,
            profile=profile,
            capabilities=capabilities,
            abi_version=abi_val,
            api_size=api_size,
            loader_id=loader_id,
            pre_backfill_sha256=pre_sha,
            post_backfill_main_sha256=post_main_sha,
            load_va=load_va,
            hook_slots=hook_slots,
            symbols=parsed_syms,
            expected_slots=resolved_expected_slots,
            loader_main_path=loader_main_path,
        )

    return ValidatedLoaderManifest(
        manifest_path=path.resolve(),
        schema_version=schema_version,
        target=target,
        profile=profile,
        capabilities=capabilities,
        abi_version=abi_val,
        api_size=api_size,
        loader_id=loader_id,
        loader_hash=loader_hash,
        pre_backfill_sha256=pre_sha,
        pre_backfill_crc32=pre_crc32,
        post_backfill_main_sha256=post_main_sha,
        slot_count=len(hook_slots),
        slot_valid_mask=slot_valid_mask,
        before_only_mask=before_only_mask,
        load_va=load_va,
        code_max=code_max,
        data_va=data_va,
        data_max=data_max,
        state_ram_va=state_ram_va,
        loader_ram_va=loader_ram_va,
        hook_slots=hook_slots,
        slots=resolved_expected_slots,
        symbols=parsed_syms,
        baseline_source=baseline_source,
        verified_loader_main=verified_loader_main,
        loader_main_sha256=loader_main_sha256,
    )


def verify_wl_patch_against_manifest(
    patch_bytes: bytes,
    manifest: ValidatedLoaderManifest,
    *,
    max_code_size: int | None = None,
    max_data_size: int | None = None,
) -> WlPatchHeader:
    """Verify staged `WL.PATCH` header, CRC32, bounds, and pairing against a validated loader manifest."""
    eff_code_cap = min(manifest.code_max, WL_EFFECTIVE_CODE_MAX if max_code_size is None else max_code_size)
    eff_data_cap = min(WL_DATA_SAFE_LIMIT if max_data_size is None else max_data_size, manifest.data_max)
    return validate_wl_patch(
        patch_bytes,
        expected_abi=manifest.abi_version,
        expected_loader_id=manifest.loader_id,
        expected_load_va=manifest.load_va,
        expected_data_va=manifest.data_va,
        max_code_size=eff_code_cap,
        max_data_size=eff_data_cap,
        max_file_size=min(WL_FILE_MAX, eff_code_cap),
    )


def compute_loader_abi_hash(
    loader_bytes: bytes,
    *,
    abi_version: int = LOADER_ABI_VERSION,
    hook_slots: tuple[LoaderSlotSpec, ...] | None = None,
    api_size: int = LOADER_API_STRUCT_SIZE,
    target: str = LOADER_TARGET,
    profile: str = DEFAULT_PROFILE,
    capabilities: int | None = None,
) -> tuple[str, int]:
    """Return (pre_backfill_sha256, pre_backfill_crc32) for the resident loader ABI + profile + binary."""
    resolved_slots = slots_for_profile(profile) if hook_slots is None else hook_slots
    caps = loader_capabilities_for_profile(profile) if capabilities is None else capabilities
    valid_mask = compute_slot_valid_mask(resolved_slots)
    before_only_mask = compute_before_only_mask(resolved_slots)
    meta = json.dumps(
        {
            "target": target,
            "profile": profile,
            "capabilities": f"{caps:#010x}",
            "abi_version": abi_version,
            "api_size": api_size,
            "slot_valid_mask": format_mask128(valid_mask),
            "before_only_mask": format_mask128(before_only_mask),
            "slots": [s.to_manifest_dict() for s in resolved_slots],
        },
        sort_keys=True,
    ).encode("utf-8")
    h = hashlib.sha256()
    h.update(meta)
    h.update(loader_bytes)
    sha_hex = h.hexdigest()
    crc32_val = binascii.crc32(meta + loader_bytes) & 0xFFFFFFFF
    return sha_hex, crc32_val


def write_loader_manifest(
    manifest_path: Path,
    *,
    loader_hash: str,
    loader_id: int,
    abi_version: int = LOADER_ABI_VERSION,
    api_size: int = LOADER_API_STRUCT_SIZE,
    hook_slots: tuple[LoaderSlotSpec, ...] | None = None,
    target: str | None = None,
    profile: str = DEFAULT_PROFILE,
    capabilities: int | None = None,
    state_ram_va: int | None = None,
    loader_ram_va: int | None = None,
    loader_symbols: dict[str, str] | dict[str, int] | None = None,
    pre_backfill_crc32: int | None = None,
    post_backfill_main_sha256: str | None = None,
    target_profile: TargetProfile | None = None,
) -> dict[str, object]:
    """Persist structured Loader (ABI v3) manifest so future builds know if reflash is needed."""
    tp = target_profile or _DEFAULT_TARGET
    tp_b = tp.budgets
    target_id = target if target is not None else tp.id
    resolved_slots = slots_for_profile(profile, target=tp) if hook_slots is None else hook_slots
    caps = loader_capabilities_for_profile(profile) if capabilities is None else capabilities
    valid_mask = compute_slot_valid_mask(resolved_slots)
    before_only_mask = compute_before_only_mask(resolved_slots)
    crc_val = loader_id if pre_backfill_crc32 is None else pre_backfill_crc32
    s_ram_va = tp_b.state_ram_va if state_ram_va is None else state_ram_va
    l_ram_va = tp_b.loader_ram_va if loader_ram_va is None else loader_ram_va
    doc: dict[str, object] = {
        "schema_version": LOADER_MANIFEST_SCHEMA_VERSION,
        "target": target_id,
        "profile": profile,
        "capabilities": f"{caps:#010x}",
        "abi_version": abi_version,
        "api_size": api_size,
        "loader_id": f"{loader_id:#010x}",
        "loader_hash": loader_hash,
        "pre_backfill_sha256": loader_hash,
        "pre_backfill_crc32": f"{crc_val:#010x}",
        "post_backfill_main_sha256": post_backfill_main_sha256,
        "slot_count": len(resolved_slots),
        "max_slots": LOADER_MAX_SLOTS,
        "physical_site_count": sum(len(s.sites) for s in resolved_slots),
        "slot_valid_mask": format_mask128(valid_mask),
        "before_only_mask": format_mask128(before_only_mask),
        "load_va": f"{tp_b.wl_load_va:#010x}",
        "code_max": f"{tp_b.wl_code_max:#x}",
        "data_va": f"{tp_b.wl_data_va:#012x}",
        "data_max": f"{tp_b.wl_data_max:#x}",
        "state_ram_va": f"{s_ram_va:#012x}",
        "loader_ram_va": f"{l_ram_va:#012x}",
        "slots": [s.to_manifest_dict() for s in resolved_slots],
    }
    if loader_symbols is not None:
        doc["symbols"] = {
            k: (v if isinstance(v, str) else hex(v))
            for k, v in sorted(loader_symbols.items())
        }
    atomic_write_bytes(manifest_path, (json.dumps(doc, indent=2) + "\n").encode("utf-8"))
    return doc


def _reflash_banner(header: str, *steps: str) -> str:
    bar = "=" * 72
    return "\n".join([bar, header, *steps, bar])


def check_loader_reflash_needed(
    loader_manifest_path: Path | str,
    current_loader_hash: str,
    *,
    current_abi_version: int = LOADER_ABI_VERSION,
    current_api_size: int = LOADER_API_STRUCT_SIZE,
    expected_target: str = LOADER_TARGET,
    expected_profile: str = DEFAULT_PROFILE,
    expected_slots: tuple[LoaderSlotSpec, ...] | None = None,
    required_slots: list[str] | tuple[str, ...] | None = None,
) -> tuple[bool, str]:
    """Compare current Loader ABI/profile/hash/structured-slots against a flashed loader manifest."""
    reflash_steps = (
        "  1) REFLASH eg2270_loader.bi (Z5_2_0120_loader.bin) on your camera.",
        "  2) Copy the new SD/Z52/WL.PATCH to your SD card.",
    )
    path = Path(loader_manifest_path)
    if not path.exists():
        return True, _reflash_banner(
            "[ACTION REQUIRED] No flashed loader manifest found.",
            "  1) Flash eg2270_loader.bi (Z5_2_0120_loader.bin) ONCE.",
            "  2) Copy SD/Z52/WL.PATCH to your SD card.",
        )

    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return True, _reflash_banner(f"[ACTION REQUIRED] Resident loader manifest unreadable: {exc}", *reflash_steps)

    if not isinstance(doc, dict):
        return True, _reflash_banner("[ACTION REQUIRED] Resident loader manifest is not a JSON object.", *reflash_steps)

    reasons: list[str] = []
    if doc.get("target") != expected_target:
        reasons.append(f"target mismatch ({doc.get('target')!r} != {expected_target!r})")
    if doc.get("profile") != expected_profile:
        reasons.append(f"profile changed ({doc.get('profile')!r} -> {expected_profile!r})")

    raw_abi = doc.get("abi_version", -1)
    if not _is_int(raw_abi):
        reasons.append(f"invalid ABI version ({raw_abi!r})")
    elif raw_abi != current_abi_version:
        reasons.append(f"ABI version changed (v{raw_abi} -> v{current_abi_version})")

    if doc.get("schema_version") != LOADER_MANIFEST_SCHEMA_VERSION:
        reasons.append(f"manifest schema changed ({doc.get('schema_version')!r} -> {LOADER_MANIFEST_SCHEMA_VERSION})")
    if doc.get("api_size") != current_api_size:
        reasons.append(f"api_size changed ({doc.get('api_size')!r} -> {current_api_size})")

    try:
        prev_lid = _parse_uint(doc.get("loader_id"), "loader_id")
        if prev_lid == 0 or prev_lid > 0xFFFFFFFF:
            reasons.append(f"invalid loader_id ({prev_lid:#x})")
    except ValueError as exc:
        reasons.append(str(exc))

    prev_hash = str(doc.get("pre_backfill_sha256", ""))
    if prev_hash != current_loader_hash:
        reasons.append(f"loader hash changed ({prev_hash[:12]} -> {current_loader_hash[:12]})")

    resolved_slots = expected_slots if expected_slots is not None else slots_for_profile(expected_profile)
    try:
        slot_names, _vm, _bom = _validate_structured_slots(
            doc, expected_slots=resolved_slots, required_slots=None
        )
        if required_slots:
            missing = [s for s in required_slots if s not in slot_names]
            if missing:
                reasons.append(f"missing trampoline slot(s): {', '.join(missing)}")
    except ValueError as exc:
        reasons.append(str(exc))

    if reasons:
        return True, _reflash_banner(f"[ACTION REQUIRED] Resident loader CHANGED: {'; '.join(reasons)}", *reflash_steps)

    return False, _reflash_banner(
        f"[OK] Resident loader UNCHANGED (ABI v{current_abi_version}, profile={expected_profile}, hash {current_loader_hash[:12]}).",
        "  -> ONLY copy SD/Z52/WL.PATCH to your SD card. NO firmware reflash needed!",
    )
