"""Integration tests for the pure-stdlib localhost Factory UI server and REST API."""

from __future__ import annotations

import base64
import io
import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from PIL import Image

from character_pixel.preview.server import create_server


def _http_request(
    url: str,
    *,
    method: str = "GET",
    json_body: dict[str, Any] | None = None,
    extra_headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    data = None
    headers: dict[str, str] = {}
    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers.items()), exc.read()


def _make_data_url(fmt: str = "PNG", size: tuple[int, int] = (64, 64), color: tuple[int, int, int] = (0, 255, 0)) -> str:
    buf = io.BytesIO()
    im = Image.new("RGB", size, color)
    im.save(buf, format=fmt)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    mime = "image/jpeg" if fmt.upper() == "JPEG" else f"image/{fmt.lower()}"
    return f"data:{mime};base64,{b64}"


@contextmanager
def _running_server(bundle_dir: Path, projects_root: Path) -> Iterator[str]:
    httpd = create_server(bundle_dir=bundle_dir, host="127.0.0.1", port=0, projects_root=projects_root)
    host, port = httpd.server_address[:2]
    base_url = f"http://{host}:{port}"
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield base_url
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def test_ui_server_endpoints_and_traversal_security(isolated_ui_sandbox: Path) -> None:
    """Preview server preserves all legacy routes and blocks path traversal + cross-origin POSTs."""
    bundle_dir = isolated_ui_sandbox / "outputs" / "demo"
    projects_root = isolated_ui_sandbox / "projects"

    with _running_server(bundle_dir, projects_root) as base_url:
        # 1. GET / -> HTML index page with all 7 factory views
        status, headers, body = _http_request(f"{base_url}/")
        assert status == 200
        assert "text/html" in headers.get("Content-Type", "")
        html = body.decode("utf-8")
        assert "Character-Pixel" in html
        for view_id in ("view-library", "view-new", "view-canonical", "view-factory", "view-review", "view-export", "view-batch"):
            assert view_id in html

        # 2. GET /static/* -> JS and CSS assets
        status_js, headers_js, body_js = _http_request(f"{base_url}/static/app.js")
        assert status_js == 200 and "javascript" in headers_js.get("Content-Type", "")
        assert b"WAITING_FOR_AGENT" in body_js

        status_css, headers_css, body_css = _http_request(f"{base_url}/static/style.css")
        assert status_css == 200 and "text/css" in headers_css.get("Content-Type", "")
        assert len(body_css) > 100

        # 3. GET /api/health
        status, _, body = _http_request(f"{base_url}/api/health")
        assert status == 200
        health = json.loads(body.decode("utf-8"))
        assert health["status"] == "ok"
        assert health["factory_ui"] is True
        assert health["active_bundle"] is not None
        active_bundle_id = health["active_bundle"]

        # 4. GET /api/manifest
        q_bundle = urllib.parse.quote(active_bundle_id, safe="")
        status, _, body = _http_request(f"{base_url}/api/manifest?bundle={q_bundle}")
        assert status == 200
        man_resp = json.loads(body.decode("utf-8"))
        assert man_resp["manifest"]["id"] == "gate_warden"
        assert len(man_resp["states"]) == 9
        assert len(man_resp["pages"]) == 3
        assert all(p["exists"] and p["sha_match"] for p in man_resp["pages"])
        assert man_resp["qc"]["ok"] is True
        assert man_resp["qc"]["checks"]["total_frames"] == 63

        # 5. GET /api/file -> actual atlas PNG bytes matching disk
        file_url = man_resp["pages"][0]["file_url"]
        assert file_url and file_url.startswith("/api/file")
        status, headers, body = _http_request(f"{base_url}{file_url}")
        assert status == 200 and "image/png" in headers.get("Content-Type", "")
        assert body == (bundle_dir / "gate_warden.png").read_bytes()
        with Image.open(io.BytesIO(body)) as im:
            assert im.size == (1024, 1024)

        # 6. POST /api/validate
        status, _, body = _http_request(
            f"{base_url}/api/validate",
            method="POST",
            json_body={"bundle": active_bundle_id},
        )
        assert status == 200
        val_resp = json.loads(body.decode("utf-8"))
        assert val_resp["qc"]["ok"] is True
        assert val_resp["qc"]["checks"]["overlap_count"] == 0
        assert val_resp["qc"]["checks"]["oob_count"] == 0
        assert val_resp["qc"]["checks"]["sha_mismatches"] == 0

        # 7. POST /api/export (generic + roblox) writes inside isolated sandbox
        for target in ("generic", "roblox"):
            status, _, body = _http_request(
                f"{base_url}/api/export",
                method="POST",
                json_body={"bundle": active_bundle_id, "target": target},
            )
            assert status == 200, body.decode("utf-8", errors="replace")
            exp_resp = json.loads(body.decode("utf-8"))
            assert exp_resp["ok"] is True
            assert (isolated_ui_sandbox / exp_resp["out_dir"] / "SHA256SUMS.txt").is_file()

        # 8. Path traversal & forbidden path attempts MUST return 403
        for attack_url in (
            f"{base_url}/api/file?path=../../etc/passwd",
            f"{base_url}/api/file?bundle={q_bundle}&path=%2e%2e%2f%2e%2e%2fpyproject.toml",
            f"{base_url}/api/file?path=..%5c..%5cWindows%5cwin.ini",
            f"{base_url}/static/%2e%2e/server.py",
        ):
            status, _, _ = _http_request(attack_url)
            assert status == 403, f"Expected 403 for {attack_url}, got {status}"

        # 9. Cross-origin & spoofed Host POSTs MUST return 403
        status, _, _ = _http_request(
            f"{base_url}/api/validate",
            method="POST",
            json_body={},
            extra_headers={"Origin": "https://evil.example"},
        )
        assert status == 403

        status, _, _ = _http_request(
            f"{base_url}/api/validate",
            method="POST",
            json_body={},
            extra_headers={"Host": "evil.example"},
        )
        assert status == 403

        # DNS-rebinding defense: spoofed Host on GET MUST also return 403
        status, _, _ = _http_request(
            f"{base_url}/api/health",
            method="GET",
            extra_headers={"Host": "evil.example"},
        )
        assert status == 403


def test_factory_ui_project_lifecycle_jobs_batch_and_restart_persistence(isolated_ui_sandbox: Path) -> None:
    """Exercise project create/upload, canonical review, WAITING_FOR_AGENT jobs, raw upload, build, batch, and restart."""
    bundle_dir = isolated_ui_sandbox / "outputs" / "demo"
    projects_root = isolated_ui_sandbox / "projects"

    with _running_server(bundle_dir, projects_root) as base_url:
        # Profiles endpoint
        status, _, body = _http_request(f"{base_url}/api/profiles")
        assert status == 200
        profiles = json.loads(body.decode("utf-8"))["profiles"]
        assert any(p["profile_id"] == "apl_legacy_9state" for p in profiles)

        # Reject invalid IDs, reserved names, fake magic bytes, mime mismatch, out-of-bounds crop
        png_url = _make_data_url("PNG", (64, 64), (10, 20, 30))
        bad_payloads = [
            {"character_id": "con", "reference_image": png_url},
            {"character_id": "../evil", "reference_image": png_url},
            {
                "character_id": "bad_magic",
                "reference_image": "data:image/png;base64," + base64.b64encode(b"NOT_A_PNG").decode("ascii"),
            },
            {
                "character_id": "bad_mime",
                "reference_image": png_url,
                "reference_mime": "image/jpeg",
            },
            {
                "character_id": "bad_crop",
                "reference_image": png_url,
                "crop": {"x": 50, "y": 50, "w": 40, "h": 40},
            },
        ]
        for bp in bad_payloads:
            st, _, _ = _http_request(f"{base_url}/api/projects", method="POST", json_body=bp)
            assert st == 400, f"Expected 400 for {bp.get('character_id')}, got {st}"

        # Create real project with PNG upload + valid crop box
        status, _, body = _http_request(
            f"{base_url}/api/projects",
            method="POST",
            json_body={
                "character_id": "storm_knight",
                "display_name": "Storm Knight",
                "tier": "standard",
                "role": "fighter",
                "profile": "apl_legacy_9state",
                "facing": "right",
                "key_color": "#00FF00",
                "states": ["idle", "attack", "ultimate"],
                "crop": {"x": 4, "y": 4, "w": 48, "h": 56},
                "reference_image": png_url,
                "reference_mime": "image/png",
                "reference_filename": "storm_ref.png",
            },
        )
        assert status == 201, body.decode("utf-8", errors="replace")
        created = json.loads(body.decode("utf-8"))
        assert created["summary"]["character_id"] == "storm_knight"
        assert created["identity"]["approval_status"] == "PROVISIONAL"
        assert created["summary"]["total_states"] == 3
        assert (projects_root / "storm_knight" / "inputs" / "reference.png").is_file()
        assert (projects_root / "storm_knight" / "inputs" / "reference_cropped.png").is_file()

        # Duplicate creation -> 409 Conflict
        status, _, _ = _http_request(
            f"{base_url}/api/projects",
            method="POST",
            json_body={"character_id": "storm_knight", "reference_image": png_url},
        )
        assert status == 409

        # Cannot approve before uploading canonical candidate
        status, _, _ = _http_request(
            f"{base_url}/api/projects/storm_knight/canonical/review",
            method="POST",
            json_body={"approve": True},
        )
        assert status == 400

        # Upload canonical candidate -> MUST remain PROVISIONAL (never auto-approved)
        status, _, body = _http_request(
            f"{base_url}/api/projects/storm_knight/canonical/upload",
            method="POST",
            json_body={"image": _make_data_url("PNG", (160, 160), (40, 50, 110)), "mime": "image/png"},
        )
        assert status == 200
        det = json.loads(body.decode("utf-8"))
        assert det["identity"]["canonical_rev"] == "rev_001"
        assert det["identity"]["approval_status"] == "PROVISIONAL"

        # Explicit user approval + checklist + anchors
        status, _, body = _http_request(
            f"{base_url}/api/projects/storm_knight/canonical/review",
            method="POST",
            json_body={
                "approve": True,
                "checklist": {"silhouette_locked": True, "palette_match": True},
                "anchor": {"foot_x": 80, "foot_y": 152, "body_x": 40, "body_y": 20, "body_w": 80, "body_h": 132},
                "notes": "Verified storm armor and shield.",
            },
        )
        assert status == 200
        det = json.loads(body.decode("utf-8"))
        assert det["identity"]["approval_status"] == "APPROVED"
        assert det["identity"]["anchor"]["foot_y"] == 152

        # Generate jobs -> honestly emits WAITING_FOR_AGENT + copyable Antigravity prompt
        status, _, body = _http_request(
            f"{base_url}/api/projects/storm_knight/jobs/generate",
            method="POST",
            json_body={"states": ["idle", "attack"]},
        )
        assert status == 200
        gen = json.loads(body.decode("utf-8"))
        assert gen["status"] == "WAITING_FOR_AGENT"
        assert gen["mode"] == "agent_assisted"
        assert len(gen["created_jobs"]) == 2
        idle_job = gen["created_jobs"][0]
        assert "ANTIGRAVITY JOB" in idle_job["rendered_prompt"]

        # Job actions: pause -> resume -> cancel -> targeted retry
        for act, expected in (("pause", "PAUSED"), ("resume", "WAITING_FOR_AGENT"), ("cancel", "CANCELLED")):
            st, _, b = _http_request(
                f"{base_url}/api/projects/storm_knight/jobs/action",
                method="POST",
                json_body={"job_id": idle_job["job_id"], "action": act},
            )
            assert st == 200
            assert json.loads(b.decode("utf-8"))["job"]["status"] == expected

        st, _, b = _http_request(
            f"{base_url}/api/projects/storm_knight/jobs/action",
            method="POST",
            json_body={"job_id": "../../evil", "action": "pause"},
        )
        assert st == 400

        st, _, b = _http_request(
            f"{base_url}/api/projects/storm_knight/jobs/action",
            method="POST",
            json_body={
                "state": "idle",
                "action": "retry",
                "target_frame": 3,
                "repair_note": "Fix shield baseline",
            },
        )
        assert st == 200
        retry_job = json.loads(b.decode("utf-8"))["job"]
        assert retry_job["attempt"] == 2
        assert retry_job["target_frame"] == 3
        assert retry_job["status"] == "WAITING_FOR_AGENT"

        # Upload raw sheet (JPEG preserving .jpg extension!) -> marks job GENERATED
        st, _, b = _http_request(
            f"{base_url}/api/projects/storm_knight/raw/upload",
            method="POST",
            json_body={
                "state": "idle",
                "image": _make_data_url("JPEG", (256, 170), (0, 255, 0)),
                "mime": "image/jpeg",
                "filename": "idle_raw.jpg",
            },
        )
        assert st == 200
        raw_res = json.loads(b.decode("utf-8"))
        assert raw_res["path"].endswith(".jpg")
        assert (projects_root / "storm_knight" / raw_res["path"]).is_file()

        # Re-upload canonical rev_002 -> resets approval to PROVISIONAL & marks prior jobs STALE
        st, _, b = _http_request(
            f"{base_url}/api/projects/storm_knight/canonical/upload",
            method="POST",
            json_body={"image": _make_data_url("PNG", (160, 160), (50, 60, 120)), "mime": "image/png"},
        )
        assert st == 200
        det2 = json.loads(b.decode("utf-8"))
        assert det2["identity"]["canonical_rev"] == "rev_002"
        assert det2["identity"]["approval_status"] == "PROVISIONAL"
        assert any(j["status"] == "STALE" for j in det2["jobs"])

        # Snapshot build -> versioned checksums + decoupled gates (production_ready ALWAYS False)
        st, _, b = _http_request(
            f"{base_url}/api/projects/storm_knight/build",
            method="POST",
            json_body={"variant": "apl_legacy_9state", "target": "generic"},
        )
        assert st == 200
        bld = json.loads(b.decode("utf-8"))["build"]
        assert bld["rev"] == "rev_001"
        assert bld["snapshot_mode"] == "raw_snapshot_only"
        assert bld["gates"]["technical_export_valid"] is False
        assert bld["gates"]["contract_compatible"] is False
        assert bld["gates"]["production_ready"] is False
        assert (projects_root / "storm_knight" / "builds" / "rev_001" / "SHA256SUMS.txt").is_file()

        # Batch status & pause/resume
        st, _, b = _http_request(f"{base_url}/api/batch")
        assert st == 200
        batch = json.loads(b.decode("utf-8"))
        assert batch["total_projects"] == 1
        assert batch["projects"][0]["character_id"] == "storm_knight"

        st, _, _ = _http_request(
            f"{base_url}/api/batch/action",
            method="POST",
            json_body={"action": "pause", "character_id": "storm_knight"},
        )
        assert st == 200

        # Ensure NO absolute user paths leaked in project detail JSON
        st, _, b = _http_request(f"{base_url}/api/projects/storm_knight")
        assert st == 200
        raw_text = b.decode("utf-8")
        assert str(isolated_ui_sandbox) not in raw_text

    # Restart server against SAME projects_root -> state must persist!
    with _running_server(bundle_dir, projects_root) as base_url2:
        st, _, b = _http_request(f"{base_url2}/api/projects?q=storm&tier=standard")
        assert st == 200
        projs = json.loads(b.decode("utf-8"))["projects"]
        assert len(projs) == 1
        assert projs[0]["character_id"] == "storm_knight"
        assert projs[0]["batch_status"] == "PAUSED"
        assert projs[0]["latest_build"] == "rev_001"


def test_cp04_capabilities_roles_worker_reconcile_and_portable_bundle(isolated_ui_sandbox: Path) -> None:
    """Verify CP-04 capability banner, role presets, worker reconcile, and fail-closed portable bundles."""
    import zipfile

    bundle_dir = isolated_ui_sandbox / "outputs" / "demo"
    projects_root = isolated_ui_sandbox / "projects"

    with _running_server(bundle_dir, projects_root) as base_url:
        # 1. Capabilities in /api/health and HTML controls
        st, _, body = _http_request(f"{base_url}/")
        assert st == 200
        html = body.decode("utf-8")
        for token in ("capabilityBanner", "ncRoleCue", "layerModeGroup", "workerSummary", "expBundleExportBtn"):
            assert token in html, f"Missing UI element {token}"

        st, _, body = _http_request(f"{base_url}/api/health")
        assert st == 200
        caps = json.loads(body.decode("utf-8"))["capabilities"]
        assert caps["OFFLINE_BUILD_AVAILABLE"] is True
        assert caps["AGENT_AUTOMATED_AVAILABLE"] is True
        assert caps["DIRECT_AI_EXECUTION_AVAILABLE"] is False

        # 2. Role presets endpoint
        st, _, body = _http_request(f"{base_url}/api/roles")
        assert st == 200
        roles = json.loads(body.decode("utf-8"))["roles"]
        for rname in ("tank_shield", "melee", "ranged_archer", "mage", "floating_support", "boss"):
            assert rname in roles
        assert roles["floating_support"]["anchor_mode"] == "hover_body"

        # 3. Create project with CP-04 role preset `ranged_archer`
        png_url = _make_data_url("PNG", (64, 64), (80, 40, 120))
        st, _, body = _http_request(
            f"{base_url}/api/projects",
            method="POST",
            json_body={
                "character_id": "test_archer",
                "display_name": "Test Archer",
                "tier": "standard",
                "role": "ranged_archer",
                "profile": "apl_legacy_9state",
                "states": ["idle", "attack"],
                "reference_image": png_url,
            },
        )
        assert st == 201, body.decode("utf-8", errors="replace")

        # 4. Generate job, simulate expired lease, check /api/worker/status & /api/worker/reconcile
        st, _, body = _http_request(
            f"{base_url}/api/projects/test_archer/jobs/generate",
            method="POST",
            json_body={"states": ["idle"]},
        )
        assert st == 200
        job_id = json.loads(body.decode("utf-8"))["created_jobs"][0]["job_id"]
        job_path = projects_root / "test_archer" / "jobs" / f"{job_id}.json"
        jdata = json.loads(job_path.read_text(encoding="utf-8"))
        jdata["status"] = "CLAIMED"
        jdata["worker_id"] = "worker-test"
        jdata["lease_expires_at"] = "2020-01-01T00:00:00Z"
        job_path.write_text(json.dumps(jdata), encoding="utf-8")

        st, _, body = _http_request(f"{base_url}/api/worker/status?project=test_archer")
        assert st == 200
        ws = json.loads(body.decode("utf-8"))
        assert ws["counts"]["expired_leases"] == 1

        # Dry-run reconcile must NOT mutate status
        st, _, body = _http_request(
            f"{base_url}/api/worker/reconcile",
            method="POST",
            json_body={"project": "test_archer", "dry_run": True},
        )
        assert st == 200
        assert json.loads(body.decode("utf-8"))["reconciled_count"] == 1
        assert json.loads(job_path.read_text(encoding="utf-8"))["status"] == "CLAIMED"

        # Real reconcile marks expired lease as UNKNOWN_PROVIDER_RESULT
        st, _, body = _http_request(
            f"{base_url}/api/worker/reconcile",
            method="POST",
            json_body={"project": "test_archer", "dry_run": False},
        )
        assert st == 200
        assert json.loads(job_path.read_text(encoding="utf-8"))["status"] == "UNKNOWN_PROVIDER_RESULT"

        # 5. Portable bundle export -> overwrite=false 409 -> overwrite=true 200
        st, _, body = _http_request(
            f"{base_url}/api/projects/test_archer/bundle/export",
            method="POST",
            json_body={},
        )
        assert st == 200
        exp = json.loads(body.decode("utf-8"))
        assert exp["ok"] is True and exp["bundle_file"].endswith(".zip")

        st, _, _ = _http_request(
            f"{base_url}/api/projects/bundle/import",
            method="POST",
            json_body={"bundle_path": exp["bundle_file"], "overwrite": False},
        )
        assert st == 409

        st, _, body = _http_request(
            f"{base_url}/api/projects/bundle/import",
            method="POST",
            json_body={"bundle_path": exp["bundle_file"], "overwrite": True},
        )
        assert st == 200
        assert json.loads(body.decode("utf-8"))["character_id"] == "test_archer"

        # 6. Malicious zip with path traversal MUST be rejected (403)
        bad_buf = io.BytesIO()
        with zipfile.ZipFile(bad_buf, "w") as zf:
            zf.writestr("../evil.txt", "boom")
        bad_b64 = base64.b64encode(bad_buf.getvalue()).decode("ascii")
        st, _, _ = _http_request(
            f"{base_url}/api/projects/bundle/import",
            method="POST",
            json_body={"bundle_zip": bad_b64},
        )
        assert st == 403

        # 7. Malicious zip with NTFS ADS colon MUST be rejected (403)
        ads_buf = io.BytesIO()
        with zipfile.ZipFile(ads_buf, "w") as zf:
            zf.writestr("project.json:hidden", "boom")
        ads_b64 = base64.b64encode(ads_buf.getvalue()).decode("ascii")
        st, _, _ = _http_request(
            f"{base_url}/api/projects/bundle/import",
            method="POST",
            json_body={"bundle_zip": ads_b64},
        )
        assert st == 403

        # 8. Unchecksummed extra entry MUST be rejected (400)
        import hashlib
        proj_bytes = json.dumps({"character_id": "extra_test"}).encode("utf-8")
        proj_sha = hashlib.sha256(proj_bytes).hexdigest()
        extra_buf = io.BytesIO()
        with zipfile.ZipFile(extra_buf, "w") as zf:
            zf.writestr("project.json", proj_bytes)
            zf.writestr("SHA256SUMS.txt", f"{proj_sha}  project.json\n")
            zf.writestr("sneaky_unlisted.txt", b"unverified")
        extra_b64 = base64.b64encode(extra_buf.getvalue()).decode("ascii")
        st, _, _ = _http_request(
            f"{base_url}/api/projects/bundle/import",
            method="POST",
            json_body={"bundle_zip": extra_b64},
        )
        assert st == 400

        # 9. Bundle export overwrite=false MUST return 409 Conflict; allow_overwrite=true succeeds
        st, _, _ = _http_request(
            f"{base_url}/api/projects/test_archer/bundle/export",
            method="POST",
            json_body={"allow_overwrite": False},
        )
        assert st == 409
        st, _, _ = _http_request(
            f"{base_url}/api/projects/test_archer/bundle/export",
            method="POST",
            json_body={"allow_overwrite": True},
        )
        assert st == 200


def test_cp05_skills_vfx_phases_unified_export_and_executor_honesty(isolated_ui_sandbox: Path) -> None:
    """Verify CP-05 views (8-10), routes (skills/vfx/phases/unified export), and WAITING_FOR_EXECUTOR honesty."""
    bundle_dir = isolated_ui_sandbox / "outputs" / "demo"
    projects_root = isolated_ui_sandbox / "projects"

    with _running_server(bundle_dir, projects_root) as base_url:
        # 1. All 10 views present in HTML + honest capability banner element
        st, _, body = _http_request(f"{base_url}/")
        assert st == 200
        html = body.decode("utf-8")
        for view_id in ("view-skills", "view-vfx", "view-phases", "capExecutor", "vfxPreviewCanvas", "expUnifiedExportBtn"):
            assert view_id in html, f"Missing CP-05 UI element {view_id}"

        # 2. Honest executor capability flags in /api/health
        st, _, body = _http_request(f"{base_url}/api/health")
        assert st == 200
        caps = json.loads(body.decode("utf-8"))["capabilities"]
        assert caps["OFFLINE_BUILD_AVAILABLE"] is True
        assert caps["WORKER_PROTOCOL_VALIDATED"] is True
        assert caps["AI_EXECUTOR_CONNECTED"] is False
        assert caps["executor_status"] == "WAITING_FOR_EXECUTOR"

        # 3. Create project for CP-05 unified routes
        st, _, body = _http_request(
            f"{base_url}/api/projects",
            method="POST",
            json_body={
                "character_id": "boss_titan",
                "display_name": "Boss Titan",
                "tier": "boss",
                "role": "boss",
                "profile": "apl_legacy_9state",
                "states": ["idle", "attack"],
                "reference_image": _make_data_url("PNG", (64, 64), (30, 30, 80)),
            },
        )
        assert st == 201, body.decode("utf-8", errors="replace")

        # 4. Skills propose -> list -> add -> update -> reorder -> remove
        st, _, body = _http_request(
            f"{base_url}/api/projects/boss_titan/skills/propose",
            method="POST",
            json_body={"tier": "boss", "role": "boss", "element": "shadow", "weapon": "greatsword"},
        )
        assert st == 200
        prop = json.loads(body.decode("utf-8"))
        assert prop["ok"] is True and len(prop["skills"]) >= 3

        st, _, body = _http_request(
            f"{base_url}/api/projects/boss_titan/skills",
            method="POST",
            json_body={"action": "add", "skill": {"skill_id": "cleave_burst", "category": "area_burst", "display_name": "Cleave Burst"}},
        )
        assert st == 200
        st, _, body = _http_request(f"{base_url}/api/projects/boss_titan/skills")
        assert st == 200
        skills = json.loads(body.decode("utf-8"))["skills"]
        assert any(s["skill_id"] == "cleave_burst" for s in skills)

        st, _, _ = _http_request(
            f"{base_url}/api/projects/boss_titan/skills",
            method="POST",
            json_body={"action": "update", "skill": {"skill_id": "cleave_burst", "category": "melee", "display_name": "Cleave Burst v2"}},
        )
        assert st == 200

        ids_rev = [s["skill_id"] for s in reversed(skills)]
        st, _, body = _http_request(
            f"{base_url}/api/projects/boss_titan/skills",
            method="POST",
            json_body={"action": "reorder", "order": ids_rev},
        )
        assert st == 200
        reordered = json.loads(body.decode("utf-8"))["skills"]
        assert len(reordered) == len(skills)
        assert [s["skill_id"] for s in reordered] == ids_rev

        st, _, _ = _http_request(
            f"{base_url}/api/projects/boss_titan/skills",
            method="POST",
            json_body={"action": "remove", "skill_id": "cleave_burst"},
        )
        assert st == 200

        # Reject invalid skill_id traversal
        st, _, _ = _http_request(
            f"{base_url}/api/projects/boss_titan/skills",
            method="POST",
            json_body={"action": "add", "skill": {"skill_id": "../bad"}},
        )
        assert st == 400

        # 5. VFX component add -> list -> remove
        st, _, body = _http_request(
            f"{base_url}/api/projects/boss_titan/vfx",
            method="POST",
            json_body={"action": "add", "component": {"effect_id": "shadow_wave", "kind": "projectile", "telegraph_shape": "line", "telegraph_radius": 64}},
        )
        assert st == 200
        st, _, body = _http_request(f"{base_url}/api/projects/boss_titan/vfx")
        assert st == 200
        vfx = json.loads(body.decode("utf-8"))
        assert any(c["effect_id"] == "shadow_wave" for c in vfx["components"])
        st, _, _ = _http_request(
            f"{base_url}/api/projects/boss_titan/vfx",
            method="POST",
            json_body={"action": "remove", "effect_id": "shadow_wave"},
        )
        assert st == 200

        # 6. Boss phase add -> list -> update -> remove
        first_skill_id = skills[0]["skill_id"]
        st, _, _ = _http_request(
            f"{base_url}/api/projects/boss_titan/phases",
            method="POST",
            json_body={"action": "add", "phase": {"phase_id": "phase_2", "display_name": "Awakened", "active_skill_ids": [first_skill_id], "transition_animation_ref": "awaken"}},
        )
        assert st == 200
        st, _, body = _http_request(f"{base_url}/api/projects/boss_titan/phases")
        assert st == 200
        assert any(p["phase_id"] == "phase_2" for p in json.loads(body.decode("utf-8"))["phases"])
        st, _, _ = _http_request(
            f"{base_url}/api/projects/boss_titan/phases",
            method="POST",
            json_body={"action": "update", "phase": {"phase_id": "phase_2", "display_name": "Awakened v2"}},
        )
        assert st == 200

        # 7. Unified export (first succeeds, second overwrite=false returns 409, overwrite=true succeeds)
        st, _, body = _http_request(
            f"{base_url}/api/projects/boss_titan/export/unified",
            method="POST",
            json_body={"allow_overwrite": False},
        )
        assert st == 200
        uexp = json.loads(body.decode("utf-8"))
        assert uexp["ok"] is True
        gates = uexp["manifest"].get("gates") if isinstance(uexp["manifest"].get("gates"), dict) else uexp["manifest"]
        assert gates["game_integration_ready"] is False
        st, _, _ = _http_request(
            f"{base_url}/api/projects/boss_titan/export/unified",
            method="POST",
            json_body={"allow_overwrite": False},
        )
        assert st == 409
        st, _, _ = _http_request(
            f"{base_url}/api/projects/boss_titan/export/unified",
            method="POST",
            json_body={"allow_overwrite": True},
        )
        assert st == 200

        # 8. Strict mode='production' fails closed with HTTP 422 + blocker_codes, and invalid mode returns 400
        st, _, body = _http_request(
            f"{base_url}/api/projects/boss_titan/export/unified",
            method="POST",
            json_body={"allow_overwrite": True, "mode": "invalid_mode"},
        )
        assert st == 400

        st, _, body = _http_request(
            f"{base_url}/api/projects/boss_titan/export/unified",
            method="POST",
            json_body={"allow_overwrite": True, "mode": "production"},
        )
        assert st == 422, body.decode("utf-8", errors="replace")
        uexp_prod = json.loads(body.decode("utf-8"))
        assert uexp_prod["ok"] is False
        assert uexp_prod["production_ok"] is False
        assert isinstance(uexp_prod.get("blocker_codes"), list) and len(uexp_prod["blocker_codes"]) >= 1

        # 9. Minimal runtime export route (preview ok, overwrite 409, production 422)
        st, _, body = _http_request(
            f"{base_url}/api/projects/boss_titan/export/runtime",
            method="POST",
            json_body={"allow_overwrite": False, "mode": "preview"},
        )
        assert st == 200, body.decode("utf-8", errors="replace")
        rexp = json.loads(body.decode("utf-8"))
        assert rexp["ok"] is True
        st, _, _ = _http_request(
            f"{base_url}/api/projects/boss_titan/export/runtime",
            method="POST",
            json_body={"allow_overwrite": False, "mode": "preview"},
        )
        assert st == 409
        st, _, body = _http_request(
            f"{base_url}/api/projects/boss_titan/export/runtime",
            method="POST",
            json_body={"allow_overwrite": True, "mode": "production"},
        )
        assert st == 422, body.decode("utf-8", errors="replace")
        rexp_prod = json.loads(body.decode("utf-8"))
        assert rexp_prod["ok"] is False
        assert rexp_prod["production_ok"] is False
        assert isinstance(rexp_prod.get("blocker_codes"), list) and len(rexp_prod["blocker_codes"]) >= 1

        # 10. Verify UI exposes mode selector, runtime export, coverage panel, and normalize buttons
        st, _, html_bytes = _http_request(f"{base_url}/")
        assert st == 200
        html_text = html_bytes.decode("utf-8")
        assert 'id="expMode"' in html_text
        assert 'id="expRuntimeExportBtn"' in html_text
        assert 'id="expVerifyRuntimeBtn"' in html_text
        assert 'id="expRuntimeCoverage"' in html_text
        assert 'id="covSkills"' in html_text
        assert 'id="covComposites"' in html_text
        assert 'id="skNormalizeBtn"' in html_text
        assert 'id="vfxNormalizeBtn"' in html_text
        assert 'id="phNormalizeBtn"' in html_text


def test_cp052_ui_error_status_mapping_and_normalize_verify_routes(isolated_ui_sandbox: Path, monkeypatch: Any) -> None:
    """CP-05.2 (T22): verify 403/409/422 mappings, blocker_codes parity, and normalize/verify-runtime delegation."""
    from character_pixel.factory import runtime_export as rexp_mod
    from character_pixel.factory import security as sec_mod
    from character_pixel.factory import unified_export as uexp_mod
    from character_pixel import factory as factory_mod

    bundle_dir = isolated_ui_sandbox / "outputs" / "demo"
    projects_root = isolated_ui_sandbox / "projects"

    with _running_server(bundle_dir, projects_root) as base_url:
        # Create project
        st, _, body = _http_request(
            f"{base_url}/api/projects",
            method="POST",
            json_body={
                "character_id": "t22_boss",
                "display_name": "T22 Boss",
                "tier": "boss",
                "role": "boss",
                "profile": "apl_legacy_9state",
                "states": ["idle", "attack"],
                "reference_image": _make_data_url("PNG", (64, 64), (20, 40, 60)),
            },
        )
        assert st == 201, body.decode("utf-8", errors="replace")

        # 1. Safe-export error codes -> HTTP 403 (UNMANAGED_OUTPUT_DIR, PROTECTED_DESCENDANT_DIR, UNSAFE_OUTPUT_DIR, RESERVED_NAME)
        for err_code in ("UNMANAGED_OUTPUT_DIR", "PROTECTED_DESCENDANT_DIR", "UNSAFE_OUTPUT_DIR", "RESERVED_NAME"):
            def _raise_403(*args: Any, _code: str = err_code, **kwargs: Any) -> Any:
                raise sec_mod.FactoryError(_code, f"Simulated {_code}")

            monkeypatch.setattr(uexp_mod, "export_unified_package", _raise_403)
            st, _, b = _http_request(
                f"{base_url}/api/projects/t22_boss/export/unified",
                method="POST",
                json_body={"allow_overwrite": True, "mode": "preview"},
            )
            assert st == 403, f"Expected 403 for {err_code}, got {st}: {b.decode('utf-8', errors='replace')}"
            assert json.loads(b.decode("utf-8"))["code"] == err_code

        # 2. OVERWRITE_REFUSED -> HTTP 409
        def _raise_409(*args: Any, **kwargs: Any) -> Any:
            raise sec_mod.FactoryError("OVERWRITE_REFUSED", "Simulated overwrite refusal")

        monkeypatch.setattr(rexp_mod, "export_minimal_runtime_package", _raise_409)
        st, _, b = _http_request(
            f"{base_url}/api/projects/t22_boss/export/runtime",
            method="POST",
            json_body={"allow_overwrite": False, "mode": "preview"},
        )
        assert st == 409, f"Expected 409 for OVERWRITE_REFUSED, got {st}"
        assert json.loads(b.decode("utf-8"))["code"] == "OVERWRITE_REFUSED"

        # 3. Strict production failure -> HTTP 422 with exact CP-05.2 blocker_codes
        expected_blockers = ["OPAQUE_KEY_FLOOD", "PHASE_CLIPS_INCOMPLETE", "RAW_JPEG_IN_RUNTIME"]

        def _fail_prod(*args: Any, **kwargs: Any) -> dict[str, Any]:
            return {
                "ok": False,
                "production_ok": False,
                "mode": "production",
                "blocker_codes": list(expected_blockers),
                "error": "Strict CP-05.2 validation failed.",
            }

        monkeypatch.setattr(rexp_mod, "export_minimal_runtime_package", _fail_prod)
        st, _, b = _http_request(
            f"{base_url}/api/projects/t22_boss/export/runtime",
            method="POST",
            json_body={"allow_overwrite": True, "mode": "production"},
        )
        assert st == 422, f"Expected 422 for production_ok=False, got {st}"
        payload = json.loads(b.decode("utf-8"))
        assert payload["production_ok"] is False
        assert payload["blocker_codes"] == expected_blockers

        # 4. VFX & Phase normalize routes delegate cleanly
        monkeypatch.setattr(
            factory_mod,
            "normalize_component_sheet",
            lambda root, cid, eid, **kw: {"ok": True, "effect_id": eid, "grid": kw.get("grid")},
            raising=False,
        )
        monkeypatch.setattr(
            factory_mod,
            "normalize_phase_sheet",
            lambda root, cid, pid, **kw: {"ok": True, "phase_id": pid, "art_status": "TRANSITION_NORMALIZED"},
            raising=False,
        )
        st, _, b = _http_request(
            f"{base_url}/api/projects/t22_boss/vfx/normalize",
            method="POST",
            json_body={"effect_id": "shadow_wave", "grid": [2, 3], "key_color": "#00FF00"},
        )
        assert st == 200, b.decode("utf-8", errors="replace")
        vfx_n = json.loads(b.decode("utf-8"))
        assert vfx_n["ok"] is True and vfx_n["normalized_count"] == 1
        assert vfx_n["results"][0]["effect_id"] == "shadow_wave"

        st, _, b = _http_request(
            f"{base_url}/api/projects/t22_boss/phases/normalize",
            method="POST",
            json_body={"phase_id": "phase_2", "sheet_kind": "transition"},
        )
        assert st == 200, b.decode("utf-8", errors="replace")
        ph_n = json.loads(b.decode("utf-8"))
        assert ph_n["ok"] is True and ph_n["normalized_count"] == 1
        assert ph_n["results"][0]["art_status"] == "TRANSITION_NORMALIZED"

        # Invalid hex key_color rejected -> 400
        st, _, _ = _http_request(
            f"{base_url}/api/projects/t22_boss/vfx/normalize",
            method="POST",
            json_body={"effect_id": "shadow_wave", "key_color": "green"},
        )
        assert st == 400

        # 5. export/verify-runtime traversal rejected -> 403
        st, _, _ = _http_request(
            f"{base_url}/api/projects/t22_boss/export/verify-runtime",
            method="POST",
            json_body={"runtime_path": "../../etc"},
        )
        assert st == 403

        # 6. export/verify-runtime delegates and maps production_ok=False -> 422 with exact blocker_codes
        rt_dir = projects_root.resolve().parent / "outputs" / "exports" / "runtime" / "t22_boss"
        rt_dir.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(
            factory_mod,
            "verify_runtime_only_playback",
            lambda p, max_opaque_key_ratio=0.02: {
                "ok": False,
                "production_ok": False,
                "raw_jpeg_count": 1,
                "blocker_codes": ["RAW_JPEG_IN_RUNTIME"],
            },
            raising=False,
        )
        st, _, b = _http_request(
            f"{base_url}/api/projects/t22_boss/export/verify-runtime",
            method="POST",
            json_body={},
        )
        assert st == 422, b.decode("utf-8", errors="replace")
        vr = json.loads(b.decode("utf-8"))
        assert vr["production_ok"] is False and vr["blocker_codes"] == ["RAW_JPEG_IN_RUNTIME"]

        # 6b. CP-05.2.1: 12 skills / 0 composites must fail closed (422) even if mock returns ok=True
        monkeypatch.setattr(
            factory_mod,
            "verify_runtime_only_playback",
            lambda p, max_opaque_key_ratio=0.02: {
                "ok": True,
                "production_ok": True,
                "raw_jpeg_count": 0,
                "skills_expected": 12,
                "skills_rendered": 0,
                "phase_variants_expected": 12,
                "phase_variants_rendered": 0,
                "timeline_samples_expected": 72,
                "timeline_samples_rendered": 0,
                "composites_checked": 0,
                "events_checked": 0,
                "missing_or_skipped": ["slash_arc"],
                "blocker_codes": [],
            },
            raising=False,
        )
        st, _, b = _http_request(
            f"{base_url}/api/projects/t22_boss/export/verify-runtime",
            method="POST",
            json_body={},
        )
        assert st == 422, b.decode("utf-8", errors="replace")
        vr_empty = json.loads(b.decode("utf-8"))
        assert vr_empty["ok"] is False and vr_empty["production_ok"] is False
        assert "SKILL_PLAYBACK_EMPTY" in vr_empty["blocker_codes"]
        assert "SKILL_COVERAGE_INCOMPLETE" in vr_empty["blocker_codes"]
        assert vr_empty["skills_expected"] == 12 and vr_empty["composites_checked"] == 0
        assert vr_empty["missing_or_skipped"] == ["slash_arc"]

        # 6c. CP-05.2.1: full coverage ledger returns 200 and exposes all fields
        monkeypatch.setattr(
            factory_mod,
            "verify_runtime_only_playback",
            lambda p, max_opaque_key_ratio=0.02: {
                "ok": True,
                "production_ok": True,
                "raw_jpeg_count": 0,
                "opaque_key_ratio_max": 0.0,
                "skills_expected": 12,
                "skills_rendered": 12,
                "phase_variants_expected": 12,
                "phase_variants_rendered": 12,
                "layers_expected": 24,
                "layers_rendered": 24,
                "timeline_samples_expected": 72,
                "timeline_samples_rendered": 72,
                "composites_checked": 12,
                "events_checked": 24,
                "missing_or_skipped": [],
                "blocker_codes": [],
            },
            raising=False,
        )
        st, _, b = _http_request(
            f"{base_url}/api/projects/t22_boss/export/verify-runtime",
            method="POST",
            json_body={},
        )
        assert st == 200, b.decode("utf-8", errors="replace")
        vr_ok = json.loads(b.decode("utf-8"))
        assert vr_ok["ok"] is True and vr_ok["production_ok"] is True and vr_ok["raw_jpeg_count"] == 0
        for key, expected in (
            ("skills_expected", 12),
            ("skills_rendered", 12),
            ("phase_variants_expected", 12),
            ("phase_variants_rendered", 12),
            ("layers_expected", 24),
            ("layers_rendered", 24),
            ("timeline_samples_expected", 72),
            ("timeline_samples_rendered", 72),
            ("composites_checked", 12),
            ("events_checked", 24),
            ("missing_or_skipped", []),
        ):
            assert vr_ok[key] == expected, f"Mismatch for {key}: {vr_ok.get(key)} != {expected}"

        # 7. CP-05.2.1: new strict blocker codes map to HTTP 422
        for err_code in (
            "SKILL_PLAYBACK_EMPTY",
            "SKILL_BINDING_MISSING",
            "SKILL_COVERAGE_INCOMPLETE",
            "PHASE_SKILL_CLIP_MISSING",
            "PHASE_FALLBACK_TO_PHASE1",
            "RUNTIME_REF_UNRESOLVED",
        ):
            def _raise_422(*args: Any, _code: str = err_code, **kwargs: Any) -> Any:
                raise sec_mod.FactoryError(_code, f"Simulated {_code}")

            monkeypatch.setattr(rexp_mod, "export_minimal_runtime_package", _raise_422)
            st, _, b = _http_request(
                f"{base_url}/api/projects/t22_boss/export/runtime",
                method="POST",
                json_body={"allow_overwrite": True, "mode": "production"},
            )
            assert st == 422, f"Expected 422 for {err_code}, got {st}: {b.decode('utf-8', errors='replace')}"
            assert json.loads(b.decode("utf-8"))["code"] == err_code

        # 8. CP-05.2.1: POST /api/projects/<id>/skills/normalize delegates cleanly and rejects bad inputs
        captured_skill_norm: dict[str, Any] = {}

        def _fake_skill_norm(root: Any, cid_arg: str, sid_arg: str, **kw: Any) -> dict[str, Any]:
            captured_skill_norm.update({"cid": cid_arg, "sid": sid_arg, **kw})
            return {"ok": True, "skill_id": sid_arg, "grid": kw.get("grid")}

        monkeypatch.setattr(factory_mod, "normalize_skill_body_sheet", _fake_skill_norm, raising=False)
        st, _, b = _http_request(
            f"{base_url}/api/projects/t22_boss/skills/normalize",
            method="POST",
            json_body={
                "skill_id": "warding_slash",
                "grid": "2x3",
                "fps": 12,
                "phase_id": "phase_1",
                "loop": False,
                "hold": True,
                "key_color": "#00FF00",
            },
        )
        assert st == 200, b.decode("utf-8", errors="replace")
        sk_n = json.loads(b.decode("utf-8"))
        assert sk_n["ok"] is True and sk_n["skill_id"] == "warding_slash"
        assert sk_n["source"] == "factory.normalize_skill_body_sheet"
        assert captured_skill_norm["cid"] == "t22_boss" and captured_skill_norm["grid"] == "2x3"
        assert captured_skill_norm["phase_id"] == "phase_1" and captured_skill_norm["hold"] is True

        # Invalid skill_id or missing skill_id -> 400
        st, _, _ = _http_request(
            f"{base_url}/api/projects/t22_boss/skills/normalize",
            method="POST",
            json_body={"skill_id": "../bad"},
        )
        assert st == 400
        st, _, _ = _http_request(
            f"{base_url}/api/projects/t22_boss/skills/normalize",
            method="POST",
            json_body={},
        )
        assert st == 400
        st, _, _ = _http_request(
            f"{base_url}/api/projects/t22_boss/skills/normalize",
            method="POST",
            json_body={"skill_id": "warding_slash", "key_color": "green"},
        )
        assert st == 400

        # ok=False from normalize_skill_body_sheet -> 422
        monkeypatch.setattr(
            factory_mod,
            "normalize_skill_body_sheet",
            lambda root, cid_arg, sid_arg, **kw: {
                "ok": False,
                "skill_id": sid_arg,
                "blocker_codes": ["SKILL_PLAYBACK_EMPTY"],
            },
            raising=False,
        )
        st, _, b = _http_request(
            f"{base_url}/api/projects/t22_boss/skills/normalize",
            method="POST",
            json_body={"skill_id": "warding_slash"},
        )
        assert st == 422, b.decode("utf-8", errors="replace")
        assert json.loads(b.decode("utf-8"))["blocker_codes"] == ["SKILL_PLAYBACK_EMPTY"]


def test_cp0522_ui_coverage_diagnostics_and_422_codes(isolated_ui_sandbox: Path, monkeypatch: Any) -> None:
    """CP-05.2.2 (T27): verify new coverage panel fields, GIF-vs-rational wording, all 8 new 422 codes, and 403/409 parity."""
    from character_pixel import factory as factory_mod
    from character_pixel.factory import runtime_export as rexp_mod
    from character_pixel.factory import security as sec_mod

    bundle_dir = isolated_ui_sandbox / "outputs" / "demo"
    projects_root = isolated_ui_sandbox / "projects"

    with _running_server(bundle_dir, projects_root) as base_url:
        # 1. All 10 views + new CP-05.2.2 coverage diagnostic elements & honest GIF-vs-rational label
        st, _, html_bytes = _http_request(f"{base_url}/")
        assert st == 200
        html = html_bytes.decode("utf-8")
        for view_id in (
            "view-library",
            "view-new",
            "view-canonical",
            "view-factory",
            "view-review",
            "view-export",
            "view-batch",
            "view-skills",
            "view-vfx",
            "view-phases",
        ):
            assert view_id in html, f"Missing view {view_id}"
        for elem_id in (
            "covTimebase",
            "covSourceFrame",
            "covLogicalVsGif",
            "covPreviewNote",
            "covPerSkillDetails",
        ):
            assert f'id="{elem_id}"' in html, f"Missing CP-05.2.2 element {elem_id}"
        assert "rational_ms" in html
        assert "GIF" in html and "10ms" in html
        assert "executable_timing" in html and "design_intent_timing" in html

        # 2. Create project + runtime export target directory
        st, _, body = _http_request(
            f"{base_url}/api/projects",
            method="POST",
            json_body={
                "character_id": "t27_hero",
                "display_name": "T27 Hero",
                "tier": "boss",
                "role": "boss",
                "profile": "apl_legacy_9state",
                "states": ["idle", "attack"],
                "reference_image": _make_data_url("PNG", (64, 64), (25, 35, 75)),
            },
        )
        assert st == 201, body.decode("utf-8", errors="replace")
        rt_dir = projects_root.resolve().parent / "outputs" / "exports" / "runtime" / "t27_hero"
        rt_dir.mkdir(parents=True, exist_ok=True)

        # 3. Full CP-05.2.2 verify-runtime payload -> HTTP 200 with all new fields preserved
        rich_payload = {
            "ok": True,
            "production_ok": True,
            "raw_jpeg_count": 0,
            "timebase_unit": "rational_ms",
            "skills_expected": 1,
            "skills_rendered": 1,
            "phase_variants_expected": 1,
            "phase_variants_rendered": 1,
            "layers_expected": 3,
            "layers_rendered": 3,
            "timeline_samples_expected": 12,
            "timeline_samples_rendered": 12,
            "logical_samples_total": 12,
            "encoded_gif_frames_total": 10,
            "preview_timing_note": "GIF preview is 10ms quantized; rational_ms verification is authoritative.",
            "anchor_overlays": ["previews/warding_slash_anchors.png"],
            "scale_comparison_strips": ["previews/scale_comparison.png"],
            "composites_checked": 12,
            "events_checked": 3,
            "missing_or_skipped": [],
            "blocker_codes": [],
            "source_frame_coverage": {
                "ok": True,
                "body_variants_full": 1,
                "body_variants_total": 1,
                "vfx_instances_full": 2,
                "vfx_instances_total": 2,
                "body_missing_total": 0,
                "vfx_missing_total": 0,
            },
            "per_skill_results": [
                {
                    "skill_id": "warding_slash",
                    "phase_id": "phase_1",
                    "source_frame_coverage": {
                        "body": {"expected": [0, 1, 2, 3, 4, 5], "visited": [0, 1, 2, 3, 4, 5], "missing": [], "unexpected": [], "ok": True},
                        "vfx_instances": [
                            {"instance_index": 0, "instance_id": "fx_0", "effect_id": "slash_arc", "expected": [0, 1, 2, 3], "visited": [0, 1, 2, 3], "missing": [], "unexpected": [], "ok": True},
                            {"instance_index": 1, "instance_id": "fx_1", "effect_id": "slash_arc", "expected": [0, 1, 2, 3], "visited": [0, 1, 2, 3], "missing": [], "unexpected": [], "ok": True},
                        ],
                    },
                    "body_transform": {
                        "native_size": [420, 433],
                        "logical_size": [160, 165],
                        "uniform_scale": 0.39,
                        "logical_pivot": [80, 152],
                        "foot_baseline_y": 152,
                        "facing": "right",
                        "calibration_status": "CALIBRATED",
                    },
                    "executable_timing": {
                        "body_frame_count": 6,
                        "body_fps": 10,
                        "composite_duration_ms": 600,
                        "timebase_unit": "rational_ms",
                    },
                    "design_intent_timing": {
                        "authoritative": False,
                        "frame_count": 6,
                        "duration_ms": 500,
                    },
                    "resolved_anchors": [
                        {
                            "instance_index": 0,
                            "instance_id": "fx_0",
                            "effect_id": "slash_arc",
                            "requested_anchor": "hand_weapon",
                            "resolved_anchor": "hand_weapon",
                            "coordinate_space": "logical",
                            "anchor_xy_logical": [98, 102],
                            "vfx_origin_xy_logical": [98, 102],
                            "layer_order": "front",
                        }
                    ],
                }
            ],
        }
        monkeypatch.setattr(factory_mod, "verify_runtime_only_playback", lambda p, max_opaque_key_ratio=0.02: rich_payload, raising=False)
        st, _, b = _http_request(f"{base_url}/api/projects/t27_hero/export/verify-runtime", method="POST", json_body={})
        assert st == 200, b.decode("utf-8", errors="replace")
        vr = json.loads(b.decode("utf-8"))
        assert vr["timebase_unit"] == "rational_ms"
        assert vr["logical_samples_total"] == 12
        assert vr["encoded_gif_frames_total"] == 10
        assert vr["source_frame_coverage"]["vfx_instances_full"] == 2
        assert vr["anchor_overlays"] == ["previews/warding_slash_anchors.png"]
        assert vr["scale_comparison_strips"] == ["previews/scale_comparison.png"]
        assert vr["per_skill_results"][0]["body_transform"]["foot_baseline_y"] == 152
        assert vr["per_skill_results"][0]["design_intent_timing"]["authoritative"] is False
        assert vr["per_skill_results"][0]["resolved_anchors"][0]["resolved_anchor"] == "hand_weapon"

        # 4. Fail-closed 422 when source_frame_coverage reports missing body or VFX frames even if mock says ok=True
        gap_payload = dict(rich_payload)
        gap_payload["source_frame_coverage"] = {
            "ok": False,
            "body_variants_full": 0,
            "body_variants_total": 1,
            "vfx_instances_full": 1,
            "vfx_instances_total": 2,
            "body_missing_total": 1,
            "vfx_missing_total": 2,
        }
        monkeypatch.setattr(factory_mod, "verify_runtime_only_playback", lambda p, max_opaque_key_ratio=0.02: gap_payload, raising=False)
        st, _, b = _http_request(f"{base_url}/api/projects/t27_hero/export/verify-runtime", method="POST", json_body={})
        assert st == 422, f"Expected 422 on missing source frames, got {st}"
        vr_gap = json.loads(b.decode("utf-8"))
        assert vr_gap["ok"] is False and vr_gap["production_ok"] is False
        assert "BODY_FRAME_COVERAGE_INCOMPLETE" in vr_gap["blocker_codes"]
        assert "VFX_FRAME_COVERAGE_INCOMPLETE" in vr_gap["blocker_codes"]

        # 5. All 8 new CP-05.2.2 strict blocker codes map to HTTP 422
        for err_code in (
            "INVALID_PLAYBACK_TIMING",
            "BODY_FRAME_COVERAGE_INCOMPLETE",
            "VFX_FRAME_COVERAGE_INCOMPLETE",
            "PHASE_OWNERSHIP_VIOLATION",
            "TIMING_CONTRACT_CONFLICT",
            "INVALID_EVENT_TIMESTAMP",
            "VFX_ANCHOR_UNRESOLVED",
            "INVALID_TRANSFORM_CONTRACT",
        ):
            def _raise_422(*args: Any, _code: str = err_code, **kwargs: Any) -> Any:
                raise sec_mod.FactoryError(_code, f"Simulated {_code}")

            monkeypatch.setattr(rexp_mod, "export_minimal_runtime_package", _raise_422)
            st, _, b = _http_request(
                f"{base_url}/api/projects/t27_hero/export/runtime",
                method="POST",
                json_body={"allow_overwrite": True, "mode": "production"},
            )
            assert st == 422, f"Expected 422 for {err_code}, got {st}: {b.decode('utf-8', errors='replace')}"
            assert json.loads(b.decode("utf-8"))["code"] == err_code

        # 6. Parity check: 403 traversal, 403 cross-origin, 409 overwrite refusal remain intact
        st, _, _ = _http_request(f"{base_url}/api/file?path=../../etc/passwd")
        assert st == 403
        st, _, _ = _http_request(
            f"{base_url}/api/validate",
            method="POST",
            json_body={},
            extra_headers={"Origin": "https://evil.example"},
        )
        assert st == 403

        def _raise_409(*args: Any, **kwargs: Any) -> Any:
            raise sec_mod.FactoryError("OVERWRITE_REFUSED", "Existing managed dir")

        monkeypatch.setattr(rexp_mod, "export_minimal_runtime_package", _raise_409)
        st, _, _ = _http_request(
            f"{base_url}/api/projects/t27_hero/export/runtime",
            method="POST",
            json_body={"allow_overwrite": False, "mode": "preview"},
        )
        assert st == 409
