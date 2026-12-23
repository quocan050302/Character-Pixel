"""Integration tests for full offline demo build, determinism, and generic/Roblox exporters."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from character_pixel import CANONICAL_STATE_ORDER
from character_pixel.cli import main as cli_main
from character_pixel.config import sha256_file
from character_pixel.exporters import export_bundle
from character_pixel.pipeline import build_character, validate_bundle


def _verify_sha256sums(directory: Path) -> int:
    sums_path = directory / "SHA256SUMS.txt"
    assert sums_path.is_file()
    lines = [ln.strip() for ln in sums_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(lines) > 0
    for line in lines:
        digest, rel = line.split("  ", 1)
        target = directory / rel
        assert target.is_file(), f"SHA256SUMS entry missing on disk: {rel}"
        assert sha256_file(target) == digest
    return len(lines)


def test_cli_demo_builds_full_9_states_63_frames_3_pages(tmp_path: Path) -> None:
    """Offline `character-pixel demo` produces valid 9-state, 63-frame, 3-page bundle."""
    out_dir = tmp_path / "demo_out"
    rc = cli_main(["demo", "--output-dir", str(out_dir)])
    assert rc == 0

    manifest_path = out_dir / "manifest.json"
    report_path = out_dir / "build_report.json"
    assert manifest_path.is_file()
    assert report_path.is_file()

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert manifest["id"] == "gate_warden"
    assert set(manifest["states"].keys()) == set(CANONICAL_STATE_ORDER)
    assert report["built_states"] == list(CANONICAL_STATE_ORDER)
    assert sum(len(st["frames"]) for st in manifest["states"].values()) == 63

    pages = manifest["pages"]
    assert [p["path"] for p in pages] == [
        "gate_warden.png",
        "gate_warden_1.png",
        "gate_warden_2.png",
    ]
    for page in pages:
        png_path = out_dir / page["path"]
        assert png_path.is_file()
        assert sha256_file(png_path) == page["sha256"]
        with Image.open(png_path) as im:
            assert im.size == (1024, 1024)
            assert im.mode == "RGBA"

    # Previews generated for all 9 states + contact sheets
    for st_name in CANONICAL_STATE_ORDER:
        assert (out_dir / "gifs" / f"{st_name}.gif").is_file()
    assert (out_dir / "previews" / "contact_sheet.png").is_file()

    val = validate_bundle(out_dir)
    assert val.ok is True, val.errors
    assert val.summary["states_count"] == 9
    assert val.summary["total_frames"] == 63
    assert val.summary["pages_count"] == 3
    assert val.summary["total_semi_alpha_pixels"] == 0
    assert val.summary["total_residual_chroma_pixels"] == 0
    assert val.summary["edge_touch_frames"] == []


def test_repeated_builds_are_byte_and_pixel_deterministic(
    tmp_path: Path, repo_root: Path
) -> None:
    """Two independent builds produce identical manifest bytes, atlas PNG bytes, and frame pixels."""
    cfg_path = repo_root / "configs" / "gate_warden.json"
    out_a = tmp_path / "run_a"
    out_b = tmp_path / "run_b"

    build_character(cfg_path, out_a, export_preview_artifacts=False, validate_output=True)
    build_character(cfg_path, out_b, export_preview_artifacts=False, validate_output=True)

    # Exact manifest.json byte equality (zero timestamps or nondeterministic ordering)
    assert (out_a / "manifest.json").read_bytes() == (out_b / "manifest.json").read_bytes()

    # Exact atlas PNG byte equality and RGBA pixel equality
    for page_name in ("gate_warden.png", "gate_warden_1.png", "gate_warden_2.png"):
        pa = out_a / page_name
        pb = out_b / page_name
        assert pa.read_bytes() == pb.read_bytes()
        with Image.open(pa) as ia, Image.open(pb) as ib:
            assert np.array_equal(np.array(ia.convert("RGBA")), np.array(ib.convert("RGBA")))

    # Exact standalone frame PNG equality across all 63 frames
    frames_a = sorted((out_a / "frames").rglob("*.png"))
    frames_b = sorted((out_b / "frames").rglob("*.png"))
    assert len(frames_a) == 63
    assert [p.relative_to(out_a) for p in frames_a] == [p.relative_to(out_b) for p in frames_b]
    for fa, fb in zip(frames_a, frames_b):
        assert fa.read_bytes() == fb.read_bytes()


def test_generic_exporter_outputs_clean_verified_bundle(
    tmp_path: Path, demo_bundle_dir: Path
) -> None:
    """Generic exporter produces clean relative-path manifest, assets, and verified SHA256SUMS."""
    export_dir = tmp_path / "generic_export"
    res = export_bundle(demo_bundle_dir, target="generic", out_dir=export_dir)

    assert res["target"] == "generic"
    assert res["id"] == "gate_warden"
    assert res["pages"] == ["gate_warden.png", "gate_warden_1.png", "gate_warden_2.png"]
    assert len(res["states"]) == 9
    assert res["frames_copied"] == 63
    assert res["gifs_copied"] == 9

    assert _verify_sha256sums(export_dir) >= 75
    val = validate_bundle(export_dir)
    assert val.ok is True, val.errors


def test_roblox_exporter_9_state_pass_and_partial_fail_closed_vs_allow_aliases(
    tmp_path: Path,
    repo_root: Path,
    demo_bundle_dir: Path,
) -> None:
    """Roblox exporter passes 9-state bundles, fails closed on missing states, and honors allow_aliases."""
    # 1. Full 9-state bundle passes with production_ready=True
    full_rbx = tmp_path / "roblox_full"
    res_full = export_bundle(demo_bundle_dir, target="roblox", out_dir=full_rbx)

    assert res_full["target"] == "roblox"
    assert res_full["production_ready"] is True
    assert res_full["aliased_states"] == []
    assert res_full["missing_states"] == []
    assert res_full["pages"] == ["gate_warden.png", "gate_warden_1.png", "gate_warden_2.png"]
    assert (full_rbx / "gate_warden.json").is_file()
    assert (full_rbx / "catalog_mapping.json").is_file()
    assert (full_rbx / "RectsPreview.luau").is_file()
    _verify_sha256sums(full_rbx)

    catalog_full = json.loads((full_rbx / "catalog_mapping.json").read_text(encoding="utf-8"))
    assert catalog_full["production_ready"] is True
    assert set(catalog_full["states"].keys()) == set(CANONICAL_STATE_ORDER)
    assert all(st["production_ready"] is True and st["is_alias"] is False for st in catalog_full["states"].values())

    luau_full = (full_rbx / "RectsPreview.luau").read_text(encoding="utf-8")
    assert "ProductionReady = true" in luau_full
    for st_name in CANONICAL_STATE_ORDER:
        assert f"\t\t{st_name} = {{" in luau_full

    # 2. Partial 4-state bundle (--poc03-golden) FAILS CLOSED when allow_aliases=False
    partial_bundle = tmp_path / "poc03_partial"
    build_character(
        repo_root / "configs" / "gate_warden.json",
        partial_bundle,
        poc03_golden=True,
        export_preview_artifacts=False,
        validate_output=True,
    )

    partial_rbx_fail = tmp_path / "roblox_partial_fail"
    with pytest.raises(ValueError, match="Missing canonical Roblox states"):
        export_bundle(partial_bundle, target="roblox", out_dir=partial_rbx_fail, allow_aliases=False)

    # CLI also returns non-zero without --allow-aliases
    rc_fail = cli_main(
        ["export", str(partial_bundle), "--target", "roblox", "-o", str(partial_rbx_fail)]
    )
    assert rc_fail != 0

    # 3. Partial 4-state bundle SUCCEEDS with explicit allow_aliases=True and marks non-production
    partial_rbx_alias = tmp_path / "roblox_partial_alias"
    res_alias = export_bundle(
        partial_bundle,
        target="roblox",
        out_dir=partial_rbx_alias,
        allow_aliases=True,
    )
    assert res_alias["production_ready"] is False
    expected_missing = ["run", "cast", "ultimate", "victory", "awaken"]
    assert res_alias["missing_states"] == expected_missing
    assert res_alias["aliased_states"] == expected_missing
    _verify_sha256sums(partial_rbx_alias)

    pack_alias = json.loads((partial_rbx_alias / "gate_warden.json").read_text(encoding="utf-8"))
    cat_alias = json.loads((partial_rbx_alias / "catalog_mapping.json").read_text(encoding="utf-8"))
    assert cat_alias["production_ready"] is False
    for st_name in expected_missing:
        assert pack_alias["states"][st_name]["is_alias"] is True
        assert pack_alias["states"][st_name]["production_ready"] is False
        assert pack_alias["states"][st_name]["alias_of"] in ("idle", "attack", "hit", "defeat")
        assert cat_alias["states"][st_name]["is_alias"] is True
        assert cat_alias["states"][st_name]["production_ready"] is False

    luau_alias = (partial_rbx_alias / "RectsPreview.luau").read_text(encoding="utf-8")
    assert "ProductionReady = false" in luau_alias
    assert "isAlias = true" in luau_alias
