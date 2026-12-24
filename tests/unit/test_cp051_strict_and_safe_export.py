"""Unit & CLI tests for CP-05.1 R6 strict production export, safe atomic writes, R1 registry/phase fixes, and R9 minimal runtime package."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image

from character_pixel import CANONICAL_STATE_ORDER
from character_pixel.config import atomic_write_json, find_repo_root, sha256_file
from character_pixel.factory import (
    FactoryError,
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
    load_project,
    load_skill_set,
    normalize_component_sheet,
    normalize_phase_sheet,
    propose_skill_set,
    reconcile_skill_registry,
    register_canonical_candidate,
    resolve_phase_art_status,
    save_component_registry,
    save_phase_manifest,
    save_project,
    save_skill_set,
    update_skill,
    validate_phase_manifest,
    validate_safe_output_dir,
    validate_skill_set,
    write_managed_export_marker,
)
from character_pixel.factory import unified_export as ue_mod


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


def _make_sheet(path: Path, rows: int = 2, cols: int = 3, cell: int = 48) -> Path:
    arr = np.full((rows * cell, cols * cell, 3), (0, 255, 0), dtype=np.uint8)
    for r in range(rows):
        for c in range(cols):
            idx = r * cols + c
            arr[r * cell + 8 : r * cell + cell - 4, c * cell + 8 : c * cell + cell - 8] = (
                70 + idx * 14,
                110 + (idx * 9) % 100,
                210,
            )
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(arr, mode="RGB").save(path, format="PNG")
    return path


def _make_rgba_strip(path: Path, count: int = 4, cell: int = 32) -> Path:
    arr = np.zeros((cell, count * cell, 4), dtype=np.uint8)
    for i in range(count):
        arr[4 : cell - 4, i * cell + 4 : (i + 1) * cell - 4] = (240, 120 + i * 20, 60, 220)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(arr, mode="RGBA").save(path, format="PNG")
    return path


def _make_production_ready_boss(root: Path, tmp_path: Path, cid: str = "prod_boss") -> Path:
    """Create a complete 9-state boss project meeting CP-05.2 strict production export gates."""
    init_project(
        root,
        cid,
        tier="boss",
        role="boss",
        cell=(48, 48),
        pivot=(24, 44),
        state_selection=list(CANONICAL_STATE_ORDER),
    )
    can = _make_sheet(tmp_path / f"{cid}_can.png", rows=1, cols=1, cell=48)
    register_canonical_candidate(root, cid, can)
    build_identity_lock(root, cid)
    create_animation_plan(root, cid)
    state_grids = (
        ("idle", 2, 3),
        ("run", 2, 3),
        ("attack", 2, 3),
        ("cast", 2, 4),
        ("ultimate", 2, 5),
        ("hit", 1, 3),
        ("defeat", 2, 3),
        ("victory", 2, 3),
        ("awaken", 3, 4),
    )
    for st, rows, cols in state_grids:
        j = dispatch_state_job(root, cid, st)
        import_job_result(root, cid, j["job_id"], _make_sheet(tmp_path / f"{cid}_{st}.png", rows=rows, cols=cols, cell=48))
    build_project(root, cid, export_previews_flag=True)

    propose_skill_set(root, cid, tier="boss", role="boss", element="void", weapon="halberd", count=3)
    strip = _make_rgba_strip(tmp_path / f"{cid}_fx.png", count=4, cell=32)
    add_vfx_component(
        root,
        cid,
        {"effect_id": "void_wave", "kind": "vfx", "display_name": "Void Wave", "fps": 12, "frame_count": 4, "grid": [1, 4]},
        sheet_image=strip,
    )
    normalize_component_sheet(root, cid, "void_wave", grid=[1, 4])

    # Mark all 3 skills with verified art and wire void_wave
    sset = load_skill_set(root, cid)
    for sid in sset["skills"]:
        update_skill(
            root,
            cid,
            sid,
            {
                "art_status": "VERIFIED",
                "vfx_layers": [{"effect_id": "void_wave", "layer": "vfx_only", "offset": [0, 0], "start_ms": 0}],
            },
        )

    pdir = root / cid
    _make_sheet(pdir / "phases" / "phase_2" / "final_awakening.png", rows=1, cols=1, cell=48)
    _make_sheet(pdir / "phases" / "phase_2" / "transition.png", rows=2, cols=3, cell=48)
    combat_clips: dict[str, dict[str, Any]] = {}
    for st, rows, cols in (("idle", 2, 3), ("attack", 2, 3), ("cast", 2, 4), ("ultimate", 2, 5), ("hit", 1, 3), ("defeat", 2, 3)):
        rel = f"phases/phase_2/combat_{st}.png"
        _make_sheet(pdir / rel, rows=rows, cols=cols, cell=48)
        combat_clips[st] = {"sheet_path": rel, "grid": [rows, cols], "fps": 12, "loop": st == "idle", "hold": st == "defeat"}

    add_phase(
        root,
        cid,
        {
            "phase_id": "phase_1",
            "display_name": "Phase 1",
            "active_skill_ids": ["sovereign_cleave"],
            "common_skill_ids": ["void_lance"],
            "transition_vfx_ref": "void_wave",
            "next_phase_id": "phase_2",
        },
    )
    add_phase(
        root,
        cid,
        {
            "phase_id": "phase_2",
            "display_name": "Phase 2 Final Awakening",
            "active_skill_ids": ["cataclysm_ring"],
            "common_skill_ids": ["void_lance"],
            "phase_appearance_ref": "phases/phase_2/final_awakening.png",
            "transition_animation_ref": "phases/phase_2/transition.png",
            "appearance_grid": [1, 1],
            "transition_grid": [2, 3],
            "combat_clips": combat_clips,
            "next_phase_id": None,
        },
    )
    normalize_phase_sheet(root, cid, "phase_2", sheet_kind="all")
    return pdir


def test_r1_propose_boss_royal_aegis_valid_core_state(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    init_project(root, "aegis_boss", tier="boss", role="boss", state_selection=list(CANONICAL_STATE_ORDER))
    sset = propose_skill_set(root, "aegis_boss", tier="boss", role="boss", count=5)
    assert "royal_aegis" in sset["skills"]
    assert sset["skills"]["royal_aegis"]["clip_refs"]["body_state"] == "cast"
    assert sset["skills"]["royal_aegis"]["clip_refs"]["body_state"] in CANONICAL_STATE_ORDER
    val = validate_skill_set(root, "aegis_boss", strict_refs=False)
    assert not any(w["code"] == "UNKNOWN_BODY_STATE" for w in val["warnings"])
    assert not any(e["code"] == "UNKNOWN_BODY_STATE" for e in val["errors"])


def test_r1_reconcile_skill_registry_aliases_and_duplicate_detection(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    init_project(root, "alias_hero", tier="standard", role="melee", state_selection=list(CANONICAL_STATE_ORDER))
    propose_skill_set(root, "alias_hero", tier="standard", role="melee", count=2)
    update_skill(root, "alias_hero", "crescent_slash", {"aliases": ["slash_alpha"]})

    rec = reconcile_skill_registry(root, "alias_hero")
    assert rec["ok"] is True
    assert rec["canonical_count"] == 2
    assert rec["required_skill_count"] == 2
    assert rec["alias_map"] == {"slash_alpha": "crescent_slash"}
    assert rec["duplicate_alias_ids"] == []

    # Inject duplicate alias counted as distinct skill entry
    sset = load_skill_set(root, "alias_hero")
    dup = dict(sset["skills"]["crescent_slash"])
    dup["skill_id"] = "slash_alpha"
    dup["aliases"] = []
    sset["skills"]["slash_alpha"] = dup
    sset["skill_order"].append("slash_alpha")
    save_skill_set(root, "alias_hero", sset)

    rec_bad = reconcile_skill_registry(root, "alias_hero")
    assert rec_bad["ok"] is False
    assert "slash_alpha" in rec_bad["duplicate_alias_ids"]
    assert rec_bad["required_skill_count"] == 2  # Never double-counted!
    assert any(e["code"] == "DUPLICATE_ALIAS_ID" for e in rec_bad["errors"])


def test_r1_phase2_art_status_truthful_derivation(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    pdir = _make_production_ready_boss(root, tmp_path, cid="ph_boss")
    pm = load_phase_manifest(root, "ph_boss")
    assert pm["phases"]["phase_2"]["art_status"] == "PHASE_RUNTIME_VERIFIED"

    # Simulate stale manifest still claiming MISSING_ART even though normalized files exist
    pm["phases"]["phase_2"]["art_status"] = "MISSING_ART"
    save_phase_manifest(root, "ph_boss", pm)
    val = validate_phase_manifest(root, "ph_boss", strict_refs=True)
    assert val["phase_art_status"]["phase_2"] == "PHASE_RUNTIME_VERIFIED"

    # Now delete the real file -> strictly MISSING_ART
    (pdir / "phases" / "phase_2" / "final_awakening.png").unlink()
    info = resolve_phase_art_status(pdir, pm["phases"]["phase_2"])
    assert info["art_status"] == "MISSING_ART"
    val_missing = validate_phase_manifest(root, "ph_boss", strict_refs=True)
    assert val_missing["ok"] is False
    assert val_missing["phase_art_status"]["phase_2"] == "MISSING_ART"


def test_r6_production_export_clean_and_deterministic(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    _make_production_ready_boss(root, tmp_path, cid="ok_boss")

    out1 = tmp_path / "prod_out_1"
    out2 = tmp_path / "prod_out_2"
    r1 = export_unified_package(root, "ok_boss", out1, mode="production")
    r2 = export_unified_package(root, "ok_boss", out2, mode="production")

    assert r1["ok"] is True
    assert r1["mode"] == "production"
    assert r1["badge"] == "PRODUCTION_VERIFIED"
    assert r1["preview_ok"] is True
    assert r1["production_ok"] is True
    assert r1["blocker_codes"] == []
    assert r1["manifest_sha256"] == r2["manifest_sha256"]
    assert r1["checksums_sha256"] == r2["checksums_sha256"]
    assert r1["gates"]["game_integration_ready"] is False

    manifest = json.loads((out1 / "unified_manifest.json").read_text(encoding="utf-8"))
    assert manifest["badge"] == "PRODUCTION_VERIFIED"
    assert manifest["production_ok"] is True
    assert manifest["sections"]["phases"]["phase_art_status"]["phase_2"] == "PHASE_RUNTIME_VERIFIED"


def test_r6_preview_mode_allows_partial_with_badge_while_production_fails_closed(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    init_project(root, "partial_boss", tier="boss", role="boss", state_selection=["idle"])
    propose_skill_set(root, "partial_boss", tier="boss", role="boss", count=2)

    prev_out = tmp_path / "preview_out"
    prev_res = export_unified_package(root, "partial_boss", prev_out, mode="preview")
    assert prev_res["ok"] is True
    assert prev_res["preview_ok"] is True
    assert prev_res["production_ok"] is False
    assert prev_res["badge"] == "PREVIEW_ONLY"
    assert "MISSING_BODY_ART" in prev_res["blocker_codes"]
    assert (prev_out / "unified_manifest.json").is_file()

    # Pre-seed a managed known-good dir and confirm failed production export NEVER touches it
    known_good = tmp_path / "known_good"
    known_good.mkdir()
    sentinel = known_good / "keep_me.txt"
    sentinel.write_text("known-good", encoding="utf-8")
    write_managed_export_marker(known_good, "partial_boss", "unified")

    prod_res = export_unified_package(root, "partial_boss", known_good, mode="production", allow_overwrite=True)
    assert prod_res["ok"] is False
    assert prod_res["production_ok"] is False
    assert prod_res["badge"] == "BLOCKED"
    assert prod_res["wrote_output"] is False
    assert "MISSING_BODY_ART" in prod_res["blocker_codes"]
    assert "MISSING_SKILL_ART" in prod_res["blocker_codes"]
    assert sentinel.read_text(encoding="utf-8") == "known-good"

    # Unmanaged non-empty dir must be refused even with allow_overwrite=True
    unmanaged = tmp_path / "unmanaged_dir"
    unmanaged.mkdir()
    (unmanaged / "user_file.txt").write_text("do-not-touch", encoding="utf-8")
    with pytest.raises(FactoryError) as exc_u:
        export_unified_package(root, "partial_boss", unmanaged, mode="production", allow_overwrite=True)
    assert exc_u.value.code == "UNMANAGED_OUTPUT_DIR"


def test_r6_negative_matrix(tmp_path: Path) -> None:
    # 1. Missing body art page
    root1 = tmp_path / "c1"
    pdir1 = _make_production_ready_boss(root1, tmp_path / "s1", cid="neg_body")
    bm1 = json.loads((pdir1 / "builds" / "rev_001" / "manifest.json").read_text(encoding="utf-8"))
    page_rel = bm1["pages"][0]["path"] if isinstance(bm1["pages"][0], dict) else bm1["pages"][0]
    (pdir1 / "builds" / "rev_001" / page_rel).unlink()
    r = export_unified_package(root1, "neg_body", tmp_path / "o1", mode="production")
    assert not r["production_ok"] and "MISSING_BODY_ART" in r["blocker_codes"]

    # 2. Dangling VFX ref
    root2 = tmp_path / "c2"
    _make_production_ready_boss(root2, tmp_path / "s2", cid="neg_vfx")
    update_skill(root2, "neg_vfx", "sovereign_cleave", {"vfx_layers": [{"effect_id": "ghost_vfx", "layer": "vfx_only", "offset": [0, 0], "start_ms": 0}]})
    r = export_unified_package(root2, "neg_vfx", tmp_path / "o2", mode="production")
    assert not r["production_ok"] and "DANGLING_VFX_REF" in r["blocker_codes"]

    # 3. phase_2 MISSING_ART
    root3 = tmp_path / "c3"
    pdir3 = _make_production_ready_boss(root3, tmp_path / "s3", cid="neg_phase")
    (pdir3 / "phases" / "phase_2" / "final_awakening.png").unlink()
    r = export_unified_package(root3, "neg_phase", tmp_path / "o3", mode="production")
    assert not r["production_ok"] and "MISSING_PHASE_ART" in r["blocker_codes"]

    # 4. Fake receipt
    root4 = tmp_path / "c4"
    pdir4 = _make_production_ready_boss(root4, tmp_path / "s4", cid="neg_receipt")
    rec_path = pdir4 / "raw" / "fake_receipt.json"
    rec_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(rec_path, {"provider": "mock", "simulated": True, "output_sha256": "0" * 64})
    proj4 = load_project(root4, "neg_receipt")
    proj4["revisions"]["raw"]["idle"]["rev_001"]["receipt_path"] = "raw/fake_receipt.json"
    save_project(root4, proj4)
    r = export_unified_package(root4, "neg_receipt", tmp_path / "o4", mode="production")
    assert not r["production_ok"]
    assert "PLACEHOLDER_OR_FIXTURE_ART" in r["blocker_codes"]
    assert "INVALID_RECEIPT" in r["blocker_codes"]

    # 5. Alias duplicate count
    root5 = tmp_path / "c5"
    _make_production_ready_boss(root5, tmp_path / "s5", cid="neg_alias")
    update_skill(root5, "neg_alias", "sovereign_cleave", {"aliases": ["void_lance"]})
    r = export_unified_package(root5, "neg_alias", tmp_path / "o5", mode="production")
    assert not r["production_ok"] and "DUPLICATE_ALIAS_ID" in r["blocker_codes"]

    # 6. Tampered VFX sheet image / checksum mismatch
    root6 = tmp_path / "c6"
    pdir6 = _make_production_ready_boss(root6, tmp_path / "s6", cid="neg_tamper")
    reg6 = json.loads((pdir6 / "component_registry.json").read_text(encoding="utf-8"))
    vfx_rel = reg6["components"]["void_wave"]["sheet_path"]
    _make_rgba_strip(pdir6 / vfx_rel, count=2, cell=16)  # overwrite with different bytes
    r = export_unified_package(root6, "neg_tamper", tmp_path / "o6", mode="production")
    assert not r["production_ok"] and "CHECKSUM_MISMATCH" in r["blocker_codes"]

    # 7. Invalid event index & out-of-bounds atlas rect
    root7 = tmp_path / "c7"
    pdir7 = _make_production_ready_boss(root7, tmp_path / "s7", cid="neg_rect")
    mpath7 = pdir7 / "builds" / "rev_001" / "manifest.json"
    bm7 = json.loads(mpath7.read_text(encoding="utf-8"))
    bm7["states"]["idle"]["frames"][0] = [9999, 9999, 64, 64, 0]
    bm7["states"]["idle"]["events"] = [{"name": "hit", "frame": 999}]
    atomic_write_json(mpath7, bm7)
    r = export_unified_package(root7, "neg_rect", tmp_path / "o7", mode="production")
    assert not r["production_ok"]
    assert "OUT_OF_BOUNDS_ATLAS_RECT" in r["blocker_codes"]
    assert "INVALID_EVENT_INDEX" in r["blocker_codes"]

    # 8. Waiting job affecting output
    root8 = tmp_path / "c8"
    _make_production_ready_boss(root8, tmp_path / "s8", cid="neg_wait")
    dispatch_state_job(root8, "neg_wait", "idle")  # WAITING_FOR_AGENT
    r = export_unified_package(root8, "neg_wait", tmp_path / "o8", mode="production")
    assert not r["production_ok"] and "WAITING_JOBS_AFFECTING_OUTPUT" in r["blocker_codes"]

    # 9. Preview-only fixture project
    root9 = tmp_path / "c9"
    _make_production_ready_boss(root9, tmp_path / "s9", cid="neg_fixture")
    proj9 = load_project(root9, "neg_fixture")
    proj9["preview_only"] = True
    save_project(root9, proj9)
    r = export_unified_package(root9, "neg_fixture", tmp_path / "o9", mode="production")
    assert not r["production_ok"] and "PLACEHOLDER_OR_FIXTURE_ART" in r["blocker_codes"]

    # 10. Stale canonical_rev_hash on skill
    root10 = tmp_path / "c10"
    _make_production_ready_boss(root10, tmp_path / "s10", cid="neg_stale")
    ss10 = load_skill_set(root10, "neg_stale")
    ss10["skills"]["void_lance"]["canonical_rev_hash"] = "a" * 64
    save_skill_set(root10, "neg_stale", ss10)
    r = export_unified_package(root10, "neg_stale", tmp_path / "o10", mode="production")
    assert not r["production_ok"] and "STALE_CANONICAL_HASH" in r["blocker_codes"]


def test_r6_unsafe_output_dirs_and_overwrite_refusal(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    pdir = _make_production_ready_boss(root, tmp_path, cid="safe_boss")
    repo_root = find_repo_root().resolve()

    unsafe_targets: list[Path] = [
        Path(tmp_path.anchor),  # filesystem root
        Path.home(),            # user home dir
        repo_root,              # repo root
        root,                   # projects_root
        tmp_path,               # ancestor of projects_root
        pdir,                   # project_dir itself
        tmp_path / "CON",       # Windows reserved name
    ]
    for tgt in unsafe_targets:
        with pytest.raises(FactoryError) as exc_info:
            validate_safe_output_dir(tgt, projects_root=root, character_id="safe_boss", allow_overwrite=True)
        assert exc_info.value.code in ("UNSAFE_OUTPUT_DIR", "RESERVED_NAME")

    # Non-empty dir refused without allow_overwrite
    out = tmp_path / "existing_out"
    out.mkdir()
    (out / "old.txt").write_text("old", encoding="utf-8")
    with pytest.raises(FactoryError) as exc_ov:
        export_unified_package(root, "safe_boss", out, mode="production", allow_overwrite=False)
    assert exc_ov.value.code == "OVERWRITE_REFUSED"


def test_r6_interrupted_export_rolls_back_preserving_known_good(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "projects"
    _make_production_ready_boss(root, tmp_path, cid="rb_boss")

    out = tmp_path / "rb_out"
    r1 = export_unified_package(root, "rb_boss", out, mode="production")
    assert r1["ok"] is True
    orig_manifest_sha = sha256_file(out / "unified_manifest.json")

    real_replace = ue_mod._os_replace_with_retry
    calls = {"n": 0}

    def _boom_on_second(src: Path, dst: Path, **kwargs: Any) -> None:
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("Simulated power loss during atomic swap")
        real_replace(src, dst, **kwargs)

    monkeypatch.setattr(ue_mod, "_os_replace_with_retry", _boom_on_second)
    with pytest.raises(OSError, match="Simulated power loss"):
        export_unified_package(root, "rb_boss", out, mode="production", allow_overwrite=True)

    # Known-good output must be restored intact, and no staging dir left behind!
    assert (out / "unified_manifest.json").is_file()
    assert sha256_file(out / "unified_manifest.json") == orig_manifest_sha
    leftovers = [p.name for p in tmp_path.iterdir() if ".staging_" in p.name or ".backup_" in p.name]
    assert leftovers == []


def test_r6_case_collision_and_staged_checksum_mismatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scan_dir = tmp_path / "case_dir"
    scan_dir.mkdir()

    def _fake_walk(_path: Path, followlinks: bool = False):
        yield str(scan_dir), [], ["Hero.png", "hero.png"]

    monkeypatch.setattr(os, "walk", _fake_walk)
    issues = ue_mod._scan_dir_security(scan_dir, label="character")
    assert any(i["code"] == "CASE_COLLISION" for i in issues)

    # Also test staged checksum tamper detection
    monkeypatch.undo()
    stage = tmp_path / "stage_check"
    stage.mkdir()
    (stage / "a.txt").write_text("hello", encoding="utf-8")
    ue_mod._write_sha256sums(stage)
    (stage / "a.txt").write_text("tampered", encoding="utf-8")
    with pytest.raises(FactoryError) as exc_info:
        ue_mod._verify_staged_checksums(stage)
    assert exc_info.value.code == "CHECKSUM_MISMATCH"


def test_r9_minimal_runtime_package_and_cli_contract(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    _make_production_ready_boss(root, tmp_path, cid="rt_boss")

    rt_out = tmp_path / "rt_out"
    res = export_minimal_runtime_package(root, "rt_boss", rt_out, mode="production")
    assert res["ok"] is True
    assert res["package_kind"] == "minimal_runtime"
    assert res["badge"] == "PRODUCTION_VERIFIED"
    assert res["production_ok"] is True
    assert res["gates"]["game_integration_ready"] is False
    assert (rt_out / "runtime_manifest.json").is_file()
    assert (rt_out / "RUNTIME_README.md").is_file()
    assert (rt_out / "SHA256SUMS.txt").is_file()
    assert (rt_out / "asset_graph.json").is_file()
    assert (rt_out / "character" / "manifest.json").is_file()
    assert (rt_out / "skills" / "skill_set.json").is_file()
    assert (rt_out / "effects" / "component_registry.json").is_file()
    assert (rt_out / "phases" / "phase_manifest.json").is_file()

    # Strictly ZERO raw sheets, prompts, receipts, GIFs, or Python files
    all_files = [p.relative_to(rt_out).as_posix() for p in rt_out.rglob("*") if p.is_file()]
    for rel in all_files:
        low = rel.lower()
        assert not low.endswith(".py"), f"Python leaked: {rel}"
        assert not low.endswith(".gif"), f"Preview GIF leaked: {rel}"
        assert "raw/" not in low, f"Raw sheet leaked: {rel}"
        assert "receipt" not in low, f"Receipt leaked: {rel}"
        assert "prompt" not in low, f"Prompt leaked: {rel}"
        assert "preview" not in low, f"Preview artifact leaked: {rel}"

    # Verify CLI export-runtime & export-unified on incomplete fixture
    init_project(root, "inc_cli", tier="boss", role="boss", state_selection=["idle"])
    propose_skill_set(root, "inc_cli", tier="boss", role="boss", count=2)

    r_uni_prod = _run_cli(
        ["factory", "export-unified", "inc_cli", "--projects-root", str(root), "-o", str(tmp_path / "cli_up"), "--mode", "production", "--json"],
        cwd=tmp_path,
    )
    assert r_uni_prod.returncode == 1
    up_json = json.loads(r_uni_prod.stdout)
    assert up_json["production_ok"] is False
    assert "MISSING_BODY_ART" in up_json["blocker_codes"]

    r_uni_prev = _run_cli(
        ["factory", "export-unified", "inc_cli", "--projects-root", str(root), "-o", str(tmp_path / "cli_upr"), "--mode", "preview", "--json"],
        cwd=tmp_path,
    )
    assert r_uni_prev.returncode == 0
    upr_json = json.loads(r_uni_prev.stdout)
    assert upr_json["badge"] == "PREVIEW_ONLY"
    assert upr_json["preview_ok"] is True

    r_rt_prod = _run_cli(
        ["factory", "export-runtime", "inc_cli", "--projects-root", str(root), "-o", str(tmp_path / "cli_rtp"), "--mode", "production", "--json"],
        cwd=tmp_path,
    )
    assert r_rt_prod.returncode == 1
    assert json.loads(r_rt_prod.stdout)["production_ok"] is False

    r_rt_prev = _run_cli(
        ["factory", "export-runtime", "inc_cli", "--projects-root", str(root), "-o", str(tmp_path / "cli_rtpr"), "--mode", "preview", "--json"],
        cwd=tmp_path,
    )
    assert r_rt_prev.returncode == 0
    assert json.loads(r_rt_prev.stdout)["badge"] == "PREVIEW_ONLY"

    r_rt_ok = _run_cli(
        ["factory", "export-runtime", "rt_boss", "--projects-root", str(root), "-o", str(tmp_path / "cli_rt_ok"), "--mode", "production", "--json"],
        cwd=tmp_path,
    )
    assert r_rt_ok.returncode == 0
    assert json.loads(r_rt_ok.stdout)["production_ok"] is True
