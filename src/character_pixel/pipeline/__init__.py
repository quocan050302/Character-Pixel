"""Offline Character-Pixel build pipeline orchestration."""

from __future__ import annotations

import logging
import platform
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import PIL
from PIL import Image

from character_pixel import __version__
from character_pixel.config import (
    POC03_STATES,
    BuildConfig,
    ConfigError,
    StateConfig,
    atomic_write_bytes,
    atomic_write_json,
    load_build_config,
    resolve_contained_path,
    sha256_file,
    to_relative_posix,
)
from character_pixel.pipeline.atlas_pack import (
    PackError,
    PackResult,
    encode_deterministic_png,
    pack_atlas,
)
from character_pixel.pipeline.chroma_key import ChromaKeyResult, chroma_key_image
from character_pixel.pipeline.diff_report import compute_bundle_pixel_hashes, diff_bundles
from character_pixel.pipeline.extract_frames import ExtractionError, ExtractionResult, extract_frames
from character_pixel.pipeline.normalize import (
    NormalizationError,
    NormalizationResult,
    normalize_character_states,
)
from character_pixel.pipeline.preview_export import export_previews
from character_pixel.pipeline.profiles import check_manifest_against_profile, load_profile
from character_pixel.pipeline.validate import ValidationResult, validate_bundle

logger = logging.getLogger("character_pixel.pipeline")


class BuildError(RuntimeError):
    """Raised when an end-to-end character build fails."""


def build_character(
    config_path: Path | BuildConfig | None = None,
    out_dir: Path | None = None,
    *,
    config: Path | BuildConfig | None = None,
    output_dir: Path | None = None,
    overrides: dict[str, Any] | None = None,
    export_preview_artifacts: bool = True,
    poc03_golden: bool = False,
    validate_output: bool = True,
    baseline_diff_dir: Path | None = None,
    baseline_version: str = "baseline",
    candidate_version: str | None = None,
    manifest_schema_version: str | None = None,
    profile: str | None = None,
    owner_approved: bool | None = None,
) -> dict[str, Any]:
    """Run the full offline pipeline: chroma-key -> extract -> normalize -> pack -> preview -> validate."""
    cfg_input = config if config is not None else config_path
    if cfg_input is None:
        raise ConfigError("build_character requires config_path (or config)")
    dest_input = output_dir if output_dir is not None else out_dir
    if dest_input is None:
        raise ConfigError("build_character requires out_dir (or output_dir)")

    if isinstance(cfg_input, BuildConfig):
        cfg = cfg_input
    else:
        cfg = load_build_config(Path(cfg_input), overrides=overrides)

    out_dir = Path(dest_input).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    selected_states: list[StateConfig] = []
    skipped_optional: list[str] = []

    for st in cfg.states:
        if poc03_golden and st.name not in POC03_STATES:
            continue
        raw_path = resolve_contained_path(cfg.base_dir, st.source)
        if not raw_path.is_file():
            if st.optional and not poc03_golden:
                skipped_optional.append(st.name)
                logger.info("Skipping optional missing state '%s' (%s)", st.name, st.source)
                continue
            raise BuildError(f"Required raw sheet missing for state '{st.name}': {st.source}")
        selected_states.append(st)

    if not selected_states:
        raise BuildError(f"No available raw sprite sheets found for character '{cfg.id}'")

    # Load optional canonical sprite for scale lock & comparison
    canonical_img: Image.Image | None = None
    canonical_full: Path | None = None
    if cfg.canonical_path:
        cand = resolve_contained_path(cfg.base_dir, cfg.canonical_path)
        if cand.is_file():
            canonical_full = cand
            with Image.open(cand) as im:
                canonical_img = im.convert("RGBA")

    reference_rel: str | None = None
    reference_sha: str | None = None
    if cfg.reference_path:
        ref_full = resolve_contained_path(cfg.base_dir, cfg.reference_path)
        if ref_full.is_file():
            reference_rel = to_relative_posix(ref_full, cfg.base_dir)
            reference_sha = sha256_file(ref_full)
    elif canonical_full is not None:
        reference_rel = to_relative_posix(canonical_full, cfg.base_dir)
        reference_sha = sha256_file(canonical_full)

    extracted_frames: dict[str, list[Image.Image]] = {}
    chroma_reports: dict[str, dict[str, Any]] = {}
    extraction_reports: dict[str, dict[str, Any]] = {}
    state_meta: dict[str, dict[str, Any]] = {}
    scale_overrides: dict[str, float] = {}
    frame_scale_modes: dict[str, str] = {}
    frame_overrides: dict[str, dict[int, dict[str, Any]]] = {}
    vfx_separation_flags: dict[str, bool] = {}
    vfx_notes: dict[str, str] = {}
    lineage_inputs: list[dict[str, Any]] = []

    for st in selected_states:
        raw_path = resolve_contained_path(cfg.base_dir, st.source)
        raw_sha = sha256_file(raw_path)
        raw_rel = to_relative_posix(raw_path, cfg.base_dir)
        lineage_inputs.append({"path": raw_rel, "sha256": raw_sha, "state": st.name})

        key_hex = st.key_color or cfg.key_color
        logger.info("Processing state '%s' (%s, %dx%d)", st.name, raw_rel, st.rows, st.cols)

        with Image.open(raw_path) as raw_img:
            raw_img.load()
            key_res = chroma_key_image(
                raw_img,
                key_color=key_hex,
                component_mode=cfg.component_mode,
                hard_alpha=cfg.pixel_profile,
            )

        ext_res = extract_frames(
            key_res.image,
            rows=st.rows,
            cols=st.cols,
            expected_frames=st.expected_frames,
            row_splits=st.row_splits,
            col_splits=st.col_splits,
        )

        extracted_frames[st.name] = ext_res.frames
        chroma_reports[st.name] = key_res.stats
        extraction_reports[st.name] = ext_res.stats
        state_meta[st.name] = {
            "fps": st.fps,
            "loop": st.loop,
            "hold": st.hold,
            "events": st.events,
            "is_alias": st.is_alias,
            "alias_of": st.alias_of,
            "vfx_separation_required": st.vfx_separation_required,
            "vfx_note": st.vfx_note,
        }
        if st.scale_override is not None:
            scale_overrides[st.name] = st.scale_override
        if st.frame_scale_mode != "state":
            frame_scale_modes[st.name] = st.frame_scale_mode
        if st.frame_overrides:
            frame_overrides[st.name] = st.frame_overrides
        if st.vfx_separation_required:
            vfx_separation_flags[st.name] = True
        if st.vfx_note:
            vfx_notes[st.name] = st.vfx_note

    norm_res = normalize_character_states(
        extracted_frames,
        cell_size=cfg.cell,
        pivot=cfg.pivot,
        reference_state=cfg.scale_reference_state,
        target_body_width=cfg.target_body_width,
        canonical_image=canonical_img,
        safe_margin=cfg.safe_margin,
        scale_overrides=scale_overrides,
        frame_scale_modes=frame_scale_modes,
        frame_overrides=frame_overrides,
        vfx_separation_flags=vfx_separation_flags,
        vfx_notes=vfx_notes,
        max_body_scale_drift_pct=cfg.max_body_scale_drift_pct,
        max_body_drift_px=cfg.max_body_drift_px,
        max_foot_drift_px=cfg.max_foot_drift_px,
        pixel_profile=cfg.pixel_profile,
    )

    # Propagate detected VFX/airborne metadata into state_meta for v2 manifests
    for st_name, st_qc in norm_res.qc_by_state.items():
        if st_qc.get("vfx_separation_required"):
            state_meta[st_name]["vfx_separation_required"] = True
        if st_qc.get("airborne_frames"):
            state_meta[st_name]["airborne_frames"] = list(st_qc["airborne_frames"])
        offsets = {
            str(f["frame"]): f["anchor_offset_px"]
            for f in st_qc.get("frames", [])
            if f.get("anchor_offset_px") and f["anchor_offset_px"] != [0, 0]
        }
        if offsets:
            state_meta[st_name]["frame_offsets"] = offsets

    source_lineage: dict[str, Any] = {
        "origin": "owner_poc" if poc03_golden else cfg.origin,
        "inputs": lineage_inputs,
    }
    if reference_rel and reference_sha:
        source_lineage["reference_path"] = reference_rel
        source_lineage["reference_sha256"] = reference_sha
    if cfg.notes:
        source_lineage["notes"] = cfg.notes

    resolved_profile_name = profile if profile is not None else cfg.profile
    resolved_profile = load_profile(resolved_profile_name) if resolved_profile_name else None
    resolved_schema_ver = manifest_schema_version or cfg.manifest_schema_version
    resolved_owner_approved = bool(cfg.owner_approved if owner_approved is None else owner_approved)
    resolved_stem = cfg.identity.get("filename_stem") if cfg.identity else None

    pack_res = pack_atlas(
        character_id=cfg.id,
        state_frames=norm_res.frames_by_state,
        state_meta=state_meta,
        tier=cfg.tier,
        cell=cfg.cell,
        pivot=cfg.pivot,
        source_lineage=source_lineage,
        license_info=cfg.license,
        output_dir=out_dir,
        max_page_size=cfg.atlas_max_size,
        gutter=cfg.atlas_gutter,
        margin=cfg.atlas_margin,
        schema_version=resolved_schema_ver,
        filename_stem=resolved_stem,
        profile=resolved_profile.profile_id if resolved_profile else None,
        profile_version=resolved_profile.profile_version if resolved_profile else None,
        identity=cfg.identity or None,
        runtime_contract_status=resolved_profile.runtime_contract_status if resolved_profile else None,
        vfx_separation_required=bool(norm_res.summary.get("vfx_separation_required_states")),
        state_order=resolved_profile.row_order if resolved_profile else None,
    )

    canonical_bundle_rel: str | None = None
    if canonical_img is not None:
        canonical_bundle_rel = "previews/canonical.png"
        atomic_write_bytes(out_dir / canonical_bundle_rel, encode_deterministic_png(canonical_img))

    preview_info: dict[str, Any] | None = None
    if export_preview_artifacts:
        preview_info = export_previews(
            out_dir,
            pack_res.manifest,
            canonical_path=canonical_full,
        )
        if canonical_bundle_rel:
            preview_info["canonical_sprite"] = canonical_bundle_rel

    profile_check: dict[str, Any] | None = None
    if resolved_profile is not None:
        profile_check = check_manifest_against_profile(pack_res.manifest, resolved_profile)

    validation_dict: dict[str, Any] | None = None
    if validate_output:
        val_res = validate_bundle(
            pack_res.manifest_path,
            strict_pixel=cfg.pixel_profile,
            key_color=cfg.key_color,
            min_gutter_px=resolved_profile.min_gutter_px if resolved_profile else 1,
            allowed_events=resolved_profile.allowed_events if (resolved_profile and resolved_profile.allowed_events) else None,
            profile_check=profile_check,
            owner_approved=resolved_owner_approved,
        )
        validation_dict = val_res.to_dict()

    # Versioned decoded RGBA pixel hashes for deterministic regression tracking
    pixel_hashes = compute_bundle_pixel_hashes(
        out_dir,
        version_label=candidate_version or f"{cfg.id}_v{resolved_schema_ver}",
    )

    diff_report_info: dict[str, Any] | None = None
    if baseline_diff_dir is not None:
        diff_data = diff_bundles(
            Path(baseline_diff_dir),
            out_dir,
            baseline_version=baseline_version,
            candidate_version=candidate_version or f"{cfg.id}_v{resolved_schema_ver}",
        )
        diff_path = out_dir / "diff_report.json"
        atomic_write_json(diff_path, diff_data, sort_keys=True)
        diff_report_info = diff_data

    # Non-deterministic build telemetry lives strictly in build_report.json, NEVER manifest.json
    build_report: dict[str, Any] = {
        "tool": "character-pixel",
        "version": __version__,
        "built_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "environment": {
            "python": sys.version.split()[0],
            "pillow": PIL.__version__,
            "numpy": np.__version__,
            "platform": platform.system(),
        },
        "character_id": cfg.id,
        "tier": cfg.tier,
        "poc03_golden": poc03_golden,
        "profile": resolved_profile.profile_id if resolved_profile else None,
        "profile_check": profile_check,
        "key_color": cfg.key_color,
        "built_states": [st.name for st in selected_states],
        "skipped_optional_states": skipped_optional,
        "total_frames": pack_res.total_frames,
        "pages": pack_res.page_reports,
        "versioned_pixel_hashes": pixel_hashes,
        "chroma_key": chroma_reports,
        "extraction": extraction_reports,
        "normalization": {
            "summary": norm_res.summary,
            "states": norm_res.qc_by_state,
        },
        "previews": preview_info,
        "validation": validation_dict,
        "gates": validation_dict["gates"] if validation_dict is not None else None,
        "diff_report_present": diff_report_info is not None,
    }
    report_path = out_dir / "build_report.json"
    atomic_write_json(report_path, build_report, sort_keys=True)

    if validation_dict is not None and not validation_dict["ok"]:
        raise BuildError(
            f"Built bundle failed validation with {validation_dict['error_count']} error(s): "
            f"{validation_dict['errors'][0]['message']}"
        )

    return {
        "ok": True,
        "id": cfg.id,
        "tier": cfg.tier,
        "manifest_path": str(pack_res.manifest_path),
        "report_path": str(report_path),
        "built_states": [st.name for st in selected_states],
        "skipped_optional_states": skipped_optional,
        "total_frames": pack_res.total_frames,
        "pages_count": len(pack_res.page_reports),
        "validation": validation_dict,
        "gates": validation_dict["gates"] if validation_dict is not None else None,
        "bundle_rgba_sha256": pixel_hashes["bundle_rgba_sha256"],
    }


__all__ = [
    "BuildError",
    "ChromaKeyResult",
    "ConfigError",
    "ExtractionError",
    "ExtractionResult",
    "NormalizationError",
    "NormalizationResult",
    "PackError",
    "PackResult",
    "ValidationResult",
    "build_character",
    "check_manifest_against_profile",
    "chroma_key_image",
    "compute_bundle_pixel_hashes",
    "diff_bundles",
    "export_previews",
    "extract_frames",
    "load_profile",
    "normalize_character_states",
    "pack_atlas",
    "validate_bundle",
]
