"""R6: Optional separate VFX atlas packaging, baked-VFX flags, and R8 review export helpers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from character_pixel import STANDARD_ATLAS_MAX_SIZE
from character_pixel.config import atomic_write_bytes, atomic_write_json, sha256_file
from character_pixel.factory.security import FactoryError
from character_pixel.pipeline.atlas_pack import encode_deterministic_png, pack_atlas
from character_pixel.pipeline.preview_export import export_previews

ART_REAUTHOR_VFX_REQUIRED = "ART_REAUTHOR_VFX_REQUIRED"


def evaluate_vfx_flags(normalization_report: dict[str, Any]) -> dict[str, Any]:
    """Inspect build normalization QC for baked VFX overflow and emit honest flags."""
    summary = normalization_report.get("summary", {})
    flagged_states = list(summary.get("vfx_separation_required_states", []))
    flags: list[str] = []
    if flagged_states:
        flags.append(ART_REAUTHOR_VFX_REQUIRED)
    return {
        "vfx_separation_required": bool(flagged_states),
        "flagged_states": flagged_states,
        "flags": flags,
        "recommendation": (
            "Author dedicated VFX overlay layers separately and package via package_vfx_atlas(); "
            "existing baked artwork is preserved without destructive erasure."
            if flagged_states
            else "No baked VFX overflow detected."
        ),
    }


def package_vfx_atlas(
    *,
    character_id: str,
    vfx_state_frames: dict[str, list[Image.Image]],
    output_dir: Path,
    cell: tuple[int, int] = (192, 192),
    pivot: tuple[int, int] = (96, 184),
    fps_by_state: dict[str, float] | None = None,
    max_page_size: tuple[int, int] = STANDARD_ATLAS_MAX_SIZE,
) -> dict[str, Any]:
    """Pack optional separate VFX overlay frames into an isolated deterministic atlas."""
    if not vfx_state_frames:
        raise FactoryError("EMPTY_VFX_FRAMES", "No VFX frames provided for packaging")

    out = Path(output_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    fps_map = fps_by_state or {}
    state_meta = {
        st: {
            "fps": float(fps_map.get(st, 12.0)),
            "loop": False,
            "hold": False,
            "events": [],
        }
        for st in sorted(vfx_state_frames.keys())
    }
    pack_res = pack_atlas(
        character_id=f"{character_id}_vfx",
        state_frames=vfx_state_frames,
        state_meta=state_meta,
        tier="standard",
        cell=cell,
        pivot=pivot,
        source_lineage={
            "origin": "factory_vfx_layer",
            "inputs": [],
            "notes": f"Separate VFX overlay atlas for {character_id}",
        },
        license_info={"code": "MIT", "assets": "OWNER-RIGHTS-RESERVED"},
        output_dir=out,
        max_page_size=max_page_size,
        schema_version="2.0.0",
        filename_stem=f"{character_id}_vfx",
    )
    vfx_meta = {
        "character_id": character_id,
        "layer": "vfx_overlay",
        "total_frames": pack_res.total_frames,
        "pages": pack_res.page_reports,
        "manifest_path": "manifest.json",
        "manifest_sha256": sha256_file(pack_res.manifest_path),
    }
    atomic_write_json(out / "vfx_manifest.json", vfx_meta, sort_keys=True)
    return vfx_meta


def render_revision_comparison(
    prev_image: Image.Image,
    curr_image: Image.Image,
    *,
    label_prev: str = "prev",
    label_curr: str = "current",
    output_path: Path | None = None,
) -> Image.Image:
    """Render a side-by-side nearest-neighbor comparison strip of two sprite revisions."""
    a = prev_image.convert("RGBA")
    b = curr_image.convert("RGBA")
    target_h = max(a.height, b.height)
    target_w = max(a.width, b.width)
    pad = 12
    header_h = 28
    canvas = Image.new("RGBA", (pad * 3 + target_w * 2, header_h + target_h + pad), (12, 16, 28, 255))
    draw = ImageDraw.Draw(canvas)
    draw.rectangle([pad, header_h, pad + target_w - 1, header_h + target_h - 1], outline=(80, 100, 150, 255))
    draw.rectangle(
        [pad * 2 + target_w, header_h, pad * 2 + target_w * 2 - 1, header_h + target_h - 1],
        outline=(104, 232, 255, 255),
    )
    canvas.alpha_composite(a, (pad, header_h + (target_h - a.height)))
    canvas.alpha_composite(b, (pad * 2 + target_w, header_h + (target_h - b.height)))
    draw.text((pad, 8), label_prev, fill=(200, 210, 235, 255))
    draw.text((pad * 2 + target_w, 8), label_curr, fill=(104, 232, 255, 255))
    if output_path is not None:
        atomic_write_bytes(Path(output_path), encode_deterministic_png(canvas))
    return canvas


def export_review_package(
    bundle_dir: Path,
    *,
    canonical_path: Path | None = None,
    previous_bundle_dir: Path | None = None,
) -> dict[str, Any]:
    """Export GIFs, contact sheet, canonical comparison, and optional revision diff image."""
    bdir = Path(bundle_dir).resolve()
    manifest_path = bdir / "manifest.json"
    if not manifest_path.is_file():
        raise FactoryError("MANIFEST_NOT_FOUND", f"manifest.json not found in {bdir.name}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    info = export_previews(bdir, manifest, canonical_path=canonical_path)

    if previous_bundle_dir is not None:
        prev_contact = Path(previous_bundle_dir).resolve() / "previews" / "contact_sheet.png"
        curr_contact = bdir / "previews" / "contact_sheet.png"
        if prev_contact.is_file() and curr_contact.is_file():
            with Image.open(prev_contact) as im_p, Image.open(curr_contact) as im_c:
                rev_comp_rel = "previews/revision_comparison.png"
                render_revision_comparison(
                    im_p,
                    im_c,
                    label_prev=Path(previous_bundle_dir).name,
                    label_curr=bdir.name,
                    output_path=bdir / rev_comp_rel,
                )
                info["revision_comparison"] = rev_comp_rel
    return info
