"""R5+R6: First-class VFX, projectile, trail, impact, and telegraph components, role-aware normalization & compositor."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

from character_pixel.config import (
    atomic_write_bytes,
    atomic_write_json,
    normalize_hex_color,
    parse_hex_color,
    parse_json_strict,
    sha256_bytes,
    sha256_file,
)
from character_pixel.factory.playback_contract import resolve_frame_index_exact
from character_pixel.factory.project import load_project, project_dir_for
from character_pixel.factory.security import (
    FactoryError,
    next_revision_id,
    resolve_safe_path,
    validate_character_id,
    validate_image_file,
    validate_revision_id,
)
from character_pixel.pipeline.atlas_pack import encode_deterministic_png
from character_pixel.pipeline.chroma_key import (
    _classify_key_channel,
    chroma_key_image,
    compute_residual_chroma_mask,
    connected_components_mask,
)
from character_pixel.pipeline.extract_frames import ExtractionError, extract_frames

COMPONENT_REGISTRY_SCHEMA_VERSION = "1.0.0"
COMPONENT_KINDS: tuple[str, ...] = ("vfx", "projectile", "trail", "impact", "telegraph")
TELEGRAPH_SHAPES: tuple[str, ...] = ("circle", "cone", "rect", "line", "ring")

BODY_VFX_ENGINE_VALIDATED_KEY = "BODY_VFX_ENGINE_VALIDATED"
BODY_VFX_REAL_ART_VALIDATED_KEY = "BODY_VFX_REAL_ART_VALIDATED"

PROCESSING_VERSION = "cp052_norm_v1"
MAX_OPAQUE_KEY_RATIO = 0.02
KEY_CONFLICT_BORDER_THRESHOLD = 0.25
DEFAULT_MAX_ATLAS_PAGE = (1024, 1024)
BEHIND_LAYER_NAMES: frozenset[str] = frozenset({"behind", "background", "back", "under", "ground_fx"})
_DEBUG_SOURCE_KINDS: frozenset[str] = frozenset(
    {"debug_metadata", "placeholder", "synthetic_debug", "synthetic", "fixture", "mock", "fake"}
)


def _rgba_sha256(img: Image.Image) -> str:
    arr = np.array(img.convert("RGBA"), dtype=np.uint8)
    return hashlib.sha256(arr.tobytes()).hexdigest()


def _registry_path(pdir: Path) -> Path:
    return resolve_safe_path(pdir, "component_registry.json")


def _active_canonical(proj: dict[str, Any]) -> tuple[str | None, str | None]:
    canon_rev = proj.get("current_canonical_rev")
    canon_hash = None
    if canon_rev:
        meta = proj.get("revisions", {}).get("canonical", {}).get(canon_rev)
        if isinstance(meta, dict):
            canon_hash = meta.get("sha256")
    return canon_rev, canon_hash


def _is_finite_nonneg(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    f = float(value)
    return math.isfinite(f) and f >= 0.0


def _is_finite_num(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value))


def parse_grid_spec(grid: Any) -> tuple[int, int]:
    """Parse explicit grid spec as (rows, cols). Accepts [rows, cols], (rows, cols), or 'ROWSxCOLS'."""
    if isinstance(grid, str):
        cleaned = grid.strip().lower().replace("×", "x").replace(",", "x")
        parts = cleaned.split("x")
        if len(parts) != 2:
            raise FactoryError("INVALID_GRID_SPEC", f"Grid must be ROWSxCOLS, got {grid!r}")
        try:
            rows, cols = int(parts[0].strip()), int(parts[1].strip())
        except ValueError as exc:
            raise FactoryError("INVALID_GRID_SPEC", f"Grid dimensions must be integers: {grid!r}") from exc
    elif isinstance(grid, (list, tuple)) and len(grid) == 2:
        if isinstance(grid[0], bool) or isinstance(grid[1], bool):
            raise FactoryError("INVALID_GRID_SPEC", f"Grid dimensions must be integers: {grid!r}")
        try:
            rows, cols = int(grid[0]), int(grid[1])
        except (TypeError, ValueError) as exc:
            raise FactoryError("INVALID_GRID_SPEC", f"Grid dimensions must be integers: {grid!r}") from exc
    else:
        raise FactoryError("INVALID_GRID_SPEC", f"Grid must be [rows, cols] or 'ROWSxCOLS', got {grid!r}")
    if rows < 1 or cols < 1:
        raise FactoryError("INVALID_GRID_SPEC", f"Grid rows and cols must be >= 1, got {rows}x{cols}")
    return (rows, cols)


def _compute_key_match_mask(
    rgb: np.ndarray,
    key_rgb: tuple[int, int, int],
    *,
    tolerance: int = 80,
    chroma_margin: int = 40,
) -> np.ndarray:
    """Boolean mask of RGB pixels matching the chroma key color (JPEG-compression aware)."""
    rgb32 = rgb.astype(np.int32)
    diff = rgb32 - np.array(key_rgb, dtype=np.int32)
    dist_sq = np.sum(diff * diff, axis=2)
    dom = _classify_key_channel(key_rgb)
    if dom is not None:
        other_idx = [i for i in range(3) if i != dom]
        dom_ch = rgb32[:, :, dom]
        other_max = np.maximum(rgb32[:, :, other_idx[0]], rgb32[:, :, other_idx[1]])
        other_min = np.minimum(rgb32[:, :, other_idx[0]], rgb32[:, :, other_idx[1]])
        dominance = dom_ch - other_max
        return (dist_sq <= tolerance * tolerance) | (
            (dom_ch >= 115) & (dominance >= chroma_margin) & (other_min <= 170)
        )
    return dist_sq <= tolerance * tolerance


def compute_border_key_ratio(
    image: Image.Image,
    key_color: str,
    *,
    tolerance: int = 80,
    chroma_margin: int = 40,
) -> float:
    """Compute fraction of outer 1px border pixels matching the declared key color."""
    key_rgb = parse_hex_color(normalize_hex_color(key_color))
    rgb = np.array(image.convert("RGB"), dtype=np.uint8)
    h, w, _ = rgb.shape
    if h == 0 or w == 0:
        return 0.0
    mask = _compute_key_match_mask(rgb, key_rgb, tolerance=tolerance, chroma_margin=chroma_margin)
    if h == 1 or w == 1:
        return float(mask.mean())
    border = np.concatenate([mask[0, :], mask[-1, :], mask[1:-1, 0], mask[1:-1, -1]])
    return float(border.mean()) if border.size > 0 else 0.0


def detect_key_color_conflict(
    image: Image.Image,
    key_color: str,
    *,
    tolerance: int = 80,
    chroma_margin: int = 40,
    border_threshold: float = KEY_CONFLICT_BORDER_THRESHOLD,
) -> dict[str, Any]:
    """Detect whether an RGB/opaque sheet lacks the declared chroma key on its border.

    Prevents silently erasing legitimate green foreground pixels when the background is NOT green
    or flagging misconfigured key colors.
    """
    key_hex = normalize_hex_color(key_color)
    has_alpha_channel = ("A" in image.getbands()) or ("transparency" in image.info)
    rgba = np.array(image.convert("RGBA"), dtype=np.uint8)
    had_true_alpha = bool(has_alpha_channel and np.any(rgba[:, :, 3] < 255))
    if had_true_alpha:
        return {
            "had_true_alpha": True,
            "key_color": key_hex,
            "border_key_ratio": 0.0,
            "key_conflict_detected": False,
            "reason": "true_alpha_present",
        }
    border_ratio = compute_border_key_ratio(image, key_hex, tolerance=tolerance, chroma_margin=chroma_margin)
    conflict = border_ratio < border_threshold
    return {
        "had_true_alpha": False,
        "key_color": key_hex,
        "border_key_ratio": round(border_ratio, 6),
        "key_conflict_detected": bool(conflict),
        "reason": "border_not_key_color" if conflict else "border_matches_key",
    }


def compute_opaque_key_ratio(
    image: Image.Image,
    key_color: str = "#00FF00",
    *,
    alpha_threshold: int = 32,
) -> dict[str, Any]:
    """Measure opaque pixels that still strongly resemble the chroma key color."""
    key_hex = normalize_hex_color(key_color)
    key_rgb = parse_hex_color(key_hex)
    rgba = np.array(image.convert("RGBA"), dtype=np.uint8)
    opaque_mask = rgba[:, :, 3] > int(alpha_threshold)
    opaque_pixels = int(opaque_mask.sum())
    if opaque_pixels == 0:
        return {
            "key_color": key_hex,
            "opaque_pixels": 0,
            "opaque_key_pixels": 0,
            "opaque_key_ratio": 0.0,
        }
    # Use core residual chroma mask (works for both single-channel and arbitrary keys)
    res_mask = compute_residual_chroma_mask(rgba, key_rgb) & opaque_mask
    key_pixels = int(res_mask.sum())
    return {
        "key_color": key_hex,
        "opaque_pixels": opaque_pixels,
        "opaque_key_pixels": key_pixels,
        "opaque_key_ratio": round(key_pixels / float(opaque_pixels), 6),
    }


def compute_frame_qa_metrics(
    frame_rgba: Image.Image,
    *,
    key_color: str = "#00FF00",
    edge_margin: int = 1,
    empty_allowed: bool = False,
    allow_key_foreground: bool = False,
) -> dict[str, Any]:
    """Compute FRAME_NORMALIZATION_QA metrics for a single RGBA frame."""
    rgba = np.array(frame_rgba.convert("RGBA"), dtype=np.uint8)
    h, w, _ = rgba.shape
    total = int(h * w)
    fg = rgba[:, :, 3] > 0
    fg_pixels = int(fg.sum())
    semi_alpha = int(((rgba[:, :, 3] > 0) & (rgba[:, :, 3] < 255)).sum())
    key_stats = compute_opaque_key_ratio(frame_rgba, key_color)
    _, comp_count, _ = connected_components_mask(fg)

    m = max(1, int(edge_margin))
    if fg_pixels > 0:
        touch_top = bool(np.any(fg[:m, :]))
        touch_bottom = bool(np.any(fg[max(0, h - m) :, :]))
        touch_left = bool(np.any(fg[:, :m]))
        touch_right = bool(np.any(fg[:, max(0, w - m) :]))
    else:
        touch_top = touch_bottom = touch_left = touch_right = False

    opaque_key_ratio = 0.0 if allow_key_foreground else float(key_stats["opaque_key_ratio"])
    return {
        "width": int(w),
        "height": int(h),
        "total_pixels": total,
        "foreground_pixels": fg_pixels,
        "semi_alpha_pixels": semi_alpha,
        "alpha_coverage": round(fg_pixels / float(total), 6) if total > 0 else 0.0,
        "foreground_ratio": round(fg_pixels / float(total), 6) if total > 0 else 0.0,
        "opaque_key_pixels": int(key_stats["opaque_key_pixels"]),
        "opaque_key_ratio": round(opaque_key_ratio, 6),
        "raw_opaque_key_ratio": float(key_stats["opaque_key_ratio"]),
        "edge_touch": {
            "top": touch_top,
            "bottom": touch_bottom,
            "left": touch_left,
            "right": touch_right,
            "any": bool(touch_top or touch_bottom or touch_left or touch_right),
        },
        "component_count": int(comp_count),
        "is_empty": fg_pixels == 0,
        "empty_allowed": bool(empty_allowed),
        "decoded_rgba_hash": hashlib.sha256(rgba.tobytes()).hexdigest(),
    }


def _apply_effect_glow_despill(
    rgba_img: Image.Image,
    key_rgb: tuple[int, int, int],
    *,
    had_true_alpha: bool,
) -> Image.Image:
    """Gentle edge spill suppression for effect sheets without erasing legitimate glow/sparks."""
    if had_true_alpha:
        return rgba_img.convert("RGBA")
    dom = _classify_key_channel(key_rgb)
    if dom is None:
        return rgba_img.convert("RGBA")
    arr = np.array(rgba_img.convert("RGBA"), dtype=np.uint8)
    other_idx = [i for i in range(3) if i != dom]
    fg = arr[:, :, 3] > 0
    if not np.any(fg):
        return rgba_img.convert("RGBA")
    dom_ch = arr[:, :, dom].astype(np.int16)
    other_max = np.maximum(
        arr[:, :, other_idx[0]].astype(np.int16),
        arr[:, :, other_idx[1]].astype(np.int16),
    )
    # Clamp any remaining strong key-channel spill on opaque pixels (especially JPEG halo)
    spill = fg & (dom_ch > other_max + 20) & (dom_ch > 120)
    if np.any(spill):
        arr[:, :, dom] = np.where(spill, (other_max + 20).clip(0, 255).astype(np.uint8), arr[:, :, dom])
    arr[arr[:, :, 3] == 0, :3] = 0
    return Image.fromarray(arr, mode="RGBA")


def _extract_sheet_frames_strict(
    sheet_rgba: Image.Image,
    *,
    grid: Any = None,
    boxes: list[list[int]] | None = None,
    frame_count: int | None = None,
    row_splits: list[int] | None = None,
    col_splits: list[int] | None = None,
    min_opaque_pixels: int = 1,
    allow_empty_frames: bool = False,
    intentional_empty_frames: set[int] | None = None,
) -> tuple[list[Image.Image], str, tuple[int, int], list[list[int]], list[str]]:
    """Extract frames with explicit grid/boxes support. NEVER silently slices a 2D sheet horizontally."""
    rgba = np.array(sheet_rgba.convert("RGBA"), dtype=np.uint8)
    h, w, _ = rgba.shape
    allowed_empty = set(intentional_empty_frames or set())
    warnings: list[str] = []

    if boxes is not None:
        if not isinstance(boxes, list) or not boxes:
            raise FactoryError("INVALID_BOXES", "boxes must be a non-empty list of [x0, y0, x1, y1]")
        frames: list[Image.Image] = []
        cell_boxes: list[list[int]] = []
        for idx, b in enumerate(boxes):
            if not isinstance(b, (list, tuple)) or len(b) != 4:
                raise FactoryError("INVALID_BOXES", f"boxes[{idx}] must be [x0, y0, x1, y1]")
            x0, y0, x1, y1 = (int(v) for v in b)
            if x0 < 0 or y0 < 0 or x1 > w or y1 > h or x1 <= x0 or y1 <= y0:
                raise FactoryError(
                    "INVALID_BOXES",
                    f"boxes[{idx}]={(x0, y0, x1, y1)} out of bounds for sheet {w}x{h}",
                )
            cell_arr = rgba[y0:y1, x0:x1]
            opaque = int((cell_arr[:, :, 3] > 0).sum())
            if opaque < min_opaque_pixels and not allow_empty_frames and idx not in allowed_empty:
                raise FactoryError(
                    "EMPTY_FRAME_REJECTED",
                    f"Frame {idx} box {(x0, y0, x1, y1)} is empty/all-key ({opaque} opaque px)",
                )
            frames.append(Image.fromarray(cell_arr.copy(), mode="RGBA"))
            cell_boxes.append([x0, y0, x1, y1])
        return frames, "boxes", (1, len(frames)), cell_boxes, warnings

    if grid is not None:
        rows, cols = parse_grid_spec(grid)
        layout_mode = "grid"
    else:
        fc = int(frame_count) if frame_count is not None else 1
        if fc <= 1:
            rows, cols = 1, 1
            layout_mode = "single"
        else:
            # Strict rule: NEVER default an ambiguous/2D sheet to horizontal strip (1xN)!
            aspect = float(w) / float(max(1, h))
            min_strip_aspect = float(fc) * 0.70
            # Also check if there is a clean horizontal valley splitting the sheet into 2+ rows
            fg = rgba[:, :, 3] > 0
            row_proj = fg.sum(axis=1)
            mid_lo, mid_hi = int(h * 0.30), int(h * 0.70)
            has_row_gutter = False
            if mid_hi > mid_lo:
                mid_slice = row_proj[mid_lo:mid_hi]
                if int(mid_slice.min()) == 0 and np.any(row_proj[:mid_lo] > 0) and np.any(row_proj[mid_hi:] > 0):
                    has_row_gutter = True
            if aspect < min_strip_aspect or has_row_gutter:
                raise FactoryError(
                    "AMBIGUOUS_GRID_LAYOUT",
                    (
                        f"Cannot infer horizontal strip for {w}x{h} sheet with frame_count={fc} "
                        f"(aspect={aspect:.2f}, row_gutter={has_row_gutter}). Specify explicit grid=[rows, cols] or boxes."
                    ),
                )
            rows, cols = 1, fc
            layout_mode = "inferred_strip"

    target_count = int(frame_count) if (frame_count is not None and grid is None) else (
        min(int(frame_count), rows * cols) if frame_count is not None else rows * cols
    )
    if target_count < 1 or target_count > rows * cols:
        raise FactoryError(
            "INVALID_FRAME_COUNT",
            f"frame_count={target_count} incompatible with grid {rows}x{cols} (capacity {rows * cols})",
        )

    # First attempt core gutter-aware extraction; if empty frames are explicitly allowed,
    # fall back to equal-cell slicing (or manual splits) so intentional empty cells are kept.
    use_min_px = 0 if (allow_empty_frames or allowed_empty) else max(1, int(min_opaque_pixels))
    try:
        ext = extract_frames(
            sheet_rgba,
            rows,
            cols,
            expected_frames=target_count,
            row_splits=row_splits,
            col_splits=col_splits,
            min_opaque_pixels=use_min_px,
        )
        frames = ext.frames
        cell_boxes = [[int(v) for v in b] for b in ext.cell_boxes]
        warnings.extend(ext.stats.get("warnings") or [])
    except ExtractionError as exc:
        msg = str(exc)
        if "Empty or near-empty cell" in msg:
            raise FactoryError("EMPTY_FRAME_REJECTED", msg) from exc
        # For explicit grid with slight VFX overflow across cell edge, fall back to deterministic equal grid cuts
        # ONLY when user explicitly specified grid (never silently guessing layout).
        if layout_mode == "grid" and row_splits is None and col_splits is None:
            r_bounds = [int(round(r * h / float(rows))) for r in range(rows + 1)]
            c_bounds = [int(round(c * w / float(cols))) for c in range(cols + 1)]
            frames = []
            cell_boxes = []
            idx = 0
            for r in range(rows):
                y0, y1 = r_bounds[r], r_bounds[r + 1]
                for c in range(cols):
                    if idx >= target_count:
                        break
                    x0, x1 = c_bounds[c], c_bounds[c + 1]
                    cell_arr = rgba[y0:y1, x0:x1]
                    opaque = int((cell_arr[:, :, 3] > 0).sum())
                    if opaque < min_opaque_pixels and not allow_empty_frames and idx not in allowed_empty:
                        raise FactoryError(
                            "EMPTY_FRAME_REJECTED",
                            f"Empty or near-empty cell at grid ({r},{c}) [frame {idx}]: {opaque} opaque px",
                        ) from exc
                    frames.append(Image.fromarray(cell_arr.copy(), mode="RGBA"))
                    cell_boxes.append([x0, y0, x1, y1])
                    idx += 1
            warnings.append(f"Used explicit equal-grid cuts for {rows}x{cols} (auto gutter ambiguous: {msg})")
        else:
            raise FactoryError("AMBIGUOUS_GRID_LAYOUT", msg) from exc

    # Re-check per-frame emptiness strictly when only a subset is allowed
    for idx, fr in enumerate(frames):
        opaque = int((np.array(fr, dtype=np.uint8)[:, :, 3] > 0).sum())
        if opaque < max(1, int(min_opaque_pixels)):
            if not allow_empty_frames and idx not in allowed_empty:
                raise FactoryError(
                    "EMPTY_FRAME_REJECTED",
                    f"Frame {idx} is empty/all-key ({opaque} opaque pixels)",
                )

    return frames, layout_mode, (rows, cols), cell_boxes, warnings


def _pack_rgba_frames_deterministic(
    frames: list[Image.Image],
    output_dir: Path,
    *,
    max_page_size: tuple[int, int] = DEFAULT_MAX_ATLAS_PAGE,
    cell: tuple[int, int] | None = None,
    pivot: tuple[int, int] | None = None,
    gutter: int = 2,
    margin: int = 2,
) -> dict[str, Any]:
    """Pack transparent RGBA PNG frames onto deterministic <=1024x1024 atlas pages and verify roundtrip."""
    if not frames:
        raise FactoryError("EMPTY_FRAME_REJECTED", "Cannot pack zero frames")
    page_w, page_h = int(max_page_size[0]), int(max_page_size[1])
    if page_w > 1024 or page_h > 1024 or page_w < 16 or page_h < 16:
        raise FactoryError("INVALID_ATLAS_SIZE", f"max_page_size must be <= 1024x1024, got {page_w}x{page_h}")

    max_fw = max(f.width for f in frames)
    max_fh = max(f.height for f in frames)
    if cell is not None:
        cell_w = max(int(cell[0]), max_fw)
        cell_h = max(int(cell[1]), max_fh)
    else:
        cell_w, cell_h = max_fw, max_fh

    # Ensure single cell fits inside <=1024x1024 page (leave margin)
    if cell_w + 2 * margin > page_w or cell_h + 2 * margin > page_h:
        avail_w = max(1, page_w - 2 * margin)
        avail_h = max(1, page_h - 2 * margin)
        scale = min(avail_w / float(cell_w), avail_h / float(cell_h))
        cell_w = max(1, int(math.floor(cell_w * scale)))
        cell_h = max(1, int(math.floor(cell_h * scale)))

    cols = max(1, (page_w - 2 * margin + gutter) // (cell_w + gutter))
    rows = max(1, (page_h - 2 * margin + gutter) // (cell_h + gutter))
    cells_per_page = cols * rows
    page_count = (len(frames) + cells_per_page - 1) // cells_per_page

    # Resize ONLY if a single cell exceeded max_page_size (nearest-neighbor preserves crisp pixel edges)
    placed_frames: list[Image.Image] = []
    offsets: list[list[int]] = []
    for fr in frames:
        rgba_fr = fr.convert("RGBA")
        if rgba_fr.width > cell_w or rgba_fr.height > cell_h:
            scale = min(cell_w / float(rgba_fr.width), cell_h / float(rgba_fr.height))
            nw = max(1, int(round(rgba_fr.width * scale)))
            nh = max(1, int(round(rgba_fr.height * scale)))
            rgba_fr = rgba_fr.resize((nw, nh), resample=Image.Resampling.NEAREST)
        canvas = Image.new("RGBA", (cell_w, cell_h), (0, 0, 0, 0))
        ox = (cell_w - rgba_fr.width) // 2
        oy = (cell_h - rgba_fr.height) // 2
        canvas.paste(rgba_fr, (ox, oy))
        placed_frames.append(canvas)
        offsets.append([ox, oy])

    frames_dir = output_dir / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)

    pages_img = [Image.new("RGBA", (page_w, page_h), (0, 0, 0, 0)) for _ in range(page_count)]
    frame_entries: list[dict[str, Any]] = []
    frame_sha_by_idx: dict[int, str] = {}

    pv = [int(pivot[0]), int(pivot[1])] if pivot is not None else [cell_w // 2, cell_h // 2]

    for idx, img in enumerate(placed_frames):
        p_idx = idx // cells_per_page
        slot = idx % cells_per_page
        r = slot // cols
        c = slot % cols
        x = margin + c * (cell_w + gutter)
        y = margin + r * (cell_h + gutter)
        pages_img[p_idx].paste(img, (x, y))

        frame_rel = f"frames/frame_{idx:02d}.png"
        png_bytes = encode_deterministic_png(img)
        atomic_write_bytes(output_dir / frame_rel, png_bytes)
        rgba_hash = _rgba_sha256(img)
        frame_sha_by_idx[idx] = rgba_hash
        frame_entries.append(
            {
                "index": idx,
                "frame_path": frame_rel,
                "rect": [x, y, cell_w, cell_h],
                "page": p_idx,
                "pivot": pv,
                "offset": offsets[idx],
                "decoded_rgba_hash": rgba_hash,
                "file_sha256": sha256_bytes(png_bytes),
            }
        )

    page_entries: list[dict[str, Any]] = []
    for p_idx, page_img in enumerate(pages_img):
        page_rel = f"atlas_{p_idx}.png"
        png_bytes = encode_deterministic_png(page_img)
        atomic_write_bytes(output_dir / page_rel, png_bytes)
        page_entries.append(
            {
                "index": p_idx,
                "path": page_rel,
                "width": page_w,
                "height": page_h,
                "sha256": sha256_bytes(png_bytes),
                "decoded_rgba_hash": _rgba_sha256(page_img),
            }
        )

    # Pixel-exact roundtrip verification from disk
    roundtrip_ok = True
    for fe in frame_entries:
        p_rel = page_entries[fe["page"]]["path"]
        x, y, w, h = fe["rect"]
        with Image.open(output_dir / p_rel) as pim:
            cropped = pim.convert("RGBA").crop((x, y, x + w, y + h))
        if _rgba_sha256(cropped) != frame_sha_by_idx[fe["index"]]:
            roundtrip_ok = False
            break

    return {
        "cell": [cell_w, cell_h],
        "pivot": pv,
        "gutter": gutter,
        "margin": margin,
        "pages": page_entries,
        "frames": frame_entries,
        "placed_images": placed_frames,
        "atlas_roundtrip_ok": roundtrip_ok,
    }


def normalize_sheet_to_rgba_atlas(
    source_path: Path,
    output_dir: Path,
    *,
    sheet_id: str,
    role_profile: str = "effect",
    grid: Any = None,
    boxes: list[list[int]] | None = None,
    frame_count: int | None = None,
    key_color: str = "#00FF00",
    tolerance: int = 80,
    chroma_margin: int = 40,
    fringe_passes: int = 2,
    despill_edge: bool = True,
    preserve_glow: bool = True,
    hard_alpha: bool | None = None,
    cell: tuple[int, int] | None = None,
    pivot: tuple[int, int] | None = None,
    fps: float = 12.0,
    loop: bool = False,
    hold: bool = False,
    anchor_offset: tuple[float, float] = (0.0, 0.0),
    max_page_size: tuple[int, int] = DEFAULT_MAX_ATLAS_PAGE,
    row_splits: list[int] | None = None,
    col_splits: list[int] | None = None,
    allow_empty_frames: bool = False,
    intentional_empty_frames: list[int] | None = None,
    check_key_conflict: bool = True,
    source_relpath: str | None = None,
) -> dict[str, Any]:
    """Shared role-aware normalization: chroma-key + de-spill + strict grid/box extraction + RGBA atlas + QA."""
    src = Path(source_path)
    img_info = validate_image_file(src)
    src_sha = sha256_file(src)
    key_hex = normalize_hex_color(key_color)
    key_rgb = parse_hex_color(key_hex)

    with Image.open(src) as raw_im:
        raw_im.load()
        conflict_info = detect_key_color_conflict(
            raw_im,
            key_hex,
            tolerance=tolerance,
            chroma_margin=chroma_margin,
        )
        if conflict_info["key_conflict_detected"] and check_key_conflict:
            raise FactoryError(
                "KEY_COLOR_CONFLICT",
                (
                    f"Declared key_color {key_hex} matches only {conflict_info['border_key_ratio']:.1%} "
                    f"of border pixels on '{src.name}' (no true alpha). Check key_color to avoid erasing foreground."
                ),
            )
        had_true_alpha = bool(conflict_info["had_true_alpha"])
        if hard_alpha is None:
            effective_hard_alpha = not (role_profile == "effect" and preserve_glow and had_true_alpha)
        else:
            effective_hard_alpha = bool(hard_alpha)

        ck = chroma_key_image(
            raw_im,
            key_color=key_hex,
            tolerance=tolerance,
            chroma_margin=chroma_margin,
            fringe_passes=fringe_passes,
            despill_edge=despill_edge,
            component_mode="all",  # Always preserve disconnected particles, sparks, flames
            hard_alpha=effective_hard_alpha,
        )
        keyed_rgba = ck.image
        if role_profile == "effect" and preserve_glow:
            keyed_rgba = _apply_effect_glow_despill(keyed_rgba, key_rgb, had_true_alpha=had_true_alpha)

    # Determine if legitimate green foreground is allowed (key_color is NOT green)
    key_dom = _classify_key_channel(key_rgb)
    allow_key_fg = False

    allowed_empty = set(int(i) for i in (intentional_empty_frames or []))
    extracted_frames, layout_mode, (rows, cols), cell_boxes, extract_warnings = _extract_sheet_frames_strict(
        keyed_rgba,
        grid=grid,
        boxes=boxes,
        frame_count=frame_count,
        row_splits=row_splits,
        col_splits=col_splits,
        min_opaque_pixels=1,
        allow_empty_frames=allow_empty_frames,
        intentional_empty_frames=allowed_empty,
    )

    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    packed = _pack_rgba_frames_deterministic(
        extracted_frames,
        out_dir,
        max_page_size=max_page_size,
        cell=cell,
        pivot=pivot,
    )

    # Per-frame QA metrics computed on final packed transparent RGBA frames
    per_frame_qa: list[dict[str, Any]] = []
    qa_issues: list[str] = []
    decoded_rgba_hashes: dict[str, str] = {}

    for idx, (p_img, fe) in enumerate(zip(packed["placed_images"], packed["frames"])):
        is_emp_ok = bool(allow_empty_frames or idx in allowed_empty)
        fm = compute_frame_qa_metrics(
            p_img,
            key_color=key_hex,
            empty_allowed=is_emp_ok,
            allow_key_foreground=allow_key_fg,
        )
        fm["index"] = idx
        fm["frame_path"] = fe["frame_path"]
        fm["rect"] = fe["rect"]
        fm["page"] = fe["page"]
        fm["pivot"] = fe["pivot"]
        fm["offset"] = fe["offset"]
        fm["source_box"] = cell_boxes[idx]
        if fm["is_empty"] and not is_emp_ok:
            qa_issues.append(f"EMPTY_FRAME:{idx}")
        if fm["opaque_key_ratio"] > MAX_OPAQUE_KEY_RATIO:
            qa_issues.append(f"OPAQUE_KEY_FLOOD:{idx}:{fm['opaque_key_ratio']:.4f}")
        per_frame_qa.append(fm)
        decoded_rgba_hashes[fe["frame_path"]] = fm["decoded_rgba_hash"]

    if not packed["atlas_roundtrip_ok"]:
        qa_issues.append("ATLAS_ROUNDTRIP_FAILED")
    if conflict_info["key_conflict_detected"]:
        qa_issues.append("KEY_COLOR_CONFLICT")

    alpha_covs = [f["alpha_coverage"] for f in per_frame_qa]
    key_ratios = [f["opaque_key_ratio"] for f in per_frame_qa]
    fg_ratios = [f["foreground_ratio"] for f in per_frame_qa]
    edge_any = any(f["edge_touch"]["any"] for f in per_frame_qa)

    atlas_manifest = {
        "schema_version": "1.0.0",
        "processing_version": PROCESSING_VERSION,
        "sheet_id": sheet_id,
        "role_profile": role_profile,
        "source_path": source_relpath or src.name,
        "source_sha256": src_sha,
        "source_format": img_info["format"],
        "source_size": [img_info["width"], img_info["height"]],
        "key_color": key_hex,
        "layout_mode": layout_mode,
        "grid": [rows, cols],
        "frame_count": len(per_frame_qa),
        "fps": float(fps),
        "loop": bool(loop),
        "hold": bool(hold),
        "anchor_offset": [float(anchor_offset[0]), float(anchor_offset[1])],
        "cell": packed["cell"],
        "pivot": packed["pivot"],
        "gutter": packed["gutter"],
        "margin": packed["margin"],
        "max_page_size": [int(max_page_size[0]), int(max_page_size[1])],
        "pages": packed["pages"],
        "frames": packed["frames"],
        "atlas_roundtrip_ok": bool(packed["atlas_roundtrip_ok"]),
        "chroma_key_stats": {
            "had_true_alpha": had_true_alpha,
            "key_channel_dominant": key_dom,
            "fringe_removed_pixels": int(ck.stats.get("fringe_removed_pixels", 0)),
            "despilled_pixels": int(ck.stats.get("despilled_pixels", 0)),
            "component_count": int(ck.stats.get("component_count", 0)),
            "semi_alpha_pixels": int(ck.stats.get("semi_alpha_pixels", 0)),
        },
        "warnings": extract_warnings,
    }
    atomic_write_json(out_dir / "atlas_manifest.json", atlas_manifest, sort_keys=True)

    qa_report = {
        "schema_version": "1.0.0",
        "processing_version": PROCESSING_VERSION,
        "sheet_id": sheet_id,
        "role_profile": role_profile,
        "source_path": source_relpath or src.name,
        "source_sha256": src_sha,
        "key_color": key_hex,
        "had_true_alpha": had_true_alpha,
        "key_conflict_detected": bool(conflict_info["key_conflict_detected"]),
        "border_key_ratio": float(conflict_info["border_key_ratio"]),
        "layout_mode": layout_mode,
        "grid": [rows, cols],
        "frame_count": len(per_frame_qa),
        "alpha_coverage": {
            "min": round(min(alpha_covs), 6),
            "max": round(max(alpha_covs), 6),
            "mean": round(sum(alpha_covs) / len(alpha_covs), 6),
        },
        "opaque_key_ratio": {
            "min": round(min(key_ratios), 6),
            "max": round(max(key_ratios), 6),
            "mean": round(sum(key_ratios) / len(key_ratios), 6),
            "threshold": MAX_OPAQUE_KEY_RATIO,
        },
        "foreground_ratio": {
            "min": round(min(fg_ratios), 6),
            "max": round(max(fg_ratios), 6),
            "mean": round(sum(fg_ratios) / len(fg_ratios), 6),
        },
        "edge_touch": {
            "any": edge_any,
            "count": sum(1 for f in per_frame_qa if f["edge_touch"]["any"]),
            "by_side": {
                side: any(f["edge_touch"][side] for f in per_frame_qa)
                for side in ("top", "bottom", "left", "right")
            },
        },
        "decoded_rgba_hashes": decoded_rgba_hashes,
        "atlas_roundtrip_ok": bool(packed["atlas_roundtrip_ok"]),
        "atlas_pages": [p["path"] for p in packed["pages"]],
        "frames": per_frame_qa,
        "qa_issues": qa_issues,
        "qa_status": "PASS" if not qa_issues else "FAIL",
        "warnings": extract_warnings,
    }
    atomic_write_json(out_dir / "normalization_qa.json", qa_report, sort_keys=True)

    return {
        "ok": qa_report["qa_status"] == "PASS",
        "sheet_id": sheet_id,
        "output_dir": out_dir,
        "atlas_manifest": atlas_manifest,
        "qa": qa_report,
        "warnings": extract_warnings,
    }


def validate_telegraph_geometry(telegraph: dict[str, Any]) -> dict[str, Any]:
    """Validate finite non-negative telegraph geometry and stamp debug-preview-only flags.

    Telegraph geometry is strictly a metadata debug preview and NEVER counts as AI art.
    """
    if not isinstance(telegraph, dict):
        raise FactoryError("INVALID_TELEGRAPH", "telegraph must be an object")

    shape = str(telegraph.get("shape", "")).strip().lower()
    if shape not in TELEGRAPH_SHAPES:
        raise FactoryError(
            "INVALID_TELEGRAPH_SHAPE",
            f"telegraph.shape must be one of {TELEGRAPH_SHAPES}, got {shape!r}",
        )

    duration_ms = telegraph.get("duration_ms", 0.0)
    if not _is_finite_nonneg(duration_ms):
        raise FactoryError("INVALID_TELEGRAPH", "telegraph.duration_ms must be finite and >= 0")

    params = telegraph.get("params")
    if not isinstance(params, dict):
        raise FactoryError("INVALID_TELEGRAPH", "telegraph.params must be an object")

    clean_params: dict[str, float] = {}
    for k, v in params.items():
        if not _is_finite_num(v):
            raise FactoryError("INVALID_TELEGRAPH", f"telegraph.params.{k} must be a finite number")
        clean_params[str(k)] = float(v)

    if shape == "circle":
        if "radius" not in clean_params or clean_params["radius"] <= 0.0:
            raise FactoryError("INVALID_TELEGRAPH", "circle telegraph requires finite radius > 0")
    elif shape == "cone":
        if "radius" not in clean_params or clean_params["radius"] <= 0.0:
            raise FactoryError("INVALID_TELEGRAPH", "cone telegraph requires finite radius > 0")
        angle = clean_params.get("angle_deg", -1.0)
        if not (0.0 < angle <= 360.0):
            raise FactoryError("INVALID_TELEGRAPH", "cone telegraph requires 0 < angle_deg <= 360")
    elif shape == "rect":
        if clean_params.get("width", -1.0) <= 0.0 or clean_params.get("height", -1.0) <= 0.0:
            raise FactoryError("INVALID_TELEGRAPH", "rect telegraph requires finite width > 0 and height > 0")
    elif shape == "line":
        if clean_params.get("length", -1.0) <= 0.0 or clean_params.get("width", -1.0) <= 0.0:
            raise FactoryError("INVALID_TELEGRAPH", "line telegraph requires finite length > 0 and width > 0")
    elif shape == "ring":
        outer = clean_params.get("outer_radius", -1.0)
        inner = clean_params.get("inner_radius", -1.0)
        if outer <= 0.0 or inner < 0.0 or inner >= outer:
            raise FactoryError(
                "INVALID_TELEGRAPH",
                "ring telegraph requires finite 0 <= inner_radius < outer_radius",
            )

    return {
        "shape": shape,
        "duration_ms": float(duration_ms),
        "params": clean_params,
        "debug_preview_only": True,
        "counts_as_ai_art": False,
    }


def render_telegraph_debug_overlay(
    size: tuple[int, int],
    telegraph: dict[str, Any],
    origin: tuple[int, int],
    *,
    label: str = "DEBUG TELEGRAPH PREVIEW (NOT AI ART)",
) -> Image.Image:
    """Render a clearly labelled metadata debug preview overlay for telegraph geometry."""
    norm = validate_telegraph_geometry(telegraph)
    w, h = int(size[0]), int(size[1])
    ox, oy = int(origin[0]), int(origin[1])
    overlay = Image.new("RGBA", (max(1, w), max(1, h)), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    fill_col = (255, 80, 60, 72)
    outline_col = (255, 190, 64, 220)
    shape = norm["shape"]
    params = norm["params"]

    if shape == "circle":
        r = params["radius"]
        draw.ellipse([ox - r, oy - r, ox + r, oy + r], fill=fill_col, outline=outline_col, width=2)
    elif shape == "ring":
        r_out = params["outer_radius"]
        r_in = params["inner_radius"]
        draw.ellipse([ox - r_out, oy - r_out, ox + r_out, oy + r_out], fill=fill_col, outline=outline_col, width=2)
        if r_in > 0:
            draw.ellipse([ox - r_in, oy - r_in, ox + r_in, oy + r_in], fill=(0, 0, 0, 0), outline=outline_col, width=1)
    elif shape == "cone":
        r = params["radius"]
        ang = params["angle_deg"]
        d = params.get("direction_deg", 0.0)
        start = d - ang / 2.0
        end = d + ang / 2.0
        draw.pieslice([ox - r, oy - r, ox + r, oy + r], start=start, end=end, fill=fill_col, outline=outline_col, width=2)
    elif shape == "rect":
        rw, rh = params["width"], params["height"]
        draw.rectangle([ox - rw / 2, oy - rh / 2, ox + rw / 2, oy + rh / 2], fill=fill_col, outline=outline_col, width=2)
    elif shape == "line":
        length, lw = params["length"], params["width"]
        dir_rad = math.radians(params.get("direction_deg", 0.0))
        dx, dy = math.cos(dir_rad) * length, math.sin(dir_rad) * length
        nx, ny = -math.sin(dir_rad) * (lw / 2.0), math.cos(dir_rad) * (lw / 2.0)
        poly = [
            (ox + nx, oy + ny),
            (ox + dx + nx, oy + dy + ny),
            (ox + dx - nx, oy + dy - ny),
            (ox - nx, oy - ny),
        ]
        draw.polygon(poly, fill=fill_col, outline=outline_col)

    draw.text((4, 2), label, fill=(255, 220, 120, 230))
    return overlay


def sample_body_vfx_composite(
    *,
    body_frames: list[Image.Image],
    body_fps: float,
    vfx_frames: list[Image.Image],
    vfx_fps: float,
    time_ms: float,
    body_loop: bool = True,
    body_hold: bool = False,
    vfx_loop: bool = False,
    vfx_start_ms: float = 0.0,
    vfx_offset: tuple[int, int] = (0, 0),
    canvas_size: tuple[int, int] | None = None,
    layer_order: str = "front",
    expand_canvas: bool = False,
) -> dict[str, Any]:
    """Time-based nearest-neighbor composite sampler supporting differing FPS, frame counts, layer order, and safe bounds."""
    if not body_frames:
        raise FactoryError("EMPTY_BODY_FRAMES", "body_frames cannot be empty")
    if float(body_fps) <= 0 or not math.isfinite(float(body_fps)):
        raise FactoryError("INVALID_FPS", "body_fps must be finite and > 0")
    if float(vfx_fps) <= 0 or not math.isfinite(float(vfx_fps)):
        raise FactoryError("INVALID_FPS", "vfx_fps must be finite and > 0")
    if not _is_finite_nonneg(time_ms):
        raise FactoryError("INVALID_TIMESTAMP", "time_ms must be finite and >= 0")

    body_idx_opt = resolve_frame_index_exact(
        time_ms,
        body_fps,
        len(body_frames),
        loop=body_loop,
        hold=body_hold,
        start_offset_ms=0,
        clamp_when_not_loop=True,
    )
    body_idx = int(body_idx_opt) if body_idx_opt is not None else (len(body_frames) - 1)

    vfx_idx: int | None = None
    vfx_active = False
    if vfx_frames:
        vfx_idx = resolve_frame_index_exact(
            time_ms,
            vfx_fps,
            len(vfx_frames),
            loop=vfx_loop,
            hold=False,
            start_offset_ms=vfx_start_ms,
            clamp_when_not_loop=False,
        )
        vfx_active = vfx_idx is not None

    body_im = body_frames[body_idx].convert("RGBA")
    base_w, base_h = (int(canvas_size[0]), int(canvas_size[1])) if canvas_size is not None else body_im.size
    ox, oy = int(vfx_offset[0]), int(vfx_offset[1])

    # Place body centered in base canvas coordinate system
    bx_base = (base_w - body_im.width) // 2
    by_base = (base_h - body_im.height) // 2
    min_x, min_y = min(0, bx_base), min(0, by_base)
    max_x, max_y = max(base_w, bx_base + body_im.width), max(base_h, by_base + body_im.height)

    vfx_im: Image.Image | None = None
    vx_base = vy_base = 0
    if vfx_active and vfx_idx is not None:
        vfx_im = vfx_frames[vfx_idx].convert("RGBA")
        vx_base = (base_w - vfx_im.width) // 2 + ox
        vy_base = (base_h - vfx_im.height) // 2 + oy
        if expand_canvas:
            # Expand strictly to cover opaque VFX pixels (never shrink body)
            v_arr = np.array(vfx_im, dtype=np.uint8)
            v_fg = v_arr[:, :, 3] > 0
            if np.any(v_fg):
                vys, vxs = np.where(v_fg)
                min_x = min(min_x, vx_base + int(vxs.min()))
                min_y = min(min_y, vy_base + int(vys.min()))
                max_x = max(max_x, vx_base + int(vxs.max()) + 1)
                max_y = max(max_y, vy_base + int(vys.max()) + 1)

    cw = max(1, max_x - min_x)
    ch = max(1, max_y - min_y)
    shift_x = -min_x
    shift_y = -min_y
    canvas_expanded = (cw > base_w) or (ch > base_h)

    bx = bx_base + shift_x
    by = by_base + shift_y
    vx = vx_base + shift_x
    vy = vy_base + shift_y

    body_layer = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    body_layer.paste(body_im, (bx, by))
    body_arr = np.array(body_layer, dtype=np.uint8)
    body_visible_pixels = int((body_arr[:, :, 3] > 0).sum())

    clipped_vfx_pixels = 0
    vfx_opaque_pixels = 0
    vfx_layer = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    if vfx_im is not None:
        v_arr = np.array(vfx_im, dtype=np.uint8)
        v_fg = v_arr[:, :, 3] > 0
        vfx_opaque_pixels = int(v_fg.sum())
        if vfx_opaque_pixels > 0:
            vys, vxs = np.where(v_fg)
            gx = vxs + vx
            gy = vys + vy
            outside = (gx < 0) | (gx >= cw) | (gy < 0) | (gy >= ch)
            clipped_vfx_pixels = int(outside.sum())
        vfx_layer.paste(vfx_im, (vx, vy))

    is_behind = str(layer_order).strip().lower() in BEHIND_LAYER_NAMES
    if is_behind:
        canvas = Image.alpha_composite(vfx_layer, body_layer)
        resolved_layer = "behind"
    else:
        canvas = Image.alpha_composite(body_layer, vfx_layer)
        resolved_layer = "front"

    return {
        "time_ms": float(time_ms),
        "body_frame_index": body_idx,
        "vfx_frame_index": vfx_idx,
        "vfx_active": vfx_active,
        "layer_order": resolved_layer,
        "canvas_size": [cw, ch],
        "canvas_expanded": canvas_expanded,
        "body_visible_pixels": body_visible_pixels,
        "vfx_opaque_pixels": vfx_opaque_pixels,
        "clipped_vfx_pixels": clipped_vfx_pixels,
        "rgba_sha256": _rgba_sha256(canvas),
        "image": canvas,
    }


def load_component_registry(projects_root: Path, character_id: str) -> dict[str, Any]:
    """Load component_registry.json (returns empty valid registry if not yet created)."""
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    reg_path = _registry_path(pdir)
    if not reg_path.is_file():
        return {
            "schema_version": COMPONENT_REGISTRY_SCHEMA_VERSION,
            "character_id": proj["character_id"],
            BODY_VFX_ENGINE_VALIDATED_KEY: True,
            BODY_VFX_REAL_ART_VALIDATED_KEY: False,
            "components": {},
        }
    try:
        data, dup_keys = parse_json_strict(reg_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, ValueError) as exc:
        raise FactoryError("INVALID_COMPONENT_REGISTRY", f"Malformed component_registry.json: {exc}") from exc
    if dup_keys:
        raise FactoryError("INVALID_COMPONENT_REGISTRY", f"Duplicate keys in component_registry.json: {dup_keys}")
    if not isinstance(data, dict) or not isinstance(data.get("components"), dict):
        raise FactoryError("INVALID_COMPONENT_REGISTRY", "component_registry.json must contain 'components' object")
    return data


def save_component_registry(projects_root: Path, character_id: str, data: dict[str, Any]) -> Path:
    """Persist component_registry.json atomically."""
    cid = validate_character_id(character_id)
    pdir = project_dir_for(projects_root, cid)
    payload = dict(data)
    payload["schema_version"] = COMPONENT_REGISTRY_SCHEMA_VERSION
    payload["character_id"] = cid
    reg_path = _registry_path(pdir)
    atomic_write_json(reg_path, payload, sort_keys=True)
    return reg_path


def _normalize_component_spec(
    raw: dict[str, Any],
    *,
    effect_id: str,
    revision: str,
    canonical_rev: str | None,
    canonical_hash: str | None,
) -> dict[str, Any]:
    eid = validate_character_id(effect_id)
    rev = validate_revision_id(revision)
    kind = str(raw.get("kind", "vfx")).strip().lower()
    if kind not in COMPONENT_KINDS:
        raise FactoryError("INVALID_COMPONENT_KIND", f"kind must be one of {COMPONENT_KINDS}, got {kind!r}")

    display_name = str(raw.get("display_name") or eid.replace("_", " ").title()).strip()
    if not display_name:
        raise FactoryError("INVALID_COMPONENT_SPEC", "display_name cannot be empty")

    fps = float(raw.get("fps", 12.0))
    if not math.isfinite(fps) or fps <= 0.0:
        raise FactoryError("INVALID_FPS", f"Component '{eid}' fps must be finite and > 0")
    frame_count = int(raw.get("frame_count", 1))
    if frame_count < 1:
        raise FactoryError("INVALID_FRAME_COUNT", f"Component '{eid}' frame_count must be >= 1")

    start_offset_ms = float(raw.get("start_offset_ms", 0.0))
    if not _is_finite_nonneg(start_offset_ms):
        raise FactoryError("INVALID_COMPONENT_SPEC", "start_offset_ms must be finite and >= 0")

    raw_offset = raw.get("anchor_offset", [0, 0])
    if not isinstance(raw_offset, (list, tuple)) or len(raw_offset) != 2 or not all(_is_finite_num(v) for v in raw_offset):
        raise FactoryError("INVALID_COMPONENT_SPEC", "anchor_offset must be [dx, dy] finite numbers")
    anchor_offset = [float(raw_offset[0]), float(raw_offset[1])]

    cell = raw.get("cell")
    if cell is not None:
        if not isinstance(cell, (list, tuple)) or len(cell) != 2 or int(cell[0]) < 1 or int(cell[1]) < 1:
            raise FactoryError("INVALID_COMPONENT_SPEC", "cell must be [w, h] >= 1 or null")
        cell = [int(cell[0]), int(cell[1])]

    grid_norm: list[int] | None = None
    if raw.get("grid") is not None:
        gr, gc = parse_grid_spec(raw["grid"])
        grid_norm = [gr, gc]

    boxes_norm: list[list[int]] | None = None
    if raw.get("boxes") is not None:
        if not isinstance(raw["boxes"], list) or not all(isinstance(b, (list, tuple)) and len(b) == 4 for b in raw["boxes"]):
            raise FactoryError("INVALID_BOXES", "boxes must be a list of [x0, y0, x1, y1]")
        boxes_norm = [[int(v) for v in b] for b in raw["boxes"]]

    key_color = raw.get("key_color")
    if key_color is not None:
        key_color = normalize_hex_color(str(key_color))

    telegraph = None
    if raw.get("telegraph") is not None:
        telegraph = validate_telegraph_geometry(raw["telegraph"])
    elif kind == "telegraph":
        raise FactoryError("INVALID_TELEGRAPH", f"Telegraph component '{eid}' requires 'telegraph' geometry")

    projectile = None
    if raw.get("projectile") is not None:
        p = raw["projectile"]
        if not isinstance(p, dict):
            raise FactoryError("INVALID_COMPONENT_SPEC", "projectile must be an object")
        speed = float(p.get("speed_px_s", 0.0))
        rng = float(p.get("range_px", 0.0))
        arc = float(p.get("arc_height_px", 0.0))
        if not (_is_finite_nonneg(speed) and _is_finite_nonneg(rng) and _is_finite_nonneg(arc)):
            raise FactoryError("INVALID_COMPONENT_SPEC", "projectile numeric values must be finite and >= 0")
        projectile = {
            "speed_px_s": speed,
            "range_px": rng,
            "arc_height_px": arc,
            "pierce": bool(p.get("pierce", False)),
            "homing": bool(p.get("homing", False)),
        }

    is_debug_only = kind == "telegraph"
    source_kind = str(raw.get("source_kind", "debug_metadata" if is_debug_only else "designed"))
    sheet_path = raw.get("sheet_path")
    sheet_sha256 = raw.get("sheet_sha256")
    atlas_path = raw.get("atlas_path")
    atlas_manifest_path = raw.get("atlas_manifest_path")
    normalized_qa_path = raw.get("normalized_qa_path")
    normalized_frames_dir = raw.get("normalized_frames_dir")
    has_real_art = bool(sheet_path or atlas_path or atlas_manifest_path) and not is_debug_only and source_kind not in _DEBUG_SOURCE_KINDS

    comp: dict[str, Any] = {
        "schema_version": COMPONENT_REGISTRY_SCHEMA_VERSION,
        "effect_id": eid,
        "revision": rev,
        "kind": kind,
        "display_name": display_name,
        "description": str(raw.get("description", "")),
        "layer": str(raw.get("layer", "vfx_only")),
        "fps": fps,
        "frame_count": frame_count,
        "loop": bool(raw.get("loop", kind == "trail")),
        "start_offset_ms": start_offset_ms,
        "anchor_offset": anchor_offset,
        "cell": cell,
        "grid": grid_norm,
        "boxes": boxes_norm,
        "key_color": key_color,
        "sheet_path": str(sheet_path) if sheet_path else None,
        "sheet_sha256": str(sheet_sha256) if sheet_sha256 else None,
        "atlas_path": str(atlas_path) if atlas_path else None,
        "atlas_manifest_path": str(atlas_manifest_path) if atlas_manifest_path else None,
        "normalized_qa_path": str(normalized_qa_path) if normalized_qa_path else None,
        "normalized_frames_dir": str(normalized_frames_dir) if normalized_frames_dir else None,
        "processing_version": raw.get("processing_version"),
        "telegraph": telegraph,
        "projectile": projectile,
        "canonical_rev": raw.get("canonical_rev", canonical_rev),
        "canonical_rev_hash": raw.get("canonical_rev_hash", canonical_hash),
        "source_kind": source_kind,
        "art_status": "DEBUG_PREVIEW_ONLY" if is_debug_only else ("VERIFIED" if has_real_art else "MISSING_ART"),
        "debug_preview_only": is_debug_only,
        "counts_as_ai_art": False if is_debug_only else bool(has_real_art),
        "spec_path": f"effects/{eid}/{rev}/component.json",
    }
    return comp


def _register_sheet_if_supplied(
    pdir: Path,
    effect_id: str,
    rev: str,
    source_sheet: Path | None,
) -> tuple[str | None, str | None, list[int] | None]:
    if source_sheet is None:
        return None, None, None
    src = Path(source_sheet)
    info = validate_image_file(src)
    ext = info["format"].lower().replace("jpeg", "jpg")
    rel = f"effects/{effect_id}/{rev}/sheet.{ext}"
    dest = resolve_safe_path(pdir, rel)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if src.resolve() != dest.resolve():
        dest.write_bytes(src.read_bytes())
    return rel, sha256_file(dest), [info["width"], info["height"]]


def _list_effect_revs(pdir: Path, effect_id: str) -> list[str]:
    edir = resolve_safe_path(pdir, f"effects/{effect_id}")
    if not edir.is_dir():
        return []
    return sorted(p.name for p in edir.iterdir() if p.is_dir() and p.name.startswith("rev_"))


def add_vfx_component(
    projects_root: Path,
    character_id: str,
    spec: dict[str, Any],
    *,
    sheet_image: Path | None = None,
    allow_existing: bool = False,
) -> dict[str, Any]:
    """Add a first-class VFX/projectile/trail/impact/telegraph component under effects/<id>/<rev>/."""
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    canon_rev, canon_hash = _active_canonical(proj)

    eid = validate_character_id(str(spec.get("effect_id", "")))
    registry = load_component_registry(projects_root, character_id)
    comps = registry.setdefault("components", {})
    if eid in comps and not allow_existing:
        raise FactoryError("COMPONENT_EXISTS", f"Component '{eid}' already exists (pass allow_existing=True to update)")

    rev = "rev_001"
    if eid in comps:
        existing_revs = _list_effect_revs(pdir, eid)
        rev = next_revision_id(existing_revs or [comps[eid]["revision"]])

    merged_raw = dict(spec)
    if sheet_image is not None:
        rel, digest, _ = _register_sheet_if_supplied(pdir, eid, rev, sheet_image)
        merged_raw["sheet_path"] = rel
        merged_raw["sheet_sha256"] = digest
        merged_raw.setdefault("source_kind", "imported_sheet")

    comp = _normalize_component_spec(
        merged_raw,
        effect_id=eid,
        revision=rev,
        canonical_rev=canon_rev,
        canonical_hash=canon_hash,
    )
    spec_path = resolve_safe_path(pdir, comp["spec_path"])
    spec_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(spec_path, comp, sort_keys=True)

    comps[eid] = comp
    _refresh_registry_flags(projects_root, character_id, registry)
    save_component_registry(projects_root, character_id, registry)
    return comp


def update_vfx_component(
    projects_root: Path,
    character_id: str,
    effect_id: str,
    updates: dict[str, Any],
    *,
    sheet_image: Path | None = None,
    bump_revision: bool = True,
) -> dict[str, Any]:
    """Update a VFX component, bumping revision to preserve history."""
    eid = validate_character_id(effect_id)
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    canon_rev, canon_hash = _active_canonical(proj)

    registry = load_component_registry(projects_root, character_id)
    comps = registry.get("components", {})
    if eid not in comps:
        raise FactoryError("COMPONENT_NOT_FOUND", f"Component '{eid}' not found")

    prev = dict(comps[eid])
    rev = next_revision_id(_list_effect_revs(pdir, eid) or [prev["revision"]]) if bump_revision else prev["revision"]
    merged = {**prev, **updates, "effect_id": eid}
    if sheet_image is not None:
        rel, digest, _ = _register_sheet_if_supplied(pdir, eid, rev, sheet_image)
        merged["sheet_path"] = rel
        merged["sheet_sha256"] = digest
        merged["source_kind"] = updates.get("source_kind", "imported_sheet")
        # Clear stale normalization pointers when raw sheet changes
        if "atlas_manifest_path" not in updates:
            merged["atlas_manifest_path"] = None
            merged["normalized_qa_path"] = None
            merged["normalized_frames_dir"] = None
            merged["atlas_path"] = None
            merged["processing_version"] = None

    comp = _normalize_component_spec(
        merged,
        effect_id=eid,
        revision=rev,
        canonical_rev=canon_rev,
        canonical_hash=canon_hash,
    )
    spec_path = resolve_safe_path(pdir, comp["spec_path"])
    spec_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(spec_path, comp, sort_keys=True)

    comps[eid] = comp
    _refresh_registry_flags(projects_root, character_id, registry)
    save_component_registry(projects_root, character_id, registry)
    return comp


def remove_vfx_component(
    projects_root: Path,
    character_id: str,
    effect_id: str,
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Remove a component from active component_registry.json (checks skill_set references)."""
    eid = validate_character_id(effect_id)
    pdir = project_dir_for(projects_root, character_id)
    registry = load_component_registry(projects_root, character_id)
    comps = registry.get("components", {})
    if eid not in comps:
        raise FactoryError("COMPONENT_NOT_FOUND", f"Component '{eid}' not found")

    skill_file = pdir / "skill_set.json"
    if not force and skill_file.is_file():
        sdata = json.loads(skill_file.read_text(encoding="utf-8"))
        refs: list[str] = []
        for sid, srec in sdata.get("skills", {}).items():
            if any(layer.get("effect_id") == eid for layer in srec.get("vfx_layers", [])):
                refs.append(sid)
            elif isinstance(srec.get("projectile"), dict) and srec["projectile"].get("effect_id") == eid:
                refs.append(sid)
        if refs:
            raise FactoryError(
                "COMPONENT_REFERENCED",
                f"Component '{eid}' is referenced by skill(s): {sorted(set(refs))}",
            )

    removed = comps.pop(eid)
    _refresh_registry_flags(projects_root, character_id, registry)
    save_component_registry(projects_root, character_id, registry)
    return {"ok": True, "removed": removed}


def list_vfx_components(
    projects_root: Path,
    character_id: str,
    *,
    kind: str | None = None,
) -> list[dict[str, Any]]:
    """List VFX components in deterministic order, optionally filtered by kind."""
    registry = load_component_registry(projects_root, character_id)
    comps = registry.get("components", {})
    out: list[dict[str, Any]] = []
    for eid in sorted(comps.keys()):
        item = dict(comps[eid])
        if kind is not None and item.get("kind") != kind:
            continue
        out.append(item)
    return out


def normalize_component_sheet(
    projects_root: Path,
    character_id: str,
    effect_id: str,
    *,
    grid: Any = None,
    boxes: list[list[int]] | None = None,
    key_color: str | None = None,
    tolerance: int = 80,
    chroma_margin: int = 40,
    fringe_passes: int = 2,
    despill_edge: bool = True,
    preserve_glow: bool = True,
    hard_alpha: bool | None = None,
    cell: tuple[int, int] | None = None,
    pivot: tuple[int, int] | None = None,
    max_page_size: tuple[int, int] = DEFAULT_MAX_ATLAS_PAGE,
    allow_empty_frames: bool = False,
    intentional_empty_frames: list[int] | None = None,
    row_splits: list[int] | None = None,
    col_splits: list[int] | None = None,
    check_key_conflict: bool = True,
) -> dict[str, Any]:
    """Normalize a VFX component sheet into transparent RGBA PNG frames + <=1024x1024 atlas + QA JSON."""
    eid = validate_character_id(effect_id)
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    registry = load_component_registry(projects_root, character_id)
    comps = registry.get("components", {})
    if eid not in comps:
        raise FactoryError("COMPONENT_NOT_FOUND", f"Component '{eid}' not found")
    comp = dict(comps[eid])
    if comp.get("debug_preview_only") or comp.get("kind") == "telegraph":
        raise FactoryError("TELEGRAPH_NOT_NORMALIZABLE", f"Telegraph component '{eid}' is debug preview only")

    sheet_rel = comp.get("sheet_path")
    if not isinstance(sheet_rel, str) or not sheet_rel:
        raise FactoryError("MISSING_SHEET_FILE", f"Component '{eid}' has no sheet_path to normalize")
    src = resolve_safe_path(pdir, sheet_rel)
    if not src.is_file():
        raise FactoryError("MISSING_SHEET_FILE", f"Component '{eid}' sheet missing: {sheet_rel}")

    eff_grid = grid if grid is not None else comp.get("grid")
    eff_boxes = boxes if boxes is not None else comp.get("boxes")
    eff_key = normalize_hex_color(key_color or comp.get("key_color") or proj.get("key_color") or "#00FF00")
    eff_cell = tuple(int(v) for v in cell) if cell is not None else (
        (int(comp["cell"][0]), int(comp["cell"][1])) if comp.get("cell") else None
    )
    eff_pivot = tuple(int(v) for v in pivot) if pivot is not None else None

    rev = validate_revision_id(str(comp["revision"]))
    norm_rel = f"effects/{eid}/{rev}/normalized"
    norm_dir = resolve_safe_path(pdir, norm_rel)

    result = normalize_sheet_to_rgba_atlas(
        src,
        norm_dir,
        sheet_id=eid,
        role_profile="effect",
        grid=eff_grid,
        boxes=eff_boxes,
        frame_count=int(comp.get("frame_count", 1)),
        key_color=eff_key,
        tolerance=tolerance,
        chroma_margin=chroma_margin,
        fringe_passes=fringe_passes,
        despill_edge=despill_edge,
        preserve_glow=preserve_glow,
        hard_alpha=hard_alpha,
        cell=eff_cell,
        pivot=eff_pivot,
        fps=float(comp.get("fps", 12.0)),
        loop=bool(comp.get("loop", False)),
        hold=False,
        anchor_offset=(float(comp["anchor_offset"][0]), float(comp["anchor_offset"][1])),
        max_page_size=max_page_size,
        row_splits=row_splits,
        col_splits=col_splits,
        allow_empty_frames=allow_empty_frames,
        intentional_empty_frames=intentional_empty_frames,
        check_key_conflict=check_key_conflict,
        source_relpath=sheet_rel,
    )

    am = result["atlas_manifest"]
    qa = result["qa"]
    first_page_rel = f"{norm_rel}/{am['pages'][0]['path']}"
    comp["atlas_path"] = first_page_rel
    comp["atlas_manifest_path"] = f"{norm_rel}/atlas_manifest.json"
    comp["normalized_qa_path"] = f"{norm_rel}/normalization_qa.json"
    comp["normalized_frames_dir"] = f"{norm_rel}/frames"
    comp["processing_version"] = PROCESSING_VERSION
    comp["key_color"] = eff_key
    comp["grid"] = list(am["grid"])
    if eff_boxes is not None:
        comp["boxes"] = [[int(v) for v in b] for b in eff_boxes]
    comp["frame_count"] = int(am["frame_count"])
    comp["cell"] = list(am["cell"])
    comp["sheet_sha256"] = am["source_sha256"]
    comp["art_status"] = "VERIFIED" if qa["qa_status"] == "PASS" else "NEEDS_REPAIR"

    spec_path = resolve_safe_path(pdir, comp["spec_path"])
    spec_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(spec_path, comp, sort_keys=True)
    comps[eid] = comp
    _refresh_registry_flags(projects_root, character_id, registry)
    save_component_registry(projects_root, character_id, registry)

    return {
        "ok": result["ok"],
        "character_id": character_id,
        "effect_id": eid,
        "revision": rev,
        "normalized_dir": norm_rel,
        "atlas_path": comp["atlas_path"],
        "atlas_manifest_path": comp["atlas_manifest_path"],
        "normalized_qa_path": comp["normalized_qa_path"],
        "qa": qa,
        "atlas_manifest": am,
        "component": comp,
    }


def load_normalized_component_frames(
    pdir: Path,
    comp: dict[str, Any],
) -> tuple[list[Image.Image], dict[str, Any]]:
    """Strictly load verified normalized transparent RGBA PNG frames from atlas_manifest.json.

    Fails closed if normalized artifacts are missing, stale, non-PNG, or fail QA roundtrip.
    """
    eid = str(comp.get("effect_id") or "unknown")
    am_rel = comp.get("atlas_manifest_path")
    qa_rel = comp.get("normalized_qa_path")
    if not isinstance(am_rel, str) or not am_rel or not isinstance(qa_rel, str) or not qa_rel:
        raise FactoryError("VFX_NOT_NORMALIZED", f"Component '{eid}' lacks normalized atlas_manifest_path/normalization_qa_path")

    am_path = resolve_safe_path(pdir, am_rel)
    qa_path = resolve_safe_path(pdir, qa_rel)
    if not am_path.is_file() or not qa_path.is_file():
        raise FactoryError("VFX_NOT_NORMALIZED", f"Component '{eid}' normalized artifacts missing on disk")

    try:
        am = json.loads(am_path.read_text(encoding="utf-8"))
        qa = json.loads(qa_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        raise FactoryError("VFX_NOT_NORMALIZED", f"Component '{eid}' malformed normalized metadata: {exc}") from exc

    if am.get("processing_version") != PROCESSING_VERSION or qa.get("processing_version") != PROCESSING_VERSION:
        raise FactoryError(
            "STALE_NORMALIZATION_QA",
            f"Component '{eid}' processing_version mismatch (expected {PROCESSING_VERSION})",
        )

    sheet_rel = comp.get("sheet_path")
    if isinstance(sheet_rel, str) and sheet_rel:
        sp = resolve_safe_path(pdir, sheet_rel)
        if sp.is_file():
            actual_src_sha = sha256_file(sp)
            if am.get("source_sha256") != actual_src_sha or qa.get("source_sha256") != actual_src_sha:
                raise FactoryError("STALE_NORMALIZATION_QA", f"Component '{eid}' normalized artifacts are stale vs raw sheet")

    if qa.get("qa_status") != "PASS":
        raise FactoryError("VFX_QA_FAILED", f"Component '{eid}' normalization QA failed: {qa.get('qa_issues')}")
    if not qa.get("atlas_roundtrip_ok", False):
        raise FactoryError("VFX_QA_FAILED", f"Component '{eid}' atlas roundtrip check failed")
    max_key_ratio = float((qa.get("opaque_key_ratio") or {}).get("max", 1.0))
    if max_key_ratio > MAX_OPAQUE_KEY_RATIO:
        raise FactoryError(
            "OPAQUE_KEY_FLOOD",
            f"Component '{eid}' opaque_key_ratio={max_key_ratio:.4f} exceeds {MAX_OPAQUE_KEY_RATIO}",
        )

    base_dir = am_path.parent
    pages: dict[int, Image.Image] = {}
    for p_entry in am.get("pages") or []:
        p_idx = int(p_entry["index"])
        p_file = resolve_safe_path(base_dir, str(p_entry["path"]))
        if not p_file.is_file() or p_file.suffix.lower() != ".png":
            raise FactoryError("RAW_JPEG_IN_RUNTIME", f"Component '{eid}' atlas page must be PNG: {p_entry['path']}")
        if p_entry.get("sha256") and sha256_file(p_file) != p_entry["sha256"]:
            raise FactoryError("CHECKSUM_MISMATCH", f"Component '{eid}' atlas page checksum mismatch: {p_entry['path']}")
        with Image.open(p_file) as pim:
            if pim.format != "PNG":
                raise FactoryError("RAW_JPEG_IN_RUNTIME", f"Component '{eid}' atlas page format must be PNG, got {pim.format}")
            pages[p_idx] = pim.convert("RGBA").copy()

    frames: list[Image.Image] = []
    for fe in am.get("frames") or []:
        p_idx = int(fe["page"])
        x, y, w, h = (int(v) for v in fe["rect"])
        if p_idx not in pages:
            raise FactoryError("OUT_OF_BOUNDS_ATLAS_RECT", f"Component '{eid}' frame references missing page {p_idx}")
        cropped = pages[p_idx].crop((x, y, x + w, y + h))
        if fe.get("decoded_rgba_hash") and _rgba_sha256(cropped) != fe["decoded_rgba_hash"]:
            raise FactoryError("CHECKSUM_MISMATCH", f"Component '{eid}' frame {fe['index']} decoded RGBA hash mismatch")
        frames.append(cropped)

    if not frames:
        raise FactoryError("EMPTY_FRAME_REJECTED", f"Component '{eid}' normalized atlas contains zero frames")

    return frames, {"atlas_manifest": am, "qa": qa}


def assess_component_real_art(pdir: Path, comp: dict[str, Any]) -> dict[str, Any]:
    """Structured real-art readiness check replacing existence-only flags."""
    reasons: list[str] = []
    if comp.get("debug_preview_only") or comp.get("kind") == "telegraph":
        return {
            "file_present": False,
            "normalized_valid": False,
            "render_valid": False,
            "provenance_valid": False,
            "all_valid": False,
            "reasons": ["debug_preview_only"],
        }

    source_kind = str(comp.get("source_kind", "")).strip().lower()
    provenance_valid = source_kind not in _DEBUG_SOURCE_KINDS
    if not provenance_valid:
        reasons.append(f"non_production_source_kind:{source_kind}")

    file_present = False
    for key in ("sheet_path", "atlas_manifest_path", "atlas_path"):
        rel = comp.get(key)
        if isinstance(rel, str) and rel:
            try:
                if resolve_safe_path(pdir, rel).is_file():
                    file_present = True
                    break
            except FactoryError:
                pass
    if not file_present:
        reasons.append("missing_art_file")

    normalized_valid = False
    render_valid = False
    if file_present:
        try:
            frames, meta = load_normalized_component_frames(pdir, comp)
            normalized_valid = True
            qa = meta["qa"]
            max_key = float((qa.get("opaque_key_ratio") or {}).get("max", 1.0))
            if frames and max_key <= MAX_OPAQUE_KEY_RATIO and qa.get("atlas_roundtrip_ok"):
                render_valid = True
            else:
                reasons.append(f"render_qa_failed:opaque_key_ratio={max_key:.4f}")
        except FactoryError as exc:
            reasons.append(f"{exc.code}:{exc.message}")

    all_valid = bool(file_present and normalized_valid and render_valid and provenance_valid)
    return {
        "file_present": file_present,
        "normalized_valid": normalized_valid,
        "render_valid": render_valid,
        "provenance_valid": provenance_valid,
        "all_valid": all_valid,
        "reasons": reasons,
    }


def assess_body_build_real_art(pdir: Path, proj: dict[str, Any]) -> dict[str, Any]:
    """Structured real-art readiness check for the character body build."""
    reasons: list[str] = []
    build_rev = proj.get("current_build_rev")
    if not build_rev:
        return {
            "file_present": False,
            "normalized_valid": False,
            "render_valid": False,
            "provenance_valid": False,
            "all_valid": False,
            "reasons": ["no_current_build_rev"],
        }
    provenance_valid = not bool(
        proj.get("preview_only")
        or proj.get("is_fixture")
        or proj.get("is_placeholder")
        or str(proj.get("source_kind", "")).lower() in _DEBUG_SOURCE_KINDS
    )
    if not provenance_valid:
        reasons.append("non_production_project_provenance")

    bdir = pdir / "builds" / str(build_rev)
    mpath = bdir / "manifest.json"
    file_present = mpath.is_file()
    if not file_present:
        reasons.append("missing_build_manifest")
        return {
            "file_present": False,
            "normalized_valid": False,
            "render_valid": False,
            "provenance_valid": provenance_valid,
            "all_valid": False,
            "reasons": reasons,
        }

    normalized_valid = False
    render_valid = False
    try:
        manifest = json.loads(mpath.read_text(encoding="utf-8"))
        pages = manifest.get("pages") or []
        if pages:
            all_png = True
            for p_entry in pages:
                rel = str(p_entry.get("path") or p_entry.get("file") or "") if isinstance(p_entry, dict) else str(p_entry)
                pp = resolve_safe_path(bdir, rel)
                if not pp.is_file() or pp.suffix.lower() != ".png":
                    all_png = False
                    reasons.append(f"non_png_or_missing_page:{rel}")
                    break
                with Image.open(pp) as pim:
                    if pim.format != "PNG":
                        all_png = False
                        reasons.append(f"invalid_page_format:{rel}")
                        break
                    kr = compute_opaque_key_ratio(pim, str(proj.get("key_color") or "#00FF00"))
                    if kr["opaque_key_ratio"] > MAX_OPAQUE_KEY_RATIO:
                        all_png = False
                        reasons.append(f"opaque_key_flood:{rel}:{kr['opaque_key_ratio']:.4f}")
                        break
            normalized_valid = all_png
            render_valid = all_png and bool(manifest.get("states"))
        else:
            reasons.append("no_atlas_pages")
    except Exception as exc:
        reasons.append(f"build_manifest_error:{exc}")

    all_valid = bool(file_present and normalized_valid and render_valid and provenance_valid)
    return {
        "file_present": file_present,
        "normalized_valid": normalized_valid,
        "render_valid": render_valid,
        "provenance_valid": provenance_valid,
        "all_valid": all_valid,
        "reasons": reasons,
    }


def _has_real_component_art(pdir: Path, comp: dict[str, Any]) -> bool:
    """Backward-compatible helper delegating to structured assess_component_real_art()."""
    return bool(assess_component_real_art(pdir, comp)["all_valid"])


def _has_real_body_build(pdir: Path, proj: dict[str, Any]) -> bool:
    """Backward-compatible helper delegating to structured assess_body_build_real_art()."""
    return bool(assess_body_build_real_art(pdir, proj)["all_valid"])


def _refresh_registry_flags(projects_root: Path, character_id: str, registry: dict[str, Any]) -> None:
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    comps = registry.get("components", {})
    real_non_telegraph = [c for c in comps.values() if c.get("kind") != "telegraph"]
    any_real_vfx = bool(real_non_telegraph) and all(assess_component_real_art(pdir, c)["all_valid"] for c in real_non_telegraph)
    registry[BODY_VFX_ENGINE_VALIDATED_KEY] = True
    registry[BODY_VFX_REAL_ART_VALIDATED_KEY] = bool(assess_body_build_real_art(pdir, proj)["all_valid"] and any_real_vfx)


def validate_vfx_components(projects_root: Path, character_id: str) -> dict[str, Any]:
    """Validate all components with explicit engine vs structured real-art validation separation."""
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    registry = load_component_registry(projects_root, character_id)
    comps = registry.get("components", {})

    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    debug_only_ids: list[str] = []
    missing_art_ids: list[str] = []
    real_art_ids: list[str] = []
    component_assessments: dict[str, dict[str, Any]] = {}

    for eid in sorted(comps.keys()):
        comp = comps[eid]
        try:
            validate_character_id(eid)
        except FactoryError as exc:
            errors.append({"effect_id": eid, "code": exc.code, "message": exc.message})
            continue

        if comp.get("kind") not in COMPONENT_KINDS:
            errors.append({"effect_id": eid, "code": "INVALID_COMPONENT_KIND", "message": f"bad kind {comp.get('kind')!r}"})
        if not _is_finite_num(comp.get("fps")) or float(comp.get("fps", 0)) <= 0:
            errors.append({"effect_id": eid, "code": "INVALID_FPS", "message": "fps must be finite and > 0"})
        if int(comp.get("frame_count", 0)) < 1:
            errors.append({"effect_id": eid, "code": "INVALID_FRAME_COUNT", "message": "frame_count must be >= 1"})
        if not _is_finite_nonneg(comp.get("start_offset_ms", 0)):
            errors.append({"effect_id": eid, "code": "INVALID_OFFSET", "message": "start_offset_ms must be finite >= 0"})

        if comp.get("telegraph") is not None:
            try:
                norm_tg = validate_telegraph_geometry(comp["telegraph"])
                if not norm_tg.get("debug_preview_only"):
                    errors.append({"effect_id": eid, "code": "TELEGRAPH_FLAG_MISSING", "message": "telegraph must be debug_preview_only"})
            except FactoryError as exc:
                errors.append({"effect_id": eid, "code": exc.code, "message": exc.message})

        if comp.get("kind") == "telegraph":
            debug_only_ids.append(eid)
            continue

        # Check sheet path containment and sha256 if recorded
        sheet_rel = comp.get("sheet_path")
        if sheet_rel:
            try:
                sp = resolve_safe_path(pdir, str(sheet_rel))
                if not sp.is_file():
                    errors.append({"effect_id": eid, "code": "MISSING_SHEET_FILE", "message": f"Missing sheet: {sheet_rel}"})
                elif comp.get("sheet_sha256"):
                    actual_sha = sha256_file(sp)
                    if actual_sha != comp["sheet_sha256"]:
                        errors.append({"effect_id": eid, "code": "SHA256_MISMATCH", "message": f"Sheet hash drift on {sheet_rel}"})
            except FactoryError as exc:
                errors.append({"effect_id": eid, "code": exc.code, "message": exc.message})

        assess = assess_component_real_art(pdir, comp)
        component_assessments[eid] = assess
        if assess["all_valid"]:
            real_art_ids.append(eid)
        else:
            missing_art_ids.append(eid)
            warnings.append(
                {
                    "effect_id": eid,
                    "code": "MISSING_VFX_ART" if not assess["file_present"] else "VFX_NOT_NORMALIZED",
                    "message": f"Component '{eid}' not real-art validated: {', '.join(assess['reasons'])}",
                }
            )

    body_assess = assess_body_build_real_art(pdir, proj)
    engine_validated = not errors
    real_art_validated = bool(
        engine_validated
        and body_assess["all_valid"]
        and len(real_art_ids) > 0
        and len(missing_art_ids) == 0
    )

    return {
        "ok": engine_validated,
        "character_id": character_id,
        "components_count": len(comps),
        BODY_VFX_ENGINE_VALIDATED_KEY: engine_validated,
        BODY_VFX_REAL_ART_VALIDATED_KEY: real_art_validated,
        "body_assessment": body_assess,
        "component_assessments": component_assessments,
        "real_art_components": real_art_ids,
        "missing_art_components": missing_art_ids,
        "debug_preview_only_components": debug_only_ids,
        "errors": errors,
        "warnings": warnings,
    }


def _load_body_frames_for_state(
    pdir: Path,
    proj: dict[str, Any],
    body_state: str,
) -> tuple[list[Image.Image], float, list[int], bool, bool]:
    build_rev = proj.get("current_build_rev")
    if not build_rev:
        return [], 12.0, [int(proj["cell"][0]), int(proj["cell"][1])], True, False
    bdir = pdir / "builds" / str(build_rev)
    mpath = bdir / "manifest.json"
    if not mpath.is_file():
        return [], 12.0, [int(proj["cell"][0]), int(proj["cell"][1])], True, False
    manifest = json.loads(mpath.read_text(encoding="utf-8"))
    st_meta = manifest.get("states", {}).get(body_state)
    if not st_meta:
        raise FactoryError("STATE_NOT_FOUND", f"Body state '{body_state}' not found in build '{build_rev}'")
    pages: dict[int, Image.Image] = {}
    raw_pages = manifest.get("pages", [])
    if isinstance(raw_pages, dict):
        page_iter = [(int(k), v) for k, v in raw_pages.items()]
    else:
        page_iter = [(int(p.get("index", i)) if isinstance(p, dict) else i, p) for i, p in enumerate(raw_pages)]
    for p_idx, p_entry in page_iter:
        rel = str(p_entry.get("path") or p_entry.get("file") or "") if isinstance(p_entry, dict) else str(p_entry)
        with Image.open(resolve_safe_path(bdir, rel)) as im:
            pages[p_idx] = im.convert("RGBA").copy()
    frames: list[Image.Image] = []
    for fr in st_meta.get("frames", []):
        if isinstance(fr, (list, tuple)):
            x, y, w, h = int(fr[0]), int(fr[1]), int(fr[2]), int(fr[3])
            p_idx = int(fr[4]) if len(fr) == 5 else 0
        else:
            rect = fr.get("rect") or [fr["x"], fr["y"], fr["w"], fr["h"]]
            x, y, w, h = (int(v) for v in rect)
            p_idx = int(fr.get("page", 0))
        frames.append(pages[p_idx].crop((x, y, x + w, y + h)))
    cell = [int(manifest["cell"][0]), int(manifest["cell"][1])]
    body_hold = bool(st_meta.get("hold", False) or body_state == "defeat")
    body_loop = False if body_hold else bool(st_meta.get("loop", True))
    return frames, float(st_meta.get("fps", 12.0)), cell, body_loop, body_hold


def _slice_component_frames(
    pdir: Path,
    comp: dict[str, Any],
    *,
    projects_root: Path | None = None,
    character_id: str | None = None,
    auto_normalize: bool = True,
) -> tuple[list[Image.Image], bool, dict[str, Any]]:
    """Strict loader replacing horizontal raw-JPEG slicing: uses verified normalized transparent PNG atlases."""
    if comp.get("debug_preview_only") or comp.get("kind") == "telegraph":
        return [], False, {"reason": "debug_preview_only"}
    sheet_rel = comp.get("sheet_path")
    has_norm = bool(comp.get("atlas_manifest_path") and comp.get("normalized_qa_path"))
    if not sheet_rel and not has_norm:
        return [], False, {"reason": "missing_art"}

    try:
        frames, meta = load_normalized_component_frames(pdir, comp)
        return frames, True, {"normalized": True, "qa": meta["qa"], "atlas_manifest": meta["atlas_manifest"]}
    except FactoryError as exc:
        if auto_normalize and projects_root is not None and character_id is not None and sheet_rel:
            norm_res = normalize_component_sheet(
                projects_root,
                character_id,
                str(comp["effect_id"]),
            )
            frames, meta = load_normalized_component_frames(pdir, norm_res["component"])
            return frames, True, {"normalized": True, "auto_normalized": True, "qa": meta["qa"], "atlas_manifest": meta["atlas_manifest"]}
        raise FactoryError(exc.code, exc.message) from exc


def compose_body_and_vfx(
    projects_root: Path,
    character_id: str,
    *,
    body_state: str,
    effect_id: str,
    timestamps_ms: list[float] | None = None,
    output_dir: Path | None = None,
    auto_normalize: bool = True,
    layer_order: str | None = None,
    expand_canvas: bool = True,
    max_opaque_key_ratio: float = MAX_OPAQUE_KEY_RATIO,
) -> dict[str, Any]:
    """Sample a time-synced composite of body animation + verified normalized transparent VFX component."""
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    registry = load_component_registry(projects_root, character_id)
    eid = validate_character_id(effect_id)
    if eid not in registry.get("components", {}):
        raise FactoryError("COMPONENT_NOT_FOUND", f"Component '{eid}' not found")
    comp = registry["components"][eid]

    body_frames, body_fps, cell, body_loop, body_hold = _load_body_frames_for_state(pdir, proj, body_state)
    vfx_frames, has_vfx_art, vfx_load_meta = _slice_component_frames(
        pdir,
        comp,
        projects_root=projects_root,
        character_id=character_id,
        auto_normalize=auto_normalize,
    )
    body_assess = assess_body_build_real_art(pdir, proj)
    has_body_art = bool(body_frames) and bool(body_assess["all_valid"])

    if not body_frames:
        body_frames = [Image.new("RGBA", (cell[0], cell[1]), (0, 0, 0, 0))]
    if not vfx_frames:
        if comp.get("telegraph") is not None:
            tg_im = render_telegraph_debug_overlay((cell[0], cell[1]), comp["telegraph"], (cell[0] // 2, cell[1] // 2))
            vfx_frames = [tg_im]
        else:
            vfx_frames = [Image.new("RGBA", (cell[0], cell[1]), (0, 0, 0, 0))]

    key_color = str(comp.get("key_color") or proj.get("key_color") or "#00FF00")
    eff_layer = layer_order if layer_order is not None else str(comp.get("layer", "vfx_only"))
    ts_list = list(timestamps_ms) if timestamps_ms is not None else [0.0, 100.0, 250.0, 500.0]
    samples: list[dict[str, Any]] = []
    out_dir = Path(output_dir).resolve() if output_dir is not None else None
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)

    max_sample_key_ratio = 0.0
    any_clipped_vfx = False
    all_body_visible = True

    for i, t_ms in enumerate(ts_list):
        sampled = sample_body_vfx_composite(
            body_frames=body_frames,
            body_fps=body_fps,
            vfx_frames=vfx_frames,
            vfx_fps=float(comp["fps"]),
            time_ms=float(t_ms),
            body_loop=body_loop,
            body_hold=body_hold,
            vfx_loop=bool(comp.get("loop", False)),
            vfx_start_ms=float(comp.get("start_offset_ms", 0.0)),
            vfx_offset=(int(comp["anchor_offset"][0]), int(comp["anchor_offset"][1])),
            canvas_size=(cell[0], cell[1]),
            layer_order=eff_layer,
            expand_canvas=expand_canvas,
        )
        k_stats = compute_opaque_key_ratio(sampled["image"], key_color)
        kr = float(k_stats["opaque_key_ratio"])
        max_sample_key_ratio = max(max_sample_key_ratio, kr)
        if sampled["clipped_vfx_pixels"] > 0:
            any_clipped_vfx = True
        if has_body_art and sampled["body_visible_pixels"] == 0:
            all_body_visible = False

        rec: dict[str, Any] = {
            "time_ms": sampled["time_ms"],
            "body_frame_index": sampled["body_frame_index"],
            "vfx_frame_index": sampled["vfx_frame_index"],
            "vfx_active": sampled["vfx_active"],
            "layer_order": sampled["layer_order"],
            "canvas_size": sampled["canvas_size"],
            "canvas_expanded": sampled["canvas_expanded"],
            "body_visible_pixels": sampled["body_visible_pixels"],
            "clipped_vfx_pixels": sampled["clipped_vfx_pixels"],
            "opaque_key_ratio": kr,
            "rgba_sha256": sampled["rgba_sha256"],
        }
        if out_dir is not None:
            fname = f"composite_{i:02d}_{int(round(float(t_ms)))}ms.png"
            atomic_write_bytes(out_dir / fname, encode_deterministic_png(sampled["image"]))
            rec["output_file"] = fname
        samples.append(rec)

    comp_qa_ok = (max_sample_key_ratio <= max_opaque_key_ratio) and (not any_clipped_vfx) and all_body_visible
    real_art_validated = bool(has_body_art and has_vfx_art and not comp.get("debug_preview_only") and comp_qa_ok)

    return {
        "ok": True,
        "character_id": character_id,
        "body_state": body_state,
        "body_loop": body_loop,
        "body_hold": body_hold,
        "effect_id": eid,
        "body_fps": body_fps,
        "vfx_fps": float(comp["fps"]),
        "layer_order": "behind" if str(eff_layer).strip().lower() in BEHIND_LAYER_NAMES else "front",
        "debug_preview_only": bool(comp.get("debug_preview_only")),
        "composite_qa": {
            "opaque_key_ratio_max": round(max_sample_key_ratio, 6),
            "opaque_key_ratio_threshold": max_opaque_key_ratio,
            "any_clipped_vfx": any_clipped_vfx,
            "all_body_visible": all_body_visible,
            "qa_status": "PASS" if comp_qa_ok else "FAIL",
        },
        "vfx_normalization_loaded": bool(vfx_load_meta.get("normalized", False)),
        BODY_VFX_ENGINE_VALIDATED_KEY: True,
        BODY_VFX_REAL_ART_VALIDATED_KEY: real_art_validated,
        "samples": samples,
    }
