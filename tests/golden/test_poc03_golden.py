"""Golden regression tests against the committed POC-03 Gate Warden baseline."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from character_pixel.config import POC03_STATES, sha256_file
from character_pixel.pipeline import build_character, validate_bundle
from character_pixel.pipeline.chroma_key import compute_residual_chroma_mask


def _silhouette_iou(img_a: np.ndarray, img_b: np.ndarray) -> float:
    mask_a = img_a[:, :, 3] > 0
    mask_b = img_b[:, :, 3] > 0
    inter = int((mask_a & mask_b).sum())
    union = int((mask_a | mask_b).sum())
    return float(inter) / float(max(1, union))


def test_committed_poc03_golden_fixture_integrity_and_atlas_pixel_equality(
    repo_root: Path,
) -> None:
    """Committed POC-03 golden fixture has 21 clean 192x192 RGBA frames matching its atlas pixels."""
    golden_dir = repo_root / "assets" / "fixtures" / "gate_warden_poc03_golden"
    meta_path = golden_dir / "atlas" / "gate_warden_animation.json"
    atlas_path = golden_dir / "atlas" / "gate_warden_atlas.png"

    assert meta_path.is_file()
    assert atlas_path.is_file()

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["cell"] == [192, 192]
    assert meta["pivot"] == [96, 184]
    assert list(meta["states"].keys()) == list(POC03_STATES)

    expected_sha = next(iter(meta["pages"].values()))
    assert sha256_file(atlas_path) == expected_sha

    with Image.open(atlas_path) as atlas_im:
        assert atlas_im.size == (1024, 1024)
        assert atlas_im.mode == "RGBA"
        atlas_arr = np.array(atlas_im, dtype=np.uint8)

    expected_counts = {"idle": 6, "attack": 6, "hit": 3, "defeat": 6}
    total_frames = 0
    for st_name in POC03_STATES:
        rects = meta["states"][st_name]["frames"]
        assert len(rects) == expected_counts[st_name]
        for idx, (x, y, w, h, p_idx) in enumerate(rects):
            assert (w, h, p_idx) == (192, 192, 0)
            frame_path = golden_dir / "frames" / st_name / f"{st_name}_{idx + 1:02d}.png"
            assert frame_path.is_file()

            with Image.open(frame_path) as fr_im:
                assert fr_im.size == (192, 192)
                assert fr_im.mode == "RGBA"
                fr_arr = np.array(fr_im, dtype=np.uint8)

            alpha = fr_arr[:, :, 3]
            # 0 semi-alpha pixels
            assert int(((alpha > 0) & (alpha < 255)).sum()) == 0
            # 0 edge-touch pixels
            ys, xs = np.where(alpha > 0)
            assert len(xs) > 0
            assert int(xs.min()) > 0 and int(xs.max()) < 191
            assert int(ys.min()) > 0 and int(ys.max()) < 191
            # Ground foot baseline locked to pivot_y = 184
            assert int(ys.max()) + 1 == 184
            # 0 residual green chroma pixels
            assert int(compute_residual_chroma_mask(fr_arr, (0, 255, 0)).sum()) == 0
            # Exact pixel equality against atlas slice
            atlas_crop = atlas_arr[y : y + h, x : x + w]
            assert np.array_equal(fr_arr, atlas_crop), f"Atlas mismatch on {st_name}[{idx}]"
            total_frames += 1

    assert total_frames == 21


def test_poc03_golden_build_matches_golden_baseline(
    tmp_path: Path, repo_root: Path
) -> None:
    """Building with --poc03-golden matches the golden baseline on geometry, scale lock, and silhouettes."""
    golden_dir = repo_root / "assets" / "fixtures" / "gate_warden_poc03_golden"
    golden_meta = json.loads(
        (golden_dir / "atlas" / "gate_warden_animation.json").read_text(encoding="utf-8")
    )

    out_dir = tmp_path / "poc03_rebuilt"
    res = build_character(
        config_path=repo_root / "configs" / "gate_warden.json",
        out_dir=out_dir,
        poc03_golden=True,
        export_preview_artifacts=False,
        validate_output=True,
    )

    assert res["ok"] is True
    assert res["built_states"] == list(POC03_STATES)
    assert res["total_frames"] == 21
    assert res["pages_count"] == 1

    val = validate_bundle(out_dir)
    assert val.ok is True, val.errors
    assert val.summary["total_semi_alpha_pixels"] == 0
    assert val.summary["total_residual_chroma_pixels"] == 0
    assert val.summary["edge_touch_frames"] == []

    built_manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    built_report = json.loads((out_dir / "build_report.json").read_text(encoding="utf-8"))

    assert built_manifest["cell"] == golden_meta["cell"] == [192, 192]
    assert built_manifest["pivot"] == golden_meta["pivot"] == [96, 184]
    assert built_manifest["states"]["attack"]["events"] == [{"frame": 3, "name": "hit"}]
    assert built_manifest["states"]["defeat"]["hold"] is True

    # Cross-sheet body-width scale lock parity with golden POC-03 refinement
    golden_defeat_scale = golden_meta["poc_meta"]["defeat_scale_refinement"]["poc03_scale"]
    built_idle_scale = built_report["normalization"]["states"]["idle"]["applied_scale"]
    built_defeat_scale = built_report["normalization"]["states"]["defeat"]["applied_scale"]
    assert built_defeat_scale == pytest.approx(golden_defeat_scale, abs=0.01)
    assert abs(built_defeat_scale - built_idle_scale) / built_idle_scale < 0.02

    # Compare every built frame against built atlas (exact pixel equality) AND golden baseline
    with Image.open(out_dir / "gate_warden.png") as built_atlas_im:
        assert built_atlas_im.size == (1024, 1024)
        built_atlas = np.array(built_atlas_im.convert("RGBA"), dtype=np.uint8)

    min_iou_by_state = {
        "idle": 0.90,
        "attack": 0.85,
        "hit": 0.75,
        "defeat": 0.90,
    }
    for st_name in POC03_STATES:
        golden_st = golden_meta["states"][st_name]
        built_st = built_manifest["states"][st_name]
        assert built_st["fps"] == golden_st["fps"]
        assert built_st["loop"] == golden_st["loop"]
        assert len(built_st["frames"]) == len(golden_st["frames"])

        for idx, (x, y, w, h, p_idx) in enumerate(built_st["frames"]):
            assert p_idx == 0
            b_frame_path = out_dir / "frames" / st_name / f"{st_name}_{idx + 1:02d}.png"
            g_frame_path = golden_dir / "frames" / st_name / f"{st_name}_{idx + 1:02d}.png"
            with Image.open(b_frame_path) as bf, Image.open(g_frame_path) as gf:
                b_arr = np.array(bf.convert("RGBA"), dtype=np.uint8)
                g_arr = np.array(gf.convert("RGBA"), dtype=np.uint8)

            # Built atlas slice matches built standalone frame pixel-for-pixel
            assert np.array_equal(b_arr, built_atlas[y : y + h, x : x + w])

            # Foot baseline matches golden pivot_y = 184
            b_ys, _ = np.where(b_arr[:, :, 3] > 0)
            assert int(b_ys.max()) + 1 == 184

            # High silhouette IoU against committed POC-03 golden frame
            iou = _silhouette_iou(b_arr, g_arr)
            assert iou >= min_iou_by_state[st_name], (
                f"{st_name}[{idx}] silhouette IoU {iou:.3f} < {min_iou_by_state[st_name]}"
            )


def test_poc03_named_version_pixel_hashes_and_diff_vs_approved_63(
    tmp_path: Path, repo_root: Path
) -> None:
    """Emit versioned RGBA pixel hashes and diff report comparing named versions without altering golden."""
    from character_pixel.pipeline.diff_report import compute_bundle_pixel_hashes, diff_bundles

    golden_dir = repo_root / "assets" / "fixtures" / "gate_warden_poc03_golden"
    approved_63_dir = repo_root / "assets" / "approved" / "gate_warden"

    # Named version hash snapshot for untouched POC-03 golden 21
    g_hashes = compute_bundle_pixel_hashes(golden_dir, version_label="poc03_golden_21")
    assert g_hashes["version_label"] == "poc03_golden_21"
    assert g_hashes["total_frames"] == 21
    assert g_hashes["state_counts"] == {"attack": 6, "defeat": 6, "hit": 3, "idle": 6}
    assert len(g_hashes["bundle_rgba_sha256"]) == 64

    # Re-building POC-03 emits versioned pixel hashes in build_report.json and diff_report.json
    out_dir = tmp_path / "poc03_diff_check"
    build_character(
        config_path=repo_root / "configs" / "gate_warden.json",
        out_dir=out_dir,
        poc03_golden=True,
        export_preview_artifacts=False,
        validate_output=True,
        baseline_diff_dir=golden_dir,
        baseline_version="poc03_golden_21",
        candidate_version="poc03_rebuilt_r1",
    )
    report = json.loads((out_dir / "build_report.json").read_text(encoding="utf-8"))
    assert report["versioned_pixel_hashes"]["version_label"] == "poc03_rebuilt_r1"
    assert report["diff_report_present"] is True
    diff_data = json.loads((out_dir / "diff_report.json").read_text(encoding="utf-8"))
    assert diff_data["baseline_version"] == "poc03_golden_21"
    assert diff_data["candidate_version"] == "poc03_rebuilt_r1"
    assert diff_data["common_states"] == ["attack", "defeat", "hit", "idle"]

    # Diff full 63-frame build against previous approved_63_v1.0.0
    rebuilt_63 = tmp_path / "gw_63_r1"
    build_character(
        config_path=repo_root / "configs" / "gate_warden.json",
        out_dir=rebuilt_63,
        export_preview_artifacts=False,
        validate_output=True,
    )
    diff_63 = diff_bundles(
        approved_63_dir,
        rebuilt_63,
        baseline_version="approved_63_v1.0.0",
        candidate_version="gate_warden_63_r1",
    )
    assert diff_63["baseline_version"] == "approved_63_v1.0.0"
    assert diff_63["candidate_version"] == "gate_warden_63_r1"
    assert diff_63["added_states"] == []
    assert diff_63["removed_states"] == []
    # Ultimate changed due to per-frame body scale recovery (without regenerating raw);
    # ult[4] stays at exact max-fit scale 0.4466 so 9/10 frames change, 51/63 overall unchanged.
    assert diff_63["states"]["ultimate"]["identical"] is False
    assert diff_63["states"]["ultimate"]["changed_frame_count"] == 9
    # Normalization refuses misleading PASS while ultimate has baked VFX & clamping
    rep_63 = json.loads((rebuilt_63 / "build_report.json").read_text(encoding="utf-8"))
    assert rep_63["normalization"]["summary"]["misleading_pass_prevented"] is True
    assert rep_63["normalization"]["states"]["ultimate"]["vfx_separation_required"] is True
    assert rep_63["normalization"]["states"]["ultimate"]["qc_status"] != "PASS"
