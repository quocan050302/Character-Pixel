"""R9: Minimal runtime package exporter, strict full-timeline multi-layer playback verifier & runtime preview renderer."""

from __future__ import annotations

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
from PIL import Image, UnidentifiedImageError

from character_pixel.config import atomic_write_json, sha256_file
from character_pixel.factory.phases import PHASE_REQUIRED_COMBAT_CLIPS
from character_pixel.factory.security import (
    FactoryError,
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
_NON_PNG_RASTER_EXTS: frozenset[str] = frozenset({".jpg", ".jpeg", ".webp"})
_VERIFY_SPEEDS: tuple[float, ...] = (0.5, 1.0, 2.0)
_AUTHORING_PATH_RE = re.compile(
    r"(^|/)(raw|inputs|canonical|builds|reviews)(/|$)|"
    r"/rev_[0-9]{3,}/|"
    r"^[A-Za-z]:|"
    r"^/|"
    r"(^|/)\.\.(/|$)"
)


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
    dst_am_rel = f"{dst_prefix}/atlas_manifest.json"
    atomic_write_json(staging_dir / Path(*PurePosixPath(dst_am_rel).parts), clean_am, sort_keys=True)

    clean_qa = dict(qa)
    clean_qa["source_path"] = f"{dst_prefix}/atlas_manifest.json"
    clean_qa["atlas_pages"] = [p["path"] for p in rewritten_pages]
    dst_qa_rel = f"{dst_prefix}/normalization_qa.json"
    atomic_write_json(staging_dir / Path(*PurePosixPath(dst_qa_rel).parts), clean_qa, sort_keys=True)

    return dst_am_rel, dst_qa_rel, first_page_rel


def _is_phase1_or_base_ref(ref: str, *, target_phase_id: str | None = None) -> bool:
    low = ref.strip().lower()
    if low.startswith("character/manifest.json#"):
        return True
    if "/phase_1/" in low or low.startswith("phases/phase_1/"):
        return True
    if re.search(r"(^|/)skills/media/[^/]+/body(/|$)", low):
        return True
    if target_phase_id:
        tgt = target_phase_id.strip().lower()
        m_ph = re.search(r"(^|/)phases/([^/]+)/", low)
        if m_ph:
            ref_pid = m_ph.group(2)
            if ref_pid not in (tgt, "media"):
                return True
    return False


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
    if vl.get("anchor") is not None:
        out["anchor"] = str(vl["anchor"])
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
                if pid_key != "phase_1" and _is_phase1_or_base_ref(pref_s, target_phase_id=pid_key):
                    if export_mode == "production":
                        raise FactoryError(
                            "PHASE_FALLBACK_TO_PHASE1",
                            f"Skill '{sid}' phase_body_clips['{pid_key}'] falls back to phase_1/base: {pref_s}",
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

        clean_skills[sid] = {
            "skill_id": sid,
            "revision": rec.get("revision"),
            "display_name": rec.get("display_name"),
            "category": rec.get("category"),
            "aliases": list(rec.get("aliases") or []),
            "phase_ids": list(rec.get("phase_ids") or []),
            "prerequisite_skill_ids": list(rec.get("prerequisite_skill_ids") or []),
            "timing": dict(rec.get("timing") or {}),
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
                    )
                    phase_atlas_rewrites[c_am] = dst_c_am
                    clean_clips[st_name] = {
                        "atlas_path": first_c_png,
                        "atlas_manifest_path": dst_c_am,
                        "normalized_qa_path": dst_c_qa,
                        "fps": c_entry.get("fps", 12.0),
                        "loop": bool(c_entry.get("loop", st_name in ("idle", "run", "victory"))),
                        "hold": bool(c_entry.get("hold", st_name == "defeat")),
                    }
                elif export_mode == "production":
                    raise FactoryError("PHASE_CLIPS_INCOMPLETE", f"Phase '{pid}' combat clip '{st_name}' lacks normalized PNG atlas")

            prec_art_status = val["phase_art_status"].get(pid, prec.get("art_status"))
            clean_phases[pid] = {
                "phase_id": pid,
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
            "package_kind": "minimal_runtime",
            "character_id": cid,
            "mode": export_mode,
            "badge": badge,
            "preview_ok": True,
            "production_ok": production_ok,
            "raw_jpeg_count": raw_jpeg_count,
            "skill_body_atlas_count": skill_body_atlas_count,
            "blocker_codes": blocker_codes,
            "blockers": blockers,
            "tier": proj.get("tier"),
            "role": proj.get("role"),
            "profile": proj.get("profile"),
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
        am = json.loads(am_path.read_text(encoding="utf-8"))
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


def _composite_multi_layer_frame(
    *,
    body_frames: list[Image.Image],
    body_fps: float,
    body_loop: bool,
    body_hold: bool,
    resolved_vfx_layers: list[dict[str, Any]],
    time_ms: float,
    canvas_size: tuple[int, int],
) -> dict[str, Any]:
    """True multi-layer RGBA compositor: behind VFX layers -> body -> front VFX layers."""
    t_sec = float(time_ms) / 1000.0
    raw_b_idx = int(math.floor(t_sec * float(body_fps) + 1e-9))
    body_idx = min(raw_b_idx, len(body_frames) - 1) if (body_hold or not body_loop) else (raw_b_idx % len(body_frames))
    body_im = body_frames[body_idx].convert("RGBA")

    base_w, base_h = max(int(canvas_size[0]), body_im.width), max(int(canvas_size[1]), body_im.height)
    bx_base = (base_w - body_im.width) // 2
    by_base = (base_h - body_im.height) // 2

    min_x, min_y = min(0, bx_base), min(0, by_base)
    max_x, max_y = max(base_w, bx_base + body_im.width), max(base_h, by_base + body_im.height)

    behind_placements: list[tuple[Image.Image, int, int, str]] = []
    front_placements: list[tuple[Image.Image, int, int, str]] = []
    active_eids: list[str] = []

    for vl in resolved_vfx_layers:
        v_frames: list[Image.Image] = vl["frames"]
        if not v_frames:
            continue
        v_t_ms = float(time_ms) - float(vl["start_ms"])
        if v_t_ms < -1e-9:
            continue
        v_fps = float(vl["fps"])
        raw_v_idx = int(math.floor((max(0.0, v_t_ms) / 1000.0) * v_fps + 1e-9))
        if vl["loop"]:
            v_idx = raw_v_idx % len(v_frames)
        elif raw_v_idx < len(v_frames):
            v_idx = raw_v_idx
        else:
            continue
        v_im = v_frames[v_idx].convert("RGBA")
        ox, oy = int(round(vl["offset"][0])), int(round(vl["offset"][1]))
        vx_base = (base_w - v_im.width) // 2 + ox
        vy_base = (base_h - v_im.height) // 2 + oy
        v_arr = np.array(v_im, dtype=np.uint8)
        v_fg = v_arr[:, :, 3] > 0
        if np.any(v_fg):
            vys, vxs = np.where(v_fg)
            min_x = min(min_x, vx_base + int(vxs.min()))
            min_y = min(min_y, vy_base + int(vys.min()))
            max_x = max(max_x, vx_base + int(vxs.max()) + 1)
            max_y = max(max_y, vy_base + int(vys.max()) + 1)
        active_eids.append(str(vl["effect_id"]))
        if vl["layer_order"] == "behind":
            behind_placements.append((v_im, vx_base, vy_base, str(vl["effect_id"])))
        else:
            front_placements.append((v_im, vx_base, vy_base, str(vl["effect_id"])))

    cw = max(1, max_x - min_x)
    ch = max(1, max_y - min_y)
    shift_x, shift_y = -min_x, -min_y

    body_layer = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    body_layer.paste(body_im, (bx_base + shift_x, by_base + shift_y))
    body_visible_pixels = int((np.array(body_layer, dtype=np.uint8)[:, :, 3] > 0).sum())

    effect_only = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    composite = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    clipped_vfx_pixels = 0

    def _paste_and_composite(placements: list[tuple[Image.Image, int, int, str]]) -> None:
        nonlocal effect_only, composite, clipped_vfx_pixels
        for v_im, vx_b, vy_b, _eid in placements:
            vx, vy = vx_b + shift_x, vy_b + shift_y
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
        "canvas_size": [cw, ch],
        "body_visible_pixels": body_visible_pixels,
        "clipped_vfx_pixels": clipped_vfx_pixels,
        "body_image": body_layer,
        "effect_image": effect_only,
        "composite_image": composite,
    }


def _verify_timeline_events_at_speeds(
    event_markers: list[dict[str, Any]],
    *,
    duration_ms: float,
    speeds: tuple[float, ...] = _VERIFY_SPEEDS,
) -> dict[str, Any]:
    """Verify event crossings at 0.5x/1x/2x (visual cues only; no duplicate one-shot triggers; replay reset)."""
    valid_markers: list[tuple[str, int, float]] = []
    errors: list[str] = []
    clip_ms = max(0.0, float(duration_ms))
    for ev in event_markers:
        if not isinstance(ev, dict):
            errors.append("Non-object event marker")
            continue
        name = str(ev.get("name") or "").strip()
        frame = int(ev.get("frame", 0))
        t_ms = float(ev.get("time_ms", 0.0))
        if not name or not math.isfinite(t_ms) or t_ms < 0.0 or t_ms > clip_ms + 1e-6:
            errors.append(f"Invalid event marker '{name}' time_ms={t_ms} (duration={clip_ms:.2f})")
            continue
        valid_markers.append((name, frame, t_ms))

    expected = sorted((n, f) for n, f, _ in valid_markers)
    tick_ms = 1000.0 / 60.0
    events_checked = 0
    speed_report: dict[str, Any] = {}

    for spd in speeds:
        step = tick_ms * float(spd)
        # Pass 1: one-shot crossing + overshoot hold check (must NOT re-trigger after clip_ms)
        def _simulate_once() -> list[tuple[str, int]]:
            crossed: list[tuple[str, int]] = []
            t_prev = -1e-6
            t_curr = 0.0
            max_t = clip_ms + 200.0
            while t_prev < max_t + 1e-6:
                t_eff = min(t_curr, clip_ms)
                for n, f, tm in valid_markers:
                    if (t_prev + 1e-9) < tm <= (t_eff + 1e-9):
                        crossed.append((n, f))
                if t_curr >= max_t:
                    break
                t_prev = t_curr
                t_curr = min(max_t + 1e-6, t_curr + step)
            return crossed

        pass1 = _simulate_once()
        # Pass 2: replay reset
        pass2 = _simulate_once()
        ok_spd = (sorted(pass1) == expected and len(pass1) == len(valid_markers)) and (
            sorted(pass2) == expected and len(pass2) == len(valid_markers)
        )
        speed_report[f"{spd:g}x"] = {
            "ok": ok_spd,
            "pass1_count": len(pass1),
            "pass2_count": len(pass2),
            "expected_count": len(valid_markers),
        }
        events_checked += len(valid_markers)
        if not ok_spd:
            errors.append(
                f"Event crossing mismatch at {spd:g}x: pass1={len(pass1)} pass2={len(pass2)} expected={len(valid_markers)}"
            )

    return {"ok": not errors, "events_checked": events_checked, "speeds": speed_report, "errors": errors}


def _build_full_timeline_timestamps(
    *,
    body_frame_count: int,
    body_fps: float,
    body_hold: bool,
    body_loop: bool,
    resolved_vfx_layers: list[dict[str, Any]],
    event_markers: list[dict[str, Any]],
    declared_duration_ms: float | None = None,
) -> tuple[list[float], float]:
    """Build sorted unique timestamps covering ALL body/VFX frame boundaries, events, and hold end."""
    step_ms = 1000.0 / max(1e-6, float(body_fps))
    body_dur_ms = body_frame_count * step_ms
    dur_ms = max(body_dur_ms, float(declared_duration_ms)) if (declared_duration_ms and declared_duration_ms > 0) else body_dur_ms
    for vl in resolved_vfx_layers:
        if not vl["loop"] and vl["frames"]:
            v_end = float(vl["start_ms"]) + len(vl["frames"]) * (1000.0 / max(1e-6, float(vl["fps"])))
            dur_ms = max(dur_ms, v_end)

    ts_set: set[float] = {0.0}
    for k in range(body_frame_count):
        ts_set.add(round(k * step_ms, 3))
    for ev in event_markers:
        if isinstance(ev, dict) and isinstance(ev.get("time_ms"), (int, float)) and math.isfinite(float(ev["time_ms"])):
            t_ev = float(ev["time_ms"])
            if 0.0 <= t_ev <= dur_ms + 1e-6:
                ts_set.add(round(t_ev, 3))
    for vl in resolved_vfx_layers:
        v_step = 1000.0 / max(1e-6, float(vl["fps"]))
        v_start = float(vl["start_ms"])
        if 0.0 <= v_start <= dur_ms:
            ts_set.add(round(v_start, 3))
        for k in range(len(vl["frames"])):
            vt = v_start + k * v_step
            if 0.0 <= vt <= dur_ms + 1e-6:
                ts_set.add(round(vt, 3))
    if body_hold or not body_loop:
        ts_set.add(round(max(0.0, dur_ms - 1.0), 3))
        ts_set.add(round(dur_ms + 150.0, 3))
    return sorted(ts_set), round(dur_ms, 3)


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


def _durations_from_timestamps(timestamps_ms: list[float], fallback_ms: float = 83.0) -> list[int]:
    if not timestamps_ms:
        return []
    if len(timestamps_ms) == 1:
        return [max(20, int(round(fallback_ms)))]
    durs: list[int] = []
    for i in range(len(timestamps_ms) - 1):
        durs.append(max(20, int(round(timestamps_ms[i + 1] - timestamps_ms[i]))))
    durs.append(max(20, int(round(durs[-1]))))
    return durs


def _resolve_skill_phase_clip(
    rdir: Path,
    *,
    sid: str,
    srec: dict[str, Any],
    phase_id: str | None,
    phase_rec: dict[str, Any] | None,
    body_states: dict[str, tuple[list[Image.Image], float, bool, bool]],
    atlas_cache: dict[str, tuple[list[Image.Image], dict[str, Any]]],
) -> tuple[list[Image.Image], float, bool, bool, str, str]:
    """Authoritative runtime body clip resolver with ZERO silent Phase 1 fallback for Phase 2+.

    Returns (frames, fps, loop, hold, resolved_ref, source_kind).
    """
    clip_refs = srec.get("clip_refs") or {}
    body_state = clip_refs.get("body_state")
    timing = srec.get("timing") or {}
    default_fps = float(timing.get("fps", 12.0))

    def _load_cached(rel: str) -> tuple[list[Image.Image], dict[str, Any]]:
        if rel not in atlas_cache:
            atlas_cache[rel] = _load_atlas_frames_from_runtime(rdir, rel)
        return atlas_cache[rel]

    def _load_atlas_clip(rel: str, src_kind: str) -> tuple[list[Image.Image], float, bool, bool, str, str]:
        if _AUTHORING_PATH_RE.search(rel):
            raise FactoryError("AUTHORING_REF_IN_RUNTIME", f"Authoring path leak in runtime clip ref: {rel}")
        frames, am = _load_cached(rel)
        fps = float(am.get("fps") or default_fps)
        hold = bool(am.get("hold", False) or body_state == "defeat")
        loop = False if hold else bool(am.get("loop", False))
        return frames, fps, loop, hold, rel, src_kind

    raw_pbc_cand = clip_refs.get("phase_body_clips") or clip_refs.get("phase_clip_map") or srec.get("phase_clip_map")
    pbc = raw_pbc_cand if isinstance(raw_pbc_cand, dict) else {}

    # Case A: Non-base phase (e.g. phase_2+) -> STRICT zero fallback to phase_1 or base build!
    if phase_id is not None and phase_rec is not None:
        is_base_order = int(phase_rec.get("order", 0)) == 0 or phase_id == "phase_1"
        if not is_base_order:
            explicit = pbc.get(phase_id)
            if isinstance(explicit, str) and explicit.strip():
                exp_s = explicit.strip()
                if _is_phase1_or_base_ref(exp_s, target_phase_id=phase_id):
                    raise FactoryError(
                        "PHASE_FALLBACK_TO_PHASE1",
                        f"Phase '{phase_id}' skill '{sid}' references phase_1/base clip: {exp_s}",
                    )
                return _load_atlas_clip(exp_s, "phase_skill_override")
            clips = phase_rec.get("combat_clips") if isinstance(phase_rec.get("combat_clips"), dict) else {}
            if body_state and isinstance(clips.get(body_state), dict):
                ce = clips[body_state]
                c_am = ce.get("atlas_manifest_path")
                if isinstance(c_am, str) and c_am.strip():
                    if _is_phase1_or_base_ref(c_am, target_phase_id=phase_id):
                        raise FactoryError(
                            "PHASE_FALLBACK_TO_PHASE1",
                            f"Phase '{phase_id}' combat clip '{body_state}' points to phase_1/base: {c_am}",
                        )
                    frames, fps, loop, hold, ref, _ = _load_atlas_clip(c_am.strip(), "phase_combat_clip")
                    if ce.get("fps") is not None:
                        fps = float(ce["fps"])
                    if ce.get("hold") is not None:
                        hold = bool(ce["hold"])
                    if ce.get("loop") is not None:
                        loop = False if hold else bool(ce["loop"])
                    return frames, fps, loop, hold, ref, "phase_combat_clip"
            if body_state == "idle" and isinstance(phase_rec.get("normalized_appearance_path"), str):
                app_am = str(phase_rec["normalized_appearance_path"]).strip()
                if app_am and not _is_phase1_or_base_ref(app_am, target_phase_id=phase_id):
                    return _load_atlas_clip(app_am, "phase_appearance_idle")
            raise FactoryError(
                "PHASE_SKILL_CLIP_MISSING",
                f"Phase '{phase_id}' skill '{sid}' (body_state={body_state!r}) has no phase-specific clip",
            )

        # Case B: Base phase (order == 0 or phase_1)
        explicit = pbc.get(phase_id)
        if isinstance(explicit, str) and explicit.strip():
            exp_s = explicit.strip()
            if exp_s.startswith("character/manifest.json#"):
                st_frag = exp_s.split("#", 1)[1]
                if st_frag in body_states:
                    fr, fps, loop, hold = body_states[st_frag]
                    return fr, fps, loop, hold, exp_s, "character_base_state"
                raise FactoryError("RUNTIME_REF_UNRESOLVED", f"Skill '{sid}' ref '{exp_s}' missing from character atlas")
            return _load_atlas_clip(exp_s, "phase_skill_override")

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
            frames, fps, loop, hold, ref, _ = _load_atlas_clip(str(ce["atlas_manifest_path"]).strip(), "phase_combat_clip")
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

        rm = json.loads(rm_path.read_text(encoding="utf-8"))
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
            bm = json.loads(char_mpath.read_text(encoding="utf-8"))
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
            reg = json.loads(eff_mpath.read_text(encoding="utf-8"))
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
                ag = json.loads(ag_path.read_text(encoding="utf-8"))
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
            except (OSError, json.JSONDecodeError, ValueError):
                pass

        # 7. Boss phases integrity check
        phases_map: dict[str, dict[str, Any]] = {}
        phase_order: list[str] = []
        phases_checked = 0
        atlas_cache: dict[str, tuple[list[Image.Image], dict[str, Any]]] = {}
        ph_mpath = rdir / "phases" / "phase_manifest.json"
        if ph_mpath.is_file():
            pm = json.loads(ph_mpath.read_text(encoding="utf-8"))
            phases_map = dict(pm.get("phases") or {})
            phase_order = [pid for pid in (pm.get("phase_order") or []) if pid in phases_map]
            for pid in sorted(phases_map.keys()):
                if pid not in phase_order:
                    phase_order.append(pid)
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
                is_base_order = int(prec.get("order", 0)) == 0 or pid == "phase_1"
                is_base = is_base_order and not (norm_app or norm_tr or clips)
                if norm_app:
                    try:
                        atlas_cache[norm_app] = _load_atlas_frames_from_runtime(rdir, norm_app)
                    except FactoryError as exc:
                        _add(exc.code, "phases", f"Phase '{pid}' appearance: {exc.message}")
                if norm_tr:
                    try:
                        atlas_cache[norm_tr] = _load_atlas_frames_from_runtime(rdir, norm_tr)
                    except FactoryError as exc:
                        _add(exc.code, "phases", f"Phase '{pid}' transition: {exc.message}")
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
                            try:
                                am_s = str(ce["atlas_manifest_path"])
                                atlas_cache[am_s] = _load_atlas_frames_from_runtime(rdir, am_s)
                            except FactoryError as exc:
                                _add(exc.code, "phases", f"Phase '{pid}' clip '{st}': {exc.message}")
                        elif st == "idle" and norm_app:
                            continue
                        else:
                            _add("PHASE_CLIPS_INCOMPLETE", "phases", f"Phase '{pid}' missing runtime combat clip '{st}'")

        # 8. Full-timeline multi-layer skill + phase-variant verification (& optional GIF rendering)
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
        missing_or_skipped: list[dict[str, Any]] = []
        per_skill_results: list[dict[str, Any]] = []
        rendered_gifs: list[dict[str, Any]] = []

        sk_mpath = rdir / "skills" / "skill_set.json"
        sset: dict[str, Any] = {}
        skills_map: dict[str, dict[str, Any]] = {}
        if sk_mpath.is_file():
            sset = json.loads(sk_mpath.read_text(encoding="utf-8"))
            skills_map = dict(sset.get("skills") or {})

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

            layers_expected += 1 + len(raw_layers)

            # Resolve body clip (STRICT: zero Phase 1 fallback for Phase 2+)
            try:
                b_frames, b_fps, b_loop, b_hold, b_ref, b_src_kind = _resolve_skill_phase_clip(
                    rdir,
                    sid=sid,
                    srec=srec,
                    phase_id=pid,
                    phase_rec=prec,
                    body_states=body_states,
                    atlas_cache=atlas_cache,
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

            # Resolve ALL executable VFX layers
            resolved_vfx: list[dict[str, Any]] = []
            missing_vfx_layer = False
            for vl in raw_layers:
                eid = str(vl.get("effect_id") or "")
                if not eid or eid not in effects_frames:
                    _add("DANGLING_VFX_REF", "skills", f"Skill '{variant_label}' references missing runtime VFX '{eid}'")
                    missing_vfx_layer = True
                    continue
                v_frames, comp = effects_frames[eid]
                raw_ord = vl.get("layer_order") if vl.get("layer_order") is not None else vl.get("layer", comp.get("layer", "front"))
                layer_order = "behind" if str(raw_ord).strip().lower() in BEHIND_LAYER_NAMES else "front"
                start_ms = float(vl.get("start_offset_ms") if vl.get("start_offset_ms") is not None else vl.get("start_ms", 0.0))
                v_fps = float(vl.get("fps") if vl.get("fps") is not None else comp.get("fps", 12.0))
                v_loop = bool(vl.get("loop") if vl.get("loop") is not None else comp.get("loop", False))
                off = vl.get("offset") or [0.0, 0.0]
                resolved_vfx.append(
                    {
                        "effect_id": eid,
                        "frames": v_frames,
                        "fps": v_fps,
                        "loop": v_loop,
                        "start_ms": start_ms,
                        "offset": [float(off[0]), float(off[1])],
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

            # Full-timeline sample points & event verification
            event_markers = list(srec.get("event_markers") or [])
            declared_dur = (srec.get("timing") or {}).get("duration_ms")
            timestamps, eff_dur_ms = _build_full_timeline_timestamps(
                body_frame_count=len(b_frames),
                body_fps=b_fps,
                body_hold=b_hold,
                body_loop=b_loop,
                resolved_vfx_layers=resolved_vfx,
                event_markers=event_markers,
                declared_duration_ms=float(declared_dur) if declared_dur is not None else None,
            )
            timeline_samples_expected += len(timestamps)

            ev_chk = _verify_timeline_events_at_speeds(event_markers, duration_ms=eff_dur_ms)
            events_checked += int(ev_chk["events_checked"])
            for err_msg in ev_chk["errors"]:
                _add("EVENT_CROSSING_MISMATCH", "skills", f"Skill '{variant_label}': {err_msg}")

            body_seq: list[Image.Image] = []
            effect_seq: list[Image.Image] = []
            comp_seq: list[Image.Image] = []
            variant_samples_rendered = 0
            variant_ok = bool(ev_chk["ok"])
            max_variant_key = 0.0
            clipped_total = 0

            for t_ms in timestamps:
                comp_res = _composite_multi_layer_frame(
                    body_frames=b_frames,
                    body_fps=b_fps,
                    body_loop=b_loop,
                    body_hold=b_hold,
                    resolved_vfx_layers=resolved_vfx,
                    time_ms=t_ms,
                    canvas_size=(char_cell[0], char_cell[1]),
                )
                variant_samples_rendered += 1
                timeline_samples_rendered += 1
                composites_checked += 1
                clipped_total += int(comp_res["clipped_vfx_pixels"])
                if comp_res["clipped_vfx_pixels"] > 0:
                    variant_ok = False
                    _add("VFX_CLIPPED", "skills", f"Skill '{variant_label}' t={t_ms}ms clipped {comp_res['clipped_vfx_pixels']}px")
                sample_key = resolved_vfx[0]["key_color"] if resolved_vfx else key_color
                kr = float(compute_opaque_key_ratio(comp_res["composite_image"], sample_key)["opaque_key_ratio"])
                opaque_key_max = max(opaque_key_max, kr)
                max_variant_key = max(max_variant_key, kr)
                if kr > max_opaque_key_ratio:
                    variant_ok = False
                    _add("OPAQUE_KEY_FLOOD", "skills", f"Skill '{variant_label}' t={t_ms}ms opaque_key_ratio={kr:.4f}")
                if render_previews_dir is not None:
                    body_seq.append(comp_res["body_image"])
                    effect_seq.append(comp_res["effect_image"])
                    comp_seq.append(comp_res["composite_image"])

            layers_rendered += 1 + len(resolved_vfx)
            skills_rendered_ids.add(sid)
            if pid is not None:
                phase_variants_rendered += 1

            # Optional GIF rendering from isolated runtime package
            variant_gifs: list[str] = []
            if render_previews_dir is not None:
                durs = _durations_from_timestamps(timestamps)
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
                    variant_gifs.append(fname)
                    rendered_gifs.append(
                        {
                            "path": fname,
                            "kind": kind_name,
                            "skill_id": sid,
                            "phase_id": pid,
                            "frame_count": len(seq_imgs),
                            "duration_ms": int(sum(durs)),
                            "bytes": gpath.stat().st_size,
                            "sha256": sha256_file(gpath),
                        }
                    )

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
                    "timeline_samples_expected": len(timestamps),
                    "timeline_samples_rendered": variant_samples_rendered,
                    "duration_ms": eff_dur_ms,
                    "events_checked": int(ev_chk["events_checked"]),
                    "events_speeds": ev_chk["speeds"],
                    "clipped_vfx_pixels": clipped_total,
                    "opaque_key_ratio_max": round(max_variant_key, 6),
                    "gifs": variant_gifs,
                }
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
                        rendered_gifs.append(
                            {
                                "path": df_name,
                                "kind": "phase_defeat_hold",
                                "skill_id": None,
                                "phase_id": pid,
                                "frame_count": len(d_frames),
                                "duration_ms": int(sum(d_durs)),
                                "bytes": df_path.stat().st_size,
                                "sha256": sha256_file(df_path),
                            }
                        )
            if seq_frames:
                ps_name = f"{cid}__phase_sequence.gif"
                ps_path = render_previews_dir / ps_name
                _save_rgba_gif(seq_frames, seq_durs, ps_path, loop=0)
                rendered_gifs.append(
                    {
                        "path": ps_name,
                        "kind": "phase_sequence",
                        "skill_id": None,
                        "phase_id": "->".join(phase_order),
                        "frame_count": len(seq_frames),
                        "duration_ms": int(sum(seq_durs)),
                        "bytes": ps_path.stat().st_size,
                        "sha256": sha256_file(ps_path),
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

        result: dict[str, Any] = {
            "ok": ok,
            "production_ok": bool(ok and rm.get("mode") == "production" and rm.get("production_ok") is True),
            "package_kind": str(rm.get("package_kind") or "minimal_runtime"),
            "character_id": cid,
            "mode": rm.get("mode"),
            "badge": rm.get("badge"),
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
                    and not missing_or_skipped
                ),
            },
        }
        if render_previews_dir is not None:
            result["rendered_gifs"] = rendered_gifs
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
) -> dict[str, Any]:
    """Extract ONLY the runtime package and render full-timeline GIFs + exact SHA-256 ledger.

    Produces per-(skill, phase) body-only, effect-only, and multi-layer composite GIFs, plus Boss
    ``phase_1 -> transition -> phase_2`` sequence and ``defeat`` hold GIFs when phases exist.
    """
    out_dir = Path(output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    res = _evaluate_runtime_package(
        runtime_zip_or_dir,
        max_opaque_key_ratio=max_opaque_key_ratio,
        render_previews_dir=out_dir,
    )
    gifs = sorted(res.pop("rendered_gifs", []), key=lambda g: g["path"])
    ledger = {
        "schema_version": "1.0.0",
        "character_id": res.get("character_id"),
        "ok": res["ok"],
        "production_ok": res["production_ok"],
        "blocker_codes": res["blocker_codes"],
        "coverage": {
            "skills_expected": res["skills_expected"],
            "skills_rendered": res["skills_rendered"],
            "phase_variants_expected": res["phase_variants_expected"],
            "phase_variants_rendered": res["phase_variants_rendered"],
            "layers_expected": res["layers_expected"],
            "layers_rendered": res["layers_rendered"],
            "timeline_samples_expected": res["timeline_samples_expected"],
            "timeline_samples_rendered": res["timeline_samples_rendered"],
            "composites_checked": res["composites_checked"],
            "events_checked": res["events_checked"],
            "missing_or_skipped": res["missing_or_skipped"],
        },
        "per_skill_results": res["per_skill_results"],
        "gif_count": len(gifs),
        "gifs": gifs,
    }
    ledger_path = out_dir / "preview_ledger.json"
    atomic_write_json(ledger_path, ledger, sort_keys=True)
    return {
        "ok": res["ok"],
        "production_ok": res["production_ok"],
        "character_id": res.get("character_id"),
        "output_dir": str(out_dir),
        "ledger_path": "preview_ledger.json",
        "ledger_sha256": sha256_file(ledger_path),
        "gif_count": len(gifs),
        "gifs": gifs,
        "coverage": ledger["coverage"],
        "per_skill_results": res["per_skill_results"],
        "blocker_codes": res["blocker_codes"],
        "blockers": res["blockers"],
    }
