"""Glue helpers to build and export factory projects reusing existing pipeline & exporters."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from character_pixel.config import (
    BuildConfig,
    StateConfig,
    atomic_write_json,
    sha256_file,
    to_relative_posix,
)
from character_pixel.exporters import export_bundle
from character_pixel.factory.planner import load_animation_plan
from character_pixel.factory.project import load_project, project_dir_for, save_project
from character_pixel.factory.qc_repair import evaluate_gates, run_project_qc
from character_pixel.factory.security import (
    FactoryError,
    next_revision_id,
    resolve_safe_path,
    validate_revision_id,
)
from character_pixel.factory.vfx import (
    build_layer_metadata,
    evaluate_vfx_flags,
    export_review_package,
    verify_atlas_roundtrip,
)
from character_pixel.pipeline import build_character


def compute_preview_cache_key(
    *,
    character_id: str,
    build_rev: str,
    canonical_rev: str | None,
    manifest_sha256: str,
    bundle_rgba_sha256: str,
    profile: str,
) -> str:
    """Deterministic preview cache key binding revision, canonical/asset hashes, and profile."""
    payload = {
        "build_rev": build_rev,
        "bundle_rgba_sha256": bundle_rgba_sha256,
        "canonical_rev": canonical_rev or "",
        "character_id": character_id,
        "manifest_sha256": manifest_sha256,
        "profile": profile,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return f"prv_{hashlib.sha256(encoded).hexdigest()[:20]}"


def build_project(
    projects_root: Path,
    character_id: str,
    *,
    build_rev: str | None = None,
    profile_override: str | None = None,
    schema_version: str = "2.0.0",
    export_previews_flag: bool = True,
    validate_output: bool = True,
    run_raw_qc: bool = True,
) -> dict[str, Any]:
    """Build a factory project into builds/<rev>/ reusing the deterministic offline pipeline."""
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    plan = load_animation_plan(projects_root, character_id)
    raw_revs = proj.get("revisions", {}).get("raw", {})
    build_revs = proj.setdefault("revisions", {}).setdefault("builds", {})

    resolved_build_rev = validate_revision_id(build_rev) if build_rev else next_revision_id(list(build_revs.keys()))
    out_dir = resolve_safe_path(pdir, f"builds/{resolved_build_rev}")
    out_dir.mkdir(parents=True, exist_ok=True)

    states_cfg: list[StateConfig] = []
    canonical_rev = proj.get("current_canonical_rev")
    canonical_rel: str | None = None
    if canonical_rev:
        cmeta = proj.get("revisions", {}).get("canonical", {}).get(canonical_rev)
        if cmeta:
            canonical_rel = str(cmeta["path"])

    ref_info = proj.get("inputs", {}).get("reference", {})
    ref_rel = ref_info.get("reference_path")

    for st_name in plan.get("state_order", sorted(plan.get("states", {}).keys())):
        st_plan = plan["states"][st_name]
        st_revs = raw_revs.get(st_name, {})
        if not st_revs:
            if st_plan.get("optional"):
                continue
            raise FactoryError("MISSING_RAW_STATE", f"Raw sheet missing for required state '{st_name}'")
        chosen_rev = st_plan.get("raw_rev") or max(st_revs.keys())
        if chosen_rev not in st_revs:
            chosen_rev = max(st_revs.keys())
        entry = st_revs[chosen_rev]

        # Enforce revision lock: refuse silently mixing stale canonical revisions
        if (
            canonical_rev
            and entry.get("canonical_rev")
            and entry.get("canonical_rev") != canonical_rev
        ):
            raise FactoryError(
                "STALE_CANONICAL_REVISION",
                (
                    f"State '{st_name}' ({chosen_rev}) was generated for canonical "
                    f"'{entry.get('canonical_rev')}', not active '{canonical_rev}'."
                ),
            )

        states_cfg.append(
            StateConfig(
                name=st_name,
                source=str(entry["path"]),
                rows=int(st_plan["rows"]),
                cols=int(st_plan["cols"]),
                expected_frames=int(st_plan["frames"]),
                fps=float(st_plan["fps"]),
                loop=bool(st_plan.get("loop", False)),
                hold=bool(st_plan.get("hold", False)),
                events=list(st_plan.get("events", [])),
                optional=bool(st_plan.get("optional", False)),
            )
        )

    if not states_cfg:
        raise FactoryError("NO_STATES_TO_BUILD", f"No raw states ready to build for '{character_id}'")

    anchor = proj.get("body_anchor", {})
    pivot = (int(proj["pivot"][0]), int(proj["pivot"][1]))
    cell = (int(proj["cell"][0]), int(proj["cell"][1]))
    target_profile = profile_override or proj["profile"]

    cfg = BuildConfig(
        id=character_id,
        tier=proj["tier"],
        cell=cell,
        pivot=pivot,
        key_color=proj["key_color"],
        safe_margin=int(anchor.get("safe_margin", 4)),
        target_body_width=anchor.get("target_body_width"),
        reference_path=ref_rel,
        canonical_path=canonical_rel,
        origin="factory_build",
        license=proj.get("license", {"code": "MIT", "assets": "OWNER-RIGHTS-RESERVED"}),
        notes=proj.get("notes"),
        states=states_cfg,
        base_dir=pdir,
        profile=target_profile,
        manifest_schema_version=schema_version,
        owner_approved=bool(proj.get("owner_approved", False)),
    )

    build_res = build_character(
        config=cfg,
        output_dir=out_dir,
        export_preview_artifacts=export_previews_flag,
        validate_output=validate_output,
        profile=target_profile,
        manifest_schema_version=schema_version,
        owner_approved=bool(proj.get("owner_approved", False)),
    )

    report = json.loads((out_dir / "build_report.json").read_text(encoding="utf-8"))
    manifest_data = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    vfx_flags = evaluate_vfx_flags(report.get("normalization", {}))
    layers_meta = build_layer_metadata(
        manifest_data,
        vfx_flagged_states=vfx_flags.get("flagged_states", []),
    )
    atomic_write_json(out_dir / "layers.json", layers_meta, sort_keys=True)
    roundtrip = verify_atlas_roundtrip(out_dir)
    qc_report = run_project_qc(projects_root, character_id) if run_raw_qc else None

    val_gates = build_res.get("gates") or {}
    rev_decisions_path = pdir / "reviews" / "decisions.json"
    visual_pass = False
    if rev_decisions_path.is_file():
        dec = json.loads(rev_decisions_path.read_text(encoding="utf-8"))
        visual_pass = bool(dec.get("latest", {}).get("visual_reviewer_pass", False))

    gates = evaluate_gates(
        technical_pass=bool(val_gates.get("technical_export_valid", build_res.get("ok"))) and bool(roundtrip["ok"]),
        visual_reviewer_pass=visual_pass,
        owner_approved=bool(proj.get("owner_approved", False)),
        export_compatible=bool(val_gates.get("contract_compatible", False)),
        block_reasons=list(val_gates.get("block_reasons", [])) + list(vfx_flags.get("flags", [])),
    )

    prev_rev = proj.get("current_build_rev")
    if export_previews_flag and prev_rev and prev_rev != resolved_build_rev:
        prev_bundle = pdir / "builds" / prev_rev
        if prev_bundle.is_dir():
            can_full = resolve_safe_path(pdir, canonical_rel) if canonical_rel else None
            export_review_package(out_dir, canonical_path=can_full, previous_bundle_dir=prev_bundle)

    manifest_sha = sha256_file(out_dir / "manifest.json")
    preview_cache_key = compute_preview_cache_key(
        character_id=character_id,
        build_rev=resolved_build_rev,
        canonical_rev=canonical_rev,
        manifest_sha256=manifest_sha,
        bundle_rgba_sha256=build_res["bundle_rgba_sha256"],
        profile=target_profile,
    )
    if export_previews_flag:
        atomic_write_json(
            out_dir / "previews" / "cache_key.json",
            {
                "preview_cache_key": preview_cache_key,
                "character_id": character_id,
                "build_rev": resolved_build_rev,
                "canonical_rev": canonical_rev,
                "profile": target_profile,
                "manifest_sha256": manifest_sha,
                "bundle_rgba_sha256": build_res["bundle_rgba_sha256"],
            },
            sort_keys=True,
        )
    rel_bundle = to_relative_posix(out_dir, pdir)
    build_meta = {
        "revision": resolved_build_rev,
        "path": rel_bundle,
        "manifest_path": f"{rel_bundle}/manifest.json",
        "manifest_sha256": manifest_sha,
        "bundle_rgba_sha256": build_res["bundle_rgba_sha256"],
        "preview_cache_key": preview_cache_key,
        "profile": target_profile,
        "canonical_rev": canonical_rev,
        "total_frames": build_res["total_frames"],
        "pages_count": build_res["pages_count"],
        "built_states": build_res["built_states"],
        "vfx": vfx_flags,
        "layers_path": f"{rel_bundle}/layers.json",
        "atlas_roundtrip": {
            "ok": roundtrip["ok"],
            "frames_verified": roundtrip["frames_verified"],
            "errors_count": roundtrip["errors_count"],
        },
        "gates": gates,
    }
    build_revs[resolved_build_rev] = build_meta
    proj["current_build_rev"] = resolved_build_rev
    proj["status"] = "TECHNICAL_PASS" if gates["technical_pass"] else "NEEDS_REPAIR"
    proj.setdefault("releases", []).append(
        {"action": "build", "revision": resolved_build_rev, "manifest_sha256": manifest_sha}
    )
    save_project(projects_root, proj)
    atomic_write_json(
        out_dir / "factory_gates.json",
        {
            "gates": gates,
            "preview_cache_key": preview_cache_key,
            "vfx": vfx_flags,
            "atlas_roundtrip": {
                "ok": roundtrip["ok"],
                "frames_verified": roundtrip["frames_verified"],
                "errors_count": roundtrip["errors_count"],
            },
        },
        sort_keys=True,
    )

    return {
        "ok": True,
        "character_id": character_id,
        "build_rev": resolved_build_rev,
        "bundle_dir": rel_bundle,
        "manifest_sha256": manifest_sha,
        "bundle_rgba_sha256": build_res["bundle_rgba_sha256"],
        "preview_cache_key": preview_cache_key,
        "total_frames": build_res["total_frames"],
        "pages_count": build_res["pages_count"],
        "vfx": vfx_flags,
        "atlas_roundtrip": {
            "ok": roundtrip["ok"],
            "frames_verified": roundtrip["frames_verified"],
            "errors_count": roundtrip["errors_count"],
        },
        "qc_overall_status": qc_report["overall_status"] if qc_report else None,
        "gates": gates,
    }


def export_project(
    projects_root: Path,
    character_id: str,
    *,
    target: str,
    output_dir: Path,
    build_rev: str | None = None,
    allow_aliases: bool = False,
    allow_overwrite: bool = False,
) -> dict[str, Any]:
    """Export a built project revision to 'generic' or 'roblox' target format."""
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    rev = validate_revision_id(build_rev or str(proj.get("current_build_rev") or ""))
    bundle_dir = resolve_safe_path(pdir, f"builds/{rev}")
    if not (bundle_dir / "manifest.json").is_file():
        raise FactoryError("BUILD_MANIFEST_MISSING", f"manifest.json not found for build '{rev}'")

    out_dir = Path(output_dir).resolve()
    res = export_bundle(
        bundle_dir=bundle_dir,
        target=target,
        out_dir=out_dir,
        allow_aliases=allow_aliases,
        allow_overwrite=allow_overwrite,
    )
    return {
        "ok": True,
        "character_id": character_id,
        "build_rev": rev,
        "target": target,
        "result": res,
    }
