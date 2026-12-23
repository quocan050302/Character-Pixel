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
) -> dict[str, Any]:
    """Export a built Character-Pixel bundle to the requested target format.

    Args:
        bundle_dir: Path to a built character bundle containing ``manifest.json``.
        target: Export target (``"generic"`` or ``"roblox"``).
        out_dir: Destination directory for exported files.
        allow_aliases: When exporting for ``"roblox"``, allow missing canonical
            states to be aliased from existing states. Aliased states are
            explicitly flagged with ``is_alias=True`` and
            ``production_ready=False``.

    Returns:
        Summary dictionary describing exported artifacts.

    Raises:
        ValueError: If ``target`` is unsupported or validation fails.
        FileNotFoundError: If required bundle files are missing.
    """
    bundle_path = Path(bundle_dir)
    output_path = Path(out_dir)
    normalized_target = target.strip().lower()

    if normalized_target == "generic":
        return export_generic(bundle_path, output_path)
    if normalized_target == "roblox":
        return export_roblox(bundle_path, output_path, allow_aliases=allow_aliases)

    supported = ", ".join(SUPPORTED_TARGETS)
    raise ValueError(f"Unsupported export target {target!r}; expected one of: {supported}")


__all__ = ["SUPPORTED_TARGETS", "export_bundle", "export_generic", "export_roblox"]
