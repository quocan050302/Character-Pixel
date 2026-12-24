"""Integration tests for CP-04 R9 (portable bundles, fail-closed attacks, Unicode/space rebuild) & worker CLI."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from character_pixel.config import find_repo_root, sha256_file
from character_pixel.factory import (
    FactoryError,
    build_identity_lock,
    build_project,
    create_animation_plan,
    dispatch_state_job,
    export_portable_bundle,
    import_job_result,
    import_portable_bundle,
    init_project,
    register_canonical_candidate,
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
            arr[r * cell + 8 : r * cell + cell - 4, c * cell + 10 : c * cell + cell - 10] = (
                70 + idx * 15,
                120 + (idx * 8) % 90,
                215,
            )
    Image.fromarray(arr, mode="RGB").save(path, format="PNG")
    return path


def _build_sample_project(root: Path, tmp_path: Path, cid: str = "bundle_hero") -> dict:
    init_project(root, cid, role="ranged_archer", cell=(48, 48), pivot=(24, 44), state_selection=["idle"])
    can = _make_sheet(tmp_path / f"{cid}_can.png", rows=1, cols=1, cell=48)
    register_canonical_candidate(root, cid, can)
    build_identity_lock(root, cid)
    create_animation_plan(root, cid)
    job = dispatch_state_job(root, cid, "idle")
    idle = _make_sheet(tmp_path / f"{cid}_idle.png", rows=2, cols=3, cell=48)
    import_job_result(root, cid, job["job_id"], idle)
    return build_project(root, cid, export_previews_flag=False)


def test_portable_bundle_roundtrip_unicode_spaces_and_identical_rebuild(tmp_path: Path) -> None:
    src_root = tmp_path / "src_projects"
    orig_build = _build_sample_project(src_root, tmp_path, cid="bundle_hero")
    bundle_zip = tmp_path / "bundle_hero_portable.zip"

    exp = export_portable_bundle(src_root, "bundle_hero", bundle_zip)
    assert exp["ok"] is True
    assert bundle_zip.is_file()

    # Overwrite refused without flag
    with pytest.raises(FactoryError) as exc_ov:
        export_portable_bundle(src_root, "bundle_hero", bundle_zip, allow_overwrite=False)
    assert exc_ov.value.code == "OVERWRITE_REFUSED"

    ver = verify_portable_bundle(bundle_zip)
    assert ver["ok"] is True
    assert ver["character_id"] == "bundle_hero"
    assert ver["game_integration_ready"] is False

    # Restore into path containing spaces and Unicode characters
    dst_root = tmp_path / "Dự án 测试 space"
    imp = import_portable_bundle(bundle_zip, dst_root)
    assert imp["ok"] is True
    assert imp["character_id"] == "bundle_hero"

    # Unapproved overwrite refused on import too
    with pytest.raises(FactoryError) as exc_imp_ov:
        import_portable_bundle(bundle_zip, dst_root, allow_overwrite=False)
    assert exc_imp_ov.value.code == "OVERWRITE_REFUSED"

    # W3: clean JSON files (no redaction needed) must remain byte-for-byte identical
    assert sha256_file(dst_root / "bundle_hero" / "project.json") == sha256_file(src_root / "bundle_hero" / "project.json")

    # Offline rebuild from restored project must match RGBA SHA-256 byte-for-byte!
    rebuilt = build_project(dst_root, "bundle_hero", export_previews_flag=False)
    assert rebuilt["bundle_rgba_sha256"] == orig_build["bundle_rgba_sha256"]
    assert rebuilt["atlas_roundtrip"]["ok"] is True


@pytest.mark.parametrize(
    "bad_entry,expected_codes",
    [
        ("../escape.txt", {"PATH_ESCAPE"}),
        ("project/CON/file.png", {"RESERVED_NAME"}),
        ("project/file.png:ads", {"INVALID_PATH"}),
    ],
)
def test_portable_bundle_rejects_malicious_paths(
    tmp_path: Path, bad_entry: str, expected_codes: set[str]
) -> None:
    zpath = tmp_path / "evil.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr(bad_entry, b"boom")
    with pytest.raises(FactoryError) as exc_info:
        verify_portable_bundle(zpath)
    assert exc_info.value.code in expected_codes


def test_portable_bundle_rejects_symlink_case_collision_and_checksum_mismatch(tmp_path: Path) -> None:
    # Symlink entry
    sym_zip = tmp_path / "symlink.zip"
    with zipfile.ZipFile(sym_zip, "w") as zf:
        zi = zipfile.ZipInfo("project/link.png")
        zi.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(zi, "/etc/passwd")
    with pytest.raises(FactoryError) as e_sym:
        verify_portable_bundle(sym_zip)
    assert e_sym.value.code == "SYMLINK_REJECTED"

    # Case collision
    case_zip = tmp_path / "case.zip"
    with zipfile.ZipFile(case_zip, "w") as zf:
        zf.writestr("project/Sheet.png", b"a")
        zf.writestr("project/sheet.png", b"b")
    with pytest.raises(FactoryError) as e_case:
        verify_portable_bundle(case_zip)
    assert e_case.value.code == "CASE_COLLISION"

    # Checksum mismatch (tamper valid bundle)
    src_root = tmp_path / "src_p"
    _build_sample_project(src_root, tmp_path, cid="tamper_hero")
    good_zip = tmp_path / "good.zip"
    export_portable_bundle(src_root, "tamper_hero", good_zip)
    bad_zip = tmp_path / "tampered.zip"
    with zipfile.ZipFile(good_zip, "r") as zin, zipfile.ZipFile(bad_zip, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "project/project.json":
                data = data + b" "
            zout.writestr(item, data)
    with pytest.raises(FactoryError) as e_sha:
        verify_portable_bundle(bad_zip)
    assert e_sha.value.code == "SHA256_MISMATCH"


def test_cli_worker_and_bundle_end_to_end(tmp_path: Path) -> None:
    root = tmp_path / "cli_projects"
    init_project(root, "cli_bot", role="melee", cell=(48, 48), pivot=(24, 44), state_selection=["idle"])
    can = _make_sheet(tmp_path / "cli_can.png", rows=1, cols=1, cell=48)
    register_canonical_candidate(root, "cli_bot", can)
    build_identity_lock(root, "cli_bot")
    create_animation_plan(root, "cli_bot")
    job = dispatch_state_job(root, "cli_bot", "idle")
    sheet = _make_sheet(tmp_path / "cli_idle.png", rows=2, cols=3, cell=48)

    # worker doctor
    r_doc = _run_cli(["factory", "worker", "doctor", "--projects-root", str(root), "--json"], cwd=tmp_path)
    assert r_doc.returncode == 0, r_doc.stderr
    doc = json.loads(r_doc.stdout)
    assert doc["OFFLINE_BUILD_AVAILABLE"] is True
    assert doc["AGENT_AUTOMATED_AVAILABLE"] is True
    assert doc["DIRECT_AI_EXECUTION_AVAILABLE"] is False

    # worker claim
    r_clm = _run_cli(
        ["factory", "worker", "claim", "--projects-root", str(root), "--worker-id", "cli_w", "--json"],
        cwd=tmp_path,
    )
    assert r_clm.returncode == 0, r_clm.stderr
    clm = json.loads(r_clm.stdout)
    assert clm["claimed"] is True
    token = clm["lease_token"]

    # worker complete
    r_cmp = _run_cli(
        [
            "factory", "worker", "complete",
            "--projects-root", str(root),
            "--job-id", job["job_id"],
            "--image", str(sheet),
            "--worker-id", "cli_w",
            "--lease-token", token,
            "--sha256", sha256_file(sheet),
            "--json",
        ],
        cwd=tmp_path,
    )
    assert r_cmp.returncode == 0, r_cmp.stderr
    assert json.loads(r_cmp.stdout)["worker_status"] in ("review_ready", "repair_needed")

    # worker drain dry-run
    r_drn = _run_cli(
        ["factory", "worker", "drain", "--projects-root", str(root), "--dry-run", "--json"],
        cwd=tmp_path,
    )
    assert r_drn.returncode == 0, r_drn.stderr
    assert json.loads(r_drn.stdout)["DIRECT_AI_EXECUTION_AVAILABLE"] is False

    # bundle export -> verify -> import
    bzip = tmp_path / "cli_bot.zip"
    r_exp = _run_cli(
        ["factory", "bundle", "export", "cli_bot", "--projects-root", str(root), "-o", str(bzip), "--json"],
        cwd=tmp_path,
    )
    assert r_exp.returncode == 0, r_exp.stderr
    r_ver = _run_cli(["factory", "bundle", "verify", str(bzip), "--json"], cwd=tmp_path)
    assert r_ver.returncode == 0, r_ver.stderr
    assert json.loads(r_ver.stdout)["ok"] is True

    restore_root = tmp_path / "Restored Space Dự án"
    r_imp = _run_cli(
        ["factory", "bundle", "import", str(bzip), "--projects-root", str(restore_root), "--json"],
        cwd=tmp_path,
    )
    assert r_imp.returncode == 0, r_imp.stderr
    assert json.loads(r_imp.stdout)["character_id"] == "cli_bot"
