"""Cross-platform headless UI smoke check for Character-Pixel Factory UI server."""

from __future__ import annotations

import base64
import io
import json
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from pathlib import Path

from PIL import Image

from character_pixel.preview.server import create_server


def _png_data_url() -> str:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (0, 255, 0)).save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _post_json(url: str, payload: dict, headers: dict | None = None) -> tuple[int, dict]:
    hdrs = {"Content-Type": "application/json"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=hdrs,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def main() -> int:
    bundle_dir = Path(sys.argv[1] if len(sys.argv) > 1 else "outputs/ci_demo").resolve()
    out_json = Path(sys.argv[2] if len(sys.argv) > 2 else "outputs/ci_evidence/ui_smoke.json")
    out_json.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="cp_ui_smoke_") as tmp_dir:
        projects_root = Path(tmp_dir) / "projects"
        httpd = create_server(bundle_dir=bundle_dir, host="127.0.0.1", port=0, projects_root=projects_root)
        host, port = httpd.server_address[:2]
        base = f"http://{host}:{port}"
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            with urllib.request.urlopen(f"{base}/", timeout=10) as r:
                html = r.read().decode("utf-8")
                assert r.status == 200 and "view-library" in html and "view-batch" in html
                assert "view-skills" in html and "view-vfx" in html and "view-phases" in html
                assert "vfxNormalizeBtn" in html and "phNormalizeBtn" in html and "expVerifyRuntimeBtn" in html
                assert "skNormalizeBtn" in html and "expRuntimeCoverage" in html and "covSkills" in html and "covComposites" in html
                assert "capabilityBanner" in html and "capExecutor" in html and "layerModeGroup" in html and "workerSummary" in html
            with urllib.request.urlopen(f"{base}/api/health", timeout=10) as r:
                health = json.loads(r.read().decode("utf-8"))
                assert health["status"] == "ok" and health["factory_ui"] is True
                caps = health["capabilities"]
                assert caps["OFFLINE_BUILD_AVAILABLE"] is True
                assert caps["AGENT_AUTOMATED_AVAILABLE"] is True
                assert caps["DIRECT_AI_EXECUTION_AVAILABLE"] is False
                assert caps["AI_EXECUTOR_CONNECTED"] is False
                assert caps["executor_status"] == "WAITING_FOR_EXECUTOR"
            with urllib.request.urlopen(f"{base}/api/roles", timeout=10) as r:
                roles_resp = json.loads(r.read().decode("utf-8"))
                for rk in ("tank_shield", "melee", "ranged_archer", "mage", "floating_support", "boss"):
                    assert rk in roles_resp["roles"], f"Missing role preset {rk}"
            with urllib.request.urlopen(f"{base}/api/worker/status", timeout=10) as r:
                ws = json.loads(r.read().decode("utf-8"))
                assert ws["ok"] is True and ws["capabilities"]["DIRECT_AI_EXECUTION_AVAILABLE"] is False
            with urllib.request.urlopen(f"{base}/api/manifest", timeout=10) as r:
                man = json.loads(r.read().decode("utf-8"))
                assert len(man["states"]) == 9
                assert man["qc"]["ok"] is True
                assert man["qc"]["checks"]["total_frames"] == 63
                page_url = man["pages"][0]["file_url"]
            with urllib.request.urlopen(f"{base}{page_url}", timeout=10) as r:
                assert r.status == 200 and len(r.read()) > 1000

            val_code, val = _post_json(f"{base}/api/validate", {})
            assert val_code == 200 and val["qc"]["ok"] is True

            build_code, _ = _post_json(f"{base}/api/build", {"key_color": "NOT_A_HEX"})
            assert build_code == 400, f"Expected 400 on invalid /api/build, got {build_code}"

            export_code, _ = _post_json(f"{base}/api/export", {"target": "invalid_target"})
            assert export_code == 400, f"Expected 400 on invalid /api/export, got {export_code}"

            # Factory UI flow: create project -> canonical PROVISIONAL -> WAITING_FOR_AGENT job -> batch
            st_code, proj = _post_json(
                f"{base}/api/projects",
                {
                    "character_id": "smoke_hero",
                    "tier": "standard",
                    "profile": "apl_legacy_9state",
                    "states": ["idle", "attack"],
                    "reference_image": _png_data_url(),
                },
            )
            assert st_code == 201 and proj["identity"]["approval_status"] == "PROVISIONAL"

            job_code, job_resp = _post_json(
                f"{base}/api/projects/smoke_hero/jobs/generate",
                {"states": ["idle"]},
            )
            assert job_code == 200 and job_resp["status"] == "WAITING_FOR_AGENT"

            with urllib.request.urlopen(f"{base}/api/batch", timeout=10) as r:
                batch = json.loads(r.read().decode("utf-8"))
                assert batch["total_projects"] == 1 and batch["waiting_for_agent"] == 1

            # Portable bundle export + fail-closed import (overwrite=false -> 409)
            bexp_code, bexp = _post_json(f"{base}/api/projects/smoke_hero/bundle/export", {})
            assert bexp_code == 200 and bexp["ok"] is True and bexp["bundle_file"].endswith(".zip")
            bimp_code, _ = _post_json(
                f"{base}/api/projects/bundle/import",
                {"bundle_path": bexp["bundle_file"], "overwrite": False},
            )
            assert bimp_code == 409, f"Expected 409 on unapproved overwrite, got {bimp_code}"
            bimp_ok_code, bimp_ok = _post_json(
                f"{base}/api/projects/bundle/import",
                {"bundle_path": bexp["bundle_file"], "overwrite": True},
            )
            assert bimp_ok_code == 200 and bimp_ok["character_id"] == "smoke_hero"

            # CP-05 unified routes: skills/propose -> vfx -> phases -> export/unified
            sk_code, sk_resp = _post_json(
                f"{base}/api/projects/smoke_hero/skills/propose",
                {"tier": "standard", "role": "melee", "element": "neutral", "weapon": "blade"},
            )
            assert sk_code == 200 and sk_resp["ok"] is True and len(sk_resp["skills"]) >= 1
            vfx_code, vfx_resp = _post_json(
                f"{base}/api/projects/smoke_hero/vfx",
                {"action": "add", "component": {"effect_id": "smoke_slash", "kind": "vfx"}},
            )
            assert vfx_code == 200 and vfx_resp["ok"] is True
            ph_code, ph_resp = _post_json(
                f"{base}/api/projects/smoke_hero/phases",
                {"action": "add", "phase": {"phase_id": "phase_1", "display_name": "Phase 1"}},
            )
            assert ph_code == 200 and ph_resp["ok"] is True
            uexp_code, uexp_resp = _post_json(
                f"{base}/api/projects/smoke_hero/export/unified",
                {"allow_overwrite": True, "mode": "preview"},
            )
            assert uexp_code == 200 and uexp_resp["ok"] is True

            uexp_prod_code, uexp_prod_resp = _post_json(
                f"{base}/api/projects/smoke_hero/export/unified",
                {"allow_overwrite": True, "mode": "production"},
            )
            assert uexp_prod_code == 422, f"Expected 422 on incomplete production unified export, got {uexp_prod_code}"
            assert uexp_prod_resp["production_ok"] is False and isinstance(uexp_prod_resp.get("blocker_codes"), list)

            rexp_code, rexp_resp = _post_json(
                f"{base}/api/projects/smoke_hero/export/runtime",
                {"allow_overwrite": True, "mode": "preview"},
            )
            assert rexp_code == 200 and rexp_resp["ok"] is True

            rexp_prod_code, rexp_prod_resp = _post_json(
                f"{base}/api/projects/smoke_hero/export/runtime",
                {"allow_overwrite": True, "mode": "production"},
            )
            assert rexp_prod_code == 422, f"Expected 422 on incomplete production runtime export, got {rexp_prod_code}"
            assert rexp_prod_resp["production_ok"] is False and isinstance(rexp_prod_resp.get("blocker_codes"), list)

            vr_code, vr_resp = _post_json(
                f"{base}/api/projects/smoke_hero/export/verify-runtime",
                {},
            )
            assert vr_code in (200, 422), f"Unexpected verify-runtime status {vr_code}: {vr_resp}"
            assert isinstance(vr_resp.get("blocker_codes"), list)
            for cov_key in (
                "skills_expected",
                "skills_rendered",
                "phase_variants_expected",
                "phase_variants_rendered",
                "layers_expected",
                "layers_rendered",
                "timeline_samples_expected",
                "timeline_samples_rendered",
                "composites_checked",
                "events_checked",
                "missing_or_skipped",
            ):
                assert cov_key in vr_resp, f"Missing verify-runtime coverage key {cov_key}"

            vr_trav_code, _ = _post_json(
                f"{base}/api/projects/smoke_hero/export/verify-runtime",
                {"runtime_path": "../../etc"},
            )
            assert vr_trav_code == 403, f"Expected 403 on verify-runtime traversal, got {vr_trav_code}"

            # Security checks: traversal 403 + cross-origin POST 403
            blocked = False
            try:
                urllib.request.urlopen(f"{base}/api/file?path=../../etc/passwd", timeout=10)
            except urllib.error.HTTPError as e:
                blocked = e.code == 403
            assert blocked, "Expected 403 on path traversal"

            origin_code, _ = _post_json(
                f"{base}/api/validate",
                {},
                headers={"Origin": "https://evil.example"},
            )
            assert origin_code == 403, f"Expected 403 on cross-origin POST, got {origin_code}"

            out_json.write_text(
                json.dumps(
                    {
                        "ok": True,
                        "states": len(man["states"]),
                        "frames": 63,
                        "factory_ui_views": 10,
                        "cp05_skills_vfx_phases_unified_ok": True,
                        "capabilities_banner_ok": True,
                        "roles_ok": True,
                        "worker_status_ok": True,
                        "bundle_export_import_ok": True,
                        "project_create_ok": True,
                        "waiting_for_agent_ok": True,
                        "batch_ok": True,
                        "build_route_checked": True,
                        "export_route_checked": True,
                        "traversal_403": True,
                        "origin_403": True,
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            print(
                f"UI_SMOKE_PASS states={len(man['states'])} frames=63 views=10 "
                f"project=True waiting_for_agent=True batch=True cp05=True traversal_403=True origin_403=True"
            )
            return 0
        finally:
            httpd.shutdown()
            httpd.server_close()
            t.join(timeout=5)


if __name__ == "__main__":
    raise SystemExit(main())
