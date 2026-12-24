"""Comprehensive integration tests for the reusable R3 APL bridge."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from character_pixel.cli import main as cli_main
from character_pixel.integrations.apl import (
    SANDBOX_MARKER_FILENAME,
    apply_apl_plan,
    inspect_game_repo,
    plan_apl_integration,
    rollback_apl_receipt,
    verify_apl_plan,
)
from character_pixel.integrations.apl.contract import (
    LEGACY_9_STATES,
    LEGACY_9_STATE_CONTRACT,
)
from character_pixel.integrations.apl.packer import snapshot_tree_hashes
from character_pixel.integrations.apl.security import AplBridgeError, sha256_file

FIXTURE_DIR = Path(__file__).resolve().parent.parent / "fixtures" / "apl_contract_synthetic"


def _init_git_repo(repo_dir: Path, branch: str = "QA-a8-polish") -> str:
    env = dict(os.environ)
    env["GIT_AUTHOR_NAME"] = "Test Bot"
    env["GIT_AUTHOR_EMAIL"] = "test@example.invalid"
    env["GIT_COMMITTER_NAME"] = "Test Bot"
    env["GIT_COMMITTER_EMAIL"] = "test@example.invalid"
    subprocess.run(["git", "init", "-b", branch, str(repo_dir)], check=True, capture_output=True, env=env)
    subprocess.run(["git", "-C", str(repo_dir), "add", "-A"], check=True, capture_output=True, env=env)
    subprocess.run(
        ["git", "-C", str(repo_dir), "commit", "-m", "synthetic baseline"],
        check=True,
        capture_output=True,
        env=env,
    )
    proc = subprocess.run(
        ["git", "-C", str(repo_dir), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    return proc.stdout.strip()


def _make_game_copy(tmp_path: Path, name: str = "apl_copy", *, git: bool = True, mark_sandbox: bool = False) -> tuple[Path, str]:
    dst = tmp_path / name
    shutil.copytree(FIXTURE_DIR, dst)
    sha = _init_git_repo(dst) if git else "NON_GIT_FIXTURE"
    if mark_sandbox:
        (dst / SANDBOX_MARKER_FILENAME).write_text(
            json.dumps({"sandbox": True, "purpose": "pytest_disposable"}, indent=2) + "\n",
            encoding="utf-8",
        )
    return dst, sha


def _make_synthetic_bundle(
    bundle_dir: Path,
    *,
    actor_id: str = "synth_knight",
    pages_count: int = 2,
    extra_states: dict[str, Any] | None = None,
    alias_state: str | None = None,
    omit_state: str | None = None,
    wrong_frame_count_state: str | None = None,
    production_ready_flag: bool | None = None,
) -> Path:
    bundle_dir.mkdir(parents=True, exist_ok=True)
    cell = 16
    pages_meta: list[dict[str, Any]] = []
    for idx in range(pages_count):
        fname = f"{actor_id}.png" if idx == 0 else f"{actor_id}_{idx}.png"
        p = bundle_dir / fname
        img = Image.new("RGBA", (64, 64), (40 + idx * 50, 90, 140, 255))
        img.save(p, format="PNG", optimize=False)
        pages_meta.append(
            {
                "index": idx,
                "path": fname,
                "width": 64,
                "height": 64,
                "sha256": sha256_file(p),
            }
        )

    states: dict[str, Any] = {}
    for st_name in LEGACY_9_STATES:
        if st_name == omit_state:
            continue
        spec = LEGACY_9_STATE_CONTRACT[st_name]
        count = int(spec["frames"])
        if st_name == wrong_frame_count_state:
            count = max(1, count - 1)
        frames = [[(i % 4) * cell, (i // 4) * cell, cell, cell, 0] for i in range(count)]
        entry: dict[str, Any] = {
            "frames": frames,
            "fps": spec["fps"],
            "loop": spec["loop"],
            "hold": spec["hold"],
            "events": list(spec["events"]),
        }
        if st_name == alias_state:
            entry["is_alias"] = True
            entry["alias_of"] = "idle"
        states[st_name] = entry

    if extra_states:
        states.update(extra_states)

    manifest: dict[str, Any] = {
        "schema_version": "1.0.0",
        "id": actor_id,
        "tier": "standard",
        "cell": [cell, cell],
        "gutter": 1,
        "pivot": [8, 15],
        "license": "MIT-SYNTHETIC-TEST",
        "pages": pages_meta,
        "states": states,
    }
    if production_ready_flag is not None:
        manifest["production_ready"] = production_ready_flag

    manifest_path = bundle_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return manifest_path


def _write_mapping(path: Path, payload: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def _default_mapping(actor_id: str = "synth_knight", **overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "schema_version": "1.0.0",
        "character_id": actor_id,
        "actor_id": actor_id,
        "content_id": f"enemy_{actor_id}",
        "ast_art_id": f"art_{actor_id}",
        "sprite_key": actor_id,
        "entity_id": actor_id,
        "filename_stem": actor_id,
        "variant": "default",
        "approvals": {
            "owner_approved": False,
            "allow_overwrite": False,
            "allow_delete": False,
            "production_ready_requested": False,
        },
        "options": {
            "render_size": [48, 48],
            "anchor_point": [0.0, 0.0],
            "preload": True,
        },
    }
    data.update(overrides)
    return data


def _assert_no_abs_or_timestamps(text: str) -> None:
    lower = text.lower()
    for forbidden in ("c:\\", "d:\\", "/users/", "/home/", "file://", '"timestamp"', '"created_at"', '"hostname"'):
        assert forbidden not in lower, f"Forbidden leak {forbidden!r} found in artifact"


# ---------------------------------------------------------------------------
# 1. Inspect (read-only)
# ---------------------------------------------------------------------------

def test_inspect_readonly_valid_and_ref_mismatch(tmp_path: Path) -> None:
    game, sha = _make_game_copy(tmp_path)
    before = snapshot_tree_hashes(game)

    res = inspect_game_repo(game, expected_ref=sha[:12])
    assert res["ok"] is True
    assert res["read_only"] is True
    assert res["target"]["head_sha"] == sha
    assert res["target"]["branch"] == "QA-a8-polish"
    assert res["inventory"]["sprite_jsons"] == ["assets/original/sprites/hero_dummy.json"]
    assert res["inventory"]["audio_wavs"] == ["assets/original/audio/hit_sfx.wav"]
    assert res["inventory"]["key_pngs"] == ["assets/original/key/ui_sheet.png"]
    _assert_no_abs_or_timestamps(json.dumps(res))

    bad_ref = inspect_game_repo(game, expected_ref="deadbeef1234")
    assert bad_ref["ok"] is False
    assert bad_ref["errors"][0]["code"] == "TARGET_REF_MISMATCH"

    assert snapshot_tree_hashes(game) == before


def test_inspect_detects_dirty_tree_and_forbidden_sprite_json(tmp_path: Path) -> None:
    game, _ = _make_game_copy(tmp_path)
    (game / "assets" / "original" / "sprites" / "catalog_mapping.json").write_text("{}", encoding="utf-8")

    res = inspect_game_repo(game)
    assert res["ok"] is False
    assert res["target"]["is_dirty"] is True
    assert "assets/original/sprites/catalog_mapping.json" in res["forbidden_sprite_staging"]
    assert any(e["code"] == "FORBIDDEN_SPRITE_STAGING" for e in res["errors"])


# ---------------------------------------------------------------------------
# 2. Plan determinism & staging contract
# ---------------------------------------------------------------------------

def test_plan_is_deterministic_clean_and_readonly(tmp_path: Path) -> None:
    game, sha = _make_game_copy(tmp_path)
    before = snapshot_tree_hashes(game)

    manifest = _make_synthetic_bundle(tmp_path / "bundle", actor_id="synth_knight", pages_count=2)
    mapping = _write_mapping(tmp_path / "mapping.json", _default_mapping("synth_knight", expected_sha=sha[:10]))

    out_a = tmp_path / "plan_a"
    out_b = tmp_path / "plan_b"
    res_a = plan_apl_integration(
        bundle_path=manifest,
        game_root=game,
        profile="apl_legacy_9state",
        mapping_path=mapping,
        output_dir=out_a,
    )
    res_b = plan_apl_integration(
        bundle_path=manifest,
        game_root=game,
        profile="apl_legacy_9state",
        mapping_path=mapping,
        output_dir=out_b,
    )

    assert res_a["ok"] is True
    assert res_a["plan_digest"] == res_b["plan_digest"]
    plan_bytes_a = (out_a / "plan.json").read_bytes()
    plan_bytes_b = (out_b / "plan.json").read_bytes()
    assert plan_bytes_a == plan_bytes_b

    plan_text = plan_bytes_a.decode("utf-8")
    _assert_no_abs_or_timestamps(plan_text)
    plan = json.loads(plan_text)

    # Staging allowlist: ONLY <id>.json + page PNGs
    assert plan["proposed_paths"]["add"] == [
        "assets/original/sprites/synth_knight.json",
        "assets/original/sprites/synth_knight.png",
        "assets/original/sprites/synth_knight_1.png",
    ]
    assert plan["proposed_paths"]["replace"] == []
    assert plan["proposed_paths"]["delete"] == []
    assert plan["validation_evidence"]["production_ready"] is False
    assert plan["validation_evidence"]["owner_approved"] is False

    # Additive patch files generated cleanly (never wholesale Rects.luau replacement)
    rects_patch = (out_a / "patches" / "rects_patch.luau").read_text(encoding="utf-8")
    catalog_patch = (out_a / "patches" / "catalog_patch.json").read_text(encoding="utf-8")
    assert "DO NOT wholesale-replace" in rects_patch
    assert "actors = {" in rects_patch
    assert "synth_knight = {" in rects_patch
    assert '{ 0, 0, 16, 16, "synth_knight" }' in rects_patch
    assert 'pageKey = "0"' not in rects_patch
    _assert_no_abs_or_timestamps(rects_patch)
    _assert_no_abs_or_timestamps(catalog_patch)
    cat_obj = json.loads(catalog_patch)
    assert cat_obj["identity"]["content_id"] == "enemy_synth_knight"
    assert cat_obj["patch_mode"] == "additive_merge_only"

    # Strictly read-only on game copy
    assert snapshot_tree_hashes(game) == before


# ---------------------------------------------------------------------------
# 3. Fail-closed checks
# ---------------------------------------------------------------------------

def test_fail_closed_wrong_sha_and_dirty_tree(tmp_path: Path) -> None:
    game, _ = _make_game_copy(tmp_path)
    before = snapshot_tree_hashes(game)
    manifest = _make_synthetic_bundle(tmp_path / "bundle")
    mapping = _write_mapping(tmp_path / "mapping.json", _default_mapping(expected_sha="0000000000"))

    with pytest.raises(AplBridgeError) as exc_info:
        plan_apl_integration(
            bundle_path=manifest,
            game_root=game,
            profile="apl_legacy_9state",
            mapping_path=mapping,
            output_dir=tmp_path / "plan_out",
        )
    assert exc_info.value.code == "WRONG_TARGET_SHA"

    # Dirty tree rejected
    (game / "src" / "client" / "Rects.luau").write_text("-- dirty\n", encoding="utf-8")
    mapping_clean = _write_mapping(tmp_path / "mapping_clean.json", _default_mapping())
    with pytest.raises(AplBridgeError) as exc_dirty:
        plan_apl_integration(
            bundle_path=manifest,
            game_root=game,
            profile="apl_legacy_9state",
            mapping_path=mapping_clean,
            output_dir=tmp_path / "plan_dirty",
        )
    assert exc_dirty.value.code == "DIRTY_TARGET_TREE"
    assert before != snapshot_tree_hashes(game)  # only our test edit changed it


@pytest.mark.parametrize("colliding_stem", ["panel", "PANEL", "hit_sfx", "HIT_SFX"])
def test_fail_closed_page_key_collision_png_and_wav(tmp_path: Path, colliding_stem: str) -> None:
    game, _ = _make_game_copy(tmp_path)
    before = snapshot_tree_hashes(game)
    safe_id = colliding_stem.lower()
    manifest = _make_synthetic_bundle(tmp_path / "bundle", actor_id=safe_id, pages_count=1)
    mapping = _write_mapping(tmp_path / "mapping.json", _default_mapping(actor_id=safe_id))

    with pytest.raises(AplBridgeError) as exc_info:
        plan_apl_integration(
            bundle_path=manifest,
            game_root=game,
            profile="apl_legacy_9state",
            mapping_path=mapping,
            output_dir=tmp_path / "plan_out",
        )
    assert exc_info.value.code == "PAGE_KEY_COLLISION"
    assert snapshot_tree_hashes(game) == before


def test_fail_closed_approvals_alias_and_profiles(tmp_path: Path) -> None:
    game, _ = _make_game_copy(tmp_path)
    before = snapshot_tree_hashes(game)
    manifest = _make_synthetic_bundle(tmp_path / "bundle")
    mapping = _write_mapping(tmp_path / "mapping.json", _default_mapping())

    # 1. Missing owner approval when production_ready=True
    with pytest.raises(AplBridgeError) as exc_app:
        plan_apl_integration(
            bundle_path=manifest,
            game_root=game,
            profile="apl_legacy_9state",
            mapping_path=mapping,
            output_dir=tmp_path / "p1",
            production_ready=True,
        )
    assert exc_app.value.code == "MISSING_APPROVAL"

    # 2. Alias state in production_ready refused even with owner_approved=True
    alias_manifest = _make_synthetic_bundle(tmp_path / "bundle_alias", alias_state="awaken")
    approved_map = _write_mapping(
        tmp_path / "map_approved.json",
        _default_mapping(approvals={"owner_approved": True, "production_ready_requested": True}),
    )
    with pytest.raises(AplBridgeError) as exc_alias_prod:
        plan_apl_integration(
            bundle_path=alias_manifest,
            game_root=game,
            profile="apl_legacy_9state",
            mapping_path=approved_map,
            output_dir=tmp_path / "p2",
        )
    assert exc_alias_prod.value.code == "ALIAS_IN_PRODUCTION_READY"

    # 3. Alias state refused without allow_aliases
    with pytest.raises(AplBridgeError) as exc_alias:
        plan_apl_integration(
            bundle_path=alias_manifest,
            game_root=game,
            profile="apl_legacy_9state",
            mapping_path=mapping,
            output_dir=tmp_path / "p3",
        )
    assert exc_alias.value.code == "ALIAS_STATE_REJECTED"

    # 4. Unsupported runtime state
    extra_manifest = _make_synthetic_bundle(
        tmp_path / "bundle_extra",
        extra_states={"phase_enrage": {"frames": [[0, 0, 16, 16, 0]], "fps": 10, "loop": False, "events": []}},
    )
    with pytest.raises(AplBridgeError) as exc_state:
        plan_apl_integration(
            bundle_path=extra_manifest,
            game_root=game,
            profile="apl_legacy_9state",
            mapping_path=mapping,
            output_dir=tmp_path / "p4",
        )
    assert exc_state.value.code == "UNSUPPORTED_RUNTIME_STATE"

    # 5. Frame count mismatch against canonical legacy 9-state contract
    bad_cnt_manifest = _make_synthetic_bundle(tmp_path / "bundle_bad_cnt", wrong_frame_count_state="ultimate")
    with pytest.raises(AplBridgeError) as exc_cnt:
        plan_apl_integration(
            bundle_path=bad_cnt_manifest,
            game_root=game,
            profile="apl_legacy_9state",
            mapping_path=mapping,
            output_dir=tmp_path / "p5",
        )
    assert exc_cnt.value.code == "FRAME_COUNT_MISMATCH"

    # 6. Blocked profiles (A8.5 candidate & authoring_highres)
    with pytest.raises(AplBridgeError) as exc_a85:
        plan_apl_integration(
            bundle_path=manifest,
            game_root=game,
            profile="apl_a85_candidate",
            mapping_path=mapping,
            output_dir=tmp_path / "p6",
        )
    assert exc_a85.value.code == "BLOCKED_RUNTIME_CONTRACT"

    with pytest.raises(AplBridgeError) as exc_hr:
        plan_apl_integration(
            bundle_path=manifest,
            game_root=game,
            profile="authoring_highres",
            mapping_path=mapping,
            output_dir=tmp_path / "p7",
        )
    assert exc_hr.value.code == "AUTHORING_ONLY_NOT_RUNTIME_TARGET"

    assert snapshot_tree_hashes(game) == before


def test_fail_closed_staging_safety_traversal_delete_and_overwrite(tmp_path: Path) -> None:
    game, _ = _make_game_copy(tmp_path)
    manifest = _make_synthetic_bundle(tmp_path / "bundle")

    # 1. Forbidden manifest.json / catalog_mapping.json in sprites dir
    for bad_name in ("manifest.json", "catalog_mapping.json"):
        m = _write_mapping(
            tmp_path / f"map_{bad_name}.json",
            _default_mapping(stage_files=[{"target_path": f"assets/original/sprites/{bad_name}", "action": "add"}]),
        )
        with pytest.raises(AplBridgeError) as exc_forb:
            plan_apl_integration(
                bundle_path=manifest,
                game_root=game,
                profile="apl_legacy_9state",
                mapping_path=m,
                output_dir=tmp_path / f"out_{bad_name}",
            )
        assert exc_forb.value.code == "FORBIDDEN_SPRITE_STAGING"

    # 2. Forbidden wholesale Rects.luau replacement
    m_rects = _write_mapping(
        tmp_path / "map_rects.json",
        _default_mapping(stage_files=[{"target_path": "src/client/Rects.luau", "action": "replace"}]),
    )
    with pytest.raises(AplBridgeError) as exc_rects:
        plan_apl_integration(
            bundle_path=manifest,
            game_root=game,
            profile="apl_legacy_9state",
            mapping_path=m_rects,
            output_dir=tmp_path / "out_rects",
        )
    assert exc_rects.value.code == "PROTECTED_REPLACE_FORBIDDEN"

    # 3. Path traversal rejected
    m_trav = _write_mapping(
        tmp_path / "map_trav.json",
        _default_mapping(stage_files=[{"target_path": "../escape.json", "action": "add"}]),
    )
    with pytest.raises(AplBridgeError) as exc_trav:
        plan_apl_integration(
            bundle_path=manifest,
            game_root=game,
            profile="apl_legacy_9state",
            mapping_path=m_trav,
            output_dir=tmp_path / "out_trav",
        )
    assert exc_trav.value.code == "PATH_TRAVERSAL"

    # 4. Delete disallowed by default
    m_del = _write_mapping(
        tmp_path / "map_del.json",
        _default_mapping(stage_files=[{"target_path": "assets/original/sprites/hero_dummy.json", "action": "delete"}]),
    )
    with pytest.raises(AplBridgeError) as exc_del:
        plan_apl_integration(
            bundle_path=manifest,
            game_root=game,
            profile="apl_legacy_9state",
            mapping_path=m_del,
            output_dir=tmp_path / "out_del",
        )
    assert exc_del.value.code == "DELETE_DISALLOWED"

    # 5. Unapproved overwrite of existing hero_dummy rejected
    overwrite_bundle = _make_synthetic_bundle(tmp_path / "bundle_ow", actor_id="hero_dummy", pages_count=1)
    m_ow = _write_mapping(tmp_path / "map_ow.json", _default_mapping(actor_id="hero_dummy"))
    with pytest.raises(AplBridgeError) as exc_ow:
        plan_apl_integration(
            bundle_path=overwrite_bundle,
            game_root=game,
            profile="apl_legacy_9state",
            mapping_path=m_ow,
            output_dir=tmp_path / "out_ow",
        )
    assert exc_ow.value.code == "UNAPPROVED_OVERWRITE"

    # 6. Output dir inside assets/original/sprites/ refused
    m_ok = _write_mapping(tmp_path / "map_ok.json", _default_mapping())
    with pytest.raises(AplBridgeError) as exc_out:
        plan_apl_integration(
            bundle_path=manifest,
            game_root=game,
            profile="apl_legacy_9state",
            mapping_path=m_ok,
            output_dir=game / "assets" / "original" / "sprites" / "bad_plan_dir",
        )
    assert exc_out.value.code == "FORBIDDEN_OUTPUT_DIR"


def test_fail_closed_symlink_escape(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    game, _ = _make_game_copy(tmp_path)
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    link_path = game / "assets" / "original" / "sprites" / "symlink_actor.json"
    used_real_symlink = False
    try:
        os.symlink(outside, link_path)
        used_real_symlink = True
    except (OSError, NotImplementedError):
        link_path.write_text("{}", encoding="utf-8")
        from character_pixel.integrations.apl import security as apl_security

        orig_check = apl_security._is_symlink_or_reparse
        monkeypatch.setattr(
            apl_security,
            "_is_symlink_or_reparse",
            lambda p: True if p.name == "symlink_actor.json" else orig_check(p),
        )

    manifest = _make_synthetic_bundle(tmp_path / "bundle", actor_id="symlink_actor", pages_count=1)
    mapping = _write_mapping(tmp_path / "mapping.json", _default_mapping(actor_id="symlink_actor"))
    with pytest.raises(AplBridgeError) as exc_info:
        plan_apl_integration(
            bundle_path=manifest,
            game_root=game,
            profile="apl_legacy_9state",
            mapping_path=mapping,
            output_dir=tmp_path / "out_sym",
        )
    assert exc_info.value.code == "SYMLINK_ESCAPE"
    assert used_real_symlink in (True, False)


# ---------------------------------------------------------------------------
# 4. Verify, Atomic Apply, Idempotence, Interruption, Rollback
# ---------------------------------------------------------------------------

def test_apply_refuses_unconfirmed_and_unmarked_trees(tmp_path: Path) -> None:
    game_unmarked, _ = _make_game_copy(tmp_path, name="unmarked", mark_sandbox=False)
    manifest = _make_synthetic_bundle(tmp_path / "bundle")
    mapping = _write_mapping(tmp_path / "mapping.json", _default_mapping())
    plan_dir = tmp_path / "plan"
    plan_apl_integration(
        bundle_path=manifest,
        game_root=game_unmarked,
        profile="apl_legacy_9state",
        mapping_path=mapping,
        output_dir=plan_dir,
    )
    plan_path = plan_dir / "plan.json"

    with pytest.raises(AplBridgeError) as exc_conf:
        apply_apl_plan(plan_path=plan_path, sandbox_root=game_unmarked, confirm_sandbox=False)
    assert exc_conf.value.code == "SANDBOX_CONFIRM_REQUIRED"

    with pytest.raises(AplBridgeError) as exc_mark:
        apply_apl_plan(plan_path=plan_path, sandbox_root=game_unmarked, confirm_sandbox=True)
    assert exc_mark.value.code == "UNMARKED_TREE"

    # Explicit live: true marker refused even with --confirm-sandbox
    (game_unmarked / SANDBOX_MARKER_FILENAME).write_text(
        json.dumps({"sandbox": True, "live": True}), encoding="utf-8"
    )
    with pytest.raises(AplBridgeError) as exc_live:
        apply_apl_plan(plan_path=plan_path, sandbox_root=game_unmarked, confirm_sandbox=True)
    assert exc_live.value.code == "LIVE_TREE_REFUSED"


def test_verify_detects_plan_tampering_and_preimage_drift(tmp_path: Path) -> None:
    game, _ = _make_game_copy(tmp_path, mark_sandbox=True)
    manifest = _make_synthetic_bundle(tmp_path / "bundle")
    mapping = _write_mapping(tmp_path / "mapping.json", _default_mapping())
    plan_dir = tmp_path / "plan"
    plan_apl_integration(
        bundle_path=manifest,
        game_root=game,
        profile="apl_legacy_9state",
        mapping_path=mapping,
        output_dir=plan_dir,
    )
    plan_path = plan_dir / "plan.json"

    # Clean verify passes
    ok_res = verify_apl_plan(plan_path, game)
    assert ok_res["ok"] is True
    assert ok_res["state"] == "ready"

    # Tampered plan detected
    tampered_dir = tmp_path / "tampered"
    shutil.copytree(plan_dir, tampered_dir)
    p_data = json.loads((tampered_dir / "plan.json").read_text(encoding="utf-8"))
    p_data["profile"] = "tampered_value"
    (tampered_dir / "plan.json").write_text(json.dumps(p_data, indent=2), encoding="utf-8")
    with pytest.raises(AplBridgeError) as exc_tamp:
        verify_apl_plan(tampered_dir / "plan.json", game)
    assert exc_tamp.value.code == "PLAN_TAMPERED"

    # Drifted prerequisite detected
    (game / "src" / "client" / "Rects.luau").write_text("-- drifted\n", encoding="utf-8")
    drift_res = verify_apl_plan(plan_path, game)
    assert drift_res["ok"] is False
    assert drift_res["state"] == "drifted"
    assert any(e["code"] == "STALE_PREIMAGE" for e in drift_res["errors"])


def test_apply_idempotent_rerun_and_verified_rollback_with_overwrite(tmp_path: Path) -> None:
    game, _ = _make_game_copy(tmp_path, mark_sandbox=True)
    original_hashes = snapshot_tree_hashes(game)

    # Approved overwrite of existing hero_dummy (exercises both backup & exact restore!)
    bundle = _make_synthetic_bundle(tmp_path / "bundle", actor_id="hero_dummy", pages_count=2)
    mapping = _write_mapping(
        tmp_path / "mapping.json",
        _default_mapping(
            actor_id="hero_dummy",
            approvals={"owner_approved": True, "allow_overwrite": True, "production_ready_requested": True},
        ),
    )
    plan_dir = tmp_path / "plan"
    plan_res = plan_apl_integration(
        bundle_path=bundle,
        game_root=game,
        profile="apl_legacy_9state",
        mapping_path=mapping,
        output_dir=plan_dir,
    )
    assert plan_res["production_ready"] is True
    assert len(plan_res["proposed_replace"]) == 2
    assert plan_res["proposed_add"] == ["assets/original/sprites/hero_dummy_1.png"]

    plan_path = plan_dir / "plan.json"
    app1 = apply_apl_plan(plan_path=plan_path, sandbox_root=game, confirm_sandbox=True, run_packer=True)
    assert app1["status"] == "applied"
    assert app1["idempotent"] is False
    assert app1["applied_count"] == 3
    assert app1["packer_result"]["status"] == "PACKER_ISOLATED_OK"

    receipt_path = Path(app1["receipt_path"])
    _assert_no_abs_or_timestamps(receipt_path.read_text(encoding="utf-8"))

    # Idempotent rerun returns clean noop
    app2 = apply_apl_plan(plan_path=plan_path, sandbox_root=game, confirm_sandbox=True)
    assert app2["status"] == "noop"
    assert app2["idempotent"] is True
    assert app2["applied_count"] == 0

    # Rollback restores exact original hashes
    rb1 = rollback_apl_receipt(receipt_path=receipt_path, sandbox_root=game)
    assert rb1["status"] == "rolled_back"
    assert rb1["restored_count"] == 3
    assert snapshot_tree_hashes(game) == original_hashes

    # Second rollback is clean noop
    rb2 = rollback_apl_receipt(receipt_path=receipt_path, sandbox_root=game)
    assert rb2["status"] == "noop"
    assert rb2["idempotent"] is True


def test_apply_interruption_auto_rollback_restores_exact_hashes(tmp_path: Path) -> None:
    game, _ = _make_game_copy(tmp_path, mark_sandbox=True)
    original_hashes = snapshot_tree_hashes(game)

    bundle = _make_synthetic_bundle(tmp_path / "bundle", actor_id="hero_dummy", pages_count=2)
    mapping = _write_mapping(
        tmp_path / "mapping.json",
        _default_mapping(actor_id="hero_dummy", approvals={"allow_overwrite": True}),
    )
    plan_dir = tmp_path / "plan"
    plan_apl_integration(
        bundle_path=bundle,
        game_root=game,
        profile="apl_legacy_9state",
        mapping_path=mapping,
        output_dir=plan_dir,
    )

    with pytest.raises(AplBridgeError) as exc_int:
        apply_apl_plan(
            plan_path=plan_dir / "plan.json",
            sandbox_root=game,
            confirm_sandbox=True,
            _inject_interrupt_after=2,
        )
    assert exc_int.value.code == "APPLY_INTERRUPTED_ROLLED_BACK"
    assert snapshot_tree_hashes(game) == original_hashes


def test_rollback_refuses_on_external_drift(tmp_path: Path) -> None:
    game, _ = _make_game_copy(tmp_path, mark_sandbox=True)
    bundle = _make_synthetic_bundle(tmp_path / "bundle", actor_id="synth_knight", pages_count=1)
    mapping = _write_mapping(tmp_path / "mapping.json", _default_mapping())
    plan_dir = tmp_path / "plan"
    plan_apl_integration(
        bundle_path=bundle,
        game_root=game,
        profile="apl_legacy_9state",
        mapping_path=mapping,
        output_dir=plan_dir,
    )
    app = apply_apl_plan(plan_path=plan_dir / "plan.json", sandbox_root=game, confirm_sandbox=True)
    # Tamper with applied file externally
    (game / "assets" / "original" / "sprites" / "synth_knight.json").write_text("{\"drift\":true}\n", encoding="utf-8")

    with pytest.raises(AplBridgeError) as exc_rb:
        rollback_apl_receipt(receipt_path=Path(app["receipt_path"]), sandbox_root=game)
    assert exc_rb.value.code == "ROLLBACK_DRIFT_CONFLICT"


# ---------------------------------------------------------------------------
# 5. Packer isolation check (detects unrelated UI key-sheet mutations)
# ---------------------------------------------------------------------------

def test_packer_isolation_blocks_unrelated_ui_sheet_diff_and_restores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    game, _ = _make_game_copy(tmp_path, mark_sandbox=True)
    original_hashes = snapshot_tree_hashes(game)

    bundle = _make_synthetic_bundle(tmp_path / "bundle", actor_id="synth_knight", pages_count=1)
    mapping = _write_mapping(tmp_path / "mapping.json", _default_mapping())
    plan_dir = tmp_path / "plan"
    plan_apl_integration(
        bundle_path=bundle,
        game_root=game,
        profile="apl_legacy_9state",
        mapping_path=mapping,
        output_dir=plan_dir,
    )

    monkeypatch.setenv("SYNTH_PACKER_MUTATE_KEY_SHEET", "1")
    with pytest.raises(AplBridgeError) as exc_pk:
        apply_apl_plan(
            plan_path=plan_dir / "plan.json",
            sandbox_root=game,
            confirm_sandbox=True,
            run_packer=True,
        )
    assert exc_pk.value.code == "PACKER_UNRELATED_DIFF"
    packer_res = exc_pk.value.details["packer_result"]
    assert packer_res["direct_packer_blocked"] is True
    assert packer_res["asset_only_compile_option"]["recommended"] is True
    assert "assets/original/key/ui_sheet.png" in packer_res["asset_only_compile_option"]["unrelated_paths"]

    # Sandbox restored cleanly to exact original bytes (including ui_sheet.png!)
    assert snapshot_tree_hashes(game) == original_hashes


# ---------------------------------------------------------------------------
# 6. End-to-end CLI subcommands with --json
# ---------------------------------------------------------------------------

def test_cli_apl_full_workflow_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    game, sha = _make_game_copy(tmp_path, mark_sandbox=True)
    original_hashes = snapshot_tree_hashes(game)
    bundle = _make_synthetic_bundle(tmp_path / "bundle", actor_id="synth_knight", pages_count=1)
    mapping = _write_mapping(tmp_path / "mapping.json", _default_mapping())
    plan_dir = tmp_path / "cli_plan"

    # inspect
    assert cli_main(["apl", "inspect", "--game-root", str(game), "--ref", sha[:8], "--json"]) == 0
    ins = json.loads(capsys.readouterr().out)
    assert ins["ok"] is True

    # plan
    assert (
        cli_main(
            [
                "apl",
                "plan",
                "--bundle",
                str(bundle),
                "--game-root",
                str(game),
                "--profile",
                "apl_legacy_9state",
                "--mapping",
                str(mapping),
                "--output-dir",
                str(plan_dir),
                "--json",
            ]
        )
        == 0
    )
    pl = json.loads(capsys.readouterr().out)
    assert pl["ok"] is True
    plan_path = plan_dir / pl["plan_path"]

    # verify
    assert cli_main(["apl", "verify", "--plan", str(plan_path), "--game-root", str(game), "--json"]) == 0
    ver = json.loads(capsys.readouterr().out)
    assert ver["state"] == "ready"

    # apply without --confirm-sandbox fails closed with JSON error
    rc_fail = cli_main(["apl", "apply", "--plan", str(plan_path), "--sandbox-root", str(game), "--json"])
    assert rc_fail == 2
    err_payload = json.loads(capsys.readouterr().out)
    assert err_payload["ok"] is False
    assert err_payload["code"] == "SANDBOX_CONFIRM_REQUIRED"

    # apply with --confirm-sandbox succeeds
    assert (
        cli_main(
            [
                "apl",
                "apply",
                "--plan",
                str(plan_path),
                "--sandbox-root",
                str(game),
                "--confirm-sandbox",
                "--json",
            ]
        )
        == 0
    )
    app = json.loads(capsys.readouterr().out)
    assert app["status"] == "applied"

    # rollback restores exact original tree hashes
    assert (
        cli_main(
            [
                "apl",
                "rollback",
                "--receipt",
                app["receipt_path"],
                "--sandbox-root",
                str(game),
                "--json",
            ]
        )
        == 0
    )
    rb = json.loads(capsys.readouterr().out)
    assert rb["status"] == "rolled_back"
    assert snapshot_tree_hashes(game) == original_hashes


# ---------------------------------------------------------------------------
# 7. R3/R4 Review Regression Tests
# ---------------------------------------------------------------------------

def test_contract_drift_gutter_inference_and_page_order_12_pages(tmp_path: Path) -> None:
    from character_pixel.integrations.apl.patches import serialize_pack_actor_json

    # 1. >=11 pages preserve numeric insertion order (foo_2.png before foo_10.png)
    pages_12 = [
        {
            "index": i,
            "staged_filename": "hero.png" if i == 0 else f"hero_{i}.png",
            "sha256": f"{i:064x}",
        }
        for i in range(12)
    ]
    raw = serialize_pack_actor_json(
        filename_stem="hero",
        cell=[16, 16],
        gutter=2,
        pivot=[8, 15],
        license_info="MIT",
        pages=pages_12,
        states={},
    )
    parsed = json.loads(raw.decode("utf-8"))
    expected_keys = ["hero.png"] + [f"hero_{i}.png" for i in range(1, 12)]
    assert list(parsed["pages"].keys()) == expected_keys

    # 2. Contract FPS mismatch sets contract_compatible=False and blocks production_ready
    game, _ = _make_game_copy(tmp_path)
    bundle_dir = tmp_path / "bundle_drift"
    manifest_path = _make_synthetic_bundle(bundle_dir, actor_id="drift_actor", pages_count=1)
    m_data = json.loads(manifest_path.read_text(encoding="utf-8"))
    m_data["states"]["idle"]["fps"] = 24  # differs from legacy 8 fps
    del m_data["gutter"]  # force deterministic gutter inference
    # Shift frames with 2px horizontal gap so inferred gutter == 2
    m_data["states"]["idle"]["frames"] = [
        [0, 0, 16, 16, 0],
        [18, 0, 16, 16, 0],
        [36, 0, 16, 16, 0],
        [0, 18, 16, 16, 0],
        [18, 18, 16, 16, 0],
        [36, 18, 16, 16, 0],
    ]
    manifest_path.write_text(json.dumps(m_data, indent=2) + "\n", encoding="utf-8")

    # Non-production plan succeeds with warning + contract_compatible=False + inferred gutter=2
    mapping_nonprod = _write_mapping(tmp_path / "map_np.json", _default_mapping(actor_id="drift_actor"))
    out_np = tmp_path / "plan_np"
    plan_apl_integration(
        bundle_path=manifest_path,
        game_root=game,
        profile="apl_legacy_9state",
        mapping_path=mapping_nonprod,
        output_dir=out_np,
    )
    plan_np = json.loads((out_np / "plan.json").read_text(encoding="utf-8"))
    assert plan_np["validation_evidence"]["contract_compatible"] is False
    assert plan_np["validation_evidence"]["gutter"] == 2
    assert plan_np["validation_evidence"]["gutter_inferred"] is True
    assert any(w["code"] == "CONTRACT_FPS_MISMATCH" for w in plan_np["diagnostics"]["warnings"])

    # Production-ready plan fails closed on contract mismatch even with owner approval
    mapping_prod = _write_mapping(
        tmp_path / "map_p.json",
        _default_mapping(
            actor_id="drift_actor",
            approvals={"owner_approved": True, "production_ready_requested": True},
        ),
    )
    with pytest.raises(AplBridgeError) as exc_mm:
        plan_apl_integration(
            bundle_path=manifest_path,
            game_root=game,
            profile="apl_legacy_9state",
            mapping_path=mapping_prod,
            output_dir=tmp_path / "plan_p",
        )
    assert exc_mm.value.code == "CONTRACT_MISMATCH_IN_PRODUCTION_READY"


def test_preexisting_collisions_bom_midstring_path_and_receipt_dir(tmp_path: Path) -> None:
    from character_pixel.integrations.apl.security import assert_deterministic_payload

    game, _ = _make_game_copy(tmp_path, mark_sandbox=True)
    # Introduce a pre-existing unrelated PNG/WAV duplicate stem (committed in target repo)
    dup_wav = game / "assets" / "original" / "audio" / "panel.wav"
    dup_wav.write_bytes((game / "assets" / "original" / "audio" / "hit_sfx.wav").read_bytes())
    env = dict(os.environ)
    env["GIT_AUTHOR_NAME"] = "Test Bot"
    env["GIT_AUTHOR_EMAIL"] = "test@example.invalid"
    env["GIT_COMMITTER_NAME"] = "Test Bot"
    env["GIT_COMMITTER_EMAIL"] = "test@example.invalid"
    subprocess.run(["git", "-C", str(game), "add", "assets/original/audio/panel.wav"], check=True, capture_output=True, env=env)
    subprocess.run(["git", "-C", str(game), "commit", "-m", "preexisting dup stem"], check=True, capture_output=True, env=env)

    ins = inspect_game_repo(game)
    assert any(c["stem"] == "panel" for c in ins["preexisting_stem_collisions"])
    assert any(w["code"] == "PREEXISTING_STEM_COLLISIONS" for w in ins["warnings"])

    # UTF-8 BOM mapping.json (as produced by Windows PowerShell 5.1) loads cleanly
    manifest = _make_synthetic_bundle(tmp_path / "bundle", actor_id="bom_actor", pages_count=1)
    bom_map = tmp_path / "mapping_bom.json"
    bom_map.write_text(json.dumps(_default_mapping(actor_id="bom_actor")), encoding="utf-8-sig")

    plan_dir = tmp_path / "plan_bom"
    plan_apl_integration(
        bundle_path=manifest,
        game_root=game,
        profile="apl_legacy_9state",
        mapping_path=bom_map,
        output_dir=plan_dir,
    )
    plan_obj = json.loads((plan_dir / "plan.json").read_text(encoding="utf-8"))
    assert any(c["stem"] == "panel" for c in plan_obj["drift_check"]["preexisting_stem_collisions"])
    assert any(w["code"] == "PREEXISTING_STEM_COLLISIONS" for w in plan_obj["diagnostics"]["warnings"])

    # Mid-string absolute path rejected by assert_deterministic_payload
    with pytest.raises(AplBridgeError) as exc_abs:
        assert_deterministic_payload({"note": "leaked path C:\\secret\\file.png here"})
    assert exc_abs.value.code == "ABSOLUTE_PATH_LEAK"
    with pytest.raises(AplBridgeError) as exc_unix:
        leaked_unix = "/" + "Users" + "/alice/repo/x.png"
        assert_deterministic_payload({"note": f"leaked {leaked_unix} inside note"})
    assert exc_unix.value.code == "ABSOLUTE_PATH_LEAK"

    # receipt_dir inside sandbox_root/assets/original/sprites/ refused
    with pytest.raises(AplBridgeError) as exc_rcpt:
        apply_apl_plan(
            plan_path=plan_dir / "plan.json",
            sandbox_root=game,
            confirm_sandbox=True,
            receipt_dir=game / "assets" / "original" / "sprites" / "bad_receipt_dir",
        )
    assert exc_rcpt.value.code == "FORBIDDEN_RECEIPT_DIR"
