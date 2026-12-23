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
from character_pixel.pipeline.extract_frames import ExtractionError, ExtractionResult, extract_frames
from character_pixel.pipeline.normalize import (
    NormalizationError,
    NormalizationResult,
    normalize_character_states,
)
from character_pixel.pipeline.preview_export import export_previews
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
        }
        if st.scale_override is not None:
            scale_overrides[st.name] = st.scale_override

    norm_res = normalize_character_states(
        extracted_frames,
        cell_size=cfg.cell,
        pivot=cfg.pivot,
        reference_state=cfg.scale_reference_state,
        target_body_width=cfg.target_body_width,
        canonical_image=canonical_img,
        safe_margin=cfg.safe_margin,
        scale_overrides=scale_overrides,
        pixel_profile=cfg.pixel_profile,
    )

    source_lineage: dict[str, Any] = {
        "origin": "owner_poc" if poc03_golden else cfg.origin,
        "inputs": lineage_inputs,
    }
    if reference_rel and reference_sha:
        source_lineage["reference_path"] = reference_rel
        source_lineage["reference_sha256"] = reference_sha
    if cfg.notes:
        source_lineage["notes"] = cfg.notes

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

    validation_dict: dict[str, Any] | None = None
    if validate_output:
        val_res = validate_bundle(
            pack_res.manifest_path,
            strict_pixel=cfg.pixel_profile,
            key_color=cfg.key_color,
        )
        validation_dict = val_res.to_dict()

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
        "key_color": cfg.key_color,
        "built_states": [st.name for st in selected_states],
        "skipped_optional_states": skipped_optional,
        "total_frames": pack_res.total_frames,
        "pages": pack_res.page_reports,
        "chroma_key": chroma_reports,
        "extraction": extraction_reports,
        "normalization": {
            "summary": norm_res.summary,
            "states": norm_res.qc_by_state,
        },
        "previews": preview_info,
        "validation": validation_dict,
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
    "chroma_key_image",
    "export_previews",
    "extract_frames",
    "normalize_character_states",
    "pack_atlas",
    "validate_bundle",
]
