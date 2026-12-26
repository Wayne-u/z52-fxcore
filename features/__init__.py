"""Feature registry, canonical FEATURE_ORDER, presets, and conflict-checked dependency resolver."""
from __future__ import annotations

from z52patch.builder import Feature

from .audio.shutter_sound.feature import ShutterSoundFeature
from .core.gate.feature import GateFeature
from .core.ui_zh.feature import UiZhFeature
from .debug.observer.feature import ObserverFeature
from .debug.ptp_debug.feature import PtpDebugFeature
from .display.false_color.feature import FalseColorFeature
from .display.lv_scopes.feature import LvScopesFeature
from .photo.live_photo.feature import LivePhotoFeature
from .photo.photo_fx.feature import PhotoFxFeature
from .photo.photo_lut.feature import PhotoLutFeature
from .photo.raw_precapture.feature import RawPrecaptureFeature
from .video.log.feature import LogFeature
from .video.log_lut.feature import VideoLogLutFeature
from .video.nraw_opengate.feature import NrawOpengateFeature

# Canonical build order (inspired by wonder-lantern-z30 FEATURE_ORDER):
# builds with the same feature set always produce deterministic output
# regardless of CLI argument order or duplicates.
ALL_FEATURES: tuple[type[Feature], ...] = (
    GateFeature,
    LogFeature,
    FalseColorFeature,
    LvScopesFeature,
    VideoLogLutFeature,
    UiZhFeature,
    ShutterSoundFeature,
    PhotoLutFeature,
    PhotoFxFeature,
    NrawOpengateFeature,
    RawPrecaptureFeature,
    LivePhotoFeature,
    PtpDebugFeature,
    ObserverFeature,
)

FEATURE_ORDER: tuple[str, ...] = tuple(cls.name for cls in ALL_FEATURES)
REGISTRY: dict[str, type[Feature]] = {cls.name: cls for cls in ALL_FEATURES}

PRESETS: dict[str, tuple[str, ...]] = {
    "base":    ("gate",),
    "log":     ("gate", "log"),
    "default": ("gate", "log", "ui_zh"),
    "full":        ("gate", "log", "false_color", "log_lut", "ui_zh", "shutter_sound", "photo_lut", "photo_fx", "live_photo", "nraw_opengate", "raw_precapture"),
    "full_scopes": ("gate", "log", "false_color", "lv_scopes", "log_lut", "ui_zh", "shutter_sound", "photo_lut", "photo_fx", "live_photo", "nraw_opengate", "raw_precapture"),
}


def resolve_features(
    requested: list[str],
    *,
    registry: dict[str, type[Feature]] | None = None,
    feature_order: tuple[str, ...] | None = None,
) -> list[Feature]:
    """Resolve feature names with dependencies and conflict checks in deterministic order."""
    reg = registry if registry is not None else REGISTRY
    order = feature_order if feature_order is not None else tuple(reg.keys())
    order_rank = {name: i for i, name in enumerate(order)}

    # 1. Expand transitive dependencies and detect cycles / unknown features
    selected: set[str] = set()
    visiting: set[str] = set()

    def expand(name: str) -> None:
        if name in selected:
            return
        if name in visiting:
            raise ValueError(f"Circular feature dependency involving '{name}'")
        if name not in reg:
            raise ValueError(f"Unknown feature '{name}'. Available: {', '.join(reg)}")
        visiting.add(name)
        for dep in reg[name].requires:
            expand(dep)
        visiting.remove(name)
        selected.add(name)

    for name in requested:
        expand(name)

    # 2. Enforce mutual-exclusion / conflict declarations (symmetric check)
    for name in sorted(selected, key=lambda n: order_rank.get(n, len(order_rank))):
        for conflict in reg[name].conflicts:
            if conflict in selected:
                raise ValueError(f"Conflicting features selected: '{name}' conflicts with '{conflict}'")

    # 3. Topological sort with canonical FEATURE_ORDER tie-breaking
    ordered: list[str] = []
    emitted: set[str] = set()

    def emit(name: str) -> None:
        if name in emitted:
            return
        for dep in sorted(reg[name].requires, key=lambda n: order_rank.get(n, len(order_rank))):
            emit(dep)
        emitted.add(name)
        ordered.append(name)

    for name in sorted(selected, key=lambda n: order_rank.get(n, len(order_rank))):
        emit(name)

    return [reg[name]() for name in ordered]
