"""R5: Machine QC, failure classification, targeted repair/rollback, and decoupled 5-gate evaluator."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from character_pixel.config import (
    atomic_write_bytes,
    atomic_write_json,
    parse_json_strict,
    sha256_file,
    to_relative_posix,
)
from character_pixel.factory.planner import load_animation_plan, save_animation_plan
from character_pixel.factory.project import load_project, project_dir_for, save_project
from character_pixel.factory.security import (
    FactoryError,
    next_revision_id,
    resolve_safe_path,
    validate_image_file,
    validate_revision_id,
)
from character_pixel.pipeline.atlas_pack import encode_deterministic_png
from character_pixel.pipeline.chroma_key import chroma_key_image
from character_pixel.pipeline.extract_frames import extract_frames

QC_SCHEMA_VERSION = "2.0.0"

QC_ISSUE_TAXONOMY: tuple[str, ...] = (
    "deterministic_postprocess",
    "ai_art_failure",
    "semantic_identity",
    "animation_temporal",
    "vfx_separation",
    "provider_failure",
    "input_blocked",
    "manual_review_required",
)


def _frame_hash_array(img: Image.Image, thumb: int = 32) -> np.ndarray:
    small = img.convert("RGBA").resize((thumb, thumb), Image.Resampling.NEAREST)
    return np.array(small, dtype=np.int16)


def _detect_duplicates(frames: list[Image.Image]) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """Return (exact_duplicate_pairs, near_duplicate_pairs) across 0-based frame indices."""
    exact: list[tuple[int, int]] = []
    near: list[tuple[int, int]] = []
    arrs = [_frame_hash_array(fr) for fr in frames]
    for i in range(len(arrs)):
        for j in range(i + 1, len(arrs)):
            diff = np.abs(arrs[i] - arrs[j]).mean()
            if diff == 0.0:
                exact.append((i, j))
            elif diff < 1.5:
                near.append((i, j))
    return exact, near


def _compute_loop_seam_diff(frames: list[Image.Image]) -> float:
    """Measure mean RGBA difference between final frame and frame 0 on foreground union."""
    if len(frames) < 2:
        return 0.0
    a = _frame_hash_array(frames[0], thumb=48)
    b = _frame_hash_array(frames[-1], thumb=48)
    fg = (a[:, :, 3] > 0) | (b[:, :, 3] > 0)
    if not np.any(fg):
        return 0.0
    return round(float(np.abs(a[fg] - b[fg]).mean()), 2)


def _detect_row_repeats(
    frames: list[Image.Image],
    *,
    rows: int,
    cols: int,
    threshold: float = 2.5,
) -> list[dict[str, Any]]:
    """Detect repeated/mirrored animation rows (0-based row and frame indices)."""
    if rows < 2 or cols < 2 or len(frames) < rows * cols:
        return []
    arrs = [_frame_hash_array(fr, thumb=32) for fr in frames[: rows * cols]]
    repeats: list[dict[str, Any]] = []
    for r1 in range(rows):
        for r2 in range(r1 + 1, rows):
            diffs = []
            pairs = []
            for c in range(cols):
                i1 = r1 * cols + c
                i2 = r2 * cols + c
                diffs.append(float(np.abs(arrs[i1] - arrs[i2]).mean()))
                pairs.append([i1, i2])
            mean_diff = sum(diffs) / max(1, len(diffs))
            if mean_diff <= threshold:
                repeats.append(
                    {
                        "rows": [r1, r2],
                        "mean_diff": round(mean_diff, 3),
                        "frame_pairs": pairs,
                    }
                )
    return repeats


def _estimate_horizontal_skew(img: Image.Image) -> float | None:
    """Heuristic horizontal mass asymmetry relative to bbox center (-1 left .. +1 right).

    Returns None when empty or nearly symmetric so neutral poses avoid false positives.
    """
    arr = np.array(img.convert("RGBA"), dtype=np.uint8)
    fg = arr[:, :, 3] > 0
    if int(fg.sum()) < 16:
        return None
    ys, xs = np.where(fg)
    x0, x1 = float(xs.min()), float(xs.max())
    span = x1 - x0
    if span < 4.0:
        return None
    com_x = float(xs.mean())
    bbox_cx = 0.5 * (x0 + x1)
    skew = (com_x - bbox_cx) / (0.5 * span)
    return round(skew, 4)


def _detect_facing_inconsistency(
    frames: list[Image.Image],
    *,
    expected_facing: str | None = None,
    min_skew: float = 0.14,
) -> dict[str, Any]:
    """Flag frames whose horizontal mass skew strongly flips opposite the majority/expected facing."""
    if expected_facing in ("front", "back"):
        return {"checked": False, "reason": f"skipped_for_{expected_facing}_facing", "flagged_frames": [], "skews": []}
    skews: list[float | None] = [_estimate_horizontal_skew(fr) for fr in frames]
    strong = [s for s in skews if s is not None and abs(s) >= min_skew]
    if len(strong) < 2:
        return {"checked": True, "baseline_sign": 0, "flagged_frames": [], "skews": skews}
    med = float(np.median(strong))
    if abs(med) < min_skew:
        return {"checked": True, "baseline_sign": 0, "flagged_frames": [], "skews": skews}
    base_sign = 1 if med > 0 else -1
    flagged = [
        idx
        for idx, s in enumerate(skews)
        if s is not None and abs(s) >= min_skew and ((1 if s > 0 else -1) != base_sign)
    ]
    return {
        "checked": True,
        "baseline_sign": base_sign,
        "median_skew": round(med, 4),
        "flagged_frames": flagged,
        "skews": skews,
    }


def _measure_corner_chroma_uniformity(rgb: np.ndarray, key_rgb: tuple[int, int, int], tol: float = 48.0) -> float:
    h, w, _ = rgb.shape
    patch = max(2, min(8, h // 16, w // 16))
    corners = np.concatenate(
        [
            rgb[:patch, :patch].reshape(-1, 3),
            rgb[:patch, -patch:].reshape(-1, 3),
            rgb[-patch:, :patch].reshape(-1, 3),
            rgb[-patch:, -patch:].reshape(-1, 3),
        ],
        axis=0,
    ).astype(np.float32)
    target = np.array(key_rgb, dtype=np.float32)
    dists = np.linalg.norm(corners - target, axis=1)
    return round(float((dists <= tol).mean()), 4)


def run_state_qc(
    sheet_path: Path,
    *,
    state_name: str,
    rows: int,
    cols: int,
    expected_frames: int,
    key_color: str = "#00FF00",
    component_mode: str = "all",
    pixel_profile: bool = True,
    max_body_scale_drift_pct: float = 12.0,
    max_foot_drift_px: int = 3,
    max_hover_drift_px: int = 8,
    max_loop_seam_diff: float = 40.0,
    ref_body_height: float | None = None,
    role: str | None = None,
    anchor_mode: str | None = None,
    loop: bool | None = None,
    hold: bool | None = None,
    expected_facing: str | None = None,
) -> dict[str, Any]:
    """Run honest role-aware visual & temporal machine QC on a raw sprite sheet."""
    src = Path(sheet_path)
    info = validate_image_file(src)
    w, h = info["width"], info["height"]

    resolved_anchor = anchor_mode or ("hover_body" if (role or "").strip().lower() == "floating_support" else "ground")
    is_loop = bool(loop) if loop is not None else state_name in ("idle", "run", "move", "victory", "shield")
    is_hold = bool(hold) if hold is not None else state_name == "defeat"
    is_defeat = state_name == "defeat"

    issues: list[dict[str, str]] = []
    grid_even = (w % cols == 0) and (h % rows == 0)
    if not grid_even:
        issues.append(
            {
                "code": "GRID_NOT_EVEN",
                "severity": "WARN",
                "category": "deterministic_postprocess",
                "message": f"Image {w}x{h} not evenly divisible by grid {rows}x{cols}; rounded cell splits required.",
            }
        )

    hex_clean = key_color.lstrip("#")
    key_rgb = (int(hex_clean[0:2], 16), int(hex_clean[2:4], 16), int(hex_clean[4:6], 16))

    with Image.open(src) as im:
        rgba = im.convert("RGBA")
        rgb_arr = np.array(rgba, dtype=np.uint8)[:, :, :3]
        chroma_uniformity = _measure_corner_chroma_uniformity(rgb_arr, key_rgb)
        if chroma_uniformity < 0.75:
            issues.append(
                {
                    "code": "CHROMA_BG_POOR",
                    "severity": "FAIL",
                    "category": "ai_art_failure",
                    "message": f"Corner chroma uniformity {chroma_uniformity:.2f} below 0.75 for key {key_color}.",
                }
            )
        elif chroma_uniformity < 0.95:
            issues.append(
                {
                    "code": "CHROMA_BG_NOISY",
                    "severity": "WARN",
                    "category": "deterministic_postprocess",
                    "message": f"Corner chroma uniformity {chroma_uniformity:.2f} has slight compression/noise.",
                }
            )

        key_res = chroma_key_image(rgba, key_color=key_color, component_mode=component_mode, hard_alpha=pixel_profile)
        ext_res = extract_frames(key_res.image, rows=rows, cols=cols, expected_frames=expected_frames)

    frames = ext_res.frames
    empty_frames: list[int] = []
    edge_touch_frames: list[int] = []
    semi_alpha_total = 0
    body_heights: list[int] = []
    body_widths: list[int] = []
    foot_bottoms: list[int] = []
    body_centers_y: list[float] = []
    cell_w = max(1, w // cols)
    cell_h = max(1, h // rows)
    gutter_clear_count = 0

    for idx, fr in enumerate(frames):
        arr = np.array(fr.convert("RGBA"), dtype=np.uint8)
        alpha = arr[:, :, 3]
        fg = alpha > 0
        semi_alpha_total += int(((alpha > 0) & (alpha < 255)).sum())
        if not np.any(fg):
            empty_frames.append(idx)
            continue
        ys, xs = np.where(fg)
        fx0, fx1 = int(xs.min()), int(xs.max())
        fy0, fy1 = int(ys.min()), int(ys.max())
        fh, fw = arr.shape[:2]
        if fx0 == 0 or fy0 == 0 or fx1 == fw - 1 or fy1 == fh - 1:
            edge_touch_frames.append(idx)
        else:
            gutter_clear_count += 1
        body_heights.append(fy1 - fy0 + 1)
        body_widths.append(fx1 - fx0 + 1)
        foot_bottoms.append(fy1 + 1)
        body_centers_y.append(0.5 * (fy0 + fy1))

    if empty_frames:
        issues.append(
            {
                "code": "EMPTY_FRAMES",
                "severity": "FAIL",
                "category": "ai_art_failure",
                "message": f"Empty frame(s) detected: {empty_frames}",
            }
        )
    if edge_touch_frames:
        issues.append(
            {
                "code": "EDGE_TOUCH",
                "severity": "WARN",
                "category": "ai_art_failure",
                "message": f"Sprite touches cell border on frame(s): {edge_touch_frames}",
            }
        )
    if semi_alpha_total > 0 and pixel_profile:
        issues.append(
            {
                "code": "SEMI_ALPHA_PIXELS",
                "severity": "WARN",
                "category": "deterministic_postprocess",
                "message": f"{semi_alpha_total} semi-transparent alpha pixel(s) detected.",
            }
        )

    exact_dups, near_dups = _detect_duplicates(frames)
    if exact_dups:
        issues.append(
            {
                "code": "EXACT_DUPLICATE_FRAMES",
                "severity": "WARN",
                "category": "ai_art_failure",
                "message": f"Exact duplicate frame pairs (0-based): {exact_dups}",
            }
        )
    elif near_dups:
        issues.append(
            {
                "code": "NEAR_DUPLICATE_FRAMES",
                "severity": "WARN",
                "category": "animation_temporal",
                "message": f"Near-duplicate frame pairs (0-based): {near_dups}",
            }
        )

    # Temporal: row-repeat / mirrored half-cycle detection
    row_repeats = _detect_row_repeats(frames, rows=rows, cols=cols)
    if row_repeats:
        issues.append(
            {
                "code": "ROW_REPEAT_DETECTED",
                "severity": "WARN",
                "category": "animation_temporal",
                "message": f"Repeated/mirrored animation row(s) detected (0-based): {row_repeats}",
            }
        )

    # Temporal: loop seam diff check for looping states
    loop_seam_diff = _compute_loop_seam_diff(frames) if is_loop else 0.0
    if is_loop and len(frames) >= 2 and loop_seam_diff > max_loop_seam_diff:
        issues.append(
            {
                "code": "LOOP_SEAM_JUMP",
                "severity": "WARN",
                "category": "animation_temporal",
                "message": f"Loop seam diff {loop_seam_diff:.1f} between frame {len(frames) - 1} and frame 0 exceeds {max_loop_seam_diff:.1f}.",
            }
        )

    # Semantic: horizontal facing consistency heuristic (0-based frame indices)
    facing_info = _detect_facing_inconsistency(frames, expected_facing=expected_facing)
    if facing_info["flagged_frames"]:
        issues.append(
            {
                "code": "FACING_INCONSISTENCY",
                "severity": "WARN",
                "category": "semantic_identity",
                "message": f"Possible horizontal facing flip on 0-based frame(s): {facing_info['flagged_frames']}",
            }
        )

    # Temporal: defeat final-hold / collapse check
    defeat_hold_ok: bool | None = None
    if is_hold and frames:
        last_empty = (len(frames) - 1) in empty_frames
        if last_empty:
            defeat_hold_ok = False
            issues.append(
                {
                    "code": "DEFEAT_HOLD_EMPTY",
                    "severity": "FAIL",
                    "category": "animation_temporal",
                    "message": f"Final hold frame {len(frames) - 1} is empty.",
                }
            )
        elif is_defeat and len(body_heights) >= 2:
            # Defeat should visibly drop/collapse vs frame 0 unless already horizontal
            ratio_h = body_heights[-1] / max(1.0, float(body_heights[0]))
            aspect_last = body_widths[-1] / max(1.0, float(body_heights[-1]))
            defeat_hold_ok = (ratio_h <= 0.85) or (aspect_last >= 1.1)
            if not defeat_hold_ok:
                issues.append(
                    {
                        "code": "DEFEAT_NO_COLLAPSE",
                        "severity": "WARN",
                        "category": "animation_temporal",
                        "message": (
                            f"Defeat final frame {len(frames) - 1} height is {ratio_h * 100:.0f}% of frame 0 "
                            f"(aspect {aspect_last:.2f}); expected visible collapse hold."
                        ),
                    }
                )
        else:
            defeat_hold_ok = True

    body_scale_drift_pct = 0.0
    foot_drift_px = 0
    hover_drift_px = 0.0
    height_check_exempt = is_defeat
    if body_heights and not height_check_exempt:
        med_bh = float(np.median(body_heights))
        baseline_bh = float(ref_body_height) if ref_body_height else med_bh
        max_dev = max(abs(bh - baseline_bh) for bh in body_heights)
        body_scale_drift_pct = round((max_dev / max(1.0, baseline_bh)) * 100.0, 2)
        if body_scale_drift_pct > max_body_scale_drift_pct:
            issues.append(
                {
                    "code": "BODY_SCALE_DRIFT",
                    "severity": "WARN",
                    "category": "deterministic_postprocess",
                    "message": f"Frame body height drift {body_scale_drift_pct:.1f}% exceeds {max_body_scale_drift_pct:.1f}%.",
                }
            )
    elif body_heights and height_check_exempt:
        med_bh = float(np.median(body_heights))
        baseline_bh = float(ref_body_height) if ref_body_height else med_bh
        max_dev = max(abs(bh - baseline_bh) for bh in body_heights)
        body_scale_drift_pct = round((max_dev / max(1.0, baseline_bh)) * 100.0, 2)

    if resolved_anchor == "hover_body":
        # Role-aware: floating_support uses hover body center instead of ground foot baseline
        if body_centers_y:
            med_cy = float(np.median(body_centers_y))
            hover_drift_px = round(max(abs(cy - med_cy) for cy in body_centers_y), 2)
            if hover_drift_px > max_hover_drift_px:
                issues.append(
                    {
                        "code": "HOVER_ANCHOR_DRIFT",
                        "severity": "WARN",
                        "category": "animation_temporal",
                        "message": f"Hover body-center Y drift {hover_drift_px:.1f}px exceeds {max_hover_drift_px}px.",
                    }
                )
    elif foot_bottoms:
        med_fb = int(round(float(np.median(foot_bottoms))))
        foot_drift_px = max(abs(fb - med_fb) for fb in foot_bottoms)
        if foot_drift_px > max_foot_drift_px:
            issues.append(
                {
                    "code": "FOOT_BASELINE_DRIFT",
                    "severity": "WARN",
                    "category": "deterministic_postprocess",
                    "message": f"Raw foot baseline drift {foot_drift_px}px exceeds {max_foot_drift_px}px (normalization aligns ground frames).",
                }
            )

    has_fail = any(i["severity"] == "FAIL" for i in issues)
    has_warn = any(i["severity"] == "WARN" for i in issues)
    status = "FAIL" if has_fail else ("WARN" if has_warn else "PASS")
    confidence = "low" if empty_frames else ("medium" if info["format"] == "JPEG" else "high")
    classification = classify_qc_failure({"issues": issues})
    issue_categories = sorted(
        {str(i.get("category", "")) for i in issues if i.get("severity") in ("WARN", "FAIL") and i.get("category")}
    )

    return {
        "schema_version": QC_SCHEMA_VERSION,
        "state": state_name,
        "role": role,
        "anchor_mode": resolved_anchor,
        "height_check_exempt": height_check_exempt,
        "status": status,
        "confidence": confidence,
        "failure_classification": classification,
        "issue_categories": issue_categories,
        "source_format": info["format"],
        "source_size": [w, h],
        "grid": f"{rows}x{cols}",
        "cell_estimate": [cell_w, cell_h],
        "frames_checked": len(frames),
        "frame_index_base": 0,
        "metrics": {
            "grid_even": grid_even,
            "chroma_uniformity": chroma_uniformity,
            "empty_frames": empty_frames,
            "edge_touch_frames": edge_touch_frames,
            "gutter_clear_frames": gutter_clear_count,
            "semi_alpha_pixels": semi_alpha_total,
            "exact_duplicate_pairs": [list(p) for p in exact_dups],
            "near_duplicate_pairs": [list(p) for p in near_dups],
            "row_repeats": row_repeats,
            "loop_seam_diff": loop_seam_diff,
            "facing_flagged_frames": facing_info["flagged_frames"],
            "defeat_hold_ok": defeat_hold_ok,
            "body_scale_drift_pct": body_scale_drift_pct,
            "foot_baseline_drift_px": foot_drift_px,
            "hover_anchor_drift_px": hover_drift_px,
            "median_body_height": round(float(np.median(body_heights)), 2) if body_heights else 0.0,
        },
        "issues": issues,
    }


def classify_qc_failure(qc_report: dict[str, Any]) -> str:
    """Classify QC issues into 'none', a taxonomy category, or 'mixed'."""
    cats = {str(i.get("category", "")) for i in qc_report.get("issues", []) if i.get("severity") in ("WARN", "FAIL")}
    cats.discard("")
    if not cats:
        return "none"
    if len(cats) == 1:
        return next(iter(cats))
    return "mixed"


def run_project_qc(
    projects_root: Path,
    character_id: str,
    *,
    states: list[str] | None = None,
) -> dict[str, Any]:
    """Run machine QC across all generated states of a project and write reviews/qc_report.json."""
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    plan = load_animation_plan(projects_root, character_id)

    target_states = states or list(plan.get("state_order", sorted(plan.get("states", {}).keys())))
    raw_revs = proj.get("revisions", {}).get("raw", {})

    state_reports: dict[str, dict[str, Any]] = {}
    missing_states: list[str] = []
    ref_body_height: float | None = None

    # Measure idle first if available for cross-state body height drift reference
    ordered = (["idle"] if "idle" in target_states else []) + [s for s in target_states if s != "idle"]
    for st_name in ordered:
        st_plan = plan.get("states", {}).get(st_name)
        if not st_plan:
            continue
        revs_for_st = raw_revs.get(st_name, {})
        if not revs_for_st:
            missing_states.append(st_name)
            continue
        latest_rev = max(revs_for_st.keys())
        sheet_rel = revs_for_st[latest_rev]["path"]
        sheet_path = resolve_safe_path(pdir, sheet_rel)
        if not sheet_path.is_file():
            missing_states.append(st_name)
            continue
        qc = run_state_qc(
            sheet_path,
            state_name=st_name,
            rows=int(st_plan["rows"]),
            cols=int(st_plan["cols"]),
            expected_frames=int(st_plan["frames"]),
            key_color=str(proj["key_color"]),
            ref_body_height=ref_body_height if st_name != "idle" else None,
            role=str(proj.get("role", "combatant")),
            anchor_mode=st_plan.get("anchor_mode") or plan.get("anchor_mode"),
            loop=bool(st_plan.get("loop", False)),
            hold=bool(st_plan.get("hold", False)),
            expected_facing=str(proj.get("facing", "right")),
        )
        if st_name == "idle" and qc["metrics"]["median_body_height"] > 0:
            ref_body_height = float(qc["metrics"]["median_body_height"])
        qc["raw_rev"] = latest_rev
        state_reports[st_name] = qc

    has_fail = any(r["status"] == "FAIL" for r in state_reports.values())
    has_warn = any(r["status"] == "WARN" for r in state_reports.values())
    overall = "FAIL" if (has_fail or missing_states) else ("WARN" if has_warn else "PASS")

    report: dict[str, Any] = {
        "schema_version": QC_SCHEMA_VERSION,
        "character_id": character_id,
        "overall_status": overall,
        "missing_states": missing_states,
        "states": state_reports,
        "technical_pass": not has_fail and not missing_states and bool(state_reports),
    }
    atomic_write_json(resolve_safe_path(pdir, "reviews/qc_report.json"), report, sort_keys=True)
    return report


def evaluate_gates(
    *,
    technical_pass: bool,
    visual_reviewer_pass: bool = False,
    owner_approved: bool = False,
    export_compatible: bool = False,
    block_reasons: list[str] | None = None,
) -> dict[str, Any]:
    """Return strictly decoupled 5-gate status.

    ``game_integration_ready`` is ALWAYS False inside the standalone Character Factory.
    """
    reasons = list(block_reasons or [])
    if not technical_pass and "technical_qc_not_passed" not in reasons:
        reasons.append("technical_qc_not_passed")
    if not visual_reviewer_pass and "visual_review_pending" not in reasons:
        reasons.append("visual_review_pending")
    if not owner_approved and "owner_approval_pending" not in reasons:
        reasons.append("owner_approval_pending")
    if not export_compatible and "export_compatibility_not_verified" not in reasons:
        reasons.append("export_compatibility_not_verified")
    if "standalone_factory_no_game_integration" not in reasons:
        reasons.append("standalone_factory_no_game_integration")

    return {
        "technical_pass": bool(technical_pass),
        "visual_reviewer_pass": bool(visual_reviewer_pass),
        "owner_approved": bool(owner_approved),
        "export_compatible": bool(export_compatible),
        "game_integration_ready": False,
        "block_reasons": reasons,
    }


def save_review_decision(
    projects_root: Path,
    character_id: str,
    *,
    reviewer: str,
    visual_reviewer_pass: bool = False,
    owner_approved: bool = False,
    notes: str = "",
    state: str | None = None,
) -> dict[str, Any]:
    """Persist an explicit human review decision without mutating technical QC results."""
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    rev_path = resolve_safe_path(pdir, "reviews/decisions.json")
    decisions: dict[str, Any] = {"character_id": character_id, "decisions": [], "latest": {}}
    if rev_path.is_file():
        decisions, _ = parse_json_strict(rev_path.read_text(encoding="utf-8"))

    entry = {
        "reviewer": str(reviewer),
        "state": state,
        "visual_reviewer_pass": bool(visual_reviewer_pass),
        "owner_approved": bool(owner_approved),
        "notes": str(notes),
    }
    decisions.setdefault("decisions", []).append(entry)
    decisions["latest"] = entry
    atomic_write_json(rev_path, decisions, sort_keys=True)

    if state is None:
        proj["owner_approved"] = bool(owner_approved)
        qc_path = resolve_safe_path(pdir, "reviews/qc_report.json")
        technical_ok = False
        if qc_path.is_file():
            try:
                qc_data, _ = parse_json_strict(qc_path.read_text(encoding="utf-8"))
                technical_ok = bool(qc_data.get("technical_pass", False))
            except (OSError, ValueError):
                technical_ok = False
        if owner_approved and technical_ok:
            proj["status"] = "APPROVED"
        elif visual_reviewer_pass or owner_approved:
            if proj.get("status") not in ("NEEDS_REPAIR", "BLOCKED"):
                proj["status"] = "REVIEW_PENDING"
        save_project(projects_root, proj)
    return entry


def plan_targeted_repair(
    projects_root: Path,
    character_id: str,
    state_name: str,
    *,
    frame_indices: list[int] | None = None,
    reason: str = "targeted repair requested",
    failure_kind: str | None = None,
) -> dict[str, Any]:
    """Create a targeted repair ticket for one state or specific frame(s) preserving approved states."""
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    plan = load_animation_plan(projects_root, character_id)
    if state_name not in plan.get("states", {}):
        raise FactoryError("STATE_NOT_IN_PLAN", f"State '{state_name}' not in animation plan")
    st_plan = plan["states"][state_name]
    total_frames = int(st_plan["frames"])

    clean_frames = sorted(set(int(i) for i in (frame_indices or [])))
    for idx in clean_frames:
        if idx < 0 or idx >= total_frames:
            raise FactoryError(
                "INVALID_FRAME_INDEX",
                f"Repair frame index {idx} out of range [0, {total_frames - 1}] for '{state_name}'",
            )

    raw_revs = proj.get("revisions", {}).get("raw", {}).get(state_name, {})
    prev_rev = max(raw_revs.keys()) if raw_revs else None
    new_rev = next_revision_id(list(raw_revs.keys()))
    preserved_frames = [i for i in range(total_frames) if i not in clean_frames] if clean_frames else []

    ticket = {
        "character_id": character_id,
        "state": state_name,
        "previous_rev": prev_rev,
        "target_rev": new_rev,
        "repair_frames": clean_frames,
        "preserved_frames": preserved_frames,
        "scope": "frames" if clean_frames else "state",
        "failure_kind": failure_kind or "ai_art_failure",
        "reason": reason,
        "status": "NEEDS_REPAIR",
    }
    ticket_rel = f"reviews/repair_{state_name}_{new_rev}.json"
    atomic_write_json(resolve_safe_path(pdir, ticket_rel), ticket, sort_keys=True)

    st_plan["status"] = "NEEDS_REPAIR"
    save_animation_plan(projects_root, plan)
    return {**ticket, "ticket_path": ticket_rel}


def apply_frame_patch(
    projects_root: Path,
    character_id: str,
    state_name: str,
    patches: dict[int, Path],
    *,
    reason: str = "targeted frame patch",
) -> dict[str, Any]:
    """Replace only specified frame index(es) in a raw sheet, preserving all other frames and rollback history."""
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    plan = load_animation_plan(projects_root, character_id)
    if state_name not in plan.get("states", {}):
        raise FactoryError("STATE_NOT_IN_PLAN", f"State '{state_name}' not in animation plan")
    st_plan = plan["states"][state_name]
    rows, cols = int(st_plan["rows"]), int(st_plan["cols"])
    total_frames = int(st_plan["frames"])

    raw_revs = proj.get("revisions", {}).get("raw", {}).get(state_name, {})
    if not raw_revs:
        raise FactoryError("RAW_REV_NOT_FOUND", f"No existing raw sheet for state '{state_name}' to patch")

    prev_rev = max(raw_revs.keys())
    prev_entry = raw_revs[prev_rev]
    prev_path = resolve_safe_path(pdir, prev_entry["path"])
    if not prev_path.is_file():
        raise FactoryError("RAW_FILE_MISSING", f"Previous raw sheet missing: {prev_entry['path']}")

    with Image.open(prev_path) as base_im:
        sheet = base_im.convert("RGBA").copy()

    cell_w = sheet.width // cols
    cell_h = sheet.height // rows
    patched_indices: list[int] = []

    for idx_raw, patch_path in sorted(patches.items()):
        idx = int(idx_raw)
        if idx < 0 or idx >= total_frames:
            raise FactoryError("INVALID_FRAME_INDEX", f"Frame index {idx} out of range [0, {total_frames - 1}]")
        validate_image_file(Path(patch_path))
        r = idx // cols
        c = idx % cols
        x0, y0 = c * cell_w, r * cell_h
        with Image.open(patch_path) as p_im:
            p_rgba = p_im.convert("RGBA")
            if p_rgba.size != (cell_w, cell_h):
                p_rgba = p_rgba.resize((cell_w, cell_h), Image.Resampling.NEAREST)
            sheet.paste(p_rgba, (x0, y0))
        patched_indices.append(idx)

    new_rev = next_revision_id(list(raw_revs.keys()))
    new_rel = f"raw/{state_name}/{new_rev}/{state_name}.png"
    new_path = resolve_safe_path(pdir, new_rel)
    atomic_write_bytes(new_path, encode_deterministic_png(sheet))
    new_sha = sha256_file(new_path)

    new_entry = dict(prev_entry)
    new_entry.update(
        {
            "revision": new_rev,
            "path": new_rel,
            "sha256": new_sha,
            "format": "PNG",
            "patched_from_rev": prev_rev,
            "patched_frames": patched_indices,
            "preserved_frames": [i for i in range(total_frames) if i not in patched_indices],
            "patch_reason": reason,
        }
    )
    proj.setdefault("revisions", {}).setdefault("raw", {}).setdefault(state_name, {})[new_rev] = new_entry
    save_project(projects_root, proj)

    st_plan["raw_rev"] = new_rev
    st_plan["status"] = "GENERATED"
    save_animation_plan(projects_root, plan)

    return {
        "character_id": character_id,
        "state": state_name,
        "previous_rev": prev_rev,
        "new_rev": new_rev,
        "path": new_rel,
        "sha256": new_sha,
        "patched_frames": patched_indices,
        "preserved_frames": new_entry["preserved_frames"],
    }


def rollback_state_revision(
    projects_root: Path,
    character_id: str,
    state_name: str,
    target_rev: str,
) -> dict[str, Any]:
    """Roll back a state's active raw revision pointer to a prior snapshot."""
    rev = validate_revision_id(target_rev)
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    raw_revs = proj.get("revisions", {}).get("raw", {}).get(state_name, {})
    if rev not in raw_revs:
        raise FactoryError("RAW_REV_NOT_FOUND", f"Raw revision '{rev}' not found for '{state_name}'")
    entry = raw_revs[rev]
    if not resolve_safe_path(pdir, entry["path"]).is_file():
        raise FactoryError("RAW_FILE_MISSING", f"Raw file missing for '{rev}': {entry['path']}")

    plan = load_animation_plan(projects_root, character_id)
    prev_rev = plan["states"][state_name].get("raw_rev")
    plan["states"][state_name]["raw_rev"] = rev
    plan["states"][state_name]["status"] = "GENERATED"
    save_animation_plan(projects_root, plan)
    return {
        "ok": True,
        "character_id": character_id,
        "state": state_name,
        "from_rev": prev_rev,
        "current_rev": rev,
        "path": entry["path"],
    }
