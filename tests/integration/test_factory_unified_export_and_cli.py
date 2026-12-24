"""Integration tests for CP-05 R9 unified export, portable bundle v2, schemas, and new CLI commands."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from character_pixel.config import find_repo_root, sha256_file
from character_pixel.factory import (
    FactoryError,
    add_phase,
    add_vfx_component,
    build_identity_lock,
    build_project,
    create_animation_plan,
    dispatch_state_job,
    export_portable_bundle,
    export_project,
    export_unified_package,
    import_job_result,
    import_portable_bundle,
    init_project,
    normalize_component_sheet,
    propose_skill_set,
    register_canonical_candidate,
    update_skill,
    verify_portable_bundle,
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
    Image.fromarray(arr, mode="RGB").save(path, format="PNG")
    return path


def _make_rgba_strip(path: Path, count: int = 4, cell: int = 32) -> Path:
    arr = np.zeros((cell, count * cell, 4), dtype=np.uint8)
    for i in range(count):
        arr[4 : cell - 4, i * cell + 4 : (i + 1) * cell - 4] = (240, 120 + i * 20, 60, 220)
    Image.fromarray(arr, mode="RGBA").save(path, format="PNG")
    return path


def _build_unified_boss_project(root: Path, tmp_path: Path, cid: str = "unified_boss") -> dict:
    init_project(root, cid, tier="boss", role="boss", cell=(48, 48), pivot=(24, 44), state_selection=["idle"])
    can = _make_sheet(tmp_path / f"{cid}_can.png", rows=1, cols=1, cell=48)
    register_canonical_candidate(root, cid, can)
    build_identity_lock(root, cid)
    create_animation_plan(root, cid)
    j = dispatch_state_job(root, cid, "idle")
    import_job_result(root, cid, j["job_id"], _make_sheet(tmp_path / f"{cid}_idle.png", rows=2, cols=3, cell=48))
    b = build_project(root, cid, export_previews_flag=True)

    propose_skill_set(root, cid, tier="boss", role="boss", element="void", weapon="halberd", count=3)
    strip = _make_rgba_strip(tmp_path / f"{cid}_fx.png", count=4, cell=32)
    add_vfx_component(
        root,
        cid,
        {"effect_id": "void_wave", "kind": "vfx", "display_name": "Void Wave", "fps": 12, "frame_count": 4, "grid": [1, 4]},
        sheet_image=strip,
    )
    normalize_component_sheet(root, cid, "void_wave", grid=[1, 4])
    add_vfx_component(
        root,
        cid,
        {
            "effect_id": "ring_tg",
            "kind": "telegraph",
            "display_name": "Ring Telegraph",
            "fps": 10,
            "frame_count": 1,
            "telegraph": {"shape": "ring", "duration_ms": 300, "params": {"outer_radius": 60, "inner_radius": 20}},
        },
    )
    update_skill(root, cid, "sovereign_cleave", {"vfx_layers": [{"effect_id": "void_wave", "layer": "vfx_only", "offset": [0, 0], "start_ms": 0}]})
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
            "display_name": "Phase 2",
            "active_skill_ids": ["cataclysm_ring"],
            "common_skill_ids": ["void_lance"],
            "next_phase_id": None,
        },
    )
    return b


def test_cp05_schemas_are_valid_json() -> None:
    repo = find_repo_root()
    for name in (
        "skill_set.schema.json",
        "vfx_component.schema.json",
        "boss_phase.schema.json",
        "unified_export.schema.json",
        "worker_queue.schema.json",
        "portable_bundle.schema.json",
    ):
        data = json.loads((repo / "schemas" / name).read_text(encoding="utf-8"))
        assert "$schema" in data
        assert "properties" in data


def test_r9_unified_export_determinism_and_legacy_export_intact(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    _build_unified_boss_project(root, tmp_path, cid="uni_boss")

    out1 = tmp_path / "uni_out_1"
    out2 = tmp_path / "uni_out_2"
    r1 = export_unified_package(root, "uni_boss", out1)
    r2 = export_unified_package(root, "uni_boss", out2)
    assert r1["ok"] is True
    assert r1["manifest_sha256"] == r2["manifest_sha256"]
    assert r1["checksums_sha256"] == r2["checksums_sha256"]
    assert r1["gates"]["game_integration_ready"] is False
    assert r1["gates"]["BODY_VFX_ENGINE_VALIDATED"] is True
    assert r1["gates"]["BODY_VFX_REAL_ART_VALIDATED"] is True
    assert r1["gates"]["skill_graph_valid"] is True
    assert r1["gates"]["phase_dag_valid"] is True

    # Overwrite refused without flag
    with pytest.raises(FactoryError) as exc_ov:
        export_unified_package(root, "uni_boss", out1, allow_overwrite=False)
    assert exc_ov.value.code == "OVERWRITE_REFUSED"

    manifest = json.loads((out1 / "unified_manifest.json").read_text(encoding="utf-8"))
    assert manifest["gates"]["game_integration_ready"] is False
    assert manifest["sections"]["skills"]["skills_count"] == 3
    assert manifest["sections"]["effects"]["components_count"] == 2
    assert manifest["sections"]["phases"]["phases_count"] == 2
    assert len(manifest["decoded_rgba_hashes"]) >= 1
    assert (out1 / "asset_graph.json").is_file()
    assert (out1 / "SHA256SUMS.txt").is_file()

    # Legacy generic export remains 100% intact
    gen_out = tmp_path / "legacy_generic"
    gen = export_project(root, "uni_boss", target="generic", output_dir=gen_out, allow_aliases=True)
    assert gen["ok"] is True
    assert (gen_out / "manifest.json").is_file()


def test_r9_portable_bundle_v2_roundtrip_and_v1_compat(tmp_path: Path) -> None:
    root = tmp_path / "src_projects"
    _build_unified_boss_project(root, tmp_path, cid="uni_v2")
    z_v2 = tmp_path / "uni_v2.zip"

    exp_v2 = export_portable_bundle(root, "uni_v2", z_v2)
    assert exp_v2["schema_version"] == "2.0.0"
    assert exp_v2["includes_skills"] is True
    assert exp_v2["includes_effects"] is True
    assert exp_v2["includes_phases"] is True

    ver_v2 = verify_portable_bundle(z_v2)
    assert ver_v2["ok"] is True
    assert ver_v2["schema_version"] == "2.0.0"
    assert ver_v2["includes_skills"] is True
    assert ver_v2["includes_effects"] is True
    assert ver_v2["includes_phases"] is True

    dst = tmp_path / "Restored Dự án v2"
    imp_v2 = import_portable_bundle(z_v2, dst)
    assert imp_v2["ok"] is True
    assert (dst / "uni_v2" / "skill_set.json").is_file()
    assert (dst / "uni_v2" / "component_registry.json").is_file()
    assert (dst / "uni_v2" / "phase_manifest.json").is_file()
    assert sha256_file(dst / "uni_v2" / "skill_set.json") == sha256_file(root / "uni_v2" / "skill_set.json")

    # Legacy CP-04 project without unified files STILL emits 1.0.0 and verifies cleanly
    init_project(root, "legacy_v1", role="melee", cell=(48, 48), pivot=(24, 44), state_selection=["idle"])
    z_v1 = tmp_path / "legacy_v1.zip"
    exp_v1 = export_portable_bundle(root, "legacy_v1", z_v1)
    assert exp_v1["schema_version"] == "1.0.0"
    ver_v1 = verify_portable_bundle(z_v1)
    assert ver_v1["ok"] is True
    assert ver_v1["schema_version"] == "1.0.0"


def test_cp05_cli_skills_vfx_phases_export_and_worker(tmp_path: Path) -> None:
    root = tmp_path / "cli_projects"
    init_project(root, "cli_boss", tier="boss", role="boss", cell=(48, 48), pivot=(24, 44), state_selection=["idle"])
    can = _make_sheet(tmp_path / "cli_can.png", rows=1, cols=1, cell=48)
    register_canonical_candidate(root, "cli_boss", can)
    build_identity_lock(root, "cli_boss")
    create_animation_plan(root, "cli_boss")

    # skill propose / list / add / validate
    r = _run_cli(["factory", "skill", "propose", "cli_boss", "--projects-root", str(root), "--tier", "elite", "--role", "boss", "--json"], cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert len(json.loads(r.stdout)["skill_set"]["skills"]) == 3

    sk_spec = json.dumps({"skill_id": "custom_dash", "category": "dash", "display_name": "Custom Dash"})
    r = _run_cli(["factory", "skill", "add", "cli_boss", "--projects-root", str(root), "--spec", sk_spec, "--json"], cwd=tmp_path)
    assert r.returncode == 0, r.stderr

    r = _run_cli(["factory", "skill", "list", "cli_boss", "--projects-root", str(root), "--category", "dash", "--json"], cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert len(json.loads(r.stdout)["skills"]) == 1

    r = _run_cli(["factory", "skill", "validate", "cli_boss", "--projects-root", str(root), "--json"], cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["ok"] is True

    # vfx add / list / validate / compose
    fx_spec = json.dumps({
        "effect_id": "tg_cone",
        "kind": "telegraph",
        "display_name": "Cone Telegraph",
        "fps": 10,
        "frame_count": 1,
        "telegraph": {"shape": "cone", "duration_ms": 200, "params": {"radius": 40, "angle_deg": 60}},
    })
    r = _run_cli(["factory", "vfx", "add", "cli_boss", "--projects-root", str(root), "--spec", fx_spec, "--json"], cwd=tmp_path)
    assert r.returncode == 0, r.stderr

    r = _run_cli(["factory", "vfx", "list", "cli_boss", "--projects-root", str(root), "--kind", "telegraph", "--json"], cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert len(json.loads(r.stdout)["components"]) == 1

    r = _run_cli(["factory", "vfx", "validate", "cli_boss", "--projects-root", str(root), "--json"], cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    vj = json.loads(r.stdout)
    assert vj["BODY_VFX_ENGINE_VALIDATED"] is True
    assert vj["BODY_VFX_REAL_ART_VALIDATED"] is False

    r = _run_cli([
        "factory", "vfx", "compose", "cli_boss",
        "--projects-root", str(root),
        "--body-state", "idle",
        "--effect-id", "tg_cone",
        "--timestamps", "0,100",
        "--json",
    ], cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["BODY_VFX_REAL_ART_VALIDATED"] is False

    # phase add / list / validate
    ph_spec = json.dumps({
        "phase_id": "phase_1",
        "display_name": "Phase One",
        "active_skill_ids": ["sovereign_cleave"],
        "common_skill_ids": ["custom_dash"],
        "transition_vfx_ref": "tg_cone",
    })
    r = _run_cli(["factory", "phase", "add", "cli_boss", "--projects-root", str(root), "--spec", ph_spec, "--json"], cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    r = _run_cli(["factory", "phase", "list", "cli_boss", "--projects-root", str(root), "--json"], cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert len(json.loads(r.stdout)["phases"]) == 1
    r = _run_cli(["factory", "phase", "validate", "cli_boss", "--projects-root", str(root), "--strict-refs", "--json"], cwd=tmp_path)
    assert r.returncode == 0, r.stderr

    # export-unified
    uni_out = tmp_path / "cli_unified"
    r = _run_cli(["factory", "export-unified", "cli_boss", "--projects-root", str(root), "-o", str(uni_out), "--json"], cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    uj = json.loads(r.stdout)
    assert uj["ok"] is True
    assert uj["gates"]["game_integration_ready"] is False

    # worker doctor & drain honesty
    r = _run_cli(["factory", "worker", "doctor", "--projects-root", str(root), "--json"], cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    dj = json.loads(r.stdout)
    assert dj["WORKER_PROTOCOL_VALIDATED"] is True
    assert dj["AI_EXECUTOR_CONNECTED"] is False
    assert dj["DIRECT_AI_EXECUTION_AVAILABLE"] is False

    r = _run_cli(["factory", "worker", "drain", "--projects-root", str(root), "--json"], cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    drj = json.loads(r.stdout)
    assert drj["status"] == "WAITING_FOR_EXECUTOR"
    assert drj["processed"] == 0
    assert drj["overall_generation_success"] is False
