"""R9: Minimal runtime package exporter (normalized RGBA PNG atlases + JSON manifests + SHA256SUMS.txt ONLY) & isolated playback verifier."""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

from PIL import Image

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
    BODY_VFX_ENGINE_VALIDATED_KEY,
    BODY_VFX_REAL_ART_VALIDATED_KEY,
    MAX_OPAQUE_KEY_RATIO,
    compute_opaque_key_ratio,
    sample_body_vfx_composite,
)

RUNTIME_EXPORT_SCHEMA_VERSION = "1.0.0"
_NON_PNG_RASTER_EXTS: frozenset[str] = frozenset({".jpg", ".jpeg", ".webp"})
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
        with Image.open(src_page) as pim:
            if pim.format != "PNG":
                raise FactoryError("RAW_JPEG_IN_RUNTIME", f"Atlas page format must be PNG, got {pim.format}: {p_name}")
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


def _sanitize_runtime_skills(skill_set: dict[str, Any], *, known_build_states: set[str]) -> dict[str, Any]:
    """Keep only runtime-needed skill fields, rewriting animation_ref to package-internal paths."""
    clean_skills: dict[str, Any] = {}
    for sid in sorted((skill_set.get("skills") or {}).keys()):
        rec = skill_set["skills"][sid]
        clip_refs = rec.get("clip_refs") or {}
        body_state = clip_refs.get("body_state")
        # Rewrite any authoring animation_ref to package-internal runtime reference
        anim_ref: str | None = None
        if isinstance(body_state, str) and body_state in known_build_states:
            anim_ref = f"character/manifest.json#{body_state}"
        elif isinstance(clip_refs.get("animation_ref"), str) and clip_refs["animation_ref"]:
            raw_ref = str(clip_refs["animation_ref"])
            if not _AUTHORING_PATH_RE.search(raw_ref):
                anim_ref = raw_ref
        clean_skills[sid] = {
            "skill_id": sid,
            "revision": rec.get("revision"),
            "display_name": rec.get("display_name"),
            "category": rec.get("category"),
            "aliases": list(rec.get("aliases") or []),
            "phase_ids": list(rec.get("phase_ids") or []),
            "prerequisite_skill_ids": list(rec.get("prerequisite_skill_ids") or []),
            "timing": dict(rec.get("timing") or {}),
            "clip_refs": {
                "body_state": body_state,
                "animation_ref": anim_ref,
            },
            "event_markers": list(rec.get("event_markers") or []),
            "anchors": dict(rec.get("anchors") or {}),
            "telegraph": rec.get("telegraph"),
            "projectile": rec.get("projectile"),
            "vfx_layers": list(rec.get("vfx_layers") or []),
            "gameplay_hints": dict(rec.get("gameplay_hints") or {}),
            "art_status": rec.get("art_status"),
        }
    return {
        "schema_version": skill_set.get("schema_version", "1.0.0"),
        "character_id": skill_set.get("character_id"),
        "tier": skill_set.get("tier"),
        "role": skill_set.get("role"),
        "canonical_rev": skill_set.get("canonical_rev"),
        "canonical_rev_hash": skill_set.get("canonical_rev_hash"),
        "skill_order": list(skill_set.get("skill_order") or []),
        "skills": clean_skills,
    }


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
        f"- Package Kind: `minimal_runtime`",
        f"- Schema Version: `{RUNTIME_EXPORT_SCHEMA_VERSION}`",
        f"- Export Mode: `{mode}`",
        f"- Badge: `{badge}`",
        f"- Production OK: `{str(production_ok).lower()}`",
        f"- Raw JPEG Animation Assets: `{raw_jpeg_count}`",
        f"- Game Integration Ready: `false` (downstream engine must verify independently)",
        f"- Runtime Files (excluding SHA256SUMS.txt): `{files_count}`",
        "",
        "## Included",
        "- `runtime_manifest.json` — runtime package index, page slots, decoded RGBA hashes, gates",
        "- `asset_graph.json` — character/skill/effect/phase dependency graph",
        "- `character/manifest.json` + normalized RGBA atlas PNG pages (if build present)",
        "- `skills/skill_set.json` — sanitized runtime skill definitions (package-internal refs)",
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
    rewrites all refs to package-internal paths, and fails closed if any ref fails to copy or validate.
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

        # 1. Character runtime manifest + normalized PNG atlas pages ONLY
        if val["core_build_present"] and build_dir is not None and isinstance(build_manifest, dict):
            # Sanitize source_lineage so zero authoring paths leak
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

        # 2. Sanitized runtime skills JSON (package-internal animation_ref only)
        skill_set = val["skill_set"]
        if skill_set.get("skills"):
            atomic_write_json(
                staging_dir / "skills" / "skill_set.json",
                _sanitize_runtime_skills(skill_set, known_build_states=known_build_states),
                sort_keys=True,
            )

        # 3. Runtime VFX/effect registry JSON + ONLY normalized transparent RGBA PNG atlases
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
                # Preview mode only: allow raw sheet if present (explicitly tracked in raw_jpeg_count)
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

        # 4. Runtime phase manifest + ONLY normalized RGBA PNG atlases (appearance, transition, combat clips)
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

        # Fail closed if any raw JPEG snuck into a production runtime package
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
            # Reject symlinks inside zip
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise FactoryError("SYMLINK_REJECTED", f"Symlink entry forbidden in runtime zip: {name}")
            target = resolve_safe_path(dst_dir, name)
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src_f, target.open("wb") as out_f:
                shutil.copyfileobj(src_f, out_f)


def _load_atlas_frames_from_runtime(base_dir: Path, am_rel: str) -> tuple[list[Image.Image], dict[str, Any]]:
    am_path = resolve_safe_path(base_dir, am_rel)
    if not am_path.is_file():
        raise FactoryError("MISSING_RUNTIME_ATLAS", f"Runtime atlas manifest missing: {am_rel}")
    am = json.loads(am_path.read_text(encoding="utf-8"))
    pages: dict[int, Image.Image] = {}
    for p_entry in am.get("pages") or []:
        p_idx = int(p_entry["index"])
        p_file = resolve_safe_path(am_path.parent, str(p_entry["path"]))
        if not p_file.is_file() or p_file.suffix.lower() != ".png":
            raise FactoryError("RAW_JPEG_IN_RUNTIME", f"Runtime atlas page must be PNG: {p_entry['path']}")
        with Image.open(p_file) as pim:
            if pim.format != "PNG":
                raise FactoryError("RAW_JPEG_IN_RUNTIME", f"Runtime atlas page not PNG: {p_entry['path']}")
            if pim.width > 1024 or pim.height > 1024:
                raise FactoryError("ATLAS_TOO_LARGE", f"Runtime atlas page exceeds 1024x1024: {p_entry['path']}")
            pages[p_idx] = pim.convert("RGBA").copy()
    frames: list[Image.Image] = []
    for fe in am.get("frames") or []:
        p_idx = int(fe["page"])
        x, y, w, h = (int(v) for v in fe["rect"])
        if p_idx not in pages:
            raise FactoryError("OUT_OF_BOUNDS_ATLAS_RECT", f"Missing page {p_idx} in {am_rel}")
        crop = pages[p_idx].crop((x, y, x + w, y + h))
        frames.append(crop)
    if not frames:
        raise FactoryError("EMPTY_FRAME_REJECTED", f"Runtime atlas has zero frames: {am_rel}")
    return frames, am


def verify_runtime_only_playback(
    runtime_zip_or_dir: Path | str,
    *,
    max_opaque_key_ratio: float = MAX_OPAQUE_KEY_RATIO,
) -> dict[str, Any]:
    """Offline isolated playback verifier operating ONLY on the extracted runtime package.

    Zero access to any authoring project directory. Verifies checksums, zero raw JPEGs,
    zero authoring path leaks, decoded RGBA hashes, VFX normalization, skill body+VFX
    compositing (incl. defeat hold & safe bounds), and boss phase playback readiness.
    """
    src = Path(runtime_zip_or_dir)
    if not src.exists():
        raise FactoryError("FILE_NOT_FOUND", f"Runtime package not found: {src.name}")

    def _run_on_dir(rdir: Path) -> dict[str, Any]:
        blockers: list[dict[str, str]] = []

        def _add(code: str, section: str, message: str) -> None:
            blockers.append({"code": code, "section": section, "message": message})

        # 1. Checksums & file inventory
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
                "opaque_key_ratio_max": 0.0,
                "skills_checked": 0,
                "effects_checked": 0,
                "phases_checked": 0,
                "composites_checked": 0,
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

        # 4. Load character atlas frames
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
                with Image.open(p_file) as pim:
                    if pim.format != "PNG":
                        _add("RAW_JPEG_IN_RUNTIME", "character", f"Character atlas not PNG: {p_rel}")
                        continue
                    if pim.width > 1024 or pim.height > 1024:
                        _add("ATLAS_TOO_LARGE", "character", f"Character atlas > 1024x1024: {p_rel}")
                        continue
                    pages[p_idx] = pim.convert("RGBA").copy()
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

        # 6. Skills + body/VFX composite playback check
        skills_checked = 0
        composites_checked = 0
        sk_mpath = rdir / "skills" / "skill_set.json"
        if sk_mpath.is_file():
            sset = json.loads(sk_mpath.read_text(encoding="utf-8"))
            for sid, srec in sorted((sset.get("skills") or {}).items()):
                skills_checked += 1
                anim_ref = (srec.get("clip_refs") or {}).get("animation_ref")
                if isinstance(anim_ref, str) and anim_ref and _AUTHORING_PATH_RE.search(anim_ref):
                    _add("AUTHORING_REF_IN_RUNTIME", "skills", f"Skill '{sid}' animation_ref leaks authoring path: {anim_ref}")
                bst = (srec.get("clip_refs") or {}).get("body_state")
                if bst and bst not in body_states:
                    _add("DANGLING_CLIP_REF", "skills", f"Skill '{sid}' body_state '{bst}' missing from runtime atlas")
                    continue
                if bst and bst in body_states:
                    b_frames, b_fps, b_loop, b_hold = body_states[bst]
                    for vl in srec.get("vfx_layers") or []:
                        eid = vl.get("effect_id")
                        if not eid or eid not in effects_frames:
                            _add("DANGLING_VFX_REF", "skills", f"Skill '{sid}' references missing runtime VFX '{eid}'")
                            continue
                        v_frames, comp = effects_frames[eid]
                        sampled = sample_body_vfx_composite(
                            body_frames=b_frames,
                            body_fps=b_fps,
                            vfx_frames=v_frames,
                            vfx_fps=float(comp.get("fps", 12.0)),
                            time_ms=float(vl.get("start_ms", 0.0)) + 100.0,
                            body_loop=b_loop,
                            body_hold=b_hold,
                            vfx_loop=bool(comp.get("loop", False)),
                            vfx_start_ms=float(vl.get("start_ms", 0.0)),
                            vfx_offset=(int((vl.get("offset") or [0, 0])[0]), int((vl.get("offset") or [0, 0])[1])),
                            canvas_size=(char_cell[0], char_cell[1]),
                            layer_order=str(vl.get("layer") or comp.get("layer") or "front"),
                            expand_canvas=True,
                        )
                        composites_checked += 1
                        if sampled["clipped_vfx_pixels"] > 0:
                            _add("VFX_CLIPPED", "skills", f"Skill '{sid}'+'{eid}' clipped {sampled['clipped_vfx_pixels']}px")
                        kr = float(compute_opaque_key_ratio(sampled["image"], str(comp.get("key_color") or key_color))["opaque_key_ratio"])
                        opaque_key_max = max(opaque_key_max, kr)
                        if kr > max_opaque_key_ratio:
                            _add("OPAQUE_KEY_FLOOD", "skills", f"Composite '{sid}'+'{eid}' opaque_key_ratio={kr:.4f}")

        # 7. Boss phases playback check
        phases_checked = 0
        ph_mpath = rdir / "phases" / "phase_manifest.json"
        if ph_mpath.is_file():
            pm = json.loads(ph_mpath.read_text(encoding="utf-8"))
            for pid, prec in sorted((pm.get("phases") or {}).items()):
                phases_checked += 1
                for ref_k in ("phase_appearance_ref", "transition_animation_ref", "normalized_appearance_path", "normalized_transition_path"):
                    rv = prec.get(ref_k)
                    if isinstance(rv, str) and rv and _AUTHORING_PATH_RE.search(rv):
                        _add("AUTHORING_REF_IN_RUNTIME", "phases", f"Phase '{pid}' {ref_k} leaks authoring path: {rv}")
                clips = prec.get("combat_clips") if isinstance(prec.get("combat_clips"), dict) else {}
                norm_app = prec.get("normalized_appearance_path")
                norm_tr = prec.get("normalized_transition_path")
                is_base = (int(prec.get("order", 0)) == 0 or pid == "phase_1") and not (norm_app or norm_tr or clips)
                if norm_app:
                    try:
                        _load_atlas_frames_from_runtime(rdir, norm_app)
                    except FactoryError as exc:
                        _add(exc.code, "phases", f"Phase '{pid}' appearance: {exc.message}")
                if norm_tr:
                    try:
                        _load_atlas_frames_from_runtime(rdir, norm_tr)
                    except FactoryError as exc:
                        _add(exc.code, "phases", f"Phase '{pid}' transition: {exc.message}")
                if is_base:
                    missing = [st for st in PHASE_REQUIRED_COMBAT_CLIPS if st not in body_states]
                    if missing:
                        _add("PHASE_CLIPS_INCOMPLETE", "phases", f"Base phase '{pid}' missing body states: {missing}")
                else:
                    if not norm_app or not norm_tr:
                        _add("PHASE_CLIPS_INCOMPLETE", "phases", f"Phase '{pid}' missing normalized appearance/transition atlas")
                    for st in PHASE_REQUIRED_COMBAT_CLIPS:
                        ce = clips.get(st)
                        if isinstance(ce, dict) and ce.get("atlas_manifest_path"):
                            try:
                                _load_atlas_frames_from_runtime(rdir, str(ce["atlas_manifest_path"]))
                            except FactoryError as exc:
                                _add(exc.code, "phases", f"Phase '{pid}' clip '{st}': {exc.message}")
                        elif st == "idle" and norm_app:
                            continue
                        else:
                            _add("PHASE_CLIPS_INCOMPLETE", "phases", f"Phase '{pid}' missing runtime combat clip '{st}'")

        unique = sorted({(b["code"], b["section"], b["message"]) for b in blockers})
        blocker_list = [{"code": c, "section": s, "message": m} for c, s, m in unique]
        blocker_codes = sorted({c for c, _, _ in unique})
        ok = len(blocker_list) == 0

        return {
            "ok": ok,
            "production_ok": bool(ok and rm.get("mode") == "production" and rm.get("production_ok") is True),
            "package_kind": str(rm.get("package_kind") or "minimal_runtime"),
            "character_id": cid,
            "mode": rm.get("mode"),
            "badge": rm.get("badge"),
            "raw_jpeg_count": len(raw_jpeg_files),
            "raw_jpeg_files": raw_jpeg_files,
            "opaque_key_ratio_max": round(opaque_key_max, 6),
            "skills_checked": skills_checked,
            "effects_checked": effects_checked,
            "phases_checked": phases_checked,
            "composites_checked": composites_checked,
            "blocker_codes": blocker_codes,
            "blockers": blocker_list,
            "checks": {
                "checksums_ok": checksums_ok,
                "hashes_ok": hash_ok,
                "zero_raw_jpeg": len(raw_jpeg_files) == 0,
                "zero_opaque_key_flood": opaque_key_max <= max_opaque_key_ratio,
                "managed_marker_present": (rdir / MANAGED_EXPORT_MARKER_FILE).is_file(),
            },
        }

    if src.is_file() and src.suffix.lower() == ".zip":
        with tempfile.TemporaryDirectory(prefix="cp_verify_rt_") as td:
            extract_dir = Path(td) / "rt"
            extract_dir.mkdir(parents=True, exist_ok=True)
            _safe_extract_runtime_zip(src, extract_dir)
            # Support zips that wrap files under a single top-level folder
            if not (extract_dir / "runtime_manifest.json").is_file():
                subs = [p for p in extract_dir.iterdir() if p.is_dir()]
                if len(subs) == 1 and (subs[0] / "runtime_manifest.json").is_file():
                    extract_dir = subs[0]
            return _run_on_dir(extract_dir)
    if src.is_dir():
        return _run_on_dir(src)
    raise FactoryError("INVALID_RUNTIME_PACKAGE", f"Expected runtime directory or .zip file: {src.name}")
