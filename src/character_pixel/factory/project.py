"""R1: Versioned Character Factory project layout, input handling, and legacy migration."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from PIL import Image

from character_pixel import STANDARD_CELL, STANDARD_PIVOT
from character_pixel.config import (
    VALID_TIERS,
    atomic_write_bytes,
    atomic_write_json,
    is_valid_snake_case,
    load_build_config,
    normalize_hex_color,
    parse_json_strict,
    sha256_file,
    to_relative_posix,
)
from character_pixel.factory.security import (
    FactoryError,
    check_case_collision,
    next_revision_id,
    resolve_safe_path,
    validate_character_id,
    validate_crop_box,
    validate_image_file,
    validate_revision_id,
)
from character_pixel.pipeline.atlas_pack import encode_deterministic_png
from character_pixel.pipeline.profiles import load_profile

PROJECT_SCHEMA_VERSION = "1.0.0"
VALID_FACINGS: tuple[str, ...] = ("right", "left", "front", "back")
PROJECT_SUBDIRS: tuple[str, ...] = (
    "inputs",
    "canonical",
    "raw",
    "reviews",
    "builds",
)

DEFAULT_CELL_BY_TIER_AND_PROFILE: dict[tuple[str, str], tuple[int, int]] = {
    ("authoring_highres", "standard"): (160, 160),
    ("authoring_highres", "elite"): (192, 192),
    ("authoring_highres", "boss"): (256, 256),
    ("apl_a85_candidate", "standard"): (48, 48),
    ("apl_a85_candidate", "elite"): (64, 64),
    ("apl_a85_candidate", "boss"): (160, 160),
    ("apl_legacy_9state", "standard"): (192, 192),
    ("apl_legacy_9state", "elite"): (192, 192),
    ("apl_legacy_9state", "boss"): (192, 192),
}


def project_dir_for(projects_root: Path, character_id: str) -> Path:
    """Resolve and validate the directory path for a character project."""
    cid = validate_character_id(character_id)
    root = Path(projects_root).resolve()
    if root.exists():
        check_case_collision(root, cid)
    return resolve_safe_path(root, cid)


def _default_cell_for(profile_id: str, tier: str) -> tuple[int, int]:
    return DEFAULT_CELL_BY_TIER_AND_PROFILE.get((profile_id, tier), STANDARD_CELL)


def _default_pivot_for(cell: tuple[int, int]) -> tuple[int, int]:
    cw, ch = cell
    return (cw // 2, max(1, ch - max(4, ch // 24)))


def init_project(
    projects_root: Path,
    character_id: str,
    *,
    tier: str = "standard",
    role: str = "combatant",
    facing: str = "right",
    profile: str = "apl_legacy_9state",
    key_color: str = "#00FF00",
    cell: tuple[int, int] | None = None,
    pivot: tuple[int, int] | None = None,
    body_anchor: dict[str, Any] | None = None,
    display_scale: float = 1.0,
    state_selection: list[str] | None = None,
    notes: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Create a versioned standalone factory project under projects_root/<character_id>/."""
    cid = validate_character_id(character_id)
    if tier not in VALID_TIERS:
        raise FactoryError("INVALID_TIER", f"Tier must be one of {VALID_TIERS}, got {tier!r}")
    if facing not in VALID_FACINGS:
        raise FactoryError("INVALID_FACING", f"Facing must be one of {VALID_FACINGS}, got {facing!r}")
    if not isinstance(role, str) or not role.strip():
        raise FactoryError("INVALID_ROLE", "Role must be a non-empty string")
    if float(display_scale) <= 0:
        raise FactoryError("INVALID_DISPLAY_SCALE", f"display_scale must be > 0, got {display_scale}")

    prof = load_profile(profile)
    key_hex = normalize_hex_color(key_color)

    resolved_cell = tuple(int(v) for v in (cell if cell is not None else _default_cell_for(prof.profile_id, tier)))
    if len(resolved_cell) != 2 or resolved_cell[0] < 16 or resolved_cell[1] < 16:
        raise FactoryError("INVALID_CELL", f"Cell must be [w, h] >= 16, got {resolved_cell!r}")
    resolved_pivot = tuple(int(v) for v in (pivot if pivot is not None else _default_pivot_for(resolved_cell)))
    if (
        len(resolved_pivot) != 2
        or resolved_pivot[0] < 0
        or resolved_pivot[1] < 0
        or resolved_pivot[0] > resolved_cell[0]
        or resolved_pivot[1] > resolved_cell[1]
    ):
        raise FactoryError("INVALID_PIVOT", f"Pivot {resolved_pivot} out of bounds for cell {resolved_cell}")

    if state_selection is not None:
        if not state_selection:
            raise FactoryError("INVALID_STATES", "state_selection cannot be empty")
        states: list[str] = []
        seen_low: set[str] = set()
        for s in state_selection:
            if not is_valid_snake_case(s):
                raise FactoryError("INVALID_STATE_NAME", f"State name must be ASCII snake_case: {s!r}")
            if s.lower() in seen_low:
                raise FactoryError("CASE_COLLISION", f"Duplicate/case-colliding state {s!r}")
            seen_low.add(s.lower())
            states.append(s)
    else:
        states = list(prof.tier_role_states.get(tier, prof.row_order))

    root = Path(projects_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    pdir = project_dir_for(root, cid)
    proj_file = pdir / "project.json"
    if proj_file.exists() and not force:
        raise FactoryError("PROJECT_EXISTS", f"Project '{cid}' already exists (pass force=True to overwrite metadata)")

    for sub in PROJECT_SUBDIRS:
        (pdir / sub).mkdir(parents=True, exist_ok=True)
    for st in states:
        (pdir / "raw" / st).mkdir(parents=True, exist_ok=True)

    anchor_cfg: dict[str, Any] = {
        "x": int(resolved_pivot[0]),
        "y": int(resolved_pivot[1]),
        "target_body_width": None,
        "safe_margin": 4,
    }
    if body_anchor:
        if "x" in body_anchor:
            anchor_cfg["x"] = int(body_anchor["x"])
        if "y" in body_anchor:
            anchor_cfg["y"] = int(body_anchor["y"])
        if "target_body_width" in body_anchor and body_anchor["target_body_width"] is not None:
            anchor_cfg["target_body_width"] = int(body_anchor["target_body_width"])
        if "safe_margin" in body_anchor:
            anchor_cfg["safe_margin"] = int(body_anchor["safe_margin"])

    project_data: dict[str, Any] = {
        "schema_version": PROJECT_SCHEMA_VERSION,
        "character_id": cid,
        "tier": tier,
        "role": role.strip(),
        "facing": facing,
        "profile": prof.profile_id,
        "key_color": key_hex,
        "cell": [resolved_cell[0], resolved_cell[1]],
        "pivot": [resolved_pivot[0], resolved_pivot[1]],
        "body_anchor": anchor_cfg,
        "display_scale": float(display_scale),
        "state_selection": states,
        "status": "PENDING",
        "current_canonical_rev": None,
        "approved_canonical_rev": None,
        "current_build_rev": None,
        "inputs": {},
        "revisions": {
            "canonical": {},
            "raw": {},
            "builds": {},
        },
        "releases": [],
        "license": {
            "code": "MIT",
            "assets": "OWNER-RIGHTS-RESERVED",
        },
        "owner_approved": False,
        "game_integration_ready": False,
        "notes": notes,
        "migrated_from": None,
    }
    atomic_write_json(proj_file, project_data, sort_keys=True)
    return project_data


def load_project(projects_root: Path, character_id: str) -> dict[str, Any]:
    """Load and validate project.json for character_id."""
    pdir = project_dir_for(projects_root, character_id)
    proj_file = resolve_safe_path(pdir, "project.json")
    if not proj_file.is_file():
        raise FactoryError("PROJECT_NOT_FOUND", f"Project '{character_id}' not found")
    try:
        data, dup_keys = parse_json_strict(proj_file.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, ValueError) as exc:
        raise FactoryError("INVALID_PROJECT_JSON", f"Malformed project.json for '{character_id}': {exc}") from exc
    if dup_keys:
        raise FactoryError("INVALID_PROJECT_JSON", f"Duplicate keys in project.json: {', '.join(dup_keys)}")
    if not isinstance(data, dict) or data.get("character_id") != character_id:
        raise FactoryError("INVALID_PROJECT_JSON", f"project.json character_id mismatch for '{character_id}'")
    # Standalone factory NEVER reports game_integration_ready=True
    data["game_integration_ready"] = False
    return data


def save_project(projects_root: Path, project_data: dict[str, Any]) -> Path:
    """Atomically persist project.json while enforcing game_integration_ready=False."""
    cid = validate_character_id(str(project_data.get("character_id", "")))
    pdir = project_dir_for(projects_root, cid)
    pdir.mkdir(parents=True, exist_ok=True)
    payload = dict(project_data)
    payload["game_integration_ready"] = False
    proj_file = resolve_safe_path(pdir, "project.json")
    atomic_write_json(proj_file, payload, sort_keys=True)
    return proj_file


def list_projects(projects_root: Path) -> list[dict[str, Any]]:
    """List all valid character factory projects sorted by character_id."""
    root = Path(projects_root).resolve()
    if not root.is_dir():
        return []
    projects: list[dict[str, Any]] = []
    for entry in sorted(root.iterdir(), key=lambda p: p.name):
        if not entry.is_dir() or entry.is_symlink():
            continue
        if not is_valid_snake_case(entry.name):
            continue
        if not (entry / "project.json").is_file():
            continue
        try:
            proj = load_project(root, entry.name)
            projects.append(proj)
        except FactoryError:
            continue
    return projects


def import_project_reference(
    projects_root: Path,
    character_id: str,
    source_image: Path,
    *,
    crop_box: tuple[int, int, int, int] | list[int] | None = None,
    allow_replace: bool = False,
) -> dict[str, Any]:
    """Import a PNG/JPEG/WebP reference image into inputs/ without altering immutable originals."""
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    src = Path(source_image)
    info = validate_image_file(src)

    ref_dest = resolve_safe_path(pdir, "inputs/reference.png")
    orig_ext = info["format"].lower().replace("jpeg", "jpg")
    orig_dest = resolve_safe_path(pdir, f"inputs/original.{orig_ext}")

    if orig_dest.exists() and not allow_replace:
        raise FactoryError(
            "IMMUTABLE_INPUT_EXISTS",
            f"Original reference already exists at inputs/original.{orig_ext}; pass allow_replace=True to replace",
        )

    orig_dest.parent.mkdir(parents=True, exist_ok=True)
    if src.resolve() != orig_dest.resolve():
        shutil.copy2(src, orig_dest)
    orig_sha = sha256_file(orig_dest)

    with Image.open(orig_dest) as im:
        rgba = im.convert("RGBA")
        if crop_box is not None:
            box = validate_crop_box(crop_box, rgba.width, rgba.height)
            cropped = rgba.crop(box)
            crop_rel = "inputs/crop_preview.png"
            atomic_write_bytes(resolve_safe_path(pdir, crop_rel), encode_deterministic_png(cropped))
            working_img = cropped
            crop_list: list[int] | None = list(box)
        else:
            crop_rel = None
            working_img = rgba
            crop_list = None
        atomic_write_bytes(ref_dest, encode_deterministic_png(working_img))

    ref_sha = sha256_file(ref_dest)
    ref_rel = to_relative_posix(ref_dest, pdir)
    orig_rel = to_relative_posix(orig_dest, pdir)

    proj.setdefault("inputs", {})["reference"] = {
        "original_path": orig_rel,
        "original_sha256": orig_sha,
        "original_format": info["format"],
        "original_size": [info["width"], info["height"]],
        "reference_path": ref_rel,
        "reference_sha256": ref_sha,
        "reference_size": [working_img.width, working_img.height],
        "crop_preview_path": crop_rel,
        "crop_box": crop_list,
    }
    save_project(projects_root, proj)
    return dict(proj["inputs"]["reference"])


def extract_crop_preview(
    projects_root: Path,
    character_id: str,
    crop_box: tuple[int, int, int, int] | list[int],
    *,
    apply_to_reference: bool = False,
) -> dict[str, Any]:
    """Generate inputs/crop_preview.png from the immutable original without modifying it."""
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    ref_info = proj.get("inputs", {}).get("reference")
    if not ref_info:
        raise FactoryError("MISSING_REFERENCE", f"Project '{character_id}' has no imported reference image")

    orig_rel = ref_info["original_path"]
    orig_path = resolve_safe_path(pdir, orig_rel)
    if not orig_path.is_file():
        raise FactoryError("MISSING_REFERENCE", f"Original reference missing: {orig_rel}")

    with Image.open(orig_path) as im:
        rgba = im.convert("RGBA")
        box = validate_crop_box(crop_box, rgba.width, rgba.height)
        cropped = rgba.crop(box)

    preview_rel = "inputs/crop_preview.png"
    preview_path = resolve_safe_path(pdir, preview_rel)
    atomic_write_bytes(preview_path, encode_deterministic_png(cropped))
    preview_sha = sha256_file(preview_path)

    ref_info["crop_preview_path"] = preview_rel
    ref_info["crop_box"] = list(box)
    if apply_to_reference:
        ref_dest = resolve_safe_path(pdir, "inputs/reference.png")
        atomic_write_bytes(ref_dest, encode_deterministic_png(cropped))
        ref_info["reference_sha256"] = sha256_file(ref_dest)
        ref_info["reference_size"] = [cropped.width, cropped.height]

    save_project(projects_root, proj)
    return {
        "original_path": orig_rel,
        "original_sha256": ref_info["original_sha256"],
        "crop_preview_path": preview_rel,
        "crop_preview_sha256": preview_sha,
        "crop_box": list(box),
        "size": [cropped.width, cropped.height],
        "applied_to_reference": apply_to_reference,
    }


def register_canonical_candidate(
    projects_root: Path,
    character_id: str,
    source_image: Path,
    *,
    rev: str | None = None,
    notes: str | None = None,
    source_kind: str = "imported",
) -> dict[str, Any]:
    """Register a canonical sprite candidate under canonical/<rev>/ (never auto-approved)."""
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    src = Path(source_image)
    info = validate_image_file(src)

    canon_revs = proj.setdefault("revisions", {}).setdefault("canonical", {})
    rev_id = validate_revision_id(rev) if rev is not None else next_revision_id(list(canon_revs.keys()))
    rev_dir = resolve_safe_path(pdir, f"canonical/{rev_id}")
    rev_dir.mkdir(parents=True, exist_ok=True)

    dest = resolve_safe_path(pdir, f"canonical/{rev_id}/canonical.png")
    with Image.open(src) as im:
        rgba = im.convert("RGBA")
        atomic_write_bytes(dest, encode_deterministic_png(rgba))
        cw, ch = rgba.size

    digest = sha256_file(dest)
    rel_path = to_relative_posix(dest, pdir)
    meta = {
        "revision": rev_id,
        "path": rel_path,
        "sha256": digest,
        "size": [cw, ch],
        "source_format": info["format"],
        "source_kind": source_kind,
        "approval_status": "PROVISIONAL",
        "manual_owner_approved": False,
        "notes": notes,
    }
    atomic_write_json(rev_dir / "metadata.json", meta, sort_keys=True)

    canon_revs[rev_id] = meta
    proj["current_canonical_rev"] = rev_id
    # Never auto-approve a new canonical revision
    if proj.get("approved_canonical_rev") != rev_id:
        proj["owner_approved"] = False
    save_project(projects_root, proj)
    return meta


def approve_canonical(
    projects_root: Path,
    character_id: str,
    rev: str | None = None,
    *,
    reviewer: str = "owner",
    notes: str | None = None,
) -> dict[str, Any]:
    """Explicitly mark a canonical revision as APPROVED by human/owner."""
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    canon_revs = proj.get("revisions", {}).get("canonical", {})
    target_rev = validate_revision_id(rev or str(proj.get("current_canonical_rev") or ""))
    if target_rev not in canon_revs:
        raise FactoryError("CANONICAL_REV_NOT_FOUND", f"Canonical revision '{target_rev}' not found")

    meta_path = resolve_safe_path(pdir, f"canonical/{target_rev}/metadata.json")
    meta = dict(canon_revs[target_rev])
    meta["approval_status"] = "APPROVED"
    meta["manual_owner_approved"] = True
    meta["reviewer"] = reviewer
    meta["notes"] = notes
    atomic_write_json(meta_path, meta, sort_keys=True)

    canon_revs[target_rev] = meta
    proj["current_canonical_rev"] = target_rev
    proj["approved_canonical_rev"] = target_rev
    save_project(projects_root, proj)
    return meta


def migrate_legacy_config(
    legacy_config_path: Path,
    projects_root: Path,
    *,
    character_id: str | None = None,
    profile: str = "apl_legacy_9state",
    role: str = "combatant",
    facing: str = "right",
    copy_assets: bool = True,
    force: bool = False,
) -> dict[str, Any]:
    """Migrate an existing configs/*.json workspace into projects/<id>/ without modifying source."""
    cfg = load_build_config(Path(legacy_config_path))
    cid = validate_character_id(character_id or cfg.id)
    states = [st.name for st in cfg.states]

    proj = init_project(
        projects_root,
        cid,
        tier=cfg.tier,
        role=role,
        facing=facing,
        profile=cfg.profile or profile,
        key_color=cfg.key_color,
        cell=cfg.cell,
        pivot=cfg.pivot,
        body_anchor={
            "x": cfg.pivot[0],
            "y": cfg.pivot[1],
            "target_body_width": cfg.target_body_width,
            "safe_margin": cfg.safe_margin,
        },
        state_selection=states,
        notes=cfg.notes,
        force=force,
    )
    proj["license"] = cfg.license
    proj["migrated_from"] = Path(legacy_config_path).name
    pdir = project_dir_for(projects_root, cid)
    save_project(projects_root, proj)

    copied_ref = None
    copied_canon = None
    copied_states: list[str] = []

    if copy_assets:
        if cfg.reference_path:
            ref_src = cfg.base_dir / cfg.reference_path
            if ref_src.is_file():
                copied_ref = import_project_reference(projects_root, cid, ref_src, allow_replace=force)
        if cfg.canonical_path:
            can_src = cfg.base_dir / cfg.canonical_path
            if can_src.is_file():
                copied_canon = register_canonical_candidate(
                    projects_root,
                    cid,
                    can_src,
                    rev="rev_001",
                    source_kind="legacy_migrated",
                )
        proj = load_project(projects_root, cid)
        raw_revs = proj.setdefault("revisions", {}).setdefault("raw", {})
        for st in cfg.states:
            src_sheet = cfg.base_dir / st.source
            if not src_sheet.is_file():
                continue
            src_info = validate_image_file(src_sheet)
            src_ext = src_info["format"].lower().replace("jpeg", "jpg")
            dest_dir = resolve_safe_path(pdir, f"raw/{st.name}/rev_001")
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest_sheet = resolve_safe_path(pdir, f"raw/{st.name}/rev_001/sheet.{src_ext}")
            shutil.copy2(src_sheet, dest_sheet)
            digest = sha256_file(dest_sheet)
            raw_revs.setdefault(st.name, {})["rev_001"] = {
                "revision": "rev_001",
                "path": to_relative_posix(dest_sheet, pdir),
                "sha256": digest,
                "format": src_info["format"],
                "grid": f"{st.rows}x{st.cols}",
                "frames": st.expected_frames,
                "fps": st.fps,
                "loop": st.loop,
                "hold": st.hold,
                "events": list(st.events),
                "source_kind": "legacy_migrated",
                "canonical_rev": "rev_001" if copied_canon else None,
                "canonical_hash": copied_canon["sha256"] if copied_canon else None,
            }
            copied_states.append(st.name)
        if copied_states:
            proj["status"] = "GENERATED"
        save_project(projects_root, proj)

    return {
        "project": proj,
        "copied_reference": copied_ref is not None,
        "copied_canonical": copied_canon is not None,
        "copied_states": copied_states,
    }
