"""R5+R6: First-class VFX, projectile, trail, impact, and telegraph components & time-based compositor."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

from character_pixel.config import (
    atomic_write_bytes,
    atomic_write_json,
    parse_json_strict,
    sha256_file,
    to_relative_posix,
)
from character_pixel.factory.project import load_project, project_dir_for
from character_pixel.factory.security import (
    FactoryError,
    next_revision_id,
    resolve_safe_path,
    validate_character_id,
    validate_image_file,
    validate_revision_id,
)
from character_pixel.pipeline.atlas_pack import encode_deterministic_png

COMPONENT_REGISTRY_SCHEMA_VERSION = "1.0.0"
COMPONENT_KINDS: tuple[str, ...] = ("vfx", "projectile", "trail", "impact", "telegraph")
TELEGRAPH_SHAPES: tuple[str, ...] = ("circle", "cone", "rect", "line", "ring")

BODY_VFX_ENGINE_VALIDATED_KEY = "BODY_VFX_ENGINE_VALIDATED"
BODY_VFX_REAL_ART_VALIDATED_KEY = "BODY_VFX_REAL_ART_VALIDATED"


def _rgba_sha256(img: Image.Image) -> str:
    arr = np.array(img.convert("RGBA"), dtype=np.uint8)
    return hashlib.sha256(arr.tobytes()).hexdigest()


def _registry_path(pdir: Path) -> Path:
    return resolve_safe_path(pdir, "component_registry.json")


def _active_canonical(proj: dict[str, Any]) -> tuple[str | None, str | None]:
    canon_rev = proj.get("current_canonical_rev")
    canon_hash = None
    if canon_rev:
        meta = proj.get("revisions", {}).get("canonical", {}).get(canon_rev)
        if isinstance(meta, dict):
            canon_hash = meta.get("sha256")
    return canon_rev, canon_hash


def _is_finite_nonneg(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    f = float(value)
    return math.isfinite(f) and f >= 0.0


def _is_finite_num(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value))


def validate_telegraph_geometry(telegraph: dict[str, Any]) -> dict[str, Any]:
    """Validate finite non-negative telegraph geometry and stamp debug-preview-only flags.

    Telegraph geometry is strictly a metadata debug preview and NEVER counts as AI art.
    """
    if not isinstance(telegraph, dict):
        raise FactoryError("INVALID_TELEGRAPH", "telegraph must be an object")

    shape = str(telegraph.get("shape", "")).strip().lower()
    if shape not in TELEGRAPH_SHAPES:
        raise FactoryError(
            "INVALID_TELEGRAPH_SHAPE",
            f"telegraph.shape must be one of {TELEGRAPH_SHAPES}, got {shape!r}",
        )

    duration_ms = telegraph.get("duration_ms", 0.0)
    if not _is_finite_nonneg(duration_ms):
        raise FactoryError("INVALID_TELEGRAPH", "telegraph.duration_ms must be finite and >= 0")

    params = telegraph.get("params")
    if not isinstance(params, dict):
        raise FactoryError("INVALID_TELEGRAPH", "telegraph.params must be an object")

    clean_params: dict[str, float] = {}
    for k, v in params.items():
        if not _is_finite_num(v):
            raise FactoryError("INVALID_TELEGRAPH", f"telegraph.params.{k} must be a finite number")
        clean_params[str(k)] = float(v)

    if shape == "circle":
        if "radius" not in clean_params or clean_params["radius"] <= 0.0:
            raise FactoryError("INVALID_TELEGRAPH", "circle telegraph requires finite radius > 0")
    elif shape == "cone":
        if "radius" not in clean_params or clean_params["radius"] <= 0.0:
            raise FactoryError("INVALID_TELEGRAPH", "cone telegraph requires finite radius > 0")
        angle = clean_params.get("angle_deg", -1.0)
        if not (0.0 < angle <= 360.0):
            raise FactoryError("INVALID_TELEGRAPH", "cone telegraph requires 0 < angle_deg <= 360")
    elif shape == "rect":
        if clean_params.get("width", -1.0) <= 0.0 or clean_params.get("height", -1.0) <= 0.0:
            raise FactoryError("INVALID_TELEGRAPH", "rect telegraph requires finite width > 0 and height > 0")
    elif shape == "line":
        if clean_params.get("length", -1.0) <= 0.0 or clean_params.get("width", -1.0) <= 0.0:
            raise FactoryError("INVALID_TELEGRAPH", "line telegraph requires finite length > 0 and width > 0")
    elif shape == "ring":
        outer = clean_params.get("outer_radius", -1.0)
        inner = clean_params.get("inner_radius", -1.0)
        if outer <= 0.0 or inner < 0.0 or inner >= outer:
            raise FactoryError(
                "INVALID_TELEGRAPH",
                "ring telegraph requires finite 0 <= inner_radius < outer_radius",
            )

    return {
        "shape": shape,
        "duration_ms": float(duration_ms),
        "params": clean_params,
        "debug_preview_only": True,
        "counts_as_ai_art": False,
    }


def render_telegraph_debug_overlay(
    size: tuple[int, int],
    telegraph: dict[str, Any],
    origin: tuple[int, int],
    *,
    label: str = "DEBUG TELEGRAPH PREVIEW (NOT AI ART)",
) -> Image.Image:
    """Render a clearly labelled metadata debug preview overlay for telegraph geometry."""
    norm = validate_telegraph_geometry(telegraph)
    w, h = int(size[0]), int(size[1])
    ox, oy = int(origin[0]), int(origin[1])
    overlay = Image.new("RGBA", (max(1, w), max(1, h)), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    fill_col = (255, 80, 60, 72)
    outline_col = (255, 190, 64, 220)
    shape = norm["shape"]
    params = norm["params"]

    if shape == "circle":
        r = params["radius"]
        draw.ellipse([ox - r, oy - r, ox + r, oy + r], fill=fill_col, outline=outline_col, width=2)
    elif shape == "ring":
        r_out = params["outer_radius"]
        r_in = params["inner_radius"]
        draw.ellipse([ox - r_out, oy - r_out, ox + r_out, oy + r_out], fill=fill_col, outline=outline_col, width=2)
        if r_in > 0:
            draw.ellipse([ox - r_in, oy - r_in, ox + r_in, oy + r_in], fill=(0, 0, 0, 0), outline=outline_col, width=1)
    elif shape == "cone":
        r = params["radius"]
        ang = params["angle_deg"]
        d = params.get("direction_deg", 0.0)
        start = d - ang / 2.0
        end = d + ang / 2.0
        draw.pieslice([ox - r, oy - r, ox + r, oy + r], start=start, end=end, fill=fill_col, outline=outline_col, width=2)
    elif shape == "rect":
        rw, rh = params["width"], params["height"]
        draw.rectangle([ox - rw / 2, oy - rh / 2, ox + rw / 2, oy + rh / 2], fill=fill_col, outline=outline_col, width=2)
    elif shape == "line":
        length, lw = params["length"], params["width"]
        dir_rad = math.radians(params.get("direction_deg", 0.0))
        dx, dy = math.cos(dir_rad) * length, math.sin(dir_rad) * length
        nx, ny = -math.sin(dir_rad) * (lw / 2.0), math.cos(dir_rad) * (lw / 2.0)
        poly = [
            (ox + nx, oy + ny),
            (ox + dx + nx, oy + dy + ny),
            (ox + dx - nx, oy + dy - ny),
            (ox - nx, oy - ny),
        ]
        draw.polygon(poly, fill=fill_col, outline=outline_col)

    draw.text((4, 2), label, fill=(255, 220, 120, 230))
    return overlay


def sample_body_vfx_composite(
    *,
    body_frames: list[Image.Image],
    body_fps: float,
    vfx_frames: list[Image.Image],
    vfx_fps: float,
    time_ms: float,
    body_loop: bool = True,
    vfx_loop: bool = False,
    vfx_start_ms: float = 0.0,
    vfx_offset: tuple[int, int] = (0, 0),
    canvas_size: tuple[int, int] | None = None,
) -> dict[str, Any]:
    """Time-based nearest-neighbor composite sampler supporting differing FPS, frame counts, and offsets."""
    if not body_frames:
        raise FactoryError("EMPTY_BODY_FRAMES", "body_frames cannot be empty")
    if float(body_fps) <= 0 or not math.isfinite(float(body_fps)):
        raise FactoryError("INVALID_FPS", "body_fps must be finite and > 0")
    if float(vfx_fps) <= 0 or not math.isfinite(float(vfx_fps)):
        raise FactoryError("INVALID_FPS", "vfx_fps must be finite and > 0")
    if not _is_finite_nonneg(time_ms):
        raise FactoryError("INVALID_TIMESTAMP", "time_ms must be finite and >= 0")

    t_sec = float(time_ms) / 1000.0
    raw_body_idx = int(math.floor(t_sec * float(body_fps) + 1e-9))
    if body_loop:
        body_idx = raw_body_idx % len(body_frames)
    else:
        body_idx = min(raw_body_idx, len(body_frames) - 1)

    vfx_idx: int | None = None
    vfx_active = False
    vfx_t_ms = float(time_ms) - float(vfx_start_ms)
    if vfx_frames and vfx_t_ms >= -1e-9:
        raw_vfx_idx = int(math.floor((max(0.0, vfx_t_ms) / 1000.0) * float(vfx_fps) + 1e-9))
        if vfx_loop:
            vfx_idx = raw_vfx_idx % len(vfx_frames)
            vfx_active = True
        elif raw_vfx_idx < len(vfx_frames):
            vfx_idx = raw_vfx_idx
            vfx_active = True

    body_im = body_frames[body_idx].convert("RGBA")
    cw, ch = canvas_size if canvas_size is not None else body_im.size
    canvas = Image.new("RGBA", (int(cw), int(ch)), (0, 0, 0, 0))
    bx = (int(cw) - body_im.width) // 2
    by = (int(ch) - body_im.height) // 2
    canvas.alpha_composite(body_im, (bx, by))

    if vfx_active and vfx_idx is not None:
        vfx_im = vfx_frames[vfx_idx].convert("RGBA")
        ox, oy = int(vfx_offset[0]), int(vfx_offset[1])
        vx = (int(cw) - vfx_im.width) // 2 + ox
        vy = (int(ch) - vfx_im.height) // 2 + oy
        layer = Image.new("RGBA", (int(cw), int(ch)), (0, 0, 0, 0))
        layer.paste(vfx_im, (vx, vy))
        canvas = Image.alpha_composite(canvas, layer)

    return {
        "time_ms": float(time_ms),
        "body_frame_index": body_idx,
        "vfx_frame_index": vfx_idx,
        "vfx_active": vfx_active,
        "canvas_size": [int(cw), int(ch)],
        "rgba_sha256": _rgba_sha256(canvas),
        "image": canvas,
    }


def load_component_registry(projects_root: Path, character_id: str) -> dict[str, Any]:
    """Load component_registry.json (returns empty valid registry if not yet created)."""
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    reg_path = _registry_path(pdir)
    if not reg_path.is_file():
        return {
            "schema_version": COMPONENT_REGISTRY_SCHEMA_VERSION,
            "character_id": proj["character_id"],
            BODY_VFX_ENGINE_VALIDATED_KEY: True,
            BODY_VFX_REAL_ART_VALIDATED_KEY: False,
            "components": {},
        }
    try:
        data, dup_keys = parse_json_strict(reg_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, ValueError) as exc:
        raise FactoryError("INVALID_COMPONENT_REGISTRY", f"Malformed component_registry.json: {exc}") from exc
    if dup_keys:
        raise FactoryError("INVALID_COMPONENT_REGISTRY", f"Duplicate keys in component_registry.json: {dup_keys}")
    if not isinstance(data, dict) or not isinstance(data.get("components"), dict):
        raise FactoryError("INVALID_COMPONENT_REGISTRY", "component_registry.json must contain 'components' object")
    return data


def save_component_registry(projects_root: Path, character_id: str, data: dict[str, Any]) -> Path:
    """Persist component_registry.json atomically."""
    cid = validate_character_id(character_id)
    pdir = project_dir_for(projects_root, cid)
    payload = dict(data)
    payload["schema_version"] = COMPONENT_REGISTRY_SCHEMA_VERSION
    payload["character_id"] = cid
    reg_path = _registry_path(pdir)
    atomic_write_json(reg_path, payload, sort_keys=True)
    return reg_path


def _normalize_component_spec(
    raw: dict[str, Any],
    *,
    effect_id: str,
    revision: str,
    canonical_rev: str | None,
    canonical_hash: str | None,
) -> dict[str, Any]:
    eid = validate_character_id(effect_id)
    rev = validate_revision_id(revision)
    kind = str(raw.get("kind", "vfx")).strip().lower()
    if kind not in COMPONENT_KINDS:
        raise FactoryError("INVALID_COMPONENT_KIND", f"kind must be one of {COMPONENT_KINDS}, got {kind!r}")

    display_name = str(raw.get("display_name") or eid.replace("_", " ").title()).strip()
    if not display_name:
        raise FactoryError("INVALID_COMPONENT_SPEC", "display_name cannot be empty")

    fps = float(raw.get("fps", 12.0))
    if not math.isfinite(fps) or fps <= 0.0:
        raise FactoryError("INVALID_FPS", f"Component '{eid}' fps must be finite and > 0")
    frame_count = int(raw.get("frame_count", 1))
    if frame_count < 1:
        raise FactoryError("INVALID_FRAME_COUNT", f"Component '{eid}' frame_count must be >= 1")

    start_offset_ms = float(raw.get("start_offset_ms", 0.0))
    if not _is_finite_nonneg(start_offset_ms):
        raise FactoryError("INVALID_COMPONENT_SPEC", "start_offset_ms must be finite and >= 0")

    raw_offset = raw.get("anchor_offset", [0, 0])
    if not isinstance(raw_offset, (list, tuple)) or len(raw_offset) != 2 or not all(_is_finite_num(v) for v in raw_offset):
        raise FactoryError("INVALID_COMPONENT_SPEC", "anchor_offset must be [dx, dy] finite numbers")
    anchor_offset = [float(raw_offset[0]), float(raw_offset[1])]

    cell = raw.get("cell")
    if cell is not None:
        if not isinstance(cell, (list, tuple)) or len(cell) != 2 or int(cell[0]) < 1 or int(cell[1]) < 1:
            raise FactoryError("INVALID_COMPONENT_SPEC", "cell must be [w, h] >= 1 or null")
        cell = [int(cell[0]), int(cell[1])]

    telegraph = None
    if raw.get("telegraph") is not None:
        telegraph = validate_telegraph_geometry(raw["telegraph"])
    elif kind == "telegraph":
        raise FactoryError("INVALID_TELEGRAPH", f"Telegraph component '{eid}' requires 'telegraph' geometry")

    projectile = None
    if raw.get("projectile") is not None:
        p = raw["projectile"]
        if not isinstance(p, dict):
            raise FactoryError("INVALID_COMPONENT_SPEC", "projectile must be an object")
        speed = float(p.get("speed_px_s", 0.0))
        rng = float(p.get("range_px", 0.0))
        arc = float(p.get("arc_height_px", 0.0))
        if not (_is_finite_nonneg(speed) and _is_finite_nonneg(rng) and _is_finite_nonneg(arc)):
            raise FactoryError("INVALID_COMPONENT_SPEC", "projectile numeric values must be finite and >= 0")
        projectile = {
            "speed_px_s": speed,
            "range_px": rng,
            "arc_height_px": arc,
            "pierce": bool(p.get("pierce", False)),
            "homing": bool(p.get("homing", False)),
        }

    is_debug_only = kind == "telegraph"
    source_kind = str(raw.get("source_kind", "debug_metadata" if is_debug_only else "designed"))
    sheet_path = raw.get("sheet_path")
    sheet_sha256 = raw.get("sheet_sha256")
    atlas_path = raw.get("atlas_path")
    has_real_art = bool(sheet_path or atlas_path) and not is_debug_only and source_kind not in (
        "debug_metadata",
        "placeholder",
        "synthetic_debug",
    )

    return {
        "schema_version": COMPONENT_REGISTRY_SCHEMA_VERSION,
        "effect_id": eid,
        "revision": rev,
        "kind": kind,
        "display_name": display_name,
        "description": str(raw.get("description", "")),
        "layer": str(raw.get("layer", "vfx_only")),
        "fps": fps,
        "frame_count": frame_count,
        "loop": bool(raw.get("loop", kind == "trail")),
        "start_offset_ms": start_offset_ms,
        "anchor_offset": anchor_offset,
        "cell": cell,
        "sheet_path": str(sheet_path) if sheet_path else None,
        "sheet_sha256": str(sheet_sha256) if sheet_sha256 else None,
        "atlas_path": str(atlas_path) if atlas_path else None,
        "telegraph": telegraph,
        "projectile": projectile,
        "canonical_rev": raw.get("canonical_rev", canonical_rev),
        "canonical_rev_hash": raw.get("canonical_rev_hash", canonical_hash),
        "source_kind": source_kind,
        "art_status": "DEBUG_PREVIEW_ONLY" if is_debug_only else ("VERIFIED" if has_real_art else "MISSING_ART"),
        "debug_preview_only": is_debug_only,
        "counts_as_ai_art": False if is_debug_only else bool(has_real_art),
        "spec_path": f"effects/{eid}/{rev}/component.json",
    }


def _register_sheet_if_supplied(
    pdir: Path,
    effect_id: str,
    rev: str,
    source_sheet: Path | None,
) -> tuple[str | None, str | None, list[int] | None]:
    if source_sheet is None:
        return None, None, None
    src = Path(source_sheet)
    info = validate_image_file(src)
    ext = info["format"].lower().replace("jpeg", "jpg")
    rel = f"effects/{effect_id}/{rev}/sheet.{ext}"
    dest = resolve_safe_path(pdir, rel)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if src.resolve() != dest.resolve():
        dest.write_bytes(src.read_bytes())
    return rel, sha256_file(dest), [info["width"], info["height"]]


def add_vfx_component(
    projects_root: Path,
    character_id: str,
    spec: dict[str, Any],
    *,
    sheet_image: Path | None = None,
    allow_existing: bool = False,
) -> dict[str, Any]:
    """Add a first-class VFX/projectile/trail/impact/telegraph component under effects/<id>/<rev>/."""
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    canon_rev, canon_hash = _active_canonical(proj)

    eid = validate_character_id(str(spec.get("effect_id", "")))
    registry = load_component_registry(projects_root, character_id)
    comps = registry.setdefault("components", {})
    if eid in comps and not allow_existing:
        raise FactoryError("COMPONENT_EXISTS", f"Component '{eid}' already exists (pass allow_existing=True to update)")

    rev = "rev_001"
    if eid in comps:
        existing_revs = _list_effect_revs(pdir, eid)
        rev = next_revision_id(existing_revs or [comps[eid]["revision"]])

    merged_raw = dict(spec)
    if sheet_image is not None:
        rel, digest, _ = _register_sheet_if_supplied(pdir, eid, rev, sheet_image)
        merged_raw["sheet_path"] = rel
        merged_raw["sheet_sha256"] = digest
        merged_raw.setdefault("source_kind", "imported_sheet")

    comp = _normalize_component_spec(
        merged_raw,
        effect_id=eid,
        revision=rev,
        canonical_rev=canon_rev,
        canonical_hash=canon_hash,
    )
    spec_path = resolve_safe_path(pdir, comp["spec_path"])
    spec_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(spec_path, comp, sort_keys=True)

    comps[eid] = comp
    _refresh_registry_flags(projects_root, character_id, registry)
    save_component_registry(projects_root, character_id, registry)
    return comp


def _list_effect_revs(pdir: Path, effect_id: str) -> list[str]:
    edir = resolve_safe_path(pdir, f"effects/{effect_id}")
    if not edir.is_dir():
        return []
    return sorted(p.name for p in edir.iterdir() if p.is_dir() and p.name.startswith("rev_"))


def update_vfx_component(
    projects_root: Path,
    character_id: str,
    effect_id: str,
    updates: dict[str, Any],
    *,
    sheet_image: Path | None = None,
    bump_revision: bool = True,
) -> dict[str, Any]:
    """Update a VFX component, bumping revision to preserve history."""
    eid = validate_character_id(effect_id)
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    canon_rev, canon_hash = _active_canonical(proj)

    registry = load_component_registry(projects_root, character_id)
    comps = registry.get("components", {})
    if eid not in comps:
        raise FactoryError("COMPONENT_NOT_FOUND", f"Component '{eid}' not found")

    prev = dict(comps[eid])
    rev = next_revision_id(_list_effect_revs(pdir, eid) or [prev["revision"]]) if bump_revision else prev["revision"]
    merged = {**prev, **updates, "effect_id": eid}
    if sheet_image is not None:
        rel, digest, _ = _register_sheet_if_supplied(pdir, eid, rev, sheet_image)
        merged["sheet_path"] = rel
        merged["sheet_sha256"] = digest
        merged["source_kind"] = updates.get("source_kind", "imported_sheet")

    comp = _normalize_component_spec(
        merged,
        effect_id=eid,
        revision=rev,
        canonical_rev=canon_rev,
        canonical_hash=canon_hash,
    )
    spec_path = resolve_safe_path(pdir, comp["spec_path"])
    spec_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(spec_path, comp, sort_keys=True)

    comps[eid] = comp
    _refresh_registry_flags(projects_root, character_id, registry)
    save_component_registry(projects_root, character_id, registry)
    return comp


def remove_vfx_component(
    projects_root: Path,
    character_id: str,
    effect_id: str,
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Remove a component from active component_registry.json (checks skill_set references)."""
    eid = validate_character_id(effect_id)
    pdir = project_dir_for(projects_root, character_id)
    registry = load_component_registry(projects_root, character_id)
    comps = registry.get("components", {})
    if eid not in comps:
        raise FactoryError("COMPONENT_NOT_FOUND", f"Component '{eid}' not found")

    skill_file = pdir / "skill_set.json"
    if not force and skill_file.is_file():
        sdata = json.loads(skill_file.read_text(encoding="utf-8"))
        refs: list[str] = []
        for sid, srec in sdata.get("skills", {}).items():
            if any(layer.get("effect_id") == eid for layer in srec.get("vfx_layers", [])):
                refs.append(sid)
            elif isinstance(srec.get("projectile"), dict) and srec["projectile"].get("effect_id") == eid:
                refs.append(sid)
        if refs:
            raise FactoryError(
                "COMPONENT_REFERENCED",
                f"Component '{eid}' is referenced by skill(s): {sorted(set(refs))}",
            )

    removed = comps.pop(eid)
    _refresh_registry_flags(projects_root, character_id, registry)
    save_component_registry(projects_root, character_id, registry)
    return {"ok": True, "removed": removed}


def list_vfx_components(
    projects_root: Path,
    character_id: str,
    *,
    kind: str | None = None,
) -> list[dict[str, Any]]:
    """List VFX components in deterministic order, optionally filtered by kind."""
    registry = load_component_registry(projects_root, character_id)
    comps = registry.get("components", {})
    out: list[dict[str, Any]] = []
    for eid in sorted(comps.keys()):
        item = dict(comps[eid])
        if kind is not None and item.get("kind") != kind:
            continue
        out.append(item)
    return out


def _has_real_component_art(pdir: Path, comp: dict[str, Any]) -> bool:
    if comp.get("debug_preview_only") or comp.get("kind") == "telegraph":
        return False
    if comp.get("source_kind") in ("debug_metadata", "placeholder", "synthetic_debug"):
        return False
    for key in ("sheet_path", "atlas_path"):
        rel = comp.get(key)
        if isinstance(rel, str) and rel:
            try:
                p = resolve_safe_path(pdir, rel)
                if p.is_file():
                    return True
            except FactoryError:
                return False
    return False


def _has_real_body_build(pdir: Path, proj: dict[str, Any]) -> bool:
    build_rev = proj.get("current_build_rev")
    if not build_rev:
        return False
    manifest_path = pdir / "builds" / str(build_rev) / "manifest.json"
    return manifest_path.is_file()


def _refresh_registry_flags(projects_root: Path, character_id: str, registry: dict[str, Any]) -> None:
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    comps = registry.get("components", {})
    real_non_telegraph = [
        c for c in comps.values() if c.get("kind") != "telegraph"
    ]
    any_real_vfx = bool(real_non_telegraph) and all(_has_real_component_art(pdir, c) for c in real_non_telegraph)
    registry[BODY_VFX_ENGINE_VALIDATED_KEY] = True
    registry[BODY_VFX_REAL_ART_VALIDATED_KEY] = bool(_has_real_body_build(pdir, proj) and any_real_vfx)


def validate_vfx_components(projects_root: Path, character_id: str) -> dict[str, Any]:
    """Validate all components with explicit engine vs real-art validation separation."""
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    registry = load_component_registry(projects_root, character_id)
    comps = registry.get("components", {})

    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    debug_only_ids: list[str] = []
    missing_art_ids: list[str] = []
    real_art_ids: list[str] = []

    for eid in sorted(comps.keys()):
        comp = comps[eid]
        try:
            validate_character_id(eid)
        except FactoryError as exc:
            errors.append({"effect_id": eid, "code": exc.code, "message": exc.message})
            continue

        if comp.get("kind") not in COMPONENT_KINDS:
            errors.append({"effect_id": eid, "code": "INVALID_COMPONENT_KIND", "message": f"bad kind {comp.get('kind')!r}"})
        if not _is_finite_num(comp.get("fps")) or float(comp.get("fps", 0)) <= 0:
            errors.append({"effect_id": eid, "code": "INVALID_FPS", "message": "fps must be finite and > 0"})
        if int(comp.get("frame_count", 0)) < 1:
            errors.append({"effect_id": eid, "code": "INVALID_FRAME_COUNT", "message": "frame_count must be >= 1"})
        if not _is_finite_nonneg(comp.get("start_offset_ms", 0)):
            errors.append({"effect_id": eid, "code": "INVALID_OFFSET", "message": "start_offset_ms must be finite >= 0"})

        if comp.get("telegraph") is not None:
            try:
                norm_tg = validate_telegraph_geometry(comp["telegraph"])
                if not norm_tg.get("debug_preview_only"):
                    errors.append({"effect_id": eid, "code": "TELEGRAPH_FLAG_MISSING", "message": "telegraph must be debug_preview_only"})
            except FactoryError as exc:
                errors.append({"effect_id": eid, "code": exc.code, "message": exc.message})

        if comp.get("kind") == "telegraph":
            debug_only_ids.append(eid)
            continue

        # Check sheet path containment and sha256 if recorded
        sheet_rel = comp.get("sheet_path")
        if sheet_rel:
            try:
                sp = resolve_safe_path(pdir, str(sheet_rel))
                if not sp.is_file():
                    errors.append({"effect_id": eid, "code": "MISSING_SHEET_FILE", "message": f"Missing sheet: {sheet_rel}"})
                elif comp.get("sheet_sha256"):
                    actual_sha = sha256_file(sp)
                    if actual_sha != comp["sheet_sha256"]:
                        errors.append({"effect_id": eid, "code": "SHA256_MISMATCH", "message": f"Sheet hash drift on {sheet_rel}"})
            except FactoryError as exc:
                errors.append({"effect_id": eid, "code": exc.code, "message": exc.message})

        if _has_real_component_art(pdir, comp):
            real_art_ids.append(eid)
        else:
            missing_art_ids.append(eid)
            warnings.append(
                {"effect_id": eid, "code": "MISSING_VFX_ART", "message": f"Component '{eid}' has metadata only (no real art)."}
            )

    engine_validated = not errors
    real_art_validated = bool(
        engine_validated
        and _has_real_body_build(pdir, proj)
        and len(real_art_ids) > 0
        and len(missing_art_ids) == 0
    )

    return {
        "ok": engine_validated,
        "character_id": character_id,
        "components_count": len(comps),
        BODY_VFX_ENGINE_VALIDATED_KEY: engine_validated,
        BODY_VFX_REAL_ART_VALIDATED_KEY: real_art_validated,
        "real_art_components": real_art_ids,
        "missing_art_components": missing_art_ids,
        "debug_preview_only_components": debug_only_ids,
        "errors": errors,
        "warnings": warnings,
    }


def _load_body_frames_for_state(pdir: Path, proj: dict[str, Any], body_state: str) -> tuple[list[Image.Image], float, list[int]]:
    build_rev = proj.get("current_build_rev")
    if not build_rev:
        return [], 12.0, [int(proj["cell"][0]), int(proj["cell"][1])]
    bdir = pdir / "builds" / str(build_rev)
    mpath = bdir / "manifest.json"
    if not mpath.is_file():
        return [], 12.0, [int(proj["cell"][0]), int(proj["cell"][1])]
    manifest = json.loads(mpath.read_text(encoding="utf-8"))
    st_meta = manifest.get("states", {}).get(body_state)
    if not st_meta:
        raise FactoryError("STATE_NOT_FOUND", f"Body state '{body_state}' not found in build '{build_rev}'")
    pages: dict[int, Image.Image] = {}
    raw_pages = manifest.get("pages", [])
    if isinstance(raw_pages, dict):
        page_iter = [(int(k), v) for k, v in raw_pages.items()]
    else:
        page_iter = [(int(p.get("index", i)) if isinstance(p, dict) else i, p) for i, p in enumerate(raw_pages)]
    for p_idx, p_entry in page_iter:
        rel = str(p_entry.get("path") or p_entry.get("file") or "") if isinstance(p_entry, dict) else str(p_entry)
        with Image.open(resolve_safe_path(bdir, rel)) as im:
            pages[p_idx] = im.convert("RGBA").copy()
    frames: list[Image.Image] = []
    for fr in st_meta.get("frames", []):
        if isinstance(fr, (list, tuple)):
            x, y, w, h = int(fr[0]), int(fr[1]), int(fr[2]), int(fr[3])
            p_idx = int(fr[4]) if len(fr) == 5 else 0
        else:
            rect = fr.get("rect") or [fr["x"], fr["y"], fr["w"], fr["h"]]
            x, y, w, h = (int(v) for v in rect)
            p_idx = int(fr.get("page", 0))
        frames.append(pages[p_idx].crop((x, y, x + w, y + h)))
    cell = [int(manifest["cell"][0]), int(manifest["cell"][1])]
    return frames, float(st_meta.get("fps", 12.0)), cell


def _slice_component_frames(pdir: Path, comp: dict[str, Any]) -> tuple[list[Image.Image], bool]:
    """Slice a horizontal strip sheet if present, else return empty list (honest real-art flag)."""
    sheet_rel = comp.get("sheet_path")
    if not sheet_rel or comp.get("debug_preview_only"):
        return [], False
    sp = resolve_safe_path(pdir, str(sheet_rel))
    if not sp.is_file():
        return [], False
    count = max(1, int(comp.get("frame_count", 1)))
    with Image.open(sp) as im:
        rgba = im.convert("RGBA")
        fw = max(1, rgba.width // count)
        frames = [rgba.crop((i * fw, 0, min(rgba.width, (i + 1) * fw), rgba.height)) for i in range(count)]
    return frames, True


def compose_body_and_vfx(
    projects_root: Path,
    character_id: str,
    *,
    body_state: str,
    effect_id: str,
    timestamps_ms: list[float] | None = None,
    output_dir: Path | None = None,
) -> dict[str, Any]:
    """Sample a time-synced composite of body animation + VFX component (honestly flags debug overlays)."""
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    registry = load_component_registry(projects_root, character_id)
    eid = validate_character_id(effect_id)
    if eid not in registry.get("components", {}):
        raise FactoryError("COMPONENT_NOT_FOUND", f"Component '{eid}' not found")
    comp = registry["components"][eid]

    body_frames, body_fps, cell = _load_body_frames_for_state(pdir, proj, body_state)
    vfx_frames, has_vfx_art = _slice_component_frames(pdir, comp)
    has_body_art = bool(body_frames)

    if not body_frames:
        # Engine-check mode only: never marked as real art!
        body_frames = [Image.new("RGBA", (cell[0], cell[1]), (0, 0, 0, 0))]
    if not vfx_frames:
        if comp.get("telegraph") is not None:
            tg_im = render_telegraph_debug_overlay((cell[0], cell[1]), comp["telegraph"], (cell[0] // 2, cell[1] // 2))
            vfx_frames = [tg_im]
        else:
            vfx_frames = [Image.new("RGBA", (cell[0], cell[1]), (0, 0, 0, 0))]

    ts_list = list(timestamps_ms) if timestamps_ms is not None else [0.0, 100.0, 250.0, 500.0]
    samples: list[dict[str, Any]] = []
    out_dir = Path(output_dir).resolve() if output_dir is not None else None
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)

    for i, t_ms in enumerate(ts_list):
        sampled = sample_body_vfx_composite(
            body_frames=body_frames,
            body_fps=body_fps,
            vfx_frames=vfx_frames,
            vfx_fps=float(comp["fps"]),
            time_ms=float(t_ms),
            body_loop=True,
            vfx_loop=bool(comp.get("loop", False)),
            vfx_start_ms=float(comp.get("start_offset_ms", 0.0)),
            vfx_offset=(int(comp["anchor_offset"][0]), int(comp["anchor_offset"][1])),
            canvas_size=(cell[0], cell[1]),
        )
        rec: dict[str, Any] = {
            "time_ms": sampled["time_ms"],
            "body_frame_index": sampled["body_frame_index"],
            "vfx_frame_index": sampled["vfx_frame_index"],
            "vfx_active": sampled["vfx_active"],
            "rgba_sha256": sampled["rgba_sha256"],
        }
        if out_dir is not None:
            fname = f"composite_{i:02d}_{int(round(float(t_ms)))}ms.png"
            atomic_write_bytes(out_dir / fname, encode_deterministic_png(sampled["image"]))
            rec["output_file"] = fname
        samples.append(rec)

    real_art_validated = bool(has_body_art and has_vfx_art and not comp.get("debug_preview_only"))
    return {
        "ok": True,
        "character_id": character_id,
        "body_state": body_state,
        "effect_id": eid,
        "body_fps": body_fps,
        "vfx_fps": float(comp["fps"]),
        "debug_preview_only": bool(comp.get("debug_preview_only")),
        BODY_VFX_ENGINE_VALIDATED_KEY: True,
        BODY_VFX_REAL_ART_VALIDATED_KEY: real_art_validated,
        "samples": samples,
    }
