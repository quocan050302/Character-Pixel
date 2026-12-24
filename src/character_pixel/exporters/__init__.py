"""Engine exporters for Character-Pixel sprite bundles."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from character_pixel.exporters.generic import export_generic
from character_pixel.exporters.roblox import export_roblox

SUPPORTED_TARGETS = ("generic", "roblox")


def export_bundle(
    bundle_dir: Path,
    target: str,
    out_dir: Path,
    allow_aliases: bool = False,
    *,
    profile: str | None = None,
    allow_overwrite: bool = False,
    owner_approved: bool = False,
    preview_policy: str | None = None,
    identity: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Export a built Character-Pixel bundle to the requested target format."""
    bundle_path = Path(bundle_dir)
    output_path = Path(out_dir)
    normalized_target = target.strip().lower()

    if normalized_target == "generic":
        return export_generic(
            bundle_path,
            output_path,
            profile=profile,
            allow_overwrite=allow_overwrite,
            owner_approved=owner_approved,
            identity=identity,
        )
    if normalized_target == "roblox":
        return export_roblox(
            bundle_path,
            output_path,
            allow_aliases=allow_aliases,
            profile=profile or "apl_legacy_9state",
            allow_overwrite=allow_overwrite,
            owner_approved=owner_approved,
            preview_policy=preview_policy,
            identity=identity,
        )

    supported = ", ".join(SUPPORTED_TARGETS)
    raise ValueError(f"Unsupported export target {target!r}; expected one of: {supported}")


__all__ = ["SUPPORTED_TARGETS", "export_bundle", "export_generic", "export_roblox"]
