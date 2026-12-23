"""Antigravity image-generator adapter (strictly offline fail-closed in CLI mode)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from character_pixel.config import sha256_file
from character_pixel.providers.base import ProviderResult, SpriteProvider


class AntigravityImageProvider(SpriteProvider):
    """Offline-safe adapter for Antigravity image-generator subagent workflows.

    Never fabricates procedural placeholder artwork and never makes hidden network calls
    inside the offline CLI. If the raw sheet is already generated on disk, verifies it;
    otherwise fails closed with ART_GENERATION_BLOCKED and an actionable handoff payload.
    """

    name = "antigravity"

    def is_available(self) -> bool:
        # Offline Python CLI cannot directly invoke the Antigravity agent subagent tool.
        return False

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "available": False,
            "offline": True,
            "mode": "agent_subagent_handoff",
            "description": (
                "Fail-closed adapter for Antigravity image-generator subagent. "
                "Consumes pre-generated assets/raw/<id>_<state>.png files offline."
            ),
        }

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
        out = Path(output_path)
        if out.is_file():
            return ProviderResult(
                ok=True,
                status="EXISTING_GENERATED_SHEET",
                output_path=out,
                message=f"Verified pre-generated sheet {out.name}",
                metadata={"sha256": sha256_file(out)},
            )

        return ProviderResult(
            ok=False,
            status="ART_GENERATION_BLOCKED",
            output_path=None,
            message=(
                f"Cannot invoke image-generator from offline CLI for {character_id}/{state}. "
                f"Generate {out.name} ({grid}, solid {key_color}) via Antigravity image-generator "
                "using the canonical reference lock, then re-run build."
            ),
            metadata={
                "character_id": character_id,
                "state": state,
                "grid": grid,
                "key_color": key_color,
                "reference_filename": reference_path.name if reference_path else None,
                "prompt_length": len(prompt),
            },
        )
