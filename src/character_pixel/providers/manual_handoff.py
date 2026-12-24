"""Offline manual handoff provider for artist or external tool sheet authoring."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from character_pixel.config import atomic_write_json, sha256_file
from character_pixel.providers.base import ProviderResult, SpriteProvider


class ManualHandoffProvider(SpriteProvider):
    """Generates an offline JSON handoff spec and verifies manually supplied raw sheets."""

    name = "manual"
    mode = "offline_manual"

    def is_available(self) -> bool:
        return True

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "mode": self.mode,
            "available": True,
            "offline": True,
            "direct_execution": False,
            "description": (
                "Emits structured offline prompt/grid handoff specs and verifies manually "
                "supplied local image sheets with SHA-256 checksums."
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
                status="EXISTING_LOCAL_FILE",
                output_path=out,
                message=f"Found existing raw sheet {out.name}",
                metadata={"sha256": sha256_file(out), "mode": self.mode},
            )

        spec_path = out.with_suffix(".handoff.json")
        payload: dict[str, Any] = {
            "provider": self.name,
            "mode": self.mode,
            "character_id": character_id,
            "state": state,
            "grid": grid,
            "key_color": key_color,
            "target_filename": out.name,
            "reference_filename": reference_path.name if reference_path else None,
            "prompt": prompt,
            "instructions": (
                f"Author a {grid} pixel-art sprite sheet on a solid flat {key_color} background "
                f"and save it as {out.name}, then run `character-pixel factory import-result` or `build`."
            ),
        }
        atomic_write_json(spec_path, payload, sort_keys=True)
        return ProviderResult(
            ok=False,
            status="MANUAL_HANDOFF_REQUIRED",
            output_path=spec_path,
            message=f"Wrote offline handoff spec to {spec_path.name}; place authored PNG at {out.name}.",
            metadata={"handoff_spec": spec_path.name, "mode": self.mode},
        )
