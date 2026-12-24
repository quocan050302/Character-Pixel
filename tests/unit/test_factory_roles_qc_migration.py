"""Unit tests for CP-04 R2 (roles), R3 (temporal/role QC), R4 (migrate->plan fix), and R5 (layers & roundtrip)."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from character_pixel.config import find_repo_root
from character_pixel.factory import (
    ART_REAUTHOR_REQUIRED,
    ART_REAUTHOR_VFX_REQUIRED,
    FactoryError,
    QC_ISSUE_TAXONOMY,
    QC_SCHEMA_VERSION,
    build_identity_lock,
    build_layer_metadata,
    build_project,
    check_key_color_safety,
    create_animation_plan,
    create_batch,
    dispatch_state_job,
    get_role_anchor_mode,
    get_role_preset,
    import_job_result,
    init_project,
    list_role_presets,
    migrate_legacy_config,
    register_canonical_candidate,
    run_batch,
    run_state_qc,
    verify_atlas_roundtrip,
    verify_composite_sync,
)


def _save_rgb_sheet(path: Path, arr: np.ndarray) -> Path:
    Image.fromarray(arr, mode="RGB").save(path, format="PNG")
    return path


def test_role_presets_and_legacy_63f_preserved(tmp_path: Path) -> None:
    expected_roles = {"tank_shield", "melee", "ranged_archer", "mage", "floating_support", "boss"}
    presets = list_role_presets()
    assert expected_roles.issubset({p["role_id"] for p in presets})
    assert get_role_anchor_mode("floating_support") == "hover_body"
    assert get_role_anchor_mode("tank_shield") == "ground"
    assert get_role_anchor_mode("ranged_archer") == "ground"

    with pytest.raises(FactoryError):
        get_role_preset("nonexistent_role", strict=True)

    root = tmp_path / "projects"
    for role_id in sorted(expected_roles):
        cid = f"role_{role_id}"
        init_project(root, cid, role=role_id, profile="apl_legacy_9state")
        plan = create_animation_plan(root, cid)
        assert plan["total_frames"] == 63
        counts = [plan["states"][s]["frames"] for s in plan["state_order"]]
        assert counts == [6, 6, 6, 8, 10, 3, 6, 6, 12]
        assert plan["role"] == role_id
        expected_anchor = "hover_body" if role_id == "floating_support" else "ground"
        assert plan["anchor_mode"] == expected_anchor
        assert plan["states"]["defeat"]["height_exempt"] is True

    # Key color advisory warns on green/cyan palettes against #00FF00
    warn = check_key_color_safety("#00FF00", ["#10D040", "#10D0D0", "#303060"])
    assert warn["safe"] is False
    assert len(warn["conflicting_colors"]) == 2
    assert warn["warnings"]

    safe = check_key_color_safety("#00FF00", ["#8020A0", "#F09020", "#E0E0F0"])
    assert safe["safe"] is True
    assert not safe["warnings"]


def test_qc_v2_seeded_temporal_and_role_defects(tmp_path: Path) -> None:
    assert QC_SCHEMA_VERSION == "2.0.0"
    for cat in (
        "deterministic_postprocess",
        "ai_art_failure",
        "semantic_identity",
        "animation_temporal",
        "vfx_separation",
        "provider_failure",
        "input_blocked",
        "manual_review_required",
    ):
        assert cat in QC_ISSUE_TAXONOMY

    # 1. Row-repeat defect (row 1 mirrors row 0 identically)
    cell = 48
    arr_rep = np.full((2 * cell, 3 * cell, 3), (0, 255, 0), dtype=np.uint8)
    for c in range(3):
        color = (80 + c * 40, 60, 180)
        for r in range(2):
            arr_rep[r * cell + 8 : r * cell + 40, c * cell + 12 + c * 2 : c * cell + 30 + c * 2] = color
    rep_qc = run_state_qc(
        _save_rgb_sheet(tmp_path / "row_rep.png", arr_rep),
        state_name="run",
        rows=2,
        cols=3,
        expected_frames=6,
        loop=True,
    )
    assert rep_qc["frame_index_base"] == 0
    assert rep_qc["metrics"]["row_repeats"]
    assert any(i["code"] == "ROW_REPEAT_DETECTED" for i in rep_qc["issues"])

    # 2. Loop seam jump defect (frame 0 on far left, frame 5 on far right)
    arr_seam = np.full((2 * cell, 3 * cell, 3), (0, 255, 0), dtype=np.uint8)
    for idx in range(6):
        r, c = idx // 3, idx % 3
        if idx < 5:
            arr_seam[r * cell + 10 : r * cell + 42, c * cell + 6 : c * cell + 20] = (40, 80, 220)
        else:
            arr_seam[r * cell + 10 : r * cell + 42, c * cell + 28 : c * cell + 42] = (230, 50, 40)
    seam_qc = run_state_qc(
        _save_rgb_sheet(tmp_path / "seam.png", arr_seam),
        state_name="idle",
        rows=2,
        cols=3,
        expected_frames=6,
        loop=True,
        max_loop_seam_diff=25.0,
    )
    assert any(i["code"] == "LOOP_SEAM_JUMP" for i in seam_qc["issues"])

    # 3. Facing inconsistency heuristic (frame 2 flips horizontal mass skew strongly)
    arr_face = np.full((1 * cell, 4 * cell, 3), (0, 255, 0), dtype=np.uint8)
    for c in range(4):
        ox = c * cell
        if c == 2:
            # Left-weighted L-shape
            arr_face[10:42, ox + 6 : ox + 16] = (200, 120, 40)
            arr_face[34:42, ox + 16 : ox + 40] = (200, 120, 40)
        else:
            # Right-weighted mirrored L-shape
            arr_face[10:42, ox + 32 : ox + 42] = (200, 120, 40)
            arr_face[34:42, ox + 8 : ox + 32] = (200, 120, 40)
    face_qc = run_state_qc(
        _save_rgb_sheet(tmp_path / "face.png", arr_face),
        state_name="attack",
        rows=1,
        cols=4,
        expected_frames=4,
        loop=False,
        expected_facing="right",
    )
    assert 2 in face_qc["metrics"]["facing_flagged_frames"]
    assert any(i["code"] == "FACING_INCONSISTENCY" for i in face_qc["issues"])

    # 4. Defeat final-hold no-collapse warning + height_check_exempt
    arr_def = np.full((1 * cell, 3 * cell, 3), (0, 255, 0), dtype=np.uint8)
    for c in range(3):
        arr_def[6:44, c * cell + 18 : c * cell + 30] = (150, 70, 200)
    def_qc = run_state_qc(
        _save_rgb_sheet(tmp_path / "defeat.png", arr_def),
        state_name="defeat",
        rows=1,
        cols=3,
        expected_frames=3,
        hold=True,
        ref_body_height=38.0,
    )
    assert def_qc["height_check_exempt"] is True
    assert not any(i["code"] == "BODY_SCALE_DRIFT" for i in def_qc["issues"])
    assert any(i["code"] == "DEFEAT_NO_COLLAPSE" for i in def_qc["issues"])

    # 5. floating_support hover anchor ignores foot baseline drift penalty
    arr_hov = np.full((1 * cell, 3 * cell, 3), (0, 255, 0), dtype=np.uint8)
    # Shift bottom foot slightly (within hover center tolerance)
    for c, dy in enumerate([0, 3, -3]):
        arr_hov[12 + dy : 34 + dy, c * cell + 16 : c * cell + 32] = (90, 140, 240)
    hov_qc = run_state_qc(
        _save_rgb_sheet(tmp_path / "hover.png", arr_hov),
        state_name="idle",
        rows=1,
        cols=3,
        expected_frames=3,
        role="floating_support",
        max_hover_drift_px=8,
    )
    assert hov_qc["anchor_mode"] == "hover_body"
    assert not any(i["code"] == "FOOT_BASELINE_DRIFT" for i in hov_qc["issues"])


def test_r4_migrate_gate_warden_plan_marks_generated_and_batch_skips(tmp_path: Path) -> None:
    """Regression test for CP-03 P2 bug: migrate -> plan must mark matching sheets GENERATED so batch skips them."""
    repo_root = find_repo_root()
    cfg = repo_root / "configs" / "gate_warden.json"
    if not cfg.is_file():
        pytest.skip("gate_warden.json missing")

    root = tmp_path / "projects"
    mig = migrate_legacy_config(cfg, root, character_id="gw_r4_check", copy_assets=True)
    copied_states = mig["copied_states"]
    assert copied_states

    plan = create_animation_plan(root, "gw_r4_check")
    for st in copied_states:
        assert plan["states"][st]["status"] == "GENERATED", f"Migrated state {st} should be GENERATED"

    batch_dir = tmp_path / "batch_gw"
    create_batch(root, batch_dir, ["gw_r4_check"], batch_id="gw_batch")
    ran = run_batch(root, batch_dir)
    for st in copied_states:
        assert ran["characters"]["gw_r4_check"]["states"][st]["status"] == "GENERATED"
    assert ran["summary"]["waiting_characters"] == 0

    # Bumping canonical_rev MUST mark those migrated states STALE!
    can2 = np.full((64, 64, 3), (0, 255, 0), dtype=np.uint8)
    can2[10:56, 20:44] = (230, 70, 70)
    register_canonical_candidate(root, "gw_r4_check", _save_rgb_sheet(tmp_path / "can2.png", can2))
    stale_plan = create_animation_plan(root, "gw_r4_check")
    for st in copied_states:
        assert stale_plan["states"][st]["status"] == "STALE"


def test_r5_layer_metadata_composite_sync_and_atlas_roundtrip(tmp_path: Path) -> None:
    # Composite sync check
    body = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
    vfx = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
    body.putpixel((8, 8), (100, 120, 220, 255))
    vfx.putpixel((8, 9), (255, 60, 255, 255))
    comp = Image.alpha_composite(body, vfx)
    assert verify_composite_sync(body, vfx, comp)["in_sync"] is True
    bad_comp = comp.copy()
    bad_comp.putpixel((8, 9), (0, 0, 0, 255))
    assert verify_composite_sync(body, vfx, bad_comp)["in_sync"] is False

    # Layer metadata flags honest ART_REAUTHOR_REQUIRED when baked VFX flagged
    meta = build_layer_metadata(
        {"id": "synth", "states": {"ultimate": {"frames": [{"page": 0, "rect": [0, 0, 16, 16]}]}}},
        vfx_flagged_states=["ultimate"],
    )
    assert meta["art_reauthor_required"] is True
    assert ART_REAUTHOR_REQUIRED in meta["flags"]
    assert ART_REAUTHOR_VFX_REQUIRED in meta["flags"]
    assert meta["states"]["ultimate"]["separation_status"] == "baked_not_separable"

    # Full factory build emits layers.json & passes atlas decoded-RGBA roundtrip
    root = tmp_path / "projects"
    init_project(root, "roundtrip_bot", cell=(48, 48), pivot=(24, 44), state_selection=["idle"])
    arr_c = np.full((48, 48, 3), (0, 255, 0), dtype=np.uint8)
    arr_c[8:44, 14:34] = (90, 140, 230)
    register_canonical_candidate(root, "roundtrip_bot", _save_rgb_sheet(tmp_path / "can.png", arr_c))
    build_identity_lock(root, "roundtrip_bot")
    create_animation_plan(root, "roundtrip_bot")
    job = dispatch_state_job(root, "roundtrip_bot", "idle")

    arr_s = np.full((96, 144, 3), (0, 255, 0), dtype=np.uint8)
    for idx in range(6):
        r, c = idx // 3, idx % 3
        arr_s[r * 48 + 8 : r * 48 + 44, c * 48 + 14 : c * 48 + 34] = (80 + idx * 15, 130, 220)
    import_job_result(root, "roundtrip_bot", job["job_id"], _save_rgb_sheet(tmp_path / "idle.png", arr_s))

    bld = build_project(root, "roundtrip_bot", export_previews_flag=False)
    assert bld["atlas_roundtrip"]["ok"] is True
    assert bld["atlas_roundtrip"]["frames_verified"] == 6
    bundle_dir = root / "roundtrip_bot" / bld["bundle_dir"]
    assert (bundle_dir / "layers.json").is_file()

    # Roundtrip detects out-of-bounds rect if tampered
    mpath = bundle_dir / "manifest.json"
    mdata = json.loads(mpath.read_text(encoding="utf-8"))
    mdata["states"]["idle"]["frames"][0] = [9999, 9999, 48, 48, 0]
    mpath.write_text(json.dumps(mdata), encoding="utf-8")
    rt_bad = verify_atlas_roundtrip(bundle_dir)
    assert rt_bad["ok"] is False
    assert rt_bad["errors_count"] == 1
