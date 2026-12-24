"""R7: Multi-phase boss factory (phase_manifest.json + phases/<phase_id>/<rev>/), normalization & strict runtime validator."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from character_pixel.config import (
    atomic_write_json,
    is_valid_snake_case,
    normalize_hex_color,
    parse_json_strict,
    sha256_file,
)
from character_pixel.factory.playback_contract import (
    check_phase_clip_ownership,
    resolve_phase_ownership,
)
from character_pixel.factory.project import load_project, project_dir_for
from character_pixel.factory.security import (
    FactoryError,
    next_revision_id,
    resolve_safe_path,
    validate_character_id,
    validate_image_file,
    validate_revision_id,
    validate_safe_relpath,
)
from character_pixel.factory.skills import load_skill_set
from character_pixel.factory.vfx_components import (
    DEFAULT_MAX_ATLAS_PAGE,
    MAX_OPAQUE_KEY_RATIO,
    PROCESSING_VERSION,
    _rgba_sha256,
    compute_opaque_key_ratio,
    load_component_registry,
    normalize_sheet_to_rgba_atlas,
    parse_grid_spec,
)

from PIL import Image

BOSS_PHASE_SCHEMA_VERSION = "1.0.0"
PHASE_REQUIRED_COMBAT_CLIPS: tuple[str, ...] = ("idle", "attack", "cast", "ultimate", "hit", "defeat")
_RASTER_EXTS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".webp"})
_NON_PNG_EXTS: frozenset[str] = frozenset({".jpg", ".jpeg", ".webp"})
_PLACEHOLDER_SOURCE_KINDS: frozenset[str] = frozenset(
    {"debug_metadata", "placeholder", "synthetic_debug", "fixture", "synthetic", "mock", "fake"}
)


def _verify_normalized_atlas_bundle(
    pdir: Path,
    atlas_manifest_rel: str,
    qa_rel: str | None = None,
    *,
    source_rel: str | None = None,
    key_color: str = "#00FF00",
    max_opaque_key_ratio: float = MAX_OPAQUE_KEY_RATIO,
) -> dict[str, Any]:
    """Verify a normalized transparent RGBA PNG atlas + QA JSON on disk."""
    issues: list[str] = []
    try:
        am_path = resolve_safe_path(pdir, atlas_manifest_rel)
    except FactoryError as exc:
        return {"ok": False, "stale": False, "opaque_key_max": 1.0, "issues": [f"{exc.code}:{exc.message}"]}

    if not am_path.is_file():
        return {"ok": False, "stale": False, "opaque_key_max": 1.0, "issues": [f"MISSING_MANIFEST:{atlas_manifest_rel}"]}

    try:
        am = json.loads(am_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        return {"ok": False, "stale": False, "opaque_key_max": 1.0, "issues": [f"INVALID_MANIFEST:{exc}"]}

    qa_path = resolve_safe_path(pdir, qa_rel) if qa_rel else (am_path.parent / "normalization_qa.json")
    if not qa_path.is_file():
        return {"ok": False, "stale": False, "opaque_key_max": 1.0, "issues": ["MISSING_NORMALIZATION_QA"]}
    try:
        qa = json.loads(qa_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        return {"ok": False, "stale": False, "opaque_key_max": 1.0, "issues": [f"INVALID_QA:{exc}"]}

    stale = False
    if am.get("processing_version") != PROCESSING_VERSION or qa.get("processing_version") != PROCESSING_VERSION:
        stale = True
        issues.append("STALE_PROCESSING_VERSION")

    if source_rel:
        try:
            sp = resolve_safe_path(pdir, source_rel)
            if sp.is_file():
                actual_src_sha = sha256_file(sp)
                if am.get("source_sha256") != actual_src_sha or qa.get("source_sha256") != actual_src_sha:
                    stale = True
                    issues.append("STALE_SOURCE_SHA256")
        except FactoryError as exc:
            issues.append(f"{exc.code}:{exc.message}")

    if qa.get("qa_status") != "PASS":
        issues.append(f"QA_FAIL:{qa.get('qa_issues')}")
    if not qa.get("atlas_roundtrip_ok", False):
        issues.append("ATLAS_ROUNDTRIP_FAILED")

    max_key_ratio = float((qa.get("opaque_key_ratio") or {}).get("max", 1.0))
    if max_key_ratio > max_opaque_key_ratio:
        issues.append(f"OPAQUE_KEY_FLOOD:{max_key_ratio:.4f}")

    pages = am.get("pages") or []
    if not pages:
        issues.append("EMPTY_ATLAS_PAGES")
        return {"ok": False, "stale": stale, "opaque_key_max": max_key_ratio, "issues": issues}

    loaded_pages: dict[int, Image.Image] = {}
    for p_entry in pages:
        p_idx = int(p_entry["index"])
        p_rel = str(p_entry["path"])
        p_file = resolve_safe_path(am_path.parent, p_rel)
        if not p_file.is_file():
            issues.append(f"MISSING_PAGE:{p_rel}")
            continue
        if p_file.suffix.lower() != ".png":
            issues.append(f"RAW_JPEG_IN_RUNTIME:{p_rel}")
            continue
        if p_entry.get("sha256") and sha256_file(p_file) != p_entry["sha256"]:
            issues.append(f"PAGE_CHECKSUM_MISMATCH:{p_rel}")
            continue
        try:
            with Image.open(p_file) as pim:
                if pim.format != "PNG":
                    issues.append(f"NON_PNG_FORMAT:{p_rel}")
                    continue
                if pim.width > 1024 or pim.height > 1024:
                    issues.append(f"ATLAS_TOO_LARGE:{pim.width}x{pim.height}")
                    continue
                loaded_pages[p_idx] = pim.convert("RGBA").copy()
        except Exception as exc:
            issues.append(f"UNREADABLE_PAGE:{p_rel}:{exc}")

    # Check frame hashes match atlas
    frames = am.get("frames") or []
    if not frames:
        issues.append("EMPTY_FRAMES")
    for fe in frames:
        p_idx = int(fe.get("page", 0))
        if p_idx not in loaded_pages:
            issues.append(f"MISSING_FRAME_PAGE:{fe.get('index')}")
            break
        x, y, w, h = (int(v) for v in fe["rect"])
        pim = loaded_pages[p_idx]
        if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > pim.width or y + h > pim.height:
            issues.append(f"OUT_OF_BOUNDS_RECT:{fe.get('index')}")
            break
        crop = pim.crop((x, y, x + w, y + h))
        if fe.get("decoded_rgba_hash") and _rgba_sha256(crop) != fe["decoded_rgba_hash"]:
            issues.append(f"FRAME_HASH_MISMATCH:{fe.get('index')}")
            break
        kr = float(compute_opaque_key_ratio(crop, am.get("key_color") or key_color)["opaque_key_ratio"])
        max_key_ratio = max(max_key_ratio, kr)
        if kr > max_opaque_key_ratio:
            issues.append(f"OPAQUE_KEY_FLOOD_FRAME:{fe.get('index')}:{kr:.4f}")
            break

    return {
        "ok": not issues,
        "stale": stale,
        "opaque_key_max": round(max_key_ratio, 6),
        "frame_count": len(frames),
        "atlas_manifest": am,
        "qa": qa,
        "issues": issues,
    }


def _check_single_file_ref(pdir: Path, ref_val: str) -> tuple[bool, bool, str | None, str | None]:
    """Check if a file ref exists and is valid raster. Returns (exists_valid, is_non_png, err_code, err_detail)."""
    try:
        resolved = resolve_safe_path(pdir, ref_val)
    except FactoryError as exc:
        return False, False, exc.code, ref_val
    if not resolved.is_file():
        return False, False, "MISSING_FILE", ref_val
    ext = resolved.suffix.lower()
    if ext in _RASTER_EXTS:
        try:
            info = validate_image_file(resolved)
        except FactoryError as exc:
            return False, False, exc.code, ref_val
        return True, info["format"].upper() != "PNG", None, None
    try:
        if resolved.stat().st_size == 0:
            return False, False, "EMPTY_FILE", ref_val
        resolved.read_bytes()
    except OSError:
        return False, False, "UNREADABLE_FILE", ref_val
    return True, False, None, None


def resolve_phase_art_status(
    pdir: Path,
    phase_rec: dict[str, Any],
    *,
    build_manifest: dict[str, Any] | None = None,
    key_color: str = "#00FF00",
    max_opaque_key_ratio: float = MAX_OPAQUE_KEY_RATIO,
) -> dict[str, Any]:
    """Derive truthful CP-05.2 phase art status distinguishing:
    DESIGNED, MISSING_ART, APPEARANCE_PRESENT, TRANSITION_NORMALIZED,
    PHASE_CLIPS_COMPLETE, PHASE_RUNTIME_VERIFIED.

    A raw JPEG alone NEVER passes production / PHASE_RUNTIME_VERIFIED.
    """
    pid = str(phase_rec.get("phase_id") or "")
    appearance = phase_rec.get("phase_appearance_ref")
    trans_anim = phase_rec.get("transition_animation_ref")
    norm_app_rel = phase_rec.get("normalized_appearance_path")
    norm_app_qa = phase_rec.get("normalized_appearance_qa_path")
    norm_trans_rel = phase_rec.get("normalized_transition_path")
    norm_trans_qa = phase_rec.get("normalized_transition_qa_path")
    combat_clips = phase_rec.get("combat_clips") if isinstance(phase_rec.get("combat_clips"), dict) else {}

    refs: list[tuple[str, str]] = []
    if isinstance(appearance, str) and appearance.strip():
        refs.append(("phase_appearance_ref", appearance.strip()))
    if isinstance(trans_anim, str) and trans_anim.strip():
        refs.append(("transition_animation_ref", trans_anim.strip()))

    verified: list[str] = []
    missing: list[str] = []
    invalid: list[str] = []
    raw_jpeg_refs: list[str] = []
    qa_stale = False
    opaque_key_max = 0.0

    placeholder_flagged = bool(
        phase_rec.get("debug_preview_only")
        or phase_rec.get("is_placeholder")
        or phase_rec.get("is_fixture")
        or str(phase_rec.get("source_kind", "")).lower() in _PLACEHOLDER_SOURCE_KINDS
    )

    known_build_states: set[str] = set()
    if isinstance(build_manifest, dict):
        known_build_states = set((build_manifest.get("states") or {}).keys())

    appearance_present = False
    appearance_normalized = False
    transition_present = False
    transition_normalized = False

    # Inspect appearance ref
    app_is_non_png = False
    if isinstance(appearance, str) and appearance.strip():
        ref_val = appearance.strip()
        if "/" in ref_val or "." in Path(ref_val).name:
            ok, is_non_png, err_code, _ = _check_single_file_ref(pdir, ref_val)
            if ok:
                verified.append(f"phase_appearance_ref:{ref_val}")
                appearance_present = True
                app_is_non_png = is_non_png
            elif err_code == "MISSING_FILE":
                missing.append(f"phase_appearance_ref:{ref_val}")
            else:
                invalid.append(f"phase_appearance_ref:{err_code}:{ref_val}")
        elif ref_val in known_build_states:
            verified.append(f"phase_appearance_ref:state:{ref_val}")
            appearance_present = True
            appearance_normalized = True
        else:
            missing.append(f"phase_appearance_ref:{ref_val}")

    if isinstance(norm_app_rel, str) and norm_app_rel.strip():
        chk = _verify_normalized_atlas_bundle(
            pdir,
            norm_app_rel.strip(),
            norm_app_qa if isinstance(norm_app_qa, str) else None,
            source_rel=appearance if (isinstance(appearance, str) and "/" in appearance) else None,
            key_color=key_color,
            max_opaque_key_ratio=max_opaque_key_ratio,
        )
        opaque_key_max = max(opaque_key_max, float(chk["opaque_key_max"]))
        if chk["stale"]:
            qa_stale = True
        if chk["ok"]:
            appearance_present = True
            appearance_normalized = True
            verified.append(f"normalized_appearance_path:{norm_app_rel.strip()}")
        else:
            invalid.append(f"normalized_appearance_path:{','.join(chk['issues'])}:{norm_app_rel.strip()}")

    if app_is_non_png and not appearance_normalized:
        raw_jpeg_refs.append(f"phase_appearance_ref:{appearance.strip()}")

    # Inspect transition ref
    trans_is_non_png = False
    if isinstance(trans_anim, str) and trans_anim.strip():
        ref_val = trans_anim.strip()
        if "/" in ref_val or "." in Path(ref_val).name:
            ok, is_non_png, err_code, _ = _check_single_file_ref(pdir, ref_val)
            if ok:
                verified.append(f"transition_animation_ref:{ref_val}")
                transition_present = True
                trans_is_non_png = is_non_png
            elif err_code == "MISSING_FILE":
                missing.append(f"transition_animation_ref:{ref_val}")
            else:
                invalid.append(f"transition_animation_ref:{err_code}:{ref_val}")
        elif ref_val in known_build_states:
            verified.append(f"transition_animation_ref:state:{ref_val}")
            transition_present = True
            transition_normalized = True
        else:
            missing.append(f"transition_animation_ref:{ref_val}")

    if isinstance(norm_trans_rel, str) and norm_trans_rel.strip():
        chk = _verify_normalized_atlas_bundle(
            pdir,
            norm_trans_rel.strip(),
            norm_trans_qa if isinstance(norm_trans_qa, str) else None,
            source_rel=trans_anim if (isinstance(trans_anim, str) and "/" in trans_anim) else None,
            key_color=key_color,
            max_opaque_key_ratio=max_opaque_key_ratio,
        )
        opaque_key_max = max(opaque_key_max, float(chk["opaque_key_max"]))
        if chk["stale"]:
            qa_stale = True
        if chk["ok"]:
            transition_present = True
            transition_normalized = True
            verified.append(f"normalized_transition_path:{norm_trans_rel.strip()}")
        else:
            invalid.append(f"normalized_transition_path:{','.join(chk['issues'])}:{norm_trans_rel.strip()}")

    if trans_is_non_png and not transition_normalized:
        raw_jpeg_refs.append(f"transition_animation_ref:{trans_anim.strip()}")

    # Determine if this phase is a base form (shares main build clips) vs alternate form (requires own Phase 2+ clips)
    raw_order = phase_rec.get("order")
    if isinstance(raw_order, bool) or not isinstance(raw_order, int) or raw_order < 0:
        is_base_order = False
    else:
        is_base_order = (int(raw_order) == 0 and pid == "phase_1")
    is_base_phase = is_base_order and not (
        appearance or norm_app_rel or trans_anim or norm_trans_rel or combat_clips
    )
    if is_base_order and not trans_anim and not norm_trans_rel:
        # Starting boss phase has no preceding phase to transition from
        transition_normalized = True

    # Validate cross-phase clip ownership on all declared refs (authoring mode)
    ownership_target_pid = pid or ""
    if ownership_target_pid:
        for rk, rv, ck in (
            ("normalized_appearance_path", norm_app_rel, "appearance"),
            ("normalized_transition_path", norm_trans_rel, "transition"),
        ):
            if isinstance(rv, str) and rv.strip():
                own_issues = check_phase_clip_ownership(
                    phase_id=ownership_target_pid,
                    is_base_phase=is_base_order,
                    clip_kind=ck,
                    clip_name=rk,
                    ref_path=rv,
                    require_runtime_namespace=False,
                )
                for oi in own_issues:
                    invalid.append(f"{rk}:{oi['code']}:{oi['message']}")
        for st_k, c_ent in sorted(combat_clips.items()):
            if isinstance(c_ent, dict) and isinstance(c_ent.get("atlas_manifest_path"), str) and c_ent["atlas_manifest_path"].strip():
                own_issues = check_phase_clip_ownership(
                    phase_id=ownership_target_pid,
                    is_base_phase=is_base_order,
                    clip_kind="combat_clip",
                    clip_name=st_k,
                    ref_path=c_ent["atlas_manifest_path"],
                    require_runtime_namespace=False,
                )
                for oi in own_issues:
                    invalid.append(f"combat_clip_{st_k}:{oi['code']}:{oi['message']}")

    verified_combat_clips: list[str] = []
    missing_combat_clips: list[str] = []

    if is_base_phase:
        for st in PHASE_REQUIRED_COMBAT_CLIPS:
            if st in known_build_states:
                verified_combat_clips.append(st)
            else:
                missing_combat_clips.append(st)
        appearance_present = bool(verified_combat_clips)
        appearance_normalized = bool(verified_combat_clips)
        transition_normalized = True
    else:
        for st in PHASE_REQUIRED_COMBAT_CLIPS:
            c_entry = combat_clips.get(st)
            if isinstance(c_entry, dict):
                am_rel = c_entry.get("atlas_manifest_path")
                qa_rel = c_entry.get("normalized_qa_path")
                src_rel = c_entry.get("sheet_path")
                if isinstance(am_rel, str) and am_rel.strip():
                    chk = _verify_normalized_atlas_bundle(
                        pdir,
                        am_rel.strip(),
                        qa_rel if isinstance(qa_rel, str) else None,
                        source_rel=src_rel if isinstance(src_rel, str) else None,
                        key_color=key_color,
                        max_opaque_key_ratio=max_opaque_key_ratio,
                    )
                    opaque_key_max = max(opaque_key_max, float(chk["opaque_key_max"]))
                    if chk["stale"]:
                        qa_stale = True
                    if chk["ok"]:
                        verified_combat_clips.append(st)
                        verified.append(f"combat_clip:{st}:{am_rel.strip()}")
                    else:
                        invalid.append(f"combat_clip_{st}:{','.join(chk['issues'])}:{am_rel.strip()}")
                        missing_combat_clips.append(st)
                else:
                    if isinstance(src_rel, str) and Path(src_rel).suffix.lower() in _NON_PNG_EXTS:
                        raw_jpeg_refs.append(f"combat_clip:{st}:{src_rel}")
                    missing_combat_clips.append(st)
            elif st == "idle" and appearance_normalized:
                # Normalized appearance sheet doubles as idle clip when explicitly not overridden
                verified_combat_clips.append("idle")
            else:
                missing_combat_clips.append(st)

    phase_clips_complete = len(missing_combat_clips) == 0
    transition_step_ok = bool(appearance_normalized and transition_normalized)
    runtime_verified = bool(
        not missing
        and not invalid
        and not placeholder_flagged
        and not qa_stale
        and appearance_normalized
        and transition_normalized
        and phase_clips_complete
        and opaque_key_max <= max_opaque_key_ratio
    )

    if placeholder_flagged or missing or invalid:
        if appearance_present and not missing and not placeholder_flagged and not any("normalized_" in i for i in invalid):
            # Has raw appearance but failed strict normalized check
            art_status = "APPEARANCE_PRESENT"
        else:
            art_status = "MISSING_ART"
    elif runtime_verified:
        art_status = "PHASE_RUNTIME_VERIFIED"
    elif phase_clips_complete and transition_step_ok:
        art_status = "PHASE_CLIPS_COMPLETE"
    elif transition_step_ok:
        art_status = "TRANSITION_NORMALIZED"
    elif appearance_present:
        art_status = "APPEARANCE_PRESENT"
    elif not refs and not combat_clips:
        explicit = str(phase_rec.get("art_status", "DESIGNED"))
        art_status = "MISSING_ART" if explicit == "MISSING_ART" else explicit
    else:
        art_status = "MISSING_ART"

    return {
        "art_status": art_status,
        "has_refs": bool(refs or norm_app_rel or norm_trans_rel or combat_clips),
        "verified_refs": verified,
        "missing_refs": missing,
        "invalid_refs": invalid,
        "raw_jpeg_refs": raw_jpeg_refs,
        "placeholder_flagged": placeholder_flagged,
        "is_base_phase": is_base_phase,
        "normalized_valid": bool(appearance_normalized and transition_normalized and not qa_stale),
        "qa_stale": qa_stale,
        "opaque_key_max": round(opaque_key_max, 6),
        "verified_combat_clips": verified_combat_clips,
        "missing_combat_clips": missing_combat_clips,
        "phase_flags": {
            "APPEARANCE_PRESENT": bool(appearance_present),
            "TRANSITION_NORMALIZED": bool(transition_step_ok),
            "PHASE_CLIPS_COMPLETE": bool(phase_clips_complete),
            "PHASE_RUNTIME_VERIFIED": bool(runtime_verified),
        },
    }


def _manifest_path(pdir: Path) -> Path:
    return resolve_safe_path(pdir, "phase_manifest.json")


def _active_canonical(proj: dict[str, Any]) -> tuple[str | None, str | None]:
    canon_rev = proj.get("current_canonical_rev")
    canon_hash = None
    if canon_rev:
        meta = proj.get("revisions", {}).get("canonical", {}).get(canon_rev)
        if isinstance(meta, dict):
            canon_hash = meta.get("sha256")
    return canon_rev, canon_hash


def _list_phase_revs(pdir: Path, phase_id: str) -> list[str]:
    phdir = resolve_safe_path(pdir, f"phases/{phase_id}")
    if not phdir.is_dir():
        return []
    return sorted(p.name for p in phdir.iterdir() if p.is_dir() and p.name.startswith("rev_"))


def load_phase_manifest(projects_root: Path, character_id: str) -> dict[str, Any]:
    """Load phase_manifest.json (returns an empty valid manifest if not yet created)."""
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    mpath = _manifest_path(pdir)
    if not mpath.is_file():
        canon_rev, canon_hash = _active_canonical(proj)
        return {
            "schema_version": BOSS_PHASE_SCHEMA_VERSION,
            "character_id": proj["character_id"],
            "canonical_rev": canon_rev,
            "canonical_rev_hash": canon_hash,
            "phase_order": [],
            "phases": {},
        }
    try:
        data, dup_keys = parse_json_strict(mpath.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, ValueError) as exc:
        raise FactoryError("INVALID_PHASE_MANIFEST", f"Malformed phase_manifest.json: {exc}") from exc
    if dup_keys:
        raise FactoryError("INVALID_PHASE_MANIFEST", f"Duplicate keys in phase_manifest.json: {dup_keys}")
    if not isinstance(data, dict) or not isinstance(data.get("phases"), dict):
        raise FactoryError("INVALID_PHASE_MANIFEST", "phase_manifest.json must contain a 'phases' object")
    return data


def save_phase_manifest(projects_root: Path, character_id: str, data: dict[str, Any]) -> Path:
    """Persist phase_manifest.json atomically."""
    cid = validate_character_id(character_id)
    pdir = project_dir_for(projects_root, cid)
    payload = dict(data)
    payload["schema_version"] = BOSS_PHASE_SCHEMA_VERSION
    payload["character_id"] = cid
    mpath = _manifest_path(pdir)
    atomic_write_json(mpath, payload, sort_keys=True)
    return mpath


def _normalize_combat_clips_dict(raw_clips: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(raw_clips, dict):
        return {}
    clean: dict[str, dict[str, Any]] = {}
    for st_name, val in sorted(raw_clips.items()):
        st = validate_character_id(str(st_name))
        if isinstance(val, str):
            validate_safe_relpath(val)
            clean[st] = {"sheet_path": val, "grid": None, "fps": 12.0, "loop": st in ("idle", "run", "victory"), "hold": st == "defeat"}
        elif isinstance(val, dict):
            entry = dict(val)
            if isinstance(entry.get("sheet_path"), str) and entry["sheet_path"]:
                validate_safe_relpath(entry["sheet_path"])
            if isinstance(entry.get("atlas_manifest_path"), str) and entry["atlas_manifest_path"]:
                validate_safe_relpath(entry["atlas_manifest_path"])
            if isinstance(entry.get("normalized_qa_path"), str) and entry["normalized_qa_path"]:
                validate_safe_relpath(entry["normalized_qa_path"])
            if entry.get("grid") is not None:
                gr, gc = parse_grid_spec(entry["grid"])
                entry["grid"] = [gr, gc]
            entry.setdefault("fps", 12.0)
            entry.setdefault("loop", st in ("idle", "run", "victory"))
            entry.setdefault("hold", st == "defeat")
            clean[st] = entry
        else:
            raise FactoryError("INVALID_PHASE_SPEC", f"combat_clips.{st} must be an object or relative path string")
    return clean


def _normalize_phase_spec(
    raw: dict[str, Any],
    *,
    phase_id: str,
    version: str,
    default_order: int,
    canonical_rev: str | None,
    canonical_hash: str | None,
    pdir: Path | None = None,
) -> dict[str, Any]:
    pid = validate_character_id(phase_id)
    ver = validate_revision_id(version)
    display_name = str(raw.get("display_name") or pid.replace("_", " ").title()).strip()
    if not display_name:
        raise FactoryError("INVALID_PHASE_SPEC", "display_name cannot be empty")

    active_skills = [validate_character_id(str(s)) for s in (raw.get("active_skill_ids") or [])]
    common_skills = [validate_character_id(str(s)) for s in (raw.get("common_skill_ids") or [])]
    next_pid = raw.get("next_phase_id")
    if next_pid is not None:
        next_pid = validate_character_id(str(next_pid))
        if next_pid == pid:
            raise FactoryError("PHASE_CYCLE", f"Phase '{pid}' cannot transition to itself")

    trans_anim = raw.get("transition_animation_ref")
    trans_vfx = raw.get("transition_vfx_ref")
    appearance = raw.get("phase_appearance_ref")
    if trans_vfx is not None:
        trans_vfx = validate_character_id(str(trans_vfx))
    if trans_anim is not None and "/" in str(trans_anim):
        validate_safe_relpath(str(trans_anim))
    if appearance is not None and "/" in str(appearance):
        validate_safe_relpath(str(appearance))

    th_in = raw.get("trigger_hint") or {}
    if not isinstance(th_in, dict):
        raise FactoryError("INVALID_PHASE_SPEC", "trigger_hint must be an object")
    trigger_hint = {
        "authoritative": False,
        "kind": str(th_in.get("kind", "hp_threshold")),
        "description": str(th_in.get("description", "Descriptive non-authoritative transition hint.")),
        "value": th_in.get("value"),
    }

    combat_clips = _normalize_combat_clips_dict(raw.get("combat_clips"))

    raw_order = raw.get("order", default_order)
    if isinstance(raw_order, bool) or not isinstance(raw_order, int) or raw_order < 0:
        raise FactoryError("PHASE_OWNERSHIP_VIOLATION", f"Phase '{pid}' order must be an integer >= 0, got {raw_order!r}")

    base_spec: dict[str, Any] = {
        "schema_version": BOSS_PHASE_SCHEMA_VERSION,
        "phase_id": pid,
        "owner_phase_id": pid,
        "version": ver,
        "order": int(raw_order),
        "display_name": display_name,
        "canonical_rev": raw.get("canonical_rev", canonical_rev),
        "canonical_rev_hash": raw.get("canonical_rev_hash", canonical_hash),
        "active_skill_ids": active_skills,
        "common_skill_ids": common_skills,
        "transition_animation_ref": str(trans_anim) if trans_anim is not None else None,
        "transition_vfx_ref": str(trans_vfx) if trans_vfx is not None else None,
        "phase_appearance_ref": str(appearance) if appearance is not None else None,
        "normalized_appearance_path": raw.get("normalized_appearance_path"),
        "normalized_appearance_qa_path": raw.get("normalized_appearance_qa_path"),
        "normalized_transition_path": raw.get("normalized_transition_path"),
        "normalized_transition_qa_path": raw.get("normalized_transition_qa_path"),
        "combat_clips": combat_clips,
        "appearance_grid": list(parse_grid_spec(raw["appearance_grid"])) if raw.get("appearance_grid") is not None else None,
        "transition_grid": list(parse_grid_spec(raw["transition_grid"])) if raw.get("transition_grid") is not None else None,
        "next_phase_id": next_pid,
        "trigger_hint": trigger_hint,
        "art_status": str(raw.get("art_status", "MISSING_ART" if (appearance or trans_anim) else "DESIGNED")),
        "status": str(raw.get("status", "DESIGNED")),
        "spec_path": f"phases/{pid}/{ver}/phase.json",
    }
    if raw.get("intentional_scale_factor") is not None:
        raw_isf = raw["intentional_scale_factor"]
        if isinstance(raw_isf, bool) or not isinstance(raw_isf, (int, float)) or not (0.0 < float(raw_isf) < float("inf")):
            raise FactoryError("INVALID_TRANSFORM_CONTRACT", f"Phase '{pid}' intentional_scale_factor must be finite > 0, got {raw_isf!r}")
        base_spec["intentional_scale_factor"] = float(raw_isf)
    if isinstance(raw.get("body_transform"), dict):
        base_spec["body_transform"] = dict(raw["body_transform"])
    if pdir is not None and (appearance or trans_anim or combat_clips):
        derived = resolve_phase_art_status(pdir, base_spec)
        base_spec["art_status"] = derived["art_status"]
        base_spec["phase_flags"] = derived["phase_flags"]
    return base_spec


def add_phase(
    projects_root: Path,
    character_id: str,
    spec: dict[str, Any],
    *,
    allow_existing: bool = False,
) -> dict[str, Any]:
    """Add a versioned boss phase to phase_manifest.json and phases/<phase_id>/<rev>/phase.json."""
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    canon_rev, canon_hash = _active_canonical(proj)

    pid = validate_character_id(str(spec.get("phase_id", "")))
    manifest = load_phase_manifest(projects_root, character_id)
    phases = manifest.setdefault("phases", {})
    if pid in phases and not allow_existing:
        raise FactoryError("PHASE_EXISTS", f"Phase '{pid}' already exists (pass allow_existing=True to update)")

    ver = "rev_001"
    if pid in phases:
        ver = next_revision_id(_list_phase_revs(pdir, pid) or [phases[pid]["version"]])

    norm = _normalize_phase_spec(
        spec,
        phase_id=pid,
        version=ver,
        default_order=len(phases),
        canonical_rev=canon_rev,
        canonical_hash=canon_hash,
        pdir=pdir,
    )
    sp = resolve_safe_path(pdir, norm["spec_path"])
    sp.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(sp, norm, sort_keys=True)

    phases[pid] = norm
    order = list(manifest.get("phase_order", []))
    if pid not in order:
        order.append(pid)
    manifest["phase_order"] = order
    save_phase_manifest(projects_root, character_id, manifest)
    return norm


def update_phase(
    projects_root: Path,
    character_id: str,
    phase_id: str,
    updates: dict[str, Any],
    *,
    bump_revision: bool = True,
) -> dict[str, Any]:
    """Update a boss phase, bumping its version to preserve history."""
    pid = validate_character_id(phase_id)
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    canon_rev, canon_hash = _active_canonical(proj)

    manifest = load_phase_manifest(projects_root, character_id)
    phases = manifest.get("phases", {})
    if pid not in phases:
        raise FactoryError("PHASE_NOT_FOUND", f"Phase '{pid}' not found")

    prev = dict(phases[pid])
    ver = next_revision_id(_list_phase_revs(pdir, pid) or [prev["version"]]) if bump_revision else prev["version"]
    merged = {**prev, **updates, "phase_id": pid}
    if "trigger_hint" in updates and isinstance(updates["trigger_hint"], dict):
        merged["trigger_hint"] = {**prev.get("trigger_hint", {}), **updates["trigger_hint"]}
    if "combat_clips" in updates and isinstance(updates["combat_clips"], dict):
        merged["combat_clips"] = {**(prev.get("combat_clips") or {}), **updates["combat_clips"]}

    norm = _normalize_phase_spec(
        merged,
        phase_id=pid,
        version=ver,
        default_order=int(prev.get("order", 0)),
        canonical_rev=canon_rev,
        canonical_hash=canon_hash,
        pdir=pdir,
    )
    sp = resolve_safe_path(pdir, norm["spec_path"])
    sp.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(sp, norm, sort_keys=True)

    phases[pid] = norm
    save_phase_manifest(projects_root, character_id, manifest)
    return norm


def normalize_phase_sheet(
    projects_root: Path,
    character_id: str,
    phase_id: str,
    *,
    sheet_kind: str = "all",
    source_path: Path | str | None = None,
    combat_state: str | None = None,
    grid: Any = None,
    boxes: list[list[int]] | None = None,
    key_color: str | None = None,
    tolerance: int = 72,
    chroma_margin: int = 45,
    fringe_passes: int = 2,
    despill_edge: bool = True,
    hard_alpha: bool = True,
    cell: tuple[int, int] | None = None,
    pivot: tuple[int, int] | None = None,
    fps: float | None = None,
    loop: bool | None = None,
    hold: bool | None = None,
    max_page_size: tuple[int, int] = DEFAULT_MAX_ATLAS_PAGE,
    row_splits: list[int] | None = None,
    col_splits: list[int] | None = None,
    allow_empty_frames: bool = False,
    check_key_conflict: bool = True,
) -> dict[str, Any]:
    """Normalize boss phase appearance, transition, and/or combat clip sheets into transparent RGBA PNG atlases."""
    pid = validate_character_id(phase_id)
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    manifest = load_phase_manifest(projects_root, character_id)
    phases = manifest.get("phases", {})
    if pid not in phases:
        raise FactoryError("PHASE_NOT_FOUND", f"Phase '{pid}' not found")
    prec = dict(phases[pid])
    ver = validate_revision_id(str(prec["version"]))
    eff_key = normalize_hex_color(key_color or proj.get("key_color") or "#00FF00")
    eff_cell = tuple(int(v) for v in cell) if cell is not None else None
    eff_pivot = tuple(int(v) for v in pivot) if pivot is not None else None

    normalized_outputs: dict[str, Any] = {}
    kind_clean = str(sheet_kind or "all").strip().lower()

    def _run_one(label: str, src_rel_or_path: Path | str, out_sub: str, eff_grid: Any, eff_fps: float, eff_loop: bool, eff_hold: bool) -> dict[str, Any]:
        if isinstance(src_rel_or_path, Path):
            src_p = src_rel_or_path
            rel_hint = src_p.name
        else:
            p_cand = Path(src_rel_or_path)
            if p_cand.is_absolute() and p_cand.is_file():
                src_p = p_cand
                rel_hint = p_cand.name
            else:
                src_p = resolve_safe_path(pdir, str(src_rel_or_path))
                rel_hint = str(src_rel_or_path)
        norm_rel = f"phases/{pid}/{ver}/normalized/{out_sub}"
        norm_dir = resolve_safe_path(pdir, norm_rel)
        res = normalize_sheet_to_rgba_atlas(
            src_p,
            norm_dir,
            sheet_id=f"{pid}_{label}",
            role_profile="body",
            grid=eff_grid,
            boxes=boxes,
            key_color=eff_key,
            tolerance=tolerance,
            chroma_margin=chroma_margin,
            fringe_passes=fringe_passes,
            despill_edge=despill_edge,
            preserve_glow=False,
            hard_alpha=hard_alpha,
            cell=eff_cell,
            pivot=eff_pivot,
            fps=eff_fps,
            loop=eff_loop,
            hold=eff_hold,
            max_page_size=max_page_size,
            row_splits=row_splits,
            col_splits=col_splits,
            allow_empty_frames=allow_empty_frames,
            check_key_conflict=check_key_conflict,
            source_relpath=rel_hint,
        )
        # Stamp semantic owner metadata onto normalized phase atlas manifest
        am_path = norm_dir / "atlas_manifest.json"
        if am_path.is_file():
            stamped_am = dict(res["atlas_manifest"])
            stamped_am["owner_phase_id"] = pid
            stamped_am["owner_clip_kind"] = "combat_clip" if label.startswith("combat_") else label
            stamped_am["owner_clip_name"] = label[7:] if label.startswith("combat_") else label
            atomic_write_json(am_path, stamped_am, sort_keys=True)
            res["atlas_manifest"] = stamped_am
        return {
            "norm_rel": norm_rel,
            "atlas_manifest_path": f"{norm_rel}/atlas_manifest.json",
            "normalized_qa_path": f"{norm_rel}/normalization_qa.json",
            "qa": res["qa"],
            "atlas_manifest": res["atlas_manifest"],
            "ok": res["ok"],
        }

    # Resolve target combat state if kind is "combat:<state>"
    target_combat_state: str | None = combat_state
    if kind_clean.startswith("combat:"):
        target_combat_state = validate_character_id(kind_clean.split(":", 1)[1])
        kind_clean = "combat"

    if kind_clean in ("appearance", "all"):
        app_src = source_path if (source_path is not None and kind_clean == "appearance") else prec.get("phase_appearance_ref")
        if isinstance(app_src, (str, Path)) and (isinstance(app_src, Path) or "/" in str(app_src) or "." in Path(str(app_src)).name):
            eff_g = grid if (grid is not None and kind_clean == "appearance") else prec.get("appearance_grid")
            out = _run_one("appearance", app_src, "appearance", eff_g, float(fps or 8.0), True if loop is None else bool(loop), False)
            prec["normalized_appearance_path"] = out["atlas_manifest_path"]
            prec["normalized_appearance_qa_path"] = out["normalized_qa_path"]
            if eff_g is not None:
                prec["appearance_grid"] = list(parse_grid_spec(eff_g))
            normalized_outputs["appearance"] = out
        elif kind_clean == "appearance":
            raise FactoryError("MISSING_REF_FILE", f"Phase '{pid}' has no phase_appearance_ref file to normalize")

    if kind_clean in ("transition", "all"):
        tr_src = source_path if (source_path is not None and kind_clean == "transition") else prec.get("transition_animation_ref")
        if isinstance(tr_src, (str, Path)) and (isinstance(tr_src, Path) or "/" in str(tr_src) or "." in Path(str(tr_src)).name):
            eff_g = grid if (grid is not None and kind_clean == "transition") else prec.get("transition_grid")
            out = _run_one("transition", tr_src, "transition", eff_g, float(fps or 8.0), False if loop is None else bool(loop), False if hold is None else bool(hold))
            prec["normalized_transition_path"] = out["atlas_manifest_path"]
            prec["normalized_transition_qa_path"] = out["normalized_qa_path"]
            if eff_g is not None:
                prec["transition_grid"] = list(parse_grid_spec(eff_g))
            normalized_outputs["transition"] = out
        elif kind_clean == "transition":
            raise FactoryError("MISSING_REF_FILE", f"Phase '{pid}' has no transition_animation_ref file to normalize")

    combat_clips = dict(prec.get("combat_clips") or {})
    if kind_clean == "combat":
        if not target_combat_state:
            raise FactoryError("INVALID_PHASE_SPEC", "combat normalization requires combat_state or sheet_kind='combat:<state>'")
        st = validate_character_id(target_combat_state)
        c_entry = dict(combat_clips.get(st) or {})
        c_src = source_path if source_path is not None else c_entry.get("sheet_path")
        if not c_src:
            raise FactoryError("MISSING_REF_FILE", f"Phase '{pid}' combat clip '{st}' has no source sheet")
        eff_g = grid if grid is not None else c_entry.get("grid")
        eff_fps = float(fps if fps is not None else c_entry.get("fps", 12.0))
        eff_loop = bool(loop if loop is not None else c_entry.get("loop", st in ("idle", "run", "victory")))
        eff_hold = bool(hold if hold is not None else c_entry.get("hold", st == "defeat"))
        out = _run_one(f"combat_{st}", c_src, f"combat/{st}", eff_g, eff_fps, eff_loop, eff_hold)
        c_entry.update(
            {
                "sheet_path": str(c_src) if isinstance(c_src, str) else c_entry.get("sheet_path"),
                "grid": list(out["atlas_manifest"]["grid"]),
                "fps": eff_fps,
                "loop": eff_loop,
                "hold": eff_hold,
                "atlas_manifest_path": out["atlas_manifest_path"],
                "normalized_qa_path": out["normalized_qa_path"],
                "processing_version": PROCESSING_VERSION,
            }
        )
        combat_clips[st] = c_entry
        normalized_outputs[f"combat:{st}"] = out
    elif kind_clean == "all":
        for st, raw_entry in sorted(combat_clips.items()):
            c_entry = dict(raw_entry)
            c_src = c_entry.get("sheet_path")
            if not c_src:
                continue
            out = _run_one(
                f"combat_{st}",
                c_src,
                f"combat/{st}",
                c_entry.get("grid"),
                float(c_entry.get("fps", 12.0)),
                bool(c_entry.get("loop", st in ("idle", "run", "victory"))),
                bool(c_entry.get("hold", st == "defeat")),
            )
            c_entry.update(
                {
                    "grid": list(out["atlas_manifest"]["grid"]),
                    "atlas_manifest_path": out["atlas_manifest_path"],
                    "normalized_qa_path": out["normalized_qa_path"],
                    "processing_version": PROCESSING_VERSION,
                }
            )
            combat_clips[st] = c_entry
            normalized_outputs[f"combat:{st}"] = out

    if not normalized_outputs:
        raise FactoryError("MISSING_REF_FILE", f"Phase '{pid}' has no matching sheet files to normalize (sheet_kind={sheet_kind!r})")

    prec["combat_clips"] = combat_clips
    # Load build manifest if present for truthful re-derivation
    build_manifest: dict[str, Any] | None = None
    cur_build = proj.get("current_build_rev")
    if cur_build:
        bm_path = pdir / "builds" / str(cur_build) / "manifest.json"
        if bm_path.is_file():
            try:
                build_manifest = json.loads(bm_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError, ValueError):
                build_manifest = None

    art_info = resolve_phase_art_status(pdir, prec, build_manifest=build_manifest, key_color=eff_key)
    prec["art_status"] = art_info["art_status"]
    prec["phase_flags"] = art_info["phase_flags"]

    sp = resolve_safe_path(pdir, prec["spec_path"])
    sp.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(sp, prec, sort_keys=True)
    phases[pid] = prec
    save_phase_manifest(projects_root, character_id, manifest)

    all_ok = all(bool(v["ok"]) for v in normalized_outputs.values())
    return {
        "ok": all_ok,
        "character_id": character_id,
        "phase_id": pid,
        "version": ver,
        "art_status": art_info["art_status"],
        "phase_flags": art_info["phase_flags"],
        "missing_combat_clips": art_info["missing_combat_clips"],
        "normalized": {
            k: {
                "ok": v["ok"],
                "atlas_manifest_path": v["atlas_manifest_path"],
                "normalized_qa_path": v["normalized_qa_path"],
                "qa_status": v["qa"]["qa_status"],
                "opaque_key_ratio_max": v["qa"]["opaque_key_ratio"]["max"],
                "atlas_roundtrip_ok": v["qa"]["atlas_roundtrip_ok"],
            }
            for k, v in normalized_outputs.items()
        },
        "phase": prec,
    }


def remove_phase(
    projects_root: Path,
    character_id: str,
    phase_id: str,
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Remove a phase from phase_manifest.json (checks incoming next_phase_id refs unless force=True)."""
    pid = validate_character_id(phase_id)
    manifest = load_phase_manifest(projects_root, character_id)
    phases = manifest.get("phases", {})
    if pid not in phases:
        raise FactoryError("PHASE_NOT_FOUND", f"Phase '{pid}' not found")

    if not force:
        incoming = sorted(other for other, rec in phases.items() if rec.get("next_phase_id") == pid)
        if incoming:
            raise FactoryError(
                "PHASE_REFERENCED",
                f"Cannot remove phase '{pid}'; referenced as next_phase_id by: {incoming}",
            )

    removed = phases.pop(pid)
    manifest["phase_order"] = [x for x in manifest.get("phase_order", []) if x != pid]
    save_phase_manifest(projects_root, character_id, manifest)
    return {"ok": True, "removed": removed}


def list_phases(projects_root: Path, character_id: str) -> list[dict[str, Any]]:
    """List phases ordered by phase_order (then order field)."""
    manifest = load_phase_manifest(projects_root, character_id)
    phases = manifest.get("phases", {})
    ordered = [pid for pid in manifest.get("phase_order", []) if pid in phases]
    for pid in sorted(phases.keys()):
        if pid not in ordered:
            ordered.append(pid)
    return [dict(phases[pid]) for pid in ordered]


def validate_phase_manifest(
    projects_root: Path,
    character_id: str,
    *,
    strict_refs: bool = False,
) -> dict[str, Any]:
    """Validate boss phase DAG: cycles, next_phase_id, skill/VFX/appearance refs, clips, and staleness."""
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    manifest = load_phase_manifest(projects_root, character_id)
    phases = manifest.get("phases", {})
    _, active_canon_hash = _active_canonical(proj)

    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    stale_phases: list[str] = []
    phase_art_status: dict[str, str] = {}
    phase_flags_map: dict[str, dict[str, bool]] = {}

    build_manifest: dict[str, Any] | None = None
    cur_build = proj.get("current_build_rev")
    if cur_build:
        bm_path = pdir / "builds" / str(cur_build) / "manifest.json"
        if bm_path.is_file():
            try:
                build_manifest = json.loads(bm_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError, ValueError):
                build_manifest = None

    skill_exists = (pdir / "skill_set.json").is_file()
    known_skills: set[str] = set()
    if skill_exists:
        known_skills = set(load_skill_set(projects_root, character_id).get("skills", {}).keys())

    reg_exists = (pdir / "component_registry.json").is_file()
    known_effects: set[str] = set()
    if reg_exists:
        known_effects = set(load_component_registry(projects_root, character_id).get("components", {}).keys())

    for pid in sorted(phases.keys()):
        rec = phases[pid]
        if not is_valid_snake_case(pid):
            errors.append({"phase_id": pid, "code": "INVALID_PHASE_ID", "message": f"Invalid phase_id {pid!r}"})

        if isinstance(rec.get("trigger_hint"), dict) and rec["trigger_hint"].get("authoritative") is True:
            errors.append(
                {"phase_id": pid, "code": "AUTHORITATIVE_HINT_FORBIDDEN", "message": "trigger_hint.authoritative must be False"}
            )

        nxt = rec.get("next_phase_id")
        if nxt is not None and nxt not in phases:
            errors.append(
                {"phase_id": pid, "code": "MISSING_NEXT_PHASE", "message": f"next_phase_id '{nxt}' does not exist"}
            )

        for sid in [*(rec.get("active_skill_ids") or []), *(rec.get("common_skill_ids") or [])]:
            if (skill_exists or strict_refs) and sid not in known_skills:
                errors.append(
                    {"phase_id": pid, "code": "MISSING_SKILL_REF", "message": f"Skill '{sid}' not found in skill_set.json"}
                )

        tvfx = rec.get("transition_vfx_ref")
        if tvfx is not None and (reg_exists or strict_refs) and tvfx not in known_effects:
            errors.append(
                {"phase_id": pid, "code": "MISSING_VFX_REF", "message": f"transition_vfx_ref '{tvfx}' not found in component_registry.json"}
            )

        art_info = resolve_phase_art_status(
            pdir,
            rec,
            build_manifest=build_manifest,
            key_color=str(proj.get("key_color") or "#00FF00"),
        )
        phase_art_status[pid] = art_info["art_status"]
        phase_flags_map[pid] = art_info["phase_flags"]

        for inv in art_info["invalid_refs"]:
            parts = inv.split(":", 2)
            errors.append({"phase_id": pid, "code": parts[1] if len(parts) > 1 else "INVALID_REF_FILE", "message": f"Invalid {inv}"})
        for miss in art_info["missing_refs"]:
            ref_key, ref_val = miss.split(":", 1)
            (errors if strict_refs else warnings).append(
                {"phase_id": pid, "code": "MISSING_REF_FILE", "message": f"{ref_key} file missing: {ref_val}"}
            )
        if art_info["raw_jpeg_refs"]:
            (errors if strict_refs else warnings).append(
                {"phase_id": pid, "code": "RAW_JPEG_IN_RUNTIME", "message": f"Phase '{pid}' uses non-PNG runtime refs: {art_info['raw_jpeg_refs']}"}
            )
        if art_info["missing_combat_clips"] and not art_info["is_base_phase"]:
            (errors if (strict_refs and art_info["has_refs"]) else warnings).append(
                {
                    "phase_id": pid,
                    "code": "PHASE_CLIPS_INCOMPLETE",
                    "message": f"Phase '{pid}' missing normalized combat clip(s): {art_info['missing_combat_clips']}",
                }
            )
        if art_info["qa_stale"]:
            stale_phases.append(pid)
            warnings.append(
                {"phase_id": pid, "code": "STALE_NORMALIZATION_QA", "message": f"Phase '{pid}' normalization QA is stale"}
            )

        ph_hash = rec.get("canonical_rev_hash")
        if active_canon_hash and ph_hash and ph_hash != active_canon_hash:
            if pid not in stale_phases:
                stale_phases.append(pid)
            warnings.append(
                {"phase_id": pid, "code": "STALE_CANONICAL_HASH", "message": f"Phase '{pid}' locked to stale canonical hash"}
            )

    color: dict[str, int] = {}
    dag_order: list[str] = []

    def dfs(node: str, trail: list[str]) -> None:
        color[node] = 1
        nxt = phases.get(node, {}).get("next_phase_id")
        if nxt and nxt in phases:
            c = color.get(nxt, 0)
            if c == 1:
                errors.append(
                    {
                        "phase_id": node,
                        "code": "PHASE_CYCLE",
                        "message": f"Cycle detected in boss phase DAG: {' -> '.join([*trail, node, nxt])}",
                    }
                )
            elif c == 0:
                dfs(nxt, [*trail, node])
        color[node] = 2
        dag_order.append(node)

    for pid in sorted(phases.keys()):
        if color.get(pid, 0) == 0:
            dfs(pid, [])
    dag_order.reverse()

    return {
        "ok": not errors,
        "character_id": character_id,
        "phase_count": len(phases),
        "dag_order": dag_order,
        "stale_phases": stale_phases,
        "phase_art_status": phase_art_status,
        "phase_flags": phase_flags_map,
        "errors": errors,
        "warnings": warnings,
    }
