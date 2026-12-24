"""Unit tests for sprite grid extraction and nearest-neighbor cross-sheet normalization."""

from __future__ import annotations

import numpy as np
import pytest
from PIL import Image

from character_pixel.pipeline.extract_frames import ExtractionError, extract_frames
from character_pixel.pipeline.normalize import NormalizationError, normalize_character_states
from tests.conftest import make_sprite_cell, make_sprite_sheet


@pytest.mark.parametrize(
    ("rows", "cols", "expected_frames"),
    [
        (2, 3, 6),
        (1, 3, 3),
        (2, 4, 8),
        (2, 5, 10),
        (3, 4, 12),
    ],
)
def test_extract_canonical_grids(rows: int, cols: int, expected_frames: int) -> None:
    """Auto-gutter extraction cleanly splits 2x3, 1x3, 2x4, 2x5, and 3x4 sprite sheets."""
    sheet = make_sprite_sheet(
        rows,
        cols,
        cell_w=80,
        cell_h=80,
        gutter=12,
        true_alpha=True,
        active_frames=expected_frames,
    )
    res = extract_frames(sheet, rows=rows, cols=cols, expected_frames=expected_frames)

    assert len(res.frames) == expected_frames
    assert len(res.row_bounds) == rows + 1
    assert len(res.col_bounds) == cols + 1
    assert res.stats["grid"] == f"{rows}x{cols}"
    assert res.stats["row_cuts_fg_pixels"] == [0] * (rows - 1)
    assert res.stats["col_cuts_fg_pixels"] == [0] * (cols - 1)

    # Every extracted frame has non-empty unique pixel content in row-major order
    signatures = set()
    for fr in res.frames:
        arr = np.array(fr, dtype=np.uint8)
        assert int((arr[:, :, 3] > 0).sum()) >= 16
        signatures.add(arr.tobytes())
    assert len(signatures) == expected_frames


def test_extract_manual_split_overrides() -> None:
    """Manual row_splits and col_splits override auto-detection cleanly (both internal & full forms)."""
    sheet = make_sprite_sheet(2, 3, cell_w=64, cell_h=64, gutter=8, true_alpha=True)
    w, h = sheet.size

    # Form A: internal cut coordinates (length = count - 1)
    res_internal = extract_frames(
        sheet,
        rows=2,
        cols=3,
        row_splits=[h // 2],
        col_splits=[w // 3, (2 * w) // 3],
    )
    assert len(res_internal.frames) == 6
    assert res_internal.stats["row_split_mode"] == "manual"
    assert res_internal.stats["col_split_mode"] == "manual"
    assert res_internal.row_bounds == [0, h // 2, h]
    assert res_internal.col_bounds == [0, w // 3, (2 * w) // 3, w]

    # Form B: full boundary coordinates (length = count + 1)
    res_full = extract_frames(
        sheet,
        rows=2,
        cols=3,
        row_splits=[0, h // 2, h],
        col_splits=[0, w // 3, (2 * w) // 3, w],
    )
    assert len(res_full.frames) == 6
    for f_a, f_b in zip(res_internal.frames, res_full.frames):
        assert np.array_equal(np.array(f_a), np.array(f_b))


def test_extract_fails_closed_on_malformed_grid_and_counts() -> None:
    """Malformed grids, invalid counts, ambiguous gutters, and empty cells fail closed."""
    sheet = make_sprite_sheet(2, 3, cell_w=64, cell_h=64, gutter=10, true_alpha=True)

    # Zero/negative grid dimensions
    with pytest.raises(ExtractionError):
        extract_frames(sheet, rows=0, cols=3)
    with pytest.raises(ExtractionError):
        extract_frames(sheet, rows=2, cols=0)

    # expected_frames exceeding capacity or < 1
    with pytest.raises(ExtractionError):
        extract_frames(sheet, rows=2, cols=3, expected_frames=7)
    with pytest.raises(ExtractionError):
        extract_frames(sheet, rows=2, cols=3, expected_frames=0)

    # Non-monotonic manual splits
    with pytest.raises(ExtractionError):
        extract_frames(sheet, rows=2, cols=3, col_splits=[100, 50])

    # Wrong manual split count
    with pytest.raises(ExtractionError):
        extract_frames(sheet, rows=2, cols=3, col_splits=[50])

    # Empty cell in active slot
    sparse = make_sprite_sheet(2, 3, cell_w=64, cell_h=64, gutter=10, active_frames=5)
    with pytest.raises(ExtractionError, match="Empty or near-empty cell"):
        extract_frames(sparse, rows=2, cols=3, expected_frames=6)

    # Ambiguous gutter: solid opaque sheet with no valley
    solid = Image.new("RGBA", (180, 120), (80, 90, 140, 255))
    with pytest.raises(ExtractionError, match="Ambiguous"):
        extract_frames(solid, rows=2, cols=3)


def test_normalize_nearest_preserves_crisp_palette_and_zero_semi_alpha() -> None:
    """Normalization uses strict NEAREST resampling (no blended colors) and 0 semi-alpha."""
    # Build a crisp 3-color sprite with intentional semi-alpha fringe pixels
    frame = make_sprite_cell(
        cell_w=100,
        cell_h=100,
        body_w=50,
        body_h=70,
        vfx_color=None,
        true_alpha=True,
        semi_alpha_pixels=True,
    )
    src_arr = np.array(frame, dtype=np.uint8)
    src_opaque_rgb = {
        tuple(px.tolist()) for px in src_arr[src_arr[:, :, 3] > 0][:, :3]
    }

    res = normalize_character_states(
        {"idle": [frame]},
        cell_size=(192, 192),
        pivot=(96, 184),
        target_body_width=140,
        pixel_profile=True,
    )

    assert res.summary["resampling"] == "NEAREST"
    assert res.summary["total_semi_alpha_pixels"] == 0
    assert res.summary["total_edge_touch_frames"] == 0

    out_frame = res.frames_by_state["idle"][0]
    assert out_frame.size == (192, 192)
    out_arr = np.array(out_frame, dtype=np.uint8)

    # Strictly binary alpha (0 or 255)
    unique_alpha = set(np.unique(out_arr[:, :, 3]).tolist())
    assert unique_alpha <= {0, 255}
    # Transparent pixels have zeroed RGB
    assert np.all(out_arr[out_arr[:, :, 3] == 0, :3] == 0)
    # Every opaque RGB color must come directly from the input palette (proving NEAREST, no interpolation)
    out_opaque_rgb = {
        tuple(px.tolist()) for px in out_arr[out_arr[:, :, 3] == 255][:, :3]
    }
    assert out_opaque_rgb.issubset(src_opaque_rgb)


def test_cross_sheet_body_width_lock_defeat_matches_idle_scale() -> None:
    """Defeat collapse animation locks scale to core body width, matching Idle rather than shrinking."""
    # Idle: standing character (body_w=120, body_h=150)
    idle_frames = [
        make_sprite_cell(
            cell_w=240,
            cell_h=240,
            body_w=120,
            body_h=150,
            vfx_color=None,
            true_alpha=True,
            tag_seed=i,
        )
        for i in range(6)
    ]
    # Defeat: falling/collapsed poses with SAME body width (120) but progressively shorter heights
    defeat_heights = [140, 115, 95, 80, 62, 54]
    defeat_frames = [
        make_sprite_cell(
            cell_w=240,
            cell_h=240,
            body_w=120,
            body_h=bh,
            vfx_color=None,
            true_alpha=True,
            tag_seed=10 + i,
        )
        for i, bh in enumerate(defeat_heights)
    ]
    # Attack: same body_w=120 plus detached floating VFX orb (must NOT distort body_w lock!)
    attack_frames = [
        make_sprite_cell(
            cell_w=240,
            cell_h=240,
            body_w=120,
            body_h=150,
            vfx_color=(40, 210, 250),
            true_alpha=True,
            tag_seed=20 + i,
        )
        for i in range(4)
    ]

    res = normalize_character_states(
        {"idle": idle_frames, "defeat": defeat_frames, "attack": attack_frames},
        cell_size=(192, 192),
        pivot=(96, 184),
        reference_state="idle",
        target_body_width=144,
        safe_margin=4,
    )

    idle_scale = res.qc_by_state["idle"]["applied_scale"]
    defeat_scale = res.qc_by_state["defeat"]["applied_scale"]
    attack_scale = res.qc_by_state["attack"]["applied_scale"]

    assert idle_scale == pytest.approx(144 / 120, abs=1e-3)
    assert defeat_scale == pytest.approx(idle_scale, abs=1e-3)
    assert attack_scale == pytest.approx(idle_scale, abs=1e-3)
    assert res.qc_by_state["defeat"]["scale_policy"] == "cross_sheet_body_width_lock_to_idle"


def test_normalize_foot_baseline_alignment_and_empty_frame_rejection() -> None:
    """All normalized frames align their bottom opaque pixel row exactly to pivot_y."""
    frames = [
        make_sprite_cell(
            cell_w=160,
            cell_h=160,
            body_w=64,
            body_h=h,
            vfx_color=None,
            foot_margin=fm,
            true_alpha=True,
            tag_seed=i,
        )
        for i, (h, fm) in enumerate([(90, 4), (70, 25), (50, 40)])
    ]
    res = normalize_character_states(
        {"idle": frames},
        cell_size=(192, 192),
        pivot=(96, 184),
        target_body_width=128,
    )

    assert res.summary["max_foot_baseline_drift_px"] == 0
    for fr_img, fr_qc in zip(res.frames_by_state["idle"], res.qc_by_state["idle"]["frames"]):
        arr = np.array(fr_img, dtype=np.uint8)
        ys, _ = np.where(arr[:, :, 3] > 0)
        assert int(ys.max()) + 1 == 184
        assert fr_qc["bottom_y"] == 184
        assert fr_qc["foot_baseline_drift_px"] == 0
        assert fr_qc["edge_touch"] is False

    # Empty transparent frame must fail closed
    empty = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    with pytest.raises(NormalizationError, match="empty transparent frame"):
        normalize_character_states({"idle": [empty]})


def test_normalize_explicit_body_box_airborne_offset_and_no_vfx_drift() -> None:
    """Explicit body_box isolates body from asymmetric VFX, keeps center anchored, and honors airborne offset."""
    # Draw body on the left (x=20..70, y=30..110, cx=45) and asymmetric VFX right side (x=75..130) that fits inside cell margin
    arr = np.zeros((140, 160, 4), dtype=np.uint8)
    arr[30:110, 20:70] = (90, 60, 140, 255)   # body 50x80, center x=45, bottom y=110
    arr[40:80, 75:130] = (240, 120, 255, 255)  # detached VFX right side (max right offset 85px <= 92px margin)
    frame = Image.fromarray(arr, mode="RGBA")

    # Idle reference with same body width=50
    idle_arr = np.zeros((140, 160, 4), dtype=np.uint8)
    idle_arr[30:110, 55:105] = (90, 60, 140, 255)
    idle_frame = Image.fromarray(idle_arr, mode="RGBA")

    res = normalize_character_states(
        {"idle": [idle_frame], "ultimate": [frame]},
        cell_size=(192, 192),
        pivot=(96, 184),
        reference_state="idle",
        target_body_width=50,
        frame_overrides={
            "ultimate": {
                0: {
                    "body_box": [20, 30, 70, 110],
                    "anchor_offset": [0, -12],
                    "airborne": True,
                }
            }
        },
        safe_margin=4,
    )
    ult_qc = res.qc_by_state["ultimate"]["frames"][0]
    assert ult_qc["body_box_source"] == "explicit"
    assert ult_qc["airborne"] is True
    assert ult_qc["expected_bottom_y"] == 172
    assert ult_qc["foot_baseline_drift_px"] == 0
    assert ult_qc["anchor_clamped"] is False
    assert abs(ult_qc["body_drift_px"]) <= 1.0
    assert ult_qc["vfx_extents_px"]["right"] > 0
    assert res.qc_by_state["ultimate"]["airborne_frames"] == [0]

    # When asymmetric VFX overflows the safe margin, anchor_clamped MUST honestly flag the drift!
    big_arr = np.zeros((140, 200, 4), dtype=np.uint8)
    big_arr[30:110, 20:70] = (90, 60, 140, 255)
    big_arr[40:80, 75:175] = (240, 120, 255, 255)
    res_clamp = normalize_character_states(
        {"idle": [idle_frame], "ultimate": [Image.fromarray(big_arr, mode="RGBA")]},
        cell_size=(192, 192),
        pivot=(96, 184),
        reference_state="idle",
        target_body_width=50,
        frame_overrides={"ultimate": {0: {"body_box": [20, 30, 70, 110]}}},
        safe_margin=4,
    )
    assert res_clamp.qc_by_state["ultimate"]["frames"][0]["anchor_clamped"] is True
    assert res_clamp.qc_by_state["ultimate"]["qc_status"] != "PASS"


def test_normalize_refuses_misleading_pass_on_clamp_and_vfx() -> None:
    """Clamped VFX-heavy state must NOT emit misleading PASS status."""
    # Idle body width=100, height=100
    idle = make_sprite_cell(cell_w=200, cell_h=200, body_w=100, body_h=100, true_alpha=True)
    # Ultimate body width=100 plus giant detached VFX forcing clamp inside 192x192 cell
    ult = make_sprite_cell(
        cell_w=320,
        cell_h=260,
        body_w=100,
        body_h=100,
        vfx_color=(50, 220, 255),
        true_alpha=True,
    )
    res = normalize_character_states(
        {"idle": [idle], "ultimate": [ult]},
        cell_size=(192, 192),
        pivot=(96, 184),
        reference_state="idle",
        target_body_width=160,
        frame_scale_modes={"ultimate": "per_frame_body"},
        safe_margin=4,
    )
    assert res.qc_by_state["ultimate"]["scale_clamped"] is True
    assert res.qc_by_state["ultimate"]["vfx_separation_required"] is True
    assert res.qc_by_state["ultimate"]["qc_status"] != "PASS"
    assert res.summary["normalization_qc_status"] != "PASS"
    assert res.summary["misleading_pass_prevented"] is True
