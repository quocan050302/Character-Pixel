"""Unit tests for Factory R1 (project/input), R3 (identity lock), and R4 (animation planner)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from character_pixel.config import find_repo_root, sha256_file
from character_pixel.factory import (
    FactoryError,
    approve_canonical,
    build_identity_lock,
    compute_identity_diagnostics,
    create_animation_plan,
    extract_crop_preview,
    import_project_reference,
    init_project,
    list_projects,
    load_animation_plan,
    load_identity,
    load_project,
    migrate_legacy_config,
    register_canonical_candidate,
    resolve_safe_path,
    validate_character_id,
    validate_safe_relpath,
)


def _make_sprite_image(path: Path, fmt: str = "PNG", size: tuple[int, int] = (96, 96), body_color=(90, 120, 220, 255)) -> Path:
    if fmt in ("JPEG", "WEBP"):
        img = Image.new("RGB", size, (0, 255, 0))
        arr = np.array(img, dtype=np.uint8)
        x0, x1 = size[0] // 3, (size[0] * 2) // 3
        y0, y1 = size[1] // 6, size[1] - 4
        arr[y0:y1, x0:x1] = body_color[:3]
        Image.fromarray(arr, mode="RGB").save(path, format=fmt)
    else:
        img = Image.new("RGBA", size, (0, 0, 0, 0))
        arr = np.array(img, dtype=np.uint8)
        x0, x1 = size[0] // 3, (size[0] * 2) // 3
        y0, y1 = size[1] // 6, size[1] - 4
        arr[y0:y1, x0:x1] = body_color
        Image.fromarray(arr, mode="RGBA").save(path, format="PNG")
    return path


def test_project_init_layout_and_list(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    proj = init_project(root, "synth_knight", tier="elite", role="tank", facing="right", profile="apl_legacy_9state")
    assert proj["character_id"] == "synth_knight"
    assert proj["owner_approved"] is False
    assert proj["game_integration_ready"] is False
    assert proj["profile"] == "apl_legacy_9state"

    pdir = root / "synth_knight"
    for expected in ("project.json", "inputs", "canonical", "raw", "reviews", "builds"):
        assert (pdir / expected).exists()

    listed = list_projects(root)
    assert [p["character_id"] for p in listed] == ["synth_knight"]


@pytest.mark.parametrize("bad_id", ["", "BadCase", "123abc", "con", "nul", "aux", "com1", "lpt9", "../escape", "a/b"])
def test_character_id_rejects_invalid_and_reserved(bad_id: str) -> None:
    with pytest.raises(FactoryError):
        validate_character_id(bad_id)


@pytest.mark.parametrize("bad_rel", ["", "/etc/passwd", "C:\\win\\sys", "a\\b", "../up", "sub/CON/file.png", "foo.", "file.png:stream", "dir/a:b.png"])
def test_relpath_validation_strict(bad_rel: str) -> None:
    with pytest.raises(FactoryError):
        validate_safe_relpath(bad_rel)


def test_resolve_safe_path_rejects_symlink_if_supported(tmp_path: Path) -> None:
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"secret")
    root = tmp_path / "proj"
    root.mkdir()
    link = root / "link.png"
    try:
        os.symlink(outside, link)
    except OSError:
        pytest.skip("OS does not permit creating symlinks without elevated privilege")
    with pytest.raises(FactoryError) as exc_info:
        resolve_safe_path(root, "link.png", reject_symlinks=True)
    assert exc_info.value.code == "SYMLINK_REJECTED"


def test_case_collision_rejected(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    root.mkdir()
    (root / "Synth_Knight").mkdir()
    with pytest.raises(FactoryError) as exc_info:
        init_project(root, "synth_knight")
    assert exc_info.value.code == "CASE_COLLISION"


@pytest.mark.parametrize("fmt,ext", [("PNG", ".png"), ("JPEG", ".jpg"), ("WEBP", ".webp")])
def test_import_reference_supports_png_jpeg_webp_and_immutable_crop(tmp_path: Path, fmt: str, ext: str) -> None:
    root = tmp_path / "projects"
    init_project(root, "hero_ref")
    src = _make_sprite_image(tmp_path / f"ref{ext}", fmt=fmt, size=(120, 120))
    info = import_project_reference(root, "hero_ref", src)
    assert info["original_format"] == fmt
    orig_path = root / "hero_ref" / info["original_path"]
    orig_sha_before = sha256_file(orig_path)

    crop_res = extract_crop_preview(root, "hero_ref", [10, 10, 110, 110], apply_to_reference=True)
    assert crop_res["size"] == [100, 100]
    assert sha256_file(orig_path) == orig_sha_before
    assert (root / "hero_ref" / "inputs" / "crop_preview.png").is_file()


def test_import_reference_rejects_fake_extension_magic_bytes(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    init_project(root, "fake_img")
    spoof = tmp_path / "spoof.png"
    spoof.write_bytes(b"not a real png image at all")
    with pytest.raises(FactoryError) as exc_info:
        import_project_reference(root, "fake_img", spoof)
    assert exc_info.value.code == "UNSUPPORTED_IMAGE_FORMAT"


def test_identity_lock_and_stale_downstream_on_canonical_bump(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    init_project(root, "warden_id", profile="apl_legacy_9state")
    can1 = _make_sprite_image(tmp_path / "can1.png", body_color=(80, 120, 200, 255))
    can2 = _make_sprite_image(tmp_path / "can2.png", body_color=(220, 80, 80, 255))

    meta1 = register_canonical_candidate(root, "warden_id", can1)
    assert meta1["approval_status"] == "PROVISIONAL"
    assert meta1["manual_owner_approved"] is False

    ident1 = build_identity_lock(root, "warden_id", canonical_rev="rev_001", armor_motifs=["crest"])
    assert ident1["approval"]["status"] == "PROVISIONAL"
    assert ident1["canonical_hash"] == meta1["sha256"]

    plan = create_animation_plan(root, "warden_id")
    plan["states"]["idle"]["status"] = "GENERATED"
    plan["states"]["idle"]["canonical_hash"] = meta1["sha256"]
    (root / "warden_id" / "animation_plan.json").write_text(json.dumps(plan), encoding="utf-8")

    # Approve rev_001 explicitly
    app = approve_canonical(root, "warden_id", "rev_001", reviewer="lead")
    assert app["manual_owner_approved"] is True

    # Register new canonical rev_002 -> must mark downstream GENERATED states STALE
    meta2 = register_canonical_candidate(root, "warden_id", can2)
    assert meta2["revision"] == "rev_002"
    ident2 = build_identity_lock(root, "warden_id", canonical_rev="rev_002")
    assert ident2["revision"] == "rev_002"
    assert len(ident2["history"]) == 1

    updated_plan = load_animation_plan(root, "warden_id")
    assert updated_plan["states"]["idle"]["status"] == "STALE"

    with Image.open(can1) as im1, Image.open(can2) as im2:
        diag = compute_identity_diagnostics(im1, im2)
    assert diag["advisory_only"] is True
    assert diag["manual_approval_required"] is True
    assert 0.0 <= diag["silhouette_iou"] <= 1.0


def test_animation_planner_profiles_and_custom_roles(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    init_project(root, "legacy_char", profile="apl_legacy_9state")
    legacy_plan = create_animation_plan(root, "legacy_char")
    assert legacy_plan["total_frames"] == 63
    expected_counts = [6, 6, 6, 8, 10, 3, 6, 6, 12]
    actual_counts = [legacy_plan["states"][s]["frames"] for s in legacy_plan["state_order"]]
    assert actual_counts == expected_counts
    assert legacy_plan["states"]["cast"]["grid"] == "2x4"
    assert legacy_plan["states"]["ultimate"]["grid"] == "2x5"
    assert legacy_plan["states"]["hit"]["grid"] == "1x3"
    assert legacy_plan["states"]["awaken"]["grid"] == "3x4"
    assert legacy_plan["allow_fake_legacy_alias"] is False

    init_project(root, "highres_char", tier="boss", profile="authoring_highres")
    hr_proj = load_project(root, "highres_char")
    assert hr_proj["cell"] == [256, 256]

    init_project(root, "a85_char", tier="elite", profile="apl_a85_candidate")
    a85_plan = create_animation_plan(root, "a85_char")
    assert a85_plan["runtime_contract_status"] == "BLOCKED_RUNTIME_CONTRACT"
    for role_state in ("shield", "telegraph", "skill"):
        assert role_state in a85_plan["states"]

    custom_plan = create_animation_plan(
        root,
        "a85_char",
        custom_states={"phase": {"frames": 6, "fps": 10, "vfx_layer": True}},
    )
    assert "phase" in custom_plan["states"]
    assert custom_plan["states"]["phase"]["vfx_layer"] is True


def test_migrate_legacy_gate_warden_config(tmp_path: Path) -> None:
    repo_root = find_repo_root()
    cfg = repo_root / "configs" / "gate_warden.json"
    if not cfg.is_file():
        pytest.skip("gate_warden.json missing")
    before_sha = sha256_file(cfg)
    root = tmp_path / "projects"
    res = migrate_legacy_config(cfg, root, character_id="gw_migrated", copy_assets=True)
    assert res["project"]["character_id"] == "gw_migrated"
    assert res["project"]["migrated_from"] == "gate_warden.json"
    assert sha256_file(cfg) == before_sha
    assert res["project"]["game_integration_ready"] is False
    assert (root / "gw_migrated" / "project.json").is_file()
