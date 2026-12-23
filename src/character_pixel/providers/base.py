"""Abstract base interface for sprite sheet generation/handoff providers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class ProviderResult:
    ok: bool
    status: str
    output_path: Path | None = None
    message: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


class SpriteProvider(ABC):
    """Base contract for optional sprite sheet authoring providers."""

    name: str = "base"

    @abstractmethod
    def is_available(self) -> bool:
        """Return True if this provider can execute in the current local environment."""

    @abstractmethod
    def describe(self) -> dict[str, Any]:
        """Return non-secret metadata describing provider readiness."""

    @abstractmethod
    def request_sheet(
        self,
        *,
        character_id: str,
        state: str,
        grid: str,
        prompt: str,
        reference_path: Path | None,
        output_path: Path,
        key_color: str = "#00FF00",
    ) -> ProviderResult:
        """Produce a raw sprite sheet or emit a structured offline handoff artifact."""
