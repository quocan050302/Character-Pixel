"""Nearest-neighbor pixel normalization with cross-sheet body-width scale lock and pivot alignment."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from PIL import Image

from character_pixel import STANDARD_CELL, STANDARD_PIVOT
from character_pixel.pipeline.chroma_key import connected_components_mask


class NormalizationError(ValueError):
    """Raised when frames cannot be normalized cleanly into the target cell."""


@dataclass
class NormalizationResult:
    frames_by_state: dict[str, list[Image.Image]]
    qc_by_state: dict[str, dict[str, Any]]
    summary: dict[str, Any]


@dataclass
class _FrameMeasure:
    crop_box: tuple[int, int, int, int]  # (x0, y0, x1_excl, y1_excl)
    total_w: int
    total_h: int
    body_w: int
    body_h: int
    body_box: tuple[int, int, int, int]
    body_cx_in_crop: float
    vfx_overflow: dict[str, int]


def _measure_frame(frame: Image.Image) -> _FrameMeasure:
    rgba = np.array(frame.convert("RGBA"), dtype=np.uint8)
    fg = rgba[:, :, 3] > 0
    if not np.any(fg):
        raise NormalizationError("Cannot normalize an empty transparent frame")

    ys, xs = np.where(fg)
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    total_w = x1 - x0
    total_h = y1 - y0

    sub_fg = fg[y0:y1, x0:x1]
    labels, comp_count, areas = connected_components_mask(sub_fg)
    if comp_count > 1:
        largest_id = int(np.argmax(areas)) + 1
        body_mask = labels == largest_id
        bys, bxs = np.where(body_mask)
        bx0, bx1 = int(bxs.min()), int(bxs.max()) + 1
        by0, by1 = int(bys.min()), int(bys.max()) + 1
    else:
        body_mask = sub_fg
        bx0, by0, bx1, by1 = 0, 0, total_w, total_h

    body_w = bx1 - bx0
    body_h = by1 - by0
    body_cx_in_crop = 0.5 * (bx0 + bx1)
    vfx_overflow = {
        "left": bx0,
        "top": by0,
        "right": total_w - bx1,
        "bottom": total_h - by1,
    }
    return _FrameMeasure(
        crop_box=(x0, y0, x1, y1),
        total_w=total_w,
        total_h=total_h,
        body_w=body_w,
        body_h=body_h,
        body_box=(bx0, by0, bx1, by1),
        body_cx_in_crop=body_cx_in_crop,
        vfx_overflow=vfx_overflow,
    )


def _measure_canonical_width(canonical_image: Image.Image) -> int | None:
    rgba = np.array(canonical_image.convert("RGBA"), dtype=np.uint8)
    fg = rgba[:, :, 3] > 0
    if not np.any(fg):
        return None
    _, xs = np.where(fg)
    return int(xs.max() - xs.min() + 1)


def normalize_character_states(
    state_frames: dict[str, list[Image.Image]],
    *,
    cell_size: tuple[int, int] = STANDARD_CELL,
    pivot: tuple[int, int] = STANDARD_PIVOT,
    reference_state: str = "idle",
    target_body_width: int | None = None,
    canonical_image: Image.Image | None = None,
    safe_margin: int = 4,
    scale_overrides: dict[str, float] | None = None,
    pixel_profile: bool = True,
) -> NormalizationResult:
    """Normalize all states to a shared pixel grid using cross-sheet body-width scale lock.

    Critical invariant: scale is locked to core body width (never raw bounding height alone),
    preventing vertical collapse animations like `defeat` from shrinking or blowing up.
    """
    if not state_frames:
        raise NormalizationError("No states provided for normalization")

    cell_w, cell_h = int(cell_size[0]), int(cell_size[1])
    pivot_x, pivot_y = int(pivot[0]), int(pivot[1])
    max_fit_w = max(1, cell_w - 2 * safe_margin)
    max_fit_h = max(1, pivot_y - safe_margin)

    measures_by_state: dict[str, list[_FrameMeasure]] = {}
    for st_name, frames in state_frames.items():
        if not frames:
            raise NormalizationError(f"State '{st_name}' has zero frames")
        measures_by_state[st_name] = [_measure_frame(fr) for fr in frames]

    ref_name = reference_state if reference_state in measures_by_state else next(iter(measures_by_state))

    # Determine canonical target body width in destination pixels
    if target_body_width is not None:
        resolved_target_w = min(int(target_body_width), max_fit_w)
        target_w_source = "config_target_body_width"
    elif canonical_image is not None:
        can_w = _measure_canonical_width(canonical_image)
        if can_w is not None:
            resolved_target_w = min(can_w, max_fit_w)
            target_w_source = "canonical_sprite_width"
        else:
            resolved_target_w = max(1, int(round(max_fit_w * 0.94)))
            target_w_source = "cell_default_ratio"
    else:
        resolved_target_w = max(1, int(round(max_fit_w * 0.94)))
        target_w_source = "cell_default_ratio"

    ref_measures = measures_by_state[ref_name]
    ref_med_body_w = float(np.median([m.body_w for m in ref_measures]))
    ref_raw_scale = resolved_target_w / max(1.0, ref_med_body_w)

    overrides = scale_overrides or {}
    normalized_by_state: dict[str, list[Image.Image]] = {}
    qc_by_state: dict[str, dict[str, Any]] = {}

    all_body_drifts: list[float] = []
    all_foot_drifts: list[int] = []
    any_semi_alpha = 0
    any_edge_touch = 0

    for st_name, frames in state_frames.items():
        st_measures = measures_by_state[st_name]
        med_body_w = float(np.median([m.body_w for m in st_measures]))
        med_body_h = float(np.median([m.body_h for m in st_measures]))

        if st_name in overrides and overrides[st_name] is not None:
            desired_scale = float(overrides[st_name])
            scale_policy = "explicit_scale_override"
        else:
            # Cross-sheet body-width lock: scale matches canonical body width across sheets
            # regardless of raw sheet resolution (e.g. 1x3 hit vs 2x3 idle) or vertical collapse (defeat).
            desired_scale = resolved_target_w / max(1.0, med_body_w)
            scale_policy = f"cross_sheet_body_width_lock_to_{ref_name}"

        max_total_w = max(m.total_w for m in st_measures)
        max_total_h = max(m.total_h for m in st_measures)
        fit_cap_w = max_fit_w / float(max_total_w)
        fit_cap_h = max_fit_h / float(max_total_h)
        max_safe_scale = min(fit_cap_w, fit_cap_h)

        scale_clamped = desired_scale > max_safe_scale
        applied_scale = min(desired_scale, max_safe_scale)

        out_frames: list[Image.Image] = []
        frame_qc_list: list[dict[str, Any]] = []

        for idx, (frame, m) in enumerate(zip(frames, st_measures)):
            cropped = frame.crop(m.crop_box)
            new_w = max(1, int(round(m.total_w * applied_scale)))
            new_h = max(1, int(round(m.total_h * applied_scale)))
            new_w = min(new_w, cell_w)
            new_h = min(new_h, cell_h)

            # Strict nearest-neighbor resampling to preserve crisp pixel grid
            resized = cropped.resize((new_w, new_h), resample=Image.Resampling.NEAREST)
            r_arr = np.array(resized.convert("RGBA"), dtype=np.uint8)
            if pixel_profile:
                r_arr[:, :, 3] = np.where(r_arr[:, :, 3] >= 128, np.uint8(255), np.uint8(0))
            r_arr[r_arr[:, :, 3] == 0, :3] = 0
            resized = Image.fromarray(r_arr, mode="RGBA")

            # Anchor foot baseline to pivot_y and center horizontal mass/frame on pivot_x
            paste_x = int(round(pivot_x - (new_w / 2.0)))
            paste_y = int(pivot_y - new_h)

            # Clamp inside safe margin so edge_touch stays False unless sprite fills entire cell
            if new_w <= cell_w - 2 * safe_margin:
                paste_x = max(safe_margin, min(paste_x, cell_w - safe_margin - new_w))
            else:
                paste_x = max(0, min(paste_x, cell_w - new_w))

            if new_h <= cell_h - 2 * safe_margin:
                paste_y = max(safe_margin, min(paste_y, cell_h - safe_margin - new_h))
            else:
                paste_y = max(0, min(paste_y, cell_h - new_h))

            canvas = Image.new("RGBA", (cell_w, cell_h), (0, 0, 0, 0))
            canvas.paste(resized, (paste_x, paste_y))

            c_arr = np.array(canvas, dtype=np.uint8)
            fg = c_arr[:, :, 3] > 0
            ys, xs = np.where(fg)
            if len(xs) == 0:
                raise NormalizationError(f"Frame {st_name}[{idx}] became empty after normalization")

            fx0, fx1 = int(xs.min()), int(xs.max())
            fy0, fy1 = int(ys.min()), int(ys.max())
            bottom_y = fy1 + 1
            foot_drift = bottom_y - pivot_y
            # Body center in destination canvas
            scaled_body_cx = paste_x + (m.body_cx_in_crop * applied_scale)
            body_drift = round(float(scaled_body_cx - pivot_x), 2)
            semi_alpha = int(((c_arr[:, :, 3] > 0) & (c_arr[:, :, 3] < 255)).sum())
            edge_touch = bool(fx0 == 0 or fy0 == 0 or fx1 == cell_w - 1 or fy1 == cell_h - 1)

            scaled_vfx_extents = {
                "left": int(round(m.vfx_overflow["left"] * applied_scale)),
                "top": int(round(m.vfx_overflow["top"] * applied_scale)),
                "right": int(round(m.vfx_overflow["right"] * applied_scale)),
                "bottom": int(round(m.vfx_overflow["bottom"] * applied_scale)),
            }

            all_body_drifts.append(abs(body_drift))
            all_foot_drifts.append(abs(foot_drift))
            any_semi_alpha += semi_alpha
            if edge_touch:
                any_edge_touch += 1

            out_frames.append(canvas)
            frame_qc_list.append(
                {
                    "frame": idx,
                    "raw_bbox_size": [m.total_w, m.total_h],
                    "raw_body_size": [m.body_w, m.body_h],
                    "fitted_size": [new_w, new_h],
                    "paste_pos": [paste_x, paste_y],
                    "bottom_y": bottom_y,
                    "foot_baseline_drift_px": foot_drift,
                    "body_drift_px": body_drift,
                    "vfx_extents_px": scaled_vfx_extents,
                    "semi_alpha_pixels": semi_alpha,
                    "edge_touch": edge_touch,
                }
            )

        normalized_by_state[st_name] = out_frames
        qc_by_state[st_name] = {
            "scale_policy": scale_policy,
            "desired_scale": round(desired_scale, 4),
            "applied_scale": round(applied_scale, 4),
            "scale_clamped": scale_clamped,
            "median_raw_body_width": round(med_body_w, 2),
            "median_raw_body_height": round(med_body_h, 2),
            "max_body_drift_px": round(max(abs(f["body_drift_px"]) for f in frame_qc_list), 2),
            "max_foot_baseline_drift_px": max(abs(f["foot_baseline_drift_px"]) for f in frame_qc_list),
            "semi_alpha_pixels": sum(f["semi_alpha_pixels"] for f in frame_qc_list),
            "edge_touch_frames": sum(1 for f in frame_qc_list if f["edge_touch"]),
            "frames": frame_qc_list,
        }

    summary = {
        "cell": [cell_w, cell_h],
        "pivot": [pivot_x, pivot_y],
        "resampling": "NEAREST",
        "reference_state": ref_name,
        "target_body_width": resolved_target_w,
        "target_body_width_source": target_w_source,
        "reference_scale": round(ref_raw_scale, 4),
        "max_body_drift_px": round(max(all_body_drifts) if all_body_drifts else 0.0, 2),
        "max_foot_baseline_drift_px": max(all_foot_drifts) if all_foot_drifts else 0,
        "total_semi_alpha_pixels": any_semi_alpha,
        "total_edge_touch_frames": any_edge_touch,
    }
    return NormalizationResult(
        frames_by_state=normalized_by_state,
        qc_by_state=qc_by_state,
        summary=summary,
    )
