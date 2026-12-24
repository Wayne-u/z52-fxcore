"""Layer 2: Declarative typed settings validation and C accessor/table generator.

Enforces v3 Section 5.1 invariants at build time across ALL registered features
(including features not enabled in a stripped build):
  - Stable u16 key_id uniqueness and permanent retirement of deleted key IDs
  - Unique dotted key names and C identifiers
  - Valid type, range, default, encoding version, and storage scope
  - Full SNOR bit-overlap check across all 4 verified u8 host words
  - TargetProfile binding checks (works with mock targets without modifying feature code)
  - Emits pure read-only gen/z52_settings_gen.h with strongly typed inline accessors
"""
from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .builder import Feature
    from .target import TargetProfile

VALID_SETTING_TYPES: tuple[str, ...] = ("u8", "u16", "u32", "bytes")
VALID_SETTING_STORAGES: tuple[str, ...] = ("snor", "card", "session")

_INT_TYPE_MAX: dict[str, int] = {
    "u8": 0xFF,
    "u16": 0xFFFF,
    "u32": 0xFFFFFFFF,
}

_C_TYPE_ENUM: dict[str, str] = {
    "u8": "Z52_SET_TYPE_U8",
    "u16": "Z52_SET_TYPE_U16",
    "u32": "Z52_SET_TYPE_U32",
    "bytes": "Z52_SET_TYPE_BYTES",
}

_C_STORAGE_ENUM: dict[str, str] = {
    "snor": "Z52_SET_STORAGE_SNOR",
    "card": "Z52_SET_STORAGE_CARD",
    "session": "Z52_SET_STORAGE_SESSION",
}

CARD_CFG_RAM_BYTES: int = 2048
CARD_CFG_RAM_ALIGN: int = 64


@dataclass(frozen=True)
class SettingSpec:
    """Declarative typed setting key owned by a Feature."""

    key_id: int
    key: str
    c_name: str
    value_type: str
    storage: str
    default: int | bytes = 0
    min_val: int = 0
    max_val: int = 0
    max_len: int = 0
    encoding_version: int = 1
    snor_bias: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.key_id, int) or isinstance(self.key_id, bool) or not (1 <= self.key_id <= 0xFFFF):
            raise ValueError(f"SettingSpec '{self.key}' key_id must be in 1..65535, got {self.key_id!r}")
        if not isinstance(self.key, str) or not self.key.strip():
            raise ValueError(f"SettingSpec key must be non-empty, got {self.key!r}")
        if not isinstance(self.c_name, str) or not self.c_name.isidentifier():
            raise ValueError(f"SettingSpec '{self.key}' c_name must be a valid C identifier, got {self.c_name!r}")
        if self.value_type not in VALID_SETTING_TYPES:
            raise ValueError(
                f"SettingSpec '{self.key}' invalid value_type {self.value_type!r} "
                f"(expected {VALID_SETTING_TYPES})"
            )
        if self.storage not in VALID_SETTING_STORAGES:
            raise ValueError(
                f"SettingSpec '{self.key}' invalid storage {self.storage!r} "
                f"(expected {VALID_SETTING_STORAGES})"
            )
        if not isinstance(self.encoding_version, int) or isinstance(self.encoding_version, bool) or self.encoding_version < 1 or self.encoding_version > 0xFFFF:
            raise ValueError(f"SettingSpec '{self.key}' invalid encoding_version: {self.encoding_version!r}")
        if not isinstance(self.snor_bias, int) or isinstance(self.snor_bias, bool) or self.snor_bias < 0:
            raise ValueError(f"SettingSpec '{self.key}' snor_bias must be >= 0, got {self.snor_bias!r}")
        if self.snor_bias != 0 and self.storage != "snor":
            raise ValueError(f"SettingSpec '{self.key}' snor_bias is only valid for storage='snor'")
        if not isinstance(self.max_len, int) or isinstance(self.max_len, bool):
            raise ValueError(f"SettingSpec '{self.key}' max_len must be int, got {self.max_len!r}")
        if not isinstance(self.min_val, int) or isinstance(self.min_val, bool):
            raise ValueError(f"SettingSpec '{self.key}' min_val must be int, got {self.min_val!r}")
        if not isinstance(self.max_val, int) or isinstance(self.max_val, bool):
            raise ValueError(f"SettingSpec '{self.key}' max_val must be int, got {self.max_val!r}")

        if self.value_type == "bytes":
            if self.storage == "snor":
                raise ValueError(f"SettingSpec '{self.key}' cannot store 'bytes' in SNOR")
            if not (1 <= self.max_len <= 255):
                raise ValueError(f"SettingSpec '{self.key}' bytes max_len must be in 1..255, got {self.max_len}")
            if not isinstance(self.default, bytes):
                raise ValueError(f"SettingSpec '{self.key}' bytes default must be bytes, got {type(self.default).__name__}")
            if len(self.default) > self.max_len:
                raise ValueError(
                    f"SettingSpec '{self.key}' default length {len(self.default)} exceeds max_len {self.max_len}"
                )
        else:
            type_max = _INT_TYPE_MAX[self.value_type]
            if not isinstance(self.default, int) or isinstance(self.default, bool):
                raise ValueError(f"SettingSpec '{self.key}' integer default must be int, got {self.default!r}")
            if self.min_val < 0 or self.max_val < self.min_val or self.max_val > type_max:
                raise ValueError(
                    f"SettingSpec '{self.key}' invalid range [{self.min_val}, {self.max_val}] for {self.value_type}"
                )
            if not (self.min_val <= self.default <= self.max_val):
                raise ValueError(
                    f"SettingSpec '{self.key}' default {self.default} outside [{self.min_val}, {self.max_val}]"
                )
            if self.max_len != 0:
                raise ValueError(f"SettingSpec '{self.key}' max_len must be 0 for integer type '{self.value_type}'")


@dataclass(frozen=True)
class ResolvedSetting:
    """Target-resolved setting entry frozen into BuildPlan and emitted to gen/z52_settings_gen.h."""

    feature: str
    spec: SettingSpec
    enabled: bool = True
    snor_word: int | None = None
    snor_host_item: int | None = None
    snor_va: int | None = None
    snor_va_macro: str | None = None
    snor_shift: int | None = None
    snor_mask: int | None = None
    snor_magic: int | None = None
    snor_use_w1_api: bool = False

    def to_manifest_dict(self) -> dict[str, object]:
        d: dict[str, object] = {
            "feature": self.feature,
            "key_id": f"{self.spec.key_id:#06x}",
            "key": self.spec.key,
            "c_name": self.spec.c_name,
            "type": self.spec.value_type,
            "storage": self.spec.storage,
            "encoding_version": self.spec.encoding_version,
            "enabled": self.enabled,
        }
        if self.spec.value_type == "bytes":
            assert isinstance(self.spec.default, bytes)
            d["max_len"] = self.spec.max_len
            d["default_hex"] = self.spec.default.hex()
        else:
            d["min"] = self.spec.min_val
            d["max"] = self.spec.max_val
            d["default"] = self.spec.default
        if self.spec.snor_bias:
            d["snor_bias"] = self.spec.snor_bias
        if self.snor_word is not None:
            d["snor_word"] = self.snor_word
            d["snor_host_item"] = f"{self.snor_host_item:#06x}" if self.snor_host_item is not None else None
            d["snor_va"] = hex(self.snor_va) if self.snor_va is not None else None
            d["snor_shift"] = self.snor_shift
            d["snor_mask"] = hex(self.snor_mask) if self.snor_mask is not None else None
            d["snor_magic"] = hex(self.snor_magic) if self.snor_magic is not None else None
        return d


def _feature_settings(feat: Feature) -> tuple[SettingSpec, ...]:
    fn = getattr(feat, "settings", None)
    if fn is None:
        return ()
    raw = fn()
    if not raw:
        return ()
    out: list[SettingSpec] = []
    for item in raw:
        if not isinstance(item, SettingSpec):
            raise TypeError(
                f"Feature '{feat.name}'.settings() must yield SettingSpec instances, got {type(item).__name__}"
            )
        out.append(item)
    return tuple(out)


def collect_and_validate_settings(
    active_features: Sequence[Feature],
    *,
    all_features: Iterable[Feature] | None = None,
    target: TargetProfile,
) -> tuple[ResolvedSetting, ...]:
    """Validate ALL registered settings (including disabled features) and return enabled resolved settings.

    Validates global uniqueness of key_id/key/c_name, retired key_id protection,
    SNOR target bindings, and full per-word bit-overlap checks across all registered features.
    """
    active_by_name = {f.name: f for f in active_features}
    full_list: list[Feature] = []
    seen_feat_names: set[str] = set()

    if all_features is not None:
        for feat in all_features:
            if feat.name not in seen_feat_names:
                seen_feat_names.add(feat.name)
                full_list.append(feat)
    for feat in active_features:
        if feat.name not in seen_feat_names:
            seen_feat_names.add(feat.name)
            full_list.append(feat)

    retired_ids = target.settings_retired_key_ids
    seen_key_ids: dict[int, tuple[str, str]] = {}
    seen_keys: dict[str, str] = {}
    seen_c_names: dict[str, str] = {}
    # word_id -> {bit_index: (feature_name, key)}
    snor_bit_owners: dict[int, dict[int, tuple[str, str]]] = {}

    enabled_resolved: list[ResolvedSetting] = []

    for feat in full_list:
        is_enabled = feat.name in active_by_name
        for spec in _feature_settings(feat):
            if spec.key_id in retired_ids:
                raise ValueError(
                    f"Feature '{feat.name}' setting '{spec.key}' attempts to reuse retired key_id "
                    f"{spec.key_id:#06x} on target '{target.id}'"
                )
            if spec.key_id in seen_key_ids:
                prev_feat, prev_key = seen_key_ids[spec.key_id]
                raise ValueError(
                    f"Duplicate setting key_id {spec.key_id:#06x}: '{feat.name}:{spec.key}' "
                    f"collides with '{prev_feat}:{prev_key}'"
                )
            seen_key_ids[spec.key_id] = (feat.name, spec.key)

            if spec.key in seen_keys:
                raise ValueError(
                    f"Duplicate setting key '{spec.key}': '{feat.name}' collides with '{seen_keys[spec.key]}'"
                )
            seen_keys[spec.key] = feat.name

            if spec.c_name in seen_c_names:
                raise ValueError(
                    f"Duplicate setting c_name '{spec.c_name}': '{feat.name}' collides with '{seen_c_names[spec.c_name]}'"
                )
            seen_c_names[spec.c_name] = feat.name

            if spec.storage == "snor":
                if is_enabled:
                    target.require_capability("snor_settings", feature=feat.name)
                elif not target.has_capability("snor_settings"):
                    # Disabled SNOR feature on a mock target that intentionally omits SNOR support.
                    continue
                word_meta, slice_meta = target.require_snor_setting_binding(spec.key, feature=feat.name)
                word_id = int(slice_meta["word"])
                shift = int(slice_meta["shift"])
                mask = int(slice_meta["mask"])
                payload_bits = int(word_meta["payload_bits"])
                payload_mask = (1 << payload_bits) - 1
                if shift < 0 or mask <= 0 or ((mask << shift) & ~payload_mask) != 0:
                    raise ValueError(
                        f"SNOR setting '{feat.name}:{spec.key}' bit slice (word={word_id}, shift={shift}, "
                        f"mask={mask:#x}) exceeds {payload_bits}-bit payload on target '{target.id}'"
                    )
                max_encoded = spec.max_val + spec.snor_bias
                if max_encoded > mask:
                    raise ValueError(
                        f"SNOR setting '{feat.name}:{spec.key}' max encoded value {max_encoded} "
                        f"(max={spec.max_val}, bias={spec.snor_bias}) exceeds mask {mask:#x}"
                    )
                if spec.snor_bias > 0 and spec.min_val + spec.snor_bias == 0:
                    raise ValueError(
                        f"SNOR setting '{feat.name}:{spec.key}' with snor_bias={spec.snor_bias} "
                        f"would collide with unset sentinel 0"
                    )

                word_bits = snor_bit_owners.setdefault(word_id, {})
                shifted = mask << shift
                for bit in range(payload_bits):
                    if (shifted >> bit) & 1:
                        if bit in word_bits:
                            prev_f, prev_k = word_bits[bit]
                            raise ValueError(
                                f"SNOR bit overlap in Word {word_id} bit {bit}: "
                                f"'{feat.name}:{spec.key}' overlaps '{prev_f}:{prev_k}' "
                                f"(target '{target.id}')"
                            )
                        word_bits[bit] = (feat.name, spec.key)

                if is_enabled:
                    enabled_resolved.append(
                        ResolvedSetting(
                            feature=feat.name,
                            spec=spec,
                            enabled=True,
                            snor_word=word_id,
                            snor_host_item=int(word_meta["host_item"]),
                            snor_va=int(word_meta["va"]),
                            snor_va_macro=str(word_meta["va_macro"]),
                            snor_shift=shift,
                            snor_mask=mask,
                            snor_magic=int(word_meta["magic"]),
                            snor_use_w1_api=bool(word_meta.get("use_w1_api", False)),
                        )
                    )
            elif spec.storage == "card":
                if is_enabled:
                    target.require_capability("card_cfg", feature=feat.name)
                    enabled_resolved.append(ResolvedSetting(feature=feat.name, spec=spec, enabled=True))
            else:
                if is_enabled:
                    enabled_resolved.append(ResolvedSetting(feature=feat.name, spec=spec, enabled=True))

    enabled_resolved.sort(key=lambda r: r.spec.key_id)
    return tuple(enabled_resolved)


def generate_settings_header(
    resolved_settings: Sequence[ResolvedSetting],
    out_path: Path,
) -> Path:
    """Emit Pure-RO gen/z52_settings_gen.h from frozen BuildPlan settings."""
    card_count = sum(1 for r in resolved_settings if r.spec.storage == "card")
    snor_count = sum(1 for r in resolved_settings if r.spec.storage == "snor")

    lines: list[str] = [
        "/* Auto-generated typed settings descriptors & accessors. Do not edit. */",
        "#ifndef Z52_SETTINGS_GEN_H",
        "#define Z52_SETTINGS_GEN_H",
        "",
        '#include "z52_settings.h"',
        "",
        f"#define Z52_SETTINGS_COUNT      {len(resolved_settings)}u",
        f"#define Z52_SETTINGS_SNOR_COUNT {snor_count}u",
        f"#define Z52_SETTINGS_CARD_COUNT {card_count}u",
        "",
    ]

    if card_count > 0:
        lines.append('#include "z52_card_cfg.h"')
        lines.append("")

    for r in resolved_settings:
        s = r.spec
        up = s.c_name.upper()
        lines.append(f"/* {r.feature}: {s.key} (storage={s.storage}, type={s.value_type}) */")
        lines.append(f"#define Z52_SET_ID_{up}      {s.key_id:#06x}u")
        lines.append(f"#define Z52_SET_VER_{up}     {s.encoding_version}u")
        if s.value_type == "bytes":
            lines.append(f"#define Z52_SET_MAXLEN_{up}  {s.max_len}u")
        else:
            lines.append(f"#define Z52_SET_MIN_{up}     {s.min_val}u")
            lines.append(f"#define Z52_SET_MAX_{up}     {s.max_val}u")
            lines.append(f"#define Z52_SET_DEF_{up}     {s.default}u")
        if r.snor_word is not None:
            assert r.snor_va_macro is not None
            assert r.snor_shift is not None
            assert r.snor_mask is not None
            assert r.snor_magic is not None
            lines.append(f"#define Z52_SET_WORD_{up}    {r.snor_word}u")
            lines.append(f"#define Z52_SET_VA_{up}      {r.snor_va_macro}")
            lines.append(f"#define Z52_SET_SHIFT_{up}   {r.snor_shift}u")
            lines.append(f"#define Z52_SET_MASK_{up}    {r.snor_mask:#x}u")
            lines.append(f"#define Z52_SET_MAGIC_{up}   {r.snor_magic:#x}u")
            if s.snor_bias:
                lines.append(f"#define Z52_SET_BIAS_{up}    {s.snor_bias}u")
        lines.append("")

    # Strongly typed inline accessors per key
    for r in resolved_settings:
        s = r.spec
        cn = s.c_name
        up = cn.upper()
        if s.storage == "snor":
            assert r.snor_va_macro is not None
            assert r.snor_shift is not None
            assert r.snor_mask is not None
            assert r.snor_magic is not None
            use_w1 = "1" if r.snor_use_w1_api else "0"
            bias = s.snor_bias
            lines.extend([
                f"static inline int z52_setting_read_{cn}(uint32_t *out_val) {{",
                f"    return z52_snor_read_field_ex(",
                f"        {r.snor_va_macro}, {r.snor_shift}u, {r.snor_mask:#x}u, {r.snor_magic:#x}u,",
                f"        {s.min_val}u, {s.max_val}u, {s.default}u, {bias}u, out_val);",
                f"}}",
                f"static inline uint32_t z52_setting_get_{cn}(void) {{",
                f"    uint32_t v = {s.default}u;",
                f"    (void)z52_setting_read_{cn}(&v);",
                f"    return v;",
                f"}}",
                f"static inline int z52_setting_set_{cn}(uint32_t val) {{",
                f"    return z52_snor_write_field_ex(",
                f"        {r.snor_va_macro}, {r.snor_shift}u, {r.snor_mask:#x}u, {r.snor_magic:#x}u,",
                f"        {s.min_val}u, {s.max_val}u, {bias}u, {use_w1}, val);",
                f"}}",
                f"static inline int z52_setting_try_set_{cn}(uint32_t val) {{",
                f"    return z52_snor_try_flush_field_ex(",
                f"        {r.snor_va_macro}, {r.snor_shift}u, {r.snor_mask:#x}u, {r.snor_magic:#x}u,",
                f"        {s.min_val}u, {s.max_val}u, {bias}u, {use_w1}, val, 0);",
                f"}}",
                f"static inline int z52_setting_try_flush_{cn}(uint32_t val, int other_dirty) {{",
                f"    return z52_snor_try_flush_field_ex(",
                f"        {r.snor_va_macro}, {r.snor_shift}u, {r.snor_mask:#x}u, {r.snor_magic:#x}u,",
                f"        {s.min_val}u, {s.max_val}u, {bias}u, {use_w1}, val, other_dirty);",
                f"}}",
                f"static inline int z52_setting_try_stage_{cn}(uint32_t val, int *dirty) {{",
                f"    return z52_snor_try_stage_field_ex(",
                f"        {r.snor_va_macro}, {r.snor_shift}u, {r.snor_mask:#x}u, {r.snor_magic:#x}u,",
                f"        {s.min_val}u, {s.max_val}u, {bias}u, val, dirty);",
                f"}}",
                f"static inline uint32_t z52_setting_update_word_{cn}(uint32_t old_word, uint32_t val) {{",
                f"    if (val < {s.min_val}u || val > {s.max_val}u) return old_word;",
                f"    return z52_snor_update_word_ex(",
                f"        old_word, {r.snor_shift}u, {r.snor_mask:#x}u, {r.snor_magic:#x}u, val + {bias}u);",
                f"}}",
                f"static inline int z52_setting_extract_{cn}(uint32_t word, uint32_t *out_val) {{",
                f"    return z52_snor_extract_field_ex(",
                f"        word, {r.snor_shift}u, {r.snor_mask:#x}u, {r.snor_magic:#x}u,",
                f"        {s.min_val}u, {s.max_val}u, {s.default}u, {bias}u, out_val);",
                f"}}",
                "",
            ])
        elif s.storage == "card":
            if s.value_type == "u8":
                lines.extend([
                    f"static inline uint8_t z52_setting_get_{cn}(z52_card_cfg_ctx_t *cfg) {{",
                    f"    uint8_t v = (uint8_t){s.default}u;",
                    f"    if (z52_card_cfg_get_u8(cfg, Z52_SET_ID_{up}, &v) != Z52_CARD_CFG_OK ||",
                    f"        (uint32_t)v < {s.min_val}u || (uint32_t)v > {s.max_val}u) return (uint8_t){s.default}u;",
                    f"    return v;",
                    f"}}",
                    f"static inline int32_t z52_setting_set_{cn}(z52_card_cfg_ctx_t *cfg, uint8_t val) {{",
                    f"    if ((uint32_t)val < {s.min_val}u || (uint32_t)val > {s.max_val}u) return Z52_CARD_CFG_ERR_ARG;",
                    f"    return z52_card_cfg_set_u8(cfg, Z52_SET_ID_{up}, val);",
                    f"}}",
                    "",
                ])
            elif s.value_type == "u16":
                lines.extend([
                    f"static inline uint16_t z52_setting_get_{cn}(z52_card_cfg_ctx_t *cfg) {{",
                    f"    uint16_t v = (uint16_t){s.default}u;",
                    f"    if (z52_card_cfg_get_u16(cfg, Z52_SET_ID_{up}, &v) != Z52_CARD_CFG_OK ||",
                    f"        (uint32_t)v < {s.min_val}u || (uint32_t)v > {s.max_val}u) return (uint16_t){s.default}u;",
                    f"    return v;",
                    f"}}",
                    f"static inline int32_t z52_setting_set_{cn}(z52_card_cfg_ctx_t *cfg, uint16_t val) {{",
                    f"    if ((uint32_t)val < {s.min_val}u || (uint32_t)val > {s.max_val}u) return Z52_CARD_CFG_ERR_ARG;",
                    f"    return z52_card_cfg_set_u16(cfg, Z52_SET_ID_{up}, val);",
                    f"}}",
                    "",
                ])
            elif s.value_type == "u32":
                lines.extend([
                    f"static inline uint32_t z52_setting_get_{cn}(z52_card_cfg_ctx_t *cfg) {{",
                    f"    uint32_t v = {s.default}u;",
                    f"    if (z52_card_cfg_get_u32(cfg, Z52_SET_ID_{up}, &v) != Z52_CARD_CFG_OK ||",
                    f"        v < {s.min_val}u || v > {s.max_val}u) return {s.default}u;",
                    f"    return v;",
                    f"}}",
                    f"static inline int32_t z52_setting_set_{cn}(z52_card_cfg_ctx_t *cfg, uint32_t val) {{",
                    f"    if (val < {s.min_val}u || val > {s.max_val}u) return Z52_CARD_CFG_ERR_ARG;",
                    f"    return z52_card_cfg_set_u32(cfg, Z52_SET_ID_{up}, val);",
                    f"}}",
                    "",
                ])
            else:  # bytes
                assert isinstance(s.default, bytes)
                def_len = len(s.default)
                if def_len > 0:
                    def_elems = ", ".join(f"0x{b:02x}u" for b in s.default)
                    lines.extend([
                        f"static inline int32_t z52_setting_get_{cn}(z52_card_cfg_ctx_t *cfg, void *dst, uint32_t cap, uint32_t *out_len) {{",
                        f"    static const uint8_t k_def[{def_len}] = {{ {def_elems} }};",
                        f"    uint32_t got_len = 0u;",
                        f"    int32_t rc = z52_card_cfg_get_bytes(cfg, Z52_SET_ID_{up}, dst, cap, &got_len);",
                        f"    if (rc == Z52_CARD_CFG_OK && got_len <= {s.max_len}u) {{",
                        f"        if (out_len) *out_len = got_len;",
                        f"        return Z52_CARD_CFG_OK;",
                        f"    }}",
                        f"    if (rc == Z52_CARD_CFG_ERR_NOT_FOUND || (rc == Z52_CARD_CFG_OK && got_len > {s.max_len}u)) {{",
                        f"        if (out_len) *out_len = {def_len}u;",
                        f"        if (cap < {def_len}u) return Z52_CARD_CFG_ERR_NO_SPACE;",
                        f"        if (!dst) return Z52_CARD_CFG_ERR_ARG;",
                        f"        volatile uint8_t *d = (volatile uint8_t *)dst;",
                        f"        for (uint32_t i = 0u; i < {def_len}u; i++) d[i] = k_def[i];",
                        f"        return Z52_CARD_CFG_OK;",
                        f"    }}",
                        f"    if (out_len) *out_len = got_len;",
                        f"    return rc;",
                        f"}}",
                    ])
                else:
                    lines.extend([
                        f"static inline int32_t z52_setting_get_{cn}(z52_card_cfg_ctx_t *cfg, void *dst, uint32_t cap, uint32_t *out_len) {{",
                        f"    uint32_t got_len = 0u;",
                        f"    int32_t rc = z52_card_cfg_get_bytes(cfg, Z52_SET_ID_{up}, dst, cap, &got_len);",
                        f"    if (rc == Z52_CARD_CFG_OK && got_len <= {s.max_len}u) {{",
                        f"        if (out_len) *out_len = got_len;",
                        f"        return Z52_CARD_CFG_OK;",
                        f"    }}",
                        f"    if (rc == Z52_CARD_CFG_ERR_NOT_FOUND || (rc == Z52_CARD_CFG_OK && got_len > {s.max_len}u)) {{",
                        f"        if (out_len) *out_len = 0u;",
                        f"        return Z52_CARD_CFG_OK;",
                        f"    }}",
                        f"    if (out_len) *out_len = got_len;",
                        f"    return rc;",
                        f"}}",
                    ])
                lines.extend([
                    f"static inline int32_t z52_setting_set_{cn}(z52_card_cfg_ctx_t *cfg, const void *src, uint32_t len) {{",
                    f"    if (len > {s.max_len}u) return Z52_CARD_CFG_ERR_ARG;",
                    f"    return z52_card_cfg_set_bytes(cfg, Z52_SET_ID_{up}, src, len);",
                    f"}}",
                    "",
                ])

    # Pure read-only descriptor table (defined in z52_settings.c when Z52_SETTINGS_DEFINE_TABLE is set)
    lines.append("#ifdef Z52_SETTINGS_DEFINE_TABLE")
    if resolved_settings:
        lines.append("const z52_setting_desc_t k_z52_settings[Z52_SETTINGS_COUNT] = {")
        for r in resolved_settings:
            s = r.spec
            c_type = _C_TYPE_ENUM[s.value_type]
            c_stor = _C_STORAGE_ENUM[s.storage]
            min_v = 0 if s.value_type == "bytes" else s.min_val
            max_v = s.max_len if s.value_type == "bytes" else s.max_val
            def_v = 0 if s.value_type == "bytes" else int(s.default)
            word_va = r.snor_va_macro if r.snor_va_macro is not None else "0ULL"
            shift = r.snor_shift if r.snor_shift is not None else 0
            mask = r.snor_mask if r.snor_mask is not None else 0
            magic = r.snor_magic if r.snor_magic is not None else 0
            word_id = r.snor_word if r.snor_word is not None else 0
            flags = 1 if r.snor_use_w1_api else 0
            lines.append(
                f"    {{{s.key_id:#06x}u, {c_type}, {c_stor}, {s.encoding_version}u, "
                f"{min_v}u, {max_v}u, {def_v}u, {s.snor_bias}u, "
                f"{word_id}u, {shift}u, {mask:#x}u, {magic:#x}u, {flags}u, {word_va}}},"
            )
        lines.append("};")
        lines.append("const uint32_t k_z52_settings_count = Z52_SETTINGS_COUNT;")
    else:
        lines.append("const z52_setting_desc_t k_z52_settings[1] = {{0}};")
        lines.append("const uint32_t k_z52_settings_count = 0u;")
    lines.append("#endif /* Z52_SETTINGS_DEFINE_TABLE */")
    lines.append("")
    lines.append("#endif /* Z52_SETTINGS_GEN_H */")
    lines.append("")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines), encoding="utf-8")
    return out_path
