"""Integration tests for the pure-stdlib localhost preview UI server and REST API."""

from __future__ import annotations

import io
import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from character_pixel.preview.server import create_server


def _http_request(
    url: str,
    *,
    method: str = "GET",
    json_body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    data = None
    headers: dict[str, str] = {}
    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers.items()), exc.read()


def test_ui_server_endpoints_and_traversal_security(isolated_ui_sandbox: Path) -> None:
    """Preview server serves UI/static/API endpoints accurately and blocks path traversal with 403."""
    bundle_dir = isolated_ui_sandbox / "outputs" / "demo"
    httpd = create_server(bundle_dir=bundle_dir, host="127.0.0.1", port=0)
    host, port = httpd.server_address[:2]
    base_url = f"http://{host}:{port}"

    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        # 1. GET / -> HTML index page
        status, headers, body = _http_request(f"{base_url}/")
        assert status == 200
        assert "text/html" in headers.get("Content-Type", "")
        assert b"Character-Pixel" in body

        # 2. GET /static/* -> JS and CSS assets
        status_js, headers_js, body_js = _http_request(f"{base_url}/static/app.js")
        assert status_js == 200
        assert "javascript" in headers_js.get("Content-Type", "")
        assert len(body_js) > 100

        status_css, headers_css, body_css = _http_request(f"{base_url}/static/style.css")
        assert status_css == 200
        assert "text/css" in headers_css.get("Content-Type", "")
        assert len(body_css) > 100

        # 3. GET /api/health
        status, _, body = _http_request(f"{base_url}/api/health")
        assert status == 200
        health = json.loads(body.decode("utf-8"))
        assert health["status"] == "ok"
        assert health["active_bundle"] is not None
        assert len(health["bundles"]) >= 1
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
        assert status == 200
        assert "image/png" in headers.get("Content-Type", "")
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
            assert exp_resp["target"] == target
            exported_path = isolated_ui_sandbox / exp_resp["out_dir"]
            assert (exported_path / "SHA256SUMS.txt").is_file()

        # 8. Path traversal & forbidden path attempts MUST return 403
        for attack_url in (
            f"{base_url}/api/file?path=../../etc/passwd",
            f"{base_url}/api/file?bundle={q_bundle}&path=%2e%2e%2f%2e%2e%2fpyproject.toml",
            f"{base_url}/api/file?path=..%5c..%5cWindows%5cwin.ini",
            f"{base_url}/static/%2e%2e/server.py",
        ):
            status, _, _ = _http_request(attack_url)
            assert status == 403, f"Expected 403 for {attack_url}, got {status}"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
