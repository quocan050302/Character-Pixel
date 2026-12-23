"""Unit tests for chroma-key background removal, true-alpha passthrough, and VFX retention."""

from __future__ import annotations

import numpy as np
import pytest
from PIL import Image

from character_pixel.pipeline.chroma_key import (
    chroma_key_image,
    compute_residual_chroma_mask,
)
from tests.conftest import make_sprite_cell


def test_green_chroma_removal_and_zero_residual() -> None:
    """#00FF00 background and green edge fringe are cleanly stripped with zero residual green."""
    raw = make_sprite_cell(
        cell_w=96,
        cell_h=96,
        body_w=42,
        body_h=60,
        bg_color=(0, 255, 0),
        fringe_color=(30, 185, 35),
        true_alpha=False,
    )
    # Introduce slight PNG/AI compression jitter in corner background pixels
    arr = np.array(raw, dtype=np.uint8)
    arr[0:4, 0:4] = (5, 248, 6)
    jittered = Image.fromarray(arr, mode="RGB")

    res = chroma_key_image(jittered, key_color="#00FF00", component_mode="all", hard_alpha=True)
    out = np.array(res.image, dtype=np.uint8)

    assert res.image.mode == "RGBA"
    assert res.stats["had_true_alpha"] is False
    assert res.stats["semi_alpha_pixels"] == 0
    assert res.stats["residual_chroma_pixels"] == 0
    assert res.stats["opaque_pixels"] > 0
    assert res.stats["transparent_pixels"] > 0
    # Background corners must be completely transparent with zeroed RGB
    assert np.all(out[0:4, 0:4, 3] == 0)
    assert np.all(out[0:4, 0:4, :3] == 0)
    # Double-check residual mask directly on output RGBA
    assert int(compute_residual_chroma_mask(out, (0, 255, 0)).sum()) == 0


def test_true_alpha_passthrough_preserves_internal_green() -> None:
    """Images with real alpha bypass chroma keying and keep intentional green foreground pixels."""
    arr = np.zeros((64, 64, 4), dtype=np.uint8)
    # Opaque dark armor body
    arr[16:52, 16:48] = (40, 45, 80, 255)
    # Intentional bright green gem inside the foreground sprite
    arr[24:32, 24:32] = (0, 255, 0, 255)
    # Semi-transparent rim to verify hard_alpha quantization
    arr[15, 16:48] = (40, 45, 80, 90)
    arr[52, 16:48] = (40, 45, 80, 200)
    img = Image.fromarray(arr, mode="RGBA")

    res = chroma_key_image(img, key_color="#00FF00", hard_alpha=True)
    out = np.array(res.image, dtype=np.uint8)

    assert res.stats["had_true_alpha"] is True
    assert res.stats["semi_alpha_pixels"] == 0
    # Intentional green gem must remain opaque and unmodified
    assert np.all(out[24:32, 24:32] == np.array([0, 255, 0, 255], dtype=np.uint8))
    # Semi-alpha pixels snapped cleanly: 90 -> 0, 200 -> 255
    assert np.all(out[15, 16:48, 3] == 0)
    assert np.all(out[52, 16:48, 3] == 255)


def test_magenta_and_purple_accents_preserved() -> None:
    """Magenta and purple accents survive green chroma keying with exact RGB values."""
    arr = np.full((64, 64, 3), (0, 255, 0), dtype=np.uint8)
    # Body with distinct magenta and purple interior regions
    arr[12:52, 12:52] = (35, 40, 75)
    arr[18:28, 18:28] = (255, 0, 255)  # pure magenta
    arr[32:44, 30:44] = (165, 45, 220)  # vivid purple
    img = Image.fromarray(arr, mode="RGB")

    res = chroma_key_image(img, key_color="#00FF00", component_mode="all")
    out = np.array(res.image, dtype=np.uint8)

    assert res.stats["magenta_preserved_pixels"] >= (10 * 10 + 12 * 14)
    assert np.all(out[18:28, 18:28] == np.array([255, 0, 255, 255], dtype=np.uint8))
    assert np.all(out[32:44, 30:44] == np.array([165, 45, 220, 255], dtype=np.uint8))


def test_disconnected_vfx_preserved_in_all_mode_and_dropped_in_largest_mode() -> None:
    """component_mode='all' retains disconnected floating VFX; 'largest' keeps only main body."""
    raw = make_sprite_cell(
        cell_w=112,
        cell_h=112,
        body_w=44,
        body_h=64,
        vfx_color=(40, 210, 250),
        bg_color=(0, 255, 0),
        true_alpha=False,
    )

    res_all = chroma_key_image(raw, key_color="#00FF00", component_mode="all")
    out_all = np.array(res_all.image, dtype=np.uint8)
    vfx_pixels_all = int(
        np.all(out_all[:, :, :3] == np.array([40, 210, 250], dtype=np.uint8), axis=2).sum()
    )

    assert res_all.stats["component_count"] >= 2
    assert vfx_pixels_all >= 16

    res_largest = chroma_key_image(raw, key_color="#00FF00", component_mode="largest")
    out_largest = np.array(res_largest.image, dtype=np.uint8)
    vfx_pixels_largest = int(
        np.all(out_largest[:, :, :3] == np.array([40, 210, 250], dtype=np.uint8), axis=2).sum()
    )

    assert res_largest.stats["component_count"] == 1
    assert vfx_pixels_largest == 0
    assert res_largest.stats["opaque_pixels"] < res_all.stats["opaque_pixels"]


def test_residual_chroma_mask_detects_stray_green_pixels() -> None:
    """compute_residual_chroma_mask accurately flags leftover bright green opaque pixels."""
    rgba = np.zeros((32, 32, 4), dtype=np.uint8)
    rgba[8:24, 8:24] = (50, 60, 90, 255)
    assert int(compute_residual_chroma_mask(rgba, (0, 255, 0)).sum()) == 0

    # Inject 4 bright green opaque pixels
    rgba[10:12, 10:12] = (10, 230, 15, 255)
    assert int(compute_residual_chroma_mask(rgba, (0, 255, 0)).sum()) == 4


def test_invalid_component_mode_fails_closed() -> None:
    """Unsupported component_mode raises ValueError."""
    raw = make_sprite_cell(cell_w=64, cell_h=64, body_w=24, body_h=32, true_alpha=True)
    with pytest.raises(ValueError, match="Unsupported component_mode"):
        chroma_key_image(raw, component_mode="invalid_mode")
