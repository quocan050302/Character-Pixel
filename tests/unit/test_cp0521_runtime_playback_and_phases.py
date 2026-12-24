"""CP-05.2.1 T01-T10 regression & negative test suite: dedicated/per-phase clips, strict runtime verifier, zero Phase 1 fallback & preview renderer."""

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
from PIL import Image, ImageSequence

from character_pixel import CANONICAL_STATE_ORDER
from character_pixel.config import atomic_write_json, find_repo_root, sha256_file
from character_pixel.factory import (
    FactoryError,
    MAX_OPAQUE_KEY_RATIO,
    add_phase,
    add_skill,
    add_vfx_component,
    build_identity_lock,
    build_project,
    create_animation_plan,
    dispatch_state_job,
    export_minimal_runtime_package,
    export_unified_package,
    import_job_result,
    init_project,
    load_phase_manifest,
    load_skill_set,
    normalize_component_sheet,
    normalize_phase_sheet,
    normalize_skill_body_sheet,
    propose_skill_set,
    register_canonical_candidate,
    render_runtime_skill_previews,
    resolve_phase_art_status,
    save_skill_set,
    update_skill,
    validate_skill_set,
    verify_runtime_only_playback,
)
from character_pixel.factory.unified_export import _write_sha256sums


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
    fg_base: tuple[int, int, int] = (210, 90, 60),
    fmt: str = "PNG",
    distinct: bool = True,
    shape: str = "box",
) -> Path:
    arr = np.full((rows * cell, cols * cell, 3), bg, dtype=np.uint8)
    for r in range(rows):
        for c in range(cols):
            idx = r * cols + c
            y0, x0 = r * cell, c * cell
            col = (
                min(255, fg_base[0] + (idx * 9 if distinct else 0) % 40),
                min(255, fg_base[1] + (idx * 23 if distinct else 0) % 100),
                min(255, fg_base[2] + (idx * 19 if distinct else 0) % 120),
            )
            if shape == "slash":
                for d in range(8, cell - 8):
                    arr[y0 + d : y0 + min(cell - 4, d + 6), x0 + d : x0 + min(cell - 4, d + 6)] = col
            elif shape == "ring":
                arr[y0 + 6 : y0 + 12, x0 + 6 : x0 + cell - 6] = col
                arr[y0 + cell - 12 : y0 + cell - 6, x0 + 6 : x0 + cell - 6] = col
                arr[y0 + 6 : y0 + cell - 6, x0 + 6 : x0 + 12] = col
                arr[y0 + 6 : y0 + cell - 6, x0 + cell - 12 : x0 + cell - 6] = col
            else:
                arr[y0 + 10 : y0 + cell - 10, x0 + 10 : x0 + cell - 10] = col
    path.parent.mkdir(parents=True, exist_ok=True)
    save_kwargs = {"quality": 90} if fmt.upper() == "JPEG" else {}
    Image.fromarray(arr, mode="RGB").save(path, format=fmt, **save_kwargs)
    return path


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
    fg_base: tuple[int, int, int] = (90, 120, 210),
) -> Path:
    init_project(
        root,
        cid,
        tier=tier,
        role=role,
        cell=(48, 48),
        pivot=(24, 44),
        state_selection=list(CANONICAL_STATE_ORDER),
    )
    can = _make_keyed_sheet(tmp_path / f"{cid}_can.png", rows=1, cols=1, cell=48, fg_base=fg_base)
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
            _make_keyed_sheet(tmp_path / f"{cid}_{st}.png", rows=gr, cols=gc, cell=48, fg_base=fg_base),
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
    fg_base: tuple[int, int, int] = (230, 90, 50),
    shape: str = "ring",
    layer: str = "front",
) -> None:
    fx_src = _make_keyed_sheet(tmp_path / f"{cid}_{effect_id}.jpg", rows=rows, cols=cols, cell=48, fg_base=fg_base, fmt="JPEG", shape=shape)
    add_vfx_component(
        root,
        cid,
        {
            "effect_id": effect_id,
            "kind": "vfx",
            "display_name": effect_id.replace("_", " ").title(),
            "layer": layer,
            "fps": 12,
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
    normalize: bool = True,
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
    add_phase(root, cid, spec)
    if normalize:
        normalize_phase_sheet(root, cid, phase_id, sheet_kind="all")


# --- T01: Dedicated skill body atlas preserved & materialized into runtime ZIP ---


def test_t01_dedicated_skill_body_atlas_preserved_in_runtime(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    pdir = _make_9state_project(root, tmp_path, "t01_guard")
    _add_and_normalize_vfx(root, tmp_path, "t01_guard", "slash_spark", fg_base=(255, 190, 40))

    ws_jpg = pdir / "skills" / "warding_slash" / "rev_001" / "warding_slash.jpg"
    _make_keyed_sheet(ws_jpg, rows=2, cols=3, cell=48, fmt="JPEG", fg_base=(40, 200, 220), shape="slash")
    add_skill(
        root,
        "t01_guard",
        {
            "skill_id": "warding_slash",
            "category": "melee",
            "clip_refs": {"body_state": "attack"},
            "vfx_layers": [{"effect_id": "slash_spark", "layer_order": "front", "start_offset_ms": 0, "offset": [0, 0]}],
            "art_status": "VERIFIED",
        },
    )
    norm = normalize_skill_body_sheet(
        root,
        "t01_guard",
        "warding_slash",
        source_path="skills/warding_slash/rev_001/warding_slash.jpg",
        grid="2x3",
        fps=12,
    )
    assert norm["ok"] is True
    assert norm["qa_status"] == "PASS"
    assert norm["opaque_key_ratio_max"] <= MAX_OPAQUE_KEY_RATIO
    assert norm["atlas_roundtrip_ok"] is True

    rt_out = tmp_path / "t01_rt"
    exp = export_minimal_runtime_package(root, "t01_guard", rt_out, mode="production")
    assert exp["ok"] is True
    assert exp["production_ok"] is True
    assert exp["raw_jpeg_count"] == 0
    assert exp["skill_body_atlas_count"] == 1

    # Verify runtime skill_set.json preserved dedicated atlas (NOT overwritten with character/manifest.json#attack!)
    rt_ss = json.loads((rt_out / "skills" / "skill_set.json").read_text(encoding="utf-8"))
    cr = rt_ss["skills"]["warding_slash"]["clip_refs"]
    assert cr["body_clip_ref"] == "skills/media/warding_slash/body/atlas_manifest.json"
    assert cr["animation_ref"] == "skills/media/warding_slash/body/atlas_manifest.json"
    assert (rt_out / "skills" / "media" / "warding_slash" / "body" / "atlas_0.png").is_file()

    rt_zip = _zip_dir(rt_out, tmp_path / "t01_guard_runtime.zip")
    shutil.rmtree(root)  # Zero authoring access!

    ver = verify_runtime_only_playback(rt_zip)
    assert ver["ok"] is True
    assert ver["production_ok"] is True
    assert ver["skills_expected"] == 1
    assert ver["skills_rendered"] == 1
    assert ver["layers_expected"] == 2
    assert ver["layers_rendered"] == 2
    assert ver["timeline_samples_rendered"] == ver["timeline_samples_expected"]
    assert ver["composites_checked"] == ver["timeline_samples_rendered"]
    assert ver["composites_checked"] >= 6
    assert ver["events_checked"] > 0
    assert ver["missing_or_skipped"] == []
    assert ver["per_skill_results"][0]["body_source_kind"] == "dedicated_skill_atlas"


# --- T02: Fail-closed reproduction of 12/0 null-clip runtime bug (RC-1) ---


def test_t02_null_clip_refs_fail_closed_never_passes_12_over_0(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    _make_9state_project(root, tmp_path, "t02_hero")
    _add_and_normalize_vfx(root, tmp_path, "t02_hero", "orb_fx")
    add_skill(
        root,
        "t02_hero",
        {
            "skill_id": "orb_cast",
            "category": "magic",
            "clip_refs": {"body_state": "cast"},
            "vfx_layers": [{"effect_id": "orb_fx", "layer_order": "front", "start_offset_ms": 0}],
            "art_status": "VERIFIED",
        },
    )
    rt_out = tmp_path / "t02_rt"
    assert export_minimal_runtime_package(root, "t02_hero", rt_out, mode="production")["ok"] is True

    # Simulate exact CP-05.2 RC-1 bug: strip body_state & animation_ref to null and reseal SHA256SUMS.txt
    ss_path = rt_out / "skills" / "skill_set.json"
    ss = json.loads(ss_path.read_text(encoding="utf-8"))
    ss["skills"]["orb_cast"]["clip_refs"] = {"body_state": None, "animation_ref": None}
    atomic_write_json(ss_path, ss, sort_keys=True)
    _write_sha256sums(rt_out)

    ver = verify_runtime_only_playback(rt_out)
    assert ver["ok"] is False
    assert ver["production_ok"] is False
    assert ver["skills_expected"] == 1
    assert ver["skills_rendered"] == 0
    assert ver["composites_checked"] == 0
    assert "SKILL_PLAYBACK_EMPTY" in ver["blocker_codes"]
    assert "SKILL_BINDING_MISSING" in ver["blocker_codes"]
    assert "SKILL_COVERAGE_INCOMPLETE" in ver["blocker_codes"]
    assert "RUNTIME_REF_UNRESOLVED" in ver["blocker_codes"]


# --- T03: uses_vfx vs executable vfx_layers reconciliation (SKILL_BINDING_MISSING) ---


def test_t03_uses_vfx_without_executable_vfx_layers_blocked(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    _make_9state_project(root, tmp_path, "t03_hero")
    _add_and_normalize_vfx(root, tmp_path, "t03_hero", "fx_a")
    _add_and_normalize_vfx(root, tmp_path, "t03_hero", "fx_b")

    # Declares uses_vfx=['fx_a', 'fx_b'] but binds only 'fx_a'
    add_skill(
        root,
        "t03_hero",
        {
            "skill_id": "dual_fx",
            "category": "magic",
            "clip_refs": {"body_state": "cast"},
            "uses_vfx": ["fx_a", "fx_b"],
            "vfx_layers": [{"effect_id": "fx_a", "layer_order": "front", "start_offset_ms": 0}],
            "art_status": "VERIFIED",
        },
    )
    sv = validate_skill_set(root, "t03_hero", strict_refs=True)
    assert sv["ok"] is False
    assert any(e["code"] == "SKILL_BINDING_MISSING" for e in sv["errors"])

    exp = export_minimal_runtime_package(root, "t03_hero", tmp_path / "t03_rt", mode="production")
    assert exp["ok"] is False
    assert "SKILL_BINDING_MISSING" in exp["blocker_codes"]

    # Zero vfx_layers without body_only_skill / vfx_applicable=false -> ALSO blocked!
    update_skill(root, "t03_hero", "dual_fx", {"uses_vfx": [], "vfx_layers": []})
    exp2 = export_minimal_runtime_package(root, "t03_hero", tmp_path / "t03_rt2", mode="production")
    assert exp2["ok"] is False
    assert "SKILL_BINDING_MISSING" in exp2["blocker_codes"]

    # Fix with explicit vfx_not_applicable=True -> passes!
    update_skill(root, "t03_hero", "dual_fx", {"vfx_not_applicable": True})
    exp3 = export_minimal_runtime_package(root, "t03_hero", tmp_path / "t03_rt3", mode="production")
    assert exp3["ok"] is True


# --- T04: Multi-layer behind+front VFX full-timeline sampling & 0.5x/1x/2x event verification ---


def test_t04_multilayer_vfx_timeline_and_speed_events(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    _make_9state_project(root, tmp_path, "t04_mage", role="mage")
    _add_and_normalize_vfx(root, tmp_path, "t04_mage", "aura_back", layer="behind", fg_base=(100, 80, 230))
    _add_and_normalize_vfx(root, tmp_path, "t04_mage", "burst_front", layer="front", fg_base=(250, 140, 40))

    add_skill(
        root,
        "t04_mage",
        {
            "skill_id": "arcane_nova",
            "category": "area_burst",
            "clip_refs": {"body_state": "cast"},
            "timing": {"fps": 12.0, "frame_count": 8, "duration_ms": 666.667, "windup_ms": 200, "active_ms": 250, "recovery_ms": 216.667},
            "event_markers": [
                {"name": "telegraph", "frame": 0, "time_ms": 0.0},
                {"name": "hit", "frame": 3, "time_ms": 250.0, "hit_index": 0},
                {"name": "hit", "frame": 6, "time_ms": 500.0, "hit_index": 1},
            ],
            "vfx_layers": [
                {"effect_id": "aura_back", "layer_order": "behind", "start_offset_ms": 0, "fps": 12, "loop": True, "anchor": "root", "role": "aura"},
                {"effect_id": "burst_front", "layer_order": "front", "start_offset_ms": 120, "fps": 10, "loop": False, "anchor": "center", "role": "impact"},
            ],
            "art_status": "VERIFIED",
        },
    )
    rt_out = tmp_path / "t04_rt"
    assert export_minimal_runtime_package(root, "t04_mage", rt_out, mode="production")["ok"] is True

    ver = verify_runtime_only_playback(rt_out)
    assert ver["ok"] is True
    assert ver["layers_expected"] == 3  # 1 body + 2 VFX layers
    assert ver["layers_rendered"] == 3
    assert ver["timeline_samples_rendered"] == ver["timeline_samples_expected"]
    assert ver["events_checked"] == 9  # 3 markers x 3 speeds (0.5x, 1x, 2x)
    speeds = ver["per_skill_results"][0]["events_speeds"]
    assert set(speeds.keys()) == {"0.5x", "1x", "2x"}
    assert all(speeds[k]["ok"] and speeds[k]["pass1_count"] == 3 and speeds[k]["pass2_count"] == 3 for k in speeds)


# --- T05: Boss Phase 2 zero fallback to Phase 1 (PHASE_SKILL_CLIP_MISSING / PHASE_FALLBACK_TO_PHASE1) ---


def test_t05_boss_phase2_zero_fallback_to_phase1(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    pdir = _make_9state_project(root, tmp_path, "t05_boss", tier="boss", role="boss")
    _add_and_normalize_vfx(root, tmp_path, "t05_boss", "void_fx")

    propose_skill_set(root, "t05_boss", tier="boss", role="boss", count=2)
    for sid in load_skill_set(root, "t05_boss")["skills"]:
        update_skill(
            root,
            "t05_boss",
            sid,
            {
                "phase_ids": ["phase_1", "phase_2"],
                "art_status": "VERIFIED",
                "vfx_layers": [{"effect_id": "void_fx", "layer_order": "front", "start_offset_ms": 0}],
            },
        )
    _add_phase_with_own_clips(
        root, pdir, "t05_boss", "phase_1", order=0,
        active_skill_ids=["sovereign_cleave"], common_skill_ids=["void_lance"],
        next_phase_id="phase_2", include_transition=False, transition_vfx_ref="void_fx", fg_base=(80, 100, 190),
    )
    _add_phase_with_own_clips(
        root, pdir, "t05_boss", "phase_2", order=1,
        active_skill_ids=["void_lance"], common_skill_ids=["sovereign_cleave"],
        next_phase_id=None, include_transition=True, transition_vfx_ref="void_fx", fg_base=(180, 50, 210),
    )

    # Valid case: Phase 2 skills resolve from phase_2's own normalized combat clips!
    rt_ok = tmp_path / "t05_rt_ok"
    assert export_minimal_runtime_package(root, "t05_boss", rt_ok, mode="production")["ok"] is True
    ver_ok = verify_runtime_only_playback(rt_ok)
    assert ver_ok["ok"] is True
    assert ver_ok["phase_variants_expected"] == 4  # 2 skills x 2 phases
    assert ver_ok["phase_variants_rendered"] == 4
    p2_res = [r for r in ver_ok["per_skill_results"] if r["phase_id"] == "phase_2"]
    assert len(p2_res) == 2
    assert all(r["body_source_kind"] == "phase_combat_clip" and r["body_ref"].startswith("phases/phase_2/") for r in p2_res)

    # Negative A: explicit phase_body_clips["phase_2"] pointing to phase_1 -> PHASE_FALLBACK_TO_PHASE1
    update_skill(
        root, "t05_boss", "void_lance",
        {"clip_refs": {"phase_body_clips": {"phase_2": "phases/phase_1/rev_001/normalized/combat/cast/atlas_manifest.json"}}},
    )
    exp_fb = export_minimal_runtime_package(root, "t05_boss", tmp_path / "t05_rt_fb", mode="production")
    assert exp_fb["ok"] is False
    assert "PHASE_FALLBACK_TO_PHASE1" in exp_fb["blocker_codes"]

    # Negative B: skill active in phase_2 with body_state='awaken' missing from phase_2 combat_clips -> PHASE_SKILL_CLIP_MISSING
    update_skill(
        root, "t05_boss", "void_lance",
        {"clip_refs": {"body_state": "awaken", "phase_body_clips": {}}},
    )
    ss = load_skill_set(root, "t05_boss")
    ss["skills"]["void_lance"]["clip_refs"].pop("phase_body_clips", None)
    save_skill_set(root, "t05_boss", ss)
    exp_miss = export_minimal_runtime_package(root, "t05_boss", tmp_path / "t05_rt_miss", mode="production")
    assert exp_miss["ok"] is False
    assert "PHASE_SKILL_CLIP_MISSING" in exp_miss["blocker_codes"]


# --- T06: Starting base phase (order==0 / phase_1) without transition passes PHASE_RUNTIME_VERIFIED ---


def test_t06_starting_phase_without_transition_passes_while_phase2_requires_transition(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    pdir = _make_9state_project(root, tmp_path, "t06_boss", tier="boss", role="boss")
    _add_and_normalize_vfx(root, tmp_path, "t06_boss", "sigil_fx")
    propose_skill_set(root, "t06_boss", tier="boss", role="boss", count=2)
    for sid in load_skill_set(root, "t06_boss")["skills"]:
        update_skill(
            root, "t06_boss", sid,
            {"art_status": "VERIFIED", "vfx_layers": [{"effect_id": "sigil_fx", "layer_order": "front", "start_offset_ms": 0}]},
        )

    _add_phase_with_own_clips(
        root, pdir, "t06_boss", "phase_1", order=0,
        active_skill_ids=["sovereign_cleave"], common_skill_ids=["void_lance"],
        next_phase_id="phase_2", include_transition=False, transition_vfx_ref="sigil_fx",
    )
    _add_phase_with_own_clips(
        root, pdir, "t06_boss", "phase_2", order=1,
        active_skill_ids=["void_lance"], common_skill_ids=["sovereign_cleave"],
        next_phase_id=None, include_transition=False, transition_vfx_ref="sigil_fx",
    )
    pm = load_phase_manifest(root, "t06_boss")
    st1 = resolve_phase_art_status(pdir, pm["phases"]["phase_1"])
    st2 = resolve_phase_art_status(pdir, pm["phases"]["phase_2"])
    assert st1["art_status"] == "PHASE_RUNTIME_VERIFIED"
    assert st1["phase_flags"]["PHASE_RUNTIME_VERIFIED"] is True
    assert st2["art_status"] != "PHASE_RUNTIME_VERIFIED"
    assert st2["phase_flags"]["PHASE_RUNTIME_VERIFIED"] is False

    exp = export_unified_package(root, "t06_boss", tmp_path / "t06_out", mode="production")
    assert exp["production_ok"] is False
    assert "PHASE_CLIPS_INCOMPLETE" in exp["blocker_codes"]


# --- T07: Unresolved runtime ref & disguised/corrupt PNG handled gracefully (critic-052 LOW) ---


def test_t07_unresolved_ref_and_disguised_jpeg_caught_cleanly(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    pdir = _make_9state_project(root, tmp_path, "t07_hero")
    _add_and_normalize_vfx(root, tmp_path, "t07_hero", "fx_one")
    _make_keyed_sheet(pdir / "skills" / "slash_x" / "rev_001" / "src.jpg", rows=2, cols=3, cell=48, fmt="JPEG")
    add_skill(
        root, "t07_hero",
        {
            "skill_id": "slash_x",
            "category": "melee",
            "clip_refs": {"body_state": "attack"},
            "vfx_layers": [{"effect_id": "fx_one", "layer_order": "front", "start_offset_ms": 0}],
            "art_status": "VERIFIED",
        },
    )
    normalize_skill_body_sheet(root, "t07_hero", "slash_x", source_path="skills/slash_x/rev_001/src.jpg", grid="2x3")

    rt_unres = tmp_path / "t07_unres"
    assert export_minimal_runtime_package(root, "t07_hero", rt_unres, mode="production")["ok"] is True
    ss_path = rt_unres / "skills" / "skill_set.json"
    ss = json.loads(ss_path.read_text(encoding="utf-8"))
    ss["skills"]["slash_x"]["clip_refs"]["body_clip_ref"] = "skills/media/slash_x/body/missing_atlas.json"
    atomic_write_json(ss_path, ss, sort_keys=True)
    _write_sha256sums(rt_unres)
    ver_u = verify_runtime_only_playback(rt_unres)
    assert ver_u["ok"] is False
    assert "RUNTIME_REF_UNRESOLVED" in ver_u["blocker_codes"]
    assert "SKILL_COVERAGE_INCOMPLETE" in ver_u["blocker_codes"]

    # Disguised JPEG saved with .png extension on character atlas -> caught without crash & increments raw_jpeg_count!
    rt_disg = tmp_path / "t07_disg"
    assert export_minimal_runtime_package(root, "t07_hero", rt_disg, mode="production")["ok"] is True
    char_png = next((rt_disg / "character").glob("*.png"))
    Image.new("RGB", (64, 64), (10, 20, 30)).save(char_png, format="JPEG")
    ver_d = verify_runtime_only_playback(rt_disg)
    assert ver_d["ok"] is False
    assert ver_d["raw_jpeg_count"] >= 1
    assert "RAW_JPEG_IN_RUNTIME" in ver_d["blocker_codes"]

    # Corrupt unreadable bytes saved with .png extension -> caught cleanly as CORRUPT_RUNTIME_IMAGE (no crash)!
    char_png.write_bytes(b"not-a-valid-image-at-all")
    ver_c = verify_runtime_only_playback(rt_disg)
    assert ver_c["ok"] is False
    assert "CORRUPT_RUNTIME_IMAGE" in ver_c["blocker_codes"]


# --- T08: Distinct body-only skill vs VFX skill (RC-2 Shrine Guard regression) ---


def test_t08_distinct_body_only_skill_vs_vfx_skill_previews(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    pdir = _make_9state_project(root, tmp_path, "t08_shrine")
    _add_and_normalize_vfx(root, tmp_path, "t08_shrine", "moon_barrier_vfx", shape="ring", fg_base=(120, 210, 255))

    ws_jpg = pdir / "skills" / "warding_slash" / "rev_001" / "warding_slash.jpg"
    _make_keyed_sheet(ws_jpg, rows=2, cols=3, cell=48, fmt="JPEG", shape="slash", fg_base=(230, 80, 60))
    add_skill(
        root, "t08_shrine",
        {
            "skill_id": "warding_slash",
            "category": "melee",
            "clip_refs": {"body_state": "attack"},
            "body_only_skill": True,
            "vfx_not_applicable": True,
            "vfx_layers": [],
            "art_status": "VERIFIED",
        },
    )
    normalize_skill_body_sheet(root, "t08_shrine", "warding_slash", source_path="skills/warding_slash/rev_001/warding_slash.jpg", grid="2x3")

    add_skill(
        root, "t08_shrine",
        {
            "skill_id": "talisman_guard",
            "category": "buff",
            "clip_refs": {"body_state": "cast"},
            "vfx_layers": [{"effect_id": "moon_barrier_vfx", "layer_order": "front", "start_offset_ms": 0}],
            "art_status": "VERIFIED",
        },
    )

    rt_out = tmp_path / "t08_rt"
    assert export_minimal_runtime_package(root, "t08_shrine", rt_out, mode="production")["ok"] is True
    rt_zip = _zip_dir(rt_out, tmp_path / "t08_shrine_runtime.zip")
    shutil.rmtree(root)  # Isolated!

    prev_dir = tmp_path / "t08_previews"
    prv = render_runtime_skill_previews(rt_zip, prev_dir)
    assert prv["ok"] is True
    assert prv["coverage"]["skills_expected"] == 2
    assert prv["coverage"]["skills_rendered"] == 2
    assert prv["coverage"]["composites_checked"] > 0

    ws_gif = prev_dir / "t08_shrine__warding_slash__composite.gif"
    tg_gif = prev_dir / "t08_shrine__talisman_guard__composite.gif"
    assert ws_gif.is_file() and tg_gif.is_file()
    assert sha256_file(ws_gif) != sha256_file(tg_gif)  # NEVER byte-identical!
    assert not (prev_dir / "t08_shrine__warding_slash__effect.gif").exists()
    assert (prev_dir / "t08_shrine__talisman_guard__effect.gif").is_file()


# --- T09: Boss isolated preview rendering produces phase_sequence + defeat hold GIFs + exact SHA-256 ledger ---


def test_t09_boss_isolated_runtime_previews_and_sha256_ledger(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    pdir = _make_9state_project(root, tmp_path, "t09_boss", tier="boss", role="boss")
    _add_and_normalize_vfx(root, tmp_path, "t09_boss", "dark_pulse")
    propose_skill_set(root, "t09_boss", tier="boss", role="boss", count=2)
    for sid in load_skill_set(root, "t09_boss")["skills"]:
        update_skill(
            root, "t09_boss", sid,
            {
                "phase_ids": ["phase_1", "phase_2"],
                "art_status": "VERIFIED",
                "vfx_layers": [{"effect_id": "dark_pulse", "layer_order": "front", "start_offset_ms": 0}],
            },
        )
    _add_phase_with_own_clips(
        root, pdir, "t09_boss", "phase_1", order=0,
        active_skill_ids=["sovereign_cleave"], common_skill_ids=["void_lance"],
        next_phase_id="phase_2", include_transition=False, transition_vfx_ref="dark_pulse", fg_base=(80, 100, 200),
    )
    _add_phase_with_own_clips(
        root, pdir, "t09_boss", "phase_2", order=1,
        active_skill_ids=["void_lance"], common_skill_ids=["sovereign_cleave"],
        next_phase_id=None, include_transition=True, transition_vfx_ref="dark_pulse", fg_base=(180, 40, 210),
    )

    rt_out = tmp_path / "t09_rt"
    assert export_minimal_runtime_package(root, "t09_boss", rt_out, mode="production")["ok"] is True
    rt_zip = _zip_dir(rt_out, tmp_path / "t09_boss_runtime.zip")
    shutil.rmtree(root)

    prev_dir = tmp_path / "t09_previews"
    prv = render_runtime_skill_previews(rt_zip, prev_dir)
    assert prv["ok"] is True
    assert prv["coverage"]["phase_variants_expected"] == 4
    assert prv["coverage"]["phase_variants_rendered"] == 4

    seq_gif = prev_dir / "t09_boss__phase_sequence.gif"
    p2_defeat = prev_dir / "t09_boss__phase_2__defeat.gif"
    assert seq_gif.is_file()
    assert p2_defeat.is_file()
    with Image.open(seq_gif) as im:
        assert sum(1 for _ in ImageSequence.Iterator(im)) > 6

    ledger = json.loads((prev_dir / "preview_ledger.json").read_text(encoding="utf-8"))
    assert ledger["gif_count"] == len(ledger["gifs"])
    for g in ledger["gifs"]:
        gp = prev_dir / g["path"]
        assert gp.is_file()
        assert len(g["sha256"]) == 64
        assert sha256_file(gp) == g["sha256"]
        assert gp.stat().st_size == g["bytes"]


# --- T10: CLI parity for skill normalize, verify-runtime & render-runtime-previews ---


def test_t10_cli_skill_normalize_verify_and_render_previews(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    pdir = _make_9state_project(root, tmp_path, "t10_hero")
    _add_and_normalize_vfx(root, tmp_path, "t10_hero", "spark_fx")
    src_jpg = pdir / "skills" / "quick_slash" / "rev_001" / "quick_slash.jpg"
    _make_keyed_sheet(src_jpg, rows=2, cols=3, cell=48, fmt="JPEG", shape="slash")
    add_skill(
        root, "t10_hero",
        {
            "skill_id": "quick_slash",
            "category": "melee",
            "clip_refs": {"body_state": "attack"},
            "vfx_layers": [{"effect_id": "spark_fx", "layer_order": "front", "start_offset_ms": 0}],
            "art_status": "VERIFIED",
        },
    )

    # 1. CLI factory skill normalize
    r_nrm = _run_cli(
        [
            "factory", "skill", "normalize", "t10_hero",
            "--projects-root", str(root),
            "--skill-id", "quick_slash",
            "--source", "skills/quick_slash/rev_001/quick_slash.jpg",
            "--grid", "2x3", "--fps", "12", "--json",
        ],
        cwd=tmp_path,
    )
    assert r_nrm.returncode == 0, r_nrm.stderr
    nrm_json = json.loads(r_nrm.stdout)
    assert nrm_json["ok"] is True
    assert nrm_json["frame_count"] == 6

    # 2. Export & zip runtime, delete authoring root
    rt_out = tmp_path / "t10_rt"
    assert export_minimal_runtime_package(root, "t10_hero", rt_out, mode="production")["ok"] is True
    rt_zip = _zip_dir(rt_out, tmp_path / "t10_hero_runtime.zip")
    shutil.rmtree(root)

    # 3. CLI factory verify-runtime
    r_ver = _run_cli(["factory", "verify-runtime", str(rt_zip), "--json"], cwd=tmp_path)
    assert r_ver.returncode == 0, r_ver.stderr
    ver_json = json.loads(r_ver.stdout)
    assert ver_json["ok"] is True
    assert ver_json["skills_rendered"] == ver_json["skills_expected"] == 1
    assert ver_json["composites_checked"] > 0

    # 4. CLI factory render-runtime-previews
    prev_out = tmp_path / "t10_prev"
    r_prv = _run_cli(["factory", "render-runtime-previews", str(rt_zip), "-o", str(prev_out), "--json"], cwd=tmp_path)
    assert r_prv.returncode == 0, r_prv.stderr
    prv_json = json.loads(r_prv.stdout)
    assert prv_json["ok"] is True
    assert prv_json["gif_count"] == 3  # body + effect + composite
    assert (prev_out / "preview_ledger.json").is_file()

    # 5. Schema validation if jsonschema is installed
    try:
        import jsonschema  # type: ignore

        repo = find_repo_root()
        rt_schema = json.loads((repo / "schemas" / "runtime_export.schema.json").read_text(encoding="utf-8"))
        sk_schema = json.loads((repo / "schemas" / "skill_set.schema.json").read_text(encoding="utf-8"))
        jsonschema.validate(json.loads((rt_out / "runtime_manifest.json").read_text(encoding="utf-8")), rt_schema)
        jsonschema.validate(json.loads((rt_out / "skills" / "skill_set.json").read_text(encoding="utf-8")), sk_schema)
    except ImportError:
        pass


# --- T11 (D1/D2 regression): optional:true / empty skills / skill.phase_ids union ---


def test_t11_redteam_d1_d2_no_zero_expected_bypass_and_skill_phase_ids(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    pdir = _make_9state_project(root, tmp_path, "t11_boss", tier="boss", role="boss")
    _add_and_normalize_vfx(root, tmp_path, "t11_boss", "ember_fx")
    propose_skill_set(root, "t11_boss", tier="boss", role="boss", count=2)
    for sid in load_skill_set(root, "t11_boss")["skills"]:
        update_skill(
            root, "t11_boss", sid,
            {
                "phase_ids": ["phase_1", "phase_2"],
                "art_status": "VERIFIED",
                "vfx_layers": [{"effect_id": "ember_fx", "layer_order": "front", "start_offset_ms": 0}],
            },
        )
    _add_phase_with_own_clips(
        root, pdir, "t11_boss", "phase_1", order=0,
        active_skill_ids=["sovereign_cleave"], common_skill_ids=["void_lance"],
        next_phase_id="phase_2", include_transition=False, transition_vfx_ref="ember_fx",
    )
    _add_phase_with_own_clips(
        root, pdir, "t11_boss", "phase_2", order=1,
        active_skill_ids=[], common_skill_ids=[],  # Empty lists on phase_2!
        next_phase_id=None, include_transition=True, transition_vfx_ref="ember_fx",
    )

    rt_out = tmp_path / "t11_rt"
    assert export_minimal_runtime_package(root, "t11_boss", rt_out, mode="production")["ok"] is True

    # D2: Even with empty phase_2 active/common lists, skill.phase_ids MUST pull phase_2 into variants!
    ver_d2 = verify_runtime_only_playback(rt_out)
    assert ver_d2["ok"] is True
    assert ver_d2["phase_variants_expected"] == 4
    assert ver_d2["phase_variants_rendered"] == 4
    p2_variants = [r for r in ver_d2["per_skill_results"] if r["phase_id"] == "phase_2"]
    assert len(p2_variants) == 2
    assert all(r["body_source_kind"] == "phase_combat_clip" for r in p2_variants)

    # D1a: Marking all skills optional:true with null clip_refs MUST STILL fail closed (cannot dodge expected count!)
    rt_opt = tmp_path / "t11_opt"
    shutil.copytree(rt_out, rt_opt)
    ss_path = rt_opt / "skills" / "skill_set.json"
    ss = json.loads(ss_path.read_text(encoding="utf-8"))
    for srec in ss["skills"].values():
        srec["optional"] = True
        srec["clip_refs"] = {"body_state": None, "animation_ref": None}
    atomic_write_json(ss_path, ss, sort_keys=True)
    _write_sha256sums(rt_opt)
    ver_opt = verify_runtime_only_playback(rt_opt)
    assert ver_opt["ok"] is False
    assert ver_opt["skills_expected"] == 2
    assert "SKILL_PLAYBACK_EMPTY" in ver_opt["blocker_codes"]

    # D1b: Emptying skills:{} while skill_order & asset_graph still list 2 MUST fail closed!
    rt_empty = tmp_path / "t11_empty"
    shutil.copytree(rt_out, rt_empty)
    ss_e_path = rt_empty / "skills" / "skill_set.json"
    ss_e = json.loads(ss_e_path.read_text(encoding="utf-8"))
    ss_e["skills"] = {}
    atomic_write_json(ss_e_path, ss_e, sort_keys=True)
    _write_sha256sums(rt_empty)
    ver_empty = verify_runtime_only_playback(rt_empty)
    assert ver_empty["ok"] is False
    assert ver_empty["production_ok"] is False
    assert ver_empty["skills_expected"] == 2
    assert ver_empty["skills_rendered"] == 0
    assert "SKILL_PLAYBACK_EMPTY" in ver_empty["blocker_codes"]
    assert "SKILL_COVERAGE_INCOMPLETE" in ver_empty["blocker_codes"]
