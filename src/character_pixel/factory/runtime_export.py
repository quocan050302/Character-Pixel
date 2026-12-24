"""R9: Minimal runtime package exporter (runtime PNG atlases + JSON manifests + SHA256SUMS.txt ONLY)."""

from __future__ import annotations

import os
import shutil
from pathlib import Path, PurePosixPath
from typing import Any

from character_pixel.config import atomic_write_json, sha256_file
from character_pixel.factory.security import resolve_safe_path, validate_character_id, validate_safe_relpath
from character_pixel.factory.unified_export import (
    _RASTER_SUFFIXES,
    _commit_staged_dir,
    _create_staging_dir,
    _decoded_rgba_sha256,
    _verify_staged_checksums,
    _write_sha256sums,
    run_strict_export_validation,
    validate_export_mode,
    validate_safe_output_dir,
)
from character_pixel.factory.vfx_components import (
    BODY_VFX_ENGINE_VALIDATED_KEY,
    BODY_VFX_REAL_ART_VALIDATED_KEY,
)

RUNTIME_EXPORT_SCHEMA_VERSION = "1.0.0"


def _sanitize_runtime_skills(skill_set: dict[str, Any]) -> dict[str, Any]:
    """Keep only runtime-needed skill fields (drop authoring raw_rev/description notes)."""
    clean_skills: dict[str, Any] = {}
    for sid in sorted((skill_set.get("skills") or {}).keys()):
        rec = skill_set["skills"][sid]
        clip_refs = rec.get("clip_refs") or {}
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
                "body_state": clip_refs.get("body_state"),
                "animation_ref": clip_refs.get("animation_ref"),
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
) -> str:
    lines = [
        f"# Runtime Package: {character_id}",
        "",
        f"- Package Kind: `minimal_runtime`",
        f"- Schema Version: `{RUNTIME_EXPORT_SCHEMA_VERSION}`",
        f"- Export Mode: `{mode}`",
        f"- Badge: `{badge}`",
        f"- Production OK: `{str(production_ok).lower()}`",
        f"- Game Integration Ready: `false` (downstream engine must verify independently)",
        f"- Runtime Files (excluding SHA256SUMS.txt): `{files_count}`",
        "",
        "## Included",
        "- `runtime_manifest.json` — runtime package index, page slots, decoded RGBA hashes, gates",
        "- `asset_graph.json` — character/skill/effect/phase dependency graph",
        "- `character/manifest.json` + atlas PNG pages (if build present)",
        "- `skills/skill_set.json` — sanitized runtime skill definitions",
        "- `effects/component_registry.json` + runtime VFX image sheets",
        "- `phases/phase_manifest.json` + runtime phase media files",
        "- `SHA256SUMS.txt` — deterministic SHA-256 verification list",
        "",
        "## Excluded",
        "- Raw authoring sheets, canonical drafts, and input references",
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
    """Export a minimal runtime-only package (PNG atlases + JSON manifests + SHA256SUMS.txt + RUNTIME_README.md).

    Strictly excludes raw sheets, AI prompts, receipts, job journals, preview GIFs, and Python code.
    Uses sibling temp staging + SHA-256 verification + rollback-safe atomic swap.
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
            "asset_graph_ok": bool(val["asset_graph"]["ok"]),
            "gates": gates,
        }

    badge = "PRODUCTION_VERIFIED" if (export_mode == "production" and production_ok) else "PREVIEW_ONLY"
    staging_dir = _create_staging_dir(out)
    try:
        copied_media: list[str] = []
        build_dir = val["build_dir"]
        build_manifest = val["build_manifest"]
        page_slots: list[dict[str, Any]] = []

        # 1. Character runtime manifest + atlas PNG pages ONLY
        if val["core_build_present"] and build_dir is not None and isinstance(build_manifest, dict):
            atomic_write_json(staging_dir / "character" / "manifest.json", build_manifest, sort_keys=True)
            for rel in sorted(set(val["atlas_page_rels"])):
                validate_safe_relpath(rel)
                src = resolve_safe_path(build_dir, rel)
                if not src.is_file() or src.suffix.lower() not in _RASTER_SUFFIXES:
                    continue
                dst_rel = f"character/{rel}"
                dst = staging_dir / Path(*PurePosixPath(dst_rel).parts)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                copied_media.append(dst_rel)
                page_slots.append({"slot": f"character_atlas_{len(page_slots)}", "path": dst_rel, "sha256": sha256_file(dst)})

        # 2. Sanitized runtime skills JSON
        skill_set = val["skill_set"]
        if skill_set.get("skills"):
            atomic_write_json(
                staging_dir / "skills" / "skill_set.json",
                _sanitize_runtime_skills(skill_set),
                sort_keys=True,
            )

        # 3. Runtime VFX/effect registry JSON + referenced raster sheets ONLY (no prompts/receipts)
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
            dst_sheet: str | None = None
            dst_atlas: str | None = None
            for key in ("sheet_path", "atlas_path"):
                rel = comp.get(key)
                if isinstance(rel, str) and rel:
                    try:
                        src = resolve_safe_path(pdir, rel)
                        if src.is_file() and src.suffix.lower() in _RASTER_SUFFIXES:
                            dst_rel = f"effects/media/{eid}_{src.name}"
                            dst = staging_dir / Path(*PurePosixPath(dst_rel).parts)
                            dst.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(src, dst)
                            copied_media.append(dst_rel)
                            page_slots.append({"slot": f"effect_{eid}_{key}", "path": dst_rel, "sha256": sha256_file(dst)})
                            if key == "sheet_path":
                                dst_sheet = dst_rel
                            else:
                                dst_atlas = dst_rel
                    except Exception:
                        pass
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
                "sheet_path": dst_sheet,
                "atlas_path": dst_atlas,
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

        # 4. Runtime phase manifest + referenced appearance/transition media files ONLY
        phase_manifest = val["phase_manifest"]
        clean_phases: dict[str, Any] = {}
        for pid in sorted((phase_manifest.get("phases") or {}).keys()):
            prec = dict(phase_manifest["phases"][pid])
            for ref_key in ("phase_appearance_ref", "transition_animation_ref"):
                rel = prec.get(ref_key)
                if isinstance(rel, str) and ("/" in rel or "." in Path(rel).name):
                    try:
                        src = resolve_safe_path(pdir, rel)
                        if src.is_file() and (src.suffix.lower() in _RASTER_SUFFIXES or src.suffix.lower() == ".json"):
                            dst_rel = f"phases/media/{pid}_{ref_key}_{src.name}"
                            dst = staging_dir / Path(*PurePosixPath(dst_rel).parts)
                            dst.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(src, dst)
                            prec[ref_key] = dst_rel
                            if src.suffix.lower() in _RASTER_SUFFIXES:
                                copied_media.append(dst_rel)
                                page_slots.append({"slot": f"phase_{pid}_{ref_key}", "path": dst_rel, "sha256": sha256_file(dst)})
                    except Exception:
                        pass
            prec["art_status"] = val["phase_art_status"].get(pid, prec.get("art_status"))
            clean_phases[pid] = {
                "phase_id": pid,
                "version": prec.get("version"),
                "order": prec.get("order"),
                "display_name": prec.get("display_name"),
                "active_skill_ids": list(prec.get("active_skill_ids") or []),
                "common_skill_ids": list(prec.get("common_skill_ids") or []),
                "transition_animation_ref": prec.get("transition_animation_ref"),
                "transition_vfx_ref": prec.get("transition_vfx_ref"),
                "phase_appearance_ref": prec.get("phase_appearance_ref"),
                "next_phase_id": prec.get("next_phase_id"),
                "trigger_hint": dict(prec.get("trigger_hint") or {}),
                "art_status": prec.get("art_status"),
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

        # 5. Asset graph
        atomic_write_json(staging_dir / "asset_graph.json", val["asset_graph"], sort_keys=True)

        # 6. Decoded RGBA hashes for runtime images
        decoded_rgba_hashes: dict[str, str] = {}
        for rel in sorted(set(copied_media)):
            digest = _decoded_rgba_sha256(staging_dir / Path(*PurePosixPath(rel).parts))
            if digest:
                decoded_rgba_hashes[rel] = digest

        # 7. Count files before writing manifest + README (+2 for runtime_manifest.json & RUNTIME_README.md)
        current_count = 0
        for _, _, files in os.walk(staging_dir, followlinks=False):
            current_count += len(files)
        total_files = current_count + 2

        runtime_manifest: dict[str, Any] = {
            "schema_version": RUNTIME_EXPORT_SCHEMA_VERSION,
            "package_kind": "minimal_runtime",
            "character_id": cid,
            "mode": export_mode,
            "badge": badge,
            "preview_ok": True,
            "production_ok": production_ok,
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
        )
        (staging_dir / "RUNTIME_README.md").write_bytes(readme.encode("utf-8"))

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
