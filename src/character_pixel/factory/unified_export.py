"""R9: Standalone unified package export (character + skills + VFX/effects + boss phases)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from character_pixel.config import atomic_write_json, sha256_file
from character_pixel.factory.phases import load_phase_manifest, validate_phase_manifest
from character_pixel.factory.project import load_project, project_dir_for
from character_pixel.factory.security import (
    FactoryError,
    resolve_safe_path,
    validate_character_id,
    validate_revision_id,
    validate_safe_relpath,
)
from character_pixel.factory.skills import load_skill_set, validate_skill_set
from character_pixel.factory.vfx_components import (
    BODY_VFX_ENGINE_VALIDATED_KEY,
    BODY_VFX_REAL_ART_VALIDATED_KEY,
    load_component_registry,
    validate_vfx_components,
)

UNIFIED_EXPORT_SCHEMA_VERSION = "1.0.0"


def _decoded_rgba_sha256(path: Path) -> str | None:
    try:
        with Image.open(path) as im:
            arr = np.array(im.convert("RGBA"), dtype=np.uint8)
        return hashlib.sha256(arr.tobytes()).hexdigest()
    except Exception:
        return None


def _copy_tree_safe(src_dir: Path, dst_dir: Path) -> list[str]:
    """Copy non-hidden, non-symlink files deterministically, returning relative POSIX paths."""
    copied: list[str] = []
    if not src_dir.is_dir():
        return copied
    for root, dirs, files in os.walk(src_dir, followlinks=False):
        rpath = Path(root)
        dirs[:] = sorted(d for d in dirs if not (rpath / d).is_symlink() and not d.startswith("."))
        for fname in sorted(files):
            if fname.startswith("."):
                continue
            fpath = rpath / fname
            if fpath.is_symlink() or not fpath.is_file():
                continue
            rel = fpath.relative_to(src_dir).as_posix()
            validate_safe_relpath(rel)
            dest = dst_dir / Path(*rel.split("/"))
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(fpath, dest)
            copied.append(rel)
    return sorted(copied)


def _build_asset_graph(
    character_id: str,
    *,
    skill_set: dict[str, Any],
    registry: dict[str, Any],
    phase_manifest: dict[str, Any],
    skill_val: dict[str, Any],
    vfx_val: dict[str, Any],
    phase_val: dict[str, Any],
) -> dict[str, Any]:
    nodes: list[dict[str, Any]] = [{"id": f"character:{character_id}", "kind": "character"}]
    edges: list[dict[str, str]] = []

    for sid in sorted(skill_set.get("skills", {}).keys()):
        srec = skill_set["skills"][sid]
        snode = f"skill:{sid}"
        nodes.append({"id": snode, "kind": "skill", "revision": srec.get("revision"), "category": srec.get("category")})
        edges.append({"from": f"character:{character_id}", "to": snode, "rel": "owns_skill"})
        for pre in srec.get("prerequisite_skill_ids") or []:
            edges.append({"from": snode, "to": f"skill:{pre}", "rel": "requires_skill"})
        for vl in srec.get("vfx_layers") or []:
            if vl.get("effect_id"):
                edges.append({"from": snode, "to": f"effect:{vl['effect_id']}", "rel": "uses_vfx"})
        if isinstance(srec.get("projectile"), dict) and srec["projectile"].get("effect_id"):
            edges.append({"from": snode, "to": f"effect:{srec['projectile']['effect_id']}", "rel": "spawns_projectile"})
        for pid in srec.get("phase_ids") or []:
            edges.append({"from": snode, "to": f"phase:{pid}", "rel": "used_in_phase"})

    for eid in sorted(registry.get("components", {}).keys()):
        crec = registry["components"][eid]
        nodes.append({"id": f"effect:{eid}", "kind": crec.get("kind", "vfx"), "revision": crec.get("revision")})
        edges.append({"from": f"character:{character_id}", "to": f"effect:{eid}", "rel": "owns_effect"})

    for pid in sorted(phase_manifest.get("phases", {}).keys()):
        prec = phase_manifest["phases"][pid]
        pnode = f"phase:{pid}"
        nodes.append({"id": pnode, "kind": "phase", "version": prec.get("version")})
        edges.append({"from": f"character:{character_id}", "to": pnode, "rel": "has_phase"})
        if prec.get("next_phase_id"):
            edges.append({"from": pnode, "to": f"phase:{prec['next_phase_id']}", "rel": "transitions_to"})
        if prec.get("transition_vfx_ref"):
            edges.append({"from": pnode, "to": f"effect:{prec['transition_vfx_ref']}", "rel": "transition_vfx"})
        for sid in prec.get("active_skill_ids") or []:
            edges.append({"from": pnode, "to": f"skill:{sid}", "rel": "activates_skill"})
        for sid in prec.get("common_skill_ids") or []:
            edges.append({"from": pnode, "to": f"skill:{sid}", "rel": "shares_skill"})

    errors = [
        *[{"section": "skills", **e} for e in skill_val.get("errors", [])],
        *[{"section": "effects", **e} for e in vfx_val.get("errors", [])],
        *[{"section": "phases", **e} for e in phase_val.get("errors", [])],
    ]
    warnings = [
        *[{"section": "skills", **w} for w in skill_val.get("warnings", [])],
        *[{"section": "effects", **w} for w in vfx_val.get("warnings", [])],
        *[{"section": "phases", **w} for w in phase_val.get("warnings", [])],
    ]
    edges.sort(key=lambda e: (e["from"], e["rel"], e["to"]))
    nodes.sort(key=lambda n: n["id"])

    return {
        "ok": not errors,
        "nodes_count": len(nodes),
        "edges_count": len(edges),
        "nodes": nodes,
        "edges": edges,
        "errors": errors,
        "warnings": warnings,
    }


def export_unified_package(
    projects_root: Path,
    character_id: str,
    output_dir: Path,
    *,
    build_rev: str | None = None,
    allow_overwrite: bool = False,
) -> dict[str, Any]:
    """Export a standalone deterministic unified package combining character, skills, VFX, and boss phases.

    Legacy 9-state generic/roblox export remains completely untouched.
    ``game_integration_ready`` is ALWAYS False inside the standalone factory.
    """
    cid = validate_character_id(character_id)
    proj = load_project(projects_root, cid)
    pdir = project_dir_for(projects_root, cid)
    out = Path(output_dir).resolve()

    if out.exists() and any(out.iterdir()) and not allow_overwrite:
        raise FactoryError(
            "OVERWRITE_REFUSED",
            f"Unified export directory '{out.name}' is not empty; pass allow_overwrite=True to replace",
        )
    if out.exists() and allow_overwrite:
        shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)

    canon_rev = proj.get("current_canonical_rev")
    canon_hash = None
    if canon_rev:
        cmeta = proj.get("revisions", {}).get("canonical", {}).get(canon_rev)
        if isinstance(cmeta, dict):
            canon_hash = cmeta.get("sha256")

    # 1. Core character build (optional if designing skills/phases before first build)
    selected_build_rev = build_rev or proj.get("current_build_rev")
    core_build_present = False
    bundle_rgba_sha256: str | None = None
    core_gates: dict[str, Any] = {}
    char_files: list[str] = []
    if selected_build_rev:
        rev_clean = validate_revision_id(str(selected_build_rev))
        build_dir = resolve_safe_path(pdir, f"builds/{rev_clean}")
        if (build_dir / "manifest.json").is_file():
            core_build_present = True
            selected_build_rev = rev_clean
            char_files = _copy_tree_safe(build_dir, out / "character")
            fg_path = build_dir / "factory_gates.json"
            if fg_path.is_file():
                fg = json.loads(fg_path.read_text(encoding="utf-8"))
                core_gates = dict(fg.get("gates") or {})
            build_meta = proj.get("revisions", {}).get("builds", {}).get(rev_clean, {})
            bundle_rgba_sha256 = build_meta.get("bundle_rgba_sha256")

    # 2. Skills
    skill_set = load_skill_set(projects_root, cid)
    skill_val = validate_skill_set(projects_root, cid)
    skill_files: list[str] = []
    if (pdir / "skill_set.json").is_file():
        (out / "skills").mkdir(parents=True, exist_ok=True)
        shutil.copy2(pdir / "skill_set.json", out / "skills" / "skill_set.json")
        skill_files.append("skill_set.json")
    skill_files.extend(_copy_tree_safe(pdir / "skills", out / "skills" / "entries"))

    # 3. Effects / VFX / Projectile / Telegraph / Impact
    registry = load_component_registry(projects_root, cid)
    vfx_val = validate_vfx_components(projects_root, cid)
    effect_files: list[str] = []
    if (pdir / "component_registry.json").is_file():
        (out / "effects").mkdir(parents=True, exist_ok=True)
        shutil.copy2(pdir / "component_registry.json", out / "effects" / "component_registry.json")
        effect_files.append("component_registry.json")
    effect_files.extend(_copy_tree_safe(pdir / "effects", out / "effects" / "entries"))

    # 4. Boss phases
    phase_manifest = load_phase_manifest(projects_root, cid)
    phase_val = validate_phase_manifest(projects_root, cid)
    phase_files: list[str] = []
    if (pdir / "phase_manifest.json").is_file():
        (out / "phases").mkdir(parents=True, exist_ok=True)
        shutil.copy2(pdir / "phase_manifest.json", out / "phases" / "phase_manifest.json")
        phase_files.append("phase_manifest.json")
    phase_files.extend(_copy_tree_safe(pdir / "phases", out / "phases" / "entries"))

    # 5. Asset graph
    asset_graph = _build_asset_graph(
        cid,
        skill_set=skill_set,
        registry=registry,
        phase_manifest=phase_manifest,
        skill_val=skill_val,
        vfx_val=vfx_val,
        phase_val=phase_val,
    )
    atomic_write_json(out / "asset_graph.json", asset_graph, sort_keys=True)

    # 6. Decoded RGBA hashes for every raster PNG/JPEG/WEBP packaged
    decoded_rgba_hashes: dict[str, str] = {}
    for root, dirs, files in os.walk(out, followlinks=False):
        rpath = Path(root)
        dirs.sort()
        for fname in sorted(files):
            fpath = rpath / fname
            if fpath.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
                rel = fpath.relative_to(out).as_posix()
                digest = _decoded_rgba_sha256(fpath)
                if digest:
                    decoded_rgba_hashes[rel] = digest

    # 7. Decoupled honest gates
    gates: dict[str, Any] = {
        "core_build_present": core_build_present,
        "technical_pass": bool(core_gates.get("technical_pass", False)) if core_build_present else False,
        "skill_graph_valid": bool(skill_val["ok"]),
        "vfx_registry_valid": bool(vfx_val["ok"]),
        "phase_dag_valid": bool(phase_val["ok"]),
        BODY_VFX_ENGINE_VALIDATED_KEY: bool(vfx_val[BODY_VFX_ENGINE_VALIDATED_KEY]),
        BODY_VFX_REAL_ART_VALIDATED_KEY: bool(vfx_val[BODY_VFX_REAL_ART_VALIDATED_KEY]),
        "visual_reviewer_pass": bool(core_gates.get("visual_reviewer_pass", False)),
        "owner_approved": bool(proj.get("owner_approved", False)),
        "export_compatible": bool(core_gates.get("export_compatible", False)) if core_build_present else False,
        "game_integration_ready": False,
    }

    # Pre-compute manifest with final file count (+2 for unified_manifest.json & SHA256SUMS.txt)
    existing_files: list[str] = []
    for root, dirs, files in os.walk(out, followlinks=False):
        rpath = Path(root)
        dirs.sort()
        for fname in sorted(files):
            existing_files.append((rpath / fname).relative_to(out).as_posix())
    existing_files.sort()

    unified_manifest: dict[str, Any] = {
        "schema_version": UNIFIED_EXPORT_SCHEMA_VERSION,
        "character_id": cid,
        "tier": proj.get("tier"),
        "role": proj.get("role"),
        "profile": proj.get("profile"),
        "canonical_rev": canon_rev,
        "canonical_rev_hash": canon_hash,
        "build_rev": selected_build_rev if core_build_present else None,
        "bundle_rgba_sha256": bundle_rgba_sha256,
        "sections": {
            "character": {
                "present": core_build_present,
                "build_rev": selected_build_rev if core_build_present else None,
                "files_count": len(char_files),
            },
            "skills": {
                "present": bool(skill_set.get("skills")),
                "skills_count": len(skill_set.get("skills", {})),
                "stale_skills": skill_val.get("stale_skills", []),
                "files_count": len(skill_files),
            },
            "effects": {
                "present": bool(registry.get("components")),
                "components_count": len(registry.get("components", {})),
                "debug_preview_only": vfx_val.get("debug_preview_only_components", []),
                "files_count": len(effect_files),
            },
            "phases": {
                "present": bool(phase_manifest.get("phases")),
                "phases_count": len(phase_manifest.get("phases", {})),
                "stale_phases": phase_val.get("stale_phases", []),
                "files_count": len(phase_files),
            },
        },
        "asset_graph": {
            "ok": asset_graph["ok"],
            "nodes_count": asset_graph["nodes_count"],
            "edges_count": asset_graph["edges_count"],
            "errors": asset_graph["errors"],
            "warnings": asset_graph["warnings"],
            "path": "asset_graph.json",
        },
        "decoded_rgba_hashes": dict(sorted(decoded_rgba_hashes.items())),
        "gates": gates,
        "files_count": len(existing_files) + 1,  # includes unified_manifest.json
        "checksums_path": "SHA256SUMS.txt",
    }
    atomic_write_json(out / "unified_manifest.json", unified_manifest, sort_keys=True)

    # 8. Deterministic SHA256SUMS.txt (all files except SHA256SUMS.txt itself)
    all_rels: list[str] = []
    for root, dirs, files in os.walk(out, followlinks=False):
        rpath = Path(root)
        dirs.sort()
        for fname in sorted(files):
            rel = (rpath / fname).relative_to(out).as_posix()
            if rel != "SHA256SUMS.txt":
                all_rels.append(rel)
    all_rels.sort()
    lines = [f"{sha256_file(out / Path(*rel.split('/')))}  {rel}" for rel in all_rels]
    (out / "SHA256SUMS.txt").write_bytes(("\n".join(lines) + "\n").encode("utf-8"))

    return {
        "ok": asset_graph["ok"],
        "character_id": cid,
        "schema_version": UNIFIED_EXPORT_SCHEMA_VERSION,
        "manifest_path": "unified_manifest.json",
        "manifest_sha256": sha256_file(out / "unified_manifest.json"),
        "checksums_sha256": sha256_file(out / "SHA256SUMS.txt"),
        "files_count": len(all_rels),
        "decoded_rgba_count": len(decoded_rgba_hashes),
        "asset_graph_ok": asset_graph["ok"],
        "gates": gates,
    }
