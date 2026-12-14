"""Feature registry, presets, and topological dependency resolver."""
from __future__ import annotations

from z52patch.builder import Feature

from .gate.feature import GateFeature
from .log.feature import LogFeature
from .ui_zh.feature import UiZhFeature

ALL_FEATURES: tuple[type[Feature], ...] = (
    GateFeature,
    LogFeature,
    UiZhFeature,
)

REGISTRY: dict[str, type[Feature]] = {cls.name: cls for cls in ALL_FEATURES}

PRESETS: dict[str, tuple[str, ...]] = {
    "base":    ("gate",),
    "log":     ("gate", "log"),
    "default": ("gate", "log", "ui_zh"),
}


def resolve_features(requested: list[str]) -> list[Feature]:
    """Resolve feature names with dependencies in deterministic topological order."""
    ordered: list[str] = []
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(name: str) -> None:
        if name in visited:
            return
        if name in visiting:
            raise ValueError(f"Circular feature dependency involving '{name}'")
        if name not in REGISTRY:
            raise ValueError(f"Unknown feature '{name}'. Available: {', '.join(REGISTRY)}")
        visiting.add(name)
        for dep in REGISTRY[name].requires:
            visit(dep)
        visiting.remove(name)
        visited.add(name)
        ordered.append(name)

    for name in requested:
        visit(name)

    return [REGISTRY[name]() for name in ordered]
