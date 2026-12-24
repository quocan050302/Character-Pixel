"""Deterministic row-major multi-page atlas packer and schema-compliant manifest writer."""

from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image

from character_pixel import CANONICAL_STATE_ORDER, SCHEMA_VERSION, STANDARD_ATLAS_MAX_SIZE
from character_pixel.config import (
    ConfigError,
    atomic_write_bytes,
    atomic_write_json,
    is_valid_snake_case,
    sha256_bytes,
)


class PackError(ValueError):
    """Raised when atlas packing violates page size or contract constraints."""


@dataclass
class PackResult:
    manifest: dict[str, Any]
    manifest_path: Path
    page_reports: list[dict[str, Any]]
    frame_files: dict[str, list[str]]
    total_frames: int


def encode_deterministic_png(image: Image.Image) -> bytes:
    """Encode an RGBA image to PNG bytes deterministically (zero timestamps/metadata)."""
    rgba = image.convert("RGBA")
    buf = io.BytesIO()
    rgba.save(buf, format="PNG", compress_level=9, optimize=False)
    return buf.getvalue()


def page_filename(filename_stem: str, page_index: int) -> str:
    if page_index == 0:
        return f"{filename_stem}.png"
    return f"{filename_stem}_{page_index}.png"


def pack_atlas(
    character_id: str,
    state_frames: dict[str, list[Image.Image]],
    state_meta: dict[str, dict[str, Any]],
    *,
    tier: str,
    cell: tuple[int, int],
    pivot: tuple[int, int],
    source_lineage: dict[str, Any],
    license_info: dict[str, Any] | str,
    output_dir: Path,
    max_page_size: tuple[int, int] = STANDARD_ATLAS_MAX_SIZE,
    gutter: int = 2,
    margin: int = 2,
    schema_version: str = SCHEMA_VERSION,
    filename_stem: str | None = None,
    profile: str | None = None,
    profile_version: str | None = None,
    identity: dict[str, str] | None = None,
    gates: dict[str, Any] | None = None,
    runtime_contract_status: str | None = None,
    vfx_separation_required: bool | None = None,
    event_cues: list[dict[str, Any]] | None = None,
    state_order: list[str] | tuple[str, ...] | None = None,
) -> PackResult:
    """Pack normalized frames deterministically across 1024x1024 RGBA PNG pages.

    For 192x192 cells with gutter=2, margin=2 on 1024x1024 pages:
    5x5 = 25 cells per page -> 63 frames pack cleanly into 3 pages:
    <id>.png, <id>_1.png, <id>_2.png.
    """
    if not is_valid_snake_case(character_id):
        raise ConfigError(f"Character ID must be ASCII snake_case: {character_id!r}")

    stem = filename_stem or character_id
    if not is_valid_snake_case(stem):
        raise ConfigError(f"Filename stem must be ASCII snake_case: {stem!r}")

    cell_w, cell_h = int(cell[0]), int(cell[1])
    page_w, page_h = int(max_page_size[0]), int(max_page_size[1])
    if page_w > 1024 or page_h > 1024 or page_w < cell_w or page_h < cell_h:
        raise PackError(f"Invalid atlas page size {page_w}x{page_h} for cell {cell_w}x{cell_h}")
    if gutter < 0 or margin < 0:
        raise PackError(f"Atlas gutter ({gutter}) and margin ({margin}) must be >= 0")

    cols = (page_w - 2 * margin + gutter) // (cell_w + gutter)
    rows = (page_h - 2 * margin + gutter) // (cell_h + gutter)
    if cols < 1 or rows < 1:
        raise PackError(
            f"Cell {cell_w}x{cell_h} with gutter={gutter}, margin={margin} does not fit in {page_w}x{page_h}"
        )
    cells_per_page = cols * rows

    out_dir = output_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    # Profile-defined row order or canonical state order first, then custom states sorted ASCII
    base_order = state_order if state_order is not None else CANONICAL_STATE_ORDER
    ordered_states = [s for s in base_order if s in state_frames]
    ordered_states.extend(sorted(s for s in state_frames if s not in base_order))
    if not ordered_states:
        raise PackError("No states to pack")

    # Flatten ordered frames with state assignment
    flat_slots: list[tuple[str, int, Image.Image]] = []
    for st_name in ordered_states:
        frames = state_frames[st_name]
        if not frames:
            raise PackError(f"State '{st_name}' has zero frames")
        for idx, img in enumerate(frames):
            if img.size != (cell_w, cell_h):
                raise PackError(
                    f"Frame {st_name}[{idx}] has size {img.size}, expected {(cell_w, cell_h)}"
                )
            flat_slots.append((st_name, idx, img))

    total_frames = len(flat_slots)
    page_count = (total_frames + cells_per_page - 1) // cells_per_page
    pages_img = [Image.new("RGBA", (page_w, page_h), (0, 0, 0, 0)) for _ in range(page_count)]

    state_rects: dict[str, list[list[int]]] = {s: [] for s in ordered_states}
    frame_files: dict[str, list[str]] = {s: [] for s in ordered_states}
    page_cell_counts = [0 for _ in range(page_count)]

    for global_idx, (st_name, frame_idx, img) in enumerate(flat_slots):
        page_idx = global_idx // cells_per_page
        slot_in_page = global_idx % cells_per_page
        row = slot_in_page // cols
        col = slot_in_page % cols
        x = margin + col * (cell_w + gutter)
        y = margin + row * (cell_h + gutter)

        if x + cell_w > page_w or y + cell_h > page_h:
            raise PackError(f"Packed rect ({x},{y},{cell_w},{cell_h}) exceeds page {page_w}x{page_h}")

        pages_img[page_idx].paste(img, (x, y))
        page_cell_counts[page_idx] += 1
        state_rects[st_name].append([x, y, cell_w, cell_h, page_idx])

        # Write deterministic standalone frame PNG
        rel_frame = f"frames/{st_name}/{st_name}_{frame_idx + 1:02d}.png"
        atomic_write_bytes(out_dir / rel_frame, encode_deterministic_png(img))
        frame_files[st_name].append(rel_frame)

    manifest_pages: list[dict[str, Any]] = []
    page_reports: list[dict[str, Any]] = []

    for page_idx, page_img in enumerate(pages_img):
        fname = page_filename(stem, page_idx)
        png_bytes = encode_deterministic_png(page_img)
        file_sha = sha256_bytes(png_bytes)
        pixel_sha = sha256_bytes(page_img.convert("RGBA").tobytes())
        atomic_write_bytes(out_dir / fname, png_bytes)

        manifest_pages.append(
            {
                "height": page_h,
                "index": page_idx,
                "path": fname,
                "sha256": file_sha,
                "width": page_w,
            }
        )
        page_reports.append(
            {
                "index": page_idx,
                "path": fname,
                "width": page_w,
                "height": page_h,
                "cells_used": page_cell_counts[page_idx],
                "cells_capacity": cells_per_page,
                "bytes": len(png_bytes),
                "sha256": file_sha,
                "pixel_sha256": pixel_sha,
            }
        )

    schema_major = str(schema_version).split(".", 1)[0]
    manifest_states: dict[str, dict[str, Any]] = {}
    for st_name in ordered_states:
        meta = state_meta[st_name]
        events = [
            {"frame": int(ev["frame"]), "name": str(ev["name"])}
            for ev in sorted(meta.get("events", []), key=lambda e: (int(e["frame"]), str(e["name"])))
        ]
        st_entry: dict[str, Any] = {
            "events": events,
            "fps": meta["fps"],
            "frames": state_rects[st_name],
            "hold": bool(meta.get("hold", False)),
            "loop": bool(meta.get("loop", False)),
        }
        if meta.get("is_alias"):
            st_entry["is_alias"] = True
        if meta.get("alias_of"):
            st_entry["alias_of"] = str(meta["alias_of"])
        if schema_major == "2":
            if meta.get("vfx_separation_required"):
                st_entry["vfx_separation_required"] = True
            if meta.get("vfx_note"):
                st_entry["vfx_note"] = str(meta["vfx_note"])
            if meta.get("airborne_frames"):
                st_entry["airborne_frames"] = [int(i) for i in meta["airborne_frames"]]
            if meta.get("frame_offsets"):
                st_entry["frame_offsets"] = {
                    str(k): [int(v[0]), int(v[1])] for k, v in sorted(meta["frame_offsets"].items())
                }
            if meta.get("event_cues"):
                st_entry["event_cues"] = list(meta["event_cues"])
        manifest_states[st_name] = st_entry

    # Clean deterministic source_lineage strictly matching manifest schema
    clean_lineage: dict[str, Any] = {
        "inputs": sorted(
            [
                {
                    k: v
                    for k, v in item.items()
                    if k in ("state", "path", "sha256") and v is not None
                }
                for item in source_lineage.get("inputs", [])
            ],
            key=lambda x: (str(x.get("state", "")), str(x.get("path", ""))),
        ),
        "origin": str(source_lineage.get("origin", "local_import")),
    }
    if source_lineage.get("reference_path"):
        clean_lineage["reference_path"] = str(source_lineage["reference_path"])
    if source_lineage.get("reference_sha256"):
        clean_lineage["reference_sha256"] = str(source_lineage["reference_sha256"])
    if source_lineage.get("notes"):
        clean_lineage["notes"] = str(source_lineage["notes"])

    # Strictly schema-compliant manifest (NO timestamps, NO absolute paths, additionalProperties=false)
    manifest: dict[str, Any] = {
        "cell": [cell_w, cell_h],
        "id": character_id,
        "license": license_info,
        "pages": manifest_pages,
        "pivot": [int(pivot[0]), int(pivot[1])],
        "schema_version": str(schema_version),
        "source_lineage": clean_lineage,
        "states": manifest_states,
        "tier": tier,
    }
    if schema_major == "2":
        if profile:
            manifest["profile"] = str(profile)
        if profile_version:
            manifest["profile_version"] = str(profile_version)
        if identity:
            manifest["identity"] = dict(identity)
        if gates is not None:
            manifest["gates"] = dict(gates)
        if runtime_contract_status:
            manifest["runtime_contract_status"] = str(runtime_contract_status)
        if vfx_separation_required is not None:
            manifest["vfx_separation_required"] = bool(vfx_separation_required)
        if event_cues is not None:
            manifest["event_cues"] = list(event_cues)

    manifest_path = out_dir / "manifest.json"
    atomic_write_json(manifest_path, manifest, sort_keys=True)

    return PackResult(
        manifest=manifest,
        manifest_path=manifest_path,
        page_reports=page_reports,
        frame_files=frame_files,
        total_frames=total_frames,
    )
