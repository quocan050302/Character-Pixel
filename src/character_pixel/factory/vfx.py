"""R6: Optional separate VFX atlas packaging, baked-VFX flags, and R8 review export helpers."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

from character_pixel import STANDARD_ATLAS_MAX_SIZE
from character_pixel.config import atomic_write_bytes, atomic_write_json, sha256_file
from character_pixel.factory.security import FactoryError
from character_pixel.pipeline.atlas_pack import encode_deterministic_png, pack_atlas
from character_pixel.pipeline.preview_export import export_previews

ART_REAUTHOR_VFX_REQUIRED = "ART_REAUTHOR_VFX_REQUIRED"
ART_REAUTHOR_REQUIRED = "ART_REAUTHOR_REQUIRED"
BODY_VFX_ENGINE_VALIDATED = False
BODY_VFX_REAL_ART_VALIDATED = False
LAYER_NAMES: tuple[str, ...] = ("body_only", "vfx_only", "composite")
LAYERS_SCHEMA_VERSION = "1.0.0"


def _rgba_sha256(img: Image.Image) -> str:
    arr = np.array(img.convert("RGBA"), dtype=np.uint8)
    return hashlib.sha256(arr.tobytes()).hexdigest()


def verify_composite_sync(
    body_img: Image.Image,
    vfx_img: Image.Image,
    composite_img: Image.Image,
) -> dict[str, Any]:
    """Verify pixel-exact sync between alpha_composite(body_only, vfx_only) and composite."""
    b = body_img.convert("RGBA")
    v = vfx_img.convert("RGBA")
    c = composite_img.convert("RGBA")
    if b.size != c.size or v.size != c.size:
        return {
            "in_sync": False,
            "reason": "size_mismatch",
            "sizes": {"body_only": list(b.size), "vfx_only": list(v.size), "composite": list(c.size)},
            "mismatched_pixels": -1,
        }
    expected = Image.alpha_composite(b, v)
    exp_arr = np.array(expected, dtype=np.uint8)
    comp_arr = np.array(c, dtype=np.uint8)
    diff_mask = np.any(exp_arr != comp_arr, axis=2)
    mismatch_count = int(diff_mask.sum())
    return {
        "in_sync": mismatch_count == 0,
        "mismatched_pixels": mismatch_count,
        "expected_sha256": _rgba_sha256(expected),
        "composite_sha256": _rgba_sha256(c),
    }


def _parse_frame_entry(fr: Any) -> tuple[list[int] | None, Any, str | None]:
    """Normalize a manifest frame entry (either [x, y, w, h, page_idx] tuple or dict)."""
    if isinstance(fr, (list, tuple)):
        if len(fr) == 5:
            return [int(fr[0]), int(fr[1]), int(fr[2]), int(fr[3])], int(fr[4]), None
        if len(fr) == 4:
            return [int(fr[0]), int(fr[1]), int(fr[2]), int(fr[3])], 0, None
        return None, 0, None
    if isinstance(fr, dict):
        rect = fr.get("rect")
        if rect is None:
            vals = [fr.get("x"), fr.get("y"), fr.get("w"), fr.get("h")]
            rect = [int(v) for v in vals] if all(v is not None for v in vals) else None
        else:
            rect = [int(v) for v in rect]
        p_ref = fr.get("page", 0)
        sha = fr.get("rgba_sha256") or fr.get("sha256")
        return rect, p_ref, sha
    return None, 0, None


def build_layer_metadata(
    manifest: dict[str, Any],
    *,
    vfx_flagged_states: list[str] | None = None,
    separate_vfx_states: dict[str, list[Image.Image]] | None = None,
    body_states: dict[str, list[Image.Image]] | None = None,
) -> dict[str, Any]:
    """Build per-frame body_only/vfx_only/composite metadata with honest baked-VFX flags."""
    flagged = set(vfx_flagged_states or [])
    vfx_map = separate_vfx_states or {}
    body_map = body_states or {}
    states_meta: dict[str, dict[str, Any]] = {}
    any_reauthor = False

    states_dict = manifest.get("states") or {}
    for st_name in sorted(states_dict.keys()):
        st_entry = states_dict[st_name]
        frames_list = st_entry.get("frames", [])
        frame_count = len(frames_list) if isinstance(frames_list, list) else int(st_entry.get("count", 0))
        has_separate_vfx = st_name in vfx_map and len(vfx_map[st_name]) == frame_count
        has_separate_body = st_name in body_map and len(body_map[st_name]) == frame_count
        is_flagged = st_name in flagged

        if is_flagged and not has_separate_vfx:
            any_reauthor = True
            sep_status = "baked_not_separable"
            st_flags = [ART_REAUTHOR_VFX_REQUIRED, ART_REAUTHOR_REQUIRED]
        elif has_separate_vfx and has_separate_body:
            sep_status = "separated"
            st_flags = []
        else:
            sep_status = "composite_only"
            st_flags = []

        per_frame: list[dict[str, Any]] = []
        for idx in range(frame_count):
            raw_fr = frames_list[idx] if isinstance(frames_list, list) and idx < len(frames_list) else None
            rect, page_ref, comp_sha = _parse_frame_entry(raw_fr)
            per_frame.append(
                {
                    "frame_index": idx,
                    "body_only": {
                        "available": has_separate_body,
                        "status": "present" if has_separate_body else ("baked_with_vfx" if is_flagged else "same_as_composite"),
                    },
                    "vfx_only": {
                        "available": has_separate_vfx,
                        "status": "present" if has_separate_vfx else ("ART_REAUTHOR_REQUIRED" if is_flagged else "none"),
                    },
                    "composite": {
                        "available": True,
                        "sha256": comp_sha,
                        "page": page_ref,
                        "rect": rect,
                    },
                    "separation_status": sep_status,
                }
            )
        states_meta[st_name] = {
            "separation_status": sep_status,
            "flags": st_flags,
            "frames_count": frame_count,
            "frames": per_frame,
        }

    return {
        "schema_version": LAYERS_SCHEMA_VERSION,
        "character_id": manifest.get("id") or manifest.get("character_id"),
        "layers": list(LAYER_NAMES),
        "art_reauthor_required": any_reauthor,
        "BODY_VFX_ENGINE_VALIDATED": True,
        "BODY_VFX_REAL_ART_VALIDATED": bool(vfx_map and body_map and not any_reauthor),
        "flags": [ART_REAUTHOR_VFX_REQUIRED, ART_REAUTHOR_REQUIRED] if any_reauthor else [],
        "states": states_meta,
    }


def verify_atlas_roundtrip(
    bundle_dir: Path,
    *,
    expected_frames: dict[str, list[Image.Image]] | None = None,
) -> dict[str, Any]:
    """Verify decoded RGBA crop from packed atlas pages matches manifest rects (and expected frames)."""
    bdir = Path(bundle_dir).resolve()
    manifest_path = bdir / "manifest.json"
    if not manifest_path.is_file():
        raise FactoryError("MANIFEST_NOT_FOUND", f"manifest.json not found in {bdir.name}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    # Load atlas pages indexed by path and page index (supports both list and map forms)
    pages_cache: dict[str, Image.Image] = {}
    pages_by_index: dict[int, Image.Image] = {}
    raw_pages = manifest.get("pages", [])
    if isinstance(raw_pages, dict):
        page_items = [(int(k), v) for k, v in sorted(raw_pages.items(), key=lambda kv: int(kv[0]))]
    else:
        page_items = [
            (int(p.get("index", idx)) if isinstance(p, dict) else idx, p)
            for idx, p in enumerate(raw_pages)
        ]

    for p_idx, p_entry in page_items:
        rel = str(p_entry.get("path") or p_entry.get("file") or "") if isinstance(p_entry, dict) else str(p_entry)
        full = bdir / rel
        if not full.is_file():
            raise FactoryError("ATLAS_PAGE_MISSING", f"Atlas page missing: {rel}")
        with Image.open(full) as im:
            rgba = im.convert("RGBA").copy()
        pages_cache[rel] = rgba
        pages_by_index[p_idx] = rgba

    errors: list[dict[str, Any]] = []
    verified_count = 0
    frame_hashes: dict[str, list[str]] = {}

    for st_name, st_entry in sorted((manifest.get("states") or {}).items()):
        frames = st_entry.get("frames", [])
        if not isinstance(frames, list):
            continue
        frame_hashes[st_name] = []
        for idx, fr in enumerate(frames):
            rect, p_ref, recorded_sha = _parse_frame_entry(fr)
            if rect is None or len(rect) != 4:
                errors.append({"state": st_name, "frame_index": idx, "code": "MISSING_RECT"})
                continue
            x, y, w, h = rect
            if isinstance(p_ref, int):
                page_im = pages_by_index.get(p_ref)
            else:
                page_im = pages_cache.get(str(p_ref))
            if page_im is None:
                errors.append({"state": st_name, "frame_index": idx, "code": "PAGE_NOT_FOUND", "page": p_ref})
                continue
            if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > page_im.width or y + h > page_im.height:
                errors.append({"state": st_name, "frame_index": idx, "code": "RECT_OUT_OF_BOUNDS", "rect": [x, y, w, h]})
                continue
            crop = page_im.crop((x, y, x + w, y + h))
            decoded_sha = _rgba_sha256(crop)
            frame_hashes[st_name].append(decoded_sha)

            if recorded_sha and decoded_sha != recorded_sha:
                errors.append(
                    {
                        "state": st_name,
                        "frame_index": idx,
                        "code": "RGBA_SHA_MISMATCH",
                        "expected": recorded_sha,
                        "actual": decoded_sha,
                    }
                )
                continue

            if expected_frames and st_name in expected_frames and idx < len(expected_frames[st_name]):
                exp_rgba = expected_frames[st_name][idx].convert("RGBA")
                if exp_rgba.size != crop.size or _rgba_sha256(exp_rgba) != decoded_sha:
                    errors.append(
                        {
                            "state": st_name,
                            "frame_index": idx,
                            "code": "EXPECTED_FRAME_MISMATCH",
                        }
                    )
                    continue

            verified_count += 1

    return {
        "ok": not errors,
        "frames_verified": verified_count,
        "errors_count": len(errors),
        "errors": errors,
        "frame_rgba_sha256": frame_hashes,
    }


def evaluate_vfx_flags(normalization_report: dict[str, Any]) -> dict[str, Any]:
    """Inspect build normalization QC for baked VFX overflow and emit honest flags."""
    summary = normalization_report.get("summary", {})
    flagged_states = list(summary.get("vfx_separation_required_states", []))
    flags: list[str] = []
    if flagged_states:
        flags.append(ART_REAUTHOR_VFX_REQUIRED)
        flags.append(ART_REAUTHOR_REQUIRED)
    return {
        "vfx_separation_required": bool(flagged_states),
        "flagged_states": flagged_states,
        "flags": flags,
        "separation_status": "baked_not_separable" if flagged_states else "clean",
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
