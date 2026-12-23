"""Offline-safe sprite sheet generation provider adapters."""

from __future__ import annotations

from character_pixel.providers.antigravity_adapter import AntigravityImageProvider
from character_pixel.providers.base import ProviderResult, SpriteProvider
from character_pixel.providers.manual_handoff import ManualHandoffProvider

_PROVIDERS: dict[str, type[SpriteProvider]] = {
    "manual": ManualHandoffProvider,
    "antigravity": AntigravityImageProvider,
}


def list_providers() -> list[dict[str, object]]:
    return [cls().describe() for cls in _PROVIDERS.values()]


def get_provider(name: str) -> SpriteProvider:
    key = name.strip().lower()
    if key not in _PROVIDERS:
        raise ValueError(f"Unknown provider {name!r}; available: {sorted(_PROVIDERS)}")
    return _PROVIDERS[key]()


__all__ = [
    "AntigravityImageProvider",
    "ManualHandoffProvider",
    "ProviderResult",
    "SpriteProvider",
    "get_provider",
    "list_providers",
]
