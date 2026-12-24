"""End-to-end integration test for Character Factory CLI & pipeline using synthetic fixtures."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image

from character_pixel.config import find_repo_root, sha256_file
from character_pixel.factory import load_project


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


def _synth_sprite(path: Path, rows: int, cols: int, cell: int = 48, fmt: str = "PNG") -> Path:
    img = Image.new("RGB", (cols * cell, rows * cell), (0, 255, 0))
    arr = np.array(img, dtype=np.uint8)
    for r in range(rows):
        for c in range(cols):
            idx = r * cols + c
            x0, y0 = c * cell + 10, r * cell + 10
            x1, y1 = c * cell + cell - 10, r * cell + cell - 6
            arr[y0:y1, x0:x1] = (70 + idx * 12, 110 + (idx * 7) % 100, 210)
    Image.fromarray(arr, mode="RGB").save(path, format=fmt)
    return path


def test_factory_cli_e2e_synthetic_character(tmp_path: Path) -> None:
    projects_root = tmp_path / "projects"
    batch_dir = tmp_path / "batch"
    ref_img = _synth_sprite(tmp_path / "ref.png", rows=1, cols=1, cell=64)
    can_img = _synth_sprite(tmp_path / "can.png", rows=1, cols=1, cell=64)

    # 1. init with reference + canonical + selected states (fast E2E)
    r_init = _run_cli(
        [
            "factory", "init", "synth_paladin",
            "--projects-root", str(projects_root),
            "--tier", "standard",
            "--profile", "apl_legacy_9state",
            "--cell", "64x64",
            "--pivot", "32,60",
            "--states", "idle,hit",
            "--reference", str(ref_img),
            "--canonical", str(can_img),
            "--json",
        ],
        cwd=tmp_path,
    )
    assert r_init.returncode == 0, r_init.stderr
    init_data = json.loads(r_init.stdout)
    assert init_data["ok"] is True
    assert init_data["project"]["game_integration_ready"] is False

    # 2. status honestly reports direct_ai_execution_available=False
    r_stat = _run_cli(["factory", "status", "synth_paladin", "--projects-root", str(projects_root), "--json"], cwd=tmp_path)
    assert r_stat.returncode == 0, r_stat.stderr
    stat_data = json.loads(r_stat.stdout)
    assert stat_data["providers"]["direct_ai_execution_available"] is False

    # 3. generate emits WAITING_FOR_AGENT job requests (never fakes AI)
    r_gen = _run_cli(["factory", "generate", "synth_paladin", "--projects-root", str(projects_root), "--json"], cwd=tmp_path)
    assert r_gen.returncode == 0, r_gen.stderr
    gen_data = json.loads(r_gen.stdout)
    assert gen_data["jobs_count"] == 2
    assert all(j["status"] == "WAITING_FOR_AGENT" for j in gen_data["jobs"])

    # 4. import-result with synthetic PNG & JPEG sheets
    jobs_by_state = {j["state"]: j["job_id"] for j in gen_data["jobs"]}
    idle_sheet = _synth_sprite(tmp_path / "idle.jpg", rows=2, cols=3, cell=48, fmt="JPEG")
    hit_sheet = _synth_sprite(tmp_path / "hit.png", rows=1, cols=3, cell=48, fmt="PNG")

    r_imp1 = _run_cli(
        [
            "factory", "import-result", "synth_paladin",
            "--projects-root", str(projects_root),
            "--job-id", jobs_by_state["idle"],
            "--image", str(idle_sheet),
            "--sha256", sha256_file(idle_sheet),
            "--json",
        ],
        cwd=tmp_path,
    )
    assert r_imp1.returncode == 0, r_imp1.stderr
    assert json.loads(r_imp1.stdout)["receipt"]["output_format"] == "JPEG"

    r_imp2 = _run_cli(
        [
            "factory", "import-result", "synth_paladin",
            "--projects-root", str(projects_root),
            "--job-id", jobs_by_state["hit"],
            "--image", str(hit_sheet),
            "--sha256", sha256_file(hit_sheet),
            "--json",
        ],
        cwd=tmp_path,
    )
    assert r_imp2.returncode == 0, r_imp2.stderr

    # 5. review --qc & --approve-canonical
    r_rev = _run_cli(
        [
            "factory", "review", "synth_paladin",
            "--projects-root", str(projects_root),
            "--qc", "--approve-canonical",
            "--json",
        ],
        cwd=tmp_path,
    )
    assert r_rev.returncode == 0, r_rev.stderr

    # 6. build rev_001 -> verify decoupled gates & game_integration_ready=False
    r_bld = _run_cli(
        [
            "factory", "build", "synth_paladin",
            "--projects-root", str(projects_root),
            "--json",
        ],
        cwd=tmp_path,
    )
    assert r_bld.returncode == 0, r_bld.stderr
    bld_data = json.loads(r_bld.stdout)
    assert bld_data["build_rev"] == "rev_001"
    assert bld_data["total_frames"] == 9
    assert bld_data["gates"]["technical_pass"] is True
    assert bld_data["gates"]["game_integration_ready"] is False

    # 7. export generic (allow_aliases since only 2/9 states built in fast test)
    r_exp = _run_cli(
        [
            "factory", "export", "synth_paladin",
            "--projects-root", str(projects_root),
            "--target", "generic",
            "-o", str(tmp_path / "exp_generic"),
            "--allow-aliases",
            "--json",
        ],
        cwd=tmp_path,
    )
    assert r_exp.returncode == 0, r_exp.stderr
    assert (tmp_path / "exp_generic").is_dir()

    # 8. batch create + pause + resume
    r_bat_init = _run_cli(
        [
            "factory", "batch",
            "--projects-root", str(projects_root),
            "--batch-dir", str(batch_dir),
            "--characters", "synth_paladin",
            "--json",
        ],
        cwd=tmp_path,
    )
    assert r_bat_init.returncode == 0, r_bat_init.stderr
    r_pause = _run_cli(["factory", "batch", "--batch-dir", str(batch_dir), "--pause", "--json"], cwd=tmp_path)
    assert r_pause.returncode == 0, r_pause.stderr
    r_res = _run_cli(
        ["factory", "resume", "--projects-root", str(projects_root), "--batch-dir", str(batch_dir), "--json"],
        cwd=tmp_path,
    )
    assert r_res.returncode == 0, r_res.stderr
    assert json.loads(r_res.stdout)["batch"]["status"] == "GENERATED"

    # 9. build rev_002 then rollback to rev_001
    r_bld2 = _run_cli(["factory", "build", "synth_paladin", "--projects-root", str(projects_root), "--json"], cwd=tmp_path)
    assert r_bld2.returncode == 0, r_bld2.stderr
    assert json.loads(r_bld2.stdout)["build_rev"] == "rev_002"

    r_rb = _run_cli(
        ["factory", "rollback", "synth_paladin", "--projects-root", str(projects_root), "--build-rev", "rev_001", "--json"],
        cwd=tmp_path,
    )
    assert r_rb.returncode == 0, r_rb.stderr
    assert load_project(projects_root, "synth_paladin")["current_build_rev"] == "rev_001"
