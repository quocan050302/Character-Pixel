"""Nearest-neighbor pixel normalization with body/landmark anchor, per-frame offsets, and strict QC."""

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
    crop_box: tuple[int, int, int, int]  # (x0, y0, x1_excl, y1_excl) in raw frame coords
    total_w: int
    total_h: int
    body_w: int
    body_h: int
    body_box: tuple[int, int, int, int]  # (bx0, by0, bx1_excl, by1_excl) relative to crop_box
    body_box_source: str  # "explicit" | "largest_component" | "full_bbox"
    body_cx_in_crop: float
    body_bottom_in_crop: int
    body_area_px: int
    vfx_overflow: dict[str, int]


def _measure_frame(
    frame: Image.Image,
    *,
    explicit_body_box: tuple[int, int, int, int] | None = None,
) -> _FrameMeasure:
    rgba = np.array(frame.convert("RGBA"), dtype=np.uint8)
    fh, fw, _ = rgba.shape
    fg = rgba[:, :, 3] > 0
    if not np.any(fg):
        raise NormalizationError("Cannot normalize an empty transparent frame")

    ys, xs = np.where(fg)
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    total_w = x1 - x0
    total_h = y1 - y0

    sub_fg = fg[y0:y1, x0:x1]

    if explicit_body_box is not None:
        ex0, ey0, ex1, ey1 = (int(v) for v in explicit_body_box)
        if ex1 <= ex0 or ey1 <= ey0:
            raise NormalizationError(f"Invalid explicit body_box: {explicit_body_box!r}")
        # Clamp explicit body box into frame bounds and convert to crop-relative coordinates
        ex0_c = max(0, min(ex0, fw - 1))
        ey0_c = max(0, min(ey0, fh - 1))
        ex1_c = max(ex0_c + 1, min(ex1, fw))
        ey1_c = max(ey0_c + 1, min(ey1, fh))
        bx0 = max(0, ex0_c - x0)
        by0 = max(0, ey0_c - y0)
        bx1 = min(total_w, ex1_c - x0)
        by1 = min(total_h, ey1_c - y0)
        if bx1 <= bx0 or by1 <= by0:
            raise NormalizationError(
                f"Explicit body_box {explicit_body_box!r} does not intersect foreground crop {(x0, y0, x1, y1)}"
            )
        body_mask = sub_fg[by0:by1, bx0:bx1]
        body_area_px = int(body_mask.sum())
        if body_area_px == 0:
            raise NormalizationError(f"Explicit body_box {explicit_body_box!r} contains zero opaque pixels")
        body_box_source = "explicit"
    else:
        labels, comp_count, areas = connected_components_mask(sub_fg)
        if comp_count > 1:
            largest_id = int(np.argmax(areas)) + 1
            body_mask = labels == largest_id
            bys, bxs = np.where(body_mask)
            bx0, bx1 = int(bxs.min()), int(bxs.max()) + 1
            by0, by1 = int(bys.min()), int(bys.max()) + 1
            body_area_px = int(areas[largest_id - 1])
            body_box_source = "largest_component"
        else:
            body_mask = sub_fg
            bx0, by0, bx1, by1 = 0, 0, total_w, total_h
            body_area_px = int(sub_fg.sum())
            body_box_source = "full_bbox"

    body_w = bx1 - bx0
    body_h = by1 - by0
    body_cx_in_crop = 0.5 * (bx0 + bx1)
    body_bottom_in_crop = by1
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
        body_box_source=body_box_source,
        body_cx_in_crop=body_cx_in_crop,
        body_bottom_in_crop=body_bottom_in_crop,
        body_area_px=body_area_px,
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
    frame_scale_modes: dict[str, str] | None = None,
    frame_overrides: dict[str, dict[int, dict[str, Any]]] | None = None,
    vfx_separation_flags: dict[str, bool] | None = None,
    vfx_notes: dict[str, str] | None = None,
    max_body_scale_drift_pct: float = 8.0,
    max_body_drift_px: float = 2.0,
    max_foot_drift_px: int = 1,
    pixel_profile: bool = True,
) -> NormalizationResult:
    """Normalize all states to a shared pixel grid with body/landmark anchoring and honest QC.

    Critical invariants:
    - Scale locks to body/landmark bbox (never raw bounding height alone or detached VFX).
    - Horizontal anchor aligns body bbox center (not total sprite+VFX bbox center) to pivot_x.
    - Vertical anchor aligns body foot baseline to pivot_y + explicit per-frame anchor_offset_y.
    - Explicit airborne frames preserve vertical offset rather than being forced onto ground baseline.
    - Never reports a misleading PASS when a state is clamped, shrunk, or drifts beyond tolerance.
    """
    if not state_frames:
        raise NormalizationError("No states provided for normalization")

    cell_w, cell_h = int(cell_size[0]), int(cell_size[1])
    pivot_x, pivot_y = int(pivot[0]), int(pivot[1])
    max_fit_w = max(1, cell_w - 2 * safe_margin)
    max_fit_h = max(1, pivot_y - safe_margin)

    f_overrides_all = frame_overrides or {}
    scale_modes = frame_scale_modes or {}
    vfx_flags = vfx_separation_flags or {}
    vfx_note_map = vfx_notes or {}

    measures_by_state: dict[str, list[_FrameMeasure]] = {}
    for st_name, frames in state_frames.items():
        if not frames:
            raise NormalizationError(f"State '{st_name}' has zero frames")
        st_f_ovr = f_overrides_all.get(st_name, {})
        st_measures: list[_FrameMeasure] = []
        for idx, fr in enumerate(frames):
            f_ovr = st_f_ovr.get(idx, {})
            explicit_bb = tuple(f_ovr["body_box"]) if f_ovr.get("body_box") is not None else None
            st_measures.append(_measure_frame(fr, explicit_body_box=explicit_bb))
        measures_by_state[st_name] = st_measures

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
    ref_scaled_body_sqrt_area = float(np.median([np.sqrt(m.body_area_px) * ref_raw_scale for m in ref_measures]))

    overrides = scale_overrides or {}
    normalized_by_state: dict[str, list[Image.Image]] = {}
    qc_by_state: dict[str, dict[str, Any]] = {}

    all_body_drifts: list[float] = []
    all_foot_drifts: list[int] = []
    any_semi_alpha = 0
    any_edge_touch = 0
    warning_states: list[str] = []
    failing_states: list[str] = []
    vfx_required_states: list[str] = []

    for st_name, frames in state_frames.items():
        st_measures = measures_by_state[st_name]
        st_f_ovr = f_overrides_all.get(st_name, {})
        st_mode = scale_modes.get(st_name, "state")
        if st_mode not in ("state", "per_frame_body"):
            raise NormalizationError(f"Unsupported frame_scale_mode {st_mode!r} for state '{st_name}'")

        med_body_w = float(np.median([m.body_w for m in st_measures]))
        med_body_h = float(np.median([m.body_h for m in st_measures]))

        if st_name in overrides and overrides[st_name] is not None:
            state_desired_scale = float(overrides[st_name])
            scale_policy = "explicit_scale_override"
        elif st_mode == "per_frame_body":
            state_desired_scale = resolved_target_w / max(1.0, med_body_w)
            scale_policy = f"per_frame_body_lock_to_{ref_name}"
        else:
            # Cross-sheet body-width lock: scale matches canonical body width across sheets
            # regardless of raw sheet resolution (e.g. 1x3 hit vs 2x3 idle) or vertical collapse (defeat).
            state_desired_scale = resolved_target_w / max(1.0, med_body_w)
            scale_policy = f"cross_sheet_body_width_lock_to_{ref_name}"

        max_total_w = max(m.total_w for m in st_measures)
        max_total_h = max(m.total_h for m in st_measures)
        state_max_safe_scale = min(max_fit_w / float(max_total_w), max_fit_h / float(max_total_h))
        state_applied_scale = min(state_desired_scale, state_max_safe_scale)

        out_frames: list[Image.Image] = []
        frame_qc_list: list[dict[str, Any]] = []
        clamped_frames = 0
        anchor_clamped_frames = 0
        airborne_frames: list[int] = []
        body_scale_ratios: list[float] = []
        has_vfx_overflow = False

        for idx, (frame, m) in enumerate(zip(frames, st_measures)):
            f_ovr = st_f_ovr.get(idx, {})
            anchor_off = f_ovr.get("anchor_offset", [0, 0])
            off_x, off_y = int(anchor_off[0]), int(anchor_off[1])
            airborne = bool(f_ovr.get("airborne", False))
            if airborne:
                airborne_frames.append(idx)

            # Determine desired & clamped scale for this frame
            if f_ovr.get("scale_override") is not None:
                f_desired = float(f_ovr["scale_override"])
            elif st_mode == "per_frame_body":
                f_desired = resolved_target_w / max(1.0, float(m.body_w))
            else:
                f_desired = state_desired_scale

            f_fit_w = max_fit_w / float(m.total_w)
            f_fit_h = max_fit_h / float(m.total_h)
            if st_mode == "per_frame_body" or f_ovr.get("scale_override") is not None:
                f_max_safe = min(f_fit_w, f_fit_h)
                f_scale_clamped = f_desired > f_max_safe
                applied_scale = min(f_desired, f_max_safe)
            else:
                f_scale_clamped = state_desired_scale > state_max_safe_scale
                applied_scale = state_applied_scale

            if f_scale_clamped:
                clamped_frames += 1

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

            # Anchor horizontally on BODY center when body is separated from VFX
            # (explicit body_box or disconnected components), or exact cell center
            # when the whole frame is a single body component (preserves 0px rounding
            # parity with POC-03 golden baselines).
            expected_cx = pivot_x + off_x
            expected_bottom_y = pivot_y + off_y

            if m.body_box_source in ("explicit", "largest_component"):
                ideal_paste_x = int(round(expected_cx - (m.body_cx_in_crop * applied_scale)))
            else:
                ideal_paste_x = int(round(expected_cx - (new_w / 2.0)))

            if m.body_box_source == "explicit":
                ideal_paste_y = int(round(expected_bottom_y - (m.body_bottom_in_crop * applied_scale)))
            else:
                ideal_paste_y = int(round(expected_bottom_y - new_h))

            # Clamp inside safe margin so edge_touch stays False unless sprite fills cell
            if new_w <= cell_w - 2 * safe_margin:
                paste_x = max(safe_margin, min(ideal_paste_x, cell_w - safe_margin - new_w))
            else:
                paste_x = max(0, min(ideal_paste_x, cell_w - new_w))

            if new_h <= cell_h - 2 * safe_margin:
                paste_y = max(safe_margin, min(ideal_paste_y, cell_h - safe_margin - new_h))
            else:
                paste_y = max(0, min(ideal_paste_y, cell_h - new_h))

            anchor_clamped = (paste_x != ideal_paste_x) or (paste_y != ideal_paste_y)
            if anchor_clamped:
                anchor_clamped_frames += 1

            canvas = Image.new("RGBA", (cell_w, cell_h), (0, 0, 0, 0))
            canvas.paste(resized, (paste_x, paste_y))

            c_arr = np.array(canvas, dtype=np.uint8)
            fg = c_arr[:, :, 3] > 0
            ys, xs = np.where(fg)
            if len(xs) == 0:
                raise NormalizationError(f"Frame {st_name}[{idx}] became empty after normalization")

            fx0, fx1 = int(xs.min()), int(xs.max())
            fy0, fy1 = int(ys.min()), int(ys.max())
            sprite_bottom_y = fy1 + 1
            scaled_body_bottom = int(round(paste_y + (m.body_bottom_in_crop * applied_scale)))
            foot_drift = scaled_body_bottom - expected_bottom_y

            scaled_body_cx = paste_x + (m.body_cx_in_crop * applied_scale)
            body_drift = round(float(scaled_body_cx - expected_cx), 2)
            semi_alpha = int(((c_arr[:, :, 3] > 0) & (c_arr[:, :, 3] < 255)).sum())
            edge_touch = bool(fx0 == 0 or fy0 == 0 or fx1 == cell_w - 1 or fy1 == cell_h - 1)

            scaled_vfx_extents = {
                "left": int(round(m.vfx_overflow["left"] * applied_scale)),
                "top": int(round(m.vfx_overflow["top"] * applied_scale)),
                "right": int(round(m.vfx_overflow["right"] * applied_scale)),
                "bottom": int(round(m.vfx_overflow["bottom"] * applied_scale)),
            }
            if any(v > 0 for v in scaled_vfx_extents.values()):
                has_vfx_overflow = True

            # Body scale ratio vs reference state (using actual rendered body area sqrt and scale factor)
            scale_ratio_vs_ref = applied_scale / max(1e-6, ref_raw_scale)
            body_scale_drift_pct = round((scale_ratio_vs_ref - 1.0) * 100.0, 2)
            body_area_ratio_vs_ref = round(
                (np.sqrt(m.body_area_px) * applied_scale) / max(1e-6, ref_scaled_body_sqrt_area),
                4,
            )
            body_scale_ratios.append(scale_ratio_vs_ref)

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
                    "body_box_in_crop": list(m.body_box),
                    "body_box_source": m.body_box_source,
                    "fitted_size": [new_w, new_h],
                    "paste_pos": [paste_x, paste_y],
                    "bottom_y": scaled_body_bottom if m.body_box_source == "explicit" else sprite_bottom_y,
                    "expected_bottom_y": expected_bottom_y,
                    "sprite_bottom_y": sprite_bottom_y,
                    "foot_baseline_drift_px": foot_drift,
                    "body_drift_px": body_drift,
                    "anchor_offset_px": [off_x, off_y],
                    "airborne": airborne,
                    "anchor_clamped": anchor_clamped,
                    "desired_scale": round(f_desired, 4),
                    "applied_scale": round(applied_scale, 4),
                    "scale_clamped": f_scale_clamped,
                    "scale_ratio_vs_ref": round(scale_ratio_vs_ref, 4),
                    "body_scale_drift_pct": body_scale_drift_pct,
                    "body_area_ratio_vs_ref": body_area_ratio_vs_ref,
                    "vfx_extents_px": scaled_vfx_extents,
                    "semi_alpha_pixels": semi_alpha,
                    "edge_touch": edge_touch,
                }
            )

        st_max_body_drift = round(max(abs(f["body_drift_px"]) for f in frame_qc_list), 2)
        st_max_foot_drift = max(abs(f["foot_baseline_drift_px"]) for f in frame_qc_list)
        st_semi = sum(f["semi_alpha_pixels"] for f in frame_qc_list)
        st_edge = sum(1 for f in frame_qc_list if f["edge_touch"])
        med_scale_applied = float(np.median([f["applied_scale"] for f in frame_qc_list]))
        med_ratio = float(np.median(body_scale_ratios))
        min_ratio = float(min(body_scale_ratios))
        max_ratio = float(max(body_scale_ratios))
        explicit_vfx_req = bool(vfx_flags.get(st_name, False))
        scale_clamped = clamped_frames > 0
        vfx_sep_required = explicit_vfx_req or (scale_clamped and has_vfx_overflow)

        qc_reasons: list[str] = []
        qc_status = "PASS"

        if st_edge > 0:
            qc_status = "FAIL"
            qc_reasons.append(f"{st_edge} edge-touch frame(s)")
        if st_semi > 0 and pixel_profile:
            qc_status = "FAIL"
            qc_reasons.append(f"{st_semi} semi-alpha pixel(s)")
        if st_max_foot_drift > max_foot_drift_px:
            qc_status = "FAIL"
            qc_reasons.append(
                f"foot baseline drift {st_max_foot_drift}px exceeds {max_foot_drift_px}px"
            )
        if st_max_body_drift > max_body_drift_px:
            if qc_status == "PASS":
                qc_status = "WARN"
            qc_reasons.append(
                f"body center drift {st_max_body_drift}px exceeds {max_body_drift_px}px"
            )
        if scale_clamped:
            if qc_status == "PASS":
                qc_status = "WARN"
            qc_reasons.append(
                f"scale clamped on {clamped_frames}/{len(frames)} frame(s) (desired {state_desired_scale:.4f}, median applied {med_scale_applied:.4f})"
            )
        if anchor_clamped_frames > 0:
            if qc_status == "PASS":
                qc_status = "WARN"
            qc_reasons.append(f"anchor clamped to safe margin on {anchor_clamped_frames}/{len(frames)} frame(s)")
        if abs((med_ratio - 1.0) * 100.0) > max_body_scale_drift_pct:
            if qc_status == "PASS":
                qc_status = "WARN"
            qc_reasons.append(
                f"median scale ratio vs {ref_name} is {med_ratio:.3f} ({(med_ratio - 1.0) * 100:+.1f}%)"
            )
        if vfx_sep_required:
            vfx_required_states.append(st_name)
            if qc_status == "PASS":
                qc_status = "WARN"
            qc_reasons.append("separate VFX authoring required")

        if qc_status == "FAIL":
            failing_states.append(st_name)
        elif qc_status == "WARN":
            warning_states.append(st_name)

        normalized_by_state[st_name] = out_frames
        qc_by_state[st_name] = {
            "scale_policy": scale_policy,
            "frame_scale_mode": st_mode,
            "desired_scale": round(state_desired_scale, 4),
            "applied_scale": round(med_scale_applied if st_mode == "per_frame_body" else state_applied_scale, 4),
            "scale_clamped": scale_clamped,
            "scale_clamped_frames": clamped_frames,
            "anchor_clamped_frames": anchor_clamped_frames,
            "median_raw_body_width": round(med_body_w, 2),
            "median_raw_body_height": round(med_body_h, 2),
            "median_scale_ratio_vs_ref": round(med_ratio, 4),
            "min_scale_ratio_vs_ref": round(min_ratio, 4),
            "max_scale_ratio_vs_ref": round(max_ratio, 4),
            "max_body_drift_px": st_max_body_drift,
            "max_foot_baseline_drift_px": st_max_foot_drift,
            "semi_alpha_pixels": st_semi,
            "edge_touch_frames": st_edge,
            "airborne_frames": airborne_frames,
            "vfx_separation_required": vfx_sep_required,
            "vfx_note": vfx_note_map.get(st_name),
            "qc_status": qc_status,
            "qc_reasons": qc_reasons,
            "frames": frame_qc_list,
        }

    overall_qc_status = "FAIL" if failing_states else ("WARN" if warning_states else "PASS")
    summary = {
        "cell": [cell_w, cell_h],
        "pivot": [pivot_x, pivot_y],
        "resampling": "NEAREST",
        "anchor_mode": "body_center_and_foot_baseline",
        "reference_state": ref_name,
        "target_body_width": resolved_target_w,
        "target_body_width_source": target_w_source,
        "reference_scale": round(ref_raw_scale, 4),
        "max_body_drift_px": round(max(all_body_drifts) if all_body_drifts else 0.0, 2),
        "max_foot_baseline_drift_px": max(all_foot_drifts) if all_foot_drifts else 0,
        "total_semi_alpha_pixels": any_semi_alpha,
        "total_edge_touch_frames": any_edge_touch,
        "normalization_qc_status": overall_qc_status,
        "warning_states": warning_states,
        "failing_states": failing_states,
        "vfx_separation_required_states": vfx_required_states,
        "misleading_pass_prevented": overall_qc_status != "PASS",
    }
    return NormalizationResult(
        frames_by_state=normalized_by_state,
        qc_by_state=qc_by_state,
        summary=summary,
    )
