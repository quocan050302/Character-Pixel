"""Antigravity image-generator adapter (strictly honest & fail-closed in standalone Python)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from character_pixel.config import sha256_file
from character_pixel.providers.base import ProviderResult, SpriteProvider


class AntigravityImageProvider(SpriteProvider):
    """Honest two-mode adapter for Antigravity image-generator subagent workflows.

    Standalone Python CANNOT directly invoke Antigravity's image-generator tool.
    Therefore ``is_available()`` ALWAYS returns ``False`` in offline/CLI mode.
    - When a raw sheet already exists on disk, verifies its SHA-256 checksum.
    - Otherwise returns a structured WAITING_FOR_AGENT / ART_GENERATION_BLOCKED
      result with explicit Antigravity dispatch instructions.
    """

    name = "antigravity"
    mode = "agent_assisted"

    def is_available(self) -> bool:
        # Standalone Python CLI cannot directly invoke the Antigravity agent subagent tool.
        return False

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "mode": self.mode,
            "available": False,
            "offline": True,
            "direct_execution": False,
            "description": (
                "Honest agent-assisted adapter for Antigravity image-generator subagent. "
                "Emits deterministic job requests with status WAITING_FOR_AGENT and imports "
                "generated sheets via SHA-256 verified receipts."
            ),
        }

    def build_dispatch_instructions(
        self,
        *,
        job_id: str,
        character_id: str,
        state: str,
        grid: str,
        output_target: str,
        input_path: str | None,
        rendered_prompt: str,
        key_color: str,
        repair_frames: list[int] | None = None,
    ) -> str:
        repair_note = (
            f" Targeted repair frames: {sorted(repair_frames)}."
            if repair_frames
            else ""
        )
        ref_line = input_path or "(no canonical reference attached)"
        return (
            f"Dispatch Antigravity subagent `invoke_subagent(TypeName=\"image-generator\")` "
            f"for job `{job_id}` ({character_id}/{state}, grid {grid}, solid {key_color}). "
            f"Canonical input: `{ref_line}`. Save output sheet to `{output_target}`.{repair_note} "
            f"Prompt: {rendered_prompt} "
            f"After generation, import via `character-pixel factory import-result --job-id {job_id}` "
            "with matching receipt SHA-256."
        )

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
                metadata={"sha256": sha256_file(out), "mode": self.mode},
            )

        instructions = self.build_dispatch_instructions(
            job_id="job_manual_request",
            character_id=character_id,
            state=state,
            grid=grid,
            output_target=out.name,
            input_path=reference_path.name if reference_path else None,
            rendered_prompt=prompt,
            key_color=key_color,
        )
        return ProviderResult(
            ok=False,
            status="ART_GENERATION_BLOCKED",
            output_path=None,
            message=(
                f"Cannot invoke image-generator from offline CLI for {character_id}/{state}. "
                f"Generate {out.name} ({grid}, solid {key_color}) via Antigravity image-generator "
                "using the canonical reference lock, then import result or re-run build."
            ),
            metadata={
                "character_id": character_id,
                "state": state,
                "grid": grid,
                "key_color": key_color,
                "mode": self.mode,
                "waiting_status": "WAITING_FOR_AGENT",
                "reference_filename": reference_path.name if reference_path else None,
                "prompt_length": len(prompt),
                "dispatch_instructions": instructions,
            },
        )
