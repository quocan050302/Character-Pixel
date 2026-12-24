"""Permanent CP-05.2.2-HF1 runtime contract integrity regression suite.

Verifies fail-closed enforcement across BOTH ``verify_runtime_only_playback`` and
the independent serialized consumer ``consume_runtime_package`` in directory AND
ZIP modes using synthetic multi-archetype production packages exported by
``export_minimal_runtime_package``.

Archetypes covered (independent expected values computed from test inputs):
- Standard hero with twin VFX layers reusing the same ``effect_id`` (distinct
  ``instance_index``, ``start_offset_ms``, ``layer_order``) and a body-only skill.
- 2-phase Boss with a shared skill across ``phase_1``/``phase_2``, a
  ``phase_2``-only skill, own combat clips per phase, and
  ``intentional_scale_factor=1.1`` on ``phase_2``.
"""

from __future__ import annotations

from fractions import Fraction
import hashlib
import json
import shutil
from pathlib import Path
from typing import Any, Callable
import zipfile

import numpy as np
import pytest
from PIL import Image

from character_pixel import CANONICAL_STATE_ORDER
from character_pixel.factory import (
    FactoryError,
    add_phase,
    add_skill,
    add_vfx_component,
    build_exact_timeline_schedule,
    build_identity_lock,
    build_project,
    create_animation_plan,
    dispatch_state_job,
    export_minimal_runtime_package,
    import_job_result,
    init_project,
    load_skill_set,
    normalize_component_sheet,
    normalize_phase_sheet,
    propose_skill_set,
    register_canonical_candidate,
    resolve_frame_index_exact,
    resolve_vfx_anchor_point,
    update_skill,
    validate_executable_timing,
    verify_event_marker_crossings_exact,
    verify_runtime_only_playback,
)
from character_pixel.factory.playback_contract import validate_body_transform
from character_pixel.factory.security import loads_strict_json
from character_pixel.integrations.apl.runtime_consumer import consume_runtime_package


# ---------------------------------------------------------------------------
# Deterministic synthetic asset & checksum helpers (self-contained)
# ---------------------------------------------------------------------------


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _png_hash_map(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): _sha256_file(p)
        for p in sorted(root.rglob("*.png"))
        if p.is_file()
    }


def _rewrite_sha256sums(pkg_dir: Path) -> None:
    lines: list[str] = []
    for p in sorted(pkg_dir.rglob("*")):
        if not p.is_file() or p.name == "SHA256SUMS.txt":
            continue
        lines.append(f"{_sha256_file(p)}  {p.relative_to(pkg_dir).as_posix()}")
    (pkg_dir / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _zip_dir(src_dir: Path, zip_path: Path) -> Path:
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(src_dir.rglob("*")):
            if p.is_file():
                zf.write(p, p.relative_to(src_dir).as_posix())
    return zip_path


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2, sort_keys=False) + "\n", encoding="utf-8")


def _write_raw_and_rehash(pkg_dir: Path, rel_path: str, raw_text: str) -> None:
    (pkg_dir / rel_path).write_text(raw_text, encoding="utf-8")
    _rewrite_sha256sums(pkg_dir)


def _make_keyed_sheet(
    path: Path,
    *,
    rows: int,
    cols: int,
    cell: int = 48,
    fg_base: tuple[int, int, int] = (90, 130, 210),
    fmt: str = "PNG",
    shape: str = "box",
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    w, h = cols * cell, rows * cell
    arr = np.zeros((h, w, 3), dtype=np.uint8)
    arr[:, :] = (0, 255, 0)
    idx = 0
    for r in range(rows):
        for c in range(cols):
            x0, y0 = c * cell, r * cell
            tint = (
                min(240, fg_base[0] + (idx * 17) % 60),
                min(240, fg_base[1] + (idx * 23) % 60),
                min(240, fg_base[2] + (idx * 11) % 60),
            )
            if shape == "ring":
                yy, xx = np.ogrid[:cell, :cell]
                cx, cy = cell // 2, cell // 2
                outer = max(6, min(cell // 2 - 4, 8 + idx * 2))
                inner = max(2, outer - 4)
                dist2 = (xx - cx) ** 2 + (yy - cy) ** 2
                mask = (dist2 <= outer**2) & (dist2 >= inner**2)
                arr[y0 : y0 + cell, x0 : x0 + cell][mask] = tint
            elif shape == "slash":
                for step in range(8, cell - 8):
                    sy = y0 + max(4, min(cell - 5, cell - 10 - step + (idx % 4)))
                    sx = x0 + max(4, min(cell - 5, step))
                    arr[sy - 2 : sy + 3, sx - 2 : sx + 3] = tint
            else:
                shift = idx % 3
                arr[y0 + 10 + shift : y0 + cell - 4, x0 + 12 + shift : x0 + cell - 12 - shift] = tint
            idx += 1
    img = Image.fromarray(arr, mode="RGB")
    if fmt.upper() == "JPEG":
        img.save(path, format="JPEG", quality=95)
    else:
        img.save(path, format="PNG")
    return path


def _make_9state_project(
    root: Path,
    scratch: Path,
    cid: str,
    *,
    tier: str = "standard",
    role: str = "melee",
    cell: tuple[int, int] = (48, 48),
    pivot: tuple[int, int] = (24, 44),
    fg_base: tuple[int, int, int] = (90, 120, 210),
) -> Path:
    init_project(
        root,
        cid,
        tier=tier,
        role=role,
        cell=cell,
        pivot=pivot,
        state_selection=list(CANONICAL_STATE_ORDER),
    )
    can = _make_keyed_sheet(scratch / f"{cid}_can.png", rows=1, cols=1, cell=cell[0], fg_base=fg_base)
    register_canonical_candidate(root, cid, can)
    build_identity_lock(root, cid)
    create_animation_plan(root, cid)
    grid_map = {
        "idle": (2, 3),
        "run": (2, 3),
        "attack": (2, 3),
        "cast": (2, 4),
        "ultimate": (2, 5),
        "hit": (1, 3),
        "defeat": (2, 3),
        "victory": (2, 3),
        "awaken": (3, 4),
    }
    for st in CANONICAL_STATE_ORDER:
        gr, gc = grid_map[st]
        j = dispatch_state_job(root, cid, st)
        import_job_result(
            root,
            cid,
            j["job_id"],
            _make_keyed_sheet(scratch / f"{cid}_{st}.png", rows=gr, cols=gc, cell=cell[0], fg_base=fg_base),
        )
    build_project(root, cid, export_previews_flag=True)
    return root / cid


def _add_vfx(
    root: Path,
    scratch: Path,
    cid: str,
    effect_id: str,
    *,
    rows: int = 2,
    cols: int = 3,
    fps: float = 12.0,
    fg_base: tuple[int, int, int] = (230, 90, 50),
    shape: str = "ring",
    layer: str = "front",
) -> None:
    fx_src = _make_keyed_sheet(
        scratch / f"{cid}_{effect_id}.jpg",
        rows=rows,
        cols=cols,
        cell=48,
        fg_base=fg_base,
        fmt="JPEG",
        shape=shape,
    )
    add_vfx_component(
        root,
        cid,
        {
            "effect_id": effect_id,
            "kind": "vfx",
            "display_name": effect_id.replace("_", " ").title(),
            "layer": layer,
            "fps": fps,
            "frame_count": rows * cols,
            "grid": [rows, cols],
            "anchor_offset": [0, 0],
            "start_offset_ms": 0,
        },
        sheet_image=fx_src,
    )
    assert normalize_component_sheet(root, cid, effect_id, grid=[rows, cols])["ok"] is True


def _add_phase_with_own_clips(
    root: Path,
    pdir: Path,
    cid: str,
    phase_id: str,
    *,
    order: int,
    active_skill_ids: list[str],
    common_skill_ids: list[str],
    next_phase_id: str | None = None,
    include_transition: bool = True,
    transition_vfx_ref: str | None = None,
    fg_base: tuple[int, int, int] = (160, 70, 210),
    intentional_scale_factor: float | None = None,
) -> None:
    app_rel = f"phases/{phase_id}/appearance.jpg"
    _make_keyed_sheet(pdir / app_rel, rows=1, cols=1, cell=48, fmt="JPEG", fg_base=fg_base)
    tr_rel: str | None = None
    if include_transition:
        tr_rel = f"phases/{phase_id}/transition.jpg"
        _make_keyed_sheet(pdir / tr_rel, rows=2, cols=3, cell=48, fmt="JPEG", fg_base=(fg_base[0], 110, 180))
    combat_clips: dict[str, dict[str, Any]] = {}
    for st, gr, gc in (("idle", 2, 3), ("attack", 2, 3), ("cast", 2, 4), ("ultimate", 2, 5), ("hit", 1, 3), ("defeat", 2, 3)):
        rel = f"phases/{phase_id}/{st}.jpg"
        _make_keyed_sheet(
            pdir / rel,
            rows=gr,
            cols=gc,
            cell=48,
            fmt="JPEG",
            fg_base=fg_base,
            shape="slash" if st == "attack" else "box",
        )
        combat_clips[st] = {"sheet_path": rel, "grid": [gr, gc], "fps": 12, "loop": st == "idle", "hold": st == "defeat"}
    spec: dict[str, Any] = {
        "phase_id": phase_id,
        "order": order,
        "display_name": phase_id.replace("_", " ").title(),
        "active_skill_ids": active_skill_ids,
        "common_skill_ids": common_skill_ids,
        "phase_appearance_ref": app_rel,
        "appearance_grid": [1, 1],
        "combat_clips": combat_clips,
        "transition_vfx_ref": transition_vfx_ref,
        "next_phase_id": next_phase_id,
    }
    if tr_rel is not None:
        spec["transition_animation_ref"] = tr_rel
        spec["transition_grid"] = [2, 3]
    if intentional_scale_factor is not None:
        spec["intentional_scale_factor"] = intentional_scale_factor
    add_phase(root, cid, spec)
    normalize_phase_sheet(root, cid, phase_id, sheet_kind="all")


# ---------------------------------------------------------------------------
# Module-scoped synthetic production bundles (fast, deterministic)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def standard_bundle(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    """Standard hero with twin VFX layers (same effect_id) + body-only skill."""
    base = tmp_path_factory.mktemp("hf1_std")
    root = base / "projects"
    scratch = base / "scratch"
    cid = "hf1_std_hero"
    _make_9state_project(root, scratch, cid, tier="standard", role="melee", cell=(48, 48), pivot=(24, 44))
    _add_vfx(root, scratch, cid, "slash_fx", rows=2, cols=3, fps=12.0, shape="slash")
    # Body-only skill + twin-VFX skill reusing slash_fx twice
    add_skill(
        root,
        cid,
        {
            "skill_id": "twin_slash",
            "display_name": "Twin Slash",
            "slot": "attack",
            "clip_refs": {"body_state": "attack"},
            "uses_vfx": ["slash_fx"],
            "art_status": "VERIFIED",
            "vfx_layers": [
                {"effect_id": "slash_fx", "layer_order": "behind", "start_offset_ms": 0, "anchor": "body_center"},
                {"effect_id": "slash_fx", "layer_order": "front", "start_offset_ms": 100, "anchor": "body_center"},
            ],
            "events": [
                {"name": "impact_visual", "frame": 2, "category": "visual_only", "authoritative_damage": False},
            ],
        },
    )
    add_skill(
        root,
        cid,
        {
            "skill_id": "palm_guard",
            "display_name": "Palm Guard",
            "slot": "cast",
            "clip_refs": {"body_state": "cast"},
            "uses_vfx": [],
            "body_only_skill": True,
            "vfx_applicable": False,
            "art_status": "VERIFIED",
            "vfx_layers": [],
        },
    )
    rt_dir = base / f"{cid}_rt"
    res = export_minimal_runtime_package(root, cid, rt_dir, mode="production")
    assert res["ok"] is True, res
    return {
        "projects_root": root,
        "cid": cid,
        "rt_dir": rt_dir,
        "png_hashes": _png_hash_map(rt_dir),
        "expected_variants": {"twin_slash", "palm_guard"},
        "expected_layers": {"twin_slash": 2, "palm_guard": 0},
        "expected_body_frames": {"twin_slash": 6, "palm_guard": 8},
    }


@pytest.fixture(scope="module")
def boss_bundle(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    """2-phase Boss with shared skill + phase_2-only skill + VFX + scale 1.1."""
    base = tmp_path_factory.mktemp("hf1_boss")
    root = base / "projects"
    scratch = base / "scratch"
    cid = "hf1_boss"
    pdir = _make_9state_project(root, scratch, cid, tier="boss", role="boss", cell=(64, 64), pivot=(32, 60))
    _add_vfx(root, scratch, cid, "eclipse_fx", rows=2, cols=3, fps=12.0, shape="ring")
    propose_skill_set(root, cid, tier="boss", role="boss", count=2)
    skills = list(load_skill_set(root, cid)["skills"].keys())
    assert len(skills) >= 2
    shared_sid, p2_only_sid = skills[0], skills[1]
    update_skill(
        root,
        cid,
        shared_sid,
        {
            "phase_ids": ["phase_1", "phase_2"],
            "art_status": "VERIFIED",
            "vfx_layers": [
                {"effect_id": "eclipse_fx", "layer_order": "front", "start_offset_ms": 0, "anchor": "body_center"},
            ],
            "events": [
                {"name": "boss_hit_visual", "frame": 2, "category": "visual_only", "authoritative_damage": False},
            ],
        },
    )
    update_skill(
        root,
        cid,
        p2_only_sid,
        {
            "phase_ids": ["phase_2"],
            "art_status": "VERIFIED",
            "vfx_layers": [
                {"effect_id": "eclipse_fx", "layer_order": "front", "start_offset_ms": 50, "anchor": "body_center"},
            ],
        },
    )
    _add_phase_with_own_clips(
        root,
        pdir,
        cid,
        "phase_1",
        order=0,
        active_skill_ids=[shared_sid],
        common_skill_ids=[],
        next_phase_id="phase_2",
        include_transition=False,
        transition_vfx_ref="eclipse_fx",
        fg_base=(80, 100, 200),
    )
    _add_phase_with_own_clips(
        root,
        pdir,
        cid,
        "phase_2",
        order=1,
        active_skill_ids=[p2_only_sid],
        common_skill_ids=[shared_sid],
        next_phase_id=None,
        include_transition=True,
        transition_vfx_ref="eclipse_fx",
        fg_base=(180, 50, 210),
        intentional_scale_factor=1.1,
    )
    rt_dir = base / f"{cid}_rt"
    res = export_minimal_runtime_package(root, cid, rt_dir, mode="production")
    assert res["ok"] is True, res
    return {
        "projects_root": root,
        "cid": cid,
        "rt_dir": rt_dir,
        "shared_sid": shared_sid,
        "p2_only_sid": p2_only_sid,
        "png_hashes": _png_hash_map(rt_dir),
        "expected_variants": {f"{shared_sid}@phase_1", f"{shared_sid}@phase_2", f"{p2_only_sid}@phase_2"},
    }


def _clone_pkg(src: Path, dst: Path) -> Path:
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst)
    return dst


def _assert_both_fail_closed(
    pkg_dir: Path,
    tmp_path: Path,
    expected_codes: set[str],
    *,
    label: str,
    check_consumer: bool = True,
    consumer_expected_codes: set[str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Assert checksum-valid mutation fails closed in dir+ZIP on verifier (and consumer)."""
    zip_path = _zip_dir(pkg_dir, tmp_path / f"{label}.zip")

    v_dir = verify_runtime_only_playback(pkg_dir)
    v_zip = verify_runtime_only_playback(zip_path)
    for mode, v in (("dir", v_dir), ("zip", v_zip)):
        assert v["ok"] is False, f"{label} verifier {mode} unexpectedly passed: {v}"
        assert v["production_ok"] is False, f"{label} verifier {mode} production_ok != False"
        assert v.get("badge") != "PRODUCTION_VERIFIED", f"{label} verifier {mode} kept PRODUCTION_VERIFIED badge"
        codes = set(v.get("blocker_codes") or [])
        assert expected_codes.issubset(codes), (
            f"{label} verifier {mode} expected {sorted(expected_codes)}, got {sorted(codes)}"
        )

    c_dir = None
    if check_consumer:
        c_exp = consumer_expected_codes if consumer_expected_codes is not None else expected_codes
        c_dir = consume_runtime_package(pkg_dir)
        c_zip = consume_runtime_package(zip_path)
        for mode, c in (("dir", c_dir), ("zip", c_zip)):
            assert c["ok"] is False, f"{label} consumer {mode} unexpectedly passed: {c}"
            assert c["production_ok"] is False, f"{label} consumer {mode} production_ok != False"
            codes = set(c.get("blocker_codes") or [])
            assert c_exp.intersection(codes), (
                f"{label} consumer {mode} expected one of {sorted(c_exp)}, got {sorted(codes)}"
            )
    return v_dir, c_dir


# ---------------------------------------------------------------------------
# 1. Positive controls (Standard + Twin VFX + Body-only + 2-phase Boss)
# ---------------------------------------------------------------------------


def test_positive_controls_dir_zip_and_png_byte_identity(
    standard_bundle: dict[str, Any],
    boss_bundle: dict[str, Any],
    tmp_path: Path,
) -> None:
    for name, bundle in (("standard", standard_bundle), ("boss", boss_bundle)):
        rt_dir = bundle["rt_dir"]
        zip_path = _zip_dir(rt_dir, tmp_path / f"{name}_pos.zip")

        for mode, target in (("dir", rt_dir), ("zip", zip_path)):
            v = verify_runtime_only_playback(target)
            assert v["ok"] is True, f"{name} verifier {mode}: {v.get('blocker_codes')}"
            assert v["production_ok"] is True
            assert v["badge"] == "PRODUCTION_VERIFIED"
            assert v["playback_contract_version"] == "1.2.0"
            assert v["raw_jpeg_count"] == 0

            c = consume_runtime_package(target)
            assert c["ok"] is True, f"{name} consumer {mode}: {c.get('blockers')}"
            assert c["production_ok"] is True
            got_variants = {var["variant_key"] for var in c["variants"]}
            assert got_variants == bundle["expected_variants"]
            for var in c["variants"]:
                assert var["source_frame_coverage"]["ok"] is True

        # PNGs remain byte-identical after verification & consumption
        assert _png_hash_map(rt_dir) == bundle["png_hashes"]

    # Standard bundle specific: twin VFX instances distinct & body-only has 0 layers
    c_std = consume_runtime_package(standard_bundle["rt_dir"])
    by_var = {v["variant_key"]: v for v in c_std["variants"]}
    twin_vfx_cov = by_var["twin_slash"]["source_frame_coverage"]["vfx_instances"]
    assert len(twin_vfx_cov) == 2
    assert twin_vfx_cov[0]["effect_id"] == twin_vfx_cov[1]["effect_id"] == "slash_fx"
    assert twin_vfx_cov[0]["instance_id"] != twin_vfx_cov[1]["instance_id"]
    assert twin_vfx_cov[0]["ok"] and twin_vfx_cov[1]["ok"]
    assert by_var["palm_guard"]["source_frame_coverage"]["vfx_instances"] == []


# ---------------------------------------------------------------------------
# 2. Parametrized N01..N07 strict fail-closed tests (valid SHA256SUMS.txt!)
# ---------------------------------------------------------------------------


def _mut_n01_conflicting_body_transform(pkg_dir: Path) -> None:
    rm = _read_json(pkg_dir / "runtime_manifest.json")
    first_key = sorted(rm["body_transforms"].keys())[0]
    ls = rm["body_transforms"][first_key]["logical_size"]
    rm["body_transforms"][first_key]["logical_size"] = [int(ls[0]) + 17, int(ls[1]) + 17]
    _write_json(pkg_dir / "runtime_manifest.json", rm)


def _mut_n02_missing_executable_timing(pkg_dir: Path) -> None:
    rm = _read_json(pkg_dir / "runtime_manifest.json")
    rm.pop("executable_timings", None)
    _write_json(pkg_dir / "runtime_manifest.json", rm)


def _mut_n03_conflicting_secondary_timing(pkg_dir: Path) -> None:
    ss = _read_json(pkg_dir / "skills" / "skill_set.json")
    sid = "twin_slash"
    ss["skills"][sid]["executable_timing"]["body_fps_rational"] = "24/1"
    ss["skills"][sid]["executable_timing"]["body_fps"] = 24.0
    _write_json(pkg_dir / "skills" / "skill_set.json", ss)


def _mut_n04_empty_timing_object(pkg_dir: Path) -> None:
    rm = _read_json(pkg_dir / "runtime_manifest.json")
    rm["executable_timings"]["twin_slash"] = {}
    _write_json(pkg_dir / "runtime_manifest.json", rm)


def _mut_n05_missing_body_transform(pkg_dir: Path) -> None:
    rm = _read_json(pkg_dir / "runtime_manifest.json")
    rm["body_transforms"].pop("skill:twin_slash", None)
    _write_json(pkg_dir / "runtime_manifest.json", rm)


def _mut_n06_unsupported_playback_version(pkg_dir: Path) -> None:
    rm = _read_json(pkg_dir / "runtime_manifest.json")
    rm["playback_contract_version"] = "999.0.0"
    _write_json(pkg_dir / "runtime_manifest.json", rm)


def _mut_n07_conflicting_numeric_rational_fps(pkg_dir: Path) -> None:
    rm = _read_json(pkg_dir / "runtime_manifest.json")
    et = rm["executable_timings"]["twin_slash"]
    et["body_fps_rational"] = "12/1"
    et["body_fps"] = 99.0
    _write_json(pkg_dir / "runtime_manifest.json", rm)


N01_TO_N07_CASES: list[tuple[str, str, Callable[[Path], None], set[str], set[str]]] = [
    ("N01", "CONFLICTING_BODY_TRANSFORM", _mut_n01_conflicting_body_transform, {"BODY_TRANSFORM_CONFLICT"}, {"BODY_TRANSFORM_CONFLICT"}),
    ("N02", "MISSING_EXECUTABLE_TIMING", _mut_n02_missing_executable_timing, {"RUNTIME_CONTRACT_MISSING"}, {"RUNTIME_CONTRACT_MISSING"}),
    ("N03", "CONFLICTING_SECONDARY_TIMING", _mut_n03_conflicting_secondary_timing, {"TIMING_CONTRACT_CONFLICT"}, {"TIMING_CONTRACT_CONFLICT"}),
    ("N04", "EMPTY_TIMING_OBJECT", _mut_n04_empty_timing_object, {"RUNTIME_CONTRACT_MISSING", "TIMING_CONTRACT_CONFLICT"}, {"RUNTIME_CONTRACT_MISSING"}),
    ("N05", "MISSING_BODY_TRANSFORM", _mut_n05_missing_body_transform, {"BODY_TRANSFORM_MISSING", "SKILL_COVERAGE_INCOMPLETE"}, {"BODY_TRANSFORM_MISSING"}),
    ("N06", "UNSUPPORTED_PLAYBACK_VERSION", _mut_n06_unsupported_playback_version, {"PLAYBACK_CONTRACT_UNSUPPORTED"}, {"PLAYBACK_CONTRACT_UNSUPPORTED"}),
    ("N07", "CONFLICTING_NUMERIC_RATIONAL_FPS", _mut_n07_conflicting_numeric_rational_fps, {"TIMING_CONTRACT_CONFLICT"}, {"TIMING_CONTRACT_CONFLICT"}),
]


@pytest.mark.parametrize("case_id,mut_name,mut_fn,verifier_codes,consumer_codes", N01_TO_N07_CASES, ids=[c[0] for c in N01_TO_N07_CASES])
def test_n01_to_n07_fail_closed_dir_and_zip(
    standard_bundle: dict[str, Any],
    tmp_path: Path,
    case_id: str,
    mut_name: str,
    mut_fn: Callable[[Path], None],
    verifier_codes: set[str],
    consumer_codes: set[str],
) -> None:
    pkg = _clone_pkg(standard_bundle["rt_dir"], tmp_path / f"{case_id}_{mut_name}")
    mut_fn(pkg)
    _rewrite_sha256sums(pkg)

    v_res, c_res = _assert_both_fail_closed(
        pkg,
        tmp_path,
        verifier_codes,
        label=case_id,
        check_consumer=True,
        consumer_expected_codes=consumer_codes,
    )
    assert c_res is not None
    assert consumer_codes.issubset(set(c_res["blocker_codes"]))
    if case_id == "N06":
        assert v_res["playback_contract_version"] == "999.0.0"
        assert c_res["summary"]["playback_contract_version"] == "999.0.0"


# ---------------------------------------------------------------------------
# 3. Additional Section 3.2 negative & invariant tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "label,mut_fn,expected_codes",
    [
        (
            "unsupported_schema_version",
            lambda rm: rm.__setitem__("schema_version", "99.0.0"),
            {"RUNTIME_SCHEMA_UNSUPPORTED"},
        ),
        (
            "missing_playback_contract_version",
            lambda rm: rm.pop("playback_contract_version", None),
            {"PLAYBACK_CONTRACT_UNSUPPORTED"},
        ),
        (
            "unsupported_timebase_unit",
            lambda rm: rm.__setitem__("timebase_unit", "floating_seconds"),
            {"PLAYBACK_CONTRACT_UNSUPPORTED"},
        ),
        (
            "null_executable_timings",
            lambda rm: rm.__setitem__("executable_timings", None),
            {"RUNTIME_CONTRACT_MISSING"},
        ),
        (
            "empty_executable_timings_dict",
            lambda rm: rm.__setitem__("executable_timings", {}),
            {"RUNTIME_CONTRACT_MISSING"},
        ),
        (
            "missing_nested_body_duration_ms_rational",
            lambda rm: rm["executable_timings"]["twin_slash"].pop("body_duration_ms_rational", None),
            {"TIMING_CONTRACT_CONFLICT"},
        ),
        (
            "bool_as_int_body_frame_count",
            lambda rm: rm["executable_timings"]["twin_slash"].__setitem__("body_frame_count", True),
            {"INVALID_PLAYBACK_TIMING"},
        ),
        (
            "zero_denominator_rational",
            lambda rm: rm["executable_timings"]["twin_slash"].__setitem__("body_fps_rational", "12/0"),
            {"INVALID_PLAYBACK_TIMING"},
        ),
        (
            "orphan_variant_key",
            lambda rm: rm["executable_timings"].__setitem__(
                "ghost_skill", dict(rm["executable_timings"]["twin_slash"])
            ),
            {"TIMING_CONTRACT_CONFLICT"},
        ),
    ],
)
def test_manifest_schema_structural_and_type_mutations(
    standard_bundle: dict[str, Any],
    tmp_path: Path,
    label: str,
    mut_fn: Callable[[dict[str, Any]], Any],
    expected_codes: set[str],
) -> None:
    pkg = _clone_pkg(standard_bundle["rt_dir"], tmp_path / label)
    rm = _read_json(pkg / "runtime_manifest.json")
    mut_fn(rm)
    _write_json(pkg / "runtime_manifest.json", rm)
    _rewrite_sha256sums(pkg)

    v = verify_runtime_only_playback(pkg)
    assert v["ok"] is False and v["production_ok"] is False, f"{label}: {v}"
    assert expected_codes.intersection(set(v["blocker_codes"])), f"{label}: got {v['blocker_codes']}"

    c = consume_runtime_package(pkg)
    assert c["ok"] is False and c["production_ok"] is False, f"{label} consumer: {c}"


def test_strict_json_rejects_duplicate_keys_and_nan_inf(
    standard_bundle: dict[str, Any],
    tmp_path: Path,
) -> None:
    with pytest.raises(FactoryError):
        loads_strict_json('{"a": 1, "a": 2}', source_name="dup.json")
    with pytest.raises(FactoryError):
        loads_strict_json('{"x": NaN}', source_name="nan.json")
    with pytest.raises(FactoryError):
        loads_strict_json('{"x": Infinity}', source_name="inf.json")

    # Duplicate key inside runtime_manifest.json
    pkg_dup = _clone_pkg(standard_bundle["rt_dir"], tmp_path / "dup_key_pkg")
    raw = (pkg_dup / "runtime_manifest.json").read_text(encoding="utf-8")
    raw_dup = raw.replace('"package_kind": "minimal_runtime",', '"package_kind": "minimal_runtime",\n  "package_kind": "minimal_runtime",', 1)
    assert raw_dup != raw
    _write_raw_and_rehash(pkg_dup, "runtime_manifest.json", raw_dup)
    assert verify_runtime_only_playback(pkg_dup)["ok"] is False
    assert consume_runtime_package(pkg_dup)["ok"] is False

    # NaN inside runtime_manifest.json
    pkg_nan = _clone_pkg(standard_bundle["rt_dir"], tmp_path / "nan_pkg")
    raw_nan = raw.replace('"body_fps": 12.0', '"body_fps": NaN', 1)
    if raw_nan == raw:
        raw_nan = raw.replace('"body_fps": 12,', '"body_fps": NaN,', 1)
    assert raw_nan != raw
    _write_raw_and_rehash(pkg_nan, "runtime_manifest.json", raw_nan)
    assert verify_runtime_only_playback(pkg_nan)["ok"] is False
    assert consume_runtime_package(pkg_nan)["ok"] is False


def test_layer_timing_event_and_duplicate_instance_mutations(
    standard_bundle: dict[str, Any],
    tmp_path: Path,
) -> None:
    # 1. Layer float-vs-rational FPS conflict
    pkg_lfps = _clone_pkg(standard_bundle["rt_dir"], tmp_path / "layer_fps_drift")
    rm = _read_json(pkg_lfps / "runtime_manifest.json")
    rm["executable_timings"]["twin_slash"]["layer_timings"][0]["fps"] = 77.0
    _write_json(pkg_lfps / "runtime_manifest.json", rm)
    _rewrite_sha256sums(pkg_lfps)
    _assert_both_fail_closed(pkg_lfps, tmp_path, {"TIMING_CONTRACT_CONFLICT"}, label="layer_fps_drift")

    # 2. Layer duration_ms float drift
    pkg_ldur = _clone_pkg(standard_bundle["rt_dir"], tmp_path / "layer_dur_drift")
    rm = _read_json(pkg_ldur / "runtime_manifest.json")
    rm["executable_timings"]["twin_slash"]["layer_timings"][0]["duration_ms"] = 9999.0
    _write_json(pkg_ldur / "runtime_manifest.json", rm)
    _rewrite_sha256sums(pkg_ldur)
    _assert_both_fail_closed(pkg_ldur, tmp_path, {"TIMING_CONTRACT_CONFLICT"}, label="layer_dur_drift")

    # 3. Duplicate layer instance_id
    pkg_dup_inst = _clone_pkg(standard_bundle["rt_dir"], tmp_path / "dup_inst")
    rm = _read_json(pkg_dup_inst / "runtime_manifest.json")
    layers = rm["executable_timings"]["twin_slash"]["layer_timings"]
    layers[1]["instance_id"] = layers[0]["instance_id"]
    _write_json(pkg_dup_inst / "runtime_manifest.json", rm)
    _rewrite_sha256sums(pkg_dup_inst)
    _assert_both_fail_closed(pkg_dup_inst, tmp_path, {"TIMING_CONTRACT_CONFLICT"}, label="dup_inst")

    # 4. Event timestamp float-vs-rational conflict
    pkg_ev_drift = _clone_pkg(standard_bundle["rt_dir"], tmp_path / "ev_drift")
    rm = _read_json(pkg_ev_drift / "runtime_manifest.json")
    ev = rm["executable_timings"]["twin_slash"]["events"][0]
    ev["time_ms"] = 999.0
    _write_json(pkg_ev_drift / "runtime_manifest.json", rm)
    _rewrite_sha256sums(pkg_ev_drift)
    assert verify_runtime_only_playback(pkg_ev_drift)["ok"] is False
    assert consume_runtime_package(pkg_ev_drift)["ok"] is False

    # 5. Out-of-range event timestamp
    pkg_ev_oor = _clone_pkg(standard_bundle["rt_dir"], tmp_path / "ev_oor")
    rm = _read_json(pkg_ev_oor / "runtime_manifest.json")
    ev = rm["executable_timings"]["twin_slash"]["events"][0]
    ev["time_ms_rational"] = "99999/1"
    ev["time_ms"] = 99999.0
    _write_json(pkg_ev_oor / "runtime_manifest.json", rm)
    _rewrite_sha256sums(pkg_ev_oor)
    _assert_both_fail_closed(pkg_ev_oor, tmp_path, {"INVALID_EVENT_TIMESTAMP"}, label="ev_oor")

    # 6. Duplicate event injected against independent oracle rejected by validator
    rm_dup_ev = _read_json(standard_bundle["rt_dir"] / "runtime_manifest.json")
    orig_et = rm_dup_ev["executable_timings"]["twin_slash"]
    orig_events = list(orig_et["events"])
    et_dup = dict(orig_et)
    ev0 = dict(orig_events[0])
    et_dup["events"] = [ev0, dict(ev0)]
    blockers_dup = validate_executable_timing(
        et_dup,
        actual_body_clip_ref=et_dup["body_clip_ref"],
        actual_body_frame_count=int(et_dup["body_frame_count"]),
        actual_body_fps=et_dup["body_fps_rational"],
        actual_body_loop=bool(et_dup["body_loop"]),
        actual_body_hold=bool(et_dup["body_hold_last_frame"]),
        actual_layer_timings=list(et_dup.get("layer_timings") or []),
        actual_event_markers=orig_events,
    )
    assert len(blockers_dup) > 0
    assert any(b["code"] in {"INVALID_EVENT_TIMESTAMP", "TIMING_CONTRACT_CONFLICT"} for b in blockers_dup)


def test_boss_phase_unscoped_mirror_and_phase2_defeat_fallback(
    boss_bundle: dict[str, Any],
    tmp_path: Path,
) -> None:
    shared_sid = boss_bundle["shared_sid"]

    # 1. Unscoped Boss mirror conflict -> PHASE_VARIANT_CONTRACT_CONFLICT
    pkg_unscoped = _clone_pkg(boss_bundle["rt_dir"], tmp_path / "boss_unscoped")
    ss = _read_json(pkg_unscoped / "skills" / "skill_set.json")
    rm = _read_json(pkg_unscoped / "runtime_manifest.json")
    ss["skills"][shared_sid]["executable_timing"] = dict(rm["executable_timings"][f"{shared_sid}@phase_1"])
    _write_json(pkg_unscoped / "skills" / "skill_set.json", ss)
    _rewrite_sha256sums(pkg_unscoped)
    v_un = verify_runtime_only_playback(pkg_unscoped)
    assert v_un["ok"] is False and v_un["production_ok"] is False
    assert "PHASE_VARIANT_CONTRACT_CONFLICT" in v_un["blocker_codes"]

    # 2. Boss phase_2 defeat falling back to phase_1 -> PHASE_FALLBACK_TO_PHASE1 (B02)
    pkg_fb = _clone_pkg(boss_bundle["rt_dir"], tmp_path / "boss_p2_fallback")
    pm = _read_json(pkg_fb / "phases" / "phase_manifest.json")
    pm["phases"]["phase_2"]["combat_clips"]["defeat"]["atlas_manifest_path"] = "phases/phase_1/combat/defeat/atlas_manifest.json"
    _write_json(pkg_fb / "phases" / "phase_manifest.json", pm)
    _rewrite_sha256sums(pkg_fb)
    v_fb = verify_runtime_only_playback(pkg_fb)
    assert v_fb["ok"] is False and v_fb["production_ok"] is False
    assert "PHASE_FALLBACK_TO_PHASE1" in v_fb["blocker_codes"]

    # Also test variant body_clip_ref pointing to phase_1 on phase_2 skill in consumer
    pkg_fb2 = _clone_pkg(boss_bundle["rt_dir"], tmp_path / "boss_var_fallback")
    rm2 = _read_json(pkg_fb2 / "runtime_manifest.json")
    rm2["executable_timings"][f"{shared_sid}@phase_2"]["body_clip_ref"] = rm2["executable_timings"][f"{shared_sid}@phase_1"]["body_clip_ref"]
    _write_json(pkg_fb2 / "runtime_manifest.json", rm2)
    _rewrite_sha256sums(pkg_fb2)
    c_fb2 = consume_runtime_package(pkg_fb2)
    assert c_fb2["ok"] is False
    assert "PHASE_FALLBACK_TO_PHASE1" in c_fb2["blocker_codes"]


def test_invalid_anchor_and_body_only_vs_uses_vfx_zero_layers(
    standard_bundle: dict[str, Any],
    tmp_path: Path,
) -> None:
    # 1. Invalid named anchor rejected directly and inside runtime package
    with pytest.raises(FactoryError):
        resolve_vfx_anchor_point(
            anchor_name="nonexistent_magic_socket",
            body_transform={
                "native_size": [48, 48],
                "logical_size": [48, 48],
                "landmark_bbox": [8, 8, 40, 44],
                "uniform_scale": 1.0,
                "logical_pivot": [24, 44],
                "foot_baseline_y": 44,
                "facing": "right",
            },
            body_root_xy=(100, 100),
        )

    pkg_anch = _clone_pkg(standard_bundle["rt_dir"], tmp_path / "bad_anchor")
    rm = _read_json(pkg_anch / "runtime_manifest.json")
    rm["executable_timings"]["twin_slash"]["layer_timings"][0]["anchor"] = "bogus_socket_xyz"
    _write_json(pkg_anch / "runtime_manifest.json", rm)
    _rewrite_sha256sums(pkg_anch)
    v_a = verify_runtime_only_playback(pkg_anch)
    c_a = consume_runtime_package(pkg_anch)
    assert v_a["ok"] is False and any(code in v_a["blocker_codes"] for code in ("VFX_ANCHOR_UNRESOLVED", "ANCHOR_CONTRACT_CONFLICT"))
    assert c_a["ok"] is False and any(code in c_a["blocker_codes"] for code in ("VFX_ANCHOR_UNRESOLVED", "ANCHOR_CONTRACT_CONFLICT"))

    # 2. Body-only valid (palm_guard uses_vfx=False, 0 layers) vs uses_vfx=True with 0 layers rejected
    pkg_zero_vfx = _clone_pkg(standard_bundle["rt_dir"], tmp_path / "zero_vfx_when_required")
    rm_z = _read_json(pkg_zero_vfx / "runtime_manifest.json")
    rm_z["executable_timings"]["twin_slash"]["layer_timings"] = []
    rm_z["executable_timings"]["twin_slash"]["composite_duration_ms_rational"] = rm_z["executable_timings"]["twin_slash"]["body_duration_ms_rational"]
    rm_z["executable_timings"]["twin_slash"]["composite_duration_ms"] = rm_z["executable_timings"]["twin_slash"]["body_duration_ms"]
    _write_json(pkg_zero_vfx / "runtime_manifest.json", rm_z)
    _rewrite_sha256sums(pkg_zero_vfx)
    v_z = verify_runtime_only_playback(pkg_zero_vfx)
    assert v_z["ok"] is False and v_z["production_ok"] is False


def test_self_declared_production_ok_badge_rejected(
    standard_bundle: dict[str, Any],
    tmp_path: Path,
) -> None:
    pkg = _clone_pkg(standard_bundle["rt_dir"], tmp_path / "forged_badge")
    rm = _read_json(pkg / "runtime_manifest.json")
    rm["production_ok"] = True
    rm["badge"] = "PRODUCTION_VERIFIED"
    rm.pop("executable_timings", None)
    _write_json(pkg / "runtime_manifest.json", rm)
    _rewrite_sha256sums(pkg)

    _assert_both_fail_closed(pkg, tmp_path, {"RUNTIME_CONTRACT_MISSING"}, label="forged_badge")


def test_staging_rollback_preserves_prior_valid_output(
    standard_bundle: dict[str, Any],
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "persistent_rt_out"
    root = standard_bundle["projects_root"]
    cid = standard_bundle["cid"]
    assert export_minimal_runtime_package(root, cid, out_dir, mode="production")["ok"] is True
    marker = out_dir / "runtime_manifest.json"
    before_bytes = marker.read_bytes()
    before_hashes = _png_hash_map(out_dir)

    # Corrupt project skill_set to force strict production export failure (restore after)
    ss_path = root / cid / "skill_set.json"
    ss_backup = ss_path.read_bytes()
    try:
        ss = _read_json(ss_path)
        ss["skills"]["twin_slash"]["vfx_layers"][0]["anchor"] = "invalid_anchor_rollback"
        _write_json(ss_path, ss)
        try:
            res_fail = export_minimal_runtime_package(root, cid, out_dir, mode="production", allow_overwrite=True)
            assert res_fail["ok"] is False
        except (FactoryError, ValueError):
            pass
    finally:
        ss_path.write_bytes(ss_backup)

    # Prior valid output directory must remain completely intact
    assert marker.read_bytes() == before_bytes
    assert _png_hash_map(out_dir) == before_hashes
    assert verify_runtime_only_playback(out_dir)["ok"] is True


def test_replay_speeds_large_dt_defeat_hold_and_b01_frame_index_7(
    standard_bundle: dict[str, Any],
) -> None:
    # B01 frame index 7 at 7.5 fps / 8 frames (exact rational 7000/7.5 = 2800/3 ms)
    t_idx7 = Fraction(7 * 1000, 1) / Fraction(15, 2)
    assert resolve_frame_index_exact(t_idx7, frame_count=8, fps=Fraction(15, 2), loop=False, hold=True) == 7
    # Hold past end (large dt jump)
    assert resolve_frame_index_exact(t_idx7 + Fraction(5000, 1), frame_count=8, fps=Fraction(15, 2), loop=False, hold=True) == 7
    assert resolve_frame_index_exact(t_idx7 + Fraction(5000, 1), frame_count=8, fps=Fraction(15, 2), loop=False, hold=False) is None

    # Validate exact timeline schedule covers 0..7
    sched = build_exact_timeline_schedule(
        body_frame_count=8,
        body_fps=Fraction(15, 2),
        body_loop=False,
        body_hold=True,
        vfx_layers=[],
    )
    assert sorted(set(sched["body_expected_indices"])) == list(range(8))

    # Event crossings invariant across speeds 0.25x, 0.5x, 1x, 2x, 4x + large dt jump
    rm = _read_json(standard_bundle["rt_dir"] / "runtime_manifest.json")
    et = rm["executable_timings"]["twin_slash"]
    crossings = verify_event_marker_crossings_exact(
        list(et.get("events") or []),
        duration_ms=et["composite_duration_ms_rational"],
        fps=et["body_fps_rational"],
        frame_count=int(et["body_frame_count"]),
        speeds=(Fraction(1, 4), Fraction(1, 2), Fraction(1, 1), Fraction(2, 1), Fraction(4, 1)),
        irregular_dts_ms=(Fraction(250, 1), Fraction(5000, 1)),
    )
    assert crossings["ok"] is True, crossings

    # Validate body transform helper directly rejects invalid bool-as-int
    bt_ok = rm["body_transforms"]["skill:twin_slash"]
    assert validate_body_transform(bt_ok) == []
    bt_bad = dict(bt_ok)
    bt_bad["foot_baseline_y"] = True
    assert len(validate_body_transform(bt_bad)) > 0


@pytest.mark.parametrize(
    "case_id",
    ["N02_BOSS_PARTIAL", "A01c_MIRROR_LAYER", "A02_SRC_PIVOT", "A02b_LOG_PIVOT", "A03b_MISSING_REC_VER", "A04c_P2_DEFEAT_FALLBACK"],
)
def test_red_team_adversarial_consumer_and_verifier_parity(
    boss_bundle: dict[str, Any],
    tmp_path: Path,
    case_id: str,
) -> None:
    """Permanent regressions for Red-Team Critic Round 1 & Round 2 findings."""
    pkg = _clone_pkg(boss_bundle["rt_dir"], tmp_path / f"rt_{case_id}")
    shared_sid = boss_bundle["shared_sid"]
    vk = f"{shared_sid}@phase_1"
    bt_key = f"skill:{vk}"
    rm_path = pkg / "runtime_manifest.json"
    ss_path = pkg / "skills" / "skill_set.json"
    pm_path = pkg / "phases" / "phase_manifest.json"
    rm = _read_json(rm_path)
    ss = _read_json(ss_path)

    consumer_expected: set[str] | None = None
    if case_id == "N02_BOSS_PARTIAL":
        rm["executable_timings"].pop(vk, None)
        ss["skills"][shared_sid].get("phase_executable_timings", {}).pop("phase_1", None)
        _write_json(rm_path, rm)
        _write_json(ss_path, ss)
        expected = {"RUNTIME_CONTRACT_MISSING"}
    elif case_id == "A01c_MIRROR_LAYER":
        ss["skills"][shared_sid]["phase_executable_timings"]["phase_1"]["layer_timings"][0]["start_ms"] = 999.0
        _write_json(ss_path, ss)
        expected = {"TIMING_CONTRACT_CONFLICT"}
    elif case_id == "A02_SRC_PIVOT":
        rm["body_transforms"][bt_key]["source_pivot"] = [-5.0, -5.0]
        _write_json(rm_path, rm)
        expected = {"BODY_TRANSFORM_CONFLICT"}
    elif case_id == "A02b_LOG_PIVOT":
        rm["body_transforms"][bt_key]["logical_pivot"] = [999, 999]
        ss["skills"][shared_sid]["phase_body_transforms"]["phase_1"]["logical_pivot"] = [999, 999]
        _write_json(rm_path, rm)
        _write_json(ss_path, ss)
        expected = {"BODY_TRANSFORM_CONFLICT"}
    elif case_id == "A03b_MISSING_REC_VER":
        rm["executable_timings"][vk].pop("schema_version", None)
        _write_json(rm_path, rm)
        expected = {"RUNTIME_CONTRACT_MISSING"}
        consumer_expected = {"PLAYBACK_CONTRACT_UNSUPPORTED"}
    elif case_id == "A04c_P2_DEFEAT_FALLBACK":
        pm = _read_json(pm_path)
        pm["phases"]["phase_2"]["combat_clips"]["defeat"]["atlas_manifest_path"] = (
            "phases/phase_1/clips/defeat/atlas_manifest.json"
        )
        _write_json(pm_path, pm)
        expected = {"PHASE_FALLBACK_TO_PHASE1"}
    else:
        raise AssertionError(case_id)

    _rewrite_sha256sums(pkg)
    _assert_both_fail_closed(
        pkg,
        tmp_path,
        expected,
        label=case_id,
        consumer_expected_codes=consumer_expected,
    )


def test_asymmetric_silhouette_pivot_contract_v120(tmp_path: Path) -> None:
    """R1/R2 regression: median per-frame center diverges >2px from bbox-edge midpoint.

    With playback_contract_version=1.2.0 exporting explicit median_center_x /
    median_foot_y native-space calibration landmarks, legitimate asymmetric
    silhouettes PASS both verifier and independent consumer exactly, while
    tampered pivots, tampered landmarks (even on both mirrors), missing
    landmarks, and legacy 1.1.0 contracts all FAIL closed.
    """
    boxes = [
        (2, 6, 56, 44),   # c=29
        (2, 6, 56, 44),   # c=29
        (2, 6, 14, 44),   # c=8
        (2, 6, 14, 44),   # c=8
        (18, 6, 26, 44),  # c=22
        (18, 6, 26, 44),  # c=22
        (18, 6, 26, 44),  # c=22
        (18, 6, 26, 44),  # c=22
    ]

    def _save_boxes_sheet(path: Path, rows: int, cols: int, cell: int, box_list: list[tuple[int, int, int, int]], fg: tuple[int, int, int], fmt: str = "PNG") -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        arr = np.full((rows * cell, cols * cell, 4), (0, 255, 0, 255), dtype=np.uint8)
        for idx in range(rows * cols):
            r, c = divmod(idx, cols)
            ox, oy = c * cell, r * cell
            x0, y0, x1, y1 = box_list[idx % len(box_list)]
            arr[oy + y0 : oy + y1, ox + x0 : ox + x1] = (fg[0], fg[1], fg[2], 255)
        im = Image.fromarray(arr, mode="RGBA")
        if fmt == "JPEG":
            im = im.convert("RGB")
        im.save(path, format=fmt)

    # Data-only audit evidence check for the 5 real Obsidian Regent readings
    audited_5 = [
        ("phase:phase_1:cast", 130, 126, 4),
        ("phase:phase_2:defeat", 158, 161, 3),
        ("phase:phase_2:hit", 122, 119, 3),
        ("skill:eclipse_burst@phase_1", 130, 126, 4),
        ("skill:sigil_barrage@phase_1", 130, 126, 4),
    ]
    for _key, prod_x, old_bbox_x, expected_diff in audited_5:
        assert abs(prod_x - old_bbox_x) == expected_diff and expected_diff > 2

    root = tmp_path / "projects"
    scratch = tmp_path / "scratch"
    cid = "asym_boss_v120"
    pdir = _make_9state_project(root, scratch, cid, tier="boss", role="boss", cell=(64, 64), pivot=(32, 60))
    _add_vfx(root, scratch, cid, "eclipse_fx", rows=2, cols=3, fps=12.0, shape="ring")
    propose_skill_set(root, cid, tier="boss", role="boss", count=1)
    sid = list(load_skill_set(root, cid)["skills"].keys())[0]
    update_skill(
        root,
        cid,
        sid,
        {
            "phase_ids": ["phase_1", "phase_2"],
            "art_status": "VERIFIED",
            "clip_refs": {"body_state": "cast"},
            "vfx_layers": [{"effect_id": "eclipse_fx", "layer_order": "front", "start_offset_ms": 0, "anchor": "body_center"}],
        },
    )

    for pid, order, active, common, next_pid, isf, fg in (
        ("phase_1", 0, [sid], [], "phase_2", None, (80, 100, 200)),
        ("phase_2", 1, [], [sid], None, 1.15, (180, 60, 210)),
    ):
        app_rel = f"phases/{pid}/appearance.jpg"
        _save_boxes_sheet(pdir / app_rel, 1, 1, 64, [(16, 6, 48, 44)], fg, fmt="JPEG")
        combat_clips: dict[str, dict[str, Any]] = {}
        for st, gr, gc in (("idle", 2, 3), ("attack", 2, 3), ("cast", 2, 4), ("ultimate", 2, 5), ("hit", 1, 3), ("defeat", 2, 3)):
            rel = f"phases/{pid}/{st}.jpg"
            _save_boxes_sheet(
                pdir / rel,
                gr,
                gc,
                64,
                boxes if st == "cast" else [(16, 6, 48, 44)],
                fg,
                fmt="JPEG",
            )
            combat_clips[st] = {"sheet_path": rel, "grid": [gr, gc], "fps": 12, "loop": st == "idle", "hold": st == "defeat"}
        spec: dict[str, Any] = {
            "phase_id": pid,
            "order": order,
            "display_name": pid.title(),
            "active_skill_ids": active,
            "common_skill_ids": common,
            "phase_appearance_ref": app_rel,
            "appearance_grid": [1, 1],
            "combat_clips": combat_clips,
            "transition_vfx_ref": "eclipse_fx",
            "next_phase_id": next_pid,
        }
        if pid == "phase_2":
            tr_rel = f"phases/{pid}/transition.jpg"
            _save_boxes_sheet(pdir / tr_rel, 2, 3, 64, [(16, 6, 48, 44)], fg, fmt="JPEG")
            spec["transition_animation_ref"] = tr_rel
            spec["transition_grid"] = [2, 3]
            spec["intentional_scale_factor"] = isf
        add_phase(root, cid, spec)
        normalize_phase_sheet(root, cid, pid, sheet_kind="all")

    rt_dir = tmp_path / "asym_rt"
    exp = export_minimal_runtime_package(root, cid, rt_dir, mode="production")
    assert exp["ok"] is True and exp["production_ok"] is True, exp
    rt_zip = _zip_dir(rt_dir, tmp_path / "asym_rt.zip")

    rm0 = _read_json(rt_dir / "runtime_manifest.json")
    assert rm0["playback_contract_version"] == "1.2.0"
    vk = f"{sid}@phase_1"
    bt_key = f"skill:{vk}"
    bt0 = rm0["body_transforms"][bt_key]
    bbox = bt0["landmark_bbox"]
    old_bbox_mid_lpx = int(round(((bbox[0] + bbox[2]) * 0.5) * float(bt0["uniform_scale"])))
    # Confirm this fixture truly triggers >2px divergence against the old bbox-midpoint formula
    assert abs(int(bt0["logical_pivot"][0]) - old_bbox_mid_lpx) >= 3, (bt0, old_bbox_mid_lpx)
    assert "median_center_x" in bt0 and "median_foot_y" in bt0
    # Confirm phase_2 intentional scale 1.15x passes with exact landmark pivot formula
    bt_p2 = rm0["body_transforms"][f"skill:{sid}@phase_2"]
    assert abs(float(bt_p2["intentional_scale_factor"]) - 1.15) < 1e-6

    # Positive: both verifier & independent consumer PASS (dir + ZIP)
    for label, target in (("dir", rt_dir), ("zip", rt_zip)):
        v = verify_runtime_only_playback(target)
        c = consume_runtime_package(target)
        assert v["ok"] is True and v["production_ok"] is True, f"verifier {label}: {v['blocker_codes']}"
        assert c["ok"] is True and c["production_ok"] is True, f"consumer {label}: {c['blockers']}"

    # Negative 1: corrupted logical_pivot -> BOTH reject BODY_TRANSFORM_CONFLICT
    p_bad_lp = _clone_pkg(rt_dir, tmp_path / "neg_bad_lp")
    rm1 = _read_json(p_bad_lp / "runtime_manifest.json")
    rm1["body_transforms"][bt_key]["logical_pivot"][0] += 1
    _write_json(p_bad_lp / "runtime_manifest.json", rm1)
    _rewrite_sha256sums(p_bad_lp)
    _assert_both_fail_closed(p_bad_lp, tmp_path, {"BODY_TRANSFORM_CONFLICT"}, label="neg_bad_lp")

    # Negative 2: tampered median_center_x + matching recalculated logical_pivot in BOTH mirrors -> verifier rejects vs PNG alpha
    p_bad_lm = _clone_pkg(rt_dir, tmp_path / "neg_bad_lm_both")
    rm2 = _read_json(p_bad_lm / "runtime_manifest.json")
    ss2 = _read_json(p_bad_lm / "skills" / "skill_set.json")
    fake_mcx = round(float(rm2["body_transforms"][bt_key]["median_center_x"]) + 5.0, 3)
    fake_lpx = int(round(fake_mcx * float(rm2["body_transforms"][bt_key]["uniform_scale"])))
    rm2["body_transforms"][bt_key]["median_center_x"] = fake_mcx
    rm2["body_transforms"][bt_key]["logical_pivot"][0] = fake_lpx
    ss2["skills"][sid]["phase_body_transforms"]["phase_1"]["median_center_x"] = fake_mcx
    ss2["skills"][sid]["phase_body_transforms"]["phase_1"]["logical_pivot"][0] = fake_lpx
    _write_json(p_bad_lm / "runtime_manifest.json", rm2)
    _write_json(p_bad_lm / "skills" / "skill_set.json", ss2)
    _rewrite_sha256sums(p_bad_lm)
    _assert_both_fail_closed(p_bad_lm, tmp_path, {"BODY_TRANSFORM_CONFLICT"}, label="neg_bad_lm_both", check_consumer=False)

    # Negative 3: missing median_center_x / median_foot_y -> BOTH reject
    p_miss_lm = _clone_pkg(rt_dir, tmp_path / "neg_miss_lm")
    rm3 = _read_json(p_miss_lm / "runtime_manifest.json")
    rm3["body_transforms"][bt_key].pop("median_center_x", None)
    rm3["body_transforms"][bt_key].pop("median_foot_y", None)
    _write_json(p_miss_lm / "runtime_manifest.json", rm3)
    _rewrite_sha256sums(p_miss_lm)
    _assert_both_fail_closed(
        p_miss_lm,
        tmp_path,
        {"INVALID_TRANSFORM_CONTRACT"},
        label="neg_miss_lm",
        consumer_expected_codes={"BODY_TRANSFORM_MISSING"},
    )

    # Negative 4: legacy playback_contract_version="1.1.0" -> BOTH reject PLAYBACK_CONTRACT_UNSUPPORTED
    p_legacy = _clone_pkg(rt_dir, tmp_path / "neg_legacy_110")
    rm4 = _read_json(p_legacy / "runtime_manifest.json")
    rm4["playback_contract_version"] = "1.1.0"
    _write_json(p_legacy / "runtime_manifest.json", rm4)
    _rewrite_sha256sums(p_legacy)
    _assert_both_fail_closed(p_legacy, tmp_path, {"PLAYBACK_CONTRACT_UNSUPPORTED"}, label="neg_legacy_110")
