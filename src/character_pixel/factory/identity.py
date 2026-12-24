"""R3: Versioned identity lock, deterministic prompt rendering, and objective diagnostics."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from character_pixel.config import (
    atomic_write_json,
    parse_json_strict,
    sha256_file,
    to_relative_posix,
)
from character_pixel.factory.project import load_project, project_dir_for, save_project
from character_pixel.factory.security import (
    FactoryError,
    next_revision_id,
    resolve_safe_path,
    validate_revision_id,
)

IDENTITY_SCHEMA_VERSION = "1.0.0"
PROMPT_TEMPLATE_VERSION = "1.0.0"

DEFAULT_PROMPT_TEMPLATE = (
    "Create a crisp 16-bit pixel-art sprite sheet for '{character_id}' "
    "(tier: {tier}, role: {role}, facing: {facing}). "
    "STATE: {state} | GRID: {grid} ({frames} frames, row-major, evenly spaced cells, "
    "no borders, no gridlines, no text, no numbers). "
    "BACKGROUND: solid uniform flat chroma-key {key_color} with zero gradients or shadows. "
    "CANONICAL LOCK (rev={canonical_rev}, sha={canonical_hash_short}): "
    "preserve exact silhouette, proportions, weapon/grip ({weapon_grip}), "
    "armor motifs ({armor_motifs}), and palette ({palette}). "
    "BEAT: {beat_description}. "
    "VFX: {vfx_notes}. "
    "PROHIBITED: {prohibited_deviations}."
)


def extract_dominant_palette(image: Image.Image, *, max_colors: int = 8) -> list[str]:
    """Extract top opaque dominant colors as deterministic uppercase #RRGGBB hex codes."""
    arr = np.array(image.convert("RGBA"), dtype=np.uint8)
    mask = arr[:, :, 3] >= 128
    if not np.any(mask):
        return []
    rgb = arr[mask][:, :3]
    # Bucket slightly to group near-identical tones deterministically
    quantized = (rgb // 16) * 16
    vals, counts = np.unique(quantized, axis=0, return_counts=True)
    order = np.argsort(-counts)
    out: list[str] = []
    for idx in order[:max_colors]:
        r, g, b = (int(v) for v in vals[idx])
        hx = f"#{r:02X}{g:02X}{b:02X}"
        if hx not in out:
            out.append(hx)
    return out


def compute_image_landmarks(image: Image.Image) -> dict[str, Any]:
    """Compute objective opaque silhouette bbox, aspect ratio, and anchor landmarks."""
    arr = np.array(image.convert("RGBA"), dtype=np.uint8)
    fg = arr[:, :, 3] >= 128
    if not np.any(fg):
        return {
            "empty": True,
            "width": image.width,
            "height": image.height,
        }
    ys, xs = np.where(fg)
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    bw = x1 - x0
    bh = y1 - y0
    cx = round(0.5 * (x0 + x1), 2)
    return {
        "empty": False,
        "image_size": [int(image.width), int(image.height)],
        "bbox": [x0, y0, x1, y1],
        "body_width": bw,
        "body_height": bh,
        "aspect_ratio": round(bw / max(1, bh), 4),
        "head_top_y": y0,
        "torso_mid_y": int(round(y0 + 0.45 * bh)),
        "foot_bottom_y": y1,
        "center_x": cx,
        "opaque_pixels": int(fg.sum()),
    }


def compute_identity_diagnostics(
    canonical_image: Image.Image,
    candidate_image: Image.Image,
    *,
    compare_size: int = 96,
) -> dict[str, Any]:
    """Compute objective silhouette, palette, and landmark drift diagnostics.

    Diagnostics are strictly advisory and NEVER constitute manual owner approval.
    """
    can_rgba = canonical_image.convert("RGBA").resize((compare_size, compare_size), Image.Resampling.NEAREST)
    cand_rgba = candidate_image.convert("RGBA").resize((compare_size, compare_size), Image.Resampling.NEAREST)

    can_arr = np.array(can_rgba, dtype=np.uint8)
    cand_arr = np.array(cand_rgba, dtype=np.uint8)
    can_fg = can_arr[:, :, 3] >= 128
    cand_fg = cand_arr[:, :, 3] >= 128

    inter = int((can_fg & cand_fg).sum())
    union = int((can_fg | cand_fg).sum())
    silhouette_iou = round(inter / max(1, union), 4)

    can_pal = set(extract_dominant_palette(canonical_image, max_colors=8))
    cand_pal = set(extract_dominant_palette(candidate_image, max_colors=8))
    pal_overlap = round(len(can_pal & cand_pal) / max(1, len(can_pal)), 4) if can_pal else 0.0

    can_lm = compute_image_landmarks(canonical_image)
    cand_lm = compute_image_landmarks(candidate_image)
    if can_lm.get("empty") or cand_lm.get("empty"):
        aspect_drift = 1.0
        foot_ratio_drift = 1.0
    else:
        aspect_drift = round(abs(float(cand_lm["aspect_ratio"]) - float(can_lm["aspect_ratio"])), 4)
        can_foot_r = float(can_lm["foot_bottom_y"]) / max(1, int(can_lm["image_size"][1]))
        cand_foot_r = float(cand_lm["foot_bottom_y"]) / max(1, int(cand_lm["image_size"][1]))
        foot_ratio_drift = round(abs(cand_foot_r - can_foot_r), 4)

    return {
        "silhouette_iou": silhouette_iou,
        "palette_overlap": pal_overlap,
        "aspect_ratio_drift": aspect_drift,
        "foot_ratio_drift": foot_ratio_drift,
        "canonical_palette_count": len(can_pal),
        "candidate_palette_count": len(cand_pal),
        "confidence": "medium" if (can_fg.any() and cand_fg.any()) else "low",
        "advisory_only": True,
        "manual_approval_required": True,
    }


def render_state_prompt(
    identity: dict[str, Any],
    *,
    state: str,
    grid: str,
    frames: int,
    key_color: str = "#00FF00",
    beat_description: str = "clean cohesive pixel-art animation cycle",
    template: str | None = None,
) -> str:
    """Render a deterministic generation prompt from the versioned identity lock."""
    tpl = template or str(identity.get("prompt_template") or DEFAULT_PROMPT_TEMPLATE)
    armor_list = identity.get("armor_motifs") or []
    palette_list = identity.get("palette") or []
    prohibited_list = identity.get("prohibited_deviations") or []
    return tpl.format(
        character_id=identity["character_id"],
        tier=identity["tier"],
        role=identity["role"],
        facing=identity["facing"],
        state=state,
        grid=grid,
        frames=int(frames),
        key_color=key_color,
        canonical_rev=identity["canonical_rev"],
        canonical_hash_short=str(identity["canonical_hash"])[:12],
        weapon_grip=identity.get("weapon_grip") or "consistent canonical grip",
        armor_motifs=", ".join(armor_list) if armor_list else "preserve canonical armor",
        palette=", ".join(palette_list) if palette_list else "preserve canonical palette",
        beat_description=beat_description,
        vfx_notes=identity.get("vfx_notes") or "keep VFX minimal and separate from body",
        prohibited_deviations=(
            ", ".join(prohibited_list)
            if prohibited_list
            else "no outfit change, no weapon swap, no scale drift, no text/UI, no blur"
        ),
    )


def load_identity(projects_root: Path, character_id: str) -> dict[str, Any]:
    """Load identity.json for a character project."""
    pdir = project_dir_for(projects_root, character_id)
    id_path = resolve_safe_path(pdir, "identity.json")
    if not id_path.is_file():
        raise FactoryError("IDENTITY_NOT_FOUND", f"identity.json not found for '{character_id}'")
    try:
        data, dup_keys = parse_json_strict(id_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, ValueError) as exc:
        raise FactoryError("INVALID_IDENTITY_JSON", f"Malformed identity.json: {exc}") from exc
    if dup_keys:
        raise FactoryError("INVALID_IDENTITY_JSON", f"Duplicate keys in identity.json: {', '.join(dup_keys)}")
    return data


def save_identity(projects_root: Path, identity: dict[str, Any]) -> Path:
    pdir = project_dir_for(projects_root, str(identity["character_id"]))
    id_path = resolve_safe_path(pdir, "identity.json")
    atomic_write_json(id_path, identity, sort_keys=True)
    return id_path


def build_identity_lock(
    projects_root: Path,
    character_id: str,
    *,
    canonical_rev: str | None = None,
    weapon_grip: str = "consistent canonical grip",
    armor_motifs: list[str] | None = None,
    palette: list[str] | None = None,
    vfx_notes: str = "separate VFX layer preferred; keep character body clear",
    prohibited_deviations: list[str] | None = None,
    proportions: dict[str, Any] | None = None,
    prompt_template: str | None = None,
    prompt_template_version: str = PROMPT_TEMPLATE_VERSION,
) -> dict[str, Any]:
    """Create or version-bump identity.json locked to a specific canonical revision."""
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    rev = validate_revision_id(canonical_rev or str(proj.get("current_canonical_rev") or ""))
    canon_meta = proj.get("revisions", {}).get("canonical", {}).get(rev)
    if not canon_meta:
        raise FactoryError("CANONICAL_REV_NOT_FOUND", f"Canonical revision '{rev}' not found for '{character_id}'")

    canon_path = resolve_safe_path(pdir, canon_meta["path"])
    if not canon_path.is_file():
        raise FactoryError("CANONICAL_FILE_MISSING", f"Canonical file missing: {canon_meta['path']}")

    canon_hash = sha256_file(canon_path)
    with Image.open(canon_path) as im:
        landmarks = compute_image_landmarks(im)
        extracted_palette = extract_dominant_palette(im)

    prev_identity: dict[str, Any] | None = None
    history: list[dict[str, Any]] = []
    if (pdir / "identity.json").is_file():
        prev_identity = load_identity(projects_root, character_id)
        history = list(prev_identity.get("history", []))
        history.append(
            {
                "revision": prev_identity["revision"],
                "canonical_rev": prev_identity["canonical_rev"],
                "canonical_hash": prev_identity["canonical_hash"],
                "approval_status": prev_identity.get("approval", {}).get("status", "PROVISIONAL"),
            }
        )
        new_id_rev = next_revision_id([h["revision"] for h in history] + [prev_identity["revision"]])
    else:
        new_id_rev = "rev_001"

    resolved_palette = list(palette) if palette else extracted_palette
    resolved_motifs = list(armor_motifs) if armor_motifs else ["canonical_silhouette", "primary_armor_trim"]
    resolved_prohibited = list(prohibited_deviations) if prohibited_deviations else [
        "no silhouette drift",
        "no palette swap",
        "no weapon/grip change",
        "no blurred resampling",
        "no text/UI/gridlines",
    ]
    resolved_proportions = dict(proportions) if proportions else {
        "cell": list(proj["cell"]),
        "aspect_ratio": landmarks.get("aspect_ratio"),
        "target_body_width": proj["body_anchor"].get("target_body_width") or landmarks.get("body_width"),
    }

    is_approved = bool(canon_meta.get("manual_owner_approved", False))
    identity: dict[str, Any] = {
        "schema_version": IDENTITY_SCHEMA_VERSION,
        "character_id": character_id,
        "revision": new_id_rev,
        "canonical_rev": rev,
        "canonical_path": to_relative_posix(canon_path, pdir),
        "canonical_hash": canon_hash,
        "tier": proj["tier"],
        "role": proj["role"],
        "facing": proj["facing"],
        "proportions": resolved_proportions,
        "landmarks": landmarks,
        "weapon_grip": weapon_grip,
        "armor_motifs": resolved_motifs,
        "palette": resolved_palette,
        "vfx_notes": vfx_notes,
        "prohibited_deviations": resolved_prohibited,
        "prompt_template_version": prompt_template_version,
        "prompt_template": prompt_template or DEFAULT_PROMPT_TEMPLATE,
        "rendered_prompt": "",
        "approval": {
            "status": "APPROVED" if is_approved else "PROVISIONAL",
            "manual_owner_approved": is_approved,
            "reviewer": canon_meta.get("reviewer"),
            "notes": canon_meta.get("notes"),
        },
        "diagnostics": {
            "advisory_only": True,
            "manual_approval_required": True,
            "palette_colors_extracted": len(extracted_palette),
        },
        "history": history,
    }
    identity["rendered_prompt"] = render_state_prompt(
        identity,
        state="idle",
        grid="2x3",
        frames=6,
        key_color=proj["key_color"],
        beat_description="canonical neutral battle stance",
    )
    save_identity(projects_root, identity)

    # Mark downstream states STALE if canonical revision changed
    if prev_identity and prev_identity.get("canonical_hash") != canon_hash:
        mark_downstream_stale_for_project(projects_root, character_id, new_canonical_rev=rev, new_canonical_hash=canon_hash)

    return identity


def mark_downstream_stale_for_project(
    projects_root: Path,
    character_id: str,
    *,
    new_canonical_rev: str,
    new_canonical_hash: str,
) -> list[str]:
    """Mark animation plan states STALE whenever canonical revision/hash changes."""
    pdir = project_dir_for(projects_root, character_id)
    plan_path = resolve_safe_path(pdir, "animation_plan.json")
    stale_states: list[str] = []
    if not plan_path.is_file():
        return stale_states

    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    for st_name, st_entry in plan.get("states", {}).items():
        if not isinstance(st_entry, dict):
            continue
        if st_entry.get("canonical_hash") and st_entry.get("canonical_hash") != new_canonical_hash:
            st_entry["status"] = "STALE"
            st_entry["stale_reason"] = f"canonical_rev changed to {new_canonical_rev}"
            stale_states.append(st_name)
    plan["canonical_rev"] = new_canonical_rev
    plan["canonical_hash"] = new_canonical_hash
    atomic_write_json(plan_path, plan, sort_keys=True)
    return stale_states
