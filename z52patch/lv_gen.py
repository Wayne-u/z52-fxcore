"""Layer 2: Declarative LiveView pipeline resource ownership & arbitration validator.

Features declare their LiveView hardware/buffer usage via ``Feature.lv_requests()``.
At build planning time (``plan_build()``), this module validates:
  - valid stages, access modes, resources, and shoot modes;
  - stage/access invariants (e.g. ``read_only_analysis`` is strictly ``read_only``);
  - per-stage single-writer / priority-arbitration rules: at most one unarbitrated
    writer may own an overlapping buffer or hardware block in the same stage and
    shoot mode; multiple writers sharing a mutable resource MUST declare distinct
    priorities AND explicit ``arbitration="exclusive_priority"``;
  - deterministic ordering between read-only observers and writers in the same stage.

Reserved interfaces (``read_only_analysis`` and ``display_geometry``) are modeled and
validated here without prematurely implementing scopes or anamorphic desqueeze.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .builder import Feature

LV_STAGES: tuple[str, ...] = (
    "isp_mipu_lv",
    "read_only_analysis",
    "pre_display_pixel",
    "disp_va",
    "display_geometry",
)
_STAGE_RANK: dict[str, int] = {stage: idx for idx, stage in enumerate(LV_STAGES)}

LV_ACCESS_MODES: tuple[str, ...] = ("read_only", "read_write", "hw_config")
LV_SHOOT_MODES: tuple[str, ...] = ("photo", "video")
LV_ARBITRATION_MODES: tuple[str, ...] = ("single_writer", "exclusive_priority", "read_only")

LV_STAGE_RULES: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "isp_mipu_lv": (("hw_config",), ("mipu_lv_hw",)),
    "read_only_analysis": (("read_only",), ("lv_yuv_buf", "lv_y_buf")),
    "pre_display_pixel": (("read_write", "read_only"), ("lv_yuv_buf", "lv_y_buf")),
    "disp_va": (("hw_config",), ("disp_va_m1", "disp_va_m0")),
    "display_geometry": (("hw_config",), ("disp_geom_hw",)),
}

LV_RESOURCES: tuple[str, ...] = (
    "lv_yuv_buf",
    "lv_y_buf",
    "mipu_lv_hw",
    "disp_va_m1",
    "disp_va_m0",
    "disp_geom_hw",
)


def resources_overlap(res_a: str, res_b: str) -> bool:
    """Return True if two LiveView resources refer to overlapping buffers or HW blocks."""
    if res_a == res_b:
        return True
    return {res_a, res_b} == {"lv_yuv_buf", "lv_y_buf"}


@dataclass(frozen=True)
class LvPipeRequest:
    """Declarative LiveView pipeline stage & resource ownership request."""

    stage: str
    access: str
    resource: str
    shoot_modes: tuple[str, ...]
    priority: int = 50
    arbitration: str = "single_writer"
    callback_fn: str = ""
    purpose: str = ""


@dataclass(frozen=True)
class ResolvedLvRequest:
    """Validated, deterministically ordered LiveView pipeline binding."""

    feature: str
    stage: str
    access: str
    resource: str
    shoot_modes: tuple[str, ...]
    priority: int
    arbitration: str
    callback_fn: str
    purpose: str

    def to_manifest_dict(self) -> dict[str, object]:
        d: dict[str, object] = {
            "feature": self.feature,
            "stage": self.stage,
            "access": self.access,
            "resource": self.resource,
            "shoot_modes": list(self.shoot_modes),
            "priority": self.priority,
            "arbitration": self.arbitration,
        }
        if self.callback_fn:
            d["callback_fn"] = self.callback_fn
        if self.purpose:
            d["purpose"] = self.purpose
        return d


def _validate_single_request(feature_name: str, req: LvPipeRequest) -> ResolvedLvRequest:
    if not isinstance(req, LvPipeRequest):
        raise ValueError(f"Feature '{feature_name}' returned non-LvPipeRequest item: {req!r}")
    if req.stage not in LV_STAGE_RULES:
        raise ValueError(
            f"Feature '{feature_name}' declared unknown LV stage {req.stage!r} "
            f"(expected one of {LV_STAGES})"
        )
    allowed_access, allowed_resources = LV_STAGE_RULES[req.stage]
    if req.access not in LV_ACCESS_MODES:
        raise ValueError(
            f"Feature '{feature_name}' declared unknown LV access {req.access!r} "
            f"(expected one of {LV_ACCESS_MODES})"
        )
    if req.access not in allowed_access:
        raise ValueError(
            f"Feature '{feature_name}' LV stage '{req.stage}' does not allow access '{req.access}' "
            f"(allowed: {allowed_access})"
        )
    if req.resource not in LV_RESOURCES or req.resource not in allowed_resources:
        raise ValueError(
            f"Feature '{feature_name}' LV stage '{req.stage}' does not allow resource '{req.resource}' "
            f"(allowed: {allowed_resources})"
        )
    if not req.shoot_modes:
        raise ValueError(f"Feature '{feature_name}' LV request on '{req.stage}/{req.resource}' has empty shoot_modes")
    norm_modes: list[str] = []
    for sm in req.shoot_modes:
        if sm not in LV_SHOOT_MODES:
            raise ValueError(
                f"Feature '{feature_name}' declared unknown LV shoot_mode {sm!r} "
                f"(expected subset of {LV_SHOOT_MODES})"
            )
        if sm not in norm_modes:
            norm_modes.append(sm)
    # Canonicalize mode order ("photo", "video")
    canon_modes = tuple(m for m in LV_SHOOT_MODES if m in norm_modes)
    if not isinstance(req.priority, int) or isinstance(req.priority, bool) or req.priority < 0:
        raise ValueError(
            f"Feature '{feature_name}' LV request priority must be a non-negative int (got {req.priority!r})"
        )
    arb = req.arbitration
    if req.access == "read_only" and arb == "single_writer":
        arb = "read_only"
    if arb not in LV_ARBITRATION_MODES:
        raise ValueError(
            f"Feature '{feature_name}' declared unknown LV arbitration {arb!r} "
            f"(expected one of {LV_ARBITRATION_MODES})"
        )
    if req.access == "read_only" and arb != "read_only":
        raise ValueError(
            f"Feature '{feature_name}' read_only LV request must use arbitration='read_only' (got {arb!r})"
        )
    if req.access != "read_only" and arb == "read_only":
        raise ValueError(
            f"Feature '{feature_name}' mutable LV request ({req.access}) cannot use arbitration='read_only'"
        )
    return ResolvedLvRequest(
        feature=feature_name,
        stage=req.stage,
        access=req.access,
        resource=req.resource,
        shoot_modes=canon_modes,
        priority=req.priority,
        arbitration=arb,
        callback_fn=str(req.callback_fn).strip(),
        purpose=str(req.purpose).strip(),
    )


def collect_and_validate_lv_pipeline(features: Iterable[Feature]) -> tuple[ResolvedLvRequest, ...]:
    """Collect, validate, check writer/ordering conflicts, and sort LV pipeline declarations."""
    collected: list[ResolvedLvRequest] = []
    seen_exact: set[tuple[str, str, str, tuple[str, ...]]] = set()

    for feat in features:
        fn = getattr(feat, "lv_requests", None)
        if fn is None:
            continue
        for raw_req in fn():
            resolved = _validate_single_request(feat.name, raw_req)
            dup_key = (resolved.feature, resolved.stage, resolved.resource, resolved.shoot_modes)
            if dup_key in seen_exact:
                raise ValueError(
                    f"Duplicate LV pipeline request from feature '{resolved.feature}' on "
                    f"{resolved.stage}/{resolved.resource} ({resolved.shoot_modes})"
                )
            seen_exact.add(dup_key)
            collected.append(resolved)

    # Validate per-stage, per-shoot-mode resource conflicts and read/write ordering
    n = len(collected)
    for i in range(n):
        a = collected[i]
        for j in range(i + 1, n):
            b = collected[j]
            if a.stage != b.stage:
                continue
            shared_modes = tuple(m for m in LV_SHOOT_MODES if m in a.shoot_modes and m in b.shoot_modes)
            if not shared_modes:
                continue
            if not resources_overlap(a.resource, b.resource):
                continue

            a_mut = a.access in ("read_write", "hw_config")
            b_mut = b.access in ("read_write", "hw_config")

            if a_mut and b_mut:
                if a.arbitration != "exclusive_priority" or b.arbitration != "exclusive_priority":
                    raise ValueError(
                        f"LiveView stage '{a.stage}' conflict on {a.resource}/{b.resource} "
                        f"in shoot_mode(s) {shared_modes}: '{a.feature}' ({a.arbitration}) and "
                        f"'{b.feature}' ({b.arbitration}) both mutate overlapping resources without "
                        "explicit 'exclusive_priority' arbitration"
                    )
                if a.priority == b.priority:
                    raise ValueError(
                        f"LiveView stage '{a.stage}' priority tie ({a.priority}) on "
                        f"{a.resource}/{b.resource} in shoot_mode(s) {shared_modes} between "
                        f"'{a.feature}' and '{b.feature}'"
                    )
            elif a_mut != b_mut:
                # Read-only observer + writer in the same stage must have strict before/after ordering
                if a.priority == b.priority:
                    raise ValueError(
                        f"LiveView stage '{a.stage}' ambiguous read/write ordering (priority={a.priority}) "
                        f"on {a.resource}/{b.resource} in shoot_mode(s) {shared_modes} between "
                        f"'{a.feature}' ({a.access}) and '{b.feature}' ({b.access})"
                    )

    collected.sort(
        key=lambda r: (
            _STAGE_RANK[r.stage],
            r.shoot_modes,
            r.priority,
            r.feature,
            r.resource,
        )
    )
    return tuple(collected)
