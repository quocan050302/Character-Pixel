"""CP-05.2.2 T12-T26 & T29 unit and negative test suite.

Covers exact rational timebase & source-frame coverage (B01), boss phase ownership with zero
silent fallback (B02), non-destructive canonical body scale/pivot/foot baseline (B03),
authoritative executable_timing vs design_intent_timing (B04), named VFX anchor resolution
with stable logical viewport compositing (B05), worker protocol/resume (R7), CLI overlays,
and updated JSON schema validation.
"""

from __future__ import annotations

from fractions import Fraction
import json
import math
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
    CP0522_BLOCKER_CODES,
    PLAYBACK_CONTRACT_SCHEMA_VERSION,
    TIMEBASE_UNIT,
    FactoryError,
    add_phase,
    add_skill,
    add_vfx_component,
    apply_body_transform_to_frame,
    build_exact_timeline_schedule,
    build_executable_timing,
    build_identity_lock,
    build_project,
    compute_body_transform,
    create_animation_plan,
    dispatch_state_job,
    evaluate_source_frame_coverage,
    export_minimal_runtime_package,
    export_unified_package,
    extract_design_intent_timing,
    import_job_result,
    init_project,
    load_skill_set,
    normalize_component_sheet,
    normalize_phase_sheet,
    normalize_skill_body_sheet,
    precompute_stable_logical_viewport,
    propose_skill_set,
    register_canonical_candidate,
    render_runtime_skill_previews,
    resolve_frame_index_exact,
    resolve_phase_ownership,
    resolve_vfx_anchor_point,
    update_phase,
    update_skill,
    validate_executable_timing,
    verify_event_marker_crossings_exact,
    verify_runtime_only_playback,
    worker_claim,
    worker_complete,
    worker_doctor,
    worker_fail,
    worker_reconcile,
)
from character_pixel.factory.runtime_export import _composite_multi_layer_frame
from character_pixel.factory.unified_export import _write_sha256sums
from character_pixel.providers import AntigravityImageProvider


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
    fg_base: tuple[int, int, int] = (90, 120, 210),
    fmt: str = "PNG",
    shape: str = "box",
) -> Path:
    arr = np.full((rows * cell, cols * cell, 3), bg, dtype=np.uint8)
    for r in range(rows):
        for c in range(cols):
            idx = r * cols + c
            y0, x0 = r * cell, c * cell
            col = (
                min(255, fg_base[0] + (idx * 9) % 40),
                min(255, fg_base[1] + (idx * 23) % 100),
                min(255, fg_base[2] + (idx * 19) % 120),
            )
            if shape == "ring":
                arr[y0 + 6 : y0 + 12, x0 + 6 : x0 + cell - 6] = col
                arr[y0 + cell - 12 : y0 + cell - 6, x0 + 6 : x0 + cell - 6] = col
                arr[y0 + 6 : y0 + cell - 6, x0 + 6 : x0 + 12] = col
                arr[y0 + 6 : y0 + cell - 6, x0 + cell - 12 : x0 + cell - 6] = col
            elif shape == "slash":
                for d in range(8, cell - 8):
                    arr[y0 + d : y0 + min(cell - 4, d + 5), x0 + d : x0 + min(cell - 4, d + 5)] = col
            else:
                arr[y0 + 10 : y0 + cell - 10, x0 + 12 : x0 + cell - 12] = col
    path.parent.mkdir(parents=True, exist_ok=True)
    save_kwargs = {"quality": 90} if fmt.upper() == "JPEG" else {}
    Image.fromarray(arr, mode="RGB").save(path, format=fmt, **save_kwargs)
    return path


def _make_sprite_frame(
    size: tuple[int, int],
    bbox: tuple[int, int, int, int],
    color: tuple[int, int, int, int] = (200, 80, 60, 255),
) -> Image.Image:
    w, h = size
    x0, y0, x1, y1 = bbox
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    arr[y0:y1, x0:x1] = color
    return Image.fromarray(arr, mode="RGBA")


def _zip_dir(src_dir: Path, zip_path: Path) -> Path:
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(src_dir.rglob("*")):
            if p.is_file():
                zf.write(p, p.relative_to(src_dir).as_posix())
    return zip_path


def _make_9state_project(
    root: Path,
    tmp_path: Path,
    cid: str,
    *,
    tier: str = "standard",
    role: str = "melee",
    cell: tuple[int, int] = (48, 48),
    pivot: tuple[int, int] = (24, 44),
    fg_base: tuple[int, int, int] = (90, 120, 210),
) -> Path:
    init_project(
        root,
        cid,
        tier=tier,
        role=role,
        cell=cell,
        pivot=pivot,
        state_selection=list(CANONICAL_STATE_ORDER),
    )
    can = _make_keyed_sheet(tmp_path / f"{cid}_can.png", rows=1, cols=1, cell=cell[0], fg_base=fg_base)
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
    for st in CANONICAL_STATE_ORDER:
        gr, gc = grid_map[st]
        j = dispatch_state_job(root, cid, st)
        import_job_result(
            root,
            cid,
            j["job_id"],
            _make_keyed_sheet(tmp_path / f"{cid}_{st}.png", rows=gr, cols=gc, cell=cell[0], fg_base=fg_base),
        )
    build_project(root, cid, export_previews_flag=True)
    return root / cid


def _add_and_normalize_vfx(
    root: Path,
    tmp_path: Path,
    cid: str,
    effect_id: str,
    *,
    rows: int = 2,
    cols: int = 3,
    fps: float = 12.0,
    fg_base: tuple[int, int, int] = (230, 90, 50),
    shape: str = "ring",
    layer: str = "front",
) -> None:
    fx_src = _make_keyed_sheet(
        tmp_path / f"{cid}_{effect_id}.jpg",
        rows=rows,
        cols=cols,
        cell=48,
        fg_base=fg_base,
        fmt="JPEG",
        shape=shape,
    )
    add_vfx_component(
        root,
        cid,
        {
            "effect_id": effect_id,
            "kind": "vfx",
            "display_name": effect_id.replace("_", " ").title(),
            "layer": layer,
            "fps": fps,
            "frame_count": rows * cols,
            "grid": [rows, cols],
            "anchor_offset": [0, 0],
            "start_offset_ms": 0,
        },
        sheet_image=fx_src,
    )
    res = normalize_component_sheet(root, cid, effect_id, grid=[rows, cols])
    assert res["ok"] is True


def _add_phase_with_own_clips(
    root: Path,
    pdir: Path,
    cid: str,
    phase_id: str,
    *,
    order: int,
    active_skill_ids: list[str],
    common_skill_ids: list[str],
    next_phase_id: str | None = None,
    include_transition: bool = True,
    transition_vfx_ref: str | None = None,
    fg_base: tuple[int, int, int] = (160, 70, 210),
    intentional_scale_factor: float | None = None,
) -> None:
    app_rel = f"phases/{phase_id}/appearance.jpg"
    _make_keyed_sheet(pdir / app_rel, rows=1, cols=1, cell=48, fmt="JPEG", fg_base=fg_base)
    tr_rel: str | None = None
    if include_transition:
        tr_rel = f"phases/{phase_id}/transition.jpg"
        _make_keyed_sheet(pdir / tr_rel, rows=2, cols=3, cell=48, fmt="JPEG", fg_base=(fg_base[0], 110, 180))
    combat_clips: dict[str, dict[str, Any]] = {}
    for st, gr, gc in (("idle", 2, 3), ("attack", 2, 3), ("cast", 2, 4), ("ultimate", 2, 5), ("hit", 1, 3), ("defeat", 2, 3)):
        rel = f"phases/{phase_id}/{st}.jpg"
        _make_keyed_sheet(pdir / rel, rows=gr, cols=gc, cell=48, fmt="JPEG", fg_base=fg_base, shape="slash" if st == "attack" else "box")
        combat_clips[st] = {"sheet_path": rel, "grid": [gr, gc], "fps": 12, "loop": st == "idle", "hold": st == "defeat"}
    spec: dict[str, Any] = {
        "phase_id": phase_id,
        "order": order,
        "display_name": phase_id.replace("_", " ").title(),
        "active_skill_ids": active_skill_ids,
        "common_skill_ids": common_skill_ids,
        "phase_appearance_ref": app_rel,
        "appearance_grid": [1, 1],
        "combat_clips": combat_clips,
        "transition_vfx_ref": transition_vfx_ref,
        "next_phase_id": next_phase_id,
    }
    if tr_rel is not None:
        spec["transition_animation_ref"] = tr_rel
        spec["transition_grid"] = [2, 3]
    if intentional_scale_factor is not None:
        spec["intentional_scale_factor"] = intentional_scale_factor
    add_phase(root, cid, spec)
    normalize_phase_sheet(root, cid, phase_id, sheet_kind="all")


# ---------------------------------------------------------------------------
# B01: Exact Rational Timebase & Source-Frame Coverage (T12 - T17)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("fps,frame_count", [(8, 6), (10, 6), (12, 6), (12, 10), (Fraction(25, 3), 10), (7.5, 8)])
def test_t12_exact_rational_timebase_oracle_and_index7(fps: Any, frame_count: int) -> None:
    sched = build_exact_timeline_schedule(
        body_frame_count=frame_count,
        body_fps=fps,
        body_loop=False,
        body_hold=True,
        vfx_layers=[],
        event_markers=[],
    )
    visited = [
        resolve_frame_index_exact(t, fps, frame_count, loop=False, hold=True)
        for t in sched["timestamps_q"]
    ]
    cov = evaluate_source_frame_coverage(
        body_frame_count=frame_count,
        body_expected_indices=sched["body_expected_indices"],
        body_visited_sequence=[i for i in visited if i is not None],
        vfx_instances=[],
    )
    assert cov["ok"] is True
    assert cov["body"]["missing"] == []
    assert cov["body"]["unexpected"] == []
    assert cov["body"]["visited"] == list(range(frame_count))

    # Specifically confirm exact 12fps index 7 boundary (7000/12 ms -> frame 7, NEVER 6!)
    if fps == 12 and frame_count == 10:
        assert resolve_frame_index_exact(Fraction(7000, 12), 12, 10, loop=False, hold=True) == 7
        assert resolve_frame_index_exact(Fraction(1000, 12), 12, 6, loop=False, hold=True) == 1
        assert resolve_frame_index_exact(Fraction(4000, 12), 12, 6, loop=False, hold=True) == 4


def test_t13_fake_sample_count_duplicate_omission_rejected() -> None:
    # 6 samples for 6-frame clip, but duplicates drop indices [1, 4] -> MUST fail closed!
    cov = evaluate_source_frame_coverage(
        body_frame_count=6,
        body_expected_indices=[0, 1, 2, 3, 4, 5],
        body_visited_sequence=[0, 0, 2, 3, 3, 5],
        vfx_instances=[],
    )
    assert cov["ok"] is False
    assert "BODY_FRAME_COVERAGE_INCOMPLETE" in cov["blocker_codes"]
    assert cov["body"]["missing"] == [1, 4]
    assert cov["body"]["sample_visits_total"] == 6
    assert cov["body"]["visited_count"] == 4

    # Unexpected out-of-range source frame index also fails closed
    cov_unexp = evaluate_source_frame_coverage(
        body_frame_count=4,
        body_expected_indices=[0, 1, 2, 3],
        body_visited_sequence=[0, 1, 2, 3, 9],
        vfx_instances=[],
    )
    assert cov_unexp["ok"] is False
    assert cov_unexp["body"]["unexpected"] == [9]
    assert "BODY_FRAME_COVERAGE_INCOMPLETE" in cov_unexp["blocker_codes"]


def test_t14_multi_instance_vfx_tracked_independently(tmp_path: Path) -> None:
    # Two layer uses of the SAME effect_id MUST get separate instance entries and NEVER collapse!
    root = tmp_path / "projects"
    _make_9state_project(root, tmp_path, "t14_multi")
    _add_and_normalize_vfx(root, tmp_path, "t14_multi", "spark_fx", rows=2, cols=3, fps=12)
    add_skill(
        root,
        "t14_multi",
        {
            "skill_id": "twin_spark",
            "category": "magic",
            "clip_refs": {"body_state": "ultimate"},  # 10f @ 12fps -> visits index 7 too!
            "vfx_layers": [
                {"effect_id": "spark_fx", "layer_order": "behind", "start_offset_ms": 0, "offset": [-10, 0], "anchor": "body_center"},
                {"effect_id": "spark_fx", "layer_order": "front", "start_offset_ms": 120, "offset": [10, 0], "anchor": "ground"},
            ],
            "art_status": "VERIFIED",
        },
    )
    rt_out = tmp_path / "t14_rt"
    assert export_minimal_runtime_package(root, "t14_multi", rt_out, mode="production")["ok"] is True
    ver = verify_runtime_only_playback(rt_out)
    assert ver["ok"] is True
    assert ver["source_frame_coverage"]["ok"] is True
    assert ver["source_frame_coverage"]["vfx_instances_total"] == 2
    assert ver["source_frame_coverage"]["vfx_instances_full"] == 2
    sr = ver["per_skill_results"][0]
    assert sr["source_frame_coverage"]["body"]["visited"] == list(range(10))
    v_insts = sr["source_frame_coverage"]["vfx_instances"]
    assert len(v_insts) == 2
    assert v_insts[0]["instance_id"] != v_insts[1]["instance_id"]
    assert v_insts[0]["visited"] == list(range(6))
    assert v_insts[1]["visited"] == list(range(6))

    # Negative check: instance 0 passes while instance 1 omits frame 5 -> VFX_FRAME_COVERAGE_INCOMPLETE
    cov_bad = evaluate_source_frame_coverage(
        body_frame_count=6,
        body_expected_indices=list(range(6)),
        body_visited_sequence=list(range(6)),
        vfx_instances=[
            {"instance_index": 0, "instance_id": "vfx_inst_00:spark_fx", "effect_id": "spark_fx", "expected_indices": list(range(6)), "visited_sequence": list(range(6))},
            {"instance_index": 1, "instance_id": "vfx_inst_01:spark_fx", "effect_id": "spark_fx", "expected_indices": list(range(6)), "visited_sequence": [0, 1, 2, 3, 4]},
        ],
    )
    assert cov_bad["ok"] is False
    assert "VFX_FRAME_COVERAGE_INCOMPLETE" in cov_bad["blocker_codes"]
    assert cov_bad["vfx_instances"][0]["ok"] is True
    assert cov_bad["vfx_instances"][1]["missing"] == [5]


@pytest.mark.parametrize(
    "bad_kwargs",
    [
        {"body_frame_count": 6, "body_fps": 0, "body_loop": False, "body_hold": True, "vfx_layers": []},
        {"body_frame_count": 6, "body_fps": -12, "body_loop": False, "body_hold": True, "vfx_layers": []},
        {"body_frame_count": 6, "body_fps": float("nan"), "body_loop": False, "body_hold": True, "vfx_layers": []},
        {"body_frame_count": 6, "body_fps": float("inf"), "body_loop": False, "body_hold": True, "vfx_layers": []},
        {"body_frame_count": 6, "body_fps": 12, "body_loop": False, "body_hold": True, "vfx_layers": [{"effect_id": "e", "frame_count": 4, "fps": 12, "start_offset_ms": -5}]},
        {"body_frame_count": 6, "body_fps": 12, "body_loop": True, "body_hold": False, "vfx_layers": [], "horizon_ms": 5000, "max_samples": 10},
    ],
)
def test_t15_invalid_playback_timing_rejected(bad_kwargs: dict[str, Any]) -> None:
    with pytest.raises(FactoryError) as exc_info:
        build_exact_timeline_schedule(**bad_kwargs)
    assert exc_info.value.code == "INVALID_PLAYBACK_TIMING"


def test_t16_event_marker_crossings_speeds_irregular_long_dt_and_replay_reset() -> None:
    markers = [
        {"name": "telegraph", "frame": 0, "time_ms": 0.0},
        {"name": "hit_1", "frame": 4, "time_ms_rational": "4000/12"},
        {"name": "hit_2", "frame": 7, "time_ms_rational": "7000/12"},
    ]
    res = verify_event_marker_crossings_exact(
        markers,
        duration_ms=Fraction(10000, 12),
        fps=12,
        frame_count=10,
    )
    assert res["ok"] is True
    assert set(res["speeds"].keys()) == {"0.5x", "1x", "2x"}
    for sc in ("0.5x", "1x", "2x"):
        assert res["speeds"][sc]["ok"] is True
        assert res["speeds"][sc]["pass1_count"] == 3
        assert res["speeds"][sc]["pass2_count"] == 3
    for sc in ("irregular_dt", "long_dt_spike"):
        assert res["dt_stress"][sc]["ok"] is True
        assert res["dt_stress"][sc]["pass1_count"] == 3
        assert res["dt_stress"][sc]["pass2_count"] == 3
    for m in res["markers"]:
        assert m["category"] == "visual_only"
        assert m["authoritative_damage"] is False


def test_t17_logical_samples_vs_encoded_gif_frames_and_overlays(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    _make_9state_project(root, tmp_path, "t17_hero")
    _add_and_normalize_vfx(root, tmp_path, "t17_hero", "flare_fx", rows=2, cols=3, fps=12)
    add_skill(
        root,
        "t17_hero",
        {
            "skill_id": "flare_burst",
            "category": "area_burst",
            "clip_refs": {"body_state": "ultimate"},  # 10f @ 12fps
            "vfx_layers": [{"effect_id": "flare_fx", "layer_order": "front", "start_offset_ms": 0, "anchor": "body_center"}],
            "art_status": "VERIFIED",
        },
    )
    rt_out = tmp_path / "t17_rt"
    assert export_minimal_runtime_package(root, "t17_hero", rt_out, mode="production")["ok"] is True
    rt_zip = _zip_dir(rt_out, tmp_path / "t17_hero_runtime.zip")
    shutil.rmtree(root)

    prev_dir = tmp_path / "t17_prev"
    prv = render_runtime_skill_previews(rt_zip, prev_dir, render_anchor_overlays=True)
    assert prv["ok"] is True
    assert prv["timebase_unit"] == TIMEBASE_UNIT
    assert prv["logical_samples_total"] > 0
    assert prv["encoded_gif_frames_total"] > 0
    assert "GIF previews" in prv["preview_timing_note"]
    assert len(prv["anchor_overlays"]) == 1
    assert len(prv["scale_comparison_strips"]) == 1
    assert (prev_dir / prv["anchor_overlays"][0]["path"]).is_file()
    assert (prev_dir / prv["scale_comparison_strips"][0]["path"]).is_file()
    for g in prv["gifs"]:
        assert "logical_sample_count" in g
        assert "encoded_gif_frame_count" in g
        assert g["frame_count"] == g["encoded_gif_frame_count"]
    # Confirm body visited index 7 (0..9 complete!)
    assert prv["per_skill_results"][0]["source_frame_coverage"]["body"]["visited"] == list(range(10))


# ---------------------------------------------------------------------------
# B02: Boss Phase Ownership, Zero Silent Fallback (T18 - T19)
# ---------------------------------------------------------------------------


def _build_two_phase_boss_runtime(tmp_path: Path, cid: str = "t18_boss") -> Path:
    root = tmp_path / "projects"
    pdir = _make_9state_project(root, tmp_path, cid, tier="boss", role="boss", cell=(64, 64), pivot=(32, 60))
    _add_and_normalize_vfx(root, tmp_path, cid, "eclipse_fx", rows=2, cols=3, fps=12)
    propose_skill_set(root, cid, tier="boss", role="boss", count=2)
    for sid in load_skill_set(root, cid)["skills"]:
        update_skill(
            root,
            cid,
            sid,
            {
                "phase_ids": ["phase_1", "phase_2"],
                "art_status": "VERIFIED",
                "vfx_layers": [{"effect_id": "eclipse_fx", "layer_order": "front", "start_offset_ms": 0, "anchor": "body_center"}],
            },
        )
    _add_phase_with_own_clips(
        root, pdir, cid, "phase_1", order=0,
        active_skill_ids=["sovereign_cleave"], common_skill_ids=["void_lance"],
        next_phase_id="phase_2", include_transition=False, transition_vfx_ref="eclipse_fx", fg_base=(80, 100, 200),
    )
    _add_phase_with_own_clips(
        root, pdir, cid, "phase_2", order=1,
        active_skill_ids=["void_lance"], common_skill_ids=["sovereign_cleave"],
        next_phase_id=None, include_transition=True, transition_vfx_ref="eclipse_fx", fg_base=(180, 50, 210),
        intentional_scale_factor=1.1,
    )
    rt_out = tmp_path / f"{cid}_rt"
    assert export_minimal_runtime_package(root, cid, rt_out, mode="production")["ok"] is True
    return rt_out


def test_t18_checksum_correct_phase2_defeat_to_phase1_rejected(tmp_path: Path) -> None:
    rt_orig = _build_two_phase_boss_runtime(tmp_path, "t18_boss")
    assert verify_runtime_only_playback(rt_orig)["ok"] is True

    # Mutate phase_2 defeat clip -> phases/phase_1/combat/defeat/atlas_manifest.json AND rewrite SHA256SUMS.txt!
    rt_mut = tmp_path / "t18_mut"
    shutil.copytree(rt_orig, rt_mut)
    pm_path = rt_mut / "phases" / "phase_manifest.json"
    pm = json.loads(pm_path.read_text(encoding="utf-8"))
    pm["phases"]["phase_2"]["combat_clips"]["defeat"]["atlas_manifest_path"] = "phases/phase_1/combat/defeat/atlas_manifest.json"
    atomic_write_json(pm_path, pm, sort_keys=True)
    _write_sha256sums(rt_mut)

    mut_zip = _zip_dir(rt_mut, tmp_path / "t18_mut_runtime.zip")
    ver = verify_runtime_only_playback(mut_zip)
    assert ver["checks"]["checksums_ok"] is True  # SHA-256 matches!
    assert ver["ok"] is False
    assert ver["production_ok"] is False
    assert ("PHASE_FALLBACK_TO_PHASE1" in ver["blocker_codes"]) or ("PHASE_OWNERSHIP_VIOLATION" in ver["blocker_codes"])


def test_t19_all_phase2_ownership_mutations_and_missing_order_rejected(tmp_path: Path) -> None:
    rt_orig = _build_two_phase_boss_runtime(tmp_path, "t19_boss")

    # 1. Every clip slot on phase_2 pointing at phase_1 MUST fail even with valid SHA256SUMS.txt
    clip_mutators = [
        ("appearance", lambda pm: pm["phases"]["phase_2"].__setitem__("normalized_appearance_path", "phases/phase_1/appearance/atlas_manifest.json")),
        ("transition", lambda pm: pm["phases"]["phase_2"].__setitem__("normalized_transition_path", "phases/phase_1/transition/atlas_manifest.json")),
        ("idle", lambda pm: pm["phases"]["phase_2"]["combat_clips"]["idle"].__setitem__("atlas_manifest_path", "phases/phase_1/combat/idle/atlas_manifest.json")),
        ("hit", lambda pm: pm["phases"]["phase_2"]["combat_clips"]["hit"].__setitem__("atlas_manifest_path", "phases/phase_1/combat/hit/atlas_manifest.json")),
        ("attack", lambda pm: pm["phases"]["phase_2"]["combat_clips"]["attack"].__setitem__("atlas_manifest_path", "phases/phase_1/combat/attack/atlas_manifest.json")),
        ("cast", lambda pm: pm["phases"]["phase_2"]["combat_clips"]["cast"].__setitem__("atlas_manifest_path", "phases/phase_1/combat/cast/atlas_manifest.json")),
        ("ultimate", lambda pm: pm["phases"]["phase_2"]["combat_clips"]["ultimate"].__setitem__("atlas_manifest_path", "phases/phase_1/combat/ultimate/atlas_manifest.json")),
        ("missing_order", lambda pm: pm["phases"]["phase_2"].pop("order", None)),
        ("dup_order_zero", lambda pm: pm["phases"]["phase_2"].__setitem__("order", 0)),
    ]
    for label, mutate in clip_mutators:
        rt_m = tmp_path / f"t19_{label}"
        shutil.copytree(rt_orig, rt_m)
        pm_path = rt_m / "phases" / "phase_manifest.json"
        pm = json.loads(pm_path.read_text(encoding="utf-8"))
        mutate(pm)
        atomic_write_json(pm_path, pm, sort_keys=True)
        _write_sha256sums(rt_m)
        ver = verify_runtime_only_playback(rt_m)
        assert ver["checks"]["checksums_ok"] is True, label
        assert ver["ok"] is False, label
        assert ver["production_ok"] is False, label
        assert any(
            c in ver["blocker_codes"]
            for c in ("PHASE_FALLBACK_TO_PHASE1", "PHASE_OWNERSHIP_VIOLATION")
        ), f"{label}: {ver['blocker_codes']}"

    # 2. Semantic owner_phase_id mismatch inside atlas_manifest.json under phases/phase_2/...
    rt_sem = tmp_path / "t19_semantic_owner"
    shutil.copytree(rt_orig, rt_sem)
    am_path = rt_sem / "phases" / "phase_2" / "combat" / "defeat" / "atlas_manifest.json"
    am = json.loads(am_path.read_text(encoding="utf-8"))
    am["owner_phase_id"] = "phase_1"
    atomic_write_json(am_path, am, sort_keys=True)
    _write_sha256sums(rt_sem)
    ver_sem = verify_runtime_only_playback(rt_sem)
    assert ver_sem["ok"] is False
    assert "PHASE_FALLBACK_TO_PHASE1" in ver_sem["blocker_codes"]

    # 3. Direct cross-phase leak (phase_3 -> phase_2) & alias collision
    own_cross = resolve_phase_ownership(
        {
            "phase_1": {"phase_id": "phase_1", "order": 0, "combat_clips": {}},
            "phase_3": {
                "phase_id": "phase_3",
                "order": 2,
                "combat_clips": {"defeat": {"atlas_manifest_path": "phases/phase_2/combat/defeat/atlas_manifest.json"}},
            },
        },
        target_phase_id="phase_3",
        skill_set={"skills": {"s1": {"aliases": ["s2"], "phase_ids": ["phase_3"]}, "s2": {"phase_ids": ["phase_3"]}}},
    )
    assert own_cross["ok"] is False
    assert any(i["code"] == "PHASE_OWNERSHIP_VIOLATION" for i in own_cross["issues"])


# ---------------------------------------------------------------------------
# B03: Canonical Body Scale, Pivot, Foot Baseline & Stable Viewport (T20 - T22)
# ---------------------------------------------------------------------------


def test_t20_shrine_scale_calibration_non_destructive_and_foot_drift() -> None:
    core_frame = _make_sprite_frame((160, 160), (48, 16, 112, 152), (90, 130, 220, 255))  # h=136, foot_y=152
    ws_frame = _make_sprite_frame((420, 433), (110, 73, 310, 398), (220, 90, 70, 255))    # h=325, foot_y=398
    orig_bytes = np.array(ws_frame).tobytes()

    bt = compute_body_transform(
        frames=[ws_frame],
        source_pivot=(210, 216),
        reference_frames=[core_frame],
        facing="right",
    )
    # Non-destructive: native frame untouched!
    assert np.array(ws_frame).tobytes() == orig_bytes
    assert bt["native_size"] == [420, 433]
    assert bt["calibration_status"] == "calibrated"
    assert bt["measured_landmark_height"] == 325.0
    assert bt["reference_landmark_height"] == 136.0
    scaled_h = 325.0 * bt["uniform_scale"]
    assert abs(scaled_h - 136.0) / 136.0 <= 0.05  # <= +/-5%!
    # Zero aspect stretching (uniform scale applied identically to W and H)
    assert abs((bt["logical_size"][0] / 420.0) - (bt["logical_size"][1] / 433.0)) <= 0.01

    # On shared logical viewport, planted foot lands within <= 1 logical px of reference foot baseline!
    core_bt = compute_body_transform(frames=[core_frame], source_pivot=(80, 152), reference_frames=[core_frame])
    vp_core = precompute_stable_logical_viewport(body_transform=core_bt, body_frames=[core_frame], resolved_vfx_layers=[])
    vp_ws = precompute_stable_logical_viewport(body_transform=bt, body_frames=[ws_frame], resolved_vfx_layers=[])
    core_scaled_foot = vp_core["body_tl_xy"][1] + core_bt["logical_pivot"][1]
    ws_scaled_foot = vp_ws["body_tl_xy"][1] + bt["logical_pivot"][1]
    assert abs(core_scaled_foot - vp_core["body_root_xy"][1]) <= 1
    assert abs(ws_scaled_foot - vp_ws["body_root_xy"][1]) <= 1


def test_t21_stable_viewport_root_never_jumps_and_facing_mirror() -> None:
    body_fr = _make_sprite_frame((64, 64), (20, 12, 44, 60))
    vfx_fr = _make_sprite_frame((80, 80), (0, 0, 80, 80), (255, 160, 40, 255))
    bt = compute_body_transform(frames=[body_fr], source_pivot=(32, 60), reference_frames=[body_fr], facing="right")
    vfx_layer = {
        "instance_index": 0,
        "instance_id": "vfx_inst_00:big_fx",
        "effect_id": "big_fx",
        "frames": [vfx_fr],
        "fps": 10,
        "loop": False,
        "hold": False,
        "start_offset_ms": 200,
        "offset": [90, 0],
        "anchor": "ground",
        "layer_order": "front",
    }
    vp = precompute_stable_logical_viewport(body_transform=bt, body_frames=[body_fr], resolved_vfx_layers=[vfx_layer], facing="right")
    r_before = _composite_multi_layer_frame(
        body_frames=[body_fr], body_fps=10, body_loop=False, body_hold=True,
        resolved_vfx_layers=[vfx_layer], time_ms=0, canvas_size=(64, 64),
        body_transform=bt, viewport=vp, facing="right",
    )
    r_during = _composite_multi_layer_frame(
        body_frames=[body_fr], body_fps=10, body_loop=False, body_hold=True,
        resolved_vfx_layers=[vfx_layer], time_ms=220, canvas_size=(64, 64),
        body_transform=bt, viewport=vp, facing="right",
    )
    r_after = _composite_multi_layer_frame(
        body_frames=[body_fr], body_fps=10, body_loop=False, body_hold=True,
        resolved_vfx_layers=[vfx_layer], time_ms=500, canvas_size=(64, 64),
        body_transform=bt, viewport=vp, facing="right",
    )
    assert r_before["body_root_xy"] == r_during["body_root_xy"] == r_after["body_root_xy"]
    assert r_before["canvas_size"] == r_during["canvas_size"] == r_after["canvas_size"]

    # Facing mirror flips sprite pixels cleanly
    asym = _make_sprite_frame((32, 32), (2, 4, 10, 28))
    asym_bt = compute_body_transform(frames=[asym], source_pivot=(16, 28), reference_frames=[asym], facing="right")
    flipped = apply_body_transform_to_frame(asym, asym_bt, render_facing="left")
    assert np.all(np.array(flipped)[:, 2, 3] == 0)
    assert np.any(np.array(flipped)[:, 25, 3] == 255)


def test_t22_defeat_invariance_and_boss_phase2_intentional_scale() -> None:
    core_idle = _make_sprite_frame((256, 256), (70, 10, 186, 244))   # h=234
    p2_idle = _make_sprite_frame((417, 418), (90, 60, 320, 382))     # h=322
    p2_defeat = _make_sprite_frame((420, 454), (40, 200, 380, 420))  # h=220 (lying down!)

    bt_p2_idle = compute_body_transform(
        frames=[p2_idle],
        reference_frames=[core_idle],
        intentional_scale_factor=1.1,
    )
    assert bt_p2_idle["intentional_scale_factor"] == 1.1
    assert bt_p2_idle["calibration_status"] == "calibrated"
    standing_scale = bt_p2_idle["uniform_scale"] / 1.1

    bt_def = compute_body_transform(
        frames=[p2_defeat],
        reference_frames=[core_idle],
        intentional_scale_factor=1.1,
        uniform_scale_override=standing_scale,
        is_defeat=True,
    )
    assert bt_def["calibration_status"] == "inherited_standing_scale"
    assert abs(bt_def["uniform_scale"] - bt_p2_idle["uniform_scale"]) <= 1e-5  # Never inflated!


# ---------------------------------------------------------------------------
# B04: Authoritative executable_timing vs design_intent_timing (T23 - T24)
# ---------------------------------------------------------------------------


def test_t23_executable_timing_vs_design_intent_timing(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    _make_9state_project(root, tmp_path, "t23_hero")
    _add_and_normalize_vfx(root, tmp_path, "t23_hero", "nova_fx", rows=2, cols=3, fps=12)
    add_skill(
        root,
        "t23_hero",
        {
            "skill_id": "nova_cast",
            "category": "magic",
            "timing": {"windup_ms": 150, "active_ms": 150, "recovery_ms": 200, "duration_ms": 500, "fps": 12, "frame_count": 6},
            "clip_refs": {"body_state": "ultimate"},  # Actual body clip is 10f @ 12fps = 2500/3 ms!
            "vfx_layers": [{"effect_id": "nova_fx", "layer_order": "front", "start_offset_ms": 80, "anchor": "body_center"}],
            "art_status": "VERIFIED",
        },
    )
    rt_out = tmp_path / "t23_rt"
    assert export_minimal_runtime_package(root, "t23_hero", rt_out, mode="production")["ok"] is True
    rm = json.loads((rt_out / "runtime_manifest.json").read_text(encoding="utf-8"))
    et = rm["executable_timings"]["nova_cast"]
    dit = rm["design_intent_timings"]["nova_cast"]
    assert et["authoritative"] is True
    assert et["body_frame_count"] == 10
    assert et["body_duration_ms_rational"] == "2500/3"
    assert et["timebase_unit"] == TIMEBASE_UNIT
    assert dit["authoritative"] is False
    assert dit["frame_count"] == 6
    assert dit["duration_ms"] == 500.0
    assert extract_design_intent_timing({"timing": {"frame_count": 6, "duration_ms": 500}})["authoritative"] is False


def test_t24_timing_contract_conflict_and_invalid_event_timestamp_rejected() -> None:
    good = build_executable_timing(
        body_clip_ref="character/manifest.json#ultimate",
        body_frame_count=10,
        body_fps=12,
        body_loop=True,
        body_hold_last_frame=False,
        layer_timings=[{"instance_index": 0, "instance_id": "vfx_inst_00:fx", "effect_id": "fx", "frame_count": 6, "fps": 12, "loop": False, "start_offset_ms": 0}],
        event_markers=[{"name": "hit", "frame": 7, "time_ms_rational": "7000/12"}],
    )
    assert validate_executable_timing(
        good,
        actual_body_clip_ref="character/manifest.json#ultimate",
        actual_body_frame_count=10,
        actual_body_fps=12,
        actual_body_loop=True,
        actual_body_hold=False,
        actual_layer_timings=[{"instance_index": 0, "instance_id": "vfx_inst_00:fx", "effect_id": "fx", "frame_count": 6, "fps": 12, "loop": False, "start_offset_ms": 0}],
    ) == []

    # Contradicting body_frame_count / duration / fps / loop / layer_timings -> TIMING_CONTRACT_CONFLICT
    bad_fc = {**good, "body_frame_count": 6}
    assert any(i["code"] == "TIMING_CONTRACT_CONFLICT" for i in validate_executable_timing(
        bad_fc, actual_body_clip_ref="character/manifest.json#ultimate", actual_body_frame_count=10,
        actual_body_fps=12, actual_body_loop=True, actual_body_hold=False,
        actual_layer_timings=[{"instance_index": 0, "instance_id": "vfx_inst_00:fx", "effect_id": "fx", "frame_count": 6, "fps": 12, "loop": False, "start_offset_ms": 0}],
    ))
    bad_dur = {**good, "composite_duration_ms_rational": "500/1", "composite_duration_ms": 500.0}
    assert any(i["code"] == "TIMING_CONTRACT_CONFLICT" for i in validate_executable_timing(
        bad_dur, actual_body_clip_ref="character/manifest.json#ultimate", actual_body_frame_count=10,
        actual_body_fps=12, actual_body_loop=True, actual_body_hold=False,
        actual_layer_timings=[{"instance_index": 0, "instance_id": "vfx_inst_00:fx", "effect_id": "fx", "frame_count": 6, "fps": 12, "loop": False, "start_offset_ms": 0}],
    ))

    # Out-of-range / negative / NaN event timestamps -> INVALID_EVENT_TIMESTAMP
    for bad_t in ({"name": "late", "frame": 0, "time_ms": 1200.0}, {"name": "neg", "frame": 0, "time_ms": -5.0}, {"name": "nan", "frame": 0, "time_ms": float("nan")}):
        with pytest.raises(FactoryError) as exc_ev:
            build_executable_timing(
                body_clip_ref="x", body_frame_count=10, body_fps=12, body_loop=True,
                body_hold_last_frame=False, layer_timings=[], event_markers=[bad_t],
            )
        assert exc_ev.value.code == "INVALID_EVENT_TIMESTAMP"


# ---------------------------------------------------------------------------
# B05: Named VFX Anchor Resolver & Negative Tests (T25 - T26)
# ---------------------------------------------------------------------------


def test_t25_anchor_separation_spaces_once_scale_mirror_and_zorder() -> None:
    body_fr = _make_sprite_frame((200, 200), (60, 40, 140, 190))  # h=150, cx=100, cy=115, foot=190
    bt = compute_body_transform(
        frames=[body_fr],
        source_pivot=(100, 190),
        reference_landmark_height=75.0,  # uniform_scale = 0.5!
        facing="right",
    )
    assert abs(bt["uniform_scale"] - 0.5) < 1e-6

    root_xy = (100, 150)
    a_ground = resolve_vfx_anchor_point(anchor_name="ground", body_transform=bt, body_root_xy=root_xy, vfx_native_size=(20, 20))
    a_center = resolve_vfx_anchor_point(anchor_name="body_center", body_transform=bt, body_root_xy=root_xy, vfx_native_size=(20, 20))
    a_hand_native = resolve_vfx_anchor_point(
        anchor_name="hand_weapon",
        body_transform=bt,
        body_root_xy=root_xy,
        skill_anchors={"coordinate_space": "native", "points": {"hand_weapon": [140, 100]}},
        vfx_native_size=(20, 20),
        vfx_scale=2.0,  # Independent of body scale 0.5!
    )
    a_hand_logical = resolve_vfx_anchor_point(
        anchor_name="hand_weapon",
        body_transform=bt,
        body_root_xy=root_xy,
        skill_anchors={"coordinate_space": "logical", "points": {"hand_weapon": [70, 50]}},
        vfx_native_size=(20, 20),
        vfx_scale=2.0,
    )
    # Strictly distinct ground vs body_center vs hand_weapon!
    assert a_ground["anchor_xy_logical"] != a_center["anchor_xy_logical"]
    assert a_center["anchor_xy_logical"] != a_hand_native["anchor_xy_logical"]
    assert a_ground["anchor_xy_logical"] != a_hand_native["anchor_xy_logical"]
    # Body scale applied ONCE: native [140,100] * 0.5 == logical [70,50]!
    assert a_hand_native["anchor_xy_logical"] == a_hand_logical["anchor_xy_logical"]
    assert a_hand_native["body_scale_applied_once"] is True
    # VFX scale is independent of body scale (20 * 2.0 = 40, NOT 20 * 0.5 * 2.0!)
    assert a_hand_native["vfx_logical_size"] == [40, 40]

    # Facing mirror flips local_offset but NOT world_offset
    a_r = resolve_vfx_anchor_point(
        anchor_name="ground", body_transform=bt, body_root_xy=root_xy,
        facing="right", vfx_local_offset=(10, 0), world_offset=(5, 0),
    )
    a_l = resolve_vfx_anchor_point(
        anchor_name="ground", body_transform=bt, body_root_xy=root_xy,
        facing="left", vfx_local_offset=(10, 0), world_offset=(5, 0),
    )
    assert a_r["anchor_xy_logical"][0] == root_xy[0] + 15
    assert a_l["anchor_xy_logical"][0] == root_xy[0] - 5

    # Normalized space works too
    a_norm = resolve_vfx_anchor_point(
        anchor_name="weapon_tip",
        body_transform=bt,
        body_root_xy=root_xy,
        skill_anchors={"coordinate_space": "normalized", "points": {"weapon_tip": [1.0, 0.5]}},
    )
    assert a_norm["coordinate_space"] == "normalized"

    # Deterministic z-order behind -> body -> front
    b_sq = _make_sprite_frame((40, 40), (10, 10, 30, 30), (0, 0, 255, 255))
    v_red = _make_sprite_frame((40, 40), (10, 10, 30, 30), (255, 0, 0, 255))
    v_grn = _make_sprite_frame((40, 40), (10, 10, 30, 30), (0, 200, 0, 255))
    c_bt = compute_body_transform(frames=[b_sq], source_pivot=(20, 30), reference_frames=[b_sq])
    res_z = _composite_multi_layer_frame(
        body_frames=[b_sq], body_fps=10, body_loop=False, body_hold=True,
        resolved_vfx_layers=[
            {"instance_index": 0, "instance_id": "v0", "effect_id": "r", "frames": [v_red], "fps": 10, "loop": False, "hold": False, "start_offset_ms": 0, "layer_order": "behind", "anchor": "body_center"},
            {"instance_index": 1, "instance_id": "v1", "effect_id": "g", "frames": [v_grn], "fps": 10, "loop": False, "hold": False, "start_offset_ms": 0, "layer_order": "front", "anchor": "body_center"},
        ],
        time_ms=0, canvas_size=(40, 40), body_transform=c_bt,
    )
    assert tuple(res_z["composite_image"].getpixel((20, 20))) == (0, 200, 0, 255)  # Front wins over body & behind!


def test_t26_anchor_and_transform_fail_closed_no_center_fallback() -> None:
    body_fr = _make_sprite_frame((64, 64), (16, 12, 48, 60))
    bt = compute_body_transform(frames=[body_fr], source_pivot=(32, 60), reference_frames=[body_fr])

    # Unknown anchor -> VFX_ANCHOR_UNRESOLVED
    with pytest.raises(FactoryError) as exc1:
        resolve_vfx_anchor_point(anchor_name="mystery_elbow", body_transform=bt, body_root_xy=(32, 60))
    assert exc1.value.code == "VFX_ANCHOR_UNRESOLVED"

    # hand_weapon / weapon_tip / projectile_origin without explicit coords -> VFX_ANCHOR_UNRESOLVED (NO center fallback!)
    for req_name in ("hand_weapon", "weapon_tip", "projectile_origin"):
        with pytest.raises(FactoryError) as exc_req:
            resolve_vfx_anchor_point(anchor_name=req_name, body_transform=bt, body_root_xy=(32, 60))
        assert exc_req.value.code == "VFX_ANCHOR_UNRESOLVED"

    # Explicit coords missing coordinate_space -> VFX_ANCHOR_UNRESOLVED
    with pytest.raises(FactoryError) as exc_sp:
        resolve_vfx_anchor_point(
            anchor_name="hand_weapon", body_transform=bt, body_root_xy=(32, 60),
            skill_anchors={"points": {"hand_weapon": [40, 30]}},
        )
    assert exc_sp.value.code == "VFX_ANCHOR_UNRESOLVED"

    # Bad vfx_scale / intentional_scale_factor / facing / transparent frames -> INVALID_TRANSFORM_CONTRACT
    for bad_s in (0.0, -1.0, float("nan"), float("inf")):
        with pytest.raises(FactoryError) as exc_vs:
            resolve_vfx_anchor_point(anchor_name="ground", body_transform=bt, body_root_xy=(32, 60), vfx_scale=bad_s)
        assert exc_vs.value.code == "INVALID_TRANSFORM_CONTRACT"
    with pytest.raises(FactoryError) as exc_fc:
        compute_body_transform(frames=[body_fr], facing="diagonal")
    assert exc_fc.value.code == "INVALID_TRANSFORM_CONTRACT"
    with pytest.raises(FactoryError) as exc_emp:
        compute_body_transform(frames=[Image.new("RGBA", (32, 32), (0, 0, 0, 0))])
    assert exc_emp.value.code == "INVALID_TRANSFORM_CONTRACT"


# ---------------------------------------------------------------------------
# T29: R7 Worker Protocol / Resume + CLI Overlay + Schema Validation
# ---------------------------------------------------------------------------


def test_t29_worker_protocol_cli_overlays_and_schemas(tmp_path: Path) -> None:
    # 1. Honest provider availability preserved
    assert AntigravityImageProvider().is_available() is False
    doc = worker_doctor()
    assert doc["ok"] is True
    assert doc["WORKER_PROTOCOL_VALIDATED"] is True
    assert doc["AI_EXECUTOR_CONNECTED"] is False
    assert doc["DIRECT_AI_EXECUTION_AVAILABLE"] is False

    # 2. Full worker claim -> transient fail -> reconcile -> claim -> complete roundtrip
    root = tmp_path / "projects"
    init_project(root, "t29_w", tier="standard", role="melee", cell=(48, 48), pivot=(24, 44), state_selection=list(CANONICAL_STATE_ORDER))
    register_canonical_candidate(root, "t29_w", _make_keyed_sheet(tmp_path / "c.png", rows=1, cols=1, cell=48))
    build_identity_lock(root, "t29_w")
    create_animation_plan(root, "t29_w")
    job = dispatch_state_job(root, "t29_w", "idle")
    c1 = worker_claim(root, worker_id="w1", job_id=job["job_id"], lease_seconds=60)
    assert c1["claimed"] is True
    worker_fail(root, job["job_id"], "temp outage", worker_id="w1", failure_kind="transient", lease_token=c1["lease_token"])
    # Dispatch retry job & complete cleanly with lease (resume path preserving failed job history)
    job_retry = dispatch_state_job(root, "t29_w", "idle")
    c2 = worker_claim(root, worker_id="w2", job_id=job_retry["job_id"], lease_seconds=60)
    assert c2["claimed"] is True
    idle_sheet = _make_keyed_sheet(tmp_path / "idle.png", rows=2, cols=3, cell=48)
    done = worker_complete(root, job_retry["job_id"], idle_sheet, worker_id="w2", lease_token=c2["lease_token"])
    assert done["worker_status"] in ("QC_PASSED", "QC_FAILED", "COMPLETED", "REVIEW_PENDING", "review_ready", "repair_needed")

    # 3. CLI --render-anchor-overlays & all 4 updated schemas validate cleanly
    rt_root = tmp_path / "rt_projects"
    pdir = _make_9state_project(rt_root, tmp_path, "t29_hero")
    _add_and_normalize_vfx(rt_root, tmp_path, "t29_hero", "slash_fx", rows=2, cols=3, fps=12)
    ws_jpg = pdir / "skills" / "hero_slash" / "rev_001" / "slash.jpg"
    _make_keyed_sheet(ws_jpg, rows=2, cols=3, cell=48, fmt="JPEG", shape="slash")
    add_skill(
        rt_root, "t29_hero",
        {
            "skill_id": "hero_slash",
            "category": "melee",
            "clip_refs": {"body_state": "attack"},
            "anchors": {"origin": "hand_weapon", "coordinate_space": "native", "points": {"hand_weapon": [36, 24]}, "offset": [0, 0]},
            "vfx_layers": [{"effect_id": "slash_fx", "layer_order": "front", "start_offset_ms": 0, "anchor": "hand_weapon"}],
            "art_status": "VERIFIED",
        },
    )
    normalize_skill_body_sheet(rt_root, "t29_hero", "hero_slash", source_path="skills/hero_slash/rev_001/slash.jpg", grid="2x3")
    _add_phase_with_own_clips(
        rt_root, pdir, "t29_hero", "phase_1", order=0,
        active_skill_ids=["hero_slash"], common_skill_ids=[], next_phase_id=None, include_transition=False, transition_vfx_ref="slash_fx",
    )

    uni_out = tmp_path / "t29_uni"
    assert export_unified_package(rt_root, "t29_hero", uni_out, mode="production")["ok"] is True
    rt_out = tmp_path / "t29_rt"
    assert export_minimal_runtime_package(rt_root, "t29_hero", rt_out, mode="production")["ok"] is True
    rt_zip = _zip_dir(rt_out, tmp_path / "t29_hero_runtime.zip")

    prev_out = tmp_path / "t29_prev"
    r_prv = _run_cli(
        ["factory", "render-runtime-previews", str(rt_zip), "-o", str(prev_out), "--render-anchor-overlays", "--json"],
        cwd=tmp_path,
    )
    assert r_prv.returncode == 0, r_prv.stderr
    pj = json.loads(r_prv.stdout)
    assert pj["ok"] is True
    assert len(pj["anchor_overlays"]) == 1
    assert len(pj["scale_comparison_strips"]) == 1
    assert pj["coverage"]["source_frame_coverage"]["ok"] is True

    # Schema checks (when jsonschema is available)
    try:
        import jsonschema  # type: ignore

        repo = find_repo_root()
        for rel_json, schema_name in (
            (rt_out / "runtime_manifest.json", "runtime_export.schema.json"),
            (rt_out / "skills" / "skill_set.json", "skill_set.schema.json"),
            (rt_out / "phases" / "phase_manifest.json", "boss_phase.schema.json"),
            (uni_out / "unified_manifest.json", "unified_export.schema.json"),
        ):
            schema = json.loads((repo / "schemas" / schema_name).read_text(encoding="utf-8"))
            jsonschema.validate(json.loads(rel_json.read_text(encoding="utf-8")), schema)
    except ImportError:
        pass

    assert "VFX_ANCHOR_UNRESOLVED" in CP0522_BLOCKER_CODES
    assert PLAYBACK_CONTRACT_SCHEMA_VERSION == "1.1.0"


# ---------------------------------------------------------------------------
# T30: Phase 2 Red-Team Defect Regressions (#299 / #300)
# ---------------------------------------------------------------------------


def test_t30_redteam_phase2_defect_regressions(tmp_path: Path) -> None:
    # Defect 1 & 2: swapped phase_order, duplicate non-zero order & combat_clip cross-state alias (defeat -> hit)
    rt_orig = _build_two_phase_boss_runtime(tmp_path, "t30_boss")

    # 1a. Swapped phase_order=["phase_2", "phase_1"] with valid SHA256SUMS.txt
    rt_swap = tmp_path / "t30_swap"
    shutil.copytree(rt_orig, rt_swap)
    pm_p = rt_swap / "phases" / "phase_manifest.json"
    pm = json.loads(pm_p.read_text(encoding="utf-8"))
    pm["phase_order"] = ["phase_2", "phase_1"]
    atomic_write_json(pm_p, pm, sort_keys=True)
    _write_sha256sums(rt_swap)
    v_swap = verify_runtime_only_playback(rt_swap)
    assert v_swap["checks"]["checksums_ok"] is True
    assert v_swap["ok"] is False
    assert v_swap["production_ok"] is False
    assert "PHASE_OWNERSHIP_VIOLATION" in v_swap["blocker_codes"]

    # 1b. Duplicate non-zero order (phase_2=1, phase_3=1)
    own_dup = resolve_phase_ownership(
        {
            "phase_1": {"phase_id": "phase_1", "order": 0, "combat_clips": {}},
            "phase_2": {"phase_id": "phase_2", "order": 1, "combat_clips": {}},
            "phase_3": {"phase_id": "phase_3", "order": 1, "combat_clips": {}},
        },
        target_phase_id="phase_2",
    )
    assert own_dup["ok"] is False
    assert any(i["code"] == "PHASE_OWNERSHIP_VIOLATION" for i in own_dup["issues"])

    # 2. Cross-state combat clip alias: phase_2.combat_clips.defeat -> phases/phase_2/combat/hit/atlas_manifest.json
    rt_alias = tmp_path / "t30_alias"
    shutil.copytree(rt_orig, rt_alias)
    pm_a_p = rt_alias / "phases" / "phase_manifest.json"
    pm_a = json.loads(pm_a_p.read_text(encoding="utf-8"))
    pm_a["phases"]["phase_2"]["combat_clips"]["defeat"]["atlas_manifest_path"] = "phases/phase_2/combat/hit/atlas_manifest.json"
    atomic_write_json(pm_a_p, pm_a, sort_keys=True)
    _write_sha256sums(rt_alias)
    v_alias = verify_runtime_only_playback(rt_alias)
    assert v_alias["checks"]["checksums_ok"] is True
    assert v_alias["ok"] is False
    assert "PHASE_OWNERSHIP_VIOLATION" in v_alias["blocker_codes"]

    # 3. Non-numeric intentional_scale_factor -> INVALID_TRANSFORM_CONTRACT (never uncaught ValueError!)
    rt_isf = tmp_path / "t30_isf"
    shutil.copytree(rt_orig, rt_isf)
    pm_i_p = rt_isf / "phases" / "phase_manifest.json"
    pm_i = json.loads(pm_i_p.read_text(encoding="utf-8"))
    pm_i["phases"]["phase_2"]["intentional_scale_factor"] = "not_a_number"
    atomic_write_json(pm_i_p, pm_i, sort_keys=True)
    _write_sha256sums(rt_isf)
    v_isf = verify_runtime_only_playback(rt_isf)
    assert v_isf["ok"] is False
    assert "INVALID_TRANSFORM_CONTRACT" in v_isf["blocker_codes"]

    # 4. validate_executable_timing catches layer start_offset_ms/duration_ms/end_ms/loop/hold AND declared events
    base_layers = [{"instance_index": 0, "instance_id": "vfx_inst_00:fx", "effect_id": "fx", "frame_count": 6, "fps": 12, "loop": False, "hold": False, "start_offset_ms": 0}]
    good_et = build_executable_timing(
        body_clip_ref="character/manifest.json#ultimate",
        body_frame_count=10,
        body_fps=12,
        body_loop=True,
        body_hold_last_frame=False,
        layer_timings=base_layers,
        event_markers=[{"name": "hit", "frame": 7, "time_ms_rational": "7000/12"}],
    )
    for bad_layer_patch in (
        {"start_offset_ms": 120.0, "start_offset_ms_rational": "120/1"},
        {"duration_ms": 250.0, "duration_ms_rational": "250/1"},
        {"end_ms": 999.0, "end_ms_rational": "999/1"},
        {"loop": True},
        {"hold": True},
    ):
        bad_et = {**good_et, "layer_timings": [{**good_et["layer_timings"][0], **bad_layer_patch}]}
        iss = validate_executable_timing(
            bad_et,
            actual_body_clip_ref="character/manifest.json#ultimate",
            actual_body_frame_count=10,
            actual_body_fps=12,
            actual_body_loop=True,
            actual_body_hold=False,
            actual_layer_timings=base_layers,
        )
        assert any(i["code"] == "TIMING_CONTRACT_CONFLICT" for i in iss), bad_layer_patch

    bad_ev_et = {**good_et, "events": [{"name": "oob", "frame": 99, "time_ms": 9999.0}]}
    ev_iss = validate_executable_timing(
        bad_ev_et,
        actual_body_clip_ref="character/manifest.json#ultimate",
        actual_body_frame_count=10,
        actual_body_fps=12,
        actual_body_loop=True,
        actual_body_hold=False,
        actual_layer_timings=base_layers,
    )
    assert any(i["code"] == "TIMING_CONTRACT_CONFLICT" for i in ev_iss)
    assert any(i["code"] == "INVALID_EVENT_TIMESTAMP" for i in ev_iss)

    # 5. ground anchor MUST equal body_root_xy[1] even when reference_foot_baseline_y != logical_pivot[1]
    body_fr = _make_sprite_frame((420, 433), (110, 73, 310, 398))
    bt_drift = compute_body_transform(
        frames=[body_fr],
        source_pivot=(210, 216),
        reference_landmark_height=136.0,
        reference_foot_baseline_y=151.0,
    )
    assert bt_drift["foot_baseline_y"] != bt_drift["logical_pivot"][1]
    g_anc = resolve_vfx_anchor_point(anchor_name="ground", body_transform=bt_drift, body_root_xy=(200, 300))
    assert g_anc["anchor_xy_logical"] == [200.0, 300.0]

    # 6. source_frame_coverage.ok MUST be False when skills_expected > 0 and body_variants_total == 0
    rt_unres = tmp_path / "t30_unres"
    shutil.copytree(rt_orig, rt_unres)
    ss_p = rt_unres / "skills" / "skill_set.json"
    ss = json.loads(ss_p.read_text(encoding="utf-8"))
    for srec in ss["skills"].values():
        for vl in srec.get("vfx_layers") or []:
            vl["anchor"] = "hand_weapon"  # Missing explicit coords -> skipped with VFX_ANCHOR_UNRESOLVED
    atomic_write_json(ss_p, ss, sort_keys=True)
    _write_sha256sums(rt_unres)
    v_unres = verify_runtime_only_playback(rt_unres)
    assert v_unres["ok"] is False
    assert "VFX_ANCHOR_UNRESOLVED" in v_unres["blocker_codes"]
    assert v_unres["source_frame_coverage"]["body_variants_total"] == 0
    assert v_unres["source_frame_coverage"]["ok"] is False

