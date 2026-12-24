"""R9: Minimal runtime package exporter, strict full-timeline multi-layer playback verifier & runtime preview renderer."""

from __future__ import annotations

from fractions import Fraction
import json
import math
import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

import numpy as np
from PIL import Image, ImageSequence, UnidentifiedImageError

from character_pixel.config import atomic_write_json, sha256_file
from character_pixel.factory.phases import PHASE_REQUIRED_COMBAT_CLIPS
from character_pixel.factory.playback_contract import (
    PLAYBACK_CONTRACT_SCHEMA_VERSION,
    SUPPORTED_COORDINATE_SPACES,
    SUPPORTED_FACINGS,
    SUPPORTED_PLAYBACK_CONTRACT_VERSIONS,
    SUPPORTED_TIMEBASE_UNITS,
    TIMEBASE_UNIT,
    apply_body_transform_to_frame,
    build_exact_timeline_schedule,
    build_executable_timing,
    check_phase_clip_ownership,
    compute_body_transform,
    contracts_semantically_equal,
    evaluate_source_frame_coverage,
    extract_design_intent_timing,
    is_cross_phase_or_base_ref,
    precompute_stable_logical_viewport,
    render_anchor_overlay_png,
    render_logical_scale_strip_png,
    resolve_frame_index_exact,
    resolve_phase_ownership,
    to_exact_fraction,
    validate_body_transform,
    validate_executable_timing,
    verify_event_marker_crossings_exact,
)


def _parse_intentional_scale(raw_value: Any) -> float:
    if raw_value is None:
        return 1.0
    if isinstance(raw_value, bool) or not isinstance(raw_value, (int, float)):
        raise FactoryError("INVALID_TRANSFORM_CONTRACT", f"intentional_scale_factor must be a positive finite number, got {raw_value!r}")
    val = float(raw_value)
    if not math.isfinite(val) or val <= 0.0:
        raise FactoryError("INVALID_TRANSFORM_CONTRACT", f"intentional_scale_factor must be finite and > 0, got {raw_value!r}")
    return val
from character_pixel.factory.security import (
    FactoryError,
    loads_strict_json,
    resolve_safe_path,
    validate_character_id,
    validate_safe_relpath,
)
from character_pixel.factory.unified_export import (
    MANAGED_EXPORT_MARKER_FILE,
    _RASTER_SUFFIXES,
    _commit_staged_dir,
    _create_staging_dir,
    _decoded_rgba_sha256,
    _verify_staged_checksums,
    _write_sha256sums,
    run_strict_export_validation,
    validate_export_mode,
    validate_safe_output_dir,
    write_managed_export_marker,
)
from character_pixel.factory.vfx_components import (
    BEHIND_LAYER_NAMES,
    BODY_VFX_ENGINE_VALIDATED_KEY,
    BODY_VFX_REAL_ART_VALIDATED_KEY,
    MAX_OPAQUE_KEY_RATIO,
    compute_opaque_key_ratio,
)

RUNTIME_EXPORT_SCHEMA_VERSION = "1.0.0"
SUPPORTED_RUNTIME_EXPORT_SCHEMA_VERSIONS: frozenset[str] = frozenset({RUNTIME_EXPORT_SCHEMA_VERSION})
_NON_PNG_RASTER_EXTS: frozenset[str] = frozenset({".jpg", ".jpeg", ".webp"})
_VERIFY_SPEEDS: tuple[float, ...] = (0.5, 1.0, 2.0)
_AUTHORING_PATH_RE = re.compile(
    r"(^|/)(raw|inputs|canonical|builds|reviews)(/|$)|"
    r"/rev_[0-9]{3,}/|"
    r"^[A-Za-z]:|"
    r"^/|"
    r"(^|/)\.\.(/|$)"
)


def _load_runtime_json_file(path: Path, rel_label: str) -> dict[str, Any]:
    """Read and strictly parse a runtime JSON object (rejecting duplicate keys and non-finite constants)."""
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise FactoryError("RUNTIME_CONTRACT_MISSING", f"Unable to read runtime JSON '{rel_label}': {exc}") from exc
    data = loads_strict_json(raw, source_name=rel_label, error_code="RUNTIME_CONTRACT_MISSING")
    if not isinstance(data, dict):
        raise FactoryError("RUNTIME_CONTRACT_MISSING", f"Runtime JSON '{rel_label}' root must be an object")
    return data


def _validate_runtime_manifest_header_and_schema(rm: dict[str, Any], _add: Any) -> None:
    """Enforce strict version allowlists and required runtime_manifest.json schema invariants."""
    pk = rm.get("package_kind")
    if pk != "minimal_runtime":
        _add("RUNTIME_SCHEMA_UNSUPPORTED", "contract", f"runtime_manifest.package_kind={pk!r} unsupported (expected 'minimal_runtime')")

    sv = rm.get("schema_version")
    if not isinstance(sv, str) or sv not in SUPPORTED_RUNTIME_EXPORT_SCHEMA_VERSIONS:
        _add(
            "RUNTIME_SCHEMA_UNSUPPORTED",
            "contract",
            f"runtime_manifest.schema_version={sv!r} unsupported (allowed={sorted(SUPPORTED_RUNTIME_EXPORT_SCHEMA_VERSIONS)})",
        )

    pcv = rm.get("playback_contract_version")
    if not isinstance(pcv, str) or pcv not in SUPPORTED_PLAYBACK_CONTRACT_VERSIONS:
        _add(
            "PLAYBACK_CONTRACT_UNSUPPORTED",
            "contract",
            f"runtime_manifest.playback_contract_version={pcv!r} unsupported (allowed={sorted(SUPPORTED_PLAYBACK_CONTRACT_VERSIONS)})",
        )

    tbu = rm.get("timebase_unit")
    if not isinstance(tbu, str) or tbu not in SUPPORTED_TIMEBASE_UNITS:
        _add(
            "PLAYBACK_CONTRACT_UNSUPPORTED",
            "contract",
            f"runtime_manifest.timebase_unit={tbu!r} unsupported (allowed={sorted(SUPPORTED_TIMEBASE_UNITS)})",
        )

    if not isinstance(rm.get("character_id"), str) or not str(rm.get("character_id")).strip():
        _add("RUNTIME_CONTRACT_MISSING", "contract", "runtime_manifest.character_id missing or invalid")
    if rm.get("mode") not in ("preview", "production"):
        _add("RUNTIME_SCHEMA_UNSUPPORTED", "contract", f"runtime_manifest.mode={rm.get('mode')!r} unsupported")
    if rm.get("badge") not in ("PREVIEW_ONLY", "PRODUCTION_VERIFIED", "BLOCKED"):
        _add("RUNTIME_SCHEMA_UNSUPPORTED", "contract", f"runtime_manifest.badge={rm.get('badge')!r} unsupported")
    for bfield in ("preview_ok", "production_ok"):
        if not isinstance(rm.get(bfield), bool):
            _add("RUNTIME_CONTRACT_MISSING", "contract", f"runtime_manifest.{bfield} must be boolean")
    if not isinstance(rm.get("blocker_codes"), list) or any(not isinstance(c, str) for c in rm.get("blocker_codes") or []):
        _add("RUNTIME_CONTRACT_MISSING", "contract", "runtime_manifest.blocker_codes must be an array of strings")
    if not isinstance(rm.get("page_slots"), list):
        _add("RUNTIME_CONTRACT_MISSING", "contract", "runtime_manifest.page_slots must be an array")
    if not isinstance(rm.get("decoded_rgba_hashes"), dict):
        _add("RUNTIME_CONTRACT_MISSING", "contract", "runtime_manifest.decoded_rgba_hashes must be an object")
    fc = rm.get("files_count")
    if isinstance(fc, bool) or not isinstance(fc, int) or fc < 1:
        _add("RUNTIME_CONTRACT_MISSING", "contract", f"runtime_manifest.files_count must be int >= 1, got {fc!r}")
    gates = rm.get("gates")
    if not isinstance(gates, dict):
        _add("RUNTIME_CONTRACT_MISSING", "contract", "runtime_manifest.gates must be an object")
    elif gates.get("game_integration_ready") is not False:
        _add("RUNTIME_SCHEMA_UNSUPPORTED", "contract", "runtime_manifest.gates.game_integration_ready must be false")
    if "facing" in rm and (not isinstance(rm["facing"], str) or rm["facing"].strip().lower() not in SUPPORTED_FACINGS):
        _add("INVALID_TRANSFORM_CONTRACT", "contract", f"runtime_manifest.facing={rm['facing']!r} unsupported")
    if not isinstance(rm.get("body_transforms"), dict):
        _add("BODY_TRANSFORM_MISSING", "transform", "runtime_manifest.body_transforms missing or not an object")
    if not isinstance(rm.get("executable_timings"), dict):
        _add("RUNTIME_CONTRACT_MISSING", "timing", "runtime_manifest.executable_timings missing or not an object")
    if not isinstance(rm.get("phase_ownership"), dict):
        _add("RUNTIME_CONTRACT_MISSING", "phases", "runtime_manifest.phase_ownership missing or not an object")


def _copy_normalized_atlas_dir(
    pdir: Path,
    am_rel: str,
    qa_rel: str | None,
    staging_dir: Path,
    dst_prefix: str,
    *,
    slot_prefix: str,
    copied_media: list[str],
    page_slots: list[dict[str, Any]],
    owner_metadata: dict[str, Any] | None = None,
) -> tuple[str, str, str]:
    """Copy a normalized transparent RGBA PNG atlas (manifest + QA + PNG pages) into runtime staging.

    Returns (dst_atlas_manifest_rel, dst_qa_rel, dst_first_page_rel).
    Fails closed on any missing, invalid, or non-PNG asset.
    """
    am_path = resolve_safe_path(pdir, am_rel)
    if not am_path.is_file():
        raise FactoryError("VFX_NOT_NORMALIZED", f"Normalized atlas manifest missing: {am_rel}")
    try:
        am = json.loads(am_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        raise FactoryError("VFX_NOT_NORMALIZED", f"Malformed atlas manifest '{am_rel}': {exc}") from exc

    qa_path = resolve_safe_path(pdir, qa_rel) if qa_rel else (am_path.parent / "normalization_qa.json")
    if not qa_path.is_file():
        raise FactoryError("VFX_NOT_NORMALIZED", f"Normalization QA missing for '{am_rel}'")
    try:
        qa = json.loads(qa_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        raise FactoryError("VFX_NOT_NORMALIZED", f"Malformed normalization QA for '{am_rel}': {exc}") from exc

    dst_dir = staging_dir / Path(*PurePosixPath(dst_prefix).parts)
    dst_dir.mkdir(parents=True, exist_ok=True)

    rewritten_pages: list[dict[str, Any]] = []
    first_page_rel = ""
    for p_entry in am.get("pages") or []:
        p_name = str(p_entry["path"])
        validate_safe_relpath(p_name)
        src_page = resolve_safe_path(am_path.parent, p_name)
        if not src_page.is_file():
            raise FactoryError("MISSING_VFX_ART", f"Normalized atlas page missing: {p_name}")
        if src_page.suffix.lower() != ".png":
            raise FactoryError("RAW_JPEG_IN_RUNTIME", f"Non-PNG atlas page forbidden in runtime: {p_name}")
        try:
            with Image.open(src_page) as pim:
                if pim.format != "PNG":
                    raise FactoryError("RAW_JPEG_IN_RUNTIME", f"Atlas page format must be PNG, got {pim.format}: {p_name}")
        except (OSError, UnidentifiedImageError) as exc:
            raise FactoryError("RAW_JPEG_IN_RUNTIME", f"Unreadable atlas page '{p_name}': {exc}") from exc
        dst_page_rel = f"{dst_prefix}/{p_name}"
        dst_page = staging_dir / Path(*PurePosixPath(dst_page_rel).parts)
        dst_page.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_page, dst_page)
        page_sha = sha256_file(dst_page)
        copied_media.append(dst_page_rel)
        page_slots.append({"slot": f"{slot_prefix}_page_{p_entry['index']}", "path": dst_page_rel, "sha256": page_sha})
        rewritten_pages.append({**p_entry, "path": p_name, "sha256": page_sha})
        if not first_page_rel:
            first_page_rel = dst_page_rel

    if not rewritten_pages:
        raise FactoryError("EMPTY_ATLAS_PAGES", f"Normalized atlas '{am_rel}' has zero PNG pages")

    # Sanitize source_path so zero authoring raw path leaks into runtime manifest/QA
    clean_am = dict(am)
    clean_am["source_path"] = f"{dst_prefix}/atlas_manifest.json"
    clean_am["pages"] = rewritten_pages
    if isinstance(owner_metadata, dict):
        for ok_k, ok_v in owner_metadata.items():
            if ok_v is not None:
                clean_am[ok_k] = ok_v
    dst_am_rel = f"{dst_prefix}/atlas_manifest.json"
    atomic_write_json(staging_dir / Path(*PurePosixPath(dst_am_rel).parts), clean_am, sort_keys=True)

    clean_qa = dict(qa)
    clean_qa["source_path"] = f"{dst_prefix}/atlas_manifest.json"
    clean_qa["atlas_pages"] = [p["path"] for p in rewritten_pages]
    dst_qa_rel = f"{dst_prefix}/normalization_qa.json"
    atomic_write_json(staging_dir / Path(*PurePosixPath(dst_qa_rel).parts), clean_qa, sort_keys=True)

    return dst_am_rel, dst_qa_rel, first_page_rel


def _is_phase1_or_base_ref(ref: str, *, target_phase_id: str | None = None) -> bool:
    is_bad, _ = is_cross_phase_or_base_ref(ref, target_phase_id=target_phase_id)
    return is_bad


def _clean_vfx_layer_entry(vl: dict[str, Any]) -> dict[str, Any]:
    raw_order = vl.get("layer_order")
    raw_layer = vl.get("layer")
    if raw_order is not None:
        order_norm = "behind" if str(raw_order).strip().lower() in BEHIND_LAYER_NAMES else "front"
    elif raw_layer is not None:
        order_norm = "behind" if str(raw_layer).strip().lower() in BEHIND_LAYER_NAMES else "front"
    else:
        order_norm = "front"
    start_val = vl.get("start_offset_ms") if vl.get("start_offset_ms") is not None else vl.get("start_ms", 0.0)
    start_f = float(start_val)
    out: dict[str, Any] = {
        "effect_id": vl.get("effect_id"),
        "layer": str(raw_layer if raw_layer is not None else order_norm),
        "layer_order": order_norm,
        "offset": list(vl.get("offset") or [0.0, 0.0]),
        "start_ms": start_f,
        "start_offset_ms": start_f,
    }
    if vl.get("fps") is not None:
        out["fps"] = float(vl["fps"])
    if vl.get("loop") is not None:
        out["loop"] = bool(vl["loop"])
    if vl.get("hold") is not None:
        out["hold"] = bool(vl["hold"])
    if vl.get("instance_id") is not None:
        out["instance_id"] = str(vl["instance_id"])
    if vl.get("anchor") is not None:
        out["anchor"] = str(vl["anchor"])
    if vl.get("anchor_point") is not None:
        out["anchor_point"] = vl["anchor_point"]
    if vl.get("coordinate_space") is not None:
        out["coordinate_space"] = str(vl["coordinate_space"])
    if vl.get("vfx_scale") is not None:
        out["vfx_scale"] = float(vl["vfx_scale"])
    if vl.get("vfx_pivot") is not None:
        out["vfx_pivot"] = list(vl["vfx_pivot"])
    if vl.get("local_offset") is not None:
        out["local_offset"] = list(vl["local_offset"])
    if vl.get("world_offset") is not None:
        out["world_offset"] = list(vl["world_offset"])
    if vl.get("role") is not None:
        out["role"] = str(vl["role"])
    return out


def _sanitize_runtime_skills(
    skill_set: dict[str, Any],
    *,
    known_build_states: set[str],
    pdir: Path | None = None,
    staging_dir: Path | None = None,
    export_mode: str = "production",
    copied_media: list[str] | None = None,
    page_slots: list[dict[str, Any]] | None = None,
    phase_atlas_rewrites: dict[str, str] | None = None,
) -> tuple[dict[str, Any], int, int]:
    """Sanitize skill_set.json while PRESERVING dedicated skill body atlases & per-phase body clips.

    NEVER overwrites dedicated ``body_clip_ref`` / normalized skill body atlases or explicit
    ``phase_body_clips`` with ``character/manifest.json#<body_state>``.
    Returns (sanitized_skill_set, skill_body_atlas_count, raw_jpeg_added).
    """
    clean_skills: dict[str, Any] = {}
    skill_body_atlas_count = 0
    raw_jpeg_added = 0
    media_list = copied_media if copied_media is not None else []
    slots_list = page_slots if page_slots is not None else []
    rewrites = phase_atlas_rewrites or {}

    def _materialize_skill_atlas(
        src_ref: str,
        qa_ref: str | None,
        dst_prefix: str,
        slot_prefix: str,
        owner_metadata: dict[str, Any] | None = None,
    ) -> tuple[str | None, str | None, str | None]:
        nonlocal skill_body_atlas_count, raw_jpeg_added
        if src_ref in rewrites:
            dst_am = rewrites[src_ref]
            return dst_am, None, None
        if pdir is None or staging_dir is None:
            if not _AUTHORING_PATH_RE.search(src_ref):
                return src_ref, None, None
            raise FactoryError("RUNTIME_REF_UNRESOLVED", f"Cannot materialize authoring skill atlas '{src_ref}' without pdir/staging_dir")
        src_p = resolve_safe_path(pdir, src_ref)
        if not src_p.is_file():
            raise FactoryError("RUNTIME_REF_UNRESOLVED", f"Dedicated skill clip ref missing: {src_ref}")
        if src_p.suffix.lower() == ".json":
            dst_am, dst_qa, dst_png = _copy_normalized_atlas_dir(
                pdir,
                src_ref,
                qa_ref if isinstance(qa_ref, str) else None,
                staging_dir,
                dst_prefix,
                slot_prefix=slot_prefix,
                copied_media=media_list,
                page_slots=slots_list,
                owner_metadata=owner_metadata,
            )
            skill_body_atlas_count += 1
            return dst_am, dst_qa, dst_png
        if src_p.suffix.lower() in _NON_PNG_RASTER_EXTS:
            if export_mode == "production":
                raise FactoryError("RAW_JPEG_IN_RUNTIME", f"Dedicated skill clip must be normalized PNG atlas: {src_ref}")
            dst_rel = f"{dst_prefix}/{src_p.name}"
            dst_file = staging_dir / Path(*PurePosixPath(dst_rel).parts)
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_p, dst_file)
            media_list.append(dst_rel)
            slots_list.append({"slot": slot_prefix, "path": dst_rel, "sha256": sha256_file(dst_file)})
            raw_jpeg_added += 1
            return dst_rel, None, dst_rel
        if src_p.suffix.lower() == ".png":
            dst_rel = f"{dst_prefix}/{src_p.name}"
            dst_file = staging_dir / Path(*PurePosixPath(dst_rel).parts)
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_p, dst_file)
            media_list.append(dst_rel)
            slots_list.append({"slot": slot_prefix, "path": dst_rel, "sha256": sha256_file(dst_file)})
            skill_body_atlas_count += 1
            return dst_rel, None, dst_rel
        raise FactoryError("RUNTIME_REF_UNRESOLVED", f"Unsupported dedicated skill clip file type: {src_ref}")

    for sid in sorted((skill_set.get("skills") or {}).keys()):
        rec = skill_set["skills"][sid]
        clip_refs = rec.get("clip_refs") or {}
        body_state = clip_refs.get("body_state")
        raw_body_clip_ref = clip_refs.get("body_clip_ref")
        raw_anim_ref = clip_refs.get("animation_ref")
        raw_qa_ref = clip_refs.get("body_clip_qa_path")

        clean_layers = [_clean_vfx_layer_entry(vl) for vl in (rec.get("vfx_layers") or [])]
        uses_vfx = list(dict.fromkeys(str(e) for e in (rec.get("uses_vfx") or []) if e))
        body_only_skill = bool(rec.get("body_only_skill", False)) or bool(rec.get("vfx_not_applicable", False))
        vfx_applicable = bool(rec.get("vfx_applicable", not bool(rec.get("vfx_not_applicable", False))))

        # Reconcile uses_vfx vs executable vfx_layers in production mode
        if export_mode == "production" and not bool(rec.get("optional", False)):
            layer_ids = {vl["effect_id"] for vl in clean_layers if vl.get("effect_id")}
            missing_vfx = sorted(set(uses_vfx) - layer_ids)
            if missing_vfx:
                raise FactoryError(
                    "SKILL_BINDING_MISSING",
                    f"Skill '{sid}' declares uses_vfx {missing_vfx} without executable vfx_layers",
                )
            if not clean_layers and not (body_only_skill or not vfx_applicable):
                raise FactoryError(
                    "SKILL_BINDING_MISSING",
                    f"Skill '{sid}' has zero executable vfx_layers and is not marked body_only_skill/vfx_applicable=false",
                )

        # Preserve dedicated skill body clip atlas (NEVER overwrite with character/manifest.json#<body_state>!)
        dst_body_clip_ref: str | None = None
        dst_body_clip_qa: str | None = None
        anim_ref: str | None = None

        dedicated_src: str | None = None
        if isinstance(raw_body_clip_ref, str) and raw_body_clip_ref.strip():
            dedicated_src = raw_body_clip_ref.strip()
        elif (
            isinstance(raw_anim_ref, str)
            and raw_anim_ref.strip()
            and not raw_anim_ref.strip().startswith("character/manifest.json#")
        ):
            dedicated_src = raw_anim_ref.strip()

        if dedicated_src is not None:
            if dedicated_src.startswith("character/manifest.json#"):
                anim_ref = dedicated_src
            else:
                dst_am, dst_qa, _ = _materialize_skill_atlas(
                    dedicated_src,
                    raw_qa_ref if isinstance(raw_qa_ref, str) else None,
                    f"skills/media/{sid}/body",
                    f"skill_{sid}_body",
                )
                dst_body_clip_ref = dst_am
                dst_body_clip_qa = dst_qa
                anim_ref = dst_am
        elif isinstance(body_state, str) and body_state in known_build_states:
            anim_ref = f"character/manifest.json#{body_state}"
        elif isinstance(raw_anim_ref, str) and raw_anim_ref.strip():
            if not _AUTHORING_PATH_RE.search(raw_anim_ref.strip()):
                anim_ref = raw_anim_ref.strip()

        # Preserve & materialize explicit per-phase body clip overrides
        dst_phase_clips: dict[str, str] = {}
        raw_pbc = clip_refs.get("phase_body_clips") or clip_refs.get("phase_clip_map") or rec.get("phase_clip_map") or {}
        if isinstance(raw_pbc, dict):
            for pid_key, pref in sorted(raw_pbc.items()):
                if not isinstance(pref, str) or not pref.strip():
                    continue
                pref_s = pref.strip()
                is_bad, bad_code = is_cross_phase_or_base_ref(pref_s, target_phase_id=pid_key, skill_id=sid)
                if pid_key != "phase_1" and is_bad:
                    if export_mode == "production":
                        raise FactoryError(
                            bad_code or "PHASE_FALLBACK_TO_PHASE1",
                            f"Skill '{sid}' phase_body_clips['{pid_key}'] falls back/crosses phase: {pref_s}",
                        )
                    dst_phase_clips[pid_key] = pref_s
                    continue
                if pref_s.startswith("character/manifest.json#"):
                    dst_phase_clips[pid_key] = pref_s
                    continue
                dst_pm_am, _, _ = _materialize_skill_atlas(
                    pref_s,
                    None,
                    f"skills/media/{sid}/phases/{pid_key}",
                    f"skill_{sid}_phase_{pid_key}",
                    owner_metadata={"owner_phase_id": pid_key, "owner_clip_kind": "skill_override", "owner_clip_name": sid},
                )
                if dst_pm_am:
                    dst_phase_clips[pid_key] = dst_pm_am

        clean_clip_refs: dict[str, Any] = {
            "body_state": body_state,
            "animation_ref": anim_ref,
        }
        if dst_body_clip_ref:
            clean_clip_refs["body_clip_ref"] = dst_body_clip_ref
        if dst_body_clip_qa:
            clean_clip_refs["body_clip_qa_path"] = dst_body_clip_qa
        if dst_phase_clips:
            clean_clip_refs["phase_body_clips"] = dst_phase_clips

        s_entry: dict[str, Any] = {
            "skill_id": sid,
            "revision": rec.get("revision"),
            "display_name": rec.get("display_name"),
            "category": rec.get("category"),
            "aliases": list(rec.get("aliases") or []),
            "phase_ids": list(rec.get("phase_ids") or []),
            "prerequisite_skill_ids": list(rec.get("prerequisite_skill_ids") or []),
            "timing": dict(rec.get("timing") or {}),
            "design_intent_timing": extract_design_intent_timing(rec),
            "clip_refs": clean_clip_refs,
            "event_markers": list(rec.get("event_markers") or []),
            "anchors": dict(rec.get("anchors") or {}),
            "telegraph": rec.get("telegraph"),
            "projectile": rec.get("projectile"),
            "vfx_layers": clean_layers,
            "uses_vfx": uses_vfx,
            "body_only_skill": body_only_skill,
            "vfx_applicable": vfx_applicable,
            "gameplay_hints": dict(rec.get("gameplay_hints") or {}),
            "art_status": rec.get("art_status"),
        }
        if isinstance(rec.get("anchor_definitions"), dict):
            s_entry["anchor_definitions"] = dict(rec["anchor_definitions"])
        if isinstance(rec.get("body_transform"), dict):
            s_entry["body_transform"] = dict(rec["body_transform"])
        if isinstance(rec.get("executable_timing"), dict):
            s_entry["executable_timing"] = dict(rec["executable_timing"])
        clean_skills[sid] = s_entry
    return (
        {
            "schema_version": skill_set.get("schema_version", "1.0.0"),
            "character_id": skill_set.get("character_id"),
            "tier": skill_set.get("tier"),
            "role": skill_set.get("role"),
            "canonical_rev": skill_set.get("canonical_rev"),
            "canonical_rev_hash": skill_set.get("canonical_rev_hash"),
            "skill_order": list(skill_set.get("skill_order") or []),
            "skills": clean_skills,
        },
        skill_body_atlas_count,
        raw_jpeg_added,
    )


def _build_runtime_readme(
    character_id: str,
    *,
    mode: str,
    badge: str,
    production_ok: bool,
    blocker_codes: list[str],
    files_count: int,
    raw_jpeg_count: int,
) -> str:
    lines = [
        f"# Runtime Package: {character_id}",
        "",
        "- Package Kind: `minimal_runtime`",
        f"- Schema Version: `{RUNTIME_EXPORT_SCHEMA_VERSION}`",
        f"- Export Mode: `{mode}`",
        f"- Badge: `{badge}`",
        f"- Production OK: `{str(production_ok).lower()}`",
        f"- Raw JPEG Animation Assets: `{raw_jpeg_count}`",
        "- Game Integration Ready: `false` (downstream engine must verify independently)",
        f"- Runtime Files (excluding SHA256SUMS.txt): `{files_count}`",
        "",
        "## Included",
        "- `runtime_manifest.json` — runtime package index, page slots, decoded RGBA hashes, gates",
        "- `asset_graph.json` — character/skill/effect/phase dependency graph",
        "- `character/manifest.json` + normalized RGBA atlas PNG pages (if build present)",
        "- `skills/skill_set.json` + `skills/media/<skill_id>/...` dedicated normalized PNG atlases",
        "- `effects/component_registry.json` + normalized RGBA VFX PNG atlases",
        "- `phases/phase_manifest.json` + normalized RGBA phase/transition/combat PNG atlases",
        "- `SHA256SUMS.txt` — deterministic SHA-256 verification list",
        "",
        "## Excluded",
        "- Raw authoring sheets / JPEGs, canonical drafts, and input references",
        "- AI prompts, generation receipts, job journals, and worker queues",
        "- Preview GIFs, contact sheets, and Python/shell scripts",
    ]
    if blocker_codes:
        lines.extend(["", "## Blockers", *[f"- `{code}`" for code in blocker_codes]])
    return "\n".join(lines) + "\n"


def export_minimal_runtime_package(
    projects_root: Path,
    character_id: str,
    output_dir: Path,
    *,
    mode: str = "production",
    allow_overwrite: bool = False,
    build_rev: str | None = None,
) -> dict[str, Any]:
    """Export a minimal runtime-only package (normalized transparent RGBA PNG atlases + JSON manifests + SHA256SUMS.txt).

    Production mode guarantees ZERO raw JPEG animation assets (`RAW_JPEG_ANIMATION_ASSETS_IN_RUNTIME == 0`),
    preserves dedicated skill body & per-phase atlases under package-internal paths, and fails closed
    on any missing binding, Phase 1 fallback, or unresolved ref.
    """
    export_mode = validate_export_mode(mode)
    cid = validate_character_id(character_id)
    out = validate_safe_output_dir(
        output_dir,
        projects_root=Path(projects_root),
        character_id=cid,
        allow_overwrite=allow_overwrite,
    )

    val = run_strict_export_validation(Path(projects_root), cid, build_rev=build_rev)
    proj = val["proj"]
    pdir = val["pdir"]
    production_ok = bool(val["production_ok"])
    blocker_codes = list(val["blocker_codes"])
    blockers = list(val["blockers"])

    gates: dict[str, Any] = {
        "core_build_present": bool(val["core_build_present"]),
        "technical_pass": bool(val["core_gates"].get("technical_pass", False)) if val["core_build_present"] else False,
        "skill_graph_valid": bool(val["skill_val"]["ok"]),
        "vfx_registry_valid": bool(val["vfx_val"]["ok"]),
        "phase_dag_valid": bool(val["phase_val"]["ok"]),
        BODY_VFX_ENGINE_VALIDATED_KEY: bool(val["vfx_val"][BODY_VFX_ENGINE_VALIDATED_KEY]),
        BODY_VFX_REAL_ART_VALIDATED_KEY: bool(val["vfx_val"][BODY_VFX_REAL_ART_VALIDATED_KEY]),
        "visual_reviewer_pass": bool(val["core_gates"].get("visual_reviewer_pass", False)),
        "owner_approved": bool(proj.get("owner_approved", False)),
        "export_compatible": bool(val["core_gates"].get("export_compatible", False)) if val["core_build_present"] else False,
        "game_integration_ready": False,
    }

    if export_mode == "production" and not production_ok:
        return {
            "ok": False,
            "package_kind": "minimal_runtime",
            "mode": export_mode,
            "badge": "BLOCKED",
            "preview_ok": False,
            "production_ok": False,
            "wrote_output": False,
            "blocker_codes": blocker_codes,
            "blockers": blockers,
            "character_id": cid,
            "schema_version": RUNTIME_EXPORT_SCHEMA_VERSION,
            "raw_jpeg_count": 0,
            "asset_graph_ok": bool(val["asset_graph"]["ok"]),
            "gates": gates,
        }

    badge = "PRODUCTION_VERIFIED" if (export_mode == "production" and production_ok) else "PREVIEW_ONLY"
    staging_dir = _create_staging_dir(out)
    try:
        copied_media: list[str] = []
        raw_jpeg_count = 0
        build_dir = val["build_dir"]
        build_manifest = val["build_manifest"]
        known_build_states: set[str] = set((build_manifest or {}).get("states", {}).keys()) if isinstance(build_manifest, dict) else set()
        page_slots: list[dict[str, Any]] = []
        phase_atlas_rewrites: dict[str, str] = {}

        # 1. Character runtime manifest + normalized PNG atlas pages ONLY
        if val["core_build_present"] and build_dir is not None and isinstance(build_manifest, dict):
            clean_bm = dict(build_manifest)
            if isinstance(clean_bm.get("source_lineage"), dict):
                clean_bm["source_lineage"] = {
                    "origin": clean_bm["source_lineage"].get("origin", "runtime_export"),
                    "inputs": [],
                }
            atomic_write_json(staging_dir / "character" / "manifest.json", clean_bm, sort_keys=True)
            for rel in sorted(set(val["atlas_page_rels"])):
                validate_safe_relpath(rel)
                src = resolve_safe_path(build_dir, rel)
                if not src.is_file():
                    if export_mode == "production":
                        raise FactoryError("MISSING_BODY_ART", f"Body atlas page missing: {rel}")
                    continue
                if src.suffix.lower() != ".png":
                    if export_mode == "production":
                        raise FactoryError("RAW_JPEG_IN_RUNTIME", f"Non-PNG body atlas forbidden in runtime: {rel}")
                    if src.suffix.lower() in _NON_PNG_RASTER_EXTS:
                        raw_jpeg_count += 1
                dst_rel = f"character/{rel}"
                dst = staging_dir / Path(*PurePosixPath(dst_rel).parts)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                copied_media.append(dst_rel)
                page_slots.append({"slot": f"character_atlas_{len(page_slots)}", "path": dst_rel, "sha256": sha256_file(dst)})

        # 2. Runtime VFX/effect registry JSON + ONLY normalized transparent RGBA PNG atlases
        registry = val["registry"]
        clean_components: dict[str, Any] = {}
        for eid in sorted((registry.get("components") or {}).keys()):
            comp = dict(registry["components"][eid])
            if comp.get("debug_preview_only") or comp.get("kind") == "telegraph":
                clean_components[eid] = {
                    "effect_id": eid,
                    "kind": comp.get("kind"),
                    "fps": comp.get("fps"),
                    "frame_count": comp.get("frame_count"),
                    "telegraph": comp.get("telegraph"),
                    "debug_preview_only": True,
                    "counts_as_ai_art": False,
                }
                continue

            dst_am: str | None = None
            dst_qa: str | None = None
            dst_atlas: str | None = None
            dst_sheet: str | None = None
            am_rel = comp.get("atlas_manifest_path")
            qa_rel = comp.get("normalized_qa_path")

            if isinstance(am_rel, str) and am_rel:
                dst_am, dst_qa, dst_atlas = _copy_normalized_atlas_dir(
                    pdir,
                    am_rel,
                    qa_rel if isinstance(qa_rel, str) else None,
                    staging_dir,
                    f"effects/{eid}",
                    slot_prefix=f"effect_{eid}",
                    copied_media=copied_media,
                    page_slots=page_slots,
                )
            elif export_mode == "production":
                raise FactoryError("VFX_NOT_NORMALIZED", f"Component '{eid}' lacks normalized RGBA PNG atlas for production runtime")
            else:
                rel = comp.get("sheet_path")
                if isinstance(rel, str) and rel:
                    src = resolve_safe_path(pdir, rel)
                    if src.is_file() and src.suffix.lower() in _RASTER_SUFFIXES:
                        dst_rel = f"effects/media/{eid}_{src.name}"
                        dst = staging_dir / Path(*PurePosixPath(dst_rel).parts)
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(src, dst)
                        copied_media.append(dst_rel)
                        page_slots.append({"slot": f"effect_{eid}_preview_sheet", "path": dst_rel, "sha256": sha256_file(dst)})
                        dst_sheet = dst_rel
                        if src.suffix.lower() in _NON_PNG_RASTER_EXTS:
                            raw_jpeg_count += 1

            clean_components[eid] = {
                "effect_id": eid,
                "revision": comp.get("revision"),
                "kind": comp.get("kind"),
                "display_name": comp.get("display_name"),
                "layer": comp.get("layer"),
                "fps": comp.get("fps"),
                "frame_count": comp.get("frame_count"),
                "loop": comp.get("loop"),
                "start_offset_ms": comp.get("start_offset_ms"),
                "anchor_offset": comp.get("anchor_offset"),
                "cell": comp.get("cell"),
                "key_color": comp.get("key_color"),
                "sheet_path": dst_sheet,
                "atlas_path": dst_atlas,
                "atlas_manifest_path": dst_am,
                "normalized_qa_path": dst_qa,
                "sheet_sha256": comp.get("sheet_sha256"),
                "telegraph": comp.get("telegraph"),
                "projectile": comp.get("projectile"),
                "art_status": comp.get("art_status"),
            }
        if clean_components:
            atomic_write_json(
                staging_dir / "effects" / "component_registry.json",
                {
                    "schema_version": registry.get("schema_version", "1.0.0"),
                    "character_id": cid,
                    BODY_VFX_ENGINE_VALIDATED_KEY: bool(val["vfx_val"][BODY_VFX_ENGINE_VALIDATED_KEY]),
                    BODY_VFX_REAL_ART_VALIDATED_KEY: bool(val["vfx_val"][BODY_VFX_REAL_ART_VALIDATED_KEY]),
                    "components": clean_components,
                },
                sort_keys=True,
            )

        # 3. Runtime phase manifest + normalized RGBA PNG atlases (built BEFORE skills so rewrites deduplicate!)
        phase_manifest = val["phase_manifest"]
        clean_phases: dict[str, Any] = {}
        for pid in sorted((phase_manifest.get("phases") or {}).keys()):
            prec = dict(phase_manifest["phases"][pid])
            dst_app_ref = prec.get("phase_appearance_ref")
            dst_app_am: str | None = None
            dst_app_qa: str | None = None
            dst_tr_ref = prec.get("transition_animation_ref")
            dst_tr_am: str | None = None
            dst_tr_qa: str | None = None

            norm_app = prec.get("normalized_appearance_path")
            if isinstance(norm_app, str) and norm_app:
                dst_app_am, dst_app_qa, first_app_png = _copy_normalized_atlas_dir(
                    pdir,
                    norm_app,
                    prec.get("normalized_appearance_qa_path"),
                    staging_dir,
                    f"phases/{pid}/appearance",
                    slot_prefix=f"phase_{pid}_appearance",
                    copied_media=copied_media,
                    page_slots=page_slots,
                    owner_metadata={"owner_phase_id": pid, "owner_clip_kind": "appearance", "owner_clip_name": "appearance"},
                )
                dst_app_ref = first_app_png
                phase_atlas_rewrites[norm_app] = dst_app_am
            elif isinstance(dst_app_ref, str) and ("/" in dst_app_ref or "." in Path(dst_app_ref).name):
                if export_mode == "production":
                    raise FactoryError("RAW_JPEG_IN_RUNTIME", f"Phase '{pid}' appearance is not a normalized PNG atlas: {dst_app_ref}")
                src = resolve_safe_path(pdir, dst_app_ref)
                if src.is_file() and src.suffix.lower() in _RASTER_SUFFIXES:
                    dst_rel = f"phases/media/{pid}_appearance_{src.name}"
                    dst = staging_dir / Path(*PurePosixPath(dst_rel).parts)
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)
                    dst_app_ref = dst_rel
                    copied_media.append(dst_rel)
                    page_slots.append({"slot": f"phase_{pid}_appearance_preview", "path": dst_rel, "sha256": sha256_file(dst)})
                    if src.suffix.lower() in _NON_PNG_RASTER_EXTS:
                        raw_jpeg_count += 1

            norm_tr = prec.get("normalized_transition_path")
            if isinstance(norm_tr, str) and norm_tr:
                dst_tr_am, dst_tr_qa, first_tr_png = _copy_normalized_atlas_dir(
                    pdir,
                    norm_tr,
                    prec.get("normalized_transition_qa_path"),
                    staging_dir,
                    f"phases/{pid}/transition",
                    slot_prefix=f"phase_{pid}_transition",
                    copied_media=copied_media,
                    page_slots=page_slots,
                    owner_metadata={"owner_phase_id": pid, "owner_clip_kind": "transition", "owner_clip_name": "transition"},
                )
                dst_tr_ref = first_tr_png
                phase_atlas_rewrites[norm_tr] = dst_tr_am
            elif isinstance(dst_tr_ref, str) and ("/" in dst_tr_ref or "." in Path(dst_tr_ref).name):
                if export_mode == "production":
                    raise FactoryError("RAW_JPEG_IN_RUNTIME", f"Phase '{pid}' transition is not a normalized PNG atlas: {dst_tr_ref}")
                src = resolve_safe_path(pdir, dst_tr_ref)
                if src.is_file() and src.suffix.lower() in _RASTER_SUFFIXES:
                    dst_rel = f"phases/media/{pid}_transition_{src.name}"
                    dst = staging_dir / Path(*PurePosixPath(dst_rel).parts)
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)
                    dst_tr_ref = dst_rel
                    copied_media.append(dst_rel)
                    page_slots.append({"slot": f"phase_{pid}_transition_preview", "path": dst_rel, "sha256": sha256_file(dst)})
                    if src.suffix.lower() in _NON_PNG_RASTER_EXTS:
                        raw_jpeg_count += 1

            clean_clips: dict[str, Any] = {}
            for st_name, c_entry in sorted((prec.get("combat_clips") or {}).items()):
                if not isinstance(c_entry, dict):
                    continue
                c_am = c_entry.get("atlas_manifest_path")
                if isinstance(c_am, str) and c_am:
                    dst_c_am, dst_c_qa, first_c_png = _copy_normalized_atlas_dir(
                        pdir,
                        c_am,
                        c_entry.get("normalized_qa_path"),
                        staging_dir,
                        f"phases/{pid}/combat/{st_name}",
                        slot_prefix=f"phase_{pid}_combat_{st_name}",
                        copied_media=copied_media,
                        page_slots=page_slots,
                        owner_metadata={"owner_phase_id": pid, "owner_clip_kind": "combat_clip", "owner_clip_name": st_name},
                    )
                    phase_atlas_rewrites[c_am] = dst_c_am
                    clean_clips[st_name] = {
                        "atlas_path": first_c_png,
                        "atlas_manifest_path": dst_c_am,
                        "normalized_qa_path": dst_c_qa,
                        "owner_phase_id": pid,
                        "fps": c_entry.get("fps", 12.0),
                        "loop": bool(c_entry.get("loop", st_name in ("idle", "run", "victory"))),
                        "hold": bool(c_entry.get("hold", st_name == "defeat")),
                    }
                elif export_mode == "production":
                    raise FactoryError("PHASE_CLIPS_INCOMPLETE", f"Phase '{pid}' combat clip '{st_name}' lacks normalized PNG atlas")

            prec_art_status = val["phase_art_status"].get(pid, prec.get("art_status"))
            ph_entry: dict[str, Any] = {
                "phase_id": pid,
                "owner_phase_id": pid,
                "phase_ownership_version": PLAYBACK_CONTRACT_SCHEMA_VERSION,
                "version": prec.get("version"),
                "order": prec.get("order"),
                "display_name": prec.get("display_name"),
                "active_skill_ids": list(prec.get("active_skill_ids") or []),
                "common_skill_ids": list(prec.get("common_skill_ids") or []),
                "transition_animation_ref": dst_tr_ref,
                "normalized_transition_path": dst_tr_am,
                "normalized_transition_qa_path": dst_tr_qa,
                "transition_vfx_ref": prec.get("transition_vfx_ref"),
                "phase_appearance_ref": dst_app_ref,
                "normalized_appearance_path": dst_app_am,
                "normalized_appearance_qa_path": dst_app_qa,
                "combat_clips": clean_clips,
                "next_phase_id": prec.get("next_phase_id"),
                "trigger_hint": dict(prec.get("trigger_hint") or {}),
                "art_status": prec_art_status,
            }
            if prec.get("intentional_scale_factor") is not None:
                ph_entry["intentional_scale_factor"] = _parse_intentional_scale(prec["intentional_scale_factor"])
            if isinstance(prec.get("body_transform"), dict):
                ph_entry["body_transform"] = dict(prec["body_transform"])
            clean_phases[pid] = ph_entry
        if clean_phases:
            atomic_write_json(
                staging_dir / "phases" / "phase_manifest.json",
                {
                    "schema_version": phase_manifest.get("schema_version", "1.0.0"),
                    "character_id": cid,
                    "canonical_rev": val["canon_rev"],
                    "canonical_rev_hash": val["canon_hash"],
                    "phase_order": list(phase_manifest.get("phase_order") or []),
                    "phases": clean_phases,
                },
                sort_keys=True,
            )

        # 4. Sanitized runtime skills JSON (preserving dedicated body atlases & per-phase body clips!)
        skill_set = val["skill_set"]
        skill_body_atlas_count = 0
        clean_skill_set: dict[str, Any] = {}
        if skill_set.get("skills"):
            clean_skill_set, skill_body_atlas_count, skill_raw_jpegs = _sanitize_runtime_skills(
                skill_set,
                known_build_states=known_build_states,
                pdir=pdir,
                staging_dir=staging_dir,
                export_mode=export_mode,
                copied_media=copied_media,
                page_slots=page_slots,
                phase_atlas_rewrites=phase_atlas_rewrites,
            )
            raw_jpeg_count += skill_raw_jpegs
            atomic_write_json(
                staging_dir / "skills" / "skill_set.json",
                clean_skill_set,
                sort_keys=True,
            )

        if export_mode == "production" and raw_jpeg_count > 0:
            raise FactoryError("RAW_JPEG_IN_RUNTIME", f"Production runtime package contains {raw_jpeg_count} raw JPEG asset(s)")

        # 4b. Compute & persist non-destructive body_transforms, authoritative executable_timings & phase_ownership
        computed_body_transforms: dict[str, Any] = {}
        computed_executable_timings: dict[str, Any] = {}
        computed_design_intent_timings: dict[str, Any] = {}
        phase_ownership_map: dict[str, Any] = {}
        if staging_dir.is_dir():
            try:
                _rt_bm = json.loads((staging_dir / "character" / "manifest.json").read_text(encoding="utf-8")) if (staging_dir / "character" / "manifest.json").is_file() else {}
                _rt_facing = str(proj.get("facing") or "right")
                _rt_body_states = _load_character_body_states(staging_dir, _rt_bm) if _rt_bm else {}
                _ref_idle_frames = _rt_body_states["idle"][0] if "idle" in _rt_body_states else None
                _ref_pivot = list(proj.get("pivot") or []) if proj.get("pivot") else None
                _ref_cell = (int(proj["cell"][0]), int(proj["cell"][1])) if proj.get("cell") else None
                _rt_eff: dict[str, tuple[list[Image.Image], dict[str, Any]]] = {}
                if (staging_dir / "effects" / "component_registry.json").is_file():
                    _rt_reg = json.loads((staging_dir / "effects" / "component_registry.json").read_text(encoding="utf-8"))
                    for _eid, _comp in sorted((_rt_reg.get("components") or {}).items()):
                        if _comp.get("debug_preview_only") or _comp.get("kind") == "telegraph":
                            continue
                        _am_rel = _comp.get("atlas_manifest_path")
                        if isinstance(_am_rel, str) and _am_rel:
                            try:
                                _rt_eff[_eid] = (_load_atlas_frames_from_runtime(staging_dir, _am_rel)[0], _comp)
                            except FactoryError:
                                if export_mode == "production":
                                    raise
                _rt_atlas_cache: dict[str, tuple[list[Image.Image], dict[str, Any]]] = {}
                if _ref_idle_frames:
                    computed_body_transforms["character:idle"] = compute_body_transform(
                        frames=_ref_idle_frames,
                        source_pivot=_ref_pivot if (_ref_pivot and len(_ref_pivot) == 2) else None,
                        reference_frames=_ref_idle_frames,
                        reference_cell=_ref_cell,
                        facing=_rt_facing,
                    )
                for _pid, _prec in sorted(clean_phases.items()):
                    _own = resolve_phase_ownership(
                        clean_phases,
                        target_phase_id=_pid,
                        phase_rec=_prec,
                        skill_set=clean_skill_set if clean_skill_set else None,
                        phase_order=list(phase_manifest.get("phase_order") or []) or None,
                        require_runtime_namespace=True,
                    )
                    phase_ownership_map[_pid] = {"ok": _own["ok"], "order": _own["order"], "is_base_phase": _own["is_base_phase"], "owner_phase_id": _pid}
                    if export_mode == "production" and not _own["ok"]:
                        raise FactoryError(_own["issues"][0]["code"], _own["issues"][0]["message"])
                    _p_intent = _parse_intentional_scale(_prec.get("intentional_scale_factor"))
                    _p_standing_scale: float | None = None
                    _p_clips = _prec.get("combat_clips") or {}
                    for _st_key in ("idle", "attack", "cast", "ultimate", "hit", "defeat"):
                        _ce = _p_clips.get(_st_key)
                        if not isinstance(_ce, dict) or not _ce.get("atlas_manifest_path"):
                            continue
                        _cfr, _cam = _load_atlas_frames_from_runtime(staging_dir, str(_ce["atlas_manifest_path"]))
                        _rt_atlas_cache[str(_ce["atlas_manifest_path"])] = (_cfr, _cam)
                        _bt_c = compute_body_transform(
                            frames=_cfr,
                            source_pivot=_cam.get("pivot"),
                            reference_frames=_ref_idle_frames,
                            reference_cell=_ref_cell,
                            facing=_rt_facing,
                            intentional_scale_factor=_p_intent,
                            uniform_scale_override=_p_standing_scale if _st_key == "defeat" else None,
                            is_defeat=(_st_key == "defeat"),
                        )
                        computed_body_transforms[f"phase:{_pid}:{_st_key}"] = _bt_c
                        if _st_key == "idle":
                            _p_standing_scale = float(_bt_c["uniform_scale"]) / max(1e-6, _p_intent)
                            _prec["body_transform"] = _bt_c
                if clean_phases:
                    atomic_write_json(
                        staging_dir / "phases" / "phase_manifest.json",
                        {
                            "schema_version": phase_manifest.get("schema_version", "1.0.0"),
                            "character_id": cid,
                            "canonical_rev": val["canon_rev"],
                            "canonical_rev_hash": val["canon_hash"],
                            "phase_order": list(phase_manifest.get("phase_order") or []),
                            "phases": clean_phases,
                        },
                        sort_keys=True,
                    )

                if clean_skill_set.get("skills"):
                    _smap = clean_skill_set["skills"]
                    _variants: list[tuple[str, str | None]] = []
                    _seen_v: set[tuple[str, str | None]] = set()
                    _s_in_ph: set[str] = set()
                    for _pid in sorted(clean_phases.keys()):
                        _pr = clean_phases[_pid]
                        for _sid in dict.fromkeys([*(_pr.get("active_skill_ids") or []), *(_pr.get("common_skill_ids") or [])]):
                            if _sid in _smap and (_sid, _pid) not in _seen_v:
                                _seen_v.add((_sid, _pid))
                                _variants.append((_sid, _pid))
                                _s_in_ph.add(_sid)
                    for _sid, _sr in sorted(_smap.items()):
                        for _pid in _sr.get("phase_ids") or []:
                            if _pid in clean_phases and (_sid, _pid) not in _seen_v:
                                _seen_v.add((_sid, _pid))
                                _variants.append((_sid, _pid))
                                _s_in_ph.add(_sid)
                    for _sid in sorted(_smap.keys()):
                        if _sid not in _s_in_ph and (_sid, None) not in _seen_v:
                            _seen_v.add((_sid, None))
                            _variants.append((_sid, None))

                    _declared_exec_before: dict[str, Any] = {
                        _sk: _sv.get("executable_timing")
                        for _sk, _sv in _smap.items()
                        if isinstance(_sv.get("executable_timing"), dict)
                    }
                    _variants_by_skill: dict[str, list[str | None]] = {}
                    for _sid_v, _pid_v in _variants:
                        _variants_by_skill.setdefault(_sid_v, []).append(_pid_v)
                    _exec_by_variant: dict[tuple[str, str | None], tuple[dict[str, Any], dict[str, Any]]] = {}
                    for _sid, _pid in _variants:
                        _sr = _smap[_sid]
                        _pr = clean_phases.get(_pid) if _pid else None
                        _vlabel = f"{_sid}@{_pid}" if _pid else _sid
                        computed_design_intent_timings[_sid] = extract_design_intent_timing(_sr)
                        try:
                            _bfr, _bfps, _bloop, _bhold, _bref, _bkind = _resolve_skill_phase_clip(
                                staging_dir,
                                sid=_sid,
                                srec=_sr,
                                phase_id=_pid,
                                phase_rec=_pr,
                                body_states=_rt_body_states,
                                atlas_cache=_rt_atlas_cache,
                                phases_map=clean_phases,
                            )
                        except FactoryError:
                            if export_mode == "production":
                                raise
                            continue
                        _l_timings: list[dict[str, Any]] = []
                        _vfx_resolved_exp: list[dict[str, Any]] = []
                        for _li, _vl in enumerate(_sr.get("vfx_layers") or []):
                            _eid = str(_vl.get("effect_id") or "")
                            if _eid not in _rt_eff:
                                continue
                            _vf, _comp = _rt_eff[_eid]
                            _v_fps = float(_vl.get("fps") if _vl.get("fps") is not None else _comp.get("fps", 12.0))
                            _v_loop = bool(_vl.get("loop") if _vl.get("loop") is not None else _comp.get("loop", False))
                            _v_hold = bool(_vl.get("hold", False))
                            _v_start = _vl.get("start_offset_ms") if _vl.get("start_offset_ms") is not None else _vl.get("start_ms", 0.0)
                            _inst_id = str(_vl.get("instance_id") or f"vfx_inst_{_li:02d}:{_eid}")
                            _l_timings.append(
                                {
                                    "instance_index": _li,
                                    "instance_id": _inst_id,
                                    "effect_id": _eid,
                                    "frame_count": len(_vf),
                                    "fps": _v_fps,
                                    "loop": _v_loop,
                                    "hold": _v_hold,
                                    "start_offset_ms": _v_start,
                                    "layer_order": _vl.get("layer_order", "front"),
                                    "anchor": _vl.get("anchor"),
                                }
                            )
                            _vfx_resolved_exp.append({**_vl, "instance_index": _li, "instance_id": _inst_id, "frames": _vf})
                        if _pid is None and _sid in _declared_exec_before and export_mode == "production":
                            _t_issues = validate_executable_timing(
                                _declared_exec_before[_sid],
                                actual_body_clip_ref=_bref,
                                actual_body_frame_count=len(_bfr),
                                actual_body_fps=_bfps,
                                actual_body_loop=_bloop,
                                actual_body_hold=_bhold,
                                actual_layer_timings=_l_timings,
                                actual_event_markers=list(_sr.get("event_markers") or []),
                            )
                            if _t_issues:
                                raise FactoryError(_t_issues[0]["code"], _t_issues[0]["message"])
                        _exec_t = build_executable_timing(
                            body_clip_ref=_bref,
                            body_frame_count=len(_bfr),
                            body_fps=_bfps,
                            body_loop=_bloop,
                            body_hold_last_frame=_bhold,
                            layer_timings=_l_timings,
                            event_markers=list(_sr.get("event_markers") or []),
                        )
                        computed_executable_timings[_vlabel] = _exec_t
                        _bt_v = compute_body_transform(
                            frames=_bfr,
                            source_pivot=_ref_pivot if (_bkind == "character_base_state" and _ref_pivot and len(_ref_pivot) == 2) else None,
                            reference_frames=_ref_idle_frames,
                            reference_cell=_ref_cell,
                            facing=_rt_facing,
                            intentional_scale_factor=_parse_intentional_scale((_pr or {}).get("intentional_scale_factor")),
                            is_defeat=((_sr.get("clip_refs") or {}).get("body_state") == "defeat"),
                        )
                        computed_body_transforms[f"skill:{_vlabel}"] = _bt_v
                        _exec_by_variant[(_sid, _pid)] = (_exec_t, _bt_v)
                        if export_mode == "production" and _vfx_resolved_exp:
                            precompute_stable_logical_viewport(
                                body_transform=_bt_v,
                                body_frames=_bfr,
                                resolved_vfx_layers=_vfx_resolved_exp,
                                skill_anchors=_sr.get("anchor_definitions") or _sr.get("anchors"),
                                facing=_rt_facing,
                            )
                    for _sid, _pids in _variants_by_skill.items():
                        if _pids == [None]:
                            _pair = _exec_by_variant.get((_sid, None))
                            if _pair is not None:
                                _et0, _bt0 = _pair
                                _smap[_sid]["executable_timing"] = _et0
                                _smap[_sid]["body_transform"] = _bt0
                        else:
                            # Phase-scoped skill: NEVER write an ambiguous unscoped phase-1 mirror into skill_set!
                            _smap[_sid].pop("executable_timing", None)
                            _smap[_sid].pop("body_transform", None)
                            _ph_et: dict[str, Any] = {}
                            _ph_bt: dict[str, Any] = {}
                            for _p in _pids:
                                if _p is not None and (_sid, _p) in _exec_by_variant:
                                    _ph_et[_p], _ph_bt[_p] = _exec_by_variant[(_sid, _p)]
                            if _ph_et:
                                _smap[_sid]["phase_executable_timings"] = _ph_et
                            if _ph_bt:
                                _smap[_sid]["phase_body_transforms"] = _ph_bt
                    atomic_write_json(
                        staging_dir / "skills" / "skill_set.json",
                        clean_skill_set,
                        sort_keys=True,
                    )
            except FactoryError:
                if export_mode == "production":
                    raise

        # 5. Asset graph
        atomic_write_json(staging_dir / "asset_graph.json", val["asset_graph"], sort_keys=True)

        # 6. Decoded RGBA hashes for runtime images
        decoded_rgba_hashes: dict[str, str] = {}
        for rel in sorted(set(copied_media)):
            digest = _decoded_rgba_sha256(staging_dir / Path(*PurePosixPath(rel).parts))
            if digest:
                decoded_rgba_hashes[rel] = digest

        # 7. Count files (+3 for runtime_manifest.json, RUNTIME_README.md, managed marker)
        current_count = 0
        for _, _, files in os.walk(staging_dir, followlinks=False):
            current_count += len(files)
        total_files = current_count + 3

        runtime_manifest: dict[str, Any] = {
            "schema_version": RUNTIME_EXPORT_SCHEMA_VERSION,
            "playback_contract_version": PLAYBACK_CONTRACT_SCHEMA_VERSION,
            "timebase_unit": TIMEBASE_UNIT,
            "package_kind": "minimal_runtime",
            "character_id": cid,
            "mode": export_mode,
            "badge": badge,
            "preview_ok": True,
            "production_ok": production_ok,
            "raw_jpeg_count": raw_jpeg_count,
            "skill_body_atlas_count": skill_body_atlas_count,
            "body_transforms": computed_body_transforms,
            "executable_timings": computed_executable_timings,
            "design_intent_timings": computed_design_intent_timings,
            "phase_ownership": phase_ownership_map,
            "blocker_codes": blocker_codes,
            "blockers": blockers,
            "tier": proj.get("tier"),
            "role": proj.get("role"),
            "profile": proj.get("profile"),
            "facing": str(proj.get("facing") or "right"),
            "canonical_rev": val["canon_rev"],
            "canonical_rev_hash": val["canon_hash"],
            "build_rev": val["selected_build_rev"] if val["core_build_present"] else None,
            "cell": list(proj.get("cell") or []),
            "pivot": list(proj.get("pivot") or []),
            "page_slots": sorted(page_slots, key=lambda s: (s["slot"], s["path"])),
            "decoded_rgba_hashes": dict(sorted(decoded_rgba_hashes.items())),
            "asset_graph_path": "asset_graph.json",
            "readme_path": "RUNTIME_README.md",
            "checksums_path": "SHA256SUMS.txt",
            "gates": gates,
            "files_count": total_files,
        }
        atomic_write_json(staging_dir / "runtime_manifest.json", runtime_manifest, sort_keys=True)
        readme = _build_runtime_readme(
            cid,
            mode=export_mode,
            badge=badge,
            production_ok=production_ok,
            blocker_codes=blocker_codes,
            files_count=total_files,
            raw_jpeg_count=raw_jpeg_count,
        )
        (staging_dir / "RUNTIME_README.md").write_bytes(readme.encode("utf-8"))
        write_managed_export_marker(staging_dir, cid, "minimal_runtime")

        all_rels, checksums_sha = _write_sha256sums(staging_dir)
        _verify_staged_checksums(staging_dir)
        # Atomic Export Transaction: reopen staged package and run strict contract verifier BEFORE commit!
        if export_mode == "production":
            staged_ver = verify_runtime_only_playback(staging_dir)
            if not staged_ver.get("ok") or not staged_ver.get("production_ok"):
                st_codes = list(staged_ver.get("blocker_codes") or ["RUNTIME_CONTRACT_MISSING"])
                st_blockers = list(staged_ver.get("blockers") or [])
                st_summary = "; ".join(f"[{b['code']}] {b['message']}" for b in st_blockers[:5]) or "Staged runtime verification failed"
                raise FactoryError(
                    st_codes[0],
                    f"Post-export runtime verification failed (staged rollback): {st_summary}",
                    details={"blocker_codes": st_codes, "blockers": st_blockers},
                )
        manifest_sha = sha256_file(staging_dir / "runtime_manifest.json")

        _commit_staged_dir(staging_dir, out, allow_overwrite=allow_overwrite)
    except Exception:
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)
        raise

    return {
        "ok": True if export_mode == "preview" else production_ok,
        "package_kind": "minimal_runtime",
        "mode": export_mode,
        "badge": badge,
        "preview_ok": True,
        "production_ok": production_ok,
        "raw_jpeg_count": raw_jpeg_count,
        "skill_body_atlas_count": skill_body_atlas_count,
        "wrote_output": True,
        "blocker_codes": blocker_codes,
        "blockers": blockers,
        "character_id": cid,
        "schema_version": RUNTIME_EXPORT_SCHEMA_VERSION,
        "manifest_path": "runtime_manifest.json",
        "manifest_sha256": manifest_sha,
        "checksums_sha256": checksums_sha,
        "readme_path": "RUNTIME_README.md",
        "files_count": len(all_rels),
        "decoded_rgba_count": len(decoded_rgba_hashes),
        "asset_graph_ok": bool(val["asset_graph"]["ok"]),
        "gates": gates,
    }


def _safe_extract_runtime_zip(zip_path: Path, dst_dir: Path) -> None:
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            name = info.filename
            if not name or name.endswith("/"):
                continue
            validate_safe_relpath(name)
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise FactoryError("SYMLINK_REJECTED", f"Symlink entry forbidden in runtime zip: {name}")
            target = resolve_safe_path(dst_dir, name)
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src_f, target.open("wb") as out_f:
                shutil.copyfileobj(src_f, out_f)


def _load_atlas_frames_from_runtime(base_dir: Path, am_rel: str) -> tuple[list[Image.Image], dict[str, Any]]:
    am_path = resolve_safe_path(base_dir, am_rel)
    if not am_path.is_file():
        raise FactoryError("RUNTIME_REF_UNRESOLVED", f"Runtime atlas manifest missing: {am_rel}")
    try:
        am = _load_runtime_json_file(am_path, am_rel)
    except FactoryError:
        raise
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        raise FactoryError("RUNTIME_REF_UNRESOLVED", f"Malformed runtime atlas manifest '{am_rel}': {exc}") from exc
    pages: dict[int, Image.Image] = {}
    for p_entry in am.get("pages") or []:
        p_idx = int(p_entry["index"])
        p_file = resolve_safe_path(am_path.parent, str(p_entry["path"]))
        if not p_file.is_file() or p_file.suffix.lower() != ".png":
            raise FactoryError("RAW_JPEG_IN_RUNTIME", f"Runtime atlas page must be PNG: {p_entry['path']}")
        try:
            with Image.open(p_file) as pim:
                if pim.format != "PNG":
                    raise FactoryError("RAW_JPEG_IN_RUNTIME", f"Runtime atlas page not PNG: {p_entry['path']}")
                if pim.width > 1024 or pim.height > 1024:
                    raise FactoryError("ATLAS_TOO_LARGE", f"Runtime atlas page exceeds 1024x1024: {p_entry['path']}")
                pages[p_idx] = pim.convert("RGBA").copy()
        except (OSError, UnidentifiedImageError) as exc:
            raise FactoryError("CORRUPT_RUNTIME_IMAGE", f"Unreadable/corrupt runtime atlas page '{p_entry['path']}': {exc}") from exc
    frames: list[Image.Image] = []
    for fe in am.get("frames") or []:
        p_idx = int(fe["page"])
        x, y, w, h = (int(v) for v in fe["rect"])
        if p_idx not in pages:
            raise FactoryError("OUT_OF_BOUNDS_ATLAS_RECT", f"Missing page {p_idx} in {am_rel}")
        pim = pages[p_idx]
        if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > pim.width or y + h > pim.height:
            raise FactoryError("OUT_OF_BOUNDS_ATLAS_RECT", f"Out of bounds rect in {am_rel}")
        frames.append(pim.crop((x, y, x + w, y + h)))
    if not frames:
        raise FactoryError("EMPTY_FRAME_REJECTED", f"Runtime atlas has zero frames: {am_rel}")
    return frames, am


def _load_character_body_states(
    rdir: Path,
    bm: dict[str, Any],
) -> dict[str, tuple[list[Image.Image], float, bool, bool]]:
    pages: dict[int, Image.Image] = {}
    for i, p_entry in enumerate(bm.get("pages") or []):
        p_idx = int(p_entry["index"]) if isinstance(p_entry, dict) else i
        p_rel = str(p_entry["path"]) if isinstance(p_entry, dict) else str(p_entry)
        p_file = resolve_safe_path(rdir / "character", p_rel)
        if not p_file.is_file() or p_file.suffix.lower() != ".png":
            continue
        with Image.open(p_file) as pim:
            if pim.format != "PNG":
                continue
            pages[p_idx] = pim.convert("RGBA").copy()
    body_states: dict[str, tuple[list[Image.Image], float, bool, bool]] = {}
    for st_name, st_meta in sorted((bm.get("states") or {}).items()):
        frames: list[Image.Image] = []
        for fr in st_meta.get("frames") or []:
            if isinstance(fr, (list, tuple)):
                x, y, w, h = int(fr[0]), int(fr[1]), int(fr[2]), int(fr[3])
                p_idx = int(fr[4]) if len(fr) >= 5 else 0
            else:
                rect = fr.get("rect") or [fr["x"], fr["y"], fr["w"], fr["h"]]
                x, y, w, h = (int(v) for v in rect)
                p_idx = int(fr.get("page", 0))
            if p_idx not in pages:
                break
            pim = pages[p_idx]
            if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > pim.width or y + h > pim.height:
                break
            frames.append(pim.crop((x, y, x + w, y + h)))
        if frames:
            hold = bool(st_meta.get("hold", False) or st_name == "defeat")
            loop = False if hold else bool(st_meta.get("loop", True))
            body_states[st_name] = (frames, float(st_meta.get("fps", 12.0)), loop, hold)
    return body_states


def _composite_multi_layer_frame(
    *,
    body_frames: list[Image.Image],
    body_fps: Any,
    body_loop: bool,
    body_hold: bool,
    resolved_vfx_layers: list[dict[str, Any]],
    time_ms: Fraction | float | int | str,
    canvas_size: tuple[int, int],
    body_transform: dict[str, Any] | None = None,
    viewport: dict[str, Any] | None = None,
    skill_anchors: dict[str, Any] | None = None,
    facing: str | None = None,
) -> dict[str, Any]:
    """Exact-rational multi-layer RGBA compositor on a single stable logical viewport.

    Layer order is strictly: behind VFX (sorted by instance_index) -> body -> front VFX (sorted by instance_index).
    """
    t_ms_q = to_exact_fraction(time_ms, field_name="time_ms", allow_zero=True, allow_negative=False)
    body_idx_opt = resolve_frame_index_exact(
        t_ms_q,
        body_fps,
        len(body_frames),
        loop=body_loop,
        hold=body_hold,
        start_offset_ms=0,
        clamp_when_not_loop=True,
    )
    body_idx = int(body_idx_opt) if body_idx_opt is not None else (len(body_frames) - 1)

    eff_bt = body_transform
    if eff_bt is None:
        bw, bh = int(body_frames[body_idx].width), int(body_frames[body_idx].height)
        eff_bt = compute_body_transform(
            frames=body_frames,
            source_pivot=(bw / 2.0, float(bh)),
            reference_frames=body_frames,
            facing=facing or "right",
        )
    eff_vp = viewport
    if eff_vp is None:
        eff_vp = precompute_stable_logical_viewport(
            body_transform=eff_bt,
            body_frames=body_frames,
            resolved_vfx_layers=resolved_vfx_layers,
            skill_anchors=skill_anchors,
            facing=facing,
            base_canvas_size=canvas_size,
        )

    cw, ch = int(eff_vp["canvas_size"][0]), int(eff_vp["canvas_size"][1])
    btx, bty = int(eff_vp["body_tl_xy"][0]), int(eff_vp["body_tl_xy"][1])
    body_im = apply_body_transform_to_frame(body_frames[body_idx], eff_bt, render_facing=eff_vp.get("facing"))

    body_layer = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    body_layer.paste(body_im, (btx, bty))
    body_visible_pixels = int((np.array(body_layer, dtype=np.uint8)[:, :, 3] > 0).sum())

    # Index precomputed anchor placements by instance_index
    anc_by_idx: dict[int, dict[str, Any]] = {
        int(ra["instance_index"]): ra for ra in (eff_vp.get("resolved_anchors") or [])
    }

    behind_placements: list[tuple[int, Image.Image, int, int, str]] = []
    front_placements: list[tuple[int, Image.Image, int, int, str]] = []
    active_eids: list[str] = []
    active_instances: list[dict[str, Any]] = []

    for idx, vl in enumerate(resolved_vfx_layers):
        v_frames: list[Image.Image] = vl["frames"]
        if not v_frames:
            continue
        inst_idx = int(vl.get("instance_index", idx))
        inst_id = str(vl.get("instance_id") or f"vfx_inst_{inst_idx:02d}:{vl['effect_id']}")
        start_raw = vl.get("start_offset_ms") if vl.get("start_offset_ms") is not None else vl.get("start_ms", 0)
        v_idx = resolve_frame_index_exact(
            t_ms_q,
            vl["fps"],
            len(v_frames),
            loop=bool(vl.get("loop", False)),
            hold=bool(vl.get("hold", False)),
            start_offset_ms=start_raw,
            clamp_when_not_loop=False,
        )
        if v_idx is None:
            continue
        ra = anc_by_idx.get(inst_idx)
        if ra is None:
            raise FactoryError("VFX_ANCHOR_UNRESOLVED", f"Missing precomputed anchor for VFX instance '{inst_id}'")
        v_im = v_frames[v_idx].convert("RGBA")
        vlw, vlh = int(ra["vfx_logical_size"][0]), int(ra["vfx_logical_size"][1])
        if (v_im.width, v_im.height) != (vlw, vlh):
            v_im = v_im.resize((vlw, vlh), resample=Image.Resampling.NEAREST)
        vx, vy = int(ra["vfx_origin_xy_logical"][0]), int(ra["vfx_origin_xy_logical"][1])
        active_eids.append(str(vl["effect_id"]))
        active_instances.append(
            {
                "instance_index": inst_idx,
                "instance_id": inst_id,
                "effect_id": str(vl["effect_id"]),
                "vfx_frame_index": int(v_idx),
            }
        )
        if str(ra.get("layer_order") or vl.get("layer_order", "front")) == "behind":
            behind_placements.append((inst_idx, v_im, vx, vy, inst_id))
        else:
            front_placements.append((inst_idx, v_im, vx, vy, inst_id))

    behind_placements.sort(key=lambda t: t[0])
    front_placements.sort(key=lambda t: t[0])

    effect_only = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    composite = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    clipped_vfx_pixels = 0

    def _paste_and_composite(placements: list[tuple[int, Image.Image, int, int, str]]) -> None:
        nonlocal effect_only, composite, clipped_vfx_pixels
        for _ii, v_im, vx, vy, _iid in placements:
            v_arr = np.array(v_im, dtype=np.uint8)
            v_fg = v_arr[:, :, 3] > 0
            if np.any(v_fg):
                vys, vxs = np.where(v_fg)
                gx, gy = vxs + vx, vys + vy
                clipped_vfx_pixels += int(((gx < 0) | (gx >= cw) | (gy < 0) | (gy >= ch)).sum())
            layer_img = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
            layer_img.paste(v_im, (vx, vy))
            effect_only = Image.alpha_composite(effect_only, layer_img)
            composite = Image.alpha_composite(composite, layer_img)

    _paste_and_composite(behind_placements)
    composite = Image.alpha_composite(composite, body_layer)
    _paste_and_composite(front_placements)

    return {
        "body_frame_index": body_idx,
        "active_vfx_layers": active_eids,
        "active_vfx_instances": active_instances,
        "canvas_size": [cw, ch],
        "body_root_xy": list(eff_vp["body_root_xy"]),
        "body_visible_pixels": body_visible_pixels,
        "clipped_vfx_pixels": clipped_vfx_pixels,
        "body_image": body_layer,
        "effect_image": effect_only,
        "composite_image": composite,
    }


def _verify_timeline_events_at_speeds(
    event_markers: list[dict[str, Any]],
    *,
    duration_ms: Fraction | float | int | str,
    fps: Any = None,
    frame_count: int | None = None,
    speeds: tuple[float, ...] = _VERIFY_SPEEDS,
) -> dict[str, Any]:
    """Exact rational visual marker crossing verifier (0.5x/1x/2x + irregular dt + long dt + replay reset)."""
    return verify_event_marker_crossings_exact(
        event_markers,
        duration_ms=duration_ms,
        fps=fps,
        frame_count=frame_count,
        speeds=tuple(to_exact_fraction(s, field_name="speed", allow_zero=False) for s in speeds),
    )


def _build_full_timeline_timestamps(
    *,
    body_frame_count: int,
    body_fps: Any,
    body_hold: bool,
    body_loop: bool,
    resolved_vfx_layers: list[dict[str, Any]],
    event_markers: list[dict[str, Any]],
    declared_duration_ms: float | None = None,
) -> tuple[list[float], float]:
    """Compatibility wrapper returning display float timestamps from the exact rational schedule."""
    sched = build_exact_timeline_schedule(
        body_frame_count=body_frame_count,
        body_fps=body_fps,
        body_loop=body_loop,
        body_hold=body_hold,
        vfx_layers=[
            {
                **vl,
                "frame_count": len(vl.get("frames") or []),
            }
            for vl in resolved_vfx_layers
        ],
        event_markers=event_markers,
        horizon_ms=declared_duration_ms if (declared_duration_ms and declared_duration_ms > 0) else None,
    )
    return list(sched["timestamps_ms"]), round(float(sched["composite_duration_ms_q"]), 6)


def _save_rgba_gif(frames: list[Image.Image], durations_ms: list[int], out_path: Path, *, loop: int = 0) -> None:
    if not frames:
        raise FactoryError("EMPTY_FRAME_REJECTED", f"Cannot write empty GIF: {out_path.name}")
    max_w = max(f.width for f in frames)
    max_h = max(f.height for f in frames)
    pal_frames: list[Image.Image] = []
    for fr in frames:
        rgba = Image.new("RGBA", (max_w, max_h), (0, 0, 0, 0))
        rgba.paste(fr.convert("RGBA"), ((max_w - fr.width) // 2, (max_h - fr.height) // 2))
        alpha = rgba.getchannel("A")
        mask = Image.eval(alpha, lambda a: 255 if a <= 127 else 0)
        p_img = rgba.convert("RGB").quantize(colors=255, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
        p_img.paste(255, mask=mask)
        p_img.info["transparency"] = 255
        pal_frames.append(p_img)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    durs = [max(20, int(round(d))) for d in durations_ms]
    if len(durs) != len(pal_frames):
        durs = [80] * len(pal_frames)
    pal_frames[0].save(
        out_path,
        format="GIF",
        save_all=True,
        append_images=pal_frames[1:],
        duration=durs,
        loop=loop,
        disposal=2,
        transparency=255,
        optimize=False,
    )


def _durations_from_timestamps_exact(timestamps_q: list[Fraction], fallback_ms: int = 83) -> list[int]:
    if not timestamps_q:
        return []
    if len(timestamps_q) == 1:
        return [max(20, int(fallback_ms))]
    durs: list[int] = []
    for i in range(len(timestamps_q) - 1):
        delta_q = timestamps_q[i + 1] - timestamps_q[i]
        durs.append(max(20, int(round(float(delta_q)))))
    durs.append(max(20, int(durs[-1])))
    return durs


def _count_encoded_gif_frames(gif_path: Path) -> int:
    with Image.open(gif_path) as gim:
        return sum(1 for _ in ImageSequence.Iterator(gim))


def _resolve_skill_phase_clip(
    rdir: Path,
    *,
    sid: str,
    srec: dict[str, Any],
    phase_id: str | None,
    phase_rec: dict[str, Any] | None,
    body_states: dict[str, tuple[list[Image.Image], float, bool, bool]],
    atlas_cache: dict[str, tuple[list[Image.Image], dict[str, Any]]],
    phases_map: dict[str, dict[str, Any]] | None = None,
) -> tuple[list[Image.Image], float, bool, bool, str, str]:
    """Authoritative runtime body clip resolver with ZERO silent Phase 1 fallback or implicit order=0."""
    clip_refs = srec.get("clip_refs") or {}
    body_state = clip_refs.get("body_state")
    timing = srec.get("timing") or {}
    default_fps = float(timing.get("fps", 12.0))

    def _load_cached(rel: str) -> tuple[list[Image.Image], dict[str, Any]]:
        if rel not in atlas_cache:
            atlas_cache[rel] = _load_atlas_frames_from_runtime(rdir, rel)
        return atlas_cache[rel]

    def _load_atlas_clip(rel: str, src_kind: str, *, owner_phase_id: str | None = None, is_base_owner: bool = False, clip_kind: str = "combat_clip", clip_name: str = "") -> tuple[list[Image.Image], float, bool, bool, str, str]:
        if _AUTHORING_PATH_RE.search(rel):
            raise FactoryError("AUTHORING_REF_IN_RUNTIME", f"Authoring path leak in runtime clip ref: {rel}")
        frames, am = _load_cached(rel)
        if owner_phase_id is not None:
            own_issues = check_phase_clip_ownership(
                phase_id=owner_phase_id,
                is_base_phase=is_base_owner,
                clip_kind=clip_kind,
                clip_name=clip_name or sid,
                ref_path=rel,
                atlas_manifest=am,
                skill_id=sid if clip_kind == "skill_override" else None,
                require_runtime_namespace=True,
            )
            if own_issues:
                raise FactoryError(own_issues[0]["code"], own_issues[0]["message"])
        fps = float(am.get("fps") or default_fps)
        hold = bool(am.get("hold", False) or body_state == "defeat")
        loop = False if hold else bool(am.get("loop", False))
        return frames, fps, loop, hold, rel, src_kind

    raw_pbc_cand = clip_refs.get("phase_body_clips") or clip_refs.get("phase_clip_map") or srec.get("phase_clip_map")
    pbc = raw_pbc_cand if isinstance(raw_pbc_cand, dict) else {}

    # Case A: Phase-scoped resolution (explicit order required; NO implicit order=0 fallback!)
    if phase_id is not None and phase_rec is not None:
        raw_order = phase_rec.get("order")
        if isinstance(raw_order, bool) or not isinstance(raw_order, int) or raw_order < 0:
            raise FactoryError(
                "PHASE_OWNERSHIP_VIOLATION",
                f"Phase '{phase_id}' missing or invalid explicit integer order={raw_order!r}",
            )
        pm_all = phases_map if isinstance(phases_map, dict) else {phase_id: phase_rec}
        is_base_order = (int(raw_order) == 0) and (phase_id == "phase_1" or "phase_1" not in pm_all)
        if not is_base_order:
            explicit = pbc.get(phase_id)
            if isinstance(explicit, str) and explicit.strip():
                exp_s = explicit.strip()
                is_bad, bad_code = is_cross_phase_or_base_ref(exp_s, target_phase_id=phase_id, skill_id=sid)
                if is_bad:
                    raise FactoryError(
                        bad_code or "PHASE_FALLBACK_TO_PHASE1",
                        f"Phase '{phase_id}' skill '{sid}' references wrong owner clip: {exp_s}",
                    )
                return _load_atlas_clip(exp_s, "phase_skill_override", owner_phase_id=phase_id, is_base_owner=False, clip_kind="skill_override", clip_name=sid)
            clips = phase_rec.get("combat_clips") if isinstance(phase_rec.get("combat_clips"), dict) else {}
            if body_state and isinstance(clips.get(body_state), dict):
                ce = clips[body_state]
                c_am = ce.get("atlas_manifest_path")
                if isinstance(c_am, str) and c_am.strip():
                    is_bad, bad_code = is_cross_phase_or_base_ref(c_am, target_phase_id=phase_id)
                    if is_bad:
                        raise FactoryError(
                            bad_code or "PHASE_FALLBACK_TO_PHASE1",
                            f"Phase '{phase_id}' combat clip '{body_state}' points to wrong owner: {c_am}",
                        )
                    frames, fps, loop, hold, ref, _ = _load_atlas_clip(
                        c_am.strip(),
                        "phase_combat_clip",
                        owner_phase_id=phase_id,
                        is_base_owner=False,
                        clip_kind="combat_clip",
                        clip_name=str(body_state),
                    )
                    if ce.get("fps") is not None:
                        fps = float(ce["fps"])
                    if ce.get("hold") is not None:
                        hold = bool(ce["hold"])
                    if ce.get("loop") is not None:
                        loop = False if hold else bool(ce["loop"])
                    return frames, fps, loop, hold, ref, "phase_combat_clip"
            if body_state == "idle" and isinstance(phase_rec.get("normalized_appearance_path"), str):
                app_am = str(phase_rec["normalized_appearance_path"]).strip()
                if app_am:
                    return _load_atlas_clip(
                        app_am,
                        "phase_appearance_idle",
                        owner_phase_id=phase_id,
                        is_base_owner=False,
                        clip_kind="appearance",
                        clip_name="appearance",
                    )
            raise FactoryError(
                "PHASE_SKILL_CLIP_MISSING",
                f"Phase '{phase_id}' skill '{sid}' (body_state={body_state!r}) has no phase-specific clip",
            )

        # Case B: Explicit base phase (order == 0)
        explicit = pbc.get(phase_id)
        if isinstance(explicit, str) and explicit.strip():
            exp_s = explicit.strip()
            if exp_s.startswith("character/manifest.json#"):
                st_frag = exp_s.split("#", 1)[1]
                if st_frag in body_states:
                    fr, fps, loop, hold = body_states[st_frag]
                    return fr, fps, loop, hold, exp_s, "character_base_state"
                raise FactoryError("RUNTIME_REF_UNRESOLVED", f"Skill '{sid}' ref '{exp_s}' missing from character atlas")
            return _load_atlas_clip(exp_s, "phase_skill_override", owner_phase_id=phase_id, is_base_owner=True, clip_kind="skill_override", clip_name=sid)

    # Priority: dedicated skill body clip atlas (MUST NOT be overridden by character/manifest.json#<body_state>!)
    bcr = clip_refs.get("body_clip_ref")
    if isinstance(bcr, str) and bcr.strip() and not bcr.strip().startswith("character/manifest.json#"):
        return _load_atlas_clip(bcr.strip(), "dedicated_skill_atlas")

    anim_ref = clip_refs.get("animation_ref")
    if isinstance(anim_ref, str) and anim_ref.strip() and not anim_ref.strip().startswith("character/manifest.json#"):
        return _load_atlas_clip(anim_ref.strip(), "dedicated_skill_atlas")

    # Base phase's own normalized combat clip (when present)
    if phase_id is not None and phase_rec is not None:
        clips = phase_rec.get("combat_clips") if isinstance(phase_rec.get("combat_clips"), dict) else {}
        if body_state and isinstance(clips.get(body_state), dict) and clips[body_state].get("atlas_manifest_path"):
            ce = clips[body_state]
            frames, fps, loop, hold, ref, _ = _load_atlas_clip(
                str(ce["atlas_manifest_path"]).strip(),
                "phase_combat_clip",
                owner_phase_id=phase_id,
                is_base_owner=True,
                clip_kind="combat_clip",
                clip_name=str(body_state),
            )
            if ce.get("fps") is not None:
                fps = float(ce["fps"])
            if ce.get("hold") is not None:
                hold = bool(ce["hold"])
            if ce.get("loop") is not None:
                loop = False if hold else bool(ce["loop"])
            return frames, fps, loop, hold, ref, "phase_combat_clip"

    # Base character manifest state
    if body_state and body_state in body_states:
        fr, fps, loop, hold = body_states[body_state]
        return fr, fps, loop, hold, f"character/manifest.json#{body_state}", "character_base_state"

    raise FactoryError(
        "RUNTIME_REF_UNRESOLVED",
        f"Skill '{sid}' (phase={phase_id}) could not resolve any package-local body clip",
    )


def _evaluate_runtime_package(
    runtime_zip_or_dir: Path | str,
    *,
    max_opaque_key_ratio: float = MAX_OPAQUE_KEY_RATIO,
    render_previews_dir: Path | None = None,
    render_anchor_overlays: bool = False,
) -> dict[str, Any]:
    src = Path(runtime_zip_or_dir)
    if not src.exists():
        raise FactoryError("FILE_NOT_FOUND", f"Runtime package not found: {src.name}")

    def _run_on_dir(rdir: Path) -> dict[str, Any]:
        blockers: list[dict[str, str]] = []

        def _add(code: str, section: str, message: str) -> None:
            blockers.append({"code": code, "section": section, "message": message})

        try:
            _verify_staged_checksums(rdir)
            checksums_ok = True
        except FactoryError as exc:
            checksums_ok = False
            _add(exc.code, "integrity", exc.message)

        rm_path = rdir / "runtime_manifest.json"
        if not rm_path.is_file():
            _add("MISSING_RUNTIME_MANIFEST", "integrity", "runtime_manifest.json missing")
            return {
                "ok": False,
                "production_ok": False,
                "package_kind": "minimal_runtime",
                "character_id": None,
                "blocker_codes": sorted({b["code"] for b in blockers}),
                "blockers": blockers,
                "raw_jpeg_count": 0,
                "raw_jpeg_files": [],
                "opaque_key_ratio_max": 0.0,
                "skills_checked": 0,
                "skills_expected": 0,
                "skills_rendered": 0,
                "phase_variants_expected": 0,
                "phase_variants_rendered": 0,
                "layers_expected": 0,
                "layers_rendered": 0,
                "timeline_samples_expected": 0,
                "timeline_samples_rendered": 0,
                "effects_checked": 0,
                "phases_checked": 0,
                "composites_checked": 0,
                "events_checked": 0,
                "missing_or_skipped": [],
                "per_skill_results": [],
                "checks": {"checksums_ok": checksums_ok},
            }

        try:
            rm = _load_runtime_json_file(rm_path, "runtime_manifest.json")
        except FactoryError as exc:
            _add(exc.code, "integrity", exc.message)
            return {
                "ok": False,
                "production_ok": False,
                "package_kind": "minimal_runtime",
                "schema_version": None,
                "playback_contract_version": None,
                "timebase_unit": None,
                "character_id": None,
                "mode": None,
                "badge": "BLOCKED",
                "blocker_codes": sorted({b["code"] for b in blockers}),
                "blockers": blockers,
                "raw_jpeg_count": 0,
                "raw_jpeg_files": [],
                "opaque_key_ratio_max": 0.0,
                "skills_checked": 0,
                "skills_expected": 0,
                "skills_rendered": 0,
                "phase_variants_expected": 0,
                "phase_variants_rendered": 0,
                "layers_expected": 0,
                "layers_rendered": 0,
                "timeline_samples_expected": 0,
                "timeline_samples_rendered": 0,
                "effects_checked": 0,
                "phases_checked": 0,
                "composites_checked": 0,
                "events_checked": 0,
                "missing_or_skipped": [],
                "per_skill_results": [],
                "checks": {"checksums_ok": checksums_ok},
            }

        _validate_runtime_manifest_header_and_schema(rm, _add)
        cid = str(rm.get("character_id") or "")
        key_color = "#00FF00"

        # 2. Scan for raw JPEGs / non-PNG animation assets & forbidden authoring files
        raw_jpeg_files: list[str] = []
        for root, dirs, files in os.walk(rdir, followlinks=False):
            rpath = Path(root)
            dirs.sort()
            for fname in sorted(files):
                fpath = rpath / fname
                rel = fpath.relative_to(rdir).as_posix()
                low = rel.lower()
                if fpath.suffix.lower() in _NON_PNG_RASTER_EXTS:
                    raw_jpeg_files.append(rel)
                if low.endswith(".py") or low.endswith(".gif") or "receipt" in low or "prompt" in low:
                    _add("AUTHORING_REF_IN_RUNTIME", "security", f"Forbidden authoring artifact in runtime: {rel}")
        if raw_jpeg_files:
            _add("RAW_JPEG_IN_RUNTIME", "media", f"Raw non-PNG image(s) found in runtime: {raw_jpeg_files}")

        # 3. Verify decoded_rgba_hashes
        opaque_key_max = 0.0
        hash_ok = True
        for rel, exp_hash in sorted((rm.get("decoded_rgba_hashes") or {}).items()):
            try:
                fpath = resolve_safe_path(rdir, rel)
            except FactoryError as exc:
                _add(exc.code, "integrity", exc.message)
                hash_ok = False
                continue
            if not fpath.is_file():
                _add("MISSING_RUNTIME_MEDIA", "integrity", f"Missing runtime media: {rel}")
                hash_ok = False
                continue
            actual = _decoded_rgba_sha256(fpath)
            if actual != exp_hash:
                _add("CHECKSUM_MISMATCH", "integrity", f"Decoded RGBA hash mismatch: {rel}")
                hash_ok = False

        # 4. Load character atlas frames (catching OSError/UnidentifiedImageError + non-PNG format!)
        body_states: dict[str, tuple[list[Image.Image], float, bool, bool]] = {}
        char_cell = [int(rm["cell"][0]), int(rm["cell"][1])] if rm.get("cell") else [64, 64]
        char_mpath = rdir / "character" / "manifest.json"
        if char_mpath.is_file():
            try:
                bm = _load_runtime_json_file(char_mpath, "character/manifest.json")
            except FactoryError as exc:
                _add(exc.code, "character", exc.message)
                bm = {}
            if isinstance(bm.get("cell"), list) and len(bm["cell"]) == 2:
                char_cell = [int(bm["cell"][0]), int(bm["cell"][1])]
            pages: dict[int, Image.Image] = {}
            for i, p_entry in enumerate(bm.get("pages") or []):
                p_idx = int(p_entry["index"]) if isinstance(p_entry, dict) else i
                p_rel = str(p_entry["path"]) if isinstance(p_entry, dict) else str(p_entry)
                p_file = resolve_safe_path(rdir / "character", p_rel)
                if not p_file.is_file() or p_file.suffix.lower() != ".png":
                    _add("RAW_JPEG_IN_RUNTIME", "character", f"Character atlas must be PNG: {p_rel}")
                    continue
                try:
                    with Image.open(p_file) as pim:
                        if pim.format != "PNG":
                            if f"character/{p_rel}" not in raw_jpeg_files:
                                raw_jpeg_files.append(f"character/{p_rel}")
                            _add("RAW_JPEG_IN_RUNTIME", "character", f"Character atlas not PNG ({pim.format}): {p_rel}")
                            continue
                        if pim.width > 1024 or pim.height > 1024:
                            _add("ATLAS_TOO_LARGE", "character", f"Character atlas > 1024x1024: {p_rel}")
                            continue
                        pages[p_idx] = pim.convert("RGBA").copy()
                except (OSError, UnidentifiedImageError) as exc:
                    _add("CORRUPT_RUNTIME_IMAGE", "character", f"Unreadable/corrupt character atlas '{p_rel}': {exc}")
                    continue
                kr = float(compute_opaque_key_ratio(pages[p_idx], key_color)["opaque_key_ratio"])
                opaque_key_max = max(opaque_key_max, kr)
                if kr > max_opaque_key_ratio:
                    _add("OPAQUE_KEY_FLOOD", "character", f"Character atlas '{p_rel}' opaque_key_ratio={kr:.4f}")
            for st_name, st_meta in sorted((bm.get("states") or {}).items()):
                frames: list[Image.Image] = []
                for fr in st_meta.get("frames") or []:
                    if isinstance(fr, (list, tuple)):
                        x, y, w, h = int(fr[0]), int(fr[1]), int(fr[2]), int(fr[3])
                        p_idx = int(fr[4]) if len(fr) >= 5 else 0
                    else:
                        rect = fr.get("rect") or [fr["x"], fr["y"], fr["w"], fr["h"]]
                        x, y, w, h = (int(v) for v in rect)
                        p_idx = int(fr.get("page", 0))
                    if p_idx not in pages:
                        _add("OUT_OF_BOUNDS_ATLAS_RECT", "character", f"State '{st_name}' references missing page {p_idx}")
                        break
                    pim = pages[p_idx]
                    if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > pim.width or y + h > pim.height:
                        _add("OUT_OF_BOUNDS_ATLAS_RECT", "character", f"State '{st_name}' rect out of bounds")
                        break
                    frames.append(pim.crop((x, y, x + w, y + h)))
                if frames:
                    hold = bool(st_meta.get("hold", False) or st_name == "defeat")
                    loop = False if hold else bool(st_meta.get("loop", True))
                    body_states[st_name] = (frames, float(st_meta.get("fps", 12.0)), loop, hold)
        else:
            _add("MISSING_BODY_ART", "character", "character/manifest.json missing in runtime package")

        # 5. Effects / VFX runtime atlases
        effects_frames: dict[str, tuple[list[Image.Image], dict[str, Any]]] = {}
        effects_checked = 0
        eff_mpath = rdir / "effects" / "component_registry.json"
        if eff_mpath.is_file():
            try:
                reg = _load_runtime_json_file(eff_mpath, "effects/component_registry.json")
            except FactoryError as exc:
                _add(exc.code, "effects", exc.message)
                reg = {}
            for eid, comp in sorted((reg.get("components") or {}).items()):
                if comp.get("debug_preview_only") or comp.get("kind") == "telegraph":
                    continue
                effects_checked += 1
                if isinstance(comp.get("sheet_path"), str) and _AUTHORING_PATH_RE.search(comp["sheet_path"]):
                    _add("AUTHORING_REF_IN_RUNTIME", "effects", f"Effect '{eid}' leaks authoring sheet_path: {comp['sheet_path']}")
                am_rel = comp.get("atlas_manifest_path")
                if not isinstance(am_rel, str) or not am_rel:
                    _add("VFX_NOT_NORMALIZED", "effects", f"Effect '{eid}' missing normalized atlas_manifest_path in runtime")
                    continue
                if _AUTHORING_PATH_RE.search(am_rel):
                    _add("AUTHORING_REF_IN_RUNTIME", "effects", f"Effect '{eid}' atlas_manifest_path leaks authoring path: {am_rel}")
                    continue
                try:
                    fr_list, am = _load_atlas_frames_from_runtime(rdir, am_rel)
                    eff_key = str(comp.get("key_color") or am.get("key_color") or key_color)
                    for fi, fr in enumerate(fr_list):
                        kr = float(compute_opaque_key_ratio(fr, eff_key)["opaque_key_ratio"])
                        opaque_key_max = max(opaque_key_max, kr)
                        if kr > max_opaque_key_ratio:
                            _add("OPAQUE_KEY_FLOOD", "effects", f"Effect '{eid}' frame {fi} opaque_key_ratio={kr:.4f}")
                            break
                    effects_frames[eid] = (fr_list, comp)
                except FactoryError as exc:
                    _add(exc.code, "effects", f"Effect '{eid}': {exc.message}")

        # 6. Load asset_graph.json skill nodes & uses_vfx edges for cross-check
        graph_uses_vfx: dict[str, set[str]] = {}
        graph_skill_ids: set[str] = set()
        ag_path = rdir / "asset_graph.json"
        if ag_path.is_file():
            try:
                ag = _load_runtime_json_file(ag_path, "asset_graph.json")
                for node in ag.get("nodes") or []:
                    nid = str(node.get("id") or "")
                    if node.get("kind") == "skill" or nid.startswith("skill:"):
                        sid_n = nid.split(":", 1)[1] if ":" in nid else nid
                        if sid_n:
                            graph_skill_ids.add(sid_n)
                for edge in ag.get("edges") or []:
                    if edge.get("rel") == "uses_vfx":
                        frm = str(edge.get("from") or "")
                        to = str(edge.get("to") or "")
                        if frm.startswith("skill:") and to.startswith("effect:"):
                            graph_uses_vfx.setdefault(frm.split(":", 1)[1], set()).add(to.split(":", 1)[1])
            except FactoryError as exc:
                _add(exc.code, "integrity", exc.message)

        # 7. Boss phases integrity & STRICT ownership check (B02: NO silent Phase 1 fallback or implicit order=0!)
        phases_map: dict[str, dict[str, Any]] = {}
        phase_order: list[str] = []
        phases_checked = 0
        atlas_cache: dict[str, tuple[list[Image.Image], dict[str, Any]]] = {}
        sk_mpath = rdir / "skills" / "skill_set.json"
        sset: dict[str, Any] = {}
        skills_map: dict[str, dict[str, Any]] = {}
        if sk_mpath.is_file():
            try:
                sset = _load_runtime_json_file(sk_mpath, "skills/skill_set.json")
                skills_map = dict(sset.get("skills") or {})
            except FactoryError as exc:
                _add(exc.code, "skills", exc.message)

        rm_body_transforms: dict[str, Any] | None = (
            rm["body_transforms"] if isinstance(rm.get("body_transforms"), dict) else None
        )
        rm_exec_timings: dict[str, Any] | None = (
            rm["executable_timings"] if isinstance(rm.get("executable_timings"), dict) else None
        )
        rm_phase_ownership: dict[str, Any] | None = (
            rm["phase_ownership"] if isinstance(rm.get("phase_ownership"), dict) else None
        )
        rt_facing = str(rm.get("facing") or "right")
        rt_pivot = list(rm.get("pivot") or []) if rm.get("pivot") else None
        ref_idle_frames = body_states["idle"][0] if "idle" in body_states else None
        expected_bt_keys: set[str] = set()

        ph_mpath = rdir / "phases" / "phase_manifest.json"
        if ph_mpath.is_file():
            try:
                pm = _load_runtime_json_file(ph_mpath, "phases/phase_manifest.json")
            except FactoryError as exc:
                _add(exc.code, "phases", exc.message)
                pm = {}
            phases_map = dict(pm.get("phases") or {})
            phase_order = [pid for pid in (pm.get("phase_order") or []) if pid in phases_map]
            for pid in sorted(phases_map.keys()):
                if pid not in phase_order:
                    phase_order.append(pid)
            if rm_phase_ownership is not None:
                missing_po = sorted(set(phases_map.keys()) - set(rm_phase_ownership.keys()))
                extra_po = sorted(set(rm_phase_ownership.keys()) - set(phases_map.keys()))
                for m_pid in missing_po:
                    _add("PHASE_OWNERSHIP_VIOLATION", "phases", f"runtime_manifest.phase_ownership missing phase '{m_pid}'")
                for e_pid in extra_po:
                    _add("PHASE_OWNERSHIP_VIOLATION", "phases", f"runtime_manifest.phase_ownership contains unknown phase '{e_pid}'")
            for pid in phase_order:
                prec = phases_map[pid]
                phases_checked += 1
                for ref_k in ("phase_appearance_ref", "transition_animation_ref", "normalized_appearance_path", "normalized_transition_path"):
                    rv = prec.get(ref_k)
                    if isinstance(rv, str) and rv and _AUTHORING_PATH_RE.search(rv):
                        _add("AUTHORING_REF_IN_RUNTIME", "phases", f"Phase '{pid}' {ref_k} leaks authoring path: {rv}")
                clips = prec.get("combat_clips") if isinstance(prec.get("combat_clips"), dict) else {}
                norm_app = prec.get("normalized_appearance_path")
                norm_tr = prec.get("normalized_transition_path")
                phase_am_map: dict[str, dict[str, Any]] = {}
                if isinstance(norm_app, str) and norm_app.strip():
                    try:
                        app_res = _load_atlas_frames_from_runtime(rdir, norm_app)
                        atlas_cache[norm_app] = app_res
                        phase_am_map[norm_app.strip()] = app_res[1]
                    except FactoryError as exc:
                        _add(exc.code, "phases", f"Phase '{pid}' appearance: {exc.message}")
                if isinstance(norm_tr, str) and norm_tr.strip():
                    try:
                        tr_res = _load_atlas_frames_from_runtime(rdir, norm_tr)
                        atlas_cache[norm_tr] = tr_res
                        phase_am_map[norm_tr.strip()] = tr_res[1]
                    except FactoryError as exc:
                        _add(exc.code, "phases", f"Phase '{pid}' transition: {exc.message}")
                for st_name, ce in sorted(clips.items()):
                    if isinstance(ce, dict) and isinstance(ce.get("atlas_manifest_path"), str) and ce["atlas_manifest_path"].strip():
                        am_s = ce["atlas_manifest_path"].strip()
                        try:
                            c_res = _load_atlas_frames_from_runtime(rdir, am_s)
                            atlas_cache[am_s] = c_res
                            phase_am_map[am_s] = c_res[1]
                        except FactoryError as exc:
                            _add(exc.code, "phases", f"Phase '{pid}' clip '{st_name}': {exc.message}")
                # Load skill override atlas manifests referenced for this phase so owner metadata is checked too
                for sid_k, srec_k in sorted(skills_map.items()):
                    c_refs_k = (srec_k or {}).get("clip_refs") or {}
                    pbc_k = c_refs_k.get("phase_body_clips") or c_refs_k.get("phase_clip_map") or (srec_k or {}).get("phase_clip_map")
                    if isinstance(pbc_k, dict) and isinstance(pbc_k.get(pid), str) and pbc_k[pid].strip().endswith(".json"):
                        ov_s = pbc_k[pid].strip()
                        if ov_s not in phase_am_map:
                            try:
                                ov_res = _load_atlas_frames_from_runtime(rdir, ov_s)
                                atlas_cache[ov_s] = ov_res
                                phase_am_map[ov_s] = ov_res[1]
                            except FactoryError:
                                pass

                # Run strict shared phase ownership resolver across ALL clips (incl. defeat!)
                own_chk = resolve_phase_ownership(
                    phases_map,
                    target_phase_id=pid,
                    phase_rec=prec,
                    atlas_manifests=phase_am_map,
                    skill_set=sset,
                    phase_order=list(pm.get("phase_order") or []) or None,
                    require_runtime_namespace=True,
                )
                for o_iss in own_chk["issues"]:
                    _add(o_iss["code"], o_iss["section"], o_iss["message"])
                if rm_phase_ownership is not None and pid in rm_phase_ownership:
                    po_ent = rm_phase_ownership[pid]
                    expected_po = {
                        "ok": bool(own_chk["ok"]),
                        "order": own_chk["order"],
                        "is_base_phase": bool(own_chk["is_base_phase"]),
                        "owner_phase_id": pid,
                    }
                    if not isinstance(po_ent, dict) or not contracts_semantically_equal(po_ent, expected_po):
                        _add(
                            "PHASE_OWNERSHIP_VIOLATION",
                            "phases",
                            f"runtime_manifest.phase_ownership['{pid}']={po_ent!r} conflicts with resolved {expected_po!r}",
                        )
                p_intent_valid = True
                p_intent = 1.0
                if prec.get("intentional_scale_factor") is not None:
                    try:
                        p_intent = _parse_intentional_scale(prec["intentional_scale_factor"])
                    except FactoryError as exc:
                        p_intent_valid = False
                        _add(exc.code, "phases", f"Phase '{pid}': {exc.message}")

                # Validate authoritative phase:<pid>:<state> body_transforms against physical oracle
                if p_intent_valid:
                    p_standing_scale: float | None = None
                    for st_key in ("idle", "attack", "cast", "ultimate", "hit", "defeat"):
                        ce = clips.get(st_key)
                        if not isinstance(ce, dict) or not ce.get("atlas_manifest_path"):
                            continue
                        am_s = str(ce["atlas_manifest_path"]).strip()
                        if am_s not in atlas_cache:
                            continue
                        scope_k = f"phase:{pid}:{st_key}"
                        expected_bt_keys.add(scope_k)
                        cfr, cam = atlas_cache[am_s]
                        try:
                            exp_p_bt = compute_body_transform(
                                frames=cfr,
                                source_pivot=cam.get("pivot"),
                                reference_frames=ref_idle_frames,
                                reference_cell=tuple(char_cell),
                                facing=rt_facing,
                                intentional_scale_factor=p_intent,
                                uniform_scale_override=p_standing_scale if st_key == "defeat" else None,
                                is_defeat=(st_key == "defeat"),
                            )
                        except FactoryError as exc:
                            _add(exc.code, "transform", f"Phase '{pid}' clip '{st_key}': {exc.message}")
                            continue
                        if st_key == "idle":
                            p_standing_scale = float(exp_p_bt["uniform_scale"]) / max(1e-6, p_intent)
                        decl_p_bt = rm_body_transforms.get(scope_k) if rm_body_transforms is not None else None
                        for bt_iss in validate_body_transform(
                            decl_p_bt,
                            expected=exp_p_bt,
                            scope_label=f"runtime_manifest.body_transforms['{scope_k}']",
                        ):
                            _add(bt_iss["code"], bt_iss["section"], bt_iss["message"])
                        if st_key == "idle" and "body_transform" in prec:
                            mir_p_bt = prec.get("body_transform")
                            if decl_p_bt is not None and not contracts_semantically_equal(mir_p_bt, decl_p_bt):
                                _add(
                                    "BODY_TRANSFORM_CONFLICT",
                                    "transform",
                                    f"Phase '{pid}' mirror body_transform conflicts with runtime_manifest.body_transforms['{scope_k}']",
                                )
                            elif decl_p_bt is None:
                                for bt_iss in validate_body_transform(
                                    mir_p_bt,
                                    expected=exp_p_bt,
                                    scope_label=f"phase_manifest.phases['{pid}'].body_transform",
                                ):
                                    _add(bt_iss["code"], bt_iss["section"], bt_iss["message"])

                is_base_order = bool(own_chk["is_base_phase"])
                is_base = is_base_order and not (norm_app or norm_tr or clips)
                if is_base:
                    missing = [st for st in PHASE_REQUIRED_COMBAT_CLIPS if st not in body_states]
                    if missing:
                        _add("PHASE_CLIPS_INCOMPLETE", "phases", f"Base phase '{pid}' missing body states: {missing}")
                else:
                    if not norm_app or (not is_base_order and not norm_tr):
                        _add("PHASE_CLIPS_INCOMPLETE", "phases", f"Phase '{pid}' missing normalized appearance/transition atlas")
                    for st in PHASE_REQUIRED_COMBAT_CLIPS:
                        ce = clips.get(st)
                        if isinstance(ce, dict) and ce.get("atlas_manifest_path"):
                            continue
                        elif st == "idle" and norm_app:
                            continue
                        else:
                            _add("PHASE_CLIPS_INCOMPLETE", "phases", f"Phase '{pid}' missing runtime combat clip '{st}'")
        elif rm_phase_ownership:
            for e_pid in sorted(rm_phase_ownership.keys()):
                _add("PHASE_OWNERSHIP_VIOLATION", "phases", f"runtime_manifest.phase_ownership contains orphan phase '{e_pid}' without phase_manifest.json")

        # 8. Full-timeline multi-layer skill + phase-variant verification (B01/B03/B04/B05)
        skills_expected = 0
        skills_rendered_ids: set[str] = set()
        phase_variants_expected = 0
        phase_variants_rendered = 0
        layers_expected = 0
        layers_rendered = 0
        timeline_samples_expected = 0
        timeline_samples_rendered = 0
        composites_checked = 0
        events_checked = 0
        body_variants_full = 0
        body_variants_total = 0
        vfx_instances_full = 0
        vfx_instances_total = 0
        body_missing_total = 0
        vfx_missing_total = 0
        missing_or_skipped: list[dict[str, Any]] = []
        per_skill_results: list[dict[str, Any]] = []
        rendered_gifs: list[dict[str, Any]] = []
        anchor_overlays: list[dict[str, Any]] = []
        scale_comparison_strips: list[dict[str, Any]] = []
        scale_strip_entries: list[tuple[str, Image.Image, dict[str, Any]]] = []
        if ref_idle_frames:
            expected_bt_keys.add("character:idle")
            try:
                expected_idle_bt = compute_body_transform(
                    frames=ref_idle_frames,
                    source_pivot=rt_pivot if (rt_pivot and len(rt_pivot) == 2) else None,
                    reference_frames=ref_idle_frames,
                    reference_cell=tuple(char_cell),
                    facing=rt_facing,
                )
                decl_idle_bt = rm_body_transforms.get("character:idle") if rm_body_transforms is not None else None
                idle_bt_issues = validate_body_transform(
                    decl_idle_bt,
                    expected=expected_idle_bt,
                    scope_label="runtime_manifest.body_transforms['character:idle']",
                )
                for bt_iss in idle_bt_issues:
                    _add(bt_iss["code"], bt_iss["section"], bt_iss["message"])
                if render_previews_dir is not None and render_anchor_overlays and not idle_bt_issues and isinstance(decl_idle_bt, dict):
                    scale_strip_entries.append(("core:idle", ref_idle_frames[0], decl_idle_bt))
            except FactoryError as exc:
                _add(exc.code, "transform", f"character:idle: {exc.message}")

        # D1: Expected skills = union(skill_order, skills keys [incl. optional], asset_graph skill nodes, phase active/common ids)
        phase_declared_skills: set[str] = set()
        for pid in phase_order:
            prec = phases_map[pid]
            for sid in [*(prec.get("active_skill_ids") or []), *(prec.get("common_skill_ids") or [])]:
                if sid:
                    phase_declared_skills.add(str(sid))

        skill_order_ids = [str(s) for s in (sset.get("skill_order") or []) if s]
        expected_skill_ids = sorted(
            set(skill_order_ids) | set(skills_map.keys()) | graph_skill_ids | phase_declared_skills
        )
        skills_expected = len(expected_skill_ids)

        # Record any expected skill absent from skills_map as missing_or_skipped (never fail-open 0/0!)
        for sid in expected_skill_ids:
            if sid not in skills_map:
                msg = f"Expected skill '{sid}' listed in skill_order/asset_graph/phases is missing from skills/skill_set.json"
                _add("SKILL_COVERAGE_INCOMPLETE", "skills", msg)
                missing_or_skipped.append({"skill_id": sid, "phase_id": None, "reason": "SKILL_COVERAGE_INCOMPLETE", "message": msg})
                per_skill_results.append(
                    {
                        "skill_id": sid,
                        "phase_id": None,
                        "ok": False,
                        "body_ref": None,
                        "body_source_kind": None,
                        "vfx_layers": [],
                        "timeline_samples_expected": 0,
                        "timeline_samples_rendered": 0,
                        "events_checked": 0,
                        "error_code": "SKILL_COVERAGE_INCOMPLETE",
                        "error": msg,
                    }
                )

        # D2: Determine exact (skill_id, phase_id_or_None) variants from BOTH phase manifests AND skill.phase_ids
        variants: list[tuple[str, str | None]] = []
        seen_variants: set[tuple[str, str | None]] = set()
        skills_in_any_phase: set[str] = set()
        for pid in phase_order:
            prec = phases_map[pid]
            p_skills = list(dict.fromkeys([*(prec.get("active_skill_ids") or []), *(prec.get("common_skill_ids") or [])]))
            for sid in p_skills:
                if sid in skills_map and (sid, pid) not in seen_variants:
                    seen_variants.add((sid, pid))
                    variants.append((sid, pid))
                    skills_in_any_phase.add(sid)
                    phase_variants_expected += 1
        for sid in sorted(skills_map.keys()):
            srec_p = skills_map[sid] or {}
            for pid in srec_p.get("phase_ids") or []:
                pid_s = str(pid)
                if not pid_s:
                    continue
                if pid_s not in phases_map:
                    msg = f"Skill '{sid}' declares phase_ids entry '{pid_s}' missing from phase_manifest.json"
                    _add("RUNTIME_REF_UNRESOLVED", "phases", msg)
                    missing_or_skipped.append({"skill_id": sid, "phase_id": pid_s, "reason": "RUNTIME_REF_UNRESOLVED", "message": msg})
                    skills_in_any_phase.add(sid)
                    phase_variants_expected += 1
                    continue
                if (sid, pid_s) not in seen_variants:
                    seen_variants.add((sid, pid_s))
                    variants.append((sid, pid_s))
                    skills_in_any_phase.add(sid)
                    phase_variants_expected += 1
        for sid in sorted(skills_map.keys()):
            if sid not in skills_in_any_phase and (sid, None) not in seen_variants:
                seen_variants.add((sid, None))
                variants.append((sid, None))

        expected_variant_keys: set[str] = {f"{s}@{p}" if p else s for s, p in variants}
        variants_by_skill: dict[str, list[str | None]] = {}
        for _s_v, _p_v in variants:
            variants_by_skill.setdefault(_s_v, []).append(_p_v)
        if rm_exec_timings is not None:
            for extra_vk in sorted(set(rm_exec_timings.keys()) - expected_variant_keys):
                err_code_ex = "PHASE_VARIANT_CONTRACT_CONFLICT" if "@" in extra_vk else "TIMING_CONTRACT_CONFLICT"
                _add(
                    err_code_ex,
                    "timing",
                    f"Orphan/unknown runtime_manifest.executable_timings key '{extra_vk}' not in expected variants {sorted(expected_variant_keys)}",
                )

        for sid, pid in variants:
            srec = skills_map[sid]
            prec = phases_map[pid] if pid is not None else None
            variant_label = f"{sid}@{pid}" if pid else sid
            clip_refs = srec.get("clip_refs") or {}

            # Authoring leak checks on skill refs
            for rk in ("animation_ref", "body_clip_ref", "body_clip_qa_path"):
                rv = clip_refs.get(rk)
                if isinstance(rv, str) and rv and _AUTHORING_PATH_RE.search(rv):
                    _add("AUTHORING_REF_IN_RUNTIME", "skills", f"Skill '{variant_label}' {rk} leaks authoring path: {rv}")
            if isinstance(clip_refs.get("phase_body_clips"), dict):
                for pk, pv in clip_refs["phase_body_clips"].items():
                    if isinstance(pv, str) and pv and _AUTHORING_PATH_RE.search(pv):
                        _add("AUTHORING_REF_IN_RUNTIME", "skills", f"Skill '{variant_label}' phase_body_clips[{pk}] leaks authoring path: {pv}")

            raw_layers = list(srec.get("vfx_layers") or [])
            declared_uses = set(srec.get("uses_vfx") or []) | set(graph_uses_vfx.get(sid) or set())
            layer_eids = {str(vl.get("effect_id") or "") for vl in raw_layers if vl.get("effect_id")}
            is_body_only = (
                bool(srec.get("body_only_skill", False))
                or bool(srec.get("vfx_not_applicable", False))
                or (srec.get("vfx_applicable", True) is False)
            )
            has_any_body_ref = bool(
                clip_refs.get("body_state")
                or clip_refs.get("body_clip_ref")
                or clip_refs.get("animation_ref")
                or clip_refs.get("phase_body_clips")
                or srec.get("phase_clip_map")
            )
            if not has_any_body_ref:
                _add(
                    "SKILL_BINDING_MISSING",
                    "skills",
                    f"Skill '{variant_label}' has null body_state, body_clip_ref, animation_ref, and phase_body_clips",
                )

            missing_edge_bindings = sorted(declared_uses - layer_eids)
            if missing_edge_bindings:
                _add(
                    "SKILL_BINDING_MISSING",
                    "skills",
                    f"Skill '{variant_label}' missing executable vfx_layers for uses_vfx={missing_edge_bindings}",
                )
            if not raw_layers and not is_body_only:
                _add(
                    "SKILL_BINDING_MISSING",
                    "skills",
                    f"Skill '{variant_label}' has zero executable vfx_layers (not marked body_only_skill/vfx_applicable=false)",
                )
            if raw_layers and is_body_only:
                _add(
                    "SKILL_BINDING_MISSING",
                    "skills",
                    f"Skill '{variant_label}' marked body_only_skill/vfx_applicable=false but declares {len(raw_layers)} vfx_layers",
                )
            # Validate declared anchor coordinate spaces up front
            for _anc_src_name, _anc_obj in (("anchors", srec.get("anchors")), ("anchor_definitions", srec.get("anchor_definitions"))):
                if isinstance(_anc_obj, dict):
                    _anc_cs = _anc_obj.get("coordinate_space")
                    if _anc_cs is not None and str(_anc_cs).strip().lower() not in SUPPORTED_COORDINATE_SPACES:
                        _add(
                            "ANCHOR_CONTRACT_CONFLICT",
                            "anchors",
                            f"Skill '{variant_label}' {_anc_src_name}.coordinate_space={_anc_cs!r} unsupported",
                        )

            layers_expected += 1 + len(raw_layers)

            # Resolve body clip (STRICT: zero Phase 1 fallback or implicit order=0!)
            try:
                b_frames, b_fps, b_loop, b_hold, b_ref, b_src_kind = _resolve_skill_phase_clip(
                    rdir,
                    sid=sid,
                    srec=srec,
                    phase_id=pid,
                    phase_rec=prec,
                    body_states=body_states,
                    atlas_cache=atlas_cache,
                    phases_map=phases_map,
                )
            except FactoryError as exc:
                _add(exc.code, "skills", f"Skill '{variant_label}': {exc.message}")
                missing_or_skipped.append({"skill_id": sid, "phase_id": pid, "reason": exc.code, "message": exc.message})
                per_skill_results.append(
                    {
                        "skill_id": sid,
                        "phase_id": pid,
                        "ok": False,
                        "body_ref": None,
                        "body_source_kind": None,
                        "vfx_layers": [],
                        "timeline_samples_expected": 0,
                        "timeline_samples_rendered": 0,
                        "events_checked": 0,
                        "error_code": exc.code,
                        "error": exc.message,
                    }
                )
                continue

            # Resolve ALL executable VFX layer INSTANCES independently (never collapse by effect_id!)
            resolved_vfx: list[dict[str, Any]] = []
            seen_vfx_instance_ids: set[str] = set()
            missing_vfx_layer = False
            for li, vl in enumerate(raw_layers):
                eid = str(vl.get("effect_id") or "")
                if not eid or eid not in effects_frames:
                    _add("DANGLING_VFX_REF", "skills", f"Skill '{variant_label}' references missing runtime VFX '{eid}'")
                    missing_vfx_layer = True
                    continue
                v_frames, comp = effects_frames[eid]
                raw_ord = vl.get("layer_order") if vl.get("layer_order") is not None else vl.get("layer", comp.get("layer", "front"))
                layer_order = "behind" if str(raw_ord).strip().lower() in BEHIND_LAYER_NAMES else "front"
                start_val = vl.get("start_offset_ms") if vl.get("start_offset_ms") is not None else vl.get("start_ms", 0.0)
                v_fps = vl.get("fps") if vl.get("fps") is not None else comp.get("fps", 12.0)
                v_loop = bool(vl.get("loop") if vl.get("loop") is not None else comp.get("loop", False))
                v_hold = bool(vl.get("hold", False))
                off = vl.get("offset") or [0.0, 0.0]
                inst_id = str(vl.get("instance_id") or f"vfx_inst_{li:02d}:{eid}")
                if inst_id in seen_vfx_instance_ids:
                    _add("TIMING_CONTRACT_CONFLICT", "skills", f"Skill '{variant_label}' has duplicate vfx_layer instance_id '{inst_id}'")
                seen_vfx_instance_ids.add(inst_id)
                if vl.get("coordinate_space") is not None and str(vl["coordinate_space"]).strip().lower() not in SUPPORTED_COORDINATE_SPACES:
                    _add(
                        "ANCHOR_CONTRACT_CONFLICT",
                        "anchors",
                        f"Skill '{variant_label}' layer '{inst_id}' coordinate_space={vl['coordinate_space']!r} unsupported",
                    )
                resolved_vfx.append(
                    {
                        "instance_index": li,
                        "instance_id": inst_id,
                        "effect_id": eid,
                        "frames": v_frames,
                        "frame_count": len(v_frames),
                        "fps": v_fps,
                        "loop": v_loop,
                        "hold": v_hold,
                        "start_ms": start_val,
                        "start_offset_ms": start_val,
                        "offset": [float(off[0]), float(off[1])],
                        "local_offset": list(vl["local_offset"]) if vl.get("local_offset") is not None else [float(off[0]), float(off[1])],
                        "world_offset": list(vl["world_offset"]) if vl.get("world_offset") is not None else [0.0, 0.0],
                        "anchor": vl.get("anchor"),
                        "anchor_point": vl.get("anchor_point"),
                        "coordinate_space": vl.get("coordinate_space"),
                        "vfx_scale": vl.get("vfx_scale", 1.0),
                        "vfx_pivot": vl.get("vfx_pivot"),
                        "layer_order": layer_order,
                        "key_color": str(comp.get("key_color") or key_color),
                    }
                )

            if missing_vfx_layer:
                missing_or_skipped.append(
                    {"skill_id": sid, "phase_id": pid, "reason": "DANGLING_VFX_REF", "message": "Missing VFX layer atlas"}
                )
                per_skill_results.append(
                    {
                        "skill_id": sid,
                        "phase_id": pid,
                        "ok": False,
                        "body_ref": b_ref,
                        "body_source_kind": b_src_kind,
                        "vfx_layers": [v["effect_id"] for v in resolved_vfx],
                        "timeline_samples_expected": 0,
                        "timeline_samples_rendered": 0,
                        "events_checked": 0,
                        "error_code": "DANGLING_VFX_REF",
                        "error": "One or more VFX layer atlases missing",
                    }
                )
                continue

            # B04 & HF1: Authoritative executable_timing is REQUIRED (NEVER fail-open, NEVER fabricate!)
            event_markers = list(srec.get("event_markers") or [])
            layer_timing_inputs = [
                {
                    "instance_index": v["instance_index"],
                    "instance_id": v["instance_id"],
                    "effect_id": v["effect_id"],
                    "frame_count": v["frame_count"],
                    "fps": v["fps"],
                    "loop": v["loop"],
                    "hold": v["hold"],
                    "start_offset_ms": v["start_offset_ms"],
                    "layer_order": v["layer_order"],
                    "anchor": v["anchor"],
                }
                for v in resolved_vfx
            ]
            timing_ok = True
            auth_exec_t = rm_exec_timings.get(variant_label) if rm_exec_timings is not None else None
            if auth_exec_t is None:
                timing_ok = False
                _add(
                    "RUNTIME_CONTRACT_MISSING",
                    "timing",
                    f"Skill '{variant_label}': missing authoritative runtime_manifest.executable_timings['{variant_label}']",
                )
            else:
                try:
                    t_issues = validate_executable_timing(
                        auth_exec_t,
                        actual_body_clip_ref=b_ref,
                        actual_body_frame_count=len(b_frames),
                        actual_body_fps=b_fps,
                        actual_body_loop=b_loop,
                        actual_body_hold=b_hold,
                        actual_layer_timings=layer_timing_inputs,
                        actual_event_markers=event_markers,
                    )
                except FactoryError as exc:
                    t_issues = [{"code": exc.code, "section": "timing", "message": exc.message}]
                for ti in t_issues:
                    timing_ok = False
                    _add(ti["code"], ti["section"], f"Skill '{variant_label}': {ti['message']}")

            # Secondary mirror consistency check (skill_set.json)
            if pid is None:
                if "executable_timing" in srec:
                    mir_et = srec.get("executable_timing")
                    if not isinstance(mir_et, dict) or not mir_et:
                        timing_ok = False
                        _add(
                            "TIMING_CONTRACT_CONFLICT",
                            "timing",
                            f"Skill '{variant_label}': secondary skill_set.executable_timing is empty/invalid",
                        )
                    else:
                        if isinstance(auth_exec_t, dict) and not contracts_semantically_equal(mir_et, auth_exec_t):
                            timing_ok = False
                            _add(
                                "TIMING_CONTRACT_CONFLICT",
                                "timing",
                                f"Skill '{variant_label}': secondary skill_set.executable_timing conflicts with runtime_manifest.executable_timings['{variant_label}']",
                            )
                        try:
                            mir_t_issues = validate_executable_timing(
                                mir_et,
                                actual_body_clip_ref=b_ref,
                                actual_body_frame_count=len(b_frames),
                                actual_body_fps=b_fps,
                                actual_body_loop=b_loop,
                                actual_body_hold=b_hold,
                                actual_layer_timings=layer_timing_inputs,
                                actual_event_markers=event_markers,
                            )
                        except FactoryError as exc:
                            mir_t_issues = [{"code": exc.code, "section": "timing", "message": exc.message}]
                        for ti in mir_t_issues:
                            timing_ok = False
                            _add(ti["code"], ti["section"], f"Skill '{variant_label}' (skill_set mirror): {ti['message']}")
            else:
                if "phase_executable_timings" in srec:
                    ph_et_map = srec.get("phase_executable_timings")
                    if not isinstance(ph_et_map, dict):
                        timing_ok = False
                        _add("PHASE_VARIANT_CONTRACT_CONFLICT", "timing", f"Skill '{variant_label}': phase_executable_timings must be an object")
                    else:
                        for unk_p in sorted(set(ph_et_map.keys()) - {p for p in variants_by_skill.get(sid, []) if p is not None}):
                            timing_ok = False
                            _add("PHASE_VARIANT_CONTRACT_CONFLICT", "timing", f"Skill '{sid}': phase_executable_timings has unknown phase '{unk_p}'")
                        if pid in ph_et_map:
                            mir_ph_et = ph_et_map[pid]
                            if not isinstance(mir_ph_et, dict) or (isinstance(auth_exec_t, dict) and not contracts_semantically_equal(mir_ph_et, auth_exec_t)):
                                timing_ok = False
                                _add(
                                    "PHASE_VARIANT_CONTRACT_CONFLICT",
                                    "timing",
                                    f"Skill '{variant_label}': skill_set.phase_executable_timings['{pid}'] conflicts with runtime_manifest.executable_timings['{variant_label}']",
                                )
                                _add(
                                    "TIMING_CONTRACT_CONFLICT",
                                    "timing",
                                    f"Skill '{variant_label}': phase_executable_timings['{pid}'] timing conflict",
                                )
                if "executable_timing" in srec:
                    unscoped_et = srec.get("executable_timing")
                    if len(variants_by_skill.get(sid, [])) > 1 or not (isinstance(auth_exec_t, dict) and contracts_semantically_equal(unscoped_et, auth_exec_t)):
                        timing_ok = False
                        _add(
                            "PHASE_VARIANT_CONTRACT_CONFLICT",
                            "timing",
                            f"Skill '{variant_label}': phase-scoped skill carries ambiguous/conflicting unscoped skill_set.executable_timing",
                        )

            # B03, B05 & HF1: Validate declared body_transform against independent oracle; NEVER silently replace!
            bt_scope_key = f"skill:{variant_label}"
            expected_bt_keys.add(bt_scope_key)
            design_intent_t = extract_design_intent_timing(srec)
            auth_bt = rm_body_transforms.get(bt_scope_key) if rm_body_transforms is not None else None
            bt_ok = True
            bt_structurally_unusable = False
            try:
                expected_bt = compute_body_transform(
                    frames=b_frames,
                    source_pivot=rt_pivot if (b_src_kind == "character_base_state" and rt_pivot and len(rt_pivot) == 2) else None,
                    reference_frames=ref_idle_frames,
                    reference_cell=tuple(char_cell),
                    facing=rt_facing,
                    intentional_scale_factor=_parse_intentional_scale((prec or {}).get("intentional_scale_factor")),
                    is_defeat=(clip_refs.get("body_state") == "defeat"),
                )
            except FactoryError as exc:
                _add(exc.code, "skills", f"Skill '{variant_label}': {exc.message}")
                missing_or_skipped.append({"skill_id": sid, "phase_id": pid, "reason": exc.code, "message": exc.message})
                per_skill_results.append(
                    {
                        "skill_id": sid,
                        "phase_id": pid,
                        "ok": False,
                        "body_ref": b_ref,
                        "body_source_kind": b_src_kind,
                        "vfx_layers": [v["effect_id"] for v in resolved_vfx],
                        "timeline_samples_expected": 0,
                        "timeline_samples_rendered": 0,
                        "events_checked": 0,
                        "error_code": exc.code,
                        "error": exc.message,
                    }
                )
                continue

            bt_issues = validate_body_transform(
                auth_bt,
                expected=expected_bt,
                scope_label=f"runtime_manifest.body_transforms['{bt_scope_key}']",
            )
            for bti in bt_issues:
                bt_ok = False
                _add(bti["code"], bti["section"], f"Skill '{variant_label}': {bti['message']}")
                if bti["code"] in ("BODY_TRANSFORM_MISSING", "INVALID_TRANSFORM_CONTRACT"):
                    bt_structurally_unusable = True

            # Secondary mirror check for body_transform
            if pid is None:
                if "body_transform" in srec:
                    mir_bt = srec.get("body_transform")
                    if isinstance(auth_bt, dict) and not contracts_semantically_equal(mir_bt, auth_bt):
                        bt_ok = False
                        _add(
                            "BODY_TRANSFORM_CONFLICT",
                            "transform",
                            f"Skill '{variant_label}': secondary skill_set.body_transform conflicts with runtime_manifest.body_transforms['{bt_scope_key}']",
                        )
                    elif auth_bt is None:
                        for bti in validate_body_transform(mir_bt, expected=expected_bt, scope_label=f"skill_set.skills['{sid}'].body_transform"):
                            bt_ok = False
                            _add(bti["code"], bti["section"], f"Skill '{variant_label}': {bti['message']}")
            else:
                if "phase_body_transforms" in srec:
                    ph_bt_map = srec.get("phase_body_transforms")
                    if not isinstance(ph_bt_map, dict):
                        bt_ok = False
                        _add("PHASE_VARIANT_CONTRACT_CONFLICT", "transform", f"Skill '{variant_label}': phase_body_transforms must be an object")
                    else:
                        for unk_p in sorted(set(ph_bt_map.keys()) - {p for p in variants_by_skill.get(sid, []) if p is not None}):
                            bt_ok = False
                            _add("PHASE_VARIANT_CONTRACT_CONFLICT", "transform", f"Skill '{sid}': phase_body_transforms has unknown phase '{unk_p}'")
                        if pid in ph_bt_map:
                            mir_ph_bt = ph_bt_map[pid]
                            if not isinstance(mir_ph_bt, dict) or (isinstance(auth_bt, dict) and not contracts_semantically_equal(mir_ph_bt, auth_bt)):
                                bt_ok = False
                                _add(
                                    "PHASE_VARIANT_CONTRACT_CONFLICT",
                                    "transform",
                                    f"Skill '{variant_label}': skill_set.phase_body_transforms['{pid}'] conflicts with runtime_manifest.body_transforms['{bt_scope_key}']",
                                )
                                _add(
                                    "BODY_TRANSFORM_CONFLICT",
                                    "transform",
                                    f"Skill '{variant_label}': phase_body_transforms['{pid}'] transform conflict",
                                )
                if "body_transform" in srec:
                    unscoped_bt = srec.get("body_transform")
                    if len(variants_by_skill.get(sid, [])) > 1 or not (isinstance(auth_bt, dict) and contracts_semantically_equal(unscoped_bt, auth_bt)):
                        bt_ok = False
                        _add(
                            "PHASE_VARIANT_CONTRACT_CONFLICT",
                            "transform",
                            f"Skill '{variant_label}': phase-scoped skill carries ambiguous/conflicting unscoped skill_set.body_transform",
                        )

            if bt_structurally_unusable or not isinstance(auth_bt, dict):
                err_c = bt_issues[0]["code"] if bt_issues else "BODY_TRANSFORM_MISSING"
                err_m = bt_issues[0]["message"] if bt_issues else f"Missing declared body_transform '{bt_scope_key}'"
                missing_or_skipped.append({"skill_id": sid, "phase_id": pid, "reason": err_c, "message": err_m})
                per_skill_results.append(
                    {
                        "skill_id": sid,
                        "phase_id": pid,
                        "ok": False,
                        "body_ref": b_ref,
                        "body_source_kind": b_src_kind,
                        "vfx_layers": [v["effect_id"] for v in resolved_vfx],
                        "timeline_samples_expected": 0,
                        "timeline_samples_rendered": 0,
                        "events_checked": 0,
                        "error_code": err_c,
                        "error": err_m,
                    }
                )
                continue

            # CONSUME declared contract ONLY (never substitute expected_bt or fabricated exec_timing!)
            body_bt = auth_bt
            exec_timing = auth_exec_t
            try:
                viewport = precompute_stable_logical_viewport(
                    body_transform=body_bt,
                    body_frames=b_frames,
                    resolved_vfx_layers=resolved_vfx,
                    skill_anchors=srec.get("anchor_definitions") or srec.get("anchors"),
                    facing=rt_facing,
                )
                sched = build_exact_timeline_schedule(
                    body_frame_count=len(b_frames),
                    body_fps=b_fps,
                    body_loop=b_loop,
                    body_hold=b_hold,
                    vfx_layers=resolved_vfx,
                    event_markers=event_markers,
                )
            except FactoryError as exc:
                _add(exc.code, "skills", f"Skill '{variant_label}': {exc.message}")
                missing_or_skipped.append({"skill_id": sid, "phase_id": pid, "reason": exc.code, "message": exc.message})
                per_skill_results.append(
                    {
                        "skill_id": sid,
                        "phase_id": pid,
                        "ok": False,
                        "body_ref": b_ref,
                        "body_source_kind": b_src_kind,
                        "vfx_layers": [v["effect_id"] for v in resolved_vfx],
                        "timeline_samples_expected": 0,
                        "timeline_samples_rendered": 0,
                        "events_checked": 0,
                        "error_code": exc.code,
                        "error": exc.message,
                    }
                )
                continue

            timestamps_q: list[Fraction] = sched["timestamps_q"]
            eff_dur_q: Fraction = sched["composite_duration_ms_q"]
            eff_dur_ms = round(float(eff_dur_q), 6)
            timeline_samples_expected += len(timestamps_q)

            ev_chk = _verify_timeline_events_at_speeds(
                event_markers,
                duration_ms=eff_dur_q,
                fps=b_fps,
                frame_count=len(b_frames),
            )
            events_checked += int(ev_chk["events_checked"])
            for err_obj in ev_chk["errors"]:
                _add(err_obj["code"], "skills", f"Skill '{variant_label}': {err_obj['message']}")

            body_seq: list[Image.Image] = []
            effect_seq: list[Image.Image] = []
            comp_seq: list[Image.Image] = []
            body_visited_seq: list[int] = []
            vfx_visited_by_idx: dict[int, list[int]] = {int(v["instance_index"]): [] for v in resolved_vfx}
            variant_samples_rendered = 0
            variant_ok = bool(ev_chk["ok"] and timing_ok and bt_ok)
            max_variant_key = 0.0
            clipped_total = 0
            root_xy_set: set[tuple[int, int]] = set()
            rep_sample_idx = 0
            rep_active_count = -1

            for s_i, t_ms_q in enumerate(timestamps_q):
                comp_res = _composite_multi_layer_frame(
                    body_frames=b_frames,
                    body_fps=b_fps,
                    body_loop=b_loop,
                    body_hold=b_hold,
                    resolved_vfx_layers=resolved_vfx,
                    time_ms=t_ms_q,
                    canvas_size=(char_cell[0], char_cell[1]),
                    body_transform=body_bt,
                    viewport=viewport,
                    skill_anchors=srec.get("anchor_definitions") or srec.get("anchors"),
                    facing=rt_facing,
                )
                body_visited_seq.append(int(comp_res["body_frame_index"]))
                for ai in comp_res["active_vfx_instances"]:
                    vfx_visited_by_idx[int(ai["instance_index"])].append(int(ai["vfx_frame_index"]))
                root_xy_set.add((int(comp_res["body_root_xy"][0]), int(comp_res["body_root_xy"][1])))
                if len(comp_res["active_vfx_instances"]) > rep_active_count:
                    rep_active_count = len(comp_res["active_vfx_instances"])
                    rep_sample_idx = s_i

                variant_samples_rendered += 1
                timeline_samples_rendered += 1
                composites_checked += 1
                clipped_total += int(comp_res["clipped_vfx_pixels"])
                if comp_res["clipped_vfx_pixels"] > 0:
                    variant_ok = False
                    _add("VFX_CLIPPED", "skills", f"Skill '{variant_label}' t={float(t_ms_q):.3f}ms clipped {comp_res['clipped_vfx_pixels']}px")
                sample_key = resolved_vfx[0]["key_color"] if resolved_vfx else key_color
                kr = float(compute_opaque_key_ratio(comp_res["composite_image"], sample_key)["opaque_key_ratio"])
                opaque_key_max = max(opaque_key_max, kr)
                max_variant_key = max(max_variant_key, kr)
                if kr > max_opaque_key_ratio:
                    variant_ok = False
                    _add("OPAQUE_KEY_FLOOD", "skills", f"Skill '{variant_label}' t={float(t_ms_q):.3f}ms opaque_key_ratio={kr:.4f}")
                if render_previews_dir is not None:
                    body_seq.append(comp_res["body_image"])
                    effect_seq.append(comp_res["effect_image"])
                    comp_seq.append(comp_res["composite_image"])

            # B01: Independent source-frame index coverage gate (body + every VFX instance!)
            cov_res = evaluate_source_frame_coverage(
                body_frame_count=len(b_frames),
                body_expected_indices=sched["body_expected_indices"],
                body_visited_sequence=body_visited_seq,
                vfx_instances=[
                    {
                        **vm,
                        "visited_sequence": vfx_visited_by_idx.get(int(vm["instance_index"]), []),
                    }
                    for vm in sched["vfx_instances"]
                ],
            )
            body_variants_total += 1
            if cov_res["body"]["ok"]:
                body_variants_full += 1
            else:
                body_missing_total += len(cov_res["body"]["missing"])
            for vc in cov_res["vfx_instances"]:
                vfx_instances_total += 1
                if vc["ok"]:
                    vfx_instances_full += 1
                else:
                    vfx_missing_total += len(vc["missing"])
            if not cov_res["ok"]:
                variant_ok = False
                for b_cov in cov_res["blockers"]:
                    _add(b_cov["code"], b_cov["section"], f"Skill '{variant_label}': {b_cov['message']}")

            layers_rendered += 1 + len(resolved_vfx)
            skills_rendered_ids.add(sid)
            if pid is not None:
                phase_variants_rendered += 1

            # Optional GIF + anchor overlay + scale comparison rendering from isolated runtime package
            variant_gifs: list[str] = []
            if render_previews_dir is not None:
                durs = _durations_from_timestamps_exact(timestamps_q)
                prefix = f"{cid}__{pid}__{sid}" if pid else f"{cid}__{sid}"
                loop_flag = 0 if b_loop else 1
                for kind_name, seq_imgs in (
                    ("body", body_seq),
                    ("effect", effect_seq if resolved_vfx else None),
                    ("composite", comp_seq),
                ):
                    if seq_imgs is None:
                        continue
                    fname = f"{prefix}__{kind_name}.gif"
                    gpath = render_previews_dir / fname
                    _save_rgba_gif(seq_imgs, durs, gpath, loop=loop_flag)
                    enc_count = _count_encoded_gif_frames(gpath)
                    variant_gifs.append(fname)
                    rendered_gifs.append(
                        {
                            "path": fname,
                            "kind": kind_name,
                            "skill_id": sid,
                            "phase_id": pid,
                            "frame_count": enc_count,
                            "encoded_gif_frame_count": enc_count,
                            "logical_sample_count": len(seq_imgs),
                            "duration_ms": int(sum(durs)),
                            "bytes": gpath.stat().st_size,
                            "sha256": sha256_file(gpath),
                        }
                    )
                if render_anchor_overlays and comp_seq:
                    ov_name = f"{prefix}__anchor_overlay.png"
                    ov_path = render_anchor_overlay_png(
                        comp_seq[rep_sample_idx],
                        body_transform=body_bt,
                        viewport=viewport,
                        out_path=render_previews_dir / ov_name,
                        label=f"{variant_label} s={body_bt['uniform_scale']:.3f}x foot={viewport['body_root_xy'][1]}",
                    )
                    anchor_overlays.append(
                        {
                            "path": ov_name,
                            "skill_id": sid,
                            "phase_id": pid,
                            "sample_index": rep_sample_idx,
                            "bytes": ov_path.stat().st_size,
                            "sha256": sha256_file(ov_path),
                        }
                    )
                    scale_strip_entries.append((variant_label, b_frames[0], body_bt))

            per_skill_results.append(
                {
                    "skill_id": sid,
                    "phase_id": pid,
                    "ok": variant_ok,
                    "body_ref": b_ref,
                    "body_source_kind": b_src_kind,
                    "body_frame_count": len(b_frames),
                    "vfx_layers": [v["effect_id"] for v in resolved_vfx],
                    "body_only_skill": is_body_only,
                    "timeline_samples_expected": len(timestamps_q),
                    "timeline_samples_rendered": variant_samples_rendered,
                    "duration_ms": eff_dur_ms,
                    "events_checked": int(ev_chk["events_checked"]),
                    "events_speeds": ev_chk["speeds"],
                    "events_dt_stress": ev_chk["dt_stress"],
                    "event_markers": ev_chk["markers"],
                    "clipped_vfx_pixels": clipped_total,
                    "opaque_key_ratio_max": round(max_variant_key, 6),
                    "source_frame_coverage": {"body": cov_res["body"], "vfx_instances": cov_res["vfx_instances"]},
                    "body_transform": body_bt,
                    "viewport": {
                        "canvas_size": viewport["canvas_size"],
                        "body_root_xy": viewport["body_root_xy"],
                        "stable_across_timeline": len(root_xy_set) <= 1,
                    },
                    "executable_timing": exec_timing,
                    "design_intent_timing": design_intent_t,
                    "resolved_anchors": viewport["resolved_anchors"],
                    "gifs": variant_gifs,
                }
            )

        # Exact membership check for runtime_manifest.body_transforms (reject orphan/unknown keys)
        if rm_body_transforms is not None:
            for extra_bt_k in sorted(set(rm_body_transforms.keys()) - expected_bt_keys):
                _add(
                    "BODY_TRANSFORM_CONFLICT",
                    "transform",
                    f"Orphan/unknown runtime_manifest.body_transforms key '{extra_bt_k}' not in expected keys",
                )

        # Render Boss phase transition sequence GIF & defeat hold GIFs when requested
        if render_previews_dir is not None and len(phase_order) >= 2:
            seq_frames: list[Image.Image] = []
            seq_durs: list[int] = []
            for idx_p, pid in enumerate(phase_order):
                prec = phases_map[pid]
                clips = prec.get("combat_clips") if isinstance(prec.get("combat_clips"), dict) else {}
                if idx_p > 0 and isinstance(prec.get("normalized_transition_path"), str):
                    tr_am = str(prec["normalized_transition_path"])
                    if tr_am in atlas_cache:
                        tr_fr, tr_meta = atlas_cache[tr_am]
                        tr_dt = max(20, int(round(1000.0 / float(tr_meta.get("fps") or 8.0))))
                        seq_frames.extend(tr_fr)
                        seq_durs.extend([tr_dt] * len(tr_fr))
                if isinstance(prec.get("normalized_appearance_path"), str) and str(prec["normalized_appearance_path"]) in atlas_cache:
                    ap_fr, ap_meta = atlas_cache[str(prec["normalized_appearance_path"])]
                    ap_dt = max(20, int(round(1000.0 / float(ap_meta.get("fps") or 8.0))))
                    seq_frames.extend(ap_fr)
                    seq_durs.extend([ap_dt] * len(ap_fr))
                elif "idle" in body_states:
                    id_fr, id_fps, _, _ = body_states["idle"]
                    id_dt = max(20, int(round(1000.0 / max(1e-6, id_fps))))
                    seq_frames.extend(id_fr)
                    seq_durs.extend([id_dt] * len(id_fr))
                if isinstance(clips.get("defeat"), dict) and clips["defeat"].get("atlas_manifest_path"):
                    d_am = str(clips["defeat"]["atlas_manifest_path"])
                    if d_am in atlas_cache:
                        d_fr, d_meta = atlas_cache[d_am]
                        d_dt = max(20, int(round(1000.0 / float(d_meta.get("fps") or 12.0))))
                        # Hold final frame
                        d_frames = [*d_fr, d_fr[-1]]
                        d_durs = [*([d_dt] * len(d_fr)), 400]
                        df_name = f"{cid}__{pid}__defeat.gif"
                        df_path = render_previews_dir / df_name
                        _save_rgba_gif(d_frames, d_durs, df_path, loop=1)
                        d_enc = _count_encoded_gif_frames(df_path)
                        rendered_gifs.append(
                            {
                                "path": df_name,
                                "kind": "phase_defeat_hold",
                                "skill_id": None,
                                "phase_id": pid,
                                "frame_count": d_enc,
                                "encoded_gif_frame_count": d_enc,
                                "logical_sample_count": len(d_frames),
                                "duration_ms": int(sum(d_durs)),
                                "bytes": df_path.stat().st_size,
                                "sha256": sha256_file(df_path),
                            }
                        )
            if seq_frames:
                ps_name = f"{cid}__phase_sequence.gif"
                ps_path = render_previews_dir / ps_name
                _save_rgba_gif(seq_frames, seq_durs, ps_path, loop=0)
                ps_enc = _count_encoded_gif_frames(ps_path)
                rendered_gifs.append(
                    {
                        "path": ps_name,
                        "kind": "phase_sequence",
                        "skill_id": None,
                        "phase_id": "->".join(phase_order),
                        "frame_count": ps_enc,
                        "encoded_gif_frame_count": ps_enc,
                        "logical_sample_count": len(seq_frames),
                        "duration_ms": int(sum(seq_durs)),
                        "bytes": ps_path.stat().st_size,
                        "sha256": sha256_file(ps_path),
                    }
                )

        if render_previews_dir is not None and render_anchor_overlays and len(scale_strip_entries) >= 1:
            ss_name = f"{cid}__logical_scale_strip.png"
            ss_path = render_logical_scale_strip_png(scale_strip_entries, render_previews_dir / ss_name)
            scale_comparison_strips.append(
                {
                    "path": ss_name,
                    "entries": [e[0] for e in scale_strip_entries],
                    "bytes": ss_path.stat().st_size,
                    "sha256": sha256_file(ss_path),
                }
            )

        # Fail-closed coverage ledger gates (NEVER allow 12 skills / 0 composites!)
        skills_rendered = len(skills_rendered_ids)
        if skills_expected > 0 and composites_checked == 0:
            _add(
                "SKILL_PLAYBACK_EMPTY",
                "playback",
                f"Expected {skills_expected} skill(s) but rendered 0 composites",
            )
        if (
            skills_rendered < skills_expected
            or phase_variants_rendered < phase_variants_expected
            or layers_rendered < layers_expected
            or timeline_samples_rendered < timeline_samples_expected
            or bool(missing_or_skipped)
        ):
            _add(
                "SKILL_COVERAGE_INCOMPLETE",
                "playback",
                (
                    f"Incomplete coverage: skills={skills_rendered}/{skills_expected} "
                    f"phase_variants={phase_variants_rendered}/{phase_variants_expected} "
                    f"layers={layers_rendered}/{layers_expected} "
                    f"samples={timeline_samples_rendered}/{timeline_samples_expected} "
                    f"skipped={len(missing_or_skipped)}"
                ),
            )

        unique = sorted({(b["code"], b["section"], b["message"]) for b in blockers})
        blocker_list = [{"code": c, "section": s, "message": m} for c, s, m in unique]
        blocker_codes = sorted({c for c, _, _ in unique})
        ok = len(blocker_list) == 0
        eff_prod_ok = bool(
            ok
            and rm.get("mode") == "production"
            and rm.get("production_ok") is True
            and rm.get("badge") == "PRODUCTION_VERIFIED"
        )
        eff_badge = rm.get("badge") if ok else "BLOCKED"

        result: dict[str, Any] = {
            "ok": ok,
            "production_ok": eff_prod_ok,
            "package_kind": str(rm.get("package_kind") or "minimal_runtime"),
            "schema_version": rm.get("schema_version"),
            "playback_contract_version": rm.get("playback_contract_version"),
            "timebase_unit": rm.get("timebase_unit"),
            "character_id": cid,
            "mode": rm.get("mode"),
            "badge": eff_badge,
            "raw_jpeg_count": len(raw_jpeg_files),
            "raw_jpeg_files": raw_jpeg_files,
            "opaque_key_ratio_max": round(opaque_key_max, 6),
            "skills_checked": skills_expected,
            "skills_expected": skills_expected,
            "skills_rendered": skills_rendered,
            "phase_variants_expected": phase_variants_expected,
            "phase_variants_rendered": phase_variants_rendered,
            "layers_expected": layers_expected,
            "layers_rendered": layers_rendered,
            "timeline_samples_expected": timeline_samples_expected,
            "timeline_samples_rendered": timeline_samples_rendered,
            "logical_samples_total": timeline_samples_rendered,
            "source_frame_coverage": {
                "ok": (
                    (skills_expected == 0 or body_variants_total > 0)
                    and body_variants_full == body_variants_total
                    and vfx_instances_full == vfx_instances_total
                    and body_missing_total == 0
                    and vfx_missing_total == 0
                    and not missing_or_skipped
                ),
                "body_variants_full": body_variants_full,
                "body_variants_total": body_variants_total,
                "vfx_instances_full": vfx_instances_full,
                "vfx_instances_total": vfx_instances_total,
                "body_missing_total": body_missing_total,
                "vfx_missing_total": vfx_missing_total,
            },
            "effects_checked": effects_checked,
            "phases_checked": phases_checked,
            "composites_checked": composites_checked,
            "events_checked": events_checked,
            "missing_or_skipped": missing_or_skipped,
            "per_skill_results": per_skill_results,
            "blocker_codes": blocker_codes,
            "blockers": blocker_list,
            "checks": {
                "checksums_ok": checksums_ok,
                "hashes_ok": hash_ok,
                "zero_raw_jpeg": len(raw_jpeg_files) == 0,
                "zero_opaque_key_flood": opaque_key_max <= max_opaque_key_ratio,
                "managed_marker_present": (rdir / MANAGED_EXPORT_MARKER_FILE).is_file(),
                "full_skill_coverage": (
                    skills_rendered == skills_expected
                    and phase_variants_rendered == phase_variants_expected
                    and layers_rendered == layers_expected
                    and timeline_samples_rendered == timeline_samples_expected
                    and body_variants_full == body_variants_total
                    and vfx_instances_full == vfx_instances_total
                    and not missing_or_skipped
                ),
            },
        }
        if render_previews_dir is not None:
            result["rendered_gifs"] = rendered_gifs
            result["encoded_gif_frames_total"] = sum(int(g.get("encoded_gif_frame_count", 0)) for g in rendered_gifs)
            result["anchor_overlays"] = anchor_overlays
            result["scale_comparison_strips"] = scale_comparison_strips
        return result

    if src.is_file() and src.suffix.lower() == ".zip":
        with tempfile.TemporaryDirectory(prefix="cp_verify_rt_") as td:
            extract_dir = Path(td) / "rt"
            extract_dir.mkdir(parents=True, exist_ok=True)
            _safe_extract_runtime_zip(src, extract_dir)
            if not (extract_dir / "runtime_manifest.json").is_file():
                subs = [p for p in extract_dir.iterdir() if p.is_dir()]
                if len(subs) == 1 and (subs[0] / "runtime_manifest.json").is_file():
                    extract_dir = subs[0]
            return _run_on_dir(extract_dir)
    if src.is_dir():
        return _run_on_dir(src)
    raise FactoryError("INVALID_RUNTIME_PACKAGE", f"Expected runtime directory or .zip file: {src.name}")


def verify_runtime_only_playback(
    runtime_zip_or_dir: Path | str,
    *,
    max_opaque_key_ratio: float = MAX_OPAQUE_KEY_RATIO,
) -> dict[str, Any]:
    """Offline isolated full-timeline multi-layer playback verifier operating ONLY on the runtime package.

    Zero access to any authoring project directory. Never allows ``skills_expected > 0`` with
    ``composites_checked == 0`` to pass.
    """
    return _evaluate_runtime_package(
        runtime_zip_or_dir,
        max_opaque_key_ratio=max_opaque_key_ratio,
        render_previews_dir=None,
    )


def render_runtime_skill_previews(
    runtime_zip_or_dir: Path | str,
    output_dir: Path | str,
    *,
    max_opaque_key_ratio: float = MAX_OPAQUE_KEY_RATIO,
    render_anchor_overlays: bool = False,
) -> dict[str, Any]:
    """Extract ONLY the runtime package and render full-timeline GIFs + exact SHA-256 ledger.

    Produces per-(skill, phase) body-only, effect-only, and multi-layer composite GIFs, plus Boss
    ``phase_1 -> transition -> phase_2`` sequence and ``defeat`` hold GIFs when phases exist.
    When ``render_anchor_overlays=True``, also emits anchor/landmark overlay PNGs and a logical
    scale comparison strip aligned on one shared foot baseline.
    """
    out_dir = Path(output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    res = _evaluate_runtime_package(
        runtime_zip_or_dir,
        max_opaque_key_ratio=max_opaque_key_ratio,
        render_previews_dir=out_dir,
        render_anchor_overlays=render_anchor_overlays,
    )
    gifs = sorted(res.pop("rendered_gifs", []), key=lambda g: g["path"])
    overlays = sorted(res.pop("anchor_overlays", []), key=lambda o: o["path"])
    strips = sorted(res.pop("scale_comparison_strips", []), key=lambda s: s["path"])
    enc_total = int(res.pop("encoded_gif_frames_total", sum(int(g.get("encoded_gif_frame_count", 0)) for g in gifs)))
    timing_note = "GIF previews are 255-color integer-ms artifacts; offline rational timebase verification is authoritative."
    ledger = {
        "schema_version": PLAYBACK_CONTRACT_SCHEMA_VERSION,
        "timebase_unit": TIMEBASE_UNIT,
        "character_id": res.get("character_id"),
        "ok": res["ok"],
        "production_ok": res["production_ok"],
        "blocker_codes": res["blocker_codes"],
        "preview_timing_note": timing_note,
        "logical_samples_total": res["logical_samples_total"],
        "encoded_gif_frames_total": enc_total,
        "coverage": {
            "timebase_unit": TIMEBASE_UNIT,
            "skills_expected": res["skills_expected"],
            "skills_rendered": res["skills_rendered"],
            "phase_variants_expected": res["phase_variants_expected"],
            "phase_variants_rendered": res["phase_variants_rendered"],
            "layers_expected": res["layers_expected"],
            "layers_rendered": res["layers_rendered"],
            "timeline_samples_expected": res["timeline_samples_expected"],
            "timeline_samples_rendered": res["timeline_samples_rendered"],
            "logical_samples_total": res["logical_samples_total"],
            "encoded_gif_frames_total": enc_total,
            "source_frame_coverage": res["source_frame_coverage"],
            "composites_checked": res["composites_checked"],
            "events_checked": res["events_checked"],
            "missing_or_skipped": res["missing_or_skipped"],
        },
        "per_skill_results": res["per_skill_results"],
        "gif_count": len(gifs),
        "gifs": gifs,
        "anchor_overlays": overlays,
        "scale_comparison_strips": strips,
    }
    ledger_path = out_dir / "preview_ledger.json"
    atomic_write_json(ledger_path, ledger, sort_keys=True)
    return {
        "ok": res["ok"],
        "production_ok": res["production_ok"],
        "character_id": res.get("character_id"),
        "timebase_unit": TIMEBASE_UNIT,
        "preview_timing_note": timing_note,
        "output_dir": str(out_dir),
        "ledger_path": "preview_ledger.json",
        "ledger_sha256": sha256_file(ledger_path),
        "gif_count": len(gifs),
        "gifs": gifs,
        "anchor_overlays": overlays,
        "scale_comparison_strips": strips,
        "logical_samples_total": res["logical_samples_total"],
        "encoded_gif_frames_total": enc_total,
        "coverage": ledger["coverage"],
        "per_skill_results": res["per_skill_results"],
        "blocker_codes": res["blocker_codes"],
        "blockers": res["blockers"],
    }
