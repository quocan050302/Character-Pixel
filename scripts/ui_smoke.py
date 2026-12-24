"""Cross-platform headless UI smoke check for Character-Pixel preview server."""

from __future__ import annotations

import json
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

from character_pixel.preview.server import create_server


def main() -> int:
    bundle_dir = Path(sys.argv[1] if len(sys.argv) > 1 else "outputs/ci_demo").resolve()
    out_json = Path(sys.argv[2] if len(sys.argv) > 2 else "outputs/ci_evidence/ui_smoke.json")
    out_json.parent.mkdir(parents=True, exist_ok=True)

    httpd = create_server(bundle_dir=bundle_dir, host="127.0.0.1", port=0)
    host, port = httpd.server_address[:2]
    base = f"http://{host}:{port}"
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        with urllib.request.urlopen(f"{base}/", timeout=10) as r:
            assert r.status == 200
        with urllib.request.urlopen(f"{base}/api/health", timeout=10) as r:
            health = json.loads(r.read().decode("utf-8"))
            assert health["status"] == "ok"
        with urllib.request.urlopen(f"{base}/api/manifest", timeout=10) as r:
            man = json.loads(r.read().decode("utf-8"))
            assert len(man["states"]) == 9
            assert man["qc"]["ok"] is True
            assert man["qc"]["checks"]["total_frames"] == 63
            page_url = man["pages"][0]["file_url"]
        with urllib.request.urlopen(f"{base}{page_url}", timeout=10) as r:
            assert r.status == 200 and len(r.read()) > 1000
        req_val = urllib.request.Request(
            f"{base}/api/validate",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_val, timeout=10) as r:
            val = json.loads(r.read().decode("utf-8"))
            assert val["qc"]["ok"] is True

        # Verify /api/build route is wired and enforces input validation (400, not 404/500)
        build_validation_ok = False
        req_build = urllib.request.Request(
            f"{base}/api/build",
            data=json.dumps({"key_color": "NOT_A_HEX"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            urllib.request.urlopen(req_build, timeout=10)
        except urllib.error.HTTPError as e:
            build_validation_ok = e.code == 400
        assert build_validation_ok, "Expected 400 validation error on invalid /api/build payload"

        # Verify /api/export route works (or returns 400 for invalid target)
        export_validation_ok = False
        req_export = urllib.request.Request(
            f"{base}/api/export",
            data=json.dumps({"target": "invalid_target"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            urllib.request.urlopen(req_export, timeout=10)
        except urllib.error.HTTPError as e:
            export_validation_ok = e.code == 400
        assert export_validation_ok, "Expected 400 validation error on invalid /api/export target"

        blocked = False
        try:
            urllib.request.urlopen(f"{base}/api/file?path=../../etc/passwd", timeout=10)
        except urllib.error.HTTPError as e:
            blocked = e.code == 403
        assert blocked, "Expected 403 on path traversal"
        out_json.write_text(
            json.dumps(
                {
                    "ok": True,
                    "states": len(man["states"]),
                    "frames": 63,
                    "build_route_checked": build_validation_ok,
                    "export_route_checked": export_validation_ok,
                    "traversal_403": True,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        print(
            f"UI_SMOKE_PASS states={len(man['states'])} frames=63 "
            f"build_route=True export_route=True traversal_403=True"
        )
        return 0
    finally:
        httpd.shutdown()
        httpd.server_close()
        t.join(timeout=5)


if __name__ == "__main__":
    raise SystemExit(main())
