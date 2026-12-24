"""Unit tests for CP-05 R1, R3, R4, R5, R6, R7 (worker honesty, self-heal, skills, VFX, phases)."""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from character_pixel.config import sha256_file
from character_pixel.factory import (
    DEFAULT_TIER_SKILL_COUNTS,
    FactoryError,
    SKILL_CATEGORIES,
    SKILL_TIERS,
    add_phase,
    add_skill,
    add_vfx_component,
    build_identity_lock,
    build_project,
    check_event_marker_crossings,
    compose_body_and_vfx,
    compute_preview_cache_key,
    create_animation_plan,
    create_batch,
    dispatch_state_job,
    import_job_result,
    init_project,
    list_phases,
    list_skills,
    list_vfx_components,
    load_animation_plan,
    load_batch,
    load_phase_manifest,
    load_project,
    load_skill_set,
    normalize_component_sheet,
    propose_skill_set,
    refresh_stale_plan_from_raw,
    register_canonical_candidate,
    remove_phase,
    remove_skill,
    remove_vfx_component,
    render_telegraph_debug_overlay,
    resume_batch,
    run_batch,
    sample_body_vfx_composite,
    save_animation_plan,
    save_phase_manifest,
    save_skill_set,
    update_phase,
    update_skill,
    update_vfx_component,
    validate_phase_manifest,
    validate_skill_set,
    validate_telegraph_geometry,
    validate_vfx_components,
    worker_doctor,
    worker_drain,
)
from character_pixel.providers import compute_job_id


def _make_sheet(path: Path, rows: int = 2, cols: int = 3, cell: int = 48, color: tuple[int, int, int] = (90, 140, 220)) -> Path:
    arr = np.full((rows * cell, cols * cell, 3), (0, 255, 0), dtype=np.uint8)
    for r in range(rows):
        for c in range(cols):
            idx = r * cols + c
            arr[r * cell + 6 : r * cell + cell - 4, c * cell + 8 : c * cell + cell - 8] = (
                min(255, color[0] + idx * 12),
                min(255, color[1] + idx * 7),
                color[2],
            )
    Image.fromarray(arr, mode="RGB").save(path, format="PNG")
    return path


def _make_rgba_strip(path: Path, count: int = 4, cell: int = 32) -> Path:
    im = Image.new("RGBA", (count * cell, cell), (0, 0, 0, 0))
    arr = np.array(im, dtype=np.uint8)
    for i in range(count):
        arr[4 : cell - 4, i * cell + 4 : (i + 1) * cell - 4] = (255, 80 + i * 30, 40, 200)
    Image.fromarray(arr, mode="RGBA").save(path, format="PNG")
    return path


def _setup_project(root: Path, tmp_path: Path, cid: str = "boss_alpha", *, tier: str = "boss", role: str = "boss", states: list[str] | None = None) -> Path:
    init_project(
        root,
        cid,
        tier=tier,
        role=role,
        cell=(64, 64),
        pivot=(32, 60),
        state_selection=states or ["idle", "attack", "cast", "shield", "ultimate"],
    )
    can = _make_sheet(tmp_path / f"{cid}_can.png", rows=1, cols=1, cell=64)
    register_canonical_candidate(root, cid, can)
    build_identity_lock(root, cid)
    create_animation_plan(root, cid)
    return can


# --- R1: Worker executor honesty & job namespacing ---


def test_r1_worker_doctor_and_drain_honesty(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    _setup_project(root, tmp_path, cid="honest_bot", tier="standard", role="melee", states=["idle"])
    dispatch_state_job(root, "honest_bot", "idle", mode="agent_assisted")

    doc_off = worker_doctor(root)
    assert doc_off["WORKER_PROTOCOL_VALIDATED"] is True
    assert doc_off["AI_EXECUTOR_CONNECTED"] is False
    assert doc_off["DIRECT_AI_EXECUTION_AVAILABLE"] is False
    assert doc_off["OFFLINE_BUILD_AVAILABLE"] is True
    assert doc_off["capabilities"]["ai_executor_connected"] is False

    doc_on = worker_doctor(root, executor_handler=lambda _j: {"ok": False})
    assert doc_on["AI_EXECUTOR_CONNECTED"] is True
    assert doc_on["capabilities"]["ai_executor_connected"] is True

    dr = worker_drain(root, handler=None, dry_run=False)
    assert dr["status"] == "WAITING_FOR_EXECUTOR"
    assert dr["processed"] == 0
    assert dr["AI_EXECUTOR_CONNECTED"] is False
    assert dr["WORKER_PROTOCOL_VALIDATED"] is True
    assert dr["overall_generation_success"] is False
    assert dr["generation_complete"] is False


def test_r1_compute_job_id_backward_compat_and_namespacing(tmp_path: Path) -> None:
    base = compute_job_id(
        character_id="hero",
        state="attack",
        canonical_rev_hash="a" * 64,
        rendered_prompt="p",
        grid="2x3",
        attempt=1,
        mode="agent_assisted",
    )
    same = compute_job_id(
        character_id="hero",
        state="attack",
        canonical_rev_hash="a" * 64,
        rendered_prompt="p",
        grid="2x3",
        attempt=1,
        mode="agent_assisted",
        entity_kind=None,
        skill_id=None,
    )
    assert base == same
    core_id = compute_job_id(
        character_id="hero",
        state="attack",
        canonical_rev_hash="a" * 64,
        rendered_prompt="p",
        grid="2x3",
        attempt=1,
        mode="agent_assisted",
        entity_kind="core",
    )
    assert core_id == base

    sk_id = compute_job_id(
        character_id="hero",
        state="attack",
        canonical_rev_hash="a" * 64,
        rendered_prompt="p",
        grid="2x3",
        attempt=1,
        mode="agent_assisted",
        entity_kind="skill",
        skill_id="sovereign_cleave",
    )
    vfx_id = compute_job_id(
        character_id="hero",
        state="attack",
        canonical_rev_hash="a" * 64,
        rendered_prompt="p",
        grid="2x3",
        attempt=1,
        mode="agent_assisted",
        entity_kind="vfx",
        component_id="void_slash_fx",
    )
    ph_id = compute_job_id(
        character_id="hero",
        state="attack",
        canonical_rev_hash="a" * 64,
        rendered_prompt="p",
        grid="2x3",
        attempt=1,
        mode="agent_assisted",
        entity_kind="phase",
        phase_id="phase_2",
    )
    assert len({base, sk_id, vfx_id, ph_id}) == 4

    with pytest.raises(ValueError):
        compute_job_id(
            character_id="hero",
            state="attack",
            canonical_rev_hash="a" * 64,
            rendered_prompt="p",
            grid="2x3",
            attempt=1,
            mode="agent_assisted",
            entity_kind="invalid_kind",
        )

    root = tmp_path / "projects"
    _setup_project(root, tmp_path, cid="ns_bot", tier="standard", role="melee", states=["attack"])
    j = dispatch_state_job(
        root,
        "ns_bot",
        "attack",
        entity_kind="skill",
        skill_id="slash_alpha",
        phase_id="phase_1",
        component_id="slash_fx",
    )
    assert j["entity_kind"] == "skill"
    assert j["skill_id"] == "slash_alpha"
    assert j["phase_id"] == "phase_1"
    assert j["component_id"] == "slash_fx"


def test_r1_stale_plan_self_heal_and_canonical_bump(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    _setup_project(root, tmp_path, cid="heal_bot", tier="standard", role="melee", states=["idle", "attack"])

    # Import verified raw sheet for 'idle', then simulate a stale migrated plan (status=PENDING, raw_rev=None)
    j_idle = dispatch_state_job(root, "heal_bot", "idle")
    idle_sheet = _make_sheet(tmp_path / "idle.png", rows=2, cols=3, cell=32)
    import_job_result(root, "heal_bot", j_idle["job_id"], idle_sheet)

    stale_plan = load_animation_plan(root, "heal_bot")
    stale_plan["states"]["idle"]["status"] = "PENDING"
    stale_plan["states"]["idle"]["raw_rev"] = None
    stale_plan["states"]["idle"]["canonical_hash"] = "0" * 64
    save_animation_plan(root, stale_plan)

    batch_dir = tmp_path / "batch"
    b = create_batch(root, batch_dir, ["heal_bot"], batch_id="heal_batch")
    assert b["characters"]["heal_bot"]["states"]["idle"]["status"] == "GENERATED"
    assert b["characters"]["heal_bot"]["states"]["attack"]["status"] == "PENDING"
    assert any(ev.get("event") == "PLAN_SELF_HEALED" for ev in b["events"])

    # Run batch -> 'idle' skipped (stays GENERATED), only 'attack' dispatched
    calls: list[str] = []

    def fake_exec(req: dict) -> dict:
        calls.append(req["state"])
        return {"ok": False, "error": "503 transient", "failure_kind": "transient"}

    run_batch(root, batch_dir, provider_executor=fake_exec)
    assert calls == ["attack"]

    # Now bump canonical rev_002 -> 'idle' (whose raw belongs to rev_001) MUST be flagged STALE!
    can2 = _make_sheet(tmp_path / "heal_can2.png", rows=1, cols=1, cell=64, color=(200, 120, 80))
    register_canonical_candidate(root, "heal_bot", can2)
    heal_after = refresh_stale_plan_from_raw(root, "heal_bot")
    assert "idle" in heal_after["stale_states"]
    assert load_animation_plan(root, "heal_bot")["states"]["idle"]["status"] == "STALE"

    resumed = resume_batch(root, batch_dir)
    assert load_batch(batch_dir)["characters"]["heal_bot"]["states"]["idle"]["status"] in ("NEEDS_REPAIR", "BLOCKED")
    assert resumed["status"] in ("NEEDS_REPAIR", "BLOCKED")


def test_r1_preview_cache_key_changes_with_inputs(tmp_path: Path) -> None:
    k1 = compute_preview_cache_key(
        character_id="a", build_rev="rev_001", canonical_rev="rev_001",
        manifest_sha256="1" * 64, bundle_rgba_sha256="2" * 64, profile="apl_legacy_9state",
    )
    k_rev = compute_preview_cache_key(
        character_id="a", build_rev="rev_002", canonical_rev="rev_001",
        manifest_sha256="1" * 64, bundle_rgba_sha256="2" * 64, profile="apl_legacy_9state",
    )
    k_hash = compute_preview_cache_key(
        character_id="a", build_rev="rev_001", canonical_rev="rev_001",
        manifest_sha256="9" * 64, bundle_rgba_sha256="2" * 64, profile="apl_legacy_9state",
    )
    k_prof = compute_preview_cache_key(
        character_id="a", build_rev="rev_001", canonical_rev="rev_001",
        manifest_sha256="1" * 64, bundle_rgba_sha256="2" * 64, profile="authoring_highres",
    )
    assert len({k1, k_rev, k_hash, k_prof}) == 4

    root = tmp_path / "projects"
    _setup_project(root, tmp_path, cid="cache_bot", tier="standard", role="melee", states=["idle"])
    j = dispatch_state_job(root, "cache_bot", "idle")
    import_job_result(root, "cache_bot", j["job_id"], _make_sheet(tmp_path / "idle.png", rows=2, cols=3, cell=32))
    bres = build_project(root, "cache_bot", export_previews_flag=True)
    assert bres["preview_cache_key"].startswith("prv_")
    ck_file = root / "cache_bot" / bres["bundle_dir"] / "previews" / "cache_key.json"
    assert ck_file.is_file()
    assert json.loads(ck_file.read_text(encoding="utf-8"))["preview_cache_key"] == bres["preview_cache_key"]


# --- R3+R4: Skill Design Engine ---


@pytest.mark.parametrize("tier", SKILL_TIERS)
def test_r3_propose_skill_set_tiers_and_legacy_untouched(tmp_path: Path, tier: str) -> None:
    root = tmp_path / "projects"
    _setup_project(root, tmp_path, cid=f"hero_{tier}", tier="boss" if tier in ("mini_boss", "raid_boss") else tier, role="boss")
    plan_before = (root / f"hero_{tier}" / "animation_plan.json").read_bytes()

    sset = propose_skill_set(root, f"hero_{tier}", tier=tier, role="boss", element="shadow", weapon="halberd")
    assert len(sset["skills"]) == DEFAULT_TIER_SKILL_COUNTS[tier]
    for sid, rec in sset["skills"].items():
        assert rec["category"] in SKILL_CATEGORIES
        assert rec["gameplay_hints"]["authoritative"] is False
        assert (root / f"hero_{tier}" / rec["spec_path"]).is_file()

    # Legacy animation plan MUST remain untouched byte-for-byte
    assert (root / f"hero_{tier}" / "animation_plan.json").read_bytes() == plan_before

    val = validate_skill_set(root, f"hero_{tier}")
    assert val["ok"] is True, val["errors"]


def test_r4_skill_crud_markers_crossings_and_dag_validation(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    _setup_project(root, tmp_path, cid="sk_boss")

    # Duplicate multi-hit marker on same frame MUST fail
    bad_chk = check_event_marker_crossings(
        [{"name": "hit", "frame": 2, "time_ms": 166.7}, {"name": "hit", "frame": 2, "time_ms": 166.7}],
        fps=12.0,
        frame_count=6,
    )
    assert bad_chk["ok"] is False
    assert any(e["code"] == "DUPLICATE_EVENT_MARKER" for e in bad_chk["errors"])

    # Out-of-range frame MUST fail
    oor_chk = check_event_marker_crossings([{"name": "hit", "frame": 6, "time_ms": 500.0}], fps=12.0, frame_count=6)
    assert oor_chk["ok"] is False

    # Valid distinct multi-hit passes 0.25x / 1x / 2x crossing check
    ok_chk = check_event_marker_crossings(
        [
            {"name": "telegraph", "frame": 0, "time_ms": 0.0},
            {"name": "hit", "frame": 2, "time_ms": 166.7, "hit_index": 0},
            {"name": "hit", "frame": 5, "time_ms": 416.7, "hit_index": 1},
        ],
        fps=12.0,
        frame_count=6,
    )
    assert ok_chk["ok"] is True
    assert all(ok_chk["speeds"][s]["ok"] for s in ("0.25x", "1x", "2x"))

    # Add skill A & skill B (B depends on A)
    s_a = add_skill(
        root,
        "sk_boss",
        {"skill_id": "step_one", "category": "dash", "display_name": "Step One"},
    )
    s_b = add_skill(
        root,
        "sk_boss",
        {
            "skill_id": "step_two",
            "category": "transformation",
            "display_name": "Step Two",
            "prerequisite_skill_ids": ["step_one"],
            "phase_ids": ["phase_2"],
        },
    )
    assert s_a["revision"] == "rev_001"
    assert s_b["category"] == "transformation"

    # Update bumps revision & preserves rev_001 file
    s_b2 = update_skill(root, "sk_boss", "step_two", {"display_name": "Step Two Plus"})
    assert s_b2["revision"] == "rev_002"
    assert (root / "sk_boss" / "skills/step_two/rev_001/skill.json").is_file()
    assert (root / "sk_boss" / "skills/step_two/rev_002/skill.json").is_file()

    assert len(list_skills(root, "sk_boss", category="transformation")) == 1
    assert len(list_skills(root, "sk_boss", phase_id="phase_2")) == 1

    # Remove dependency fails closed
    with pytest.raises(FactoryError) as exc_dep:
        remove_skill(root, "sk_boss", "step_one")
    assert exc_dep.value.code == "SKILL_DEPENDENCY_CONFLICT"

    # Inject cycle step_one -> step_two -> step_one => validation fails with SKILL_CYCLE
    sset = load_skill_set(root, "sk_boss")
    sset["skills"]["step_one"]["prerequisite_skill_ids"] = ["step_two"]
    save_skill_set(root, "sk_boss", sset)
    val_cyc = validate_skill_set(root, "sk_boss")
    assert val_cyc["ok"] is False
    assert any(e["code"] == "SKILL_CYCLE" for e in val_cyc["errors"])

    # Remove cycle & test canonical rev staleness warning
    sset["skills"]["step_one"]["prerequisite_skill_ids"] = []
    save_skill_set(root, "sk_boss", sset)
    can2 = _make_sheet(tmp_path / "sk_can2.png", rows=1, cols=1, cell=64, color=(150, 50, 200))
    register_canonical_candidate(root, "sk_boss", can2)
    val_stale = validate_skill_set(root, "sk_boss")
    assert val_stale["ok"] is True
    assert set(val_stale["stale_skills"]) == {"step_one", "step_two"}

    # Remove step_two then step_one succeeds
    remove_skill(root, "sk_boss", "step_two")
    remove_skill(root, "sk_boss", "step_one")
    assert list_skills(root, "sk_boss") == []


# --- R5+R6: Independent VFX & Telegraph Geometry ---


def test_r5_telegraph_validation_and_debug_overlay() -> None:
    valid_shapes = [
        {"shape": "circle", "duration_ms": 200, "params": {"radius": 64}},
        {"shape": "cone", "duration_ms": 200, "params": {"radius": 90, "angle_deg": 60, "direction_deg": 0}},
        {"shape": "rect", "duration_ms": 200, "params": {"width": 80, "height": 40}},
        {"shape": "line", "duration_ms": 200, "params": {"length": 150, "width": 20}},
        {"shape": "ring", "duration_ms": 200, "params": {"outer_radius": 100, "inner_radius": 40}},
    ]
    for spec in valid_shapes:
        norm = validate_telegraph_geometry(spec)
        assert norm["debug_preview_only"] is True
        assert norm["counts_as_ai_art"] is False
        ov = render_telegraph_debug_overlay((256, 256), norm, (128, 128))
        assert ov.size == (256, 256)

    for bad in [
        {"shape": "star", "duration_ms": 100, "params": {"radius": 10}},
        {"shape": "circle", "duration_ms": -5, "params": {"radius": 10}},
        {"shape": "circle", "duration_ms": 100, "params": {"radius": math.nan}},
        {"shape": "circle", "duration_ms": 100, "params": {"radius": math.inf}},
        {"shape": "ring", "duration_ms": 100, "params": {"outer_radius": 50, "inner_radius": 60}},
        {"shape": "cone", "duration_ms": 100, "params": {"radius": 50, "angle_deg": 400}},
    ]:
        with pytest.raises(FactoryError):
            validate_telegraph_geometry(bad)


def test_r6_vfx_components_composite_sampler_and_honest_flags(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    _setup_project(root, tmp_path, cid="vfx_boss", states=["idle"])
    # Build real core body for 'idle'
    j = dispatch_state_job(root, "vfx_boss", "idle")
    import_job_result(root, "vfx_boss", j["job_id"], _make_sheet(tmp_path / "idle.png", rows=2, cols=3, cell=32))
    build_project(root, "vfx_boss", export_previews_flag=False)

    # Add telegraph (debug preview only) -> NEVER counts as AI art
    tg = add_vfx_component(
        root,
        "vfx_boss",
        {
            "effect_id": "boss_ring_tg",
            "kind": "telegraph",
            "display_name": "Ring Telegraph",
            "fps": 10,
            "frame_count": 1,
            "telegraph": {"shape": "ring", "duration_ms": 300, "params": {"outer_radius": 40, "inner_radius": 16}},
        },
    )
    assert tg["debug_preview_only"] is True
    assert tg["counts_as_ai_art"] is False

    # Add metadata-only VFX component -> missing real art!
    add_vfx_component(
        root,
        "vfx_boss",
        {"effect_id": "void_slash", "kind": "vfx", "display_name": "Void Slash", "fps": 20, "frame_count": 4, "start_offset_ms": 100},
    )
    val_meta = validate_vfx_components(root, "vfx_boss")
    assert val_meta["BODY_VFX_ENGINE_VALIDATED"] is True
    assert val_meta["BODY_VFX_REAL_ART_VALIDATED"] is False
    assert "void_slash" in val_meta["missing_art_components"]
    assert "boss_ring_tg" in val_meta["debug_preview_only_components"]

    # Attach raw strip -> NOT real-art validated until normalized!
    strip = _make_rgba_strip(tmp_path / "void_slash_strip.png", count=4, cell=32)
    upd = update_vfx_component(root, "vfx_boss", "void_slash", {"anchor_offset": [4, -6]}, sheet_image=strip)
    assert upd["revision"] == "rev_002"
    val_unnorm = validate_vfx_components(root, "vfx_boss")
    assert val_unnorm["BODY_VFX_ENGINE_VALIDATED"] is True
    assert val_unnorm["BODY_VFX_REAL_ART_VALIDATED"] is False

    # Normalize strip -> REAL_ART becomes True
    norm_res = normalize_component_sheet(root, "vfx_boss", "void_slash", grid=[1, 4])
    assert norm_res["ok"] is True
    val_real = validate_vfx_components(root, "vfx_boss")
    assert val_real["BODY_VFX_ENGINE_VALIDATED"] is True
    assert val_real["BODY_VFX_REAL_ART_VALIDATED"] is True

    # Differing FPS time-based composite sampling
    comp_res = compose_body_and_vfx(
        root,
        "vfx_boss",
        body_state="idle",
        effect_id="void_slash",
        timestamps_ms=[0.0, 50.0, 100.0, 160.0, 400.0],
        output_dir=tmp_path / "composites",
    )
    assert comp_res["BODY_VFX_ENGINE_VALIDATED"] is True
    assert comp_res["BODY_VFX_REAL_ART_VALIDATED"] is True
    assert comp_res["samples"][0]["vfx_active"] is False  # before start_offset_ms=100
    assert comp_res["samples"][2]["vfx_active"] is True
    assert comp_res["samples"][2]["vfx_frame_index"] == 0
    assert comp_res["samples"][3]["vfx_frame_index"] == 1  # 60ms * 20fps = 1.2 -> idx 1
    assert comp_res["samples"][4]["vfx_active"] is False  # finished non-looping VFX
    assert (tmp_path / "composites" / "composite_02_100ms.png").is_file()

    # Telegraph compose NEVER sets REAL_ART=True
    tg_comp = compose_body_and_vfx(root, "vfx_boss", body_state="idle", effect_id="boss_ring_tg", timestamps_ms=[0.0])
    assert tg_comp["BODY_VFX_ENGINE_VALIDATED"] is True
    assert tg_comp["BODY_VFX_REAL_ART_VALIDATED"] is False

    # Direct sampler check
    body_f = [Image.new("RGBA", (32, 32), (10, 20, 30, 255)) for _ in range(3)]
    vfx_f = [Image.new("RGBA", (16, 16), (255, 0, 0, 128)) for _ in range(5)]
    s = sample_body_vfx_composite(
        body_frames=body_f, body_fps=6.0, vfx_frames=vfx_f, vfx_fps=20.0, time_ms=250.0, vfx_start_ms=50.0, vfx_offset=(2, -2)
    )
    assert s["body_frame_index"] == 1
    assert s["vfx_frame_index"] == 4
    assert len(s["rgba_sha256"]) == 64

    assert len(list_vfx_components(root, "vfx_boss", kind="telegraph")) == 1
    remove_vfx_component(root, "vfx_boss", "boss_ring_tg")
    assert len(list_vfx_components(root, "vfx_boss", kind="telegraph")) == 0


# --- R7: Multi-Phase Boss Factory ---


def test_r7_boss_phase_crud_dag_refs_and_staleness(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    _setup_project(root, tmp_path, cid="obsidian_test")

    propose_skill_set(root, "obsidian_test", tier="boss", role="boss", count=3)
    add_vfx_component(
        root,
        "obsidian_test",
        {"effect_id": "phase_flare", "kind": "vfx", "display_name": "Phase Flare", "fps": 12, "frame_count": 4},
    )

    p1 = add_phase(
        root,
        "obsidian_test",
        {
            "phase_id": "phase_1",
            "display_name": "Phase 1 — Sovereign",
            "active_skill_ids": ["sovereign_cleave"],
            "common_skill_ids": ["void_lance"],
            "transition_vfx_ref": "phase_flare",
            "next_phase_id": "phase_2",
            "trigger_hint": {"kind": "hp_threshold", "value": 0.6, "description": "Below 60% HP"},
        },
    )
    assert p1["trigger_hint"]["authoritative"] is False
    add_phase(
        root,
        "obsidian_test",
        {
            "phase_id": "phase_2",
            "display_name": "Phase 2 — Awakened",
            "active_skill_ids": ["cataclysm_ring"],
            "common_skill_ids": ["void_lance"],
            "next_phase_id": None,
        },
    )

    val_ok = validate_phase_manifest(root, "obsidian_test", strict_refs=True)
    assert val_ok["ok"] is True, val_ok["errors"]
    assert val_ok["dag_order"] == ["phase_1", "phase_2"]

    # Update bumps version
    p2u = update_phase(root, "obsidian_test", "phase_2", {"display_name": "Phase 2 — Final Awakening"})
    assert p2u["version"] == "rev_002"
    assert (root / "obsidian_test" / "phases/phase_2/rev_001/phase.json").is_file()

    # Remove referenced next_phase fails closed
    with pytest.raises(FactoryError) as exc_ref:
        remove_phase(root, "obsidian_test", "phase_2")
    assert exc_ref.value.code == "PHASE_REFERENCED"

    # Inject cycle phase_2 -> phase_1 => validation fails
    pm = load_phase_manifest(root, "obsidian_test")
    pm["phases"]["phase_2"]["next_phase_id"] = "phase_1"
    save_phase_manifest(root, "obsidian_test", pm)
    val_cyc = validate_phase_manifest(root, "obsidian_test")
    assert val_cyc["ok"] is False
    assert any(e["code"] == "PHASE_CYCLE" for e in val_cyc["errors"])

    # Fix cycle & bump canonical -> staleness warning
    pm["phases"]["phase_2"]["next_phase_id"] = None
    save_phase_manifest(root, "obsidian_test", pm)
    can2 = _make_sheet(tmp_path / "obs_can2.png", rows=1, cols=1, cell=64, color=(220, 60, 120))
    register_canonical_candidate(root, "obsidian_test", can2)
    val_stale = validate_phase_manifest(root, "obsidian_test")
    assert val_stale["ok"] is True
    assert set(val_stale["stale_phases"]) == {"phase_1", "phase_2"}
    assert len(list_phases(root, "obsidian_test")) == 2
