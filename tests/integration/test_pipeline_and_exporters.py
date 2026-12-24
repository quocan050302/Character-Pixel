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
    """Roblox exporter decouples fail-closed gates, rejects missing states unless allowed, and marks aliases non-prod."""
    # 1. Full 9-state bundle WITHOUT owner approval -> technical PASS, production_ready FALSE (fail-closed!)
    full_rbx = tmp_path / "roblox_full"
    res_full = export_bundle(demo_bundle_dir, target="roblox", out_dir=full_rbx)

    assert res_full["target"] == "roblox"
    assert res_full["technical_export_valid"] is True
    assert res_full["contract_compatible"] is True
    assert res_full["owner_approved"] is False
    assert res_full["production_ready"] is False
    assert res_full["aliased_states"] == []
    assert res_full["missing_states"] == []
    assert res_full["profile"] == "apl_legacy_9state"
    assert res_full["pages"] == ["gate_warden.png", "gate_warden_1.png", "gate_warden_2.png"]
    assert (full_rbx / "gate_warden.json").is_file()
    assert (full_rbx / "catalog_mapping.json").is_file()
    assert (full_rbx / "RectsPreview.luau").is_file()
    _verify_sha256sums(full_rbx)

    catalog_full = json.loads((full_rbx / "catalog_mapping.json").read_text(encoding="utf-8"))
    assert catalog_full["technical_export_valid"] is True
    assert catalog_full["contract_compatible"] is True
    assert catalog_full["owner_approved"] is False
    assert catalog_full["production_ready"] is False
    assert set(catalog_full["states"].keys()) == set(CANONICAL_STATE_ORDER)
    assert all(st["production_ready"] is False and st["is_alias"] is False for st in catalog_full["states"].values())

    luau_full = (full_rbx / "RectsPreview.luau").read_text(encoding="utf-8")
    assert "TechnicalExportValid = true" in luau_full
    assert "ContractCompatible = true" in luau_full
    assert "OwnerApproved = false" in luau_full
    assert "ProductionReady = false" in luau_full
    for st_name in CANONICAL_STATE_ORDER:
        assert f"\t\t{st_name} = {{" in luau_full

    # 1b. Unapproved overwrite MUST be rejected
    with pytest.raises(FileExistsError, match="Refusing to overwrite"):
        export_bundle(demo_bundle_dir, target="roblox", out_dir=full_rbx)

    # 1c. With explicit owner_approved=True on a VFX-flagged bundle -> production_ready STILL False!
    # (Gate Warden ultimate has vfx_separation_required=True in R1.)
    full_rbx_owner = tmp_path / "roblox_full_owner"
    res_owner = export_bundle(
        demo_bundle_dir,
        target="roblox",
        out_dir=full_rbx_owner,
        owner_approved=True,
    )
    assert res_owner["owner_approved"] is True
    assert res_owner["contract_compatible"] is True
    assert res_owner["production_ready"] is False
    assert "vfx_separation_required" in res_owner["gates"]["block_reasons"]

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
    assert res_alias["contract_compatible"] is False
    assert res_alias["unsupported_for_production"] is True
    expected_missing = ["run", "cast", "ultimate", "victory", "awaken"]
    assert res_alias["missing_states"] == expected_missing
    assert res_alias["aliased_states"] == expected_missing
    _verify_sha256sums(partial_rbx_alias)

    pack_alias = json.loads((partial_rbx_alias / "gate_warden.json").read_text(encoding="utf-8"))
    cat_alias = json.loads((partial_rbx_alias / "catalog_mapping.json").read_text(encoding="utf-8"))
    assert cat_alias["production_ready"] is False
    assert cat_alias["unsupported_for_production"] is True
    for st_name in expected_missing:
        assert pack_alias["states"][st_name]["is_alias"] is True
        assert pack_alias["states"][st_name]["production_ready"] is False
        assert pack_alias["states"][st_name]["alias_of"] in ("idle", "attack", "hit", "defeat")
        assert cat_alias["states"][st_name]["is_alias"] is True
        assert cat_alias["states"][st_name]["production_ready"] is False

    luau_alias = (partial_rbx_alias / "RectsPreview.luau").read_text(encoding="utf-8")
    assert "ProductionReady = false" in luau_alias
    assert "isAlias = true" in luau_alias


def test_versioned_profiles_authoring_legacy_and_a85_candidate(tmp_path: Path) -> None:
    """Verify config-driven profiles: authoring_highres, apl_legacy_9state, and apl_a85_candidate."""
    from character_pixel.pipeline.atlas_pack import pack_atlas
    from character_pixel.pipeline.profiles import check_manifest_against_profile, load_profile
    from tests.conftest import make_sprite_cell

    # Load all 3 profiles from configs/profiles/
    p_auth = load_profile("authoring_highres")
    p_leg = load_profile("apl_legacy_9state")
    p_a85 = load_profile("apl_a85_candidate")
    assert p_auth.allowed_cell_sizes == (160, 192, 256)
    assert p_auth.immutable_authoring is True
    assert p_leg.row_order == CANONICAL_STATE_ORDER
    assert p_leg.total_frames == 63
    assert p_a85.tier_cell_sizes == {"standard": (48,), "elite": (64, 80), "boss": (160,)}
    assert p_a85.runtime_contract_status == "BLOCKED_RUNTIME_CONTRACT"

    # Build a clean synthetic 9-state bundle WITHOUT VFX blocks -> owner_approved=True unlocks production_ready!
    clean_bundle = tmp_path / "clean_9state"
    state_frames = {}
    state_meta = {}
    for st_name in CANONICAL_STATE_ORDER:
        spec = p_leg.states[st_name]
        state_frames[st_name] = [
            make_sprite_cell(cell_w=192, cell_h=192, body_w=100, body_h=120, vfx_color=None, true_alpha=True, foot_margin=8, tag_seed=i)
            for i in range(spec["frames"])
        ]
        state_meta[st_name] = {
            "fps": spec["fps"],
            "loop": spec["loop"],
            "hold": spec["hold"],
            "events": [{"name": "hit", "frame": 1}] if st_name == "attack" else [],
        }
    pack_res = pack_atlas(
        character_id="synth_unit",
        state_frames=state_frames,
        state_meta=state_meta,
        tier="elite",
        cell=(192, 192),
        pivot=(96, 184),
        source_lineage={"origin": "synthetic_test", "inputs": []},
        license_info="MIT",
        output_dir=clean_bundle,
    )

    # authoring_highres accepts 192 elite
    assert check_manifest_against_profile(pack_res.manifest, p_auth)["contract_compatible"] is True
    # apl_legacy_9state accepts exact 9-state 63f bundle
    assert check_manifest_against_profile(pack_res.manifest, p_leg)["contract_compatible"] is True

    # Fail-closed without owner_approved; True only WITH owner_approved
    out_no_owner = tmp_path / "exp_no_owner"
    r1 = export_bundle(clean_bundle, target="roblox", out_dir=out_no_owner, profile="apl_legacy_9state")
    assert r1["contract_compatible"] is True
    assert r1["owner_approved"] is False
    assert r1["production_ready"] is False

    out_with_owner = tmp_path / "exp_with_owner"
    r2 = export_bundle(
        clean_bundle,
        target="roblox",
        out_dir=out_with_owner,
        profile="apl_legacy_9state",
        owner_approved=True,
        identity={
            "character_id": "synth_unit",
            "content_id": "cnt_synth_01",
            "ast_art_id": "AST-SYNTH-01",
            "sprite_key": "synth_key",
            "entity_id": "ent_synth_01",
            "filename_stem": "synth_unit_export",
        },
    )
    assert r2["production_ready"] is True
    assert r2["pages"] == ["synth_unit_export.png", "synth_unit_export_1.png", "synth_unit_export_2.png"]
    assert r2["identity"]["ast_art_id"] == "AST-SYNTH-01"

    # Silent event clamp MUST be rejected on apl_legacy_9state
    bad_ev_bundle = tmp_path / "bad_ev_bundle"
    import shutil
    shutil.copytree(clean_bundle, bad_ev_bundle)
    bad_man = json.loads((bad_ev_bundle / "manifest.json").read_text(encoding="utf-8"))
    bad_man["states"]["attack"]["events"] = [{"name": "hit", "frame": 99}]
    (bad_ev_bundle / "manifest.json").write_text(json.dumps(bad_man), encoding="utf-8")

    with pytest.raises(ValueError, match="silent event clamping is forbidden"):
        export_bundle(bad_ev_bundle, target="roblox", out_dir=tmp_path / "clamp_fail")

    # Explicit preview_policy="clamp_events" allowed ONLY as non-production preview
    res_clamp = export_bundle(
        bad_ev_bundle,
        target="roblox",
        out_dir=tmp_path / "clamp_preview",
        preview_policy="clamp_events",
    )
    assert res_clamp["production_ready"] is False
    assert res_clamp["contract_compatible"] is False
    assert res_clamp["unsupported_for_production"] is True

    # A8.5 candidate role-state bundle: marked BLOCKED_RUNTIME_CONTRACT, NEVER fake-aliased
    a85_bundle = tmp_path / "a85_elite"
    a85_frames = {
        s: [make_sprite_cell(cell_w=64, cell_h=64, body_w=36, body_h=44, vfx_color=None, true_alpha=True, foot_margin=4, tag_seed=i) for i in range(2)]
        for s in p_a85.tier_role_states["elite"]
    }
    a85_meta = {s: {"fps": 10, "loop": s in ("idle", "move", "shield"), "hold": s == "defeat", "events": []} for s in a85_frames}
    a85_pack = pack_atlas(
        character_id="elite_sentinel",
        state_frames=a85_frames,
        state_meta=a85_meta,
        tier="elite",
        cell=(64, 64),
        pivot=(32, 60),
        source_lineage={"origin": "synthetic_test", "inputs": []},
        license_info="MIT",
        output_dir=a85_bundle,
        state_order=p_a85.tier_role_states["elite"],
    )
    chk_a85 = check_manifest_against_profile(a85_pack.manifest, p_a85)
    assert chk_a85["runtime_contract_status"] == "BLOCKED_RUNTIME_CONTRACT"
    assert chk_a85["contract_compatible"] is False
    assert chk_a85["unsupported_for_production"] is True

    # Refuses fake-aliasing A8.5 role states into legacy 9-row catalog
    with pytest.raises(ValueError, match="fake-alias"):
        export_bundle(
            a85_bundle,
            target="roblox",
            out_dir=tmp_path / "a85_fake_alias",
            profile="apl_a85_candidate",
            allow_aliases=True,
        )

    # Exports cleanly with BLOCKED_RUNTIME_CONTRACT and production_ready=False even with owner_approved=True
    res_a85 = export_bundle(
        a85_bundle,
        target="roblox",
        out_dir=tmp_path / "a85_export",
        profile="apl_a85_candidate",
        owner_approved=True,
    )
    assert res_a85["runtime_contract_status"] == "BLOCKED_RUNTIME_CONTRACT"
    assert res_a85["contract_compatible"] is False
    assert res_a85["production_ready"] is False
    assert res_a85["unsupported_for_production"] is True
