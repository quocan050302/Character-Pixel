"""Shared pytest fixtures and deterministic synthetic sprite-sheet generators."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Iterable

import numpy as np
import pytest
from PIL import Image

from character_pixel.pipeline import build_character

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def repo_root() -> Path:
    """Return the Character-Pixel repository root."""
    return REPO_ROOT


def make_sprite_cell(
    cell_w: int = 128,
    cell_h: int = 128,
    *,
    body_w: int = 56,
    body_h: int = 84,
    body_color: tuple[int, int, int] = (45, 55, 95),
    accent_color: tuple[int, int, int] = (205, 40, 215),
    vfx_color: tuple[int, int, int] | None = (40, 210, 250),
    bg_color: tuple[int, int, int] | None = (0, 255, 0),
    fringe_color: tuple[int, int, int] | None = None,
    foot_margin: int = 10,
    x_offset: int = 0,
    tag_seed: int = 0,
    true_alpha: bool = False,
    semi_alpha_pixels: bool = False,
) -> Image.Image:
    """Build a deterministic synthetic pixel-art character cell.

    Draws:
    - Core connected armor body of size ``(body_w, body_h)`` grounded at ``cell_h - foot_margin``
    - Magenta/purple accent pixels inside the body
    - Unique per-frame deterministic pixel stamp (``tag_seed``) so frames are distinguishable
    - Optional disconnected floating VFX orb detached by a clear gap
    - Optional 1px green fringe halo around the silhouette
    """
    if true_alpha or bg_color is None:
        arr = np.zeros((cell_h, cell_w, 4), dtype=np.uint8)
    else:
        arr = np.empty((cell_h, cell_w, 4), dtype=np.uint8)
        arr[:, :, 0] = bg_color[0]
        arr[:, :, 1] = bg_color[1]
        arr[:, :, 2] = bg_color[2]
        arr[:, :, 3] = 255

    cx = cell_w // 2 + x_offset
    bx0 = max(4, cx - body_w // 2)
    bx1 = min(cell_w - 4, bx0 + body_w)
    by1 = cell_h - foot_margin
    by0 = max(4, by1 - body_h)

    if fringe_color is not None and not true_alpha:
        fx0 = max(0, bx0 - 1)
        fy0 = max(0, by0 - 1)
        fx1 = min(cell_w, bx1 + 1)
        fy1 = min(cell_h, by1 + 1)
        arr[fy0:fy1, fx0:fx1, :3] = fringe_color
        arr[fy0:fy1, fx0:fx1, 3] = 255

    # Core body silhouette
    arr[by0:by1, bx0:bx1, :3] = body_color
    arr[by0:by1, bx0:bx1, 3] = 255

    # Gold shoulder trim
    trim_h = max(2, min(6, (by1 - by0) // 6))
    arr[by0 : by0 + trim_h, bx0 + 2 : bx1 - 2, :3] = (230, 190, 60)
    arr[by0 : by0 + trim_h, bx0 + 2 : bx1 - 2, 3] = 255

    # Magenta/purple accent block (eyes / talismans)
    ax0 = bx0 + max(3, (bx1 - bx0) // 4)
    ax1 = min(bx1 - 2, ax0 + max(6, (bx1 - bx0) // 3))
    ay0 = by0 + max(4, (by1 - by0) // 4)
    ay1 = min(by1 - 2, ay0 + max(6, (by1 - by0) // 4))
    arr[ay0:ay1, ax0:ax1, :3] = accent_color
    arr[ay0:ay1, ax0:ax1, 3] = 255

    # Deterministic per-frame unique stamp inside body (keeps G <= 95 so it never mimics #00FF00 key)
    sx = min(bx1 - 4, bx0 + 3 + (tag_seed * 5) % max(1, (bx1 - bx0 - 8)))
    sy = min(by1 - 4, by0 + 3 + (tag_seed * 3) % max(1, (by1 - by0 - 8)))
    arr[sy : sy + 3, sx : sx + 3, :3] = (
        110 + (tag_seed * 17) % 130,
        20 + (tag_seed * 7) % 75,
        120 + (tag_seed * 13) % 125,
    )
    arr[sy : sy + 3, sx : sx + 3, 3] = 255

    # Optional disconnected floating VFX orb (detached from body by >= 6px)
    if vfx_color is not None:
        vx1 = bx0 - 6
        vx0 = max(2, vx1 - 10)
        vy0 = max(4, by0 + 4)
        vy1 = min(cell_h - 4, vy0 + 10)
        if vx1 - vx0 >= 4 and vy1 - vy0 >= 4:
            arr[vy0:vy1, vx0:vx1, :3] = vfx_color
            arr[vy0:vy1, vx0:vx1, 3] = 255

    if semi_alpha_pixels and true_alpha:
        # Inject explicit semi-transparent edge pixels to test hard-alpha enforcement
        if by0 > 1:
            arr[by0 - 1, bx0:bx1, :3] = body_color
            arr[by0 - 1, bx0:bx1, 3] = 100
        if bx1 < cell_w - 1:
            arr[by0:by1, bx1, :3] = body_color
            arr[by0:by1, bx1, 3] = 180

    if true_alpha or bg_color is None:
        return Image.fromarray(arr, mode="RGBA")
    return Image.fromarray(arr[:, :, :3], mode="RGB")


def make_sprite_sheet(
    rows: int,
    cols: int,
    *,
    cell_w: int = 128,
    cell_h: int = 128,
    gutter: int = 16,
    bg_color: tuple[int, int, int] | None = None,
    true_alpha: bool = True,
    active_frames: int | None = None,
    body_sizes: Iterable[tuple[int, int]] | None = None,
) -> Image.Image:
    """Assemble a deterministic ``rows x cols`` sprite sheet with clean gutters."""
    total_slots = rows * cols
    count = total_slots if active_frames is None else active_frames
    sizes = list(body_sizes) if body_sizes is not None else [(56, 84)] * count

    sheet_w = cols * cell_w + (cols + 1) * gutter
    sheet_h = rows * cell_h + (rows + 1) * gutter

    if true_alpha or bg_color is None:
        sheet = Image.new("RGBA", (sheet_w, sheet_h), (0, 0, 0, 0))
    else:
        sheet = Image.new("RGB", (sheet_w, sheet_h), bg_color)

    idx = 0
    for r in range(rows):
        for c in range(cols):
            if idx < count:
                bw, bh = sizes[idx % len(sizes)]
                cell_img = make_sprite_cell(
                    cell_w=cell_w,
                    cell_h=cell_h,
                    body_w=bw,
                    body_h=bh,
                    bg_color=bg_color,
                    true_alpha=true_alpha,
                    tag_seed=idx + 1,
                )
                x = gutter + c * (cell_w + gutter)
                y = gutter + r * (cell_h + gutter)
                sheet.paste(cell_img, (x, y))
            idx += 1

    return sheet


@pytest.fixture(scope="session")
def demo_bundle_dir(tmp_path_factory: pytest.TempPathFactory, repo_root: Path) -> Path:
    """Build the full offline 9-state Gate Warden bundle once per test session."""
    out_dir = tmp_path_factory.mktemp("gate_warden_demo_bundle")
    build_character(
        config_path=repo_root / "configs" / "gate_warden.json",
        out_dir=out_dir,
        export_preview_artifacts=True,
        poc03_golden=False,
        validate_output=True,
    )
    return out_dir


@pytest.fixture
def isolated_ui_sandbox(tmp_path: Path, demo_bundle_dir: Path) -> Path:
    """Create an isolated project root containing a copy of the built demo bundle."""
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'sandbox'\n", encoding="utf-8")
    bundle_dst = tmp_path / "outputs" / "demo"
    shutil.copytree(demo_bundle_dir, bundle_dst)
    return tmp_path
