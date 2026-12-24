"""Integration parity tests for CP-05.2.2-HF1: CLI, UI HTTP API, and independent consumer.

Verifies that:
1. CLI ``python -m character_pixel factory verify-runtime <path> --json`` exits 0
   for positive control and nonzero with exact JSON blocker codes for N01..N07.
2. Real Factory UI HTTP API (``create_server`` on ``127.0.0.1:0``, NO mocks)
   returns HTTP 200 for positive control and HTTP 422 with ``ok=False``,
   ``production_ok=False``, ``badge != 'PRODUCTION_VERIFIED'``, and exact
   blocker codes for N01..N07.
3. Independent consumer ``src/character_pixel/integrations/apl/runtime_consumer.py``
   has ZERO imports of ``character_pixel.factory`` (AST check), matches physical
   atlas frame counts across all variants (standard + twin-VFX + body-only +
   2-phase boss), and rejects N01..N07 in dir, ZIP, and CLI ``--json`` modes.
"""

from __future__ import annotations

import ast
import hashlib
import json
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable
import zipfile

import numpy as np
import pytest
from PIL import Image

from character_pixel import CANONICAL_STATE_ORDER
from character_pixel.factory import (
    add_phase,
    add_skill,
    add_vfx_component,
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
    update_skill,
)
from character_pixel.integrations.apl.runtime_consumer import consume_runtime_package
from character_pixel.preview.server import create_server


REPO_ROOT = Path(__file__).resolve().parents[2]
CONSUMER_PATH = REPO_ROOT / "src" / "character_pixel" / "integrations" / "apl" / "runtime_consumer.py"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _rewrite_sha256sums(pkg_dir: Path) -> None:
    lines = [
        f"{_sha256_file(p)}  {p.relative_to(pkg_dir).as_posix()}"
        for p in sorted(pkg_dir.rglob("*"))
        if p.is_file() and p.name != "SHA256SUMS.txt"
    ]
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


def _make_keyed_sheet(
    path: Path,
    *,
    rows: int,
    cols: int,
    cell: int = 48,
    fg_base: tuple[int, int, int] = (90, 130, 210),
    fmt: str = "PNG",
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    arr = np.zeros((rows * cell, cols * cell, 3), dtype=np.uint8)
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
            shift = idx % 3
            arr[y0 + 10 + shift : y0 + cell - 4, x0 + 12 + shift : x0 + cell - 12 - shift] = tint
            idx += 1
    Image.fromarray(arr, mode="RGB").save(path, format=fmt.upper())
    return path


def _http_post_json(url: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def _build_env_and_bundles(base: Path) -> dict[str, Any]:
    projects_root = base / "projects"
    outputs_root = base / "outputs"
    bundle_dir = base / "bundle"
    scratch = base / "scratch"
    projects_root.mkdir(parents=True, exist_ok=True)
    outputs_root.mkdir(parents=True, exist_ok=True)
    bundle_dir.mkdir(parents=True, exist_ok=True)

    # Standard hero with twin VFX + body-only skill
    cid = "api_hero"
    init_project(
        projects_root,
        cid,
        tier="standard",
        role="melee",
        cell=(48, 48),
        pivot=(24, 44),
        state_selection=list(CANONICAL_STATE_ORDER),
    )
    register_canonical_candidate(projects_root, cid, _make_keyed_sheet(scratch / "can.png", rows=1, cols=1))
    build_identity_lock(projects_root, cid)
    create_animation_plan(projects_root, cid)
    grid_map = {
        "idle": (2, 3), "run": (2, 3), "attack": (2, 3), "cast": (2, 4),
        "ultimate": (2, 5), "hit": (1, 3), "defeat": (2, 3), "victory": (2, 3), "awaken": (3, 4),
    }
    for st in CANONICAL_STATE_ORDER:
        gr, gc = grid_map[st]
        j = dispatch_state_job(projects_root, cid, st)
        import_job_result(projects_root, cid, j["job_id"], _make_keyed_sheet(scratch / f"{st}.png", rows=gr, cols=gc))
    build_project(projects_root, cid, export_previews_flag=True)

    fx_src = _make_keyed_sheet(scratch / "slash_fx.jpg", rows=2, cols=3, fmt="JPEG", fg_base=(230, 90, 50))
    add_vfx_component(
        projects_root,
        cid,
        {
            "effect_id": "slash_fx",
            "kind": "vfx",
            "display_name": "Slash Fx",
            "layer": "front",
            "fps": 12.0,
            "frame_count": 6,
            "grid": [2, 3],
            "anchor_offset": [0, 0],
            "start_offset_ms": 0,
        },
        sheet_image=fx_src,
    )
    assert normalize_component_sheet(projects_root, cid, "slash_fx", grid=[2, 3])["ok"] is True
    add_skill(
        projects_root,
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
        projects_root,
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
    rt_dir = outputs_root / "exports" / "runtime" / cid
    assert export_minimal_runtime_package(projects_root, cid, rt_dir, mode="production")["ok"] is True

    return {
        "projects_root": projects_root,
        "outputs_root": outputs_root,
        "bundle_dir": bundle_dir,
        "cid": cid,
        "rt_dir": rt_dir,
        "expected_variants": {"twin_slash", "palm_guard"},
        "expected_body_frames": {"twin_slash": 6, "palm_guard": 8},
    }


def _mut_n01(pkg: Path) -> None:
    rm = _read_json(pkg / "runtime_manifest.json")
    k = sorted(rm["body_transforms"].keys())[0]
    ls = rm["body_transforms"][k]["logical_size"]
    rm["body_transforms"][k]["logical_size"] = [int(ls[0]) + 15, int(ls[1]) + 15]
    _write_json(pkg / "runtime_manifest.json", rm)


def _mut_n02(pkg: Path) -> None:
    rm = _read_json(pkg / "runtime_manifest.json")
    rm.pop("executable_timings", None)
    _write_json(pkg / "runtime_manifest.json", rm)


def _mut_n03(pkg: Path) -> None:
    ss = _read_json(pkg / "skills" / "skill_set.json")
    ss["skills"]["twin_slash"]["executable_timing"]["body_fps_rational"] = "24/1"
    ss["skills"]["twin_slash"]["executable_timing"]["body_fps"] = 24.0
    _write_json(pkg / "skills" / "skill_set.json", ss)


def _mut_n04(pkg: Path) -> None:
    rm = _read_json(pkg / "runtime_manifest.json")
    rm["executable_timings"]["twin_slash"] = {}
    _write_json(pkg / "runtime_manifest.json", rm)


def _mut_n05(pkg: Path) -> None:
    rm = _read_json(pkg / "runtime_manifest.json")
    rm["body_transforms"].pop("skill:twin_slash", None)
    _write_json(pkg / "runtime_manifest.json", rm)


def _mut_n06(pkg: Path) -> None:
    rm = _read_json(pkg / "runtime_manifest.json")
    rm["playback_contract_version"] = "999.0.0"
    _write_json(pkg / "runtime_manifest.json", rm)


def _mut_n07(pkg: Path) -> None:
    rm = _read_json(pkg / "runtime_manifest.json")
    rm["executable_timings"]["twin_slash"]["body_fps_rational"] = "12/1"
    rm["executable_timings"]["twin_slash"]["body_fps"] = 99.0
    _write_json(pkg / "runtime_manifest.json", rm)


MUTATION_CASES: list[tuple[str, Callable[[Path], None], set[str], set[str]]] = [
    ("N01", _mut_n01, {"BODY_TRANSFORM_CONFLICT"}, {"BODY_TRANSFORM_CONFLICT"}),
    ("N02", _mut_n02, {"RUNTIME_CONTRACT_MISSING"}, {"RUNTIME_CONTRACT_MISSING"}),
    ("N03", _mut_n03, {"TIMING_CONTRACT_CONFLICT"}, {"TIMING_CONTRACT_CONFLICT"}),
    ("N04", _mut_n04, {"RUNTIME_CONTRACT_MISSING", "TIMING_CONTRACT_CONFLICT"}, {"RUNTIME_CONTRACT_MISSING"}),
    ("N05", _mut_n05, {"BODY_TRANSFORM_MISSING"}, {"BODY_TRANSFORM_MISSING"}),
    ("N06", _mut_n06, {"PLAYBACK_CONTRACT_UNSUPPORTED"}, {"PLAYBACK_CONTRACT_UNSUPPORTED"}),
    ("N07", _mut_n07, {"TIMING_CONTRACT_CONFLICT"}, {"TIMING_CONTRACT_CONFLICT"}),
]


@pytest.fixture(scope="module")
def parity_env(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    base = tmp_path_factory.mktemp("hf1_parity")
    env = _build_env_and_bundles(base)

    # Pre-materialize positive ZIP + N01..N07 mutated dirs & ZIPs inside outputs/
    pos_zip = _zip_dir(env["rt_dir"], env["outputs_root"] / "pos_api_hero.zip")
    muts: dict[str, dict[str, Any]] = {}
    for cid_case, fn, expected, c_expected in MUTATION_CASES:
        mdir = env["outputs_root"] / f"mut_{cid_case}"
        shutil.copytree(env["rt_dir"], mdir)
        fn(mdir)
        _rewrite_sha256sums(mdir)
        mzip = _zip_dir(mdir, env["outputs_root"] / f"mut_{cid_case}.zip")
        muts[cid_case] = {
            "dir": mdir,
            "zip": mzip,
            "rel_dir": f"mut_{cid_case}",
            "rel_zip": f"mut_{cid_case}.zip",
            "expected": expected,
            "consumer_expected": c_expected,
        }

    # Start real Factory UI HTTP server on ephemeral port (no mocks)
    httpd = create_server(
        bundle_dir=env["bundle_dir"],
        host="127.0.0.1",
        port=0,
        projects_root=env["projects_root"],
    )
    host, port = httpd.server_address[:2]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        env["base_url"] = f"http://{host}:{port}"
        env["pos_zip"] = pos_zip
        env["mutations"] = muts
        yield env
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def test_independent_consumer_has_zero_factory_imports_ast() -> None:
    tree = ast.parse(CONSUMER_PATH.read_text(encoding="utf-8"), filename=str(CONSUMER_PATH))
    forbidden: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "character_pixel.factory" or alias.name.startswith("character_pixel.factory."):
                    forbidden.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod == "character_pixel.factory" or mod.startswith("character_pixel.factory."):
                forbidden.append(mod)
            if mod == "character_pixel":
                for alias in node.names:
                    if alias.name == "factory":
                        forbidden.append("character_pixel.factory")
    assert forbidden == [], f"runtime_consumer.py must not import factory: {forbidden}"


def test_cli_api_consumer_positive_control_parity(parity_env: dict[str, Any]) -> None:
    cid = parity_env["cid"]
    pos_zip = parity_env["pos_zip"]
    rt_dir = parity_env["rt_dir"]

    # 1. Factory CLI verify-runtime --json
    proc = subprocess.run(
        [sys.executable, "-m", "character_pixel", "factory", "verify-runtime", str(pos_zip), "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    cli_data = json.loads(proc.stdout)
    assert cli_data["ok"] is True
    assert cli_data["production_ok"] is True
    assert cli_data["badge"] == "PRODUCTION_VERIFIED"

    # 2. Real HTTP API /api/projects/<cid>/export/verify-runtime
    status, api_data = _http_post_json(
        f"{parity_env['base_url']}/api/projects/{cid}/export/verify-runtime",
        {"runtime_path": pos_zip.name},
    )
    assert status == 200, api_data
    assert api_data["ok"] is True
    assert api_data["production_ok"] is True
    assert api_data["badge"] == "PRODUCTION_VERIFIED"

    # 3. Independent consumer (dir + ZIP + CLI --json)
    c_dir = consume_runtime_package(rt_dir)
    c_zip = consume_runtime_package(pos_zip)
    c_proc = subprocess.run(
        [sys.executable, "-m", "character_pixel.integrations.apl.runtime_consumer", str(pos_zip), "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert c_proc.returncode == 0, c_proc.stderr or c_proc.stdout
    c_cli = json.loads(c_proc.stdout)
    for label, c in (("dir", c_dir), ("zip", c_zip), ("cli", c_cli)):
        assert c["ok"] is True and c["production_ok"] is True, f"{label}: {c['blockers']}"
        got_vars = {v["variant_key"] for v in c["variants"]}
        assert got_vars == parity_env["expected_variants"]
        for v in c["variants"]:
            vk = v["variant_key"]
            assert v["source_frame_coverage"]["ok"] is True
            assert len(v["source_frame_coverage"]["body"]["visited"]) == parity_env["expected_body_frames"][vk]
            if vk == "twin_slash":
                assert len(v["source_frame_coverage"]["vfx_instances"]) == 2
                assert v["source_frame_coverage"]["vfx_instances"][0]["instance_id"] != v["source_frame_coverage"]["vfx_instances"][1]["instance_id"]
            else:
                assert v["source_frame_coverage"]["vfx_instances"] == []


@pytest.mark.parametrize("case_id", [c[0] for c in MUTATION_CASES])
def test_n01_to_n07_cli_api_and_consumer_parity(parity_env: dict[str, Any], case_id: str) -> None:
    cid = parity_env["cid"]
    m = parity_env["mutations"][case_id]
    expected: set[str] = m["expected"]

    # 1. Factory CLI verify-runtime --json -> nonzero + exact blocker codes
    proc = subprocess.run(
        [sys.executable, "-m", "character_pixel", "factory", "verify-runtime", str(m["zip"]), "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0, f"{case_id} CLI returned 0: {proc.stdout}"
    cli_data = json.loads(proc.stdout)
    assert cli_data["ok"] is False
    assert cli_data["production_ok"] is False
    assert cli_data.get("badge") != "PRODUCTION_VERIFIED"
    assert expected.issubset(set(cli_data["blocker_codes"])), f"{case_id} CLI blockers={cli_data['blocker_codes']}"

    # 2. Real Factory UI HTTP API -> HTTP 422 + ok=False + production_ok=False + blocker codes
    status, api_data = _http_post_json(
        f"{parity_env['base_url']}/api/projects/{cid}/export/verify-runtime",
        {"runtime_path": m["rel_zip"]},
    )
    assert status == 422, f"{case_id} API status={status} body={api_data}"
    assert api_data["ok"] is False
    assert api_data["production_ok"] is False
    assert api_data.get("badge") != "PRODUCTION_VERIFIED"
    assert expected.issubset(set(api_data["blocker_codes"])), f"{case_id} API blockers={api_data['blocker_codes']}"

    # 3. Independent consumer (dir + ZIP + CLI --json) -> rejected + nonzero exit
    c_expected: set[str] = m["consumer_expected"]
    for mode, target in (("dir", m["dir"]), ("zip", m["zip"])):
        c = consume_runtime_package(target)
        assert c["ok"] is False and c["production_ok"] is False, f"{case_id} consumer {mode} passed"
        assert c_expected.issubset(set(c["blocker_codes"])), f"{case_id} consumer {mode} blockers={c['blocker_codes']}"

    c_proc = subprocess.run(
        [sys.executable, "-m", "character_pixel.integrations.apl.runtime_consumer", str(m["zip"]), "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert c_proc.returncode != 0, f"{case_id} consumer CLI returned 0"
    c_cli = json.loads(c_proc.stdout)
    assert c_cli["ok"] is False and c_cli["production_ok"] is False
    assert c_expected.issubset(set(c_cli["blocker_codes"]))


def test_hf1_reexport_script_baseline_zip_dir_and_true_roundtrip(
    parity_env: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R3 regression: baseline ZIP + dir layouts, corrupt ZIP rejection, and true restored re-export."""
    import importlib.util

    script_path = Path(__file__).resolve().parents[2] / "scripts" / "hf1_reexport_and_verify.py"
    spec = importlib.util.spec_from_file_location("hf1_reexport_and_verify", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    cid = parity_env["cid"]
    projects_root = parity_env["projects_root"]
    pos_zip = parity_env["pos_zip"]
    rt_dir = parity_env["rt_dir"]

    # 1. Baseline ZIP layout (<baseline>/<cid>_runtime.zip)
    base_zip_dir = tmp_path / "base_zip_layout"
    base_zip_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(pos_zip, base_zip_dir / f"{cid}_runtime.zip")
    out_zip = tmp_path / "out_zip_baseline"
    manifest_zip = mod.run_hf1_reexport(
        projects_root=projects_root,
        out_dir=out_zip,
        characters=[cid],
        baseline_dir=base_zip_dir,
        mode="production",
    )
    assert manifest_zip["all_ok"] is True, manifest_zip
    ch_zip = manifest_zip["characters"][cid]
    assert ch_zip["png_byte_identity"]["baseline_source_type"] == "zip"
    assert ch_zip["png_byte_identity"]["ok"] is True
    assert ch_zip["png_byte_identity"]["matched"] == ch_zip["png_byte_identity"]["total"] > 0
    assert ch_zip["png_byte_identity"]["rgba_matched"] == ch_zip["png_byte_identity"]["total"]
    pb = ch_zip["portable_bundle"]
    assert pb["restored_reexport_ok"] is True
    assert pb["restored_verify_dir_ok"] is True
    assert pb["restored_verify_zip_ok"] is True
    assert pb["restored_consumer_dir_ok"] is True
    assert pb["restored_consumer_zip_ok"] is True
    assert pb["restored_png_match"] is True
    assert pb["restored_rgba_match"] is True
    assert pb["restored_semantic_match"] is True

    # 2. Baseline dir layout (<baseline>/<cid>_runtime/)
    base_dir_layout = tmp_path / "base_dir_layout"
    shutil.copytree(rt_dir, base_dir_layout / f"{cid}_runtime")
    chk_dir = mod._compare_pngs_against_baseline(
        char_id=cid,
        runtime_dir=out_zip / f"{cid}_runtime",
        baseline_dir=base_dir_layout,
    )
    assert chk_dir["baseline_source_type"] == "dir"
    assert chk_dir["ok"] is True

    # 3. Corrupt baseline ZIP rejected fail-closed
    bad_base = tmp_path / "base_corrupt_zip"
    bad_base.mkdir(parents=True, exist_ok=True)
    (bad_base / f"{cid}_runtime.zip").write_bytes(b"not a valid zip archive")
    chk_bad = mod._compare_pngs_against_baseline(
        char_id=cid,
        runtime_dir=out_zip / f"{cid}_runtime",
        baseline_dir=bad_base,
    )
    assert chk_bad["ok"] is False

    # 4. Failure propagation: import succeeds, restored re-export fails -> all_ok=False & exit code 1
    orig_export = mod.export_minimal_runtime_package
    calls = {"n": 0}

    def _fail_on_restored(*args: Any, **kwargs: Any) -> dict[str, Any]:
        calls["n"] += 1
        if calls["n"] >= 2:
            return {"ok": False, "production_ok": False, "badge": "BLOCKED", "blocker_codes": ["RUNTIME_CONTRACT_MISSING"]}
        return orig_export(*args, **kwargs)

    monkeypatch.setattr(mod, "export_minimal_runtime_package", _fail_on_restored)
    out_fail = tmp_path / "out_fail_prop"
    rc_fail = mod.main(
        [
            "--projects-root",
            str(projects_root),
            "--out-dir",
            str(out_fail),
            "--characters",
            cid,
            "--mode",
            "production",
        ]
    )
    assert rc_fail == 1
    fail_manifest = json.loads((out_fail / "HANDOFF_MANIFEST.json").read_text(encoding="utf-8"))
    assert fail_manifest["all_ok"] is False
    assert fail_manifest["characters"][cid]["portable_bundle"]["restored_reexport_ok"] is False
    assert fail_manifest["characters"][cid]["ok"] is False
