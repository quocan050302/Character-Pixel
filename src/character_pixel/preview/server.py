"""Pure-stdlib offline preview server and REST API for Character-Pixel.

Binds strictly to 127.0.0.1 by default, enforces Path.resolve() containment on
all file serving, makes zero external network calls, and never runs shell eval.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import mimetypes
import re
import threading
import urllib.parse
import webbrowser
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_REQUEST_BODY_BYTES = 1024 * 1024  # 1 MiB
ALLOWED_SERVE_EXTENSIONS = frozenset(
    {".png", ".jpg", ".jpeg", ".webp", ".gif", ".json", ".txt", ".md"}
)
STATIC_EXTENSIONS = frozenset({".html", ".js", ".css", ".png", ".svg", ".ico"})
SNAKE_ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")
HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


@dataclass(frozen=True)
class BundleEntry:
    bundle_id: str
    label: str
    bundle_dir: Path
    manifest_path: Path
    kind: str  # "manifest" | "legacy_poc"
    rel_path: str
    has_build_report: bool


class PathSecurityError(ValueError):
    """Raised when a requested path escapes allowed roots or uses forbidden syntax."""


def _find_project_root(hint: Path | None = None) -> Path:
    candidates: list[Path] = []
    if hint is not None:
        resolved = hint.resolve()
        candidates.append(resolved if resolved.is_dir() else resolved.parent)
    candidates.append(Path(__file__).resolve().parent)
    candidates.append(Path.cwd().resolve())

    for start in candidates:
        for parent in (start, *start.parents):
            if (parent / "pyproject.toml").is_file() or (parent / "assets").is_dir():
                return parent
    return Path.cwd().resolve()


def _to_rel_posix(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.name


def _is_within(candidate: Path, root: Path) -> bool:
    try:
        candidate.relative_to(root)
        return True
    except ValueError:
        return False


def _validate_raw_rel_path(raw: str) -> str:
    if not raw or "\x00" in raw:
        raise PathSecurityError("Empty or invalid path.")
    decoded = urllib.parse.unquote(raw)
    if "\x00" in decoded:
        raise PathSecurityError("Null byte in path.")
    # Reject Windows drive letters and backslashes used to bypass POSIX checks.
    if "\\" in decoded or re.match(r"^[A-Za-z]:", decoded):
        raise PathSecurityError("Invalid path syntax.")
    normalized = decoded.replace("\\", "/")
    parts = [p for p in normalized.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise PathSecurityError("Path traversal is forbidden.")
    return "/".join(parts)


def _resolve_confined(
    raw_path: str,
    allowed_roots: list[Path],
    *,
    allowed_extensions: frozenset[str] = ALLOWED_SERVE_EXTENSIONS,
) -> Path:
    """Resolve raw_path strictly within one of allowed_roots.

    Raises PathSecurityError for traversal, absolute escapes, symlinks leaving
    allowed roots, or disallowed file extensions.
    """
    decoded = urllib.parse.unquote(raw_path or "")
    if not decoded or "\x00" in decoded:
        raise PathSecurityError("Empty or invalid path.")
    if "\\" in decoded or re.match(r"^[A-Za-z]:", decoded):
        raise PathSecurityError("Absolute or backslash paths are forbidden.")

    # Reject explicit absolute paths (including POSIX leading '/' on Windows)
    # unless they resolve safely inside an allowed root.
    raw_obj = Path(decoded)
    if raw_obj.is_absolute() or decoded.startswith("/"):
        resolved = raw_obj.resolve()
        for root in allowed_roots:
            root_res = root.resolve()
            if _is_within(resolved, root_res) and resolved.is_file():
                if resolved.suffix.lower() not in allowed_extensions:
                    raise PathSecurityError("File type is not allowed.")
                return resolved
        raise PathSecurityError("Path escapes allowed directories.")

    clean_rel = _validate_raw_rel_path(decoded)
    if not clean_rel:
        raise PathSecurityError("Empty relative path.")

    for root in allowed_roots:
        root_res = root.resolve()
        candidate = (root_res / clean_rel).resolve()
        if not _is_within(candidate, root_res):
            raise PathSecurityError("Path escapes allowed directories.")
        if candidate.is_file():
            if candidate.suffix.lower() not in allowed_extensions:
                raise PathSecurityError("File type is not allowed.")
            return candidate

    raise FileNotFoundError(clean_rel)


def _read_json_file(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _discover_bundles(project_root: Path, explicit_bundle: Path | None = None) -> list[BundleEntry]:
    entries: list[BundleEntry] = []
    seen_manifests: set[Path] = set()

    def _add_manifest(manifest_path: Path, kind: str, label_override: str | None = None) -> None:
        m_res = manifest_path.resolve()
        if m_res in seen_manifests or not m_res.is_file():
            return
        seen_manifests.add(m_res)
        bundle_dir = m_res.parent if kind == "manifest" else m_res.parent.parent
        if kind == "legacy_poc" and bundle_dir.name == "atlas":
            bundle_dir = bundle_dir.parent
        # For legacy atlas/<name>_animation.json, parent is atlas/, grandparent is fixture dir.
        if kind == "legacy_poc" and m_res.parent.name == "atlas":
            bundle_dir = m_res.parent.parent
        rel = _to_rel_posix(bundle_dir, project_root)
        bundle_id = rel if rel and rel != "." else bundle_dir.name
        label = label_override or bundle_dir.name
        if kind == "legacy_poc":
            label = f"{label} (legacy golden)"
        entries.append(
            BundleEntry(
                bundle_id=bundle_id,
                label=label,
                bundle_dir=bundle_dir,
                manifest_path=m_res,
                kind=kind,
                rel_path=rel,
                has_build_report=(bundle_dir / "build_report.json").is_file(),
            )
        )

    if explicit_bundle is not None:
        exp = explicit_bundle.resolve()
        if exp.is_file() and exp.name.endswith(".json"):
            kind = "manifest" if exp.name == "manifest.json" else "legacy_poc"
            _add_manifest(exp, kind)
        elif exp.is_dir():
            if (exp / "manifest.json").is_file():
                _add_manifest(exp / "manifest.json", "manifest")
            elif (exp / "atlas").is_dir():
                for candidate in sorted((exp / "atlas").glob("*_animation.json")):
                    _add_manifest(candidate, "legacy_poc")

    outputs_dir = project_root / "outputs"
    if outputs_dir.is_dir():
        for manifest in sorted(outputs_dir.rglob("manifest.json")):
            # Limit scan depth to keep startup fast.
            try:
                depth = len(manifest.relative_to(outputs_dir).parts)
            except ValueError:
                continue
            if depth <= 4:
                _add_manifest(manifest, "manifest")

    fixtures_dir = project_root / "assets" / "fixtures"
    if fixtures_dir.is_dir():
        for manifest in sorted(fixtures_dir.rglob("manifest.json")):
            _add_manifest(manifest, "manifest")
        for anim_json in sorted(fixtures_dir.rglob("*_animation.json")):
            _add_manifest(anim_json, "legacy_poc")

    return entries


def _normalize_pages(
    manifest: dict[str, Any],
    entry: BundleEntry,
    project_root: Path,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Return normalized page descriptors and any missing/resolution warnings."""
    raw_pages = manifest.get("pages")
    pages_out: list[dict[str, Any]] = []
    warnings: list[str] = []

    def _find_page_file(key_or_path: str) -> Path | None:
        candidates = [
            entry.bundle_dir / key_or_path,
            entry.bundle_dir / "atlas" / key_or_path,
            entry.bundle_dir / key_or_path.replace("-", "_"),
            entry.bundle_dir / "atlas" / key_or_path.replace("-", "_"),
        ]
        for cand in candidates:
            if cand.is_file():
                return cand
        # Fallback: single atlas PNG when legacy name uses hyphens vs underscores.
        atlas_dir = entry.bundle_dir / "atlas"
        if atlas_dir.is_dir():
            pngs = sorted(atlas_dir.glob("*.png"))
            if len(pngs) == 1:
                return pngs[0]
        return None

    def _make_page_dict(
        idx: int,
        key: str,
        raw_path: str,
        width: int | None,
        height: int | None,
        expected_sha: str | None,
    ) -> dict[str, Any]:
        resolved = _find_page_file(raw_path)
        file_url = None
        actual_sha = None
        exists = resolved is not None
        if resolved is not None:
            rel_to_bundle = _to_rel_posix(resolved, entry.bundle_dir)
            if _is_within(resolved.resolve(), entry.bundle_dir.resolve()):
                q_bundle = urllib.parse.quote(entry.bundle_id, safe="")
                q_path = urllib.parse.quote(rel_to_bundle, safe="/")
                file_url = f"/api/file?bundle={q_bundle}&path={q_path}"
            else:
                rel_to_root = _to_rel_posix(resolved, project_root)
                q_path = urllib.parse.quote(rel_to_root, safe="/")
                file_url = f"/api/file?path={q_path}"
            actual_sha = _sha256_file(resolved)
        else:
            warnings.append(f"Missing atlas page file for index {idx}: {raw_path}")

        if width is None or height is None:
            poc_size = (manifest.get("poc_meta") or {}).get("atlas_size")
            if isinstance(poc_size, list) and len(poc_size) == 2:
                width, height = int(poc_size[0]), int(poc_size[1])

        return {
            "index": idx,
            "key": key,
            "path": raw_path,
            "file_url": file_url,
            "exists": exists,
            "width": width,
            "height": height,
            "sha256": expected_sha,
            "actual_sha256": actual_sha,
            "sha_match": (
                actual_sha == expected_sha
                if (actual_sha is not None and expected_sha is not None)
                else None
            ),
        }

    if isinstance(raw_pages, list):
        for i, item in enumerate(raw_pages):
            if not isinstance(item, dict):
                continue
            idx = int(item.get("index", i))
            p_path = str(item.get("path", ""))
            pages_out.append(
                _make_page_dict(
                    idx,
                    p_path or f"page_{idx}",
                    p_path,
                    item.get("width"),
                    item.get("height"),
                    item.get("sha256"),
                )
            )
    elif isinstance(raw_pages, dict):
        keys = sorted(raw_pages.keys(), key=lambda k: int(k) if k.isdigit() else k)
        for i, key in enumerate(keys):
            val = raw_pages[key]
            idx = int(key) if key.isdigit() else i
            if isinstance(val, dict):
                p_path = str(val.get("path", key))
                pages_out.append(
                    _make_page_dict(
                        idx,
                        key,
                        p_path,
                        val.get("width"),
                        val.get("height"),
                        val.get("sha256"),
                    )
                )
            elif isinstance(val, str):
                # Legacy POC-03 format: {"gate-warden-atlas.png": "<sha256>"}
                pages_out.append(_make_page_dict(idx, key, key, None, None, val))

    return pages_out, warnings


def _normalize_events(raw_events: Any) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    if isinstance(raw_events, list):
        for ev in raw_events:
            if isinstance(ev, dict) and "frame" in ev and "name" in ev:
                result.append({"name": str(ev["name"]), "frame": int(ev["frame"])})
    elif isinstance(raw_events, dict):
        for k, v in raw_events.items():
            try:
                idx = int(k)
            except (TypeError, ValueError):
                continue
            result.append({"name": str(v), "frame": idx})
    result.sort(key=lambda item: (item["frame"], item["name"]))
    return result


def _normalize_states(manifest: dict[str, Any]) -> dict[str, dict[str, Any]]:
    raw_states = manifest.get("states") or {}
    out: dict[str, dict[str, Any]] = {}
    for name, st in raw_states.items():
        if not isinstance(st, dict):
            continue
        frames = st.get("frames") or []
        out[name] = {
            "name": name,
            "frames": frames,
            "fps": float(st.get("fps", 8)),
            "loop": bool(st.get("loop", False)),
            "hold": bool(st.get("hold", name == "defeat")),
            "events": _normalize_events(st.get("events")),
            "is_alias": bool(st.get("is_alias", False)),
            "alias_of": st.get("alias_of"),
        }
    return out


def _find_canonical_url(manifest: dict[str, Any], entry: BundleEntry, project_root: Path) -> str | None:
    lineage = manifest.get("source_lineage") or {}
    ref_rel = lineage.get("reference_path")
    candidates: list[Path] = []
    if isinstance(ref_rel, str) and ref_rel:
        candidates.append(entry.bundle_dir / ref_rel)
        candidates.append(project_root / ref_rel)

    actor_id = str(manifest.get("id", ""))
    base_ids = [actor_id]
    if actor_id.endswith("_poc03"):
        base_ids.append(actor_id[:-6])
    for bid in base_ids:
        if not bid or not SNAKE_ID_RE.match(bid):
            continue
        candidates.append(project_root / "assets" / "canonical" / f"{bid}.png")
        candidates.append(project_root / "assets" / "references" / f"{bid}.png")

    for cand in candidates:
        if cand.is_file():
            res = cand.resolve()
            if _is_within(res, project_root.resolve()):
                rel = _to_rel_posix(res, project_root)
                return f"/api/file?path={urllib.parse.quote(rel, safe='/')}"
    return None


def _find_contact_sheets(entry: BundleEntry) -> list[dict[str, str]]:
    sheets: list[dict[str, str]] = []
    for sub in (entry.bundle_dir, entry.bundle_dir / "previews", entry.bundle_dir / "contact_sheets"):
        if not sub.is_dir():
            continue
        for png in sorted(sub.glob("*.png")):
            low = png.name.lower()
            if "contact" in low or "comparison" in low or "sheet" in low:
                rel = _to_rel_posix(png, entry.bundle_dir)
                q_bundle = urllib.parse.quote(entry.bundle_id, safe="")
                q_path = urllib.parse.quote(rel, safe="/")
                sheets.append({"name": png.name, "url": f"/api/file?bundle={q_bundle}&path={q_path}"})
    return sheets


def _run_real_qc(
    entry: BundleEntry,
    manifest: dict[str, Any],
    pages: list[dict[str, Any]],
    states: dict[str, dict[str, Any]],
    page_warnings: list[str],
) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = list(page_warnings)
    checks: dict[str, Any] = {
        "page_count": len(pages),
        "state_count": len(states),
        "total_frames": sum(len(s["frames"]) for s in states.values()),
        "overlap_count": 0,
        "oob_count": 0,
        "sha_mismatches": 0,
        "semi_alpha_pixels": None,
        "edge_touch_frames": 0,
    }

    page_map = {p["index"]: p for p in pages}
    for p in pages:
        if not p["exists"]:
            errors.append(f"Atlas page missing: {p['path']}")
        if p["sha_match"] is False:
            checks["sha_mismatches"] += 1
            errors.append(f"SHA-256 mismatch for page {p['index']} ({p['path']})")
        if p.get("width") and p.get("height"):
            if p["width"] > 1024 or p["height"] > 1024:
                warnings.append(f"Page {p['index']} exceeds 1024x1024 ({p['width']}x{p['height']})")

    # Check frame rect bounds & pairwise overlaps per page.
    rects_by_page: dict[int, list[tuple[int, int, int, int, str, int]]] = {}
    for s_name, st in states.items():
        frames = st["frames"]
        for ev in st["events"]:
            if ev["frame"] < 0 or ev["frame"] >= len(frames):
                errors.append(f"Event '{ev['name']}' in '{s_name}' out of range: frame {ev['frame']}")
        for idx, tup in enumerate(frames):
            if not isinstance(tup, list) or len(tup) != 5:
                errors.append(f"Invalid frame tuple in '{s_name}'[{idx}]")
                continue
            x, y, w, h, p_idx = (int(v) for v in tup)
            page = page_map.get(p_idx)
            if page is None:
                errors.append(f"Frame '{s_name}'[{idx}] references unknown page {p_idx}")
                continue
            pw, ph = page.get("width"), page.get("height")
            if x < 0 or y < 0 or w <= 0 or h <= 0 or (pw and x + w > pw) or (ph and y + h > ph):
                checks["oob_count"] += 1
                errors.append(f"Frame '{s_name}'[{idx}] out of bounds: [{x},{y},{w},{h}] on page {p_idx}")
            rects_by_page.setdefault(p_idx, []).append((x, y, w, h, s_name, idx))

    for p_idx, rects in rects_by_page.items():
        for i in range(len(rects)):
            ax, ay, aw, ah, a_state, a_i = rects[i]
            for j in range(i + 1, len(rects)):
                bx, by, bw, bh, b_state, b_i = rects[j]
                if ax < bx + bw and ax + aw > bx and ay < by + bh and ay + ah > by:
                    checks["overlap_count"] += 1
                    errors.append(
                        f"Overlap on page {p_idx}: {a_state}[{a_i}] and {b_state}[{b_i}]"
                    )

    # Read actual semi-alpha / edge_touch telemetry if recorded by POC or build report.
    poc_qc = (manifest.get("poc_meta") or {}).get("frame_qc")
    if isinstance(poc_qc, dict):
        semi_total = 0
        edge_touch = 0
        for s_frames in poc_qc.values():
            if not isinstance(s_frames, list):
                continue
            for item in s_frames:
                if not isinstance(item, dict):
                    continue
                semi_total += int(item.get("semi_transparent_pixels", 0))
                if item.get("edge_touch"):
                    edge_touch += 1
        checks["semi_alpha_pixels"] = semi_total
        checks["edge_touch_frames"] = edge_touch
        if semi_total > 0:
            warnings.append(f"{semi_total} semi-transparent pixels detected in frame QC")
        if edge_touch > 0:
            warnings.append(f"{edge_touch} frames touch cell edges")

    missing_states = (manifest.get("poc_meta") or {}).get("missing_production_states")
    if isinstance(missing_states, list) and missing_states:
        warnings.append(f"Missing production states ({len(missing_states)}): {', '.join(missing_states)}")

    # Optional deeper validation using core pipeline if installed and bundle uses manifest.json.
    pipeline_report: dict[str, Any] | None = None
    if entry.kind == "manifest":
        try:
            from character_pixel.pipeline import validate as validate_mod

            if hasattr(validate_mod, "validate_bundle"):
                res = validate_mod.validate_bundle(entry.bundle_dir)
                if hasattr(res, "to_dict"):
                    res_dict = res.to_dict()
                elif isinstance(res, dict):
                    res_dict = res
                else:
                    res_dict = None
                if isinstance(res_dict, dict):
                    pipeline_report = res_dict
                    for err in res_dict.get("errors") or []:
                        if str(err) not in errors:
                            errors.append(str(err))
                    for warn in res_dict.get("warnings") or []:
                        if str(warn) not in warnings:
                            warnings.append(str(warn))
                    if isinstance(res_dict.get("metrics"), dict):
                        checks.update(res_dict["metrics"])
        except Exception as exc:  # pragma: no cover - defensive integration hook
            warnings.append(f"Pipeline validator unavailable: {type(exc).__name__}")

    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "checks": checks,
        "source": "pipeline+structural" if pipeline_report is not None else "structural",
    }


class PreviewState:
    def __init__(self, project_root: Path, explicit_bundle: Path | None = None) -> None:
        self.project_root = project_root.resolve()
        self.explicit_bundle = explicit_bundle.resolve() if explicit_bundle else None
        self._lock = threading.Lock()

    def list_bundles(self) -> list[BundleEntry]:
        with self._lock:
            return _discover_bundles(self.project_root, self.explicit_bundle)

    def get_bundle(self, bundle_id: str | None = None) -> BundleEntry | None:
        bundles = self.list_bundles()
        if not bundles:
            return None
        if not bundle_id:
            return bundles[0]
        for b in bundles:
            if b.bundle_id == bundle_id or b.rel_path == bundle_id:
                return b
        return None

    def allowed_roots(self, bundle: BundleEntry | None = None) -> list[Path]:
        roots = [self.project_root]
        if bundle is not None and bundle.bundle_dir.resolve() not in roots:
            roots.insert(0, bundle.bundle_dir.resolve())
        if self.explicit_bundle is not None:
            exp_dir = self.explicit_bundle if self.explicit_bundle.is_dir() else self.explicit_bundle.parent
            if exp_dir not in roots:
                roots.insert(0, exp_dir)
        return roots


def _make_handler(state: PreviewState) -> type[BaseHTTPRequestHandler]:
    class PreviewHandler(BaseHTTPRequestHandler):
        server_version = "CharacterPixelPreview/0.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            # Keep server output quiet in automated tests / embedded runs.
            return

        def _send_bytes(
            self,
            status: int,
            data: bytes,
            content_type: str,
            *,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            raw = (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
            self._send_bytes(status, raw, "application/json; charset=utf-8")

        def _read_json_body(self) -> dict[str, Any]:
            length_str = self.headers.get("Content-Length", "0")
            try:
                length = int(length_str)
            except ValueError as exc:
                raise ValueError("Invalid Content-Length header.") from exc
            if length < 0 or length > MAX_REQUEST_BODY_BYTES:
                raise ValueError("Request body exceeds size limit.")
            if length == 0:
                return {}
            raw = self.rfile.read(length)
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("JSON body must be an object.")
            return data

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlsplit(self.path)
            route = parsed.path
            params = urllib.parse.parse_qs(parsed.query)

            if route in ("/", "/index.html"):
                self._serve_static("index.html")
                return

            if route.startswith("/static/"):
                rel = route[len("/static/") :]
                self._serve_static(rel)
                return

            if route == "/api/health":
                bundles = state.list_bundles()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "status": "ok",
                        "bundles": [
                            {
                                "id": b.bundle_id,
                                "label": b.label,
                                "rel_path": b.rel_path,
                                "kind": b.kind,
                                "has_build_report": b.has_build_report,
                            }
                            for b in bundles
                        ],
                        "active_bundle": bundles[0].bundle_id if bundles else None,
                    },
                )
                return

            if route == "/api/manifest":
                bundle_id = (params.get("bundle") or [None])[0]
                entry = state.get_bundle(bundle_id)
                if entry is None:
                    self._send_json(
                        HTTPStatus.NOT_FOUND,
                        {"error": "No sprite bundle found.", "bundles": []},
                    )
                    return
                try:
                    manifest = _read_json_file(entry.manifest_path)
                except Exception as exc:
                    self._send_json(
                        HTTPStatus.INTERNAL_SERVER_ERROR,
                        {"error": f"Failed to read manifest: {exc}"},
                    )
                    return

                build_report = None
                br_path = entry.bundle_dir / "build_report.json"
                if br_path.is_file():
                    try:
                        build_report = _read_json_file(br_path)
                    except Exception:
                        build_report = None

                pages, page_warnings = _normalize_pages(manifest, entry, state.project_root)
                states = _normalize_states(manifest)
                qc = _run_real_qc(entry, manifest, pages, states, page_warnings)
                canonical_url = _find_canonical_url(manifest, entry, state.project_root)
                contact_sheets = _find_contact_sheets(entry)

                self._send_json(
                    HTTPStatus.OK,
                    {
                        "bundle": {
                            "id": entry.bundle_id,
                            "label": entry.label,
                            "rel_path": entry.rel_path,
                            "kind": entry.kind,
                        },
                        "manifest": manifest,
                        "pages": pages,
                        "states": states,
                        "build_report": build_report,
                        "canonical_url": canonical_url,
                        "contact_sheets": contact_sheets,
                        "qc": qc,
                    },
                )
                return

            if route == "/api/file":
                raw_rel = (params.get("path") or [""])[0]
                bundle_id = (params.get("bundle") or [None])[0]
                entry = state.get_bundle(bundle_id)
                roots = state.allowed_roots(entry)
                try:
                    target = _resolve_confined(raw_rel, roots)
                except PathSecurityError as exc:
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc)})
                    return
                except FileNotFoundError:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "File not found."})
                    return

                ctype, _ = mimetypes.guess_type(str(target))
                if not ctype:
                    ctype = "application/octet-stream"
                try:
                    data = target.read_bytes()
                except OSError as exc:
                    self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
                    return
                self._send_bytes(HTTPStatus.OK, data, ctype)
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Route not found."})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlsplit(self.path)
            route = parsed.path

            try:
                body = self._read_json_body()
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if route == "/api/validate":
                bundle_id = body.get("bundle")
                entry = state.get_bundle(bundle_id if isinstance(bundle_id, str) else None)
                if entry is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Bundle not found."})
                    return
                manifest = _read_json_file(entry.manifest_path)
                pages, page_warnings = _normalize_pages(manifest, entry, state.project_root)
                states = _normalize_states(manifest)
                qc = _run_real_qc(entry, manifest, pages, states, page_warnings)
                self._send_json(HTTPStatus.OK, {"bundle": entry.bundle_id, "qc": qc})
                return

            if route == "/api/build":
                self._handle_build(body)
                return

            if route == "/api/export":
                self._handle_export(body)
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Route not found."})

        def _serve_static(self, rel_path: str) -> None:
            try:
                target = _resolve_confined(
                    rel_path,
                    [STATIC_DIR],
                    allowed_extensions=STATIC_EXTENSIONS,
                )
            except PathSecurityError as exc:
                self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc)})
                return
            except FileNotFoundError:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Static asset not found."})
                return
            ctype, _ = mimetypes.guess_type(str(target))
            if target.suffix == ".js":
                ctype = "application/javascript; charset=utf-8"
            elif target.suffix == ".css":
                ctype = "text/css; charset=utf-8"
            elif target.suffix == ".html":
                ctype = "text/html; charset=utf-8"
            self._send_bytes(HTTPStatus.OK, target.read_bytes(), ctype or "application/octet-stream")

        def _handle_build(self, body: dict[str, Any]) -> None:
            key_color = str(body.get("key_color", "#00FF00"))
            if not HEX_COLOR_RE.match(key_color):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "key_color must be #RRGGBB hex."})
                return

            try:
                cell_w = int(body.get("cell_w", 192))
                cell_h = int(body.get("cell_h", 192))
                pivot_x = int(body.get("pivot_x", cell_w // 2))
                pivot_y = int(body.get("pivot_y", max(0, cell_h - 8)))
                scale = float(body.get("scale", 1.0))
            except (TypeError, ValueError):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid numeric build override."})
                return

            if not (16 <= cell_w <= 512 and 16 <= cell_h <= 512):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Cell size must be within 16..512."})
                return
            if not (0 <= pivot_x <= cell_w and 0 <= pivot_y <= cell_h):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Pivot must be within cell bounds."})
                return
            if not (0.25 <= scale <= 4.0):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Scale must be within 0.25..4.0."})
                return

            char_id = str(body.get("character_id", "gate_warden"))
            if not SNAKE_ID_RE.match(char_id):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "character_id must be ASCII snake_case."})
                return

            overrides = {
                "character_id": char_id,
                "cell": [cell_w, cell_h],
                "pivot": [pivot_x, pivot_y],
                "key_color": key_color,
                "scale": scale,
            }

            try:
                from character_pixel import pipeline  # type: ignore[attr-defined]
            except ImportError as exc:
                self._send_json(
                    HTTPStatus.NOT_IMPLEMENTED,
                    {
                        "ok": False,
                        "error": f"character_pixel.pipeline is not available yet: {exc}",
                        "overrides": overrides,
                    },
                )
                return

            build_fn = getattr(pipeline, "build_character", None) or getattr(pipeline, "run_build", None)
            if not callable(build_fn):
                self._send_json(
                    HTTPStatus.NOT_IMPLEMENTED,
                    {
                        "ok": False,
                        "error": "No callable build_character/run_build entry point exposed by pipeline.",
                        "overrides": overrides,
                    },
                )
                return

            config_path = state.project_root / "configs" / f"{char_id}.json"
            if not config_path.is_file():
                config_path = state.project_root / "examples" / char_id / "build_config.json"
            if not config_path.is_file():
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": f"No build config found for '{char_id}'."},
                )
                return

            out_dir = state.project_root / "outputs" / char_id
            try:
                sig = inspect.signature(build_fn)
                kwargs: dict[str, Any] = {}
                if "config_path" in sig.parameters:
                    kwargs["config_path"] = config_path
                if "out_dir" in sig.parameters:
                    kwargs["out_dir"] = out_dir
                if "overrides" in sig.parameters:
                    kwargs["overrides"] = overrides
                result = build_fn(**kwargs) if kwargs else build_fn(config_path, out_dir)
            except Exception as exc:
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"ok": False, "error": f"Build failed: {exc}", "overrides": overrides},
                )
                return

            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "overrides": overrides,
                    "out_dir": _to_rel_posix(out_dir, state.project_root),
                    "result": result if isinstance(result, (dict, list, str, int, float, bool)) else str(result),
                },
            )

        def _handle_export(self, body: dict[str, Any]) -> None:
            target = str(body.get("target", "generic")).strip().lower()
            if target not in ("generic", "roblox"):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "target must be 'generic' or 'roblox'."},
                )
                return

            bundle_id = body.get("bundle")
            entry = state.get_bundle(bundle_id if isinstance(bundle_id, str) else None)
            if entry is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Bundle not found."})
                return

            allow_aliases = bool(body.get("allow_aliases", False))
            safe_name = re.sub(r"[^a-z0-9_]+", "_", entry.bundle_dir.name.lower()).strip("_") or "bundle"
            out_dir = state.project_root / "outputs" / "exports" / target / safe_name

            try:
                from character_pixel.exporters import export_bundle  # type: ignore[attr-defined]
            except ImportError as exc:
                self._send_json(
                    HTTPStatus.NOT_IMPLEMENTED,
                    {
                        "ok": False,
                        "error": f"character_pixel.exporters.export_bundle is not available yet: {exc}",
                    },
                )
                return

            try:
                sig = inspect.signature(export_bundle)
                if "allow_aliases" in sig.parameters:
                    result = export_bundle(
                        bundle_dir=entry.bundle_dir,
                        target=target,
                        out_dir=out_dir,
                        allow_aliases=allow_aliases,
                    )
                else:
                    result = export_bundle(
                        bundle_dir=entry.bundle_dir,
                        target=target,
                        out_dir=out_dir,
                    )
            except Exception as exc:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": f"Export failed: {exc}", "target": target},
                )
                return

            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "target": target,
                    "bundle": entry.bundle_id,
                    "out_dir": _to_rel_posix(out_dir, state.project_root),
                    "result": result,
                },
            )

    return PreviewHandler


def create_server(
    bundle_dir: Path | None = None,
    host: str = "127.0.0.1",
    port: int = 8765,
) -> ThreadingHTTPServer:
    """Create a configured ThreadingHTTPServer without starting its loop.

    Pass port=0 to bind an ephemeral localhost port for automated tests.
    """
    project_root = _find_project_root(bundle_dir)
    state = PreviewState(project_root=project_root, explicit_bundle=bundle_dir)
    handler_cls = _make_handler(state)
    httpd = ThreadingHTTPServer((host, port), handler_cls)
    httpd.daemon_threads = True
    return httpd


def serve_preview(
    bundle_dir: Path | None = None,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = False,
) -> None:
    """Start the local authoring preview server and block until interrupted."""
    httpd = create_server(bundle_dir=bundle_dir, host=host, port=port)
    bound_host, bound_port = httpd.server_address[:2]
    url = f"http://{bound_host}:{bound_port}/"
    print(f"Character-Pixel preview server running at {url} (Ctrl+C to stop)")
    if open_browser:
        threading.Timer(0.25, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
