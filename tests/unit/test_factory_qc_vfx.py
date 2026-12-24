"""Unit tests for Factory R5 (QC, targeted repair, gates) and R6 (VFX packaging & comparison)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image

from character_pixel.factory import (
    ART_REAUTHOR_VFX_REQUIRED,
    apply_frame_patch,
    build_identity_lock,
    classify_qc_failure,
    create_animation_plan,
    dispatch_state_job,
    evaluate_gates,
    evaluate_vfx_flags,
    import_job_result,
    init_project,
    package_vfx_atlas,
    plan_targeted_repair,
    register_canonical_candidate,
    render_revision_comparison,
    rollback_state_revision,
    run_state_qc,
)


def _make_sheet(path: Path, rows: int = 2, cols: int = 3, cell: int = 48, duplicate_all: bool = False) -> Path:
    img = Image.new("RGB", (cols * cell, rows * cell), (0, 255, 0))
    arr = np.array(img, dtype=np.uint8)
    for r in range(rows):
        for c in range(cols):
            shift = 0 if duplicate_all else (r * cols + c)
            x0, y0 = c * cell + 8 + (shift % 4), r * cell + 8
            x1, y1 = c * cell + cell - 8, r * cell + cell - 4
            arr[y0:y1, x0:x1] = (80 + shift * 15, 110 + (shift * 10) % 100, 200)
    Image.fromarray(arr, mode="RGB").save(path, format="PNG")
    return path


def test_state_qc_and_failure_classification(tmp_path: Path) -> None:
    clean = _make_sheet(tmp_path / "clean.png", duplicate_all=False)
    res_clean = run_state_qc(clean, state_name="idle", rows=2, cols=3, expected_frames=6)
    assert res_clean["status"] in ("PASS", "WARN")
    assert res_clean["confidence"] == "high"

    dups = _make_sheet(tmp_path / "dups.png", duplicate_all=True)
    res_dup = run_state_qc(dups, state_name="idle", rows=2, cols=3, expected_frames=6)
    assert res_dup["metrics"]["exact_duplicate_pairs"]
    assert classify_qc_failure(res_dup) in ("ai_art_failure", "mixed")


def test_targeted_repair_patch_and_rollback(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    init_project(root, "patch_hero", cell=(64, 64), pivot=(32, 60), state_selection=["idle"])
    can = _make_sheet(tmp_path / "can.png", rows=1, cols=1, cell=64)
    register_canonical_candidate(root, "patch_hero", can)
    build_identity_lock(root, "patch_hero")
    create_animation_plan(root, "patch_hero")

    job = dispatch_state_job(root, "patch_hero", "idle")
    orig_sheet = _make_sheet(tmp_path / "idle.png", rows=2, cols=3, cell=48)
    import_job_result(root, "patch_hero", job["job_id"], orig_sheet)

    ticket = plan_targeted_repair(root, "patch_hero", "idle", frame_indices=[2], reason="fix frame 2 shield")
    assert ticket["repair_frames"] == [2]
    assert ticket["preserved_frames"] == [0, 1, 3, 4, 5]

    patch_tile = Image.new("RGBA", (48, 48), (0, 255, 0, 255))
    p_arr = np.array(patch_tile, dtype=np.uint8)
    p_arr[10:42, 12:36] = (255, 40, 40, 255)
    patch_path = tmp_path / "frame2_patch.png"
    Image.fromarray(p_arr, mode="RGBA").save(patch_path)

    patch_res = apply_frame_patch(root, "patch_hero", "idle", {2: patch_path}, reason="apply frame 2 fix")
    assert patch_res["new_rev"] == "rev_002"
    assert patch_res["patched_frames"] == [2]
    assert patch_res["preserved_frames"] == [0, 1, 3, 4, 5]

    # Verify untouched frame 0 matches original pixel-for-pixel
    with Image.open(orig_sheet) as im_o, Image.open(root / "patch_hero" / patch_res["path"]) as im_n:
        f0_o = np.array(im_o.convert("RGBA").crop((0, 0, 48, 48)))
        f0_n = np.array(im_n.convert("RGBA").crop((0, 0, 48, 48)))
        assert np.array_equal(f0_o, f0_n)

    # Rollback to rev_001
    rb = rollback_state_revision(root, "patch_hero", "idle", "rev_001")
    assert rb["current_rev"] == "rev_001"


def test_gates_always_keep_game_integration_false() -> None:
    gates = evaluate_gates(
        technical_pass=True,
        visual_reviewer_pass=True,
        owner_approved=True,
        export_compatible=True,
    )
    assert gates["technical_pass"] is True
    assert gates["visual_reviewer_pass"] is True
    assert gates["owner_approved"] is True
    assert gates["export_compatible"] is True
    assert gates["game_integration_ready"] is False


def test_owner_approval_gated_on_technical_pass(tmp_path: Path) -> None:
    from character_pixel.factory import load_project, save_review_decision

    root = tmp_path / "projects"
    init_project(root, "gate_char", state_selection=["idle"])
    save_review_decision(root, "gate_char", reviewer="owner", owner_approved=True)
    proj = load_project(root, "gate_char")
    assert proj["owner_approved"] is True
    assert proj["status"] != "APPROVED"
    assert proj["status"] == "REVIEW_PENDING"


def test_vfx_flag_packaging_and_revision_comparison(tmp_path: Path) -> None:
    flagged = evaluate_vfx_flags({"summary": {"vfx_separation_required_states": ["ultimate"]}})
    assert flagged["vfx_separation_required"] is True
    assert ART_REAUTHOR_VFX_REQUIRED in flagged["flags"]

    vfx_frame = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    arr = np.array(vfx_frame, dtype=np.uint8)
    arr[16:48, 16:48] = (255, 80, 255, 255)
    vfx_img = Image.fromarray(arr, mode="RGBA")
    vfx_meta = package_vfx_atlas(
        character_id="synth_boss",
        vfx_state_frames={"ultimate": [vfx_img, vfx_img]},
        output_dir=tmp_path / "vfx_out",
        cell=(64, 64),
        pivot=(32, 60),
    )
    assert vfx_meta["total_frames"] == 2
    assert (tmp_path / "vfx_out" / "vfx_manifest.json").is_file()

    comp = render_revision_comparison(vfx_img, vfx_img, output_path=tmp_path / "comp.png")
    assert comp.width > vfx_img.width * 2
    assert (tmp_path / "comp.png").is_file()
