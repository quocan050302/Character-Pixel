"""Cross-platform operations, path hygiene, CRLF, and cross-OS comparator tests."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPARATOR = REPO_ROOT / "scripts" / "compare_cross_os.py"


def _make_sample_bundle(bundle_dir: Path, color: tuple[int, int, int, int] = (255, 0, 0, 255), compress_level: int = 6) -> Path:
    bundle_dir.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGBA", (32, 32), color)
    img.save(bundle_dir / "page_0.png", format="PNG", compress_level=compress_level)
    manifest = {
        "schema_version": "1.0.0",
        "character_id": "test_unit",
        "cell_size": [32, 32],
        "pivot": [16, 30],
        "pages": [{"index": 0, "file": "page_0.png", "size": [32, 32]}],
        "states": {
            "idle": {
                "frames": [
                    {"index": 0, "page": 0, "rect": [0, 0, 32, 32], "duration_ms": 100}
                ]
            }
        },
    }
    manifest_path = bundle_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest_path


def test_paths_with_spaces_and_non_ascii(tmp_path: Path) -> None:
    bundle_dir = tmp_path / "dir with spaces" / "nhân vật_01"
    _make_sample_bundle(bundle_dir)
    out_json = tmp_path / "out dir" / "hashes café.json"
    proc = subprocess.run(
        [sys.executable, str(COMPARATOR), "--dump-hashes", str(bundle_dir), str(out_json)],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert out_json.is_file()
    data = json.loads(out_json.read_text(encoding="utf-8"))
    assert "page_0.png" in data["pages"]


def test_crlf_json_config_loads(tmp_path: Path) -> None:
    from character_pixel.config import load_build_config

    src_cfg = REPO_ROOT / "configs" / "gate_warden.json"
    cfg_path = tmp_path / "crlf_gate_warden.json"
    crlf = src_cfg.read_text(encoding="utf-8").replace("\n", "\r\n")
    cfg_path.write_bytes(crlf.encode("utf-8"))
    cfg = load_build_config(cfg_path)
    assert cfg.id == "gate_warden"
    assert len(cfg.states) == 9


def test_relative_safe_posix_paths_only() -> None:
    golden_manifest = REPO_ROOT / "assets" / "approved" / "gate_warden" / "manifest.json"
    data = json.loads(golden_manifest.read_text(encoding="utf-8"))
    pages = data.get("pages", [])
    assert pages, "Expected at least one page in golden manifest"
    for page in pages:
        rel = page.get("path") or page.get("file", "")
        assert rel, f"Empty page path in manifest: {page}"
        assert "\\" not in rel, f"Backslash path in manifest: {rel}"
        assert not rel.startswith("/"), f"Absolute POSIX path in manifest: {rel}"
        assert ".." not in rel.split("/"), f"Parent traversal in manifest: {rel}"


def test_duplicate_casing_detection() -> None:
    for rel_path in ("configs/gate_warden.json", "assets/approved/gate_warden/manifest.json"):
        data = json.loads((REPO_ROOT / rel_path).read_text(encoding="utf-8"))
        state_keys = list(data.get("states", {}).keys())
        lowered = [k.lower() for k in state_keys]
        duplicates = sorted({k for k in lowered if lowered.count(k) > 1})
        assert not duplicates, f"Case-insensitive duplicate states in {rel_path}: {duplicates}"


def test_cli_validate_paths_with_spaces_and_non_ascii(tmp_path: Path) -> None:
    import shutil

    src_dir = REPO_ROOT / "assets" / "approved" / "gate_warden"
    dst_dir = tmp_path / "bundle with spaces" / "nhân vật"
    shutil.copytree(src_dir, dst_dir)
    proc = subprocess.run(
        [sys.executable, "-m", "character_pixel", "validate", str(dst_dir / "manifest.json")],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout


def test_cross_os_comparator_distinguishes_png_compression_from_rgba_diff(tmp_path: Path) -> None:
    ev_root = tmp_path / "evidence"
    job_a = ev_root / "ci-evidence-windows-latest-py3.12"
    job_b = ev_root / "ci-evidence-macos-latest-py3.12"
    job_c = ev_root / "ci-evidence-bad-pixels"

    bundle_a = tmp_path / "bundle_a"
    bundle_b = tmp_path / "bundle_b"
    bundle_c = tmp_path / "bundle_c"
    _make_sample_bundle(bundle_a, color=(10, 20, 30, 255), compress_level=1)
    _make_sample_bundle(bundle_b, color=(10, 20, 30, 255), compress_level=9)
    _make_sample_bundle(bundle_c, color=(99, 20, 30, 255), compress_level=9)

    for b, j in [(bundle_a, job_a), (bundle_b, job_b)]:
        p = subprocess.run(
            [sys.executable, str(COMPARATOR), "--dump-hashes", str(b), str(j / "atlas_pixel_hashes.json")],
            capture_output=True,
            text=True,
        )
        assert p.returncode == 0, p.stderr

    # Same decoded RGBA, different PNG compression -> must PASS with warning
    report_ok = tmp_path / "report_ok.json"
    p_ok = subprocess.run(
        [sys.executable, str(COMPARATOR), "--compare", str(ev_root), "--report", str(report_ok)],
        capture_output=True,
        text=True,
    )
    assert p_ok.returncode == 0, p_ok.stderr
    rep_ok = json.loads(report_ok.read_text(encoding="utf-8"))
    assert rep_ok["ok"] is True
    assert rep_ok["warning_count"] >= 1

    # Add a bundle with altered RGBA pixels -> must FAIL
    p_c = subprocess.run(
        [sys.executable, str(COMPARATOR), "--dump-hashes", str(bundle_c), str(job_c / "atlas_pixel_hashes.json")],
        capture_output=True,
        text=True,
    )
    assert p_c.returncode == 0, p_c.stderr

    report_fail = tmp_path / "report_fail.json"
    p_fail = subprocess.run(
        [sys.executable, str(COMPARATOR), "--compare", str(ev_root), "--report", str(report_fail)],
        capture_output=True,
        text=True,
    )
    assert p_fail.returncode == 1
    rep_fail = json.loads(report_fail.read_text(encoding="utf-8"))
    assert rep_fail["ok"] is False
    assert rep_fail["error_count"] >= 1
