"""Chroma-key background removal with true-alpha detection, fringe cleanup, and de-spill."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from PIL import Image

from character_pixel.config import normalize_hex_color, parse_hex_color


@dataclass
class ChromaKeyResult:
    image: Image.Image
    stats: dict[str, Any]


def _dilate_8(mask: np.ndarray) -> np.ndarray:
    """8-connected binary dilation using pure NumPy."""
    padded = np.pad(mask, 1, mode="constant", constant_values=False)
    return (
        padded[0:-2, 0:-2]
        | padded[0:-2, 1:-1]
        | padded[0:-2, 2:]
        | padded[1:-1, 0:-2]
        | padded[1:-1, 1:-1]
        | padded[1:-1, 2:]
        | padded[2:, 0:-2]
        | padded[2:, 1:-1]
        | padded[2:, 2:]
    )


def connected_components_mask(fg: np.ndarray) -> tuple[np.ndarray, int, list[int]]:
    """Fast exact 8-connected components via scanline run-length union-find.

    Returns (labels_int32, component_count, component_pixel_areas_1based).
    """
    h, w = fg.shape
    labels = np.zeros((h, w), dtype=np.int32)
    if not np.any(fg):
        return labels, 0, []

    parent: list[int] = [0]
    row_runs: list[list[tuple[int, int, int]]] = []

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    for y in range(h):
        row = fg[y]
        if not np.any(row):
            row_runs.append([])
            continue
        padded = np.empty(w + 2, dtype=np.uint8)
        padded[0] = 0
        padded[1 : w + 1] = row
        padded[w + 1] = 0
        diff = np.diff(padded.astype(np.int8))
        starts = np.flatnonzero(diff == 1)
        ends = np.flatnonzero(diff == -1)

        prev = row_runs[y - 1] if y > 0 else []
        curr: list[tuple[int, int, int]] = []
        p_idx = 0
        p_len = len(prev)

        for s_raw, e_raw in zip(starts.tolist(), ends.tolist()):
            s = int(s_raw)
            e = int(e_raw)  # exclusive
            # Advance prev runs that end strictly before s - 1 (for 8-connectivity)
            while p_idx < p_len and prev[p_idx][1] < s:
                p_idx += 1
            j = p_idx
            assigned = 0
            while j < p_len and prev[j][0] <= e:
                plabel = prev[j][2]
                if assigned == 0:
                    assigned = plabel
                else:
                    union(assigned, plabel)
                j += 1
            if assigned == 0:
                assigned = len(parent)
                parent.append(assigned)
            curr.append((s, e, assigned))
        row_runs.append(curr)

    root_to_id: dict[int, int] = {}
    areas: list[int] = []
    for y, runs in enumerate(row_runs):
        for s, e, lbl in runs:
            r = find(lbl)
            cid = root_to_id.get(r)
            if cid is None:
                cid = len(areas) + 1
                root_to_id[r] = cid
                areas.append(0)
            labels[y, s:e] = cid
            areas[cid - 1] += e - s

    return labels, len(areas), areas


def _classify_key_channel(key_rgb: tuple[int, int, int]) -> int | None:
    """Return dominant channel index (0=R, 1=G, 2=B) if key is strongly single-channel."""
    r, g, b = key_rgb
    vals = (r, g, b)
    dom = int(np.argmax(vals))
    others = [vals[i] for i in range(3) if i != dom]
    if vals[dom] >= 180 and vals[dom] - max(others) >= 120:
        return dom
    return None


def compute_residual_chroma_mask(
    rgba: np.ndarray,
    key_rgb: tuple[int, int, int],
) -> np.ndarray:
    """Identify opaque pixels that still strongly resemble the chroma key color."""
    opaque = rgba[:, :, 3] > 0
    rgb = rgba[:, :, :3].astype(np.int32)
    dom = _classify_key_channel(key_rgb)
    if dom is not None:
        other_idx = [i for i in range(3) if i != dom]
        dom_ch = rgb[:, :, dom]
        other_max = np.maximum(rgb[:, :, other_idx[0]], rgb[:, :, other_idx[1]])
        return opaque & (dom_ch > 140) & ((dom_ch - other_max) > 55)
    diff = rgb - np.array(key_rgb, dtype=np.int32)
    dist_sq = np.sum(diff * diff, axis=2)
    return opaque & (dist_sq <= 45 * 45)


def compute_magenta_preserved_count(rgba: np.ndarray) -> int:
    """Count opaque purple/magenta accent pixels preserved in the output."""
    opaque = rgba[:, :, 3] > 0
    r = rgba[:, :, 0]
    g = rgba[:, :, 1]
    b = rgba[:, :, 2]
    mask = opaque & (r > 110) & (b > 110) & (g < 110)
    return int(mask.sum())


def chroma_key_image(
    image: Image.Image,
    *,
    key_color: str = "#00FF00",
    tolerance: int = 72,
    chroma_margin: int = 45,
    fringe_passes: int = 2,
    despill_edge: bool = True,
    component_mode: str = "all",
    hard_alpha: bool = True,
) -> ChromaKeyResult:
    """Remove solid chroma-key background while preserving true alpha and disconnected VFX."""
    if component_mode not in ("all", "largest"):
        raise ValueError(f"Unsupported component_mode: {component_mode!r}")

    key_hex = normalize_hex_color(key_color)
    key_rgb = parse_hex_color(key_hex)
    dom = _classify_key_channel(key_rgb)

    has_alpha_channel = ("A" in image.getbands()) or ("transparency" in image.info)
    rgba = np.array(image.convert("RGBA"), dtype=np.uint8)
    h, w, _ = rgba.shape
    total_pixels = int(h * w)

    had_true_alpha = bool(has_alpha_channel and np.any(rgba[:, :, 3] < 255))
    fringe_removed = 0
    despilled = 0

    if had_true_alpha:
        if hard_alpha:
            alpha = np.where(rgba[:, :, 3] >= 128, np.uint8(255), np.uint8(0))
            rgba[:, :, 3] = alpha
    else:
        rgb32 = rgba[:, :, :3].astype(np.int32)
        diff = rgb32 - np.array(key_rgb, dtype=np.int32)
        dist_sq = np.sum(diff * diff, axis=2)

        if dom is not None:
            other_idx = [i for i in range(3) if i != dom]
            dom_ch = rgb32[:, :, dom]
            other_max = np.maximum(rgb32[:, :, other_idx[0]], rgb32[:, :, other_idx[1]])
            other_min = np.minimum(rgb32[:, :, other_idx[0]], rgb32[:, :, other_idx[1]])
            dominance = dom_ch - other_max
            # Primary chroma background mask (handles slight AI/PNG compression jitter cleanly)
            bg_mask = (dist_sq <= tolerance * tolerance) | (
                (dom_ch >= 115) & (dominance >= chroma_margin) & (other_min <= 170)
            )
        else:
            bg_mask = dist_sq <= tolerance * tolerance

        rgba[bg_mask, 3] = 0
        rgba[~bg_mask, 3] = 255

        # 2-pass boundary fringe cleanup: strip key-tinted halo pixels adjacent to transparency
        for _ in range(max(0, int(fringe_passes))):
            transparent = rgba[:, :, 3] == 0
            boundary_fg = (~transparent) & _dilate_8(transparent)
            if not np.any(boundary_fg):
                break
            rgb32 = rgba[:, :, :3].astype(np.int32)
            if dom is not None:
                other_idx = [i for i in range(3) if i != dom]
                dom_ch = rgb32[:, :, dom]
                other_max = np.maximum(rgb32[:, :, other_idx[0]], rgb32[:, :, other_idx[1]])
                dominance = dom_ch - other_max
                fringe = boundary_fg & (
                    ((dom_ch >= 75) & (dominance >= 20))
                    | ((dom_ch >= 50) & (dominance >= 14) & (other_max <= 95))
                )
            else:
                diff = rgb32 - np.array(key_rgb, dtype=np.int32)
                dist_sq = np.sum(diff * diff, axis=2)
                fringe = boundary_fg & (dist_sq <= int((tolerance * 1.45) ** 2))

            removed_now = int(fringe.sum())
            if removed_now == 0:
                break
            rgba[fringe, 3] = 0
            fringe_removed += removed_now

        # 1px edge de-spill: neutralize remaining key-channel spill on surviving silhouette edge
        if despill_edge and dom is not None:
            transparent = rgba[:, :, 3] == 0
            boundary_fg = (~transparent) & _dilate_8(transparent)
            if np.any(boundary_fg):
                other_idx = [i for i in range(3) if i != dom]
                dom_ch = rgba[:, :, dom].astype(np.int16)
                other_max = np.maximum(
                    rgba[:, :, other_idx[0]].astype(np.int16),
                    rgba[:, :, other_idx[1]].astype(np.int16),
                )
                spill_mask = boundary_fg & (dom_ch > other_max)
                despilled = int(spill_mask.sum())
                if despilled > 0:
                    rgba[:, :, dom] = np.where(spill_mask, other_max.astype(np.uint8), rgba[:, :, dom])

    # Connected component handling: preserve all disconnected VFX by default ("all")
    fg_mask = rgba[:, :, 3] > 0
    labels, comp_count, areas = connected_components_mask(fg_mask)
    if component_mode == "largest" and comp_count > 1:
        largest_id = int(np.argmax(areas)) + 1
        drop = fg_mask & (labels != largest_id)
        rgba[drop, 3] = 0
        comp_count = 1

    # Enforce hard alpha and zero RGB on transparent pixels for deterministic PNG encoding
    if hard_alpha:
        rgba[:, :, 3] = np.where(rgba[:, :, 3] >= 128, np.uint8(255), np.uint8(0))
    rgba[rgba[:, :, 3] == 0, :3] = 0

    opaque_pixels = int((rgba[:, :, 3] == 255).sum())
    transparent_pixels = int((rgba[:, :, 3] == 0).sum())
    semi_alpha_pixels = int(((rgba[:, :, 3] > 0) & (rgba[:, :, 3] < 255)).sum())
    residual_chroma = int(compute_residual_chroma_mask(rgba, key_rgb).sum())
    magenta_preserved = compute_magenta_preserved_count(rgba)

    out_image = Image.fromarray(rgba, mode="RGBA")
    stats = {
        "had_true_alpha": had_true_alpha,
        "key_color": key_hex,
        "component_mode": component_mode,
        "total_pixels": total_pixels,
        "opaque_pixels": opaque_pixels,
        "transparent_pixels": transparent_pixels,
        "semi_alpha_pixels": semi_alpha_pixels,
        "residual_chroma_pixels": residual_chroma,
        "magenta_preserved_pixels": magenta_preserved,
        "fringe_removed_pixels": fringe_removed,
        "despilled_pixels": despilled,
        "component_count": comp_count,
    }
    return ChromaKeyResult(image=out_image, stats=stats)
