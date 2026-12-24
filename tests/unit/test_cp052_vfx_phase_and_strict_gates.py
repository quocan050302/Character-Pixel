"""CP-05.2 T01-T22 regression & negative test suite: VFX/Phase RGBA normalization, compositor, strict gates, runtime-only verifier & safe managed export."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image

from character_pixel import CANONICAL_STATE_ORDER
from character_pixel.config import atomic_write_json, find_repo_root, sha256_file
from character_pixel.factory import (
    FactoryError,
    MANAGED_EXPORT_MARKER_FILE,
    MAX_OPAQUE_KEY_RATIO,
    PHASE_REQUIRED_COMBAT_CLIPS,
    PROCESSING_VERSION,
    add_phase,
    add_vfx_component,
    assess_body_build_real_art,
    assess_component_real_art,
    build_identity_lock,
    build_project,
    compose_body_and_vfx,
    compute_opaque_key_ratio,
    create_animation_plan,
    dispatch_state_job,
    export_minimal_runtime_package,
    export_unified_package,
    import_job_result,
    init_project,
    load_component_registry,
    load_phase_manifest,
    load_skill_set,
    normalize_component_sheet,
    normalize_phase_sheet,
    normalize_sheet_to_rgba_atlas,
    propose_skill_set,
    register_canonical_candidate,
    resolve_phase_art_status,
    sample_body_vfx_composite,
    save_component_registry,
    save_phase_manifest,
    update_skill,
    validate_safe_output_dir,
    validate_vfx_components,
    verify_managed_export_marker,
    verify_runtime_only_playback,
    write_managed_export_marker,
)
from character_pixel.factory.vfx_components import (
    BODY_VFX_ENGINE_VALIDATED_KEY,
    BODY_VFX_REAL_ART_VALIDATED_KEY,
)


def _run_cli(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    repo_root = find_repo_root()
    env = dict(os.environ)
    env["PYTHONPATH"] = str(repo_root / "src")
    return subprocess.run(
        [sys.executable, "-m", "character_pixel", *args],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _make_keyed_sheet(
    path: Path,
    rows: int = 2,
    cols: int = 3,
    cell: int = 48,
    *,
    bg: tuple[int, int, int] = (0, 255, 0),
    fg_base: tuple[int, int, int] = (230, 90, 60),
    fmt: str = "PNG",
    distinct: bool = True,
    with_particles: bool = False,
) -> Path:
    arr = np.full((rows * cell, cols * cell, 3), bg, dtype=np.uint8)
    for r in range(rows):
        for c in range(cols):
            idx = r * cols + c
            y0, x0 = r * cell, c * cell
            col = (
                min(255, fg_base[0] + (idx * 7 if distinct else 0) % 25),
                min(255, fg_base[1] + (idx * 21 if distinct else 0) % 120),
                min(255, fg_base[2] + (idx * 17 if distinct else 0) % 160),
            )
            arr[y0 + 10 : y0 + cell - 10, x0 + 10 : x0 + cell - 10] = col
            if with_particles:
                # Two disconnected sparks far from main core
                arr[y0 + 4 : y0 + 7, x0 + 4 : x0 + 7] = (255, 220, 80)
                arr[y0 + cell - 7 : y0 + cell - 4, x0 + cell - 7 : x0 + cell - 4] = (255, 160, 40)
    path.parent.mkdir(parents=True, exist_ok=True)
    save_kwargs = {"quality": 90} if fmt.upper() == "JPEG" else {}
    Image.fromarray(arr, mode="RGB").save(path, format=fmt, **save_kwargs)
    return path


def _make_glow_rgba_sheet(path: Path, rows: int = 1, cols: int = 4, cell: int = 48) -> Path:
    arr = np.zeros((rows * cell, cols * cell, 4), dtype=np.uint8)
    for r in range(rows):
        for c in range(cols):
            y0, x0 = r * cell, c * cell
            # Soft outer glow (semi-transparent alpha)
            arr[y0 + 6 : y0 + cell - 6, x0 + 6 : x0 + cell - 6] = (120, 190, 255, 100)
            # Bright opaque core
            arr[y0 + 14 : y0 + cell - 14, x0 + 14 : x0 + cell - 14] = (240, 250, 255, 255)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(arr, mode="RGBA").save(path, format="PNG")
    return path


def _make_full_boss_project(
    root: Path,
    tmp_path: Path,
    cid: str = "boss_cp052",
    *,
    states: list[str] | None = None,
    include_defeat_clip: bool = True,
    normalize_phase2: bool = True,
    normalize_vfx: bool = True,
    vfx_fmt: str = "JPEG",
) -> Path:
    sel_states = states if states is not None else list(CANONICAL_STATE_ORDER)
    init_project(
        root,
        cid,
        tier="boss",
        role="boss",
        cell=(48, 48),
        pivot=(24, 44),
        state_selection=sel_states,
    )
    can = _make_keyed_sheet(tmp_path / f"{cid}_can.png", rows=1, cols=1, cell=48, fg_base=(100, 120, 210))
    register_canonical_candidate(root, cid, can)
    build_identity_lock(root, cid)
    create_animation_plan(root, cid)

    grid_map = {
        "idle": (2, 3),
        "run": (2, 3),
        "attack": (2, 3),
        "cast": (2, 4),
        "ultimate": (2, 5),
        "hit": (1, 3),
        "defeat": (2, 3),
        "victory": (2, 3),
        "awaken": (3, 4),
    }
    for st in sel_states:
        gr, gc = grid_map.get(st, (2, 3))
        j = dispatch_state_job(root, cid, st)
        import_job_result(
            root,
            cid,
            j["job_id"],
            _make_keyed_sheet(tmp_path / f"{cid}_{st}.png", rows=gr, cols=gc, cell=48, fg_base=(90, 110, 200)),
        )
    build_project(root, cid, export_previews_flag=True)

    propose_skill_set(root, cid, tier="boss", role="boss", element="eclipse", weapon="halberd", count=2)
    fx_ext = "jpg" if vfx_fmt.upper() == "JPEG" else "png"
    fx_src = _make_keyed_sheet(
        tmp_path / f"{cid}_fx.{fx_ext}",
        rows=2,
        cols=3,
        cell=48,
        fg_base=(235, 95, 45),
        fmt=vfx_fmt,
        with_particles=True,
    )
    add_vfx_component(
        root,
        cid,
        {
            "effect_id": "eclipse_wave",
            "kind": "vfx",
            "display_name": "Eclipse Wave",
            "fps": 12,
            "frame_count": 6,
            "grid": [2, 3],
            "anchor_offset": [0, 0],
            "start_offset_ms": 0,
        },
        sheet_image=fx_src,
    )
    if normalize_vfx:
        res_vfx = normalize_component_sheet(root, cid, "eclipse_wave", grid=[2, 3])
        assert res_vfx["ok"] is True

    sset = load_skill_set(root, cid)
    for sid in sset["skills"]:
        update_skill(
            root,
            cid,
            sid,
            {
                "art_status": "VERIFIED",
                "vfx_layers": [{"effect_id": "eclipse_wave", "layer": "front", "offset": [0, 0], "start_ms": 0}],
            },
        )

    pdir = root / cid
    _make_keyed_sheet(pdir / "phases" / "phase_2" / "appearance.jpg", rows=1, cols=1, cell=48, fmt="JPEG", fg_base=(160, 70, 210))
    _make_keyed_sheet(pdir / "phases" / "phase_2" / "transition.jpg", rows=2, cols=3, cell=48, fmt="JPEG", fg_base=(200, 80, 180))
    clip_defs = [("idle", 2, 3), ("attack", 2, 3), ("cast", 2, 4), ("ultimate", 2, 5), ("hit", 1, 3)]
    if include_defeat_clip:
        clip_defs.append(("defeat", 2, 3))
    combat_clips: dict[str, dict[str, Any]] = {}
    for st, gr, gc in clip_defs:
        rel = f"phases/phase_2/p2_{st}.jpg"
        _make_keyed_sheet(pdir / rel, rows=gr, cols=gc, cell=48, fmt="JPEG", fg_base=(150, 60, 220))
        combat_clips[st] = {"sheet_path": rel, "grid": [gr, gc], "fps": 12, "loop": st == "idle", "hold": st == "defeat"}

    add_phase(
        root,
        cid,
        {
            "phase_id": "phase_1",
            "display_name": "Phase 1",
            "active_skill_ids": ["sovereign_cleave"],
            "common_skill_ids": ["void_lance"],
            "transition_vfx_ref": "eclipse_wave",
            "next_phase_id": "phase_2",
        },
    )
    add_phase(
        root,
        cid,
        {
            "phase_id": "phase_2",
            "display_name": "Phase 2 Awakening",
            "active_skill_ids": ["void_lance"],
            "common_skill_ids": ["sovereign_cleave"],
            "phase_appearance_ref": "phases/phase_2/appearance.jpg",
            "transition_animation_ref": "phases/phase_2/transition.jpg",
            "appearance_grid": [1, 1],
            "transition_grid": [2, 3],
            "combat_clips": combat_clips,
            "next_phase_id": None,
        },
    )
    if normalize_phase2:
        normalize_phase_sheet(root, cid, "phase_2", sheet_kind="all")
    return pdir


# --- T01: Role-aware normalization of #00FF00 RGB JPEG 2x3 sheet ---


def test_t01_normalize_rgb_jpeg_2x3_sheet_rgba_atlas_and_qa(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    _make_full_boss_project(root, tmp_path, cid="t01_hero", normalize_vfx=True, vfx_fmt="JPEG")
    pdir = root / "t01_hero"
    reg = load_component_registry(root, "t01_hero")
    comp = reg["components"]["eclipse_wave"]
    qa = json.loads((pdir / comp["normalized_qa_path"]).read_text(encoding="utf-8"))
    am = json.loads((pdir / comp["atlas_manifest_path"]).read_text(encoding="utf-8"))

    assert qa["qa_status"] == "PASS"
    assert qa["processing_version"] == PROCESSING_VERSION
    assert qa["source_sha256"] == comp["sheet_sha256"]
    assert qa["atlas_roundtrip_ok"] is True
    assert qa["opaque_key_ratio"]["max"] <= MAX_OPAQUE_KEY_RATIO
    assert qa["grid"] == [2, 3]
    assert qa["frame_count"] == 6
    assert "alpha_coverage" in qa
    assert "foreground_ratio" in qa
    assert "edge_touch" in qa
    assert len(qa["decoded_rgba_hashes"]) == 6
    for p_entry in am["pages"]:
        assert p_entry["width"] <= 1024 and p_entry["height"] <= 1024
        assert p_entry["path"].endswith(".png")
        with Image.open(pdir / comp["normalized_frames_dir"] / "frame_00.png") as fr:
            assert fr.mode == "RGBA"
            assert fr.getpixel((0, 0))[3] == 0  # Corner background cleanly transparent!


# --- T02: Explicit multi-grid extraction (2x3, 1x4, 2x4, 2x5, 3x4) ---


@pytest.mark.parametrize("rows,cols", [(2, 3), (1, 4), (2, 4), (2, 5), (3, 4)])
def test_t02_explicit_grid_layouts_row_major(tmp_path: Path, rows: int, cols: int) -> None:
    src = _make_keyed_sheet(tmp_path / f"g_{rows}x{cols}.jpg", rows=rows, cols=cols, cell=40, fmt="JPEG")
    out = tmp_path / f"out_{rows}x{cols}"
    res = normalize_sheet_to_rgba_atlas(src, out, sheet_id=f"fx_{rows}x{cols}", grid=[rows, cols])
    assert res["ok"] is True
    assert res["atlas_manifest"]["grid"] == [rows, cols]
    assert res["atlas_manifest"]["frame_count"] == rows * cols
    assert res["qa"]["atlas_roundtrip_ok"] is True
    assert res["qa"]["opaque_key_ratio"]["max"] <= MAX_OPAQUE_KEY_RATIO
    # Verify frames are distinct (row-major order not collapsed horizontally)
    hashes = list(res["qa"]["decoded_rgba_hashes"].values())
    assert len(set(hashes)) == rows * cols


# --- T03: Reject ambiguous 2D grid without explicit grid/boxes ---


def test_t03_reject_ambiguous_2d_grid_without_explicit_layout(tmp_path: Path) -> None:
    src = _make_keyed_sheet(tmp_path / "ambig_2x3.jpg", rows=2, cols=3, cell=48, fmt="JPEG")
    with pytest.raises(FactoryError) as exc_info:
        normalize_sheet_to_rgba_atlas(src, tmp_path / "out_ambig", sheet_id="ambig", frame_count=6, grid=None, boxes=None)
    assert exc_info.value.code == "AMBIGUOUS_GRID_LAYOUT"


# --- T04: Explicit boxes extraction ---


def test_t04_explicit_boxes_extraction(tmp_path: Path) -> None:
    src = _make_keyed_sheet(tmp_path / "boxes.png", rows=2, cols=2, cell=40, fmt="PNG")
    boxes = [[0, 0, 40, 40], [40, 40, 80, 80]]
    res = normalize_sheet_to_rgba_atlas(src, tmp_path / "out_boxes", sheet_id="bx", boxes=boxes)
    assert res["ok"] is True
    assert res["atlas_manifest"]["layout_mode"] == "boxes"
    assert res["atlas_manifest"]["frame_count"] == 2


# --- T05: Preserve genuine RGBA alpha and translucent glow ---


def test_t05_preserve_genuine_alpha_and_translucent_glow(tmp_path: Path) -> None:
    src = _make_glow_rgba_sheet(tmp_path / "glow.png", rows=1, cols=4, cell=48)
    res = normalize_sheet_to_rgba_atlas(src, tmp_path / "out_glow", sheet_id="glow", role_profile="effect", grid=[1, 4], preserve_glow=True)
    assert res["ok"] is True
    assert res["qa"]["had_true_alpha"] is True
    assert any(f["semi_alpha_pixels"] > 0 for f in res["qa"]["frames"])


# --- T06: Preserve disconnected particles/sparks/flames ---


def test_t06_preserve_disconnected_particles(tmp_path: Path) -> None:
    src = _make_keyed_sheet(tmp_path / "sparks.png", rows=1, cols=2, cell=48, with_particles=True)
    res = normalize_sheet_to_rgba_atlas(src, tmp_path / "out_sparks", sheet_id="sparks", role_profile="effect", grid=[1, 2])
    assert res["ok"] is True
    assert all(f["component_count"] >= 3 for f in res["qa"]["frames"])


# --- T07: Legitimate green foreground preserved with non-green key & key-conflict detection ---


def test_t07_green_foreground_and_key_conflict_detection(tmp_path: Path) -> None:
    # Green foreground on magenta background -> magenta keyed, green MUST survive!
    src_mag = _make_keyed_sheet(tmp_path / "green_fg.png", rows=1, cols=2, cell=48, bg=(255, 0, 255), fg_base=(20, 200, 40), distinct=False)
    res = normalize_sheet_to_rgba_atlas(src_mag, tmp_path / "out_mag", sheet_id="gfg", grid=[1, 2], key_color="#FF00FF")
    assert res["ok"] is True
    assert res["qa"]["key_conflict_detected"] is False
    assert res["qa"]["foreground_ratio"]["min"] > 0.25

    # Wrong key color declared (#00FF00 on magenta border) -> KEY_COLOR_CONFLICT!
    with pytest.raises(FactoryError) as exc_info:
        normalize_sheet_to_rgba_atlas(src_mag, tmp_path / "out_badkey", sheet_id="badkey", grid=[1, 2], key_color="#00FF00")
    assert exc_info.value.code == "KEY_COLOR_CONFLICT"


# --- T08: Reject all-key / blank frames unless explicitly allowed ---


def test_t08_reject_blank_or_all_key_frames(tmp_path: Path) -> None:
    arr = np.full((48, 96, 3), (0, 255, 0), dtype=np.uint8)
    arr[10:38, 10:38] = (240, 80, 50)  # Frame 0 non-empty; Frame 1 all-key!
    src = tmp_path / "half_blank.png"
    Image.fromarray(arr, mode="RGB").save(src, format="PNG")

    with pytest.raises(FactoryError) as exc_info:
        normalize_sheet_to_rgba_atlas(src, tmp_path / "out_blank_fail", sheet_id="bf", grid=[1, 2])
    assert exc_info.value.code == "EMPTY_FRAME_REJECTED"

    # Explicitly allowed intentional empty frame succeeds
    res_ok = normalize_sheet_to_rgba_atlas(
        src,
        tmp_path / "out_blank_ok",
        sheet_id="bf_ok",
        grid=[1, 2],
        intentional_empty_frames=[1],
    )
    assert res_ok["ok"] is True
    assert res_ok["qa"]["frames"][1]["is_empty"] is True
    assert res_ok["qa"]["frames"][1]["empty_allowed"] is True


# --- T09: Compositor loads normalized transparent RGBA PNG atlas (no green flood) ---


def test_t09_compositor_uses_normalized_rgba_atlas_clean(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    _make_full_boss_project(root, tmp_path, cid="t09_boss", normalize_vfx=True, vfx_fmt="JPEG")
    out_dir = tmp_path / "comp_out"
    res = compose_body_and_vfx(root, "t09_boss", body_state="attack", effect_id="eclipse_wave", timestamps_ms=[0, 100, 240], output_dir=out_dir)

    assert res["ok"] is True
    assert res["vfx_normalization_loaded"] is True
    assert res[BODY_VFX_ENGINE_VALIDATED_KEY] is True
    assert res[BODY_VFX_REAL_ART_VALIDATED_KEY] is True
    assert res["composite_qa"]["qa_status"] == "PASS"
    assert res["composite_qa"]["opaque_key_ratio_max"] <= MAX_OPAQUE_KEY_RATIO
    assert res["composite_qa"]["any_clipped_vfx"] is False
    for s in res["samples"]:
        assert (out_dir / s["output_file"]).is_file()
        assert s["opaque_key_ratio"] <= MAX_OPAQUE_KEY_RATIO


# --- T10: Compositor fails closed on missing or stale normalization ---


def test_t10_compositor_fails_closed_on_missing_or_stale_qa(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    pdir = _make_full_boss_project(root, tmp_path, cid="t10_boss", normalize_vfx=False, vfx_fmt="JPEG")

    with pytest.raises(FactoryError) as exc_miss:
        compose_body_and_vfx(root, "t10_boss", body_state="attack", effect_id="eclipse_wave", auto_normalize=False)
    assert exc_miss.value.code == "VFX_NOT_NORMALIZED"

    # Normalize, then tamper processing_version -> STALE_NORMALIZATION_QA
    normalize_component_sheet(root, "t10_boss", "eclipse_wave", grid=[2, 3])
    reg = load_component_registry(root, "t10_boss")
    qa_path = pdir / reg["components"]["eclipse_wave"]["normalized_qa_path"]
    qa = json.loads(qa_path.read_text(encoding="utf-8"))
    qa["processing_version"] = "old_v0"
    atomic_write_json(qa_path, qa)

    with pytest.raises(FactoryError) as exc_stale:
        compose_body_and_vfx(root, "t10_boss", body_state="attack", effect_id="eclipse_wave", auto_normalize=False)
    assert exc_stale.value.code == "STALE_NORMALIZATION_QA"


# --- T11: Defeat non-loop hold respected ---


def test_t11_compositor_respects_defeat_hold_never_loops(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    _make_full_boss_project(root, tmp_path, cid="t11_boss")
    res = compose_body_and_vfx(root, "t11_boss", body_state="defeat", effect_id="eclipse_wave", timestamps_ms=[0, 500, 5000])
    assert res["body_loop"] is False
    assert res["body_hold"] is True
    assert res["samples"][-1]["body_frame_index"] == 5  # Clamped on last frame of 6-frame defeat!


# --- T12: VFX start offset, behind/front layer order & safe canvas expansion ---


def test_t12_layer_order_offset_and_canvas_expansion(tmp_path: Path) -> None:
    body = [Image.new("RGBA", (48, 48), (0, 0, 0, 0))]
    b_arr = np.zeros((48, 48, 4), dtype=np.uint8)
    b_arr[12:36, 12:36] = (40, 80, 220, 255)
    body = [Image.fromarray(b_arr, mode="RGBA")]

    v_arr = np.zeros((48, 48, 4), dtype=np.uint8)
    v_arr[8:40, 8:40] = (240, 110, 40, 255)
    vfx = [Image.fromarray(v_arr, mode="RGBA")]

    # Before start offset: VFX inactive
    s_pre = sample_body_vfx_composite(body_frames=body, body_fps=10, vfx_frames=vfx, vfx_fps=10, time_ms=50, vfx_start_ms=200)
    assert s_pre["vfx_active"] is False

    # Layer order behind vs front must produce different pixels
    s_front = sample_body_vfx_composite(body_frames=body, body_fps=10, vfx_frames=vfx, vfx_fps=10, time_ms=250, vfx_start_ms=200, layer_order="front")
    s_behind = sample_body_vfx_composite(body_frames=body, body_fps=10, vfx_frames=vfx, vfx_fps=10, time_ms=250, vfx_start_ms=200, layer_order="behind")
    assert s_front["layer_order"] == "front"
    assert s_behind["layer_order"] == "behind"
    assert s_front["rgba_sha256"] != s_behind["rgba_sha256"]

    # Large offset expands canvas safely (zero clipped VFX pixels, body intact)
    s_exp = sample_body_vfx_composite(
        body_frames=body,
        body_fps=10,
        vfx_frames=vfx,
        vfx_fps=10,
        time_ms=0,
        vfx_offset=(60, 0),
        canvas_size=(48, 48),
        expand_canvas=True,
    )
    assert s_exp["canvas_expanded"] is True
    assert s_exp["canvas_size"][0] > 48
    assert s_exp["clipped_vfx_pixels"] == 0
    assert s_exp["body_visible_pixels"] == 24 * 24


# --- T13: Structured real-art checks (existence alone is FALSE) ---


def test_t13_structured_real_art_flags_reject_unnormalized_jpeg(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    pdir = _make_full_boss_project(root, tmp_path, cid="t13_boss", normalize_vfx=False, vfx_fmt="JPEG")
    reg = load_component_registry(root, "t13_boss")
    assess = assess_component_real_art(pdir, reg["components"]["eclipse_wave"])
    assert assess["file_present"] is True
    assert assess["normalized_valid"] is False
    assert assess["render_valid"] is False
    assert assess["all_valid"] is False

    val = validate_vfx_components(root, "t13_boss")
    assert val[BODY_VFX_REAL_ART_VALIDATED_KEY] is False


# --- T14: Phase 2 status progression (raw JPEG alone never passes production) ---


def test_t14_phase2_status_ladder_and_raw_jpeg_blocked(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    pdir = _make_full_boss_project(root, tmp_path, cid="t14_boss", normalize_phase2=False)
    pm = load_phase_manifest(root, "t14_boss")

    # Raw JPEG only -> APPEARANCE_PRESENT (never PHASE_RUNTIME_VERIFIED!)
    st_raw = resolve_phase_art_status(pdir, pm["phases"]["phase_2"])
    assert st_raw["art_status"] == "APPEARANCE_PRESENT"
    assert st_raw["phase_flags"]["PHASE_RUNTIME_VERIFIED"] is False
    assert len(st_raw["raw_jpeg_refs"]) >= 1

    # Strict production export blocks raw JPEG phase
    exp_raw = export_unified_package(root, "t14_boss", tmp_path / "t14_out_raw", mode="production")
    assert exp_raw["production_ok"] is False
    assert "RAW_JPEG_IN_RUNTIME" in exp_raw["blocker_codes"]

    # Normalize appearance + transition only -> TRANSITION_NORMALIZED
    normalize_phase_sheet(root, "t14_boss", "phase_2", sheet_kind="appearance")
    normalize_phase_sheet(root, "t14_boss", "phase_2", sheet_kind="transition")
    pm2 = load_phase_manifest(root, "t14_boss")
    st_tr = resolve_phase_art_status(pdir, pm2["phases"]["phase_2"])
    assert st_tr["art_status"] == "TRANSITION_NORMALIZED"
    assert st_tr["phase_flags"]["PHASE_CLIPS_COMPLETE"] is False

    # Normalize all combat clips -> PHASE_RUNTIME_VERIFIED!
    normalize_phase_sheet(root, "t14_boss", "phase_2", sheet_kind="all")
    pm3 = load_phase_manifest(root, "t14_boss")
    st_ok = resolve_phase_art_status(pdir, pm3["phases"]["phase_2"])
    assert st_ok["art_status"] == "PHASE_RUNTIME_VERIFIED"
    assert st_ok["phase_flags"]["PHASE_RUNTIME_VERIFIED"] is True


# --- T15: Phase 2 missing defeat combat clip -> PHASE_CLIPS_INCOMPLETE ---


def test_t15_phase2_missing_defeat_clip_blocked(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    _make_full_boss_project(root, tmp_path, cid="t15_boss", include_defeat_clip=False, normalize_phase2=True)
    res = export_unified_package(root, "t15_boss", tmp_path / "t15_out", mode="production")
    assert res["production_ok"] is False
    assert "PHASE_CLIPS_INCOMPLETE" in res["blocker_codes"]


# --- T16: Runtime production export guarantees ZERO raw JPEGs & rewritten internal refs ---


def test_t16_runtime_export_zero_raw_jpegs_and_internal_refs(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    _make_full_boss_project(root, tmp_path, cid="t16_boss", vfx_fmt="JPEG")
    rt_out = tmp_path / "t16_rt"
    res = export_minimal_runtime_package(root, "t16_boss", rt_out, mode="production")
    assert res["ok"] is True
    assert res["production_ok"] is True
    assert res["raw_jpeg_count"] == 0

    all_files = [p.relative_to(rt_out).as_posix() for p in rt_out.rglob("*") if p.is_file()]
    assert not any(f.lower().endswith((".jpg", ".jpeg", ".webp")) for f in all_files)

    reg = json.loads((rt_out / "effects" / "component_registry.json").read_text(encoding="utf-8"))
    comp = reg["components"]["eclipse_wave"]
    assert comp["sheet_path"] is None
    assert comp["atlas_path"].startswith("effects/eclipse_wave/")
    assert comp["atlas_path"].endswith(".png")

    pm = json.loads((rt_out / "phases" / "phase_manifest.json").read_text(encoding="utf-8"))
    p2 = pm["phases"]["phase_2"]
    assert p2["phase_appearance_ref"].endswith(".png")
    assert p2["transition_animation_ref"].endswith(".png")
    assert set(PHASE_REQUIRED_COMBAT_CLIPS).issubset(set(p2["combat_clips"].keys()))


# --- T17: Isolated runtime-only playback verifier (authoring dir deleted!) ---


def test_t17_verify_runtime_only_playback_isolated_zip_and_dir(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    _make_full_boss_project(root, tmp_path, cid="t17_boss", vfx_fmt="JPEG")
    rt_out = tmp_path / "t17_rt"
    assert export_minimal_runtime_package(root, "t17_boss", rt_out, mode="production")["ok"] is True

    rt_zip = tmp_path / "t17_boss_runtime.zip"
    with zipfile.ZipFile(rt_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(rt_out.rglob("*")):
            if p.is_file():
                zf.write(p, p.relative_to(rt_out).as_posix())

    # DELETE entire authoring project root before running runtime-only verifier!
    shutil.rmtree(root)

    res_dir = verify_runtime_only_playback(rt_out)
    assert res_dir["ok"] is True
    assert res_dir["production_ok"] is True
    assert res_dir["raw_jpeg_count"] == 0
    assert res_dir["opaque_key_ratio_max"] <= MAX_OPAQUE_KEY_RATIO
    assert res_dir["skills_checked"] == 2
    assert res_dir["effects_checked"] == 1
    assert res_dir["phases_checked"] == 2
    assert res_dir["composites_checked"] >= 2

    res_zip = verify_runtime_only_playback(rt_zip)
    assert res_zip["ok"] is True
    assert res_zip["production_ok"] is True


# --- T18: Runtime-only verifier catches raw JPEG, opaque key flood, authoring leak & tamper ---


def test_t18_verify_runtime_negative_cases(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    _make_full_boss_project(root, tmp_path, cid="t18_boss")
    rt_out = tmp_path / "t18_rt"
    export_minimal_runtime_package(root, "t18_boss", rt_out, mode="production")

    # Inject raw JPEG + leak authoring path in component_registry.json
    (rt_out / "effects" / "rogue.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 16)
    reg_path = rt_out / "effects" / "component_registry.json"
    reg = json.loads(reg_path.read_text(encoding="utf-8"))
    reg["components"]["eclipse_wave"]["sheet_path"] = "effects/eclipse_wave/rev_001/sheet.jpg"
    atomic_write_json(reg_path, reg)

    res = verify_runtime_only_playback(rt_out)
    assert res["ok"] is False
    assert "RAW_JPEG_IN_RUNTIME" in res["blocker_codes"]
    assert "AUTHORING_REF_IN_RUNTIME" in res["blocker_codes"]
    assert "CHECKSUM_MISMATCH" in res["blocker_codes"]

    # Also test OPAQUE_KEY_FLOOD detection on character atlas page
    rt_flood = tmp_path / "t18_flood"
    export_minimal_runtime_package(root, "t18_boss", rt_flood, mode="production")
    char_png = next((rt_flood / "character").glob("*.png"))
    flood_im = Image.new("RGBA", (64, 64), (0, 255, 0, 255))
    flood_im.save(char_png, format="PNG")
    res_f = verify_runtime_only_playback(rt_flood)
    assert res_f["ok"] is False
    assert "OPAQUE_KEY_FLOOD" in res_f["blocker_codes"]


# --- T19: Safe export descendant protection even with allow_overwrite=True ---


def test_t19_safe_export_protects_descendants(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    pdir = _make_full_boss_project(root, tmp_path, cid="t19_boss")
    extra_input = tmp_path / "shared_inputs"
    extra_input.mkdir()

    for bad_target in (root / "nested_export", pdir / "inputs" / "out", pdir / "builds" / "out", extra_input / "sub"):
        with pytest.raises(FactoryError) as exc_info:
            validate_safe_output_dir(
                bad_target,
                projects_root=root,
                character_id="t19_boss",
                allow_overwrite=True,
                protected_paths=[extra_input],
            )
        assert exc_info.value.code == "PROTECTED_DESCENDANT_DIR"


# --- T20: Safe export unmanaged dir refusal & managed marker matching ---


def test_t20_safe_export_unmanaged_dir_refusal_and_marker_match(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    _make_full_boss_project(root, tmp_path, cid="t20_boss")

    unmanaged = tmp_path / "unmanaged"
    unmanaged.mkdir()
    (unmanaged / "important.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(FactoryError) as exc_u:
        validate_safe_output_dir(unmanaged, projects_root=root, character_id="t20_boss", allow_overwrite=True)
    assert exc_u.value.code == "UNMANAGED_OUTPUT_DIR"

    # Marker belonging to DIFFERENT character -> still rejected!
    wrong_marker = tmp_path / "wrong_char_dir"
    wrong_marker.mkdir()
    (wrong_marker / "data.json").write_text("{}", encoding="utf-8")
    write_managed_export_marker(wrong_marker, "other_hero", "minimal_runtime")
    with pytest.raises(FactoryError) as exc_w:
        validate_safe_output_dir(wrong_marker, projects_root=root, character_id="t20_boss", allow_overwrite=True)
    assert exc_w.value.code == "UNMANAGED_OUTPUT_DIR"

    # Matching marker + allow_overwrite=True succeeds
    out = tmp_path / "managed_ok"
    r1 = export_minimal_runtime_package(root, "t20_boss", out, mode="production")
    assert r1["ok"] is True
    assert (out / MANAGED_EXPORT_MARKER_FILE).is_file()
    assert verify_managed_export_marker(out, "t20_boss")["ok"] is True
    r2 = export_minimal_runtime_package(root, "t20_boss", out, mode="production", allow_overwrite=True)
    assert r2["ok"] is True


# --- T21: 4-state synthetic fixture MUST NOT pass 9-state apl_legacy_9state production ---


def test_t21_four_state_fixture_rejected_by_9state_production(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    _make_full_boss_project(
        root,
        tmp_path,
        cid="t21_four",
        states=["idle", "attack", "cast", "ultimate"],
    )
    res = export_unified_package(root, "t21_four", tmp_path / "t21_out", mode="production")
    assert res["ok"] is False
    assert res["production_ok"] is False
    assert "PORTFOLIO_INCOMPLETE" in res["blocker_codes"]


# --- T22: CLI commands & blocker_codes parity with library API ---


def test_t22_cli_vfx_normalize_phase_normalize_verify_runtime(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    _make_full_boss_project(root, tmp_path, cid="t22_boss", normalize_vfx=False, normalize_phase2=False, vfx_fmt="JPEG")

    # 1. CLI factory vfx normalize
    r_vfx = _run_cli(
        ["factory", "vfx", "normalize", "t22_boss", "--projects-root", str(root), "--effect-id", "eclipse_wave", "--grid", "2x3", "--json"],
        cwd=tmp_path,
    )
    assert r_vfx.returncode == 0
    vfx_json = json.loads(r_vfx.stdout)
    assert vfx_json["ok"] is True
    assert vfx_json["qa"]["opaque_key_ratio"]["max"] <= MAX_OPAQUE_KEY_RATIO

    # 2. CLI factory phase normalize
    r_ph = _run_cli(
        ["factory", "phase", "normalize", "t22_boss", "--projects-root", str(root), "--phase-id", "phase_2", "--sheet-kind", "all", "--json"],
        cwd=tmp_path,
    )
    assert r_ph.returncode == 0
    ph_json = json.loads(r_ph.stdout)
    assert ph_json["ok"] is True
    assert ph_json["art_status"] == "PHASE_RUNTIME_VERIFIED"

    # 3. Export runtime & verify via CLI factory verify-runtime
    rt_out = tmp_path / "t22_rt"
    assert export_minimal_runtime_package(root, "t22_boss", rt_out, mode="production")["ok"] is True
    r_ver = _run_cli(["factory", "verify-runtime", str(rt_out), "--json"], cwd=tmp_path)
    assert r_ver.returncode == 0
    ver_json = json.loads(r_ver.stdout)
    assert ver_json["ok"] is True
    assert ver_json["production_ok"] is True
    assert ver_json["raw_jpeg_count"] == 0

    # 4. Inject raw JPEG -> CLI verify-runtime fails rc=1 with exact blocker parity
    (rt_out / "effects" / "bad.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 8)
    lib_res = verify_runtime_only_playback(rt_out)
    r_bad = _run_cli(["factory", "verify-runtime", str(rt_out), "--json"], cwd=tmp_path)
    assert r_bad.returncode == 1
    bad_json = json.loads(r_bad.stdout)
    assert bad_json["blocker_codes"] == lib_res["blocker_codes"]
    assert "RAW_JPEG_IN_RUNTIME" in bad_json["blocker_codes"]
