"""Sprite sheet frame extraction with automatic gutter detection and manual overrides."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from PIL import Image


class ExtractionError(ValueError):
    """Raised when sprite sheet grid splitting or frame count validation fails."""


@dataclass
class ExtractionResult:
    frames: list[Image.Image]
    row_bounds: list[int]
    col_bounds: list[int]
    cell_boxes: list[tuple[int, int, int, int]]
    stats: dict[str, Any]


def _normalize_manual_splits(
    splits: list[int],
    count: int,
    dim_size: int,
    axis_name: str,
) -> list[int]:
    """Validate explicit manual split coordinates into a monotonic boundary list of length count+1."""
    if len(splits) == count - 1:
        bounds = [0, *[int(v) for v in splits], dim_size]
    elif len(splits) == count + 1:
        bounds = [int(v) for v in splits]
    else:
        raise ExtractionError(
            f"Manual {axis_name}_splits length {len(splits)} invalid for {count} cells "
            f"(expected {count - 1} internal cuts or {count + 1} full bounds)"
        )
    if bounds[0] < 0 or bounds[-1] > dim_size:
        raise ExtractionError(f"Manual {axis_name}_splits {bounds} exceed dimension {dim_size}")
    for i in range(len(bounds) - 1):
        if bounds[i] >= bounds[i + 1]:
            raise ExtractionError(f"Manual {axis_name}_splits must be strictly increasing: {bounds}")
    return bounds


def _detect_axis_bounds(
    projection: np.ndarray,
    count: int,
    cross_dim: int,
    axis_name: str,
) -> tuple[list[int], list[int], list[str]]:
    """Find optimal gutter split positions along one axis using 1D foreground projection."""
    dim_size = int(projection.shape[0])
    if count == 1:
        return [0, dim_size], [], []

    bounds: list[int] = [0]
    cut_fg_counts: list[int] = []
    warnings: list[str] = []
    step = dim_size / float(count)
    # Maximum tolerated foreground pixels on a cut before failing closed as ambiguous
    max_ambiguous_cut = max(8, int(cross_dim * 0.25))

    for k in range(1, count):
        expected = k * step
        win_lo = max(bounds[-1] + 1, int(round(expected - 0.28 * step)))
        win_hi = min(dim_size - (count - k), int(round(expected + 0.28 * step)))
        if win_lo >= win_hi:
            raise ExtractionError(
                f"Unable to locate {axis_name} split {k}/{count - 1} inside dimension {dim_size}"
            )

        window = projection[win_lo : win_hi + 1]
        min_val = int(window.min())

        if min_val > max_ambiguous_cut:
            raise ExtractionError(
                f"Ambiguous {axis_name} gutter near {expected:.1f}px: minimum foreground projection "
                f"is {min_val}px (threshold {max_ambiguous_cut}px); supply explicit {axis_name}_splits."
            )

        # Find all contiguous runs at the minimum projection value (ideally 0 = pure clean gutter)
        is_min = window <= min_val
        runs: list[tuple[int, int]] = []
        run_start: int | None = None
        for idx, flag in enumerate(is_min.tolist()):
            if flag:
                if run_start is None:
                    run_start = idx
            else:
                if run_start is not None:
                    runs.append((win_lo + run_start, win_lo + idx - 1))
                    run_start = None
        if run_start is not None:
            runs.append((win_lo + run_start, win_hi))

        # Prefer the widest clean gutter run closest to expected grid boundary
        def _run_score(run: tuple[int, int]) -> tuple[float, float]:
            mid = 0.5 * (run[0] + run[1])
            width = float(run[1] - run[0] + 1)
            dist = abs(mid - expected)
            # Prioritize wide clean valleys while keeping proximity to expected grid line
            return (dist - 0.35 * width, dist)

        best_run = min(runs, key=_run_score)
        split_pos = int(round(0.5 * (best_run[0] + best_run[1])))
        if split_pos <= bounds[-1]:
            split_pos = bounds[-1] + 1
        bounds.append(split_pos)
        cut_fg = int(projection[split_pos])
        cut_fg_counts.append(cut_fg)
        if cut_fg > 0:
            warnings.append(
                f"{axis_name} gutter split at {split_pos}px crosses {cut_fg} foreground pixel(s)"
            )

    bounds.append(dim_size)
    return bounds, cut_fg_counts, warnings


def extract_frames(
    sheet_rgba: Image.Image,
    rows: int,
    cols: int,
    *,
    expected_frames: int | None = None,
    row_splits: list[int] | None = None,
    col_splits: list[int] | None = None,
    min_opaque_pixels: int = 16,
) -> ExtractionResult:
    """Extract ordered frames from a keyed RGBA sprite sheet grid.

    Supports any rows x cols grid with automatic gutter detection and explicit split overrides.
    Fails closed on ambiguous gutters, frame count mismatches, or empty cells.
    """
    if rows < 1 or cols < 1:
        raise ExtractionError(f"Grid rows and cols must be >= 1, got {rows}x{cols}")

    target_count = rows * cols if expected_frames is None else int(expected_frames)
    if target_count < 1 or target_count > rows * cols:
        raise ExtractionError(
            f"expected_frames={target_count} incompatible with {rows}x{cols} grid (capacity {rows * cols})"
        )

    rgba = np.array(sheet_rgba.convert("RGBA"), dtype=np.uint8)
    h, w, _ = rgba.shape
    if w < cols * 4 or h < rows * 4:
        raise ExtractionError(f"Sheet dimensions {w}x{h} too small for {rows}x{cols} grid")

    fg = rgba[:, :, 3] > 0
    row_proj = fg.sum(axis=1)
    col_proj = fg.sum(axis=0)

    warnings: list[str] = []
    if row_splits is not None:
        row_bounds = _normalize_manual_splits(row_splits, rows, h, "row")
        row_cuts_fg = [int(row_proj[pos]) for pos in row_bounds[1:-1]]
        row_mode = "manual"
    else:
        row_bounds, row_cuts_fg, row_warn = _detect_axis_bounds(row_proj, rows, w, "row")
        warnings.extend(row_warn)
        row_mode = "auto_gutter"

    if col_splits is not None:
        col_bounds = _normalize_manual_splits(col_splits, cols, w, "col")
        col_cuts_fg = [int(col_proj[pos]) for pos in col_bounds[1:-1]]
        col_mode = "manual"
    else:
        col_bounds, col_cuts_fg, col_warn = _detect_axis_bounds(col_proj, cols, h, "col")
        warnings.extend(col_warn)
        col_mode = "auto_gutter"

    frames: list[Image.Image] = []
    cell_boxes: list[tuple[int, int, int, int]] = []
    cell_opaque_counts: list[int] = []

    idx = 0
    for r in range(rows):
        y0, y1 = row_bounds[r], row_bounds[r + 1]
        for c in range(cols):
            x0, x1 = col_bounds[c], col_bounds[c + 1]
            cell_arr = rgba[y0:y1, x0:x1]
            opaque = int((cell_arr[:, :, 3] > 0).sum())
            if idx < target_count:
                if opaque < min_opaque_pixels:
                    raise ExtractionError(
                        f"Empty or near-empty cell at grid ({r},{c}) [frame {idx}]: "
                        f"only {opaque} opaque pixels (minimum {min_opaque_pixels})"
                    )
                frames.append(Image.fromarray(cell_arr.copy(), mode="RGBA"))
                cell_boxes.append((x0, y0, x1, y1))
                cell_opaque_counts.append(opaque)
            else:
                if opaque >= min_opaque_pixels:
                    warnings.append(
                        f"Trailing unused grid cell ({r},{c}) contains {opaque} opaque pixels beyond expected_frames={target_count}"
                    )
            idx += 1

    if len(frames) != target_count:
        raise ExtractionError(f"Expected {target_count} frames, extracted {len(frames)}")

    stats = {
        "grid": f"{rows}x{cols}",
        "sheet_size": [w, h],
        "expected_frames": target_count,
        "extracted_frames": len(frames),
        "row_split_mode": row_mode,
        "col_split_mode": col_mode,
        "row_bounds": row_bounds,
        "col_bounds": col_bounds,
        "row_cuts_fg_pixels": row_cuts_fg,
        "col_cuts_fg_pixels": col_cuts_fg,
        "cell_opaque_pixels": cell_opaque_counts,
        "warnings": warnings,
    }
    return ExtractionResult(
        frames=frames,
        row_bounds=row_bounds,
        col_bounds=col_bounds,
        cell_boxes=cell_boxes,
        stats=stats,
    )
