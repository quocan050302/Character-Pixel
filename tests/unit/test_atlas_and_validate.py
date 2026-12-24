"""Unit tests for row-major multi-page atlas packing and strict bundle validation."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from character_pixel import CANONICAL_STATE_ORDER
from character_pixel.config import CANONICAL_STATE_DEFAULTS, ConfigError, sha256_bytes, sha256_file
from character_pixel.pipeline.atlas_pack import PackError, pack_atlas
from character_pixel.pipeline.validate import validate_bundle
from tests.conftest import make_sprite_cell


def _make_normalized_frame(seed: int, cell: tuple[int, int] = (192, 192)) -> Image.Image:
    """Create a valid 192x192 normalized frame (0 semi-alpha, 0 edge-touch, 0 green)."""
    return make_sprite_cell(
        cell_w=cell[0],
        cell_h=cell[1],
        body_w=100,
        body_h=120,
        vfx_color=None,
        bg_color=None,
        true_alpha=True,
        foot_margin=8,
        tag_seed=seed,
    )


def _canonical_9_state_inputs() -> tuple[dict[str, list[Image.Image]], dict[str, dict]]:
    state_frames: dict[str, list[Image.Image]] = {}
    state_meta: dict[str, dict] = {}
    seed = 1
    for st_name in CANONICAL_STATE_ORDER:
        defaults = CANONICAL_STATE_DEFAULTS[st_name]
        frames = [_make_normalized_frame(seed + i) for i in range(defaults["frames"])]
        seed += defaults["frames"]
        state_frames[st_name] = frames
        state_meta[st_name] = {
            "fps": defaults["fps"],
            "loop": defaults["loop"],
            "hold": defaults["hold"],
            "events": list(defaults["events"]),
        }
    return state_frames, state_meta


def test_pack_atlas_row_major_63_frames_3_pages_and_hashes(tmp_path: Path) -> None:
    """63 frames across 9 canonical states pack row-major into 3 1024x1024 pages with valid hashes."""
    state_frames, state_meta = _canonical_9_state_inputs()
    res = pack_atlas(
        character_id="gate_warden",
        state_frames=state_frames,
        state_meta=state_meta,
        tier="elite",
        cell=(192, 192),
        pivot=(96, 184),
        source_lineage={"origin": "local_import", "inputs": []},
        license_info={"code": "MIT", "assets": "OWNER-RIGHTS-RESERVED"},
        output_dir=tmp_path,
        max_page_size=(1024, 1024),
        gutter=2,
        margin=2,
    )

    assert res.total_frames == 63
    assert len(res.page_reports) == 3
    assert [p["path"] for p in res.manifest["pages"]] == [
        "gate_warden.png",
        "gate_warden_1.png",
        "gate_warden_2.png",
    ]
    assert [p["cells_used"] for p in res.page_reports] == [25, 25, 13]

    # Verify page SHA-256, pixel SHA-256, 1024x1024 bounds, row-major order, no overlap, and pixel equality
    loaded_pages: dict[int, np.ndarray] = {}
    for p_rep, p_man in zip(res.page_reports, res.manifest["pages"]):
        png_path = tmp_path / p_man["path"]
        assert png_path.is_file()
        assert sha256_file(png_path) == p_man["sha256"] == p_rep["sha256"]
        with Image.open(png_path) as im:
            assert im.size == (1024, 1024)
            rgba = im.convert("RGBA")
            assert sha256_bytes(rgba.tobytes()) == p_rep["pixel_sha256"]
            loaded_pages[p_man["index"]] = np.array(rgba, dtype=np.uint8)

    # Row-major coordinate verification across all 63 frames and 3 page switches
    global_idx = 0
    seen_rects_by_page: dict[int, list[tuple[int, int, int, int]]] = {}
    pages_used_set: set[int] = set()
    for st_name in CANONICAL_STATE_ORDER:
        rects = res.manifest["states"][st_name]["frames"]
        assert len(rects) == len(state_frames[st_name])
        for f_idx, (rect, src_img) in enumerate(zip(rects, state_frames[st_name])):
            x, y, w, h, p_idx = rect
            exp_page = global_idx // 25
            slot = global_idx % 25
            exp_row, exp_col = divmod(slot, 5)
            assert p_idx == exp_page
            assert (x, y, w, h) == (2 + exp_col * 194, 2 + exp_row * 194, 192, 192)
            assert x + w <= 1024 and y + h <= 1024

            # Exact pixel equality against source frame
            crop = loaded_pages[p_idx][y : y + h, x : x + w]
            assert np.array_equal(crop, np.array(src_img.convert("RGBA"), dtype=np.uint8))

            # Pairwise no-overlap check
            for ox, oy, ow, oh in seen_rects_by_page.setdefault(p_idx, []):
                assert not (x < ox + ow and x + w > ox and y < oy + oh and y + h > oy)
            seen_rects_by_page[p_idx].append((x, y, w, h))
            pages_used_set.add(p_idx)
            global_idx += 1

    assert pages_used_set == {0, 1, 2}

    # Full bundle validator passes cleanly
    val = validate_bundle(tmp_path)
    assert val.ok is True, val.errors
    assert val.summary["pages_count"] == 3
    assert val.summary["total_frames"] == 63
    assert val.summary["total_semi_alpha_pixels"] == 0
    assert val.summary["total_residual_chroma_pixels"] == 0


def test_pack_atlas_rejects_oversized_page_and_bad_ids(tmp_path: Path) -> None:
    """pack_atlas rejects page sizes > 1024x1024 and non-snake_case character IDs."""
    frames = {"idle": [_make_normalized_frame(1)]}
    meta = {"idle": {"fps": 8, "loop": True, "hold": False, "events": []}}

    for bad_id in ("GateWarden", "gate-warden", "1warden", "gate warden", "gàte_warden", ""):
        with pytest.raises(ConfigError):
            pack_atlas(
                character_id=bad_id,
                state_frames=frames,
                state_meta=meta,
                tier="standard",
                cell=(192, 192),
                pivot=(96, 184),
                source_lineage={"origin": "local_import", "inputs": []},
                license_info="MIT",
                output_dir=tmp_path / "bad_id",
            )

    with pytest.raises(PackError, match="Invalid atlas page size"):
        pack_atlas(
            character_id="ok_id",
            state_frames=frames,
            state_meta=meta,
            tier="standard",
            cell=(192, 192),
            pivot=(96, 184),
            source_lineage={"origin": "local_import", "inputs": []},
            license_info="MIT",
            output_dir=tmp_path / "oversize",
            max_page_size=(2048, 2048),
        )


def test_validate_catches_sha_mismatch_overlap_duplicates_timestamps_and_abs_paths(
    tmp_path: Path,
) -> None:
    """validate_bundle fails closed on tampered SHA-256, duplicate keys/paths, timestamps, and abs paths."""
    frames = {"idle": [_make_normalized_frame(1), _make_normalized_frame(2)]}
    meta = {"idle": {"fps": 8, "loop": True, "hold": False, "events": []}}
    pack_atlas(
        character_id="test_unit",
        state_frames=frames,
        state_meta=meta,
        tier="standard",
        cell=(192, 192),
        pivot=(96, 184),
        source_lineage={"origin": "local_import", "inputs": []},
        license_info={"code": "MIT", "assets": "OWNER-RIGHTS-RESERVED"},
        output_dir=tmp_path,
    )
    assert validate_bundle(tmp_path).ok is True

    manifest_path = tmp_path / "manifest.json"
    clean_text = manifest_path.read_text(encoding="utf-8")
    clean_manifest = json.loads(clean_text)

    # Verify clean manifest has zero timestamp keys or absolute path markers
    for forbidden_key in ("created_at", "updated_at", "timestamp", "built_at"):
        assert forbidden_key not in clean_text

    # 1. Tampered page SHA-256
    tampered = json.loads(clean_text)
    tampered["pages"][0]["sha256"] = "0" * 64
    manifest_path.write_text(json.dumps(tampered), encoding="utf-8")
    res_sha = validate_bundle(tmp_path)
    assert res_sha.ok is False
    assert any(e["code"] == "SHA256_MISMATCH" for e in res_sha.errors)

    # 2. Duplicate page path
    dup_path = json.loads(clean_text)
    dup_path["pages"].append({**dup_path["pages"][0], "index": 1})
    manifest_path.write_text(json.dumps(dup_path), encoding="utf-8")
    res_dup_path = validate_bundle(tmp_path)
    assert res_dup_path.ok is False
    assert any(e["code"] == "DUPLICATE_PAGE_PATH" for e in res_dup_path.errors)

    # 3. Overlapping rects
    overlap = json.loads(clean_text)
    overlap["states"]["idle"]["frames"][1] = list(overlap["states"]["idle"]["frames"][0])
    manifest_path.write_text(json.dumps(overlap), encoding="utf-8")
    res_ov = validate_bundle(tmp_path)
    assert res_ov.ok is False
    assert any(e["code"] == "RECT_OVERLAP" for e in res_ov.errors)

    # 4. Forbidden timestamp + absolute path inside source_lineage.notes
    bad_meta = json.loads(clean_text)
    bad_meta["created_at"] = "2026-01-01T00:00:00Z"
    bad_meta["source_lineage"]["notes"] = "/" + "Users/alice/secret.png"
    manifest_path.write_text(json.dumps(bad_meta), encoding="utf-8")
    res_meta = validate_bundle(tmp_path)
    assert res_meta.ok is False
    codes = {e["code"] for e in res_meta.errors}
    assert "FORBIDDEN_TIMESTAMP" in codes
    assert "FORBIDDEN_CONTENT" in codes

    # 5. Non-ASCII / non-snake_case ID
    bad_id = json.loads(clean_text)
    bad_id["id"] = "Bad-ID"
    manifest_path.write_text(json.dumps(bad_id), encoding="utf-8")
    res_id = validate_bundle(tmp_path)
    assert res_id.ok is False
    assert any(e["code"] == "INVALID_ID" for e in res_id.errors)

    # 6. Duplicate JSON key in raw manifest text
    dup_json = clean_text.rstrip()[:-1] + ',\n  "id": "test_unit"\n}\n'
    manifest_path.write_text(dup_json, encoding="utf-8")
    res_dup_key = validate_bundle(tmp_path)
    assert res_dup_key.ok is False
    assert any(e["code"] == "DUPLICATE_KEY" for e in res_dup_key.errors)

    # Restore clean manifest and re-verify
    manifest_path.write_text(json.dumps(clean_manifest, indent=2, sort_keys=True), encoding="utf-8")
    assert validate_bundle(tmp_path).ok is True


def test_validate_hardened_events_page_order_case_gutter_json_and_gates(tmp_path: Path) -> None:
    """Hardened validator catches unknown/dup events, unordered pages, NaN JSON, case collisions, gutter, and keeps gates fail-closed."""
    frames = {"idle": [_make_normalized_frame(1), _make_normalized_frame(2)]}
    meta = {"idle": {"fps": 8, "loop": True, "hold": False, "events": []}}
    pack_atlas(
        character_id="gate_test",
        state_frames=frames,
        state_meta=meta,
        tier="standard",
        cell=(192, 192),
        pivot=(96, 184),
        source_lineage={"origin": "local_import", "inputs": []},
        license_info={"code": "MIT", "assets": "OWNER-RIGHTS-RESERVED"},
        output_dir=tmp_path,
    )
    manifest_path = tmp_path / "manifest.json"
    clean_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    # Decoupled fail-closed gates even when technically valid
    res_clean = validate_bundle(tmp_path)
    assert res_clean.ok is True
    assert res_clean.gates["technical_export_valid"] is True
    assert res_clean.gates["contract_compatible"] is False
    assert res_clean.gates["owner_approved"] is False
    assert res_clean.gates["production_ready"] is False

    # Even with owner_approved=True, without contract_compatible=True -> production_ready stays False
    res_owner_only = validate_bundle(tmp_path, owner_approved=True)
    assert res_owner_only.gates["owner_approved"] is True
    assert res_owner_only.gates["production_ready"] is False

    # Only when technical + contract + owner + no alias + no vfx -> production_ready True
    res_all = validate_bundle(
        tmp_path,
        owner_approved=True,
        profile_check={"contract_compatible": True, "runtime_contract_status": "COMPATIBLE_LEGACY_9STATE"},
    )
    assert res_all.gates["production_ready"] is True

    # Unknown action event
    unk_ev = json.loads(json.dumps(clean_manifest))
    unk_ev["states"]["idle"]["events"] = [{"name": "totally_fake_event", "frame": 0}]
    manifest_path.write_text(json.dumps(unk_ev), encoding="utf-8")
    assert any(e["code"] == "UNKNOWN_EVENT" for e in validate_bundle(tmp_path).errors)

    # Duplicate event
    dup_ev = json.loads(json.dumps(clean_manifest))
    dup_ev["states"]["idle"]["events"] = [
        {"name": "hit", "frame": 0},
        {"name": "hit", "frame": 0},
    ]
    manifest_path.write_text(json.dumps(dup_ev), encoding="utf-8")
    assert any(e["code"] == "DUPLICATE_EVENT" for e in validate_bundle(tmp_path).errors)

    # Multiple events on same frame
    same_frame_ev = json.loads(json.dumps(clean_manifest))
    same_frame_ev["states"]["idle"]["events"] = [
        {"name": "hit", "frame": 0},
        {"name": "sfx", "frame": 0},
    ]
    manifest_path.write_text(json.dumps(same_frame_ev), encoding="utf-8")
    assert any(e["code"] == "DUPLICATE_EVENT_FRAME" for e in validate_bundle(tmp_path).errors)

    # Unordered page indices
    unord = json.loads(json.dumps(clean_manifest))
    unord["pages"] = [
        {**clean_manifest["pages"][0], "index": 1},
        {**clean_manifest["pages"][0], "index": 0, "path": "gate_test_other.png"},
    ]
    manifest_path.write_text(json.dumps(unord), encoding="utf-8")
    assert any(e["code"] == "UNORDERED_PAGES" for e in validate_bundle(tmp_path).errors)

    # Leading-zero map key
    lead_zero = json.loads(json.dumps(clean_manifest))
    p0 = dict(clean_manifest["pages"][0])
    p0.pop("index")
    lead_zero["pages"] = {"01": p0}
    manifest_path.write_text(json.dumps(lead_zero), encoding="utf-8")
    assert any(e["code"] == "INVALID_PAGE_INDEX" for e in validate_bundle(tmp_path).errors)

    # Malformed JSON constant (NaN)
    manifest_path.write_text('{"id": "gate_test", "fps": NaN}', encoding="utf-8")
    assert any(e["code"] == "INVALID_JSON" for e in validate_bundle(tmp_path).errors)

    # Case collision in state names
    case_st = json.loads(json.dumps(clean_manifest))
    case_st["states"]["Idle"] = dict(case_st["states"]["idle"])
    manifest_path.write_text(json.dumps(case_st), encoding="utf-8")
    assert any(e["code"] == "CASE_COLLISION" for e in validate_bundle(tmp_path).errors)

    # Actual 1px gutter check violation (rects touching at x=194 vs x=2+192=194)
    no_gutter = json.loads(json.dumps(clean_manifest))
    no_gutter["states"]["idle"]["frames"][1] = [194, 2, 192, 192, 0]
    manifest_path.write_text(json.dumps(no_gutter), encoding="utf-8")
    res_gutter = validate_bundle(tmp_path, min_gutter_px=1)
    assert any(e["code"] == "GUTTER_VIOLATION" for e in res_gutter.errors)

    # v2.0.0 schema with separated identity fields and presentation-only event_cues
    v2_dir = tmp_path / "v2_bundle"
    pack_atlas(
        character_id="hero_alpha",
        state_frames=frames,
        state_meta=meta,
        tier="elite",
        cell=(192, 192),
        pivot=(96, 184),
        source_lineage={"origin": "local_import", "inputs": []},
        license_info={"code": "MIT", "assets": "OWNER-RIGHTS-RESERVED"},
        output_dir=v2_dir,
        schema_version="2.0.0",
        profile="authoring_highres",
        profile_version="1.0.0",
        filename_stem="hero_alpha_v2",
        identity={
            "character_id": "hero_alpha",
            "content_id": "content_hero_01",
            "ast_art_id": "AST-001",
            "sprite_key": "hero_alpha_key",
            "entity_id": "ent_hero_01",
            "filename_stem": "hero_alpha_v2",
        },
        event_cues=[{"state": "idle", "frame": 0, "cue": "footstep", "authority": "presentation_only"}],
    )
    res_v2 = validate_bundle(v2_dir)
    assert res_v2.ok is True, res_v2.errors
    assert res_v2.summary["schema_version"] == "2.0.0"
    assert (v2_dir / "hero_alpha_v2.png").is_file()

    # Sibling build_report.json vfx_separation_required_states MUST propagate into validate_bundle gates (v1.0.0)
    manifest_path.write_text(json.dumps(clean_manifest, indent=2, sort_keys=True), encoding="utf-8")
    (tmp_path / "build_report.json").write_text(
        json.dumps({"normalization": {"summary": {"vfx_separation_required_states": ["ultimate"]}}}),
        encoding="utf-8",
    )
    res_vfx = validate_bundle(
        tmp_path,
        owner_approved=True,
        profile_check={"contract_compatible": True, "runtime_contract_status": "COMPATIBLE_LEGACY_9STATE"},
    )
    assert res_vfx.summary["vfx_separation_required"] is True
    assert res_vfx.gates["production_ready"] is False
    assert "vfx_separation_required" in res_vfx.gates["block_reasons"]


def test_find_repo_root_prefers_package_over_foreign_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """find_repo_root resolves bundled configs/profiles/ even when cwd is another checkout lacking profiles."""
    from character_pixel.config import find_repo_root
    from character_pixel.pipeline.profiles import load_profile

    foreign = tmp_path / "foreign_checkout"
    (foreign / "schemas").mkdir(parents=True)
    (foreign / "pyproject.toml").write_text("[project]\nname='other'\n", encoding="utf-8")
    (foreign / "schemas" / "manifest.schema.json").write_text("{}", encoding="utf-8")
    monkeypatch.chdir(foreign)

    root = find_repo_root()
    assert (root / "configs" / "profiles" / "apl_legacy_9state.json").is_file()
    prof = load_profile("apl_legacy_9state")
    assert prof.profile_id == "apl_legacy_9state"
