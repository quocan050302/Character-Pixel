"""Offline-safe sprite sheet generation provider adapters."""

from __future__ import annotations

from character_pixel.providers.antigravity_adapter import AntigravityImageProvider
from character_pixel.providers.base import (
    ENTITY_KINDS,
    FAILURE_KINDS,
    NON_RETRYABLE_FAILURE_KINDS,
    PROVIDER_MODES,
    ProviderResult,
    SpriteProvider,
    classify_failure_kind,
    compute_job_id,
)
from character_pixel.providers.manual_handoff import ManualHandoffProvider

_PROVIDERS: dict[str, type[SpriteProvider]] = {
    "manual": ManualHandoffProvider,
    "offline_manual": ManualHandoffProvider,
    "antigravity": AntigravityImageProvider,
    "agent_assisted": AntigravityImageProvider,
}

_CANONICAL_PROVIDER_NAMES: tuple[str, ...] = ("manual", "antigravity")


def list_providers() -> list[dict[str, object]]:
    return [_PROVIDERS[name]().describe() for name in _CANONICAL_PROVIDER_NAMES]


def get_provider(name: str) -> SpriteProvider:
    key = name.strip().lower()
    if key not in _PROVIDERS:
        raise ValueError(f"Unknown provider {name!r}; available: {sorted(_PROVIDERS)}")
    return _PROVIDERS[key]()


__all__ = [
    "AntigravityImageProvider",
    "ENTITY_KINDS",
    "FAILURE_KINDS",
    "ManualHandoffProvider",
    "NON_RETRYABLE_FAILURE_KINDS",
    "PROVIDER_MODES",
    "ProviderResult",
    "SpriteProvider",
    "classify_failure_kind",
    "compute_job_id",
    "get_provider",
    "list_providers",
]
