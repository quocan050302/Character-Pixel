"""Pure-stdlib offline preview & Character Factory UI server and REST API.

Binds strictly to 127.0.0.1 by default, enforces Path.resolve() containment on
all file serving, validates Host/Origin on POST writes, validates uploaded image
magic bytes/content-type/size via Pillow, persists project/job state atomically
under --projects-root (default projects/), makes zero external network calls,
and never runs shell eval.
"""

from __future__ import annotations

import base64
import hashlib
import inspect
import io
import json
import mimetypes
import os
import re
import shutil
import threading
import urllib.parse
import webbrowser
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from PIL import Image

STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_REQUEST_BODY_BYTES = 15 * 1024 * 1024  # 15 MiB (allows base64-encoded 10 MiB uploads)
MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MiB decoded binary limit
ALLOWED_SERVE_EXTENSIONS = frozenset(
    {".png", ".jpg", ".jpeg", ".webp", ".gif", ".json", ".txt", ".md"}
)
STATIC_EXTENSIONS = frozenset({".html", ".js", ".css", ".png", ".svg", ".ico"})
SNAKE_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
SAFE_JOB_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$")
HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
REV_RE = re.compile(r"^rev_\d{3,}$")
WINDOWS_RESERVED_NAMES = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
ALLOWED_TIERS = ("standard", "elite", "boss")
ALLOWED_FACINGS = ("right", "left")
CP04_ROLE_PRESETS: dict[str, dict[str, Any]] = {
    "tank_shield": {
        "role_id": "tank_shield",
        "label": "Tank / Shield",
        "anchor_mode": "ground",
        "vfx_notes": "Keep shield silhouette and brace impacts crisp; heavy metallic glints separated from body.",
        "choreography_cues": "Heavy grounded stance, deliberate shield raise, compact recoil, planted defeat fall.",
        "key_color_advisory": "Avoid green/cyan shield gems when using #00FF00 chroma key.",
    },
    "melee": {
        "role_id": "melee",
        "label": "Melee Fighter",
        "anchor_mode": "ground",
        "vfx_notes": "Weapon slash arcs belong on vfx_only layer when separable; keep torso readable.",
        "choreography_cues": "Balanced anticipation, crisp lunge/strike silhouette, clear recovery follow-through.",
        "key_color_advisory": "Check blade aura hue against chroma key before dispatch.",
    },
    "ranged_archer": {
        "role_id": "ranged_archer",
        "label": "Ranged Archer",
        "anchor_mode": "ground",
        "vfx_notes": "Bowstring energy, arrows, and lantern/muzzle glows separated cleanly from bow limbs.",
        "choreography_cues": "Draw -> hold -> loose silhouette clarity; preserve bow and quiver proportions.",
        "key_color_advisory": "Warn if green/cyan lantern or fletching colors conflict with #00FF00 key.",
    },
    "mage": {
        "role_id": "mage",
        "label": "Mage / Caster",
        "anchor_mode": "ground",
        "vfx_notes": "Spell circles, orbs, and cast beams strongly prefer separate vfx_only layer.",
        "choreography_cues": "Staff/focus elevation cues, flowing cloak secondary motion, clear cast release.",
        "key_color_advisory": "Use #FF00FF magenta key if robes or spell effects contain green/cyan.",
    },
    "floating_support": {
        "role_id": "floating_support",
        "label": "Floating Support",
        "anchor_mode": "hover_body",
        "vfx_notes": "Hover bob tracked from body center rather than ground feet; healing rings on vfx_only.",
        "choreography_cues": "Smooth vertical bob, halo/wing oscillation, gentle tilt on cast/hit.",
        "key_color_advisory": "Watch for green healing auras conflicting with #00FF00 key.",
    },
    "boss": {
        "role_id": "boss",
        "label": "Boss",
        "anchor_mode": "ground",
        "vfx_notes": "Telegraph flares, shockwaves, and phase-shift auras separated for runtime readability.",
        "choreography_cues": "Commanding oversized silhouette, extended anticipation frames, dramatic defeat hold.",
        "key_color_advisory": "Verify emissive rune/energy colors do not collide with chroma key.",
    },
}
ALLOWED_ROLES = (
    *CP04_ROLE_PRESETS.keys(),
    "fighter",
    "tank",
    "caster",
    "assassin",
    "support",
    "ranged",
    "custom",
)
MAX_BUNDLE_ZIP_BYTES = 50 * 1024 * 1024  # 50 MiB limit for portable zip imports
MAX_BUNDLE_ENTRY_BYTES = 20 * 1024 * 1024  # 20 MiB per entry
MAX_BUNDLE_TOTAL_UNCOMPRESSED_BYTES = 100 * 1024 * 1024  # 100 MiB total decompressed limit
MAX_BUNDLE_ENTRIES = 2000
BUNDLE_SCHEMA_VERSION = "1.0.0"
WORKER_PROTOCOL_VERSION = "1.0.0"
ALLOWED_UPLOAD_MIMES = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/webp": "webp",
}

DEFAULT_LEGACY_STATES: dict[str, dict[str, Any]] = {
    "idle": {"row": 0, "frames": 6, "fps": 8, "loop": True, "hold": False, "grid": "2x3"},
    "run": {"row": 1, "frames": 6, "fps": 10, "loop": True, "hold": False, "grid": "2x3"},
    "attack": {"row": 2, "frames": 6, "fps": 12, "loop": False, "hold": False, "grid": "2x3"},
    "cast": {"row": 3, "frames": 8, "fps": 12, "loop": False, "hold": False, "grid": "2x4"},
    "ultimate": {"row": 4, "frames": 10, "fps": 12, "loop": False, "hold": False, "grid": "2x5"},
    "hit": {"row": 5, "frames": 3, "fps": 12, "loop": False, "hold": False, "grid": "1x3"},
    "defeat": {"row": 6, "frames": 6, "fps": 10, "loop": False, "hold": True, "grid": "2x3"},
    "victory": {"row": 7, "frames": 6, "fps": 8, "loop": True, "hold": False, "grid": "2x3"},
    "awaken": {"row": 8, "frames": 12, "fps": 8, "loop": False, "hold": False, "grid": "3x4"},
}

TIER_DEFAULT_CELL: dict[str, int] = {
    "standard": 160,
    "elite": 192,
    "boss": 256,
}

DEFAULT_IDENTITY_CHECKLIST: dict[str, bool] = {
    "silhouette_locked": False,
    "weapon_grip_match": False,
    "armor_motifs_match": False,
    "palette_match": False,
    "facing_correct": False,
    "proportions_consistent": False,
}

JOB_STATUSES = (
    "PENDING",
    "WAITING_FOR_AGENT",
    "RUNNING",
    "GENERATED",
    "TECHNICAL_PASS",
    "REVIEW_PENDING",
    "NEEDS_REPAIR",
    "BLOCKED",
    "CANCELLED",
    "PAUSED",
    "STALE",
    "APPROVED",
)

PROJECT_ROUTE_RE = re.compile(r"^/api/projects/([^/]+)(?:/(.*))?$")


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


class UploadValidationError(ValueError):
    """Raised when an uploaded image fails content-type, magic-byte, size, or PIL checks."""


class ProductionValidationError(ValueError):
    """Raised when strict mode='production' export validation fails closed (HTTP 422)."""

    def __init__(self, message: str, *, payload: dict[str, Any]) -> None:
        super().__init__(message)
        self.payload = payload


def _parse_export_mode(raw: Any) -> str:
    mode = str(raw if raw is not None else "preview").strip().lower() or "preview"
    if mode not in ("preview", "production"):
        raise ValueError("Invalid export mode; expected 'preview' or 'production'.")
    return mode


FORBIDDEN_ERROR_CODES = frozenset(
    {
        "UNMANAGED_OUTPUT_DIR",
        "PROTECTED_DESCENDANT_DIR",
        "UNSAFE_OUTPUT_DIR",
        "SYMLINK_REJECTED",
        "RESERVED_NAME",
        "INVALID_PATH",
    }
)
FORBIDDEN_CODE_TOKENS = (
    "TRAVERSAL",
    "PATH_ESCAPE",
    "SYMLINK",
    "ADS",
    "RESERVED",
    "SECURITY",
    "INVALID_PATH",
    "UNSAFE_OUTPUT",
    "UNMANAGED_OUTPUT",
    "PROTECTED_DESCENDANT",
)


PRODUCTION_BLOCKER_HTTP422_CODES = frozenset(
    {
        "SKILL_PLAYBACK_EMPTY",
        "SKILL_BINDING_MISSING",
        "SKILL_COVERAGE_INCOMPLETE",
        "BODY_FRAME_COVERAGE_INCOMPLETE",
        "VFX_FRAME_COVERAGE_INCOMPLETE",
        "INVALID_PLAYBACK_TIMING",
        "PHASE_SKILL_CLIP_MISSING",
        "PHASE_FALLBACK_TO_PHASE1",
        "PHASE_OWNERSHIP_VIOLATION",
        "TIMING_CONTRACT_CONFLICT",
        "INVALID_EVENT_TIMESTAMP",
        "VFX_ANCHOR_UNRESOLVED",
        "INVALID_TRANSFORM_CONTRACT",
        "RUNTIME_REF_UNRESOLVED",
        "RAW_JPEG_IN_RUNTIME",
        "CORRUPT_RUNTIME_IMAGE",
        "OPAQUE_KEY_FLOOD",
        "PHASE_CLIPS_INCOMPLETE",
        "PORTFOLIO_INCOMPLETE",
        "AUTHORING_REF_IN_RUNTIME",
        "STALE_NORMALIZATION_QA",
        "VFX_NOT_NORMALIZED",
        "VFX_QA_FAILED",
        "VFX_CLIPPED",
        "RUNTIME_CONTRACT_MISSING",
        "RUNTIME_SCHEMA_UNSUPPORTED",
        "PLAYBACK_CONTRACT_UNSUPPORTED",
        "BODY_TRANSFORM_MISSING",
        "BODY_TRANSFORM_CONFLICT",
        "PHASE_VARIANT_CONTRACT_CONFLICT",
        "ANCHOR_CONTRACT_CONFLICT",
    }
)


def _factory_error_http_status(code: str) -> HTTPStatus:
    """Map factory error codes consistently across all UI POST routes (CP-05.2/05.2.1)."""
    upper = str(code or "").strip().upper()
    if upper == "OVERWRITE_REFUSED":
        return HTTPStatus.CONFLICT
    if upper in FORBIDDEN_ERROR_CODES or any(tok in upper for tok in FORBIDDEN_CODE_TOKENS):
        return HTTPStatus.FORBIDDEN
    if upper in PRODUCTION_BLOCKER_HTTP422_CODES:
        return HTTPStatus.UNPROCESSABLE_ENTITY
    return HTTPStatus.BAD_REQUEST


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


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


def _validate_safe_id(value: str, label: str = "character_id") -> str:
    cleaned = str(value or "").strip()
    if not SNAKE_ID_RE.match(cleaned):
        raise ValueError(f"{label} must be ASCII snake_case (^[a-z][a-z0-9_]{{0,63}}$).")
    if cleaned.lower() in WINDOWS_RESERVED_NAMES:
        raise ValueError(f"{label} cannot be a reserved Windows device name.")
    return cleaned


def _validate_raw_rel_path(raw: str) -> str:
    if not raw or "\x00" in raw:
        raise PathSecurityError("Empty or invalid path.")
    decoded = urllib.parse.unquote(raw)
    if "\x00" in decoded:
        raise PathSecurityError("Null byte in path.")
    if "\\" in decoded or re.match(r"^[A-Za-z]:", decoded):
        raise PathSecurityError("Invalid path syntax.")
    normalized = decoded.replace("\\", "/")
    parts = [p for p in normalized.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise PathSecurityError("Path traversal is forbidden.")
    for part in parts:
        stem = part.split(".")[0].lower()
        if stem in WINDOWS_RESERVED_NAMES:
            raise PathSecurityError("Reserved path segment is forbidden.")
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


def _extract_host_only(host_header: str) -> str:
    h = (host_header or "").strip().lower()
    if not h:
        return ""
    if h.startswith("["):
        end = h.find("]")
        return h[1:end] if end != -1 else h
    if ":" in h:
        return h.rsplit(":", 1)[0]
    return h


def _is_loopback_host(host_header: str) -> bool:
    host = _extract_host_only(host_header)
    return host in LOOPBACK_HOSTS


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.parent / f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with tmp_path.open("wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    raw = (json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    _atomic_write_bytes(path, raw)


def _read_json_file(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _sniff_image_format(data: bytes) -> str | None:
    if len(data) >= 8 and data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if len(data) >= 3 and data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def _decode_and_validate_image_upload(
    data_b64: str,
    declared_mime: str | None = None,
    filename: str | None = None,
) -> tuple[bytes, str, int, int]:
    """Validate base64 image upload (content-type, magic bytes, size, Pillow decode).

    Returns ``(raw_bytes, ext, width, height)``.
    """
    if not isinstance(data_b64, str) or not data_b64.strip():
        raise UploadValidationError("Image data is required.")

    raw_b64 = data_b64.strip()
    data_url_mime: str | None = None
    if raw_b64.startswith("data:"):
        header, _, b64_part = raw_b64.partition(",")
        if not b64_part or ";base64" not in header.lower():
            raise UploadValidationError("Data URL must be base64-encoded.")
        data_url_mime = header[5:].split(";", 1)[0].strip().lower()
        raw_b64 = b64_part

    effective_mime = (declared_mime or data_url_mime or "").strip().lower()
    if effective_mime and effective_mime not in ALLOWED_UPLOAD_MIMES:
        raise UploadValidationError(
            f"Unsupported image content-type '{effective_mime}'. Allowed: PNG, JPEG, WebP."
        )

    # Guard against huge base64 strings before decoding
    if len(raw_b64) > (MAX_UPLOAD_BYTES * 4 // 3) + 1024:
        raise UploadValidationError(f"Uploaded image exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MiB limit.")

    try:
        raw_bytes = base64.b64decode(raw_b64, validate=True)
    except Exception as exc:
        raise UploadValidationError(f"Invalid base64 image payload: {exc}") from exc

    if not raw_bytes:
        raise UploadValidationError("Uploaded image is empty.")
    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        raise UploadValidationError(f"Uploaded image exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MiB limit.")

    sniffed = _sniff_image_format(raw_bytes)
    if sniffed is None:
        raise UploadValidationError("Invalid image magic bytes. Only PNG, JPEG, and WebP are allowed.")

    if effective_mime and ALLOWED_UPLOAD_MIMES[effective_mime] != sniffed:
        raise UploadValidationError(
            f"Declared content-type '{effective_mime}' does not match detected image format '{sniffed}'."
        )

    if filename:
        ext = Path(filename).suffix.lower().lstrip(".")
        norm_ext = "jpg" if ext == "jpeg" else ext
        if norm_ext and norm_ext not in ("png", "jpg", "webp"):
            raise UploadValidationError("Filename extension must be .png, .jpg, .jpeg, or .webp.")

    try:
        with Image.open(io.BytesIO(raw_bytes)) as im:
            im.verify()
        with Image.open(io.BytesIO(raw_bytes)) as im2:
            width, height = im2.size
            pil_fmt = (im2.format or "").lower()
    except Exception as exc:
        raise UploadValidationError(f"Corrupt or unreadable image file: {exc}") from exc

    if width <= 0 or height <= 0 or width > 8192 or height > 8192:
        raise UploadValidationError(f"Image dimensions out of allowed range (1..8192): {width}x{height}.")
    if pil_fmt not in ("png", "jpeg", "webp"):
        raise UploadValidationError(f"Unsupported decoded image format: {pil_fmt}.")

    return raw_bytes, sniffed, int(width), int(height)


def _grid_for_frames(count: int) -> str:
    known = {3: "1x3", 4: "2x2", 6: "2x3", 8: "2x4", 9: "3x3", 10: "2x5", 12: "3x4"}
    if count in known:
        return known[count]
    cols = min(4, max(1, count))
    rows = (count + cols - 1) // cols
    return f"{rows}x{cols}"


def _load_profiles(project_root: Path) -> list[dict[str, Any]]:
    profiles_dir = project_root / "configs" / "profiles"
    items: list[dict[str, Any]] = []
    if profiles_dir.is_dir():
        for p in sorted(profiles_dir.glob("*.json")):
            try:
                data = _read_json_file(p)
                if isinstance(data, dict) and data.get("profile_id"):
                    items.append(data)
            except Exception:
                continue
    if not any(p.get("profile_id") == "apl_legacy_9state" for p in items):
        items.append(
            {
                "profile_id": "apl_legacy_9state",
                "profile_version": "1.0.0",
                "description": "Legacy 9-state 63-frame contract profile.",
                "runtime_contract_status": "COMPATIBLE_LEGACY_9STATE",
                "row_order": list(DEFAULT_LEGACY_STATES.keys()),
                "states": DEFAULT_LEGACY_STATES,
                "total_frames": 63,
            }
        )
    return items


def _states_for_profile(profile_data: dict[str, Any] | None, selected: list[str] | None = None) -> dict[str, dict[str, Any]]:
    raw_states = (profile_data or {}).get("states")
    base: dict[str, dict[str, Any]] = {}
    if isinstance(raw_states, dict) and raw_states:
        for idx, (s_name, cfg) in enumerate(raw_states.items()):
            if not isinstance(cfg, dict):
                continue
            frames = int(cfg.get("frames", cfg.get("frame_count", 6)))
            base[s_name] = {
                "row": int(cfg.get("row", idx)),
                "frames": frames,
                "fps": float(cfg.get("fps", 8)),
                "loop": bool(cfg.get("loop", False)),
                "hold": bool(cfg.get("hold", s_name == "defeat")),
                "grid": str(cfg.get("grid") or _grid_for_frames(frames)),
                "events": cfg.get("events") if isinstance(cfg.get("events"), list) else [],
                "vfx_layer": bool(cfg.get("vfx_layer", s_name in ("cast", "ultimate", "awaken"))),
            }
    else:
        for s_name, cfg in DEFAULT_LEGACY_STATES.items():
            base[s_name] = dict(cfg)

    if selected is not None:
        filtered: dict[str, dict[str, Any]] = {}
        for s in selected:
            if s in base:
                filtered[s] = base[s]
        if filtered:
            return filtered
    return base


def _next_rev(parent_dir: Path) -> str:
    if not parent_dir.is_dir():
        return "rev_001"
    nums: list[int] = []
    for child in parent_dir.iterdir():
        if child.is_dir() and REV_RE.match(child.name):
            try:
                nums.append(int(child.name.split("_", 1)[1]))
            except (IndexError, ValueError):
                continue
    return f"rev_{(max(nums) + 1) if nums else 1:03d}"


def _list_revs(parent_dir: Path) -> list[str]:
    if not parent_dir.is_dir():
        return []
    revs = [c.name for c in parent_dir.iterdir() if c.is_dir() and REV_RE.match(c.name)]
    return sorted(revs)


def _discover_bundles(
    project_root: Path,
    explicit_bundle: Path | None = None,
    projects_root: Path | None = None,
) -> list[BundleEntry]:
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
            try:
                depth = len(manifest.relative_to(outputs_dir).parts)
            except ValueError:
                continue
            if depth <= 4:
                _add_manifest(manifest, "manifest")

    if projects_root is not None and projects_root.is_dir():
        for manifest in sorted(projects_root.rglob("manifest.json")):
            try:
                parts = manifest.relative_to(projects_root).parts
            except ValueError:
                continue
            if len(parts) <= 4 and "builds" in parts:
                _add_manifest(manifest, "manifest", label_override=f"{parts[0]} / {parts[-2]}")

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


def _get_worker_capabilities() -> dict[str, Any]:
    """Return honest capability flags, delegating to factory.worker when available."""
    try:
        from character_pixel.factory import worker as worker_mod  # type: ignore[attr-defined]

        for fn_name in ("get_capabilities", "worker_doctor", "doctor"):
            fn = getattr(worker_mod, fn_name, None)
            if callable(fn):
                res = fn()
                caps = res.get("capabilities", res) if isinstance(res, dict) else None
                if isinstance(caps, dict) and "OFFLINE_BUILD_AVAILABLE" in caps:
                    ai_connected = bool(
                        caps.get("AI_EXECUTOR_CONNECTED", False)
                        or (isinstance(res, dict) and res.get("AI_EXECUTOR_CONNECTED", False))
                    )
                    proto_valid = bool(
                        caps.get("WORKER_PROTOCOL_VALIDATED", True)
                        or (isinstance(res, dict) and res.get("WORKER_PROTOCOL_VALIDATED", True))
                    )
                    exec_status = str(
                        caps.get("executor_status")
                        or (res.get("executor_status") if isinstance(res, dict) else None)
                        or ("AI_EXECUTOR_CONNECTED" if ai_connected else "WAITING_FOR_EXECUTOR")
                    )
                    return {
                        "protocol_version": str(res.get("protocol_version", WORKER_PROTOCOL_VERSION)) if isinstance(res, dict) else WORKER_PROTOCOL_VERSION,
                        "WORKER_PROTOCOL_VALIDATED": proto_valid,
                        "OFFLINE_BUILD_AVAILABLE": bool(caps.get("OFFLINE_BUILD_AVAILABLE", True)),
                        "AGENT_AUTOMATED_AVAILABLE": bool(caps.get("AGENT_AUTOMATED_AVAILABLE", True)),
                        "DIRECT_AI_EXECUTION_AVAILABLE": bool(caps.get("DIRECT_AI_EXECUTION_AVAILABLE", False)),
                        "AI_EXECUTOR_CONNECTED": ai_connected,
                        "executor_status": exec_status,
                        "source": "factory.worker",
                    }
    except Exception:
        pass
    return {
        "protocol_version": WORKER_PROTOCOL_VERSION,
        "WORKER_PROTOCOL_VALIDATED": True,
        "OFFLINE_BUILD_AVAILABLE": True,
        "AGENT_AUTOMATED_AVAILABLE": True,
        "DIRECT_AI_EXECUTION_AVAILABLE": False,
        "AI_EXECUTOR_CONNECTED": False,
        "executor_status": "WAITING_FOR_EXECUTOR",
        "source": "ui_fallback",
    }


def _get_role_presets() -> dict[str, dict[str, Any]]:
    """Return CP-04 role presets, delegating to factory.roles when available."""
    try:
        from character_pixel.factory import roles as roles_mod  # type: ignore[attr-defined]

        list_fn = getattr(roles_mod, "list_role_presets", None)
        if callable(list_fn):
            listed = list_fn()
            if isinstance(listed, list) and listed:
                out: dict[str, dict[str, Any]] = {}
                for item in listed:
                    if isinstance(item, dict) and item.get("role_id"):
                        out[str(item["role_id"])] = dict(item)
                    elif hasattr(item, "role_id"):
                        d = {fk: fv for fk, fv in vars(item).items() if not fk.startswith("_")}
                        out[str(d["role_id"])] = d
                if out:
                    return out
        presets = getattr(roles_mod, "ROLE_PRESETS", None)
        if isinstance(presets, dict) and presets:
            out = {}
            for k, v in presets.items():
                if isinstance(v, dict):
                    out[str(k)] = dict(v)
                elif hasattr(v, "__dict__"):
                    out[str(k)] = {fk: fv for fk, fv in vars(v).items() if not fk.startswith("_")}
            if out:
                return out
    except Exception:
        pass
    return {k: dict(v) for k, v in CP04_ROLE_PRESETS.items()}


def _validate_zip_entry_name(name: str) -> str:
    """Fail-closed validation for portable bundle zip entries."""
    if not name or "\x00" in name:
        raise PathSecurityError("Empty or null-byte entry in bundle.")
    if "\\" in name or re.match(r"^[A-Za-z]:", name) or name.startswith("/"):
        raise PathSecurityError(f"Forbidden absolute or backslash path in bundle: {name}")
    # Reject NTFS Alternate Data Streams (any colon in entry name)
    if ":" in name:
        raise PathSecurityError(f"NTFS alternate data stream syntax forbidden in bundle: {name}")
    parts = [p for p in name.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise PathSecurityError(f"Path traversal forbidden in bundle: {name}")
    for part in parts:
        stem = part.split(".")[0].lower()
        if stem in WINDOWS_RESERVED_NAMES:
            raise PathSecurityError(f"Windows reserved name forbidden in bundle: {name}")
    return "/".join(parts)


def _is_zip_symlink(info: zipfile.ZipInfo) -> bool:
    mode = (info.external_attr >> 16) & 0o170000
    return mode == 0o120000


def _normalize_states(manifest: dict[str, Any]) -> dict[str, dict[str, Any]]:
    raw_states = manifest.get("states") or {}
    out: dict[str, dict[str, Any]] = {}
    for name, st in raw_states.items():
        if not isinstance(st, dict):
            continue
        frames = st.get("frames") or []
        raw_layers = st.get("layers") if isinstance(st.get("layers"), dict) else None
        out[name] = {
            "name": name,
            "frames": frames,
            "fps": float(st.get("fps", 8)),
            "loop": bool(st.get("loop", False)),
            "hold": bool(st.get("hold", name == "defeat")),
            "events": _normalize_events(st.get("events")),
            "is_alias": bool(st.get("is_alias", False)),
            "alias_of": st.get("alias_of"),
            "layers": raw_layers,
            "vfx_separation_status": st.get("vfx_separation_status")
            or ("SEPARATED" if raw_layers and raw_layers.get("body_only") and raw_layers.get("vfx_only") else "SINGLE_COMPOSITE"),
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


def _file_url_for_path(path: Path | None, root: Path) -> str | None:
    if path is None or not path.is_file():
        return None
    if not _is_within(path.resolve(), root.resolve()):
        return None
    rel = _to_rel_posix(path, root)
    return f"/api/file?path={urllib.parse.quote(rel, safe='/')}"


def _render_dispatch_prompt(
    project: dict[str, Any],
    identity: dict[str, Any],
    state_name: str,
    state_spec: dict[str, Any],
    job: dict[str, Any],
) -> str:
    grid = state_spec.get("grid") or _grid_for_frames(int(state_spec.get("frames", 6)))
    frames = int(state_spec.get("frames", 6))
    key_color = project.get("key_color", "#00FF00")
    facing = project.get("facing", "right")
    tier = project.get("tier", "standard")
    role = project.get("role", "fighter")
    note = job.get("repair_note")
    target_frame = job.get("target_frame")
    repair_line = ""
    if note or target_frame is not None:
        repair_line = f"\nREPAIR TARGET: frame={target_frame if target_frame is not None else 'all'} note={note or 'fix consistency'}"
    return (
        f"[ANTIGRAVITY JOB {job['job_id']} | ATTEMPT {job['attempt']}]\n"
        f"Character: {project['character_id']} (tier={tier}, role={role}, facing={facing})\n"
        f"State: {state_name} ({frames} frames, grid={grid}, fps={state_spec.get('fps', 8)}, "
        f"loop={state_spec.get('loop', False)}, hold={state_spec.get('hold', False)})\n"
        f"Canonical Hash: {identity.get('canonical_sha256') or 'PROVISIONAL_REFERENCE_ONLY'}\n"
        f"Input Reference: {job.get('input_rel_path', '')} (sha256={str(job.get('input_sha256', ''))[:16]})\n"
        f"Output Target: {job.get('expected_output_rel_path', '')}\n"
        f"Constraints: crisp 16-bit pixel art, solid uniform chroma-key background {key_color}, "
        f"evenly spaced {grid} grid cells, no borders/gridlines/text/numbers, "
        f"consistent character scale and foot baseline across frames, preserve locked silhouette/armor/weapon/palette."
        f"{repair_line}"
    )


class PreviewState:
    def __init__(
        self,
        project_root: Path,
        explicit_bundle: Path | None = None,
        projects_root: Path | None = None,
    ) -> None:
        self.project_root = project_root.resolve()
        self.explicit_bundle = explicit_bundle.resolve() if explicit_bundle else None
        self.projects_root = (
            projects_root.resolve() if projects_root is not None else (self.project_root / "projects").resolve()
        )
        self._lock = threading.Lock()

    def list_bundles(self) -> list[BundleEntry]:
        with self._lock:
            return _discover_bundles(self.project_root, self.explicit_bundle, self.projects_root)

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
        if self.projects_root not in roots:
            roots.insert(0, self.projects_root)
        if bundle is not None and bundle.bundle_dir.resolve() not in roots:
            roots.insert(0, bundle.bundle_dir.resolve())
        if self.explicit_bundle is not None:
            exp_dir = self.explicit_bundle if self.explicit_bundle.is_dir() else self.explicit_bundle.parent
            if exp_dir not in roots:
                roots.insert(0, exp_dir)
        return roots

    def _project_dir(self, character_id: str) -> Path:
        cid = _validate_safe_id(character_id, "character_id")
        p_dir = (self.projects_root / cid).resolve()
        if not _is_within(p_dir, self.projects_root):
            raise PathSecurityError("Project ID escapes projects root.")
        return p_dir

    def _check_case_collision(self, character_id: str) -> None:
        if not self.projects_root.is_dir():
            return
        low = character_id.lower()
        for child in self.projects_root.iterdir():
            if child.is_dir() and child.name.lower() == low and child.name != character_id:
                raise ValueError(f"Case collision with existing project '{child.name}'.")

    def _file_url(self, path: Path | None) -> str | None:
        if path is None or not path.is_file():
            return None
        res = path.resolve()
        if _is_within(res, self.project_root):
            rel = _to_rel_posix(res, self.project_root)
            return f"/api/file?path={urllib.parse.quote(rel, safe='/')}"
        if _is_within(res, self.projects_root):
            rel = _to_rel_posix(res, self.projects_root)
            return f"/api/file?scope=projects&path={urllib.parse.quote(rel, safe='/')}"
        return None

    def _rel_display(self, path: Path) -> str:
        res = path.resolve()
        if _is_within(res, self.project_root):
            return _to_rel_posix(res, self.project_root)
        if _is_within(res, self.projects_root):
            return f"projects/{_to_rel_posix(res, self.projects_root)}"
        return path.name

    def _find_job_file(self, p_dir: Path, job_id: str) -> Path | None:
        if not SAFE_JOB_ID_RE.match(job_id) or ".." in job_id:
            raise ValueError("Invalid job_id format.")
        direct = (p_dir / "jobs" / f"{job_id}.json").resolve()
        if _is_within(direct, p_dir.resolve()) and direct.is_file():
            return direct
        raw_dir = p_dir / "raw"
        if raw_dir.is_dir():
            for rf in raw_dir.rglob(f"{job_id}.request.json"):
                res = rf.resolve()
                if _is_within(res, raw_dir.resolve()) and res.is_file():
                    return res
        return None

    def _update_job_record(self, p_dir: Path, job: dict[str, Any]) -> None:
        jid = str(job.get("job_id") or "")
        target = self._find_job_file(p_dir, jid) if jid else None
        if target is None:
            target = p_dir / "jobs" / f"{jid}.json"
        clean = {k: v for k, v in job.items() if not k.startswith("_")}
        _atomic_write_json(target, clean)

    def _load_jobs(self, p_dir: Path) -> list[dict[str, Any]]:
        jobs: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        jobs_dir = p_dir / "jobs"
        if jobs_dir.is_dir():
            for jf in sorted(jobs_dir.glob("*.json")):
                try:
                    data = _read_json_file(jf)
                    if isinstance(data, dict):
                        jid = str(data.get("job_id") or jf.stem)
                        if jid not in seen_ids:
                            seen_ids.add(jid)
                            jobs.append(data)
                except Exception:
                    continue
        # Interop with factory-core raw/<state>/<rev>/*.request.json layout
        raw_dir = p_dir / "raw"
        if raw_dir.is_dir():
            for rf in sorted(raw_dir.rglob("*.request.json")):
                try:
                    data = _read_json_file(rf)
                    if isinstance(data, dict):
                        jid = str(data.get("job_id") or rf.stem)
                        if jid not in seen_ids:
                            seen_ids.add(jid)
                            jobs.append(data)
                except Exception:
                    continue
        jobs.sort(key=lambda j: (str(j.get("created_at", "")), str(j.get("job_id", ""))))
        return jobs

    def _derive_project_summary(self, p_dir: Path) -> dict[str, Any] | None:
        pj_path = p_dir / "project.json"
        if not pj_path.is_file():
            return None
        try:
            proj = _read_json_file(pj_path)
        except Exception:
            return None

        cid = str(proj.get("character_id") or p_dir.name)
        id_path = p_dir / "identity.json"
        identity = _read_json_file(id_path) if id_path.is_file() else {}
        plan_path = p_dir / "animation_plan.json"
        plan = _read_json_file(plan_path) if plan_path.is_file() else {}
        states = plan.get("states") if isinstance(plan.get("states"), dict) else {}
        jobs = self._load_jobs(p_dir)

        latest_job_by_state: dict[str, dict[str, Any]] = {}
        for j in jobs:
            s_name = str(j.get("state", ""))
            if s_name:
                latest_job_by_state[s_name] = j

        state_rows: list[dict[str, Any]] = []
        completed = 0
        missing: list[str] = []
        active_job: dict[str, Any] | None = None

        for s_name, spec in states.items():
            raw_state_dir = p_dir / "raw" / s_name
            revs = _list_revs(raw_state_dir)
            latest_rev = revs[-1] if revs else None
            raw_file: Path | None = None
            if latest_rev:
                for ext in ("png", "jpg", "webp"):
                    cand = raw_state_dir / latest_rev / f"{s_name}.{ext}"
                    if cand.is_file():
                        raw_file = cand
                        break
            job = latest_job_by_state.get(s_name)
            st_status = "PENDING"
            if job:
                st_status = str(job.get("status", "PENDING"))
            elif raw_file is not None:
                st_status = "GENERATED"
            if proj.get("batch_status") == "PAUSED" and st_status in ("PENDING", "WAITING_FOR_AGENT"):
                st_status = "PAUSED"
            elif proj.get("batch_status") == "CANCELLED" and st_status not in ("APPROVED", "GENERATED", "TECHNICAL_PASS"):
                st_status = "CANCELLED"

            if st_status in ("GENERATED", "TECHNICAL_PASS", "APPROVED"):
                completed += 1
            else:
                missing.append(s_name)

            if active_job is None and job and st_status in ("WAITING_FOR_AGENT", "RUNNING", "NEEDS_REPAIR", "BLOCKED"):
                active_job = {
                    "job_id": job.get("job_id"),
                    "state": s_name,
                    "status": st_status,
                    "attempt": int(job.get("attempt", 1)),
                }

            state_rows.append(
                {
                    "state": s_name,
                    "frame_target": int(spec.get("frames", 6)),
                    "raw_present": raw_file is not None,
                    "generated_count": int(job.get("sliced_frame_count", 0)) if job else 0,
                    "fps": float(spec.get("fps", 8)),
                    "loop": bool(spec.get("loop", False)),
                    "hold": bool(spec.get("hold", False)),
                    "grid": str(spec.get("grid") or _grid_for_frames(int(spec.get("frames", 6)))),
                    "attempt": int(job.get("attempt", 0)) if job else 0,
                    "status": st_status,
                    "error": job.get("error") if job else None,
                    "latest_rev": latest_rev,
                    "raw_url": self._file_url(raw_file),
                    "job_id": job.get("job_id") if job else None,
                    "vfx_layer": bool(spec.get("vfx_layer", False)),
                    "stale": st_status == "STALE",
                }
            )

        # Canonical thumbnail
        can_revs = _list_revs(p_dir / "canonical")
        latest_can_rev = identity.get("canonical_rev") or (can_revs[-1] if can_revs else None)
        can_file: Path | None = None
        if latest_can_rev:
            for ext in ("png", "jpg", "webp"):
                cand = p_dir / "canonical" / latest_can_rev / f"canonical.{ext}"
                if cand.is_file():
                    can_file = cand
                    break

        ref_file: Path | None = None
        for cand_name in (
            "reference.png",
            "reference.jpg",
            "reference.webp",
            "original.png",
            "original.jpg",
            "original.webp",
        ):
            cand = p_dir / "inputs" / cand_name
            if cand.is_file():
                ref_file = cand
                break
        cropped_file: Path | None = None
        for crop_name in ("reference_cropped.png", "crop_preview.png"):
            cand = p_dir / "inputs" / crop_name
            if cand.is_file():
                cropped_file = cand
                break

        approval_status = str(identity.get("approval_status", "PROVISIONAL"))
        builds = _list_revs(p_dir / "builds")

        # Overall honest status (no fake ETA/percent)
        if proj.get("batch_status") in ("PAUSED", "CANCELLED"):
            overall_status = str(proj["batch_status"])
        elif any(r["status"] == "BLOCKED" for r in state_rows):
            overall_status = "BLOCKED"
        elif any(r["status"] == "NEEDS_REPAIR" for r in state_rows):
            overall_status = "NEEDS_REPAIR"
        elif any(r["status"] == "STALE" for r in state_rows):
            overall_status = "NEEDS_REPAIR"
        elif any(r["status"] == "WAITING_FOR_AGENT" for r in state_rows):
            overall_status = "WAITING_FOR_AGENT"
        elif state_rows and completed == len(state_rows):
            overall_status = "APPROVED" if approval_status == "APPROVED" else "REVIEW_PENDING"
        elif approval_status == "PROVISIONAL":
            overall_status = "PROVISIONAL"
        else:
            overall_status = "PENDING"

        return {
            "character_id": cid,
            "display_name": proj.get("display_name") or cid,
            "tier": proj.get("tier", "standard"),
            "role": proj.get("role", "fighter"),
            "facing": proj.get("facing", "right"),
            "profile": proj.get("profile", "apl_legacy_9state"),
            "key_color": proj.get("key_color", "#00FF00"),
            "display_scale": proj.get("display_scale", 1.0),
            "version": proj.get("version", "0.1.0"),
            "status": overall_status,
            "batch_status": proj.get("batch_status", "ACTIVE"),
            "approval_status": approval_status,
            "canonical_rev": latest_can_rev,
            "canonical_url": self._file_url(can_file),
            "reference_url": self._file_url(ref_file),
            "cropped_url": self._file_url(cropped_file),
            "completed_states": completed,
            "total_states": len(state_rows),
            "missing_states": missing,
            "active_job": active_job,
            "build_count": len(builds),
            "latest_build": builds[-1] if builds else None,
            "updated_at": proj.get("updated_at"),
            "_state_rows": state_rows,
        }

    def list_projects(
        self,
        *,
        query: str = "",
        tier: str = "",
        status: str = "",
        profile: str = "",
    ) -> list[dict[str, Any]]:
        with self._lock:
            if not self.projects_root.is_dir():
                return []
            q_low = query.strip().lower()
            t_low = tier.strip().lower()
            s_low = status.strip().lower()
            p_low = profile.strip().lower()
            results: list[dict[str, Any]] = []
            for child in sorted(self.projects_root.iterdir()):
                if not child.is_dir():
                    continue
                summary = self._derive_project_summary(child)
                if summary is None:
                    continue
                summary.pop("_state_rows", None)
                if q_low and q_low not in summary["character_id"].lower() and q_low not in str(summary["display_name"]).lower():
                    continue
                if t_low and str(summary["tier"]).lower() != t_low:
                    continue
                if s_low and str(summary["status"]).lower() != s_low:
                    continue
                if p_low and str(summary["profile"]).lower() != p_low:
                    continue
                results.append(summary)
            return results

    def get_project_detail(self, character_id: str) -> dict[str, Any]:
        with self._lock:
            p_dir = self._project_dir(character_id)
            if not (p_dir / "project.json").is_file():
                raise FileNotFoundError(f"Project '{character_id}' not found.")
            summary = self._derive_project_summary(p_dir)
            if summary is None:
                raise FileNotFoundError(f"Project '{character_id}' metadata unreadable.")
            state_rows = summary.pop("_state_rows", [])
            proj = _read_json_file(p_dir / "project.json")
            identity = _read_json_file(p_dir / "identity.json") if (p_dir / "identity.json").is_file() else {}
            plan = _read_json_file(p_dir / "animation_plan.json") if (p_dir / "animation_plan.json").is_file() else {}
            review_path = p_dir / "reviews" / "canonical_review.json"
            canonical_review = _read_json_file(review_path) if review_path.is_file() else {}
            jobs = self._load_jobs(p_dir)

            can_revs: list[dict[str, Any]] = []
            for rev in _list_revs(p_dir / "canonical"):
                meta_p = p_dir / "canonical" / rev / "meta.json"
                if not meta_p.is_file():
                    meta_p = p_dir / "canonical" / rev / "metadata.json"
                meta = _read_json_file(meta_p) if meta_p.is_file() else {}
                img_p: Path | None = None
                for ext in ("png", "jpg", "webp"):
                    c = p_dir / "canonical" / rev / f"canonical.{ext}"
                    if c.is_file():
                        img_p = c
                        break
                can_revs.append(
                    {
                        "rev": rev,
                        "url": self._file_url(img_p),
                        "sha256": meta.get("sha256"),
                        "approval_status": meta.get("approval_status", "PROVISIONAL"),
                        "created_at": meta.get("created_at"),
                    }
                )

            builds: list[dict[str, Any]] = []
            for rev in _list_revs(p_dir / "builds"):
                b_meta_p = p_dir / "builds" / rev / "build_meta.json"
                b_meta = _read_json_file(b_meta_p) if b_meta_p.is_file() else {}
                builds.append({"rev": rev, **b_meta})

            return {
                "summary": summary,
                "project": proj,
                "identity": identity,
                "canonical_review": canonical_review,
                "canonical_revisions": can_revs,
                "animation_plan": plan,
                "states": state_rows,
                "jobs": jobs,
                "builds": builds,
            }

    def create_project(self, body: dict[str, Any]) -> dict[str, Any]:
        cid = _validate_safe_id(str(body.get("character_id", "")), "character_id")
        tier = str(body.get("tier", "standard")).strip().lower()
        if tier not in ALLOWED_TIERS:
            raise ValueError(f"tier must be one of {ALLOWED_TIERS}.")
        role = str(body.get("role", "fighter")).strip().lower()
        if role not in ALLOWED_ROLES:
            raise ValueError(f"role must be one of {ALLOWED_ROLES}.")
        facing = str(body.get("facing", "right")).strip().lower()
        if facing not in ALLOWED_FACINGS:
            raise ValueError(f"facing must be one of {ALLOWED_FACINGS}.")
        key_color = str(body.get("key_color", "#00FF00")).strip().upper()
        if not HEX_COLOR_RE.match(key_color):
            raise ValueError("key_color must be #RRGGBB hex.")

        try:
            display_scale = float(body.get("display_scale", 1.0))
        except (TypeError, ValueError) as exc:
            raise ValueError("display_scale must be numeric.") from exc
        if not (0.25 <= display_scale <= 4.0):
            raise ValueError("display_scale must be within 0.25..4.0.")

        profile_id = str(body.get("profile", "apl_legacy_9state")).strip()
        profiles = _load_profiles(self.project_root)
        profile_data = next((p for p in profiles if p.get("profile_id") == profile_id), None)
        if profile_data is None and profile_id != "custom":
            raise ValueError(f"Unknown profile '{profile_id}'.")

        raw_selected = body.get("states")
        selected_states: list[str] | None = None
        if isinstance(raw_selected, list) and raw_selected:
            selected_states = [str(s).strip() for s in raw_selected if SNAKE_ID_RE.match(str(s).strip())]

        ref_b64 = body.get("reference_image")
        ref_mime = body.get("reference_mime")
        ref_filename = body.get("reference_filename")
        raw_bytes, ext, img_w, img_h = _decode_and_validate_image_upload(
            str(ref_b64 or ""),
            declared_mime=str(ref_mime) if ref_mime else None,
            filename=str(ref_filename) if ref_filename else None,
        )

        # Optional crop box validated against real image dimensions
        crop_box: dict[str, int] | None = None
        raw_crop = body.get("crop")
        if isinstance(raw_crop, dict) and any(raw_crop.get(k) not in (None, "") for k in ("x", "y", "w", "h")):
            try:
                cx = int(raw_crop.get("x", 0))
                cy = int(raw_crop.get("y", 0))
                cw = int(raw_crop.get("w", img_w - cx))
                ch = int(raw_crop.get("h", img_h - cy))
            except (TypeError, ValueError) as exc:
                raise ValueError("crop coordinates must be integers.") from exc
            if cx < 0 or cy < 0 or cw <= 0 or ch <= 0 or cx + cw > img_w or cy + ch > img_h:
                raise ValueError(f"crop box [{cx},{cy},{cw},{ch}] exceeds image bounds {img_w}x{img_h}.")
            crop_box = {"x": cx, "y": cy, "w": cw, "h": ch}

        with self._lock:
            self._check_case_collision(cid)
            p_dir = self._project_dir(cid)
            if (p_dir / "project.json").exists():
                raise FileExistsError(f"Project '{cid}' already exists.")

            now = _utc_now_iso()
            cell_size = int(body.get("cell_size") or TIER_DEFAULT_CELL.get(tier, 160))
            if not (16 <= cell_size <= 512):
                raise ValueError("cell_size must be within 16..512.")

            ref_path = p_dir / "inputs" / f"reference.{ext}"
            _atomic_write_bytes(ref_path, raw_bytes)
            ref_sha = _sha256_bytes(raw_bytes)

            cropped_rel: str | None = None
            cropped_sha: str | None = None
            if crop_box is not None:
                with Image.open(io.BytesIO(raw_bytes)) as im:
                    cropped_im = im.crop(
                        (crop_box["x"], crop_box["y"], crop_box["x"] + crop_box["w"], crop_box["y"] + crop_box["h"])
                    )
                    buf = io.BytesIO()
                    cropped_im.save(buf, format="PNG")
                    c_bytes = buf.getvalue()
                c_path = p_dir / "inputs" / "reference_cropped.png"
                _atomic_write_bytes(c_path, c_bytes)
                cropped_rel = f"inputs/reference_cropped.png"
                cropped_sha = _sha256_bytes(c_bytes)

            plan_states = _states_for_profile(profile_data, selected_states)
            project_doc: dict[str, Any] = {
                "schema_version": "1.0.0",
                "character_id": cid,
                "display_name": str(body.get("display_name") or cid).strip()[:80],
                "tier": tier,
                "role": role,
                "facing": facing,
                "profile": profile_id,
                "key_color": key_color,
                "cell_size": cell_size,
                "display_scale": display_scale,
                "version": "0.1.0",
                "batch_status": "ACTIVE",
                "reference": {
                    "path": f"inputs/reference.{ext}",
                    "sha256": ref_sha,
                    "width": img_w,
                    "height": img_h,
                    "format": ext,
                    "cropped_path": cropped_rel,
                    "cropped_sha256": cropped_sha,
                    "crop_box": crop_box,
                },
                "created_at": now,
                "updated_at": now,
            }
            identity_doc: dict[str, Any] = {
                "schema_version": "1.0.0",
                "character_id": cid,
                "canonical_rev": None,
                "canonical_sha256": None,
                "approval_status": "PROVISIONAL",
                "approved_at": None,
                "approved_by": None,
                "tier": tier,
                "role": role,
                "facing": facing,
                "anchor": {
                    "foot_x": cell_size // 2,
                    "foot_y": max(0, cell_size - 8),
                    "body_x": int(cell_size * 0.25),
                    "body_y": int(cell_size * 0.12),
                    "body_w": int(cell_size * 0.5),
                    "body_h": int(cell_size * 0.8),
                },
                "checklist": dict(DEFAULT_IDENTITY_CHECKLIST),
                "notes": "",
                "updated_at": now,
            }
            plan_doc: dict[str, Any] = {
                "schema_version": "1.0.0",
                "character_id": cid,
                "profile": profile_id,
                "states": plan_states,
                "total_frames": sum(int(s["frames"]) for s in plan_states.values()),
                "updated_at": now,
            }

            (p_dir / "canonical").mkdir(parents=True, exist_ok=True)
            (p_dir / "raw").mkdir(parents=True, exist_ok=True)
            (p_dir / "jobs").mkdir(parents=True, exist_ok=True)
            (p_dir / "reviews").mkdir(parents=True, exist_ok=True)
            (p_dir / "builds").mkdir(parents=True, exist_ok=True)

            _atomic_write_json(p_dir / "project.json", project_doc)
            _atomic_write_json(p_dir / "identity.json", identity_doc)
            _atomic_write_json(p_dir / "animation_plan.json", plan_doc)
            _atomic_write_json(
                p_dir / "reviews" / "canonical_review.json",
                {
                    "approval_status": "PROVISIONAL",
                    "checklist": dict(DEFAULT_IDENTITY_CHECKLIST),
                    "anchor": identity_doc["anchor"],
                    "reviewer": None,
                    "notes": "",
                    "history": [],
                    "updated_at": now,
                },
            )

        return self.get_project_detail(cid)

    def upload_canonical(self, character_id: str, body: dict[str, Any]) -> dict[str, Any]:
        raw_bytes, ext, img_w, img_h = _decode_and_validate_image_upload(
            str(body.get("image") or ""),
            declared_mime=str(body.get("mime")) if body.get("mime") else None,
            filename=str(body.get("filename")) if body.get("filename") else None,
        )
        with self._lock:
            p_dir = self._project_dir(character_id)
            if not (p_dir / "project.json").is_file():
                raise FileNotFoundError(f"Project '{character_id}' not found.")
            rev = _next_rev(p_dir / "canonical")
            rev_dir = p_dir / "canonical" / rev
            img_path = rev_dir / f"canonical.{ext}"
            _atomic_write_bytes(img_path, raw_bytes)
            sha = _sha256_bytes(raw_bytes)
            now = _utc_now_iso()

            _atomic_write_json(
                rev_dir / "meta.json",
                {
                    "rev": rev,
                    "path": f"canonical/{rev}/canonical.{ext}",
                    "sha256": sha,
                    "width": img_w,
                    "height": img_h,
                    "format": ext,
                    "approval_status": "PROVISIONAL",
                    "created_at": now,
                },
            )

            id_path = p_dir / "identity.json"
            identity = _read_json_file(id_path) if id_path.is_file() else {"character_id": character_id}
            had_prior = identity.get("canonical_rev") is not None
            identity["canonical_rev"] = rev
            identity["canonical_sha256"] = sha
            # Uploading a new canonical candidate NEVER auto-approves!
            identity["approval_status"] = "PROVISIONAL"
            identity["approved_at"] = None
            identity["approved_by"] = None
            identity["updated_at"] = now
            _atomic_write_json(id_path, identity)

            # Changing canonical revision marks downstream existing jobs STALE honestly (in-place, no shadow files).
            if had_prior:
                for job in self._load_jobs(p_dir):
                    try:
                        if job.get("canonical_rev") != rev and job.get("status") not in ("CANCELLED",):
                            job["status"] = "STALE"
                            job["error"] = f"Canonical changed to {rev}; re-author or re-verify required."
                            job["updated_at"] = now
                            self._update_job_record(p_dir, job)
                    except Exception:
                        continue

            proj = _read_json_file(p_dir / "project.json")
            proj["updated_at"] = now
            _atomic_write_json(p_dir / "project.json", proj)

        return self.get_project_detail(character_id)

    def review_canonical(self, character_id: str, body: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            p_dir = self._project_dir(character_id)
            if not (p_dir / "project.json").is_file():
                raise FileNotFoundError(f"Project '{character_id}' not found.")
            proj = _read_json_file(p_dir / "project.json")
            id_path = p_dir / "identity.json"
            identity = _read_json_file(id_path) if id_path.is_file() else {}
            review_path = p_dir / "reviews" / "canonical_review.json"
            review = _read_json_file(review_path) if review_path.is_file() else {"history": []}
            now = _utc_now_iso()

            cell = int(proj.get("cell_size", 192))
            anchor = dict(identity.get("anchor") or {})
            if isinstance(body.get("anchor"), dict):
                raw_a = body["anchor"]
                for k in ("foot_x", "foot_y", "body_x", "body_y", "body_w", "body_h"):
                    if k in raw_a and raw_a[k] is not None:
                        val = int(raw_a[k])
                        if val < 0 or val > max(cell * 2, 1024):
                            raise ValueError(f"Anchor field '{k}' out of bounds.")
                        anchor[k] = val
                identity["anchor"] = anchor
                review["anchor"] = anchor

            checklist = dict(DEFAULT_IDENTITY_CHECKLIST)
            checklist.update(identity.get("checklist") or {})
            if isinstance(body.get("checklist"), dict):
                for k in DEFAULT_IDENTITY_CHECKLIST:
                    if k in body["checklist"]:
                        checklist[k] = bool(body["checklist"][k])
                identity["checklist"] = checklist
                review["checklist"] = checklist

            notes = str(body.get("notes", review.get("notes", "")))[:1000]
            reviewer = str(body.get("reviewer") or "local_owner").strip()[:80]
            review["notes"] = notes
            review["reviewer"] = reviewer
            identity["notes"] = notes

            decision = str(body.get("decision", "")).strip().upper()
            if body.get("approve") is True or decision == "APPROVED":
                if not identity.get("canonical_rev"):
                    raise ValueError("Cannot approve canonical identity before uploading a canonical candidate.")
                identity["approval_status"] = "APPROVED"
                identity["approved_at"] = now
                identity["approved_by"] = reviewer
                review["approval_status"] = "APPROVED"
                # Sync meta.json and/or metadata.json (interop with factory-core #58)
                can_rev_dir = p_dir / "canonical" / str(identity["canonical_rev"])
                for meta_name in ("meta.json", "metadata.json"):
                    meta_p = can_rev_dir / meta_name
                    if meta_p.is_file():
                        meta = _read_json_file(meta_p)
                        meta["approval_status"] = "APPROVED"
                        meta["approved_at"] = now
                        _atomic_write_json(meta_p, meta)
            elif decision in ("REJECTED", "NEEDS_REPAIR"):
                identity["approval_status"] = decision
                identity["approved_at"] = None
                review["approval_status"] = decision
            elif decision == "PROVISIONAL":
                identity["approval_status"] = "PROVISIONAL"
                identity["approved_at"] = None
                review["approval_status"] = "PROVISIONAL"

            history = review.get("history") if isinstance(review.get("history"), list) else []
            history.append(
                {
                    "timestamp": now,
                    "decision": review.get("approval_status", "PROVISIONAL"),
                    "reviewer": reviewer,
                    "notes": notes,
                    "canonical_rev": identity.get("canonical_rev"),
                }
            )
            review["history"] = history[-50:]
            review["updated_at"] = now
            identity["updated_at"] = now

            _atomic_write_json(id_path, identity)
            _atomic_write_json(review_path, review)
            proj["updated_at"] = now
            _atomic_write_json(p_dir / "project.json", proj)

        return self.get_project_detail(character_id)

    def generate_jobs(self, character_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """Honestly create deterministic agent job request JSONs (WAITING_FOR_AGENT).

        NEVER executes or fakes direct Python AI sprite generation.
        """
        with self._lock:
            p_dir = self._project_dir(character_id)
            if not (p_dir / "project.json").is_file():
                raise FileNotFoundError(f"Project '{character_id}' not found.")
            proj = _read_json_file(p_dir / "project.json")
            identity = _read_json_file(p_dir / "identity.json") if (p_dir / "identity.json").is_file() else {}
            plan = _read_json_file(p_dir / "animation_plan.json") if (p_dir / "animation_plan.json").is_file() else {}
            plan_states = plan.get("states") if isinstance(plan.get("states"), dict) else {}

            req_states = body.get("states")
            if body.get("all") is True or not req_states:
                target_states = list(plan_states.keys())
            else:
                target_states = [str(s) for s in req_states if str(s) in plan_states]
            if not target_states:
                raise ValueError("No valid target states selected.")

            existing_jobs = self._load_jobs(p_dir)
            max_attempt_by_state: dict[str, int] = {}
            for j in existing_jobs:
                sn = str(j.get("state", ""))
                max_attempt_by_state[sn] = max(max_attempt_by_state.get(sn, 0), int(j.get("attempt", 1)))

            now = _utc_now_iso()
            ref_info = proj.get("reference") or {}
            input_rel = str(ref_info.get("cropped_path") or ref_info.get("path") or "")
            input_sha = str(ref_info.get("cropped_sha256") or ref_info.get("sha256") or "")
            can_rev = identity.get("canonical_rev")
            can_sha = identity.get("canonical_sha256")
            repair_note = str(body.get("repair_note") or "").strip()[:500] or None
            target_frame = body.get("target_frame")
            if target_frame is not None and target_frame != "":
                target_frame = int(target_frame)
            else:
                target_frame = None

            created: list[dict[str, Any]] = []
            for s_name in target_states:
                spec = plan_states[s_name]
                attempt = max_attempt_by_state.get(s_name, 0) + 1
                next_raw_rev = _next_rev(p_dir / "raw" / s_name)
                job_id = f"{character_id}_{s_name}_a{attempt:02d}"
                job: dict[str, Any] = {
                    "schema_version": "1.0.0",
                    "job_id": job_id,
                    "character_id": character_id,
                    "state": s_name,
                    "attempt": attempt,
                    "mode": "agent_assisted",
                    "status": "WAITING_FOR_AGENT",
                    "grid": str(spec.get("grid") or _grid_for_frames(int(spec.get("frames", 6)))),
                    "frame_target": int(spec.get("frames", 6)),
                    "fps": float(spec.get("fps", 8)),
                    "loop": bool(spec.get("loop", False)),
                    "hold": bool(spec.get("hold", False)),
                    "input_rel_path": input_rel,
                    "input_sha256": input_sha,
                    "canonical_rev": can_rev,
                    "canonical_rev_hash": can_sha,
                    "expected_output_rel_path": f"raw/{s_name}/{next_raw_rev}/{s_name}.png",
                    "target_frame": target_frame,
                    "repair_note": repair_note,
                    "error": None,
                    "created_at": now,
                    "updated_at": now,
                }
                job["rendered_prompt"] = _render_dispatch_prompt(proj, identity, s_name, spec, job)
                _atomic_write_json(p_dir / "jobs" / f"{job_id}.json", job)
                created.append(job)

            proj["updated_at"] = now
            proj["batch_status"] = "ACTIVE"
            _atomic_write_json(p_dir / "project.json", proj)

        return {
            "ok": True,
            "mode": "agent_assisted",
            "status": "WAITING_FOR_AGENT",
            "note": "Job request JSON created honestly. Dispatch via Antigravity agent or upload raw sheet manually.",
            "created_jobs": created,
        }

    def job_action(self, character_id: str, body: dict[str, Any]) -> dict[str, Any]:
        action = str(body.get("action", "")).strip().lower()
        if action not in ("pause", "cancel", "resume", "retry"):
            raise ValueError("action must be one of: pause, cancel, resume, retry.")

        with self._lock:
            p_dir = self._project_dir(character_id)
            if not (p_dir / "project.json").is_file():
                raise FileNotFoundError(f"Project '{character_id}' not found.")
            job_id = str(body.get("job_id") or "").strip()
            state_name = str(body.get("state") or "").strip()
            now = _utc_now_iso()

            target_job: dict[str, Any] | None = None
            if job_id:
                jf = self._find_job_file(p_dir, job_id)
                if jf is None:
                    raise FileNotFoundError(f"Job '{job_id}' not found.")
                target_job = _read_json_file(jf)
            elif state_name:
                candidates = [j for j in self._load_jobs(p_dir) if j.get("state") == state_name]
                if candidates:
                    target_job = candidates[-1]

            if action == "retry":
                if target_job is None and not state_name:
                    raise ValueError("retry requires 'job_id' or 'state'.")
                st = state_name or str(target_job["state"])  # type: ignore[index]
                # Create a new WAITING_FOR_AGENT job attempt preserving prior job history.
                target_frame = body.get("target_frame")
                repair_note = str(body.get("repair_note") or "Targeted retry requested from UI.").strip()
                # Release lock via helper by creating inline
                proj = _read_json_file(p_dir / "project.json")
                identity = _read_json_file(p_dir / "identity.json") if (p_dir / "identity.json").is_file() else {}
                plan = _read_json_file(p_dir / "animation_plan.json") if (p_dir / "animation_plan.json").is_file() else {}
                spec = (plan.get("states") or {}).get(st)
                if not isinstance(spec, dict):
                    raise ValueError(f"State '{st}' is not in animation plan.")
                existing = [j for j in self._load_jobs(p_dir) if j.get("state") == st]
                attempt = max((int(j.get("attempt", 1)) for j in existing), default=0) + 1
                next_raw_rev = _next_rev(p_dir / "raw" / st)
                new_job_id = f"{character_id}_{st}_a{attempt:02d}"
                ref_info = proj.get("reference") or {}
                new_job: dict[str, Any] = {
                    "schema_version": "1.0.0",
                    "job_id": new_job_id,
                    "character_id": character_id,
                    "state": st,
                    "attempt": attempt,
                    "mode": "agent_assisted",
                    "status": "WAITING_FOR_AGENT",
                    "grid": str(spec.get("grid") or _grid_for_frames(int(spec.get("frames", 6)))),
                    "frame_target": int(spec.get("frames", 6)),
                    "fps": float(spec.get("fps", 8)),
                    "loop": bool(spec.get("loop", False)),
                    "hold": bool(spec.get("hold", False)),
                    "input_rel_path": str(ref_info.get("cropped_path") or ref_info.get("path") or ""),
                    "input_sha256": str(ref_info.get("cropped_sha256") or ref_info.get("sha256") or ""),
                    "canonical_rev": identity.get("canonical_rev"),
                    "canonical_rev_hash": identity.get("canonical_sha256"),
                    "expected_output_rel_path": f"raw/{st}/{next_raw_rev}/{st}.png",
                    "target_frame": int(target_frame) if target_frame not in (None, "") else None,
                    "repair_note": repair_note,
                    "error": None,
                    "created_at": now,
                    "updated_at": now,
                }
                new_job["rendered_prompt"] = _render_dispatch_prompt(proj, identity, st, spec, new_job)
                _atomic_write_json(p_dir / "jobs" / f"{new_job_id}.json", new_job)
                return {"ok": True, "action": "retry", "job": new_job}

            if target_job is None:
                raise FileNotFoundError("No matching job found for action.")

            status_map = {
                "pause": "PAUSED",
                "cancel": "CANCELLED",
                "resume": "WAITING_FOR_AGENT",
            }
            target_job["status"] = status_map[action]
            target_job["updated_at"] = now
            self._update_job_record(p_dir, target_job)
            return {"ok": True, "action": action, "job": target_job}

    def upload_raw_sheet(self, character_id: str, body: dict[str, Any]) -> dict[str, Any]:
        s_name = _validate_safe_id(str(body.get("state", "")), "state")
        raw_bytes, ext, img_w, img_h = _decode_and_validate_image_upload(
            str(body.get("image") or ""),
            declared_mime=str(body.get("mime")) if body.get("mime") else None,
            filename=str(body.get("filename")) if body.get("filename") else None,
        )
        with self._lock:
            p_dir = self._project_dir(character_id)
            if not (p_dir / "project.json").is_file():
                raise FileNotFoundError(f"Project '{character_id}' not found.")
            rev = _next_rev(p_dir / "raw" / s_name)
            rev_dir = p_dir / "raw" / s_name / rev
            out_file = rev_dir / f"{s_name}.{ext}"
            _atomic_write_bytes(out_file, raw_bytes)
            sha = _sha256_bytes(raw_bytes)
            now = _utc_now_iso()
            _atomic_write_json(
                rev_dir / "receipt.json",
                {
                    "character_id": character_id,
                    "state": s_name,
                    "rev": rev,
                    "mode": "offline_manual",
                    "path": f"raw/{s_name}/{rev}/{s_name}.{ext}",
                    "sha256": sha,
                    "width": img_w,
                    "height": img_h,
                    "format": ext,
                    "imported_at": now,
                },
            )
            # Mark latest job for this state as GENERATED if present (in-place, no shadow file)
            jobs = [j for j in self._load_jobs(p_dir) if j.get("state") == s_name]
            if jobs:
                latest = jobs[-1]
                latest["status"] = "GENERATED"
                latest["output_rel_path"] = f"raw/{s_name}/{rev}/{s_name}.{ext}"
                latest["output_sha256"] = sha
                latest["updated_at"] = now
                self._update_job_record(p_dir, latest)

            proj = _read_json_file(p_dir / "project.json")
            proj["updated_at"] = now
            _atomic_write_json(p_dir / "project.json", proj)

        return {
            "ok": True,
            "character_id": character_id,
            "state": s_name,
            "rev": rev,
            "path": f"raw/{s_name}/{rev}/{s_name}.{ext}",
            "sha256": sha,
            "width": img_w,
            "height": img_h,
        }

    def build_project(self, character_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """Record a versioned project build/export snapshot preserving earlier outputs."""
        variant = str(body.get("variant") or body.get("profile") or "authoring_highres").strip()
        target = str(body.get("target") or "generic").strip().lower()
        if target not in ("generic", "roblox", "none"):
            raise ValueError("target must be 'generic', 'roblox', or 'none'.")

        with self._lock:
            p_dir = self._project_dir(character_id)
            if not (p_dir / "project.json").is_file():
                raise FileNotFoundError(f"Project '{character_id}' not found.")
            summary = self._derive_project_summary(p_dir)
            assert summary is not None
            state_rows = summary.pop("_state_rows", [])
            identity = _read_json_file(p_dir / "identity.json") if (p_dir / "identity.json").is_file() else {}

            missing_states = [r["state"] for r in state_rows if not r.get("raw_present")]
            owner_approved = str(identity.get("approval_status", "PROVISIONAL")) == "APPROVED"

            rev = _next_rev(p_dir / "builds")
            b_dir = p_dir / "builds" / rev
            b_dir.mkdir(parents=True, exist_ok=True)
            now = _utc_now_iso()

            # Compute deterministic checksums over available raw/canonical files
            checksums: dict[str, str] = {}
            if identity.get("canonical_sha256"):
                checksums["canonical"] = str(identity["canonical_sha256"])
            for r in state_rows:
                if r.get("latest_rev"):
                    for ext in ("png", "jpg", "webp"):
                        cand = p_dir / "raw" / r["state"] / r["latest_rev"] / f"{r['state']}.{ext}"
                        if cand.is_file():
                            checksums[f"raw/{r['state']}/{r['latest_rev']}/{r['state']}.{ext}"] = _sha256_file(cand)
                            break

            # Honest fail-closed gates: raw snapshot alone NEVER marks technical_export_valid or contract_compatible True.
            gates = {
                "technical_export_valid": False,
                "visual_reviewer_pass": False,
                "owner_approved": owner_approved,
                "contract_compatible": False,
                "production_ready": False,
            }
            meta = {
                "rev": rev,
                "character_id": character_id,
                "variant": variant,
                "target": target,
                "snapshot_mode": "raw_snapshot_only",
                "raw_complete": len(missing_states) == 0 and len(state_rows) > 0,
                "missing_states": missing_states,
                "checksums": checksums,
                "gates": gates,
                "created_at": now,
            }
            _atomic_write_json(b_dir / "build_meta.json", meta)
            sums_lines = [f"{digest}  {name}" for name, digest in sorted(checksums.items())]
            _atomic_write_bytes(b_dir / "SHA256SUMS.txt", ("\n".join(sums_lines) + ("\n" if sums_lines else "")).encode("utf-8"))

            return {"ok": True, "build": meta, "out_dir": self._rel_display(b_dir)}

    def get_batch_status(self) -> dict[str, Any]:
        with self._lock:
            if not self.projects_root.is_dir():
                return {"projects": [], "total_projects": 0, "waiting_for_agent": 0, "paused": 0, "cancelled": 0}
            rows: list[dict[str, Any]] = []
            waiting = 0
            paused = 0
            cancelled = 0
            for child in sorted(self.projects_root.iterdir()):
                if not child.is_dir():
                    continue
                summary = self._derive_project_summary(child)
                if summary is None:
                    continue
                summary.pop("_state_rows", None)
                if summary["status"] == "WAITING_FOR_AGENT":
                    waiting += 1
                elif summary["status"] == "PAUSED":
                    paused += 1
                elif summary["status"] == "CANCELLED":
                    cancelled += 1
                rows.append(
                    {
                        "character_id": summary["character_id"],
                        "display_name": summary["display_name"],
                        "tier": summary["tier"],
                        "profile": summary["profile"],
                        "status": summary["status"],
                        "batch_status": summary["batch_status"],
                        "approval_status": summary["approval_status"],
                        "completed_states": summary["completed_states"],
                        "total_states": summary["total_states"],
                        "missing_states": summary["missing_states"],
                        "active_job": summary["active_job"],
                        "updated_at": summary["updated_at"],
                    }
                )
            return {
                "projects": rows,
                "total_projects": len(rows),
                "waiting_for_agent": waiting,
                "paused": paused,
                "cancelled": cancelled,
            }

    def batch_action(self, body: dict[str, Any]) -> dict[str, Any]:
        action = str(body.get("action", "")).strip().lower()
        if action not in ("pause", "cancel", "resume"):
            raise ValueError("action must be 'pause', 'cancel', or 'resume'.")
        target_id = body.get("character_id")
        status_map = {"pause": "PAUSED", "cancel": "CANCELLED", "resume": "ACTIVE"}
        now = _utc_now_iso()

        updated: list[str] = []
        with self._lock:
            if not self.projects_root.is_dir():
                return {"ok": True, "action": action, "updated": updated}
            if target_id:
                dirs = [self._project_dir(str(target_id))]
            else:
                dirs = [c for c in sorted(self.projects_root.iterdir()) if c.is_dir()]
            for p_dir in dirs:
                pj = p_dir / "project.json"
                if not pj.is_file():
                    continue
                proj = _read_json_file(pj)
                proj["batch_status"] = status_map[action]
                proj["updated_at"] = now
                _atomic_write_json(pj, proj)
                updated.append(str(proj.get("character_id") or p_dir.name))
        return {"ok": True, "action": action, "updated": updated}

    def get_worker_status(self, character_id: str | None = None) -> dict[str, Any]:
        caps = _get_worker_capabilities()
        now_dt = datetime.now(timezone.utc)
        counts: dict[str, int] = {
            "pending": 0,
            "waiting_for_agent": 0,
            "claimed": 0,
            "generating": 0,
            "expired_leases": 0,
            "unknown_provider_result": 0,
            "review_ready": 0,
            "repair_needed": 0,
            "blocked": 0,
            "failed": 0,
            "total_jobs": 0,
        }
        leases: list[dict[str, Any]] = []
        with self._lock:
            dirs: list[Path] = []
            if character_id:
                p_dir = self._project_dir(character_id)
                if (p_dir / "project.json").is_file():
                    dirs = [p_dir]
            elif self.projects_root.is_dir():
                dirs = [c for c in sorted(self.projects_root.iterdir()) if c.is_dir() and (c / "project.json").is_file()]

            for p_dir in dirs:
                cid = p_dir.name
                for job in self._load_jobs(p_dir):
                    counts["total_jobs"] += 1
                    st = str(job.get("status", "")).upper()
                    if st == "PENDING":
                        counts["pending"] += 1
                    elif st in ("WAITING_FOR_AGENT", "WAITING_FOR_WORKER"):
                        counts["waiting_for_agent"] += 1
                    elif st == "CLAIMED":
                        counts["claimed"] += 1
                    elif st in ("GENERATING", "RUNNING"):
                        counts["generating"] += 1
                    elif st == "UNKNOWN_PROVIDER_RESULT":
                        counts["unknown_provider_result"] += 1
                    elif st in ("GENERATED", "TECHNICAL_PASS", "REVIEW_PENDING", "REVIEW_READY", "APPROVED"):
                        counts["review_ready"] += 1
                    elif st in ("NEEDS_REPAIR", "REPAIR_NEEDED", "STALE"):
                        counts["repair_needed"] += 1
                    elif st == "BLOCKED":
                        counts["blocked"] += 1
                    elif st in ("FAILED", "CANCELLED"):
                        counts["failed"] += 1

                    lease_exp = job.get("lease_expires_at")
                    expired = False
                    if lease_exp and st in ("CLAIMED", "GENERATING", "RUNNING"):
                        try:
                            exp_dt = datetime.fromisoformat(str(lease_exp).replace("Z", "+00:00"))
                            expired = exp_dt <= now_dt
                        except ValueError:
                            expired = False
                        if expired:
                            counts["expired_leases"] += 1
                    if st in ("CLAIMED", "GENERATING", "RUNNING", "UNKNOWN_PROVIDER_RESULT"):
                        leases.append(
                            {
                                "character_id": cid,
                                "job_id": job.get("job_id"),
                                "state": job.get("state"),
                                "status": st,
                                "worker_id": job.get("worker_id") or job.get("claimed_by"),
                                "lease_expires_at": lease_exp,
                                "expired": expired,
                            }
                        )
        return {
            "ok": True,
            "protocol_version": caps.get("protocol_version", WORKER_PROTOCOL_VERSION),
            "capabilities": caps,
            "counts": counts,
            "leases": leases,
        }

    def reconcile_worker(self, body: dict[str, Any]) -> dict[str, Any]:
        character_id = body.get("character_id") or body.get("project")
        dry_run = bool(body.get("dry_run", False))
        now = _utc_now_iso()
        now_dt = datetime.now(timezone.utc)
        reconciled: list[dict[str, Any]] = []
        with self._lock:
            dirs: list[Path] = []
            if character_id:
                p_dir = self._project_dir(str(character_id))
                if not (p_dir / "project.json").is_file():
                    raise FileNotFoundError(f"Project '{character_id}' not found.")
                dirs = [p_dir]
            elif self.projects_root.is_dir():
                dirs = [c for c in sorted(self.projects_root.iterdir()) if c.is_dir() and (c / "project.json").is_file()]

            for p_dir in dirs:
                for job in self._load_jobs(p_dir):
                    st = str(job.get("status", "")).upper()
                    lease_exp = job.get("lease_expires_at")
                    if st not in ("CLAIMED", "GENERATING", "RUNNING") or not lease_exp:
                        continue
                    try:
                        exp_dt = datetime.fromisoformat(str(lease_exp).replace("Z", "+00:00"))
                    except ValueError:
                        continue
                    if exp_dt <= now_dt:
                        entry = {
                            "character_id": p_dir.name,
                            "job_id": job.get("job_id"),
                            "previous_status": st,
                            "new_status": "UNKNOWN_PROVIDER_RESULT",
                        }
                        reconciled.append(entry)
                        if not dry_run:
                            job["status"] = "UNKNOWN_PROVIDER_RESULT"
                            job["error"] = "Lease expired before completion; reconciled fail-closed."
                            job["updated_at"] = now
                            self._update_job_record(p_dir, job)
        return {
            "ok": True,
            "dry_run": dry_run,
            "reconciled_count": len(reconciled),
            "reconciled": reconciled,
        }

    def export_portable_bundle(self, character_id: str, body: dict[str, Any]) -> dict[str, Any]:
        cid = _validate_safe_id(character_id, "character_id")
        allow_overwrite = bool(body.get("allow_overwrite", body.get("overwrite", False)))
        with self._lock:
            p_dir = self._project_dir(cid)
            if not (p_dir / "project.json").is_file():
                raise FileNotFoundError(f"Project '{cid}' not found.")

            bundles_dir = (self.projects_root / "_bundles").resolve()
            bundles_dir.mkdir(parents=True, exist_ok=True)
            out_zip = (bundles_dir / f"{cid}.portable.zip").resolve()
            if not _is_within(out_zip, bundles_dir):
                raise PathSecurityError("Bundle output path escaped bundles root.")

            # Delegate to factory.portable when available; fall back ONLY on ImportError.
            exp_fn = None
            try:
                from character_pixel.factory import portable as portable_mod  # type: ignore[attr-defined]

                exp_fn = getattr(portable_mod, "export_portable_bundle", None)
            except ImportError:
                exp_fn = None

            if callable(exp_fn):
                res = exp_fn(self.projects_root, cid, out_zip, allow_overwrite=allow_overwrite)
                return {
                    "ok": True,
                    "character_id": cid,
                    "schema_version": BUNDLE_SCHEMA_VERSION,
                    "bundle_file": f"_bundles/{out_zip.name}",
                    "sha256": _sha256_file(out_zip),
                    "size_bytes": out_zip.stat().st_size,
                    "source": "factory.portable",
                    "detail": res if isinstance(res, dict) else {"status": "ok"},
                }

            if out_zip.exists() and not allow_overwrite:
                raise FileExistsError(f"Bundle '{out_zip.name}' already exists (set allow_overwrite=true to replace).")

            # Standalone deterministic pure-stdlib portable zip fallback
            files: list[tuple[str, bytes]] = []
            for fpath in sorted(p_dir.rglob("*")):
                if fpath.is_symlink() or not fpath.is_file():
                    continue
                rel = fpath.relative_to(p_dir).as_posix()
                if rel.endswith(".tmp") or ".env" in rel.split("/") or "__pycache__" in rel.split("/"):
                    continue
                files.append((rel, fpath.read_bytes()))

            sums_lines = [f"{_sha256_bytes(data)}  {rel}" for rel, data in sorted(files, key=lambda x: x[0])]
            manifest_doc = {
                "schema_version": BUNDLE_SCHEMA_VERSION,
                "character_id": cid,
                "file_count": len(files),
                "format": "character-pixel-portable-bundle",
            }
            manifest_bytes = (json.dumps(manifest_doc, indent=2, sort_keys=True) + "\n").encode("utf-8")
            sums_bytes = ("\n".join(sums_lines) + ("\n" if sums_lines else "")).encode("utf-8")

            tmp_zip = bundles_dir / f".{cid}.portable.{os.getpid()}.{threading.get_ident()}.tmp"
            try:
                with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    for rel, data in sorted(files, key=lambda x: x[0]):
                        zi = zipfile.ZipInfo(rel, date_time=(1980, 1, 1, 0, 0, 0))
                        zi.external_attr = 0o644 << 16
                        zf.writestr(zi, data)
                    for meta_name, meta_bytes in (("bundle_manifest.json", manifest_bytes), ("SHA256SUMS.txt", sums_bytes)):
                        zi = zipfile.ZipInfo(meta_name, date_time=(1980, 1, 1, 0, 0, 0))
                        zi.external_attr = 0o644 << 16
                        zf.writestr(zi, meta_bytes)
                os.replace(tmp_zip, out_zip)
            finally:
                if tmp_zip.exists():
                    try:
                        tmp_zip.unlink()
                    except OSError:
                        pass

            return {
                "ok": True,
                "character_id": cid,
                "schema_version": BUNDLE_SCHEMA_VERSION,
                "bundle_file": f"_bundles/{out_zip.name}",
                "sha256": _sha256_file(out_zip),
                "size_bytes": out_zip.stat().st_size,
                "file_count": len(files),
                "source": "ui_fallback",
            }

    def import_portable_bundle(self, body: dict[str, Any]) -> dict[str, Any]:
        overwrite = bool(body.get("allow_overwrite", body.get("overwrite", False)))
        target_cid_opt = body.get("character_id")
        if target_cid_opt is not None:
            target_cid_opt = _validate_safe_id(str(target_cid_opt), "character_id")

        zip_bytes: bytes | None = None
        source_zip_path: Path | None = None
        if body.get("bundle_zip"):
            raw_b64 = str(body["bundle_zip"]).strip()
            if raw_b64.startswith("data:"):
                _, _, raw_b64 = raw_b64.partition(",")
            if len(raw_b64) > (MAX_BUNDLE_ZIP_BYTES * 4 // 3) + 1024:
                raise ValueError("Portable bundle exceeds maximum allowed size.")
            try:
                zip_bytes = base64.b64decode(raw_b64, validate=True)
            except Exception as exc:
                raise ValueError(f"Invalid base64 bundle payload: {exc}") from exc
        elif body.get("bundle_path"):
            raw_path = str(body["bundle_path"]).strip()
            allowed_zip_roots = [self.projects_root, self.project_root / "outputs"]
            resolved_zip = _resolve_confined(
                raw_path,
                allowed_zip_roots,
                allowed_extensions=frozenset({".zip"}),
            )
            if resolved_zip.stat().st_size > MAX_BUNDLE_ZIP_BYTES:
                raise ValueError("Portable bundle exceeds maximum allowed size.")
            source_zip_path = resolved_zip
            zip_bytes = resolved_zip.read_bytes()
        else:
            raise ValueError("Provide either 'bundle_zip' (base64) or 'bundle_path' (relative path).")

        if len(zip_bytes) > MAX_BUNDLE_ZIP_BYTES:
            raise ValueError("Portable bundle exceeds maximum allowed size.")

        # Delegate to factory.portable when available; fall back ONLY on ImportError.
        imp_fn = None
        try:
            from character_pixel.factory import portable as portable_mod  # type: ignore[attr-defined]

            imp_fn = getattr(portable_mod, "import_portable_bundle", None)
        except ImportError:
            imp_fn = None

        if callable(imp_fn):
            tmp_bundle_path: Path | None = None
            try:
                if source_zip_path is not None:
                    zip_arg = source_zip_path
                else:
                    bundles_dir = (self.projects_root / "_bundles").resolve()
                    bundles_dir.mkdir(parents=True, exist_ok=True)
                    tmp_bundle_path = bundles_dir / f".import.{os.getpid()}.{threading.get_ident()}.zip"
                    _atomic_write_bytes(tmp_bundle_path, zip_bytes)
                    zip_arg = tmp_bundle_path
                with self._lock:
                    res = imp_fn(
                        zip_arg,
                        self.projects_root,
                        character_id=target_cid_opt,
                        allow_overwrite=overwrite,
                    )
                if isinstance(res, dict):
                    return {"ok": True, "source": "factory.portable", **res}
                return {"ok": True, "source": "factory.portable", "detail": str(res)}
            finally:
                if tmp_bundle_path is not None and tmp_bundle_path.exists():
                    try:
                        tmp_bundle_path.unlink()
                    except OSError:
                        pass

        # Parse & validate all entries fail-closed BEFORE writing anything
        try:
            zf = zipfile.ZipFile(io.BytesIO(zip_bytes), "r")
        except zipfile.BadZipFile as exc:
            raise ValueError(f"Invalid zip bundle: {exc}") from exc

        total_uncompressed = 0
        with zf:
            infos = zf.infolist()
            if len(infos) > MAX_BUNDLE_ENTRIES:
                raise ValueError(f"Bundle contains too many entries ({len(infos)} > {MAX_BUNDLE_ENTRIES}).")

            entries: dict[str, bytes] = {}
            seen_lower: set[str] = set()
            for info in infos:
                if _is_zip_symlink(info):
                    raise PathSecurityError(f"Symlink entry forbidden in bundle: {info.filename}")
                if info.is_dir():
                    continue
                if info.file_size > MAX_BUNDLE_ENTRY_BYTES:
                    raise ValueError(f"Bundle entry too large: {info.filename}")
                clean_name = _validate_zip_entry_name(info.filename)
                low = clean_name.lower()
                if low in seen_lower:
                    raise ValueError(f"Case collision detected in bundle: {clean_name}")
                seen_lower.add(low)
                data = zf.read(info)
                if len(data) > MAX_BUNDLE_ENTRY_BYTES:
                    raise ValueError(f"Bundle entry too large after decompression: {clean_name}")
                total_uncompressed += len(data)
                if total_uncompressed > MAX_BUNDLE_TOTAL_UNCOMPRESSED_BYTES:
                    raise ValueError("Bundle exceeds maximum total uncompressed size.")
                entries[clean_name] = data

        if "project.json" not in entries or "SHA256SUMS.txt" not in entries:
            raise ValueError("Bundle missing required project.json or SHA256SUMS.txt.")

        # Verify checksums AND reject any unchecksummed non-meta entries
        meta_names = frozenset({"bundle_manifest.json", "SHA256SUMS.txt"})
        sums_text = entries["SHA256SUMS.txt"].decode("utf-8")
        expected_hashes: dict[str, str] = {}
        for line in sums_text.splitlines():
            line = line.strip()
            if not line:
                continue
            parts = line.split("  ", 1)
            if len(parts) != 2:
                raise ValueError(f"Malformed SHA256SUMS.txt line: {line}")
            digest, rel = parts[0].strip().lower(), _validate_zip_entry_name(parts[1].strip())
            expected_hashes[rel] = digest

        for rel in sorted(entries):
            if rel in meta_names:
                continue
            if rel not in expected_hashes:
                raise ValueError(f"Unchecksummed entry forbidden in bundle: {rel}")

        for rel, digest in expected_hashes.items():
            if rel not in entries:
                raise ValueError(f"Checksummed file missing from bundle: {rel}")
            actual = _sha256_bytes(entries[rel])
            if actual != digest:
                raise ValueError(f"Checksum mismatch for {rel}.")

        proj_meta = json.loads(entries["project.json"].decode("utf-8"))
        cid = target_cid_opt or _validate_safe_id(str(proj_meta.get("character_id", "")), "character_id")

        with self._lock:
            self._check_case_collision(cid)
            target_dir = self._project_dir(cid)
            if target_dir.exists() and not overwrite:
                raise FileExistsError(f"Project '{cid}' already exists (set overwrite=true to replace).")

            # Atomic staging restore: write all files to a sibling staging dir, then swap
            self.projects_root.mkdir(parents=True, exist_ok=True)
            stage_dir = self.projects_root / f".stage.{cid}.{os.getpid()}.{threading.get_ident()}"
            backup_dir = self.projects_root / f".backup.{cid}.{os.getpid()}.{threading.get_ident()}"
            try:
                stage_dir.mkdir(parents=True, exist_ok=True)
                for rel, data in sorted(entries.items()):
                    if rel in meta_names:
                        continue
                    dest = (stage_dir / rel).resolve()
                    if not _is_within(dest, stage_dir.resolve()):
                        raise PathSecurityError(f"Extracted entry escaped staging directory: {rel}")
                    _atomic_write_bytes(dest, data)
                if target_dir.exists():
                    os.replace(target_dir, backup_dir)
                try:
                    os.replace(stage_dir, target_dir)
                except Exception:
                    if backup_dir.exists() and not target_dir.exists():
                        os.replace(backup_dir, target_dir)
                    raise
                if backup_dir.exists():
                    shutil.rmtree(backup_dir, ignore_errors=True)
            finally:
                if stage_dir.exists():
                    shutil.rmtree(stage_dir, ignore_errors=True)

        return {
            "ok": True,
            "character_id": cid,
            "verified_files": len(expected_hashes),
            "overwrite": overwrite,
            "source": "ui_fallback",
        }

    # ---- CP-05: Skills, VFX Components, Boss Phases, Unified Export ----

    def _project_root_check(self, cid: str) -> tuple[str, Path]:
        safe_cid = _validate_safe_id(cid, "character_id")
        pdir = self._project_dir(safe_cid)
        if not pdir.is_dir():
            raise FileNotFoundError(f"Project '{safe_cid}' not found.")
        return safe_cid, pdir

    def _load_project_canonical_rev(self, pdir: Path) -> str:
        ident_path = pdir / "identity.json"
        if ident_path.is_file():
            try:
                data = _read_json_file(ident_path)
                return str(data.get("canonical_rev") or "none")
            except Exception:
                return "none"
        return "none"

    def _skill_set_path(self, pdir: Path) -> Path:
        return pdir / "skill_set.json"

    def _default_skill_set(self, cid: str, pdir: Path) -> dict[str, Any]:
        return {
            "schema_version": "1.0.0",
            "character_id": cid,
            "canonical_rev_hash": self._load_project_canonical_rev(pdir),
            "skills": [],
        }

    def get_skills(self, cid: str) -> dict[str, Any]:
        safe_cid, pdir = self._project_root_check(cid)
        try:
            from character_pixel.factory import skills as skills_mod  # type: ignore[attr-defined]

            list_fn = getattr(skills_mod, "list_skills", None)
            if callable(list_fn):
                res = list_fn(self.projects_root, safe_cid)
                skills_list = res.get("skills", res) if isinstance(res, dict) else (list(res) if isinstance(res, (list, tuple)) else [])
                return {
                    "ok": True,
                    "character_id": safe_cid,
                    "canonical_rev": self._load_project_canonical_rev(pdir),
                    "skills": skills_list,
                    "source": "factory.skills",
                }
        except ImportError:
            pass

        with self._lock:
            path = self._skill_set_path(pdir)
            doc = _read_json_file(path) if path.is_file() else self._default_skill_set(safe_cid, pdir)
            return {
                "ok": True,
                "character_id": safe_cid,
                "canonical_rev": self._load_project_canonical_rev(pdir),
                "skill_set": doc,
                "skills": list(doc.get("skills") or []),
                "source": "ui_fallback",
            }

    def propose_skills(self, cid: str, body: dict[str, Any]) -> dict[str, Any]:
        safe_cid, pdir = self._project_root_check(cid)
        tier = str(body.get("tier") or "standard").strip().lower()
        role = str(body.get("role") or "melee").strip().lower()
        element = str(body.get("element") or "neutral").strip().lower()
        weapon = str(body.get("weapon") or "blade").strip().lower()

        try:
            from character_pixel.factory import skills as skills_mod  # type: ignore[attr-defined]

            prop_fn = getattr(skills_mod, "propose_skill_set", None)
            if callable(prop_fn):
                with self._lock:
                    res = prop_fn(self.projects_root, safe_cid, tier=tier, role=role, element=element, weapon=weapon)
                if isinstance(res, dict):
                    return {"ok": True, "character_id": safe_cid, "source": "factory.skills", **res}
                return {"ok": True, "character_id": safe_cid, "skill_set": res, "source": "factory.skills"}
        except ImportError:
            pass

        tier_counts = {"standard": 2, "elite": 3, "mini_boss": 4, "boss": 5, "raid_boss": 6}
        count = tier_counts.get(tier, 2)
        categories = ["melee", "ranged", "magic", "buff", "support", "area_burst", "summon", "dash", "transformation"]
        rev_hash = self._load_project_canonical_rev(pdir)
        proposed: list[dict[str, Any]] = []
        for idx in range(count):
            cat = categories[idx % len(categories)]
            sid = _validate_safe_id(f"{safe_cid}_skill_{idx + 1}", "skill_id")
            proposed.append(
                {
                    "skill_id": sid,
                    "display_name": f"{element.title()} {cat.replace('_', ' ').title()} {idx + 1}",
                    "category": cat,
                    "revision": "rev_001",
                    "canonical_rev_hash": rev_hash,
                    "phase_ids": [],
                    "choreography": f"{role} {weapon} {cat} sequence",
                    "timing": {"windup_frames": 2, "active_frames": 2, "recovery_frames": 2, "fps": 12},
                    "event_markers": [{"name": "impact", "frame": 2}],
                    "telegraph": {"shape": "circle" if cat == "area_burst" else "line", "radius": 48, "range": 96, "debug_preview_only": True},
                    "projectile": {"enabled": cat in ("ranged", "magic"), "speed": 240, "arc": "straight"},
                    "vfx_layers": [],
                    "missing_art": True,
                }
            )
        with self._lock:
            doc = self._default_skill_set(safe_cid, pdir)
            doc["skills"] = proposed
            _atomic_write_json(self._skill_set_path(pdir), doc)
        return {
            "ok": True,
            "character_id": safe_cid,
            "tier": tier,
            "role": role,
            "element": element,
            "weapon": weapon,
            "skill_set": doc,
            "skills": proposed,
            "source": "ui_fallback",
        }

    def mutate_skills(self, cid: str, body: dict[str, Any]) -> dict[str, Any]:
        safe_cid, pdir = self._project_root_check(cid)
        action = str(body.get("action") or "add").strip().lower()
        if action not in ("add", "update", "remove", "reorder"):
            raise ValueError("Skill action must be one of: add, update, remove, reorder.")

        try:
            from character_pixel.factory import skills as skills_mod  # type: ignore[attr-defined]

            if action == "add" and callable(getattr(skills_mod, "add_skill", None)):
                skill_data = body.get("skill") if isinstance(body.get("skill"), dict) else body
                with self._lock:
                    res = skills_mod.add_skill(self.projects_root, safe_cid, skill_data)
                return {"ok": True, "character_id": safe_cid, "action": action, "result": res, "source": "factory.skills"}
            if action == "update" and callable(getattr(skills_mod, "update_skill", None)):
                sid = _validate_safe_id(str(body.get("skill_id") or (body.get("skill") or {}).get("skill_id") or ""), "skill_id")
                patch = body.get("skill") if isinstance(body.get("skill"), dict) else body
                with self._lock:
                    res = skills_mod.update_skill(self.projects_root, safe_cid, sid, patch)
                return {"ok": True, "character_id": safe_cid, "action": action, "result": res, "source": "factory.skills"}
            if action == "remove" and callable(getattr(skills_mod, "remove_skill", None)):
                sid = _validate_safe_id(str(body.get("skill_id") or ""), "skill_id")
                with self._lock:
                    res = skills_mod.remove_skill(self.projects_root, safe_cid, sid)
                return {"ok": True, "character_id": safe_cid, "action": action, "result": res, "source": "factory.skills"}
            if action == "reorder":
                order = body.get("order") or []
                if not isinstance(order, list):
                    raise ValueError("reorder requires 'order' list of skill_id strings.")
                with self._lock:
                    load_fn = getattr(skills_mod, "load_skill_set", None)
                    save_fn = getattr(skills_mod, "save_skill_set", None)
                    path = self._skill_set_path(pdir)
                    doc = load_fn(self.projects_root, safe_cid) if callable(load_fn) else (_read_json_file(path) if path.is_file() else {})
                    raw_skills = doc.get("skills")
                    if isinstance(raw_skills, dict):
                        reordered_dict: dict[str, Any] = {}
                        remaining = dict(raw_skills)
                        for sid in order:
                            key = str(sid)
                            if key in remaining:
                                reordered_dict[key] = remaining.pop(key)
                        reordered_dict.update(remaining)
                        doc["skills"] = reordered_dict
                        doc["order"] = list(reordered_dict.keys())
                        if callable(save_fn):
                            save_fn(self.projects_root, safe_cid, doc)
                        else:
                            _atomic_write_json(path, doc)
                        return {
                            "ok": True,
                            "character_id": safe_cid,
                            "action": action,
                            "order": list(reordered_dict.keys()),
                            "skills": list(reordered_dict.values()),
                            "source": "factory.skills",
                        }
                    elif isinstance(raw_skills, list):
                        by_id = {str(s.get("skill_id")): s for s in raw_skills if isinstance(s, dict)}
                        reordered_list = [by_id.pop(str(sid)) for sid in order if str(sid) in by_id]
                        reordered_list.extend(by_id.values())
                        doc["skills"] = reordered_list
                        if callable(save_fn):
                            save_fn(self.projects_root, safe_cid, doc)
                        else:
                            _atomic_write_json(path, doc)
                        return {
                            "ok": True,
                            "character_id": safe_cid,
                            "action": action,
                            "order": [str(s.get("skill_id")) for s in reordered_list],
                            "skills": reordered_list,
                            "source": "factory.skills",
                        }
                return {"ok": True, "character_id": safe_cid, "action": action, "order": [], "skills": [], "source": "factory.skills"}
        except ImportError:
            pass

        with self._lock:
            path = self._skill_set_path(pdir)
            doc = _read_json_file(path) if path.is_file() else self._default_skill_set(safe_cid, pdir)
            raw_skills = doc.get("skills")
            if isinstance(raw_skills, dict):
                if action == "reorder":
                    order = body.get("order") or []
                    if not isinstance(order, list):
                        raise ValueError("reorder requires 'order' list of skill_id strings.")
                    reordered_dict = {}
                    remaining = dict(raw_skills)
                    for sid in order:
                        key = str(sid)
                        if key in remaining:
                            reordered_dict[key] = remaining.pop(key)
                    reordered_dict.update(remaining)
                    doc["skills"] = reordered_dict
                    doc["order"] = list(reordered_dict.keys())
                    _atomic_write_json(path, doc)
                    return {
                        "ok": True,
                        "character_id": safe_cid,
                        "action": action,
                        "order": list(reordered_dict.keys()),
                        "skills": list(reordered_dict.values()),
                        "source": "ui_fallback",
                    }
                items = list(raw_skills.values())
            else:
                items = list(raw_skills or [])

            if action == "reorder":
                order = body.get("order") or []
                if not isinstance(order, list):
                    raise ValueError("reorder requires 'order' list of skill_id strings.")
                by_id = {str(s.get("skill_id")): s for s in items if isinstance(s, dict)}
                reordered = [by_id.pop(str(sid)) for sid in order if str(sid) in by_id]
                reordered.extend(by_id.values())
                doc["skills"] = reordered
                _atomic_write_json(path, doc)
                return {"ok": True, "character_id": safe_cid, "action": action, "skills": reordered, "source": "ui_fallback"}

            raw_skill = body.get("skill") if isinstance(body.get("skill"), dict) else body
            sid = _validate_safe_id(str(body.get("skill_id") or raw_skill.get("skill_id") or ""), "skill_id")

            if action == "remove":
                new_items = [s for s in items if str(s.get("skill_id")) != sid]
                if len(new_items) == len(items):
                    raise FileNotFoundError(f"Skill '{sid}' not found.")
                doc["skills"] = new_items
                _atomic_write_json(path, doc)
                return {"ok": True, "character_id": safe_cid, "action": action, "skills": new_items, "source": "ui_fallback"}

            normalized = {
                "skill_id": sid,
                "display_name": str(raw_skill.get("display_name") or sid),
                "category": str(raw_skill.get("category") or "melee"),
                "revision": str(raw_skill.get("revision") or "rev_001"),
                "canonical_rev_hash": str(raw_skill.get("canonical_rev_hash") or self._load_project_canonical_rev(pdir)),
                "phase_ids": list(raw_skill.get("phase_ids") or []),
                "choreography": str(raw_skill.get("choreography") or ""),
                "timing": raw_skill.get("timing") if isinstance(raw_skill.get("timing"), dict) else {"windup_frames": 2, "active_frames": 2, "recovery_frames": 2, "fps": 12},
                "event_markers": list(raw_skill.get("event_markers") or []),
                "telegraph": raw_skill.get("telegraph") if isinstance(raw_skill.get("telegraph"), dict) else {"shape": "circle", "radius": 48, "debug_preview_only": True},
                "projectile": raw_skill.get("projectile") if isinstance(raw_skill.get("projectile"), dict) else {"enabled": False, "speed": 0, "arc": "straight"},
                "vfx_layers": list(raw_skill.get("vfx_layers") or []),
                "missing_art": bool(raw_skill.get("missing_art", True)),
            }

            if action == "add":
                if any(str(s.get("skill_id")) == sid for s in items):
                    raise FileExistsError(f"Skill '{sid}' already exists.")
                items.append(normalized)
            else:
                updated = False
                for i, s in enumerate(items):
                    if str(s.get("skill_id")) == sid:
                        merged = dict(s)
                        merged.update(normalized)
                        items[i] = merged
                        updated = True
                        break
                if not updated:
                    raise FileNotFoundError(f"Skill '{sid}' not found.")

            doc["skills"] = items
            _atomic_write_json(path, doc)
            return {"ok": True, "character_id": safe_cid, "action": action, "skills": items, "source": "ui_fallback"}

    def _vfx_registry_path(self, pdir: Path) -> Path:
        return pdir / "component_registry.json"

    def get_vfx_components(self, cid: str) -> dict[str, Any]:
        safe_cid, pdir = self._project_root_check(cid)
        try:
            from character_pixel.factory import vfx_components as vfx_mod  # type: ignore[attr-defined]

            list_fn = getattr(vfx_mod, "list_components", None) or getattr(vfx_mod, "list_vfx_components", None)
            if callable(list_fn):
                res = list_fn(self.projects_root, safe_cid)
                comps = res.get("components", res) if isinstance(res, dict) else (list(res) if isinstance(res, (list, tuple)) else [])
                return {
                    "ok": True,
                    "character_id": safe_cid,
                    "components": comps,
                    "BODY_VFX_ENGINE_VALIDATED": bool(res.get("BODY_VFX_ENGINE_VALIDATED", True)) if isinstance(res, dict) else True,
                    "BODY_VFX_REAL_ART_VALIDATED": bool(res.get("BODY_VFX_REAL_ART_VALIDATED", False)) if isinstance(res, dict) else False,
                    "source": "factory.vfx_components",
                }
        except ImportError:
            pass

        with self._lock:
            path = self._vfx_registry_path(pdir)
            doc = _read_json_file(path) if path.is_file() else {"schema_version": "1.0.0", "character_id": safe_cid, "components": []}
            return {
                "ok": True,
                "character_id": safe_cid,
                "components": list(doc.get("components") or []),
                "BODY_VFX_ENGINE_VALIDATED": False,
                "BODY_VFX_REAL_ART_VALIDATED": False,
                "source": "ui_fallback",
            }

    def mutate_vfx_component(self, cid: str, body: dict[str, Any]) -> dict[str, Any]:
        safe_cid, pdir = self._project_root_check(cid)
        action = str(body.get("action") or "add").strip().lower()
        if action not in ("add", "update", "remove"):
            raise ValueError("VFX action must be one of: add, update, remove.")

        try:
            from character_pixel.factory import vfx_components as vfx_mod  # type: ignore[attr-defined]

            if action == "add":
                fn = getattr(vfx_mod, "add_vfx_component", None) or getattr(vfx_mod, "add_component", None)
                if callable(fn):
                    with self._lock:
                        res = fn(self.projects_root, safe_cid, body.get("component") if isinstance(body.get("component"), dict) else body)
                    return {"ok": True, "character_id": safe_cid, "action": action, "result": res, "source": "factory.vfx_components"}
            if action == "update":
                fn = getattr(vfx_mod, "update_vfx_component", None)
                if callable(fn):
                    raw = body.get("component") if isinstance(body.get("component"), dict) else body
                    eid_arg = _validate_safe_id(str(body.get("effect_id") or raw.get("effect_id") or ""), "effect_id")
                    with self._lock:
                        res = fn(self.projects_root, safe_cid, eid_arg, raw)
                    return {"ok": True, "character_id": safe_cid, "action": action, "result": res, "source": "factory.vfx_components"}
            if action == "remove":
                fn = getattr(vfx_mod, "remove_vfx_component", None)
                if callable(fn):
                    eid_arg = _validate_safe_id(str(body.get("effect_id") or ""), "effect_id")
                    with self._lock:
                        res = fn(self.projects_root, safe_cid, eid_arg)
                    return {"ok": True, "character_id": safe_cid, "action": action, "result": res, "source": "factory.vfx_components"}
        except ImportError:
            pass

        raw_comp = body.get("component") if isinstance(body.get("component"), dict) else body
        eid = _validate_safe_id(str(body.get("effect_id") or raw_comp.get("effect_id") or ""), "effect_id")
        with self._lock:
            path = self._vfx_registry_path(pdir)
            doc = _read_json_file(path) if path.is_file() else {"schema_version": "1.0.0", "character_id": safe_cid, "components": []}
            items = list(doc.get("components") or [])

            if action == "remove":
                new_items = [c for c in items if str(c.get("effect_id")) != eid]
                if len(new_items) == len(items):
                    raise FileNotFoundError(f"VFX component '{eid}' not found.")
                doc["components"] = new_items
                _atomic_write_json(path, doc)
                return {"ok": True, "character_id": safe_cid, "action": action, "components": new_items, "source": "ui_fallback"}

            kind = str(raw_comp.get("kind") or "vfx").strip().lower()
            if kind not in ("vfx", "projectile", "trail", "impact", "telegraph"):
                raise ValueError("VFX kind must be one of: vfx, projectile, trail, impact, telegraph.")
            entry = {
                "effect_id": eid,
                "kind": kind,
                "revision": str(raw_comp.get("revision") or "rev_001"),
                "fps": float(raw_comp.get("fps", 12)),
                "frame_count": int(raw_comp.get("frame_count", 4)),
                "offset_x": int(raw_comp.get("offset_x", 0)),
                "offset_y": int(raw_comp.get("offset_y", 0)),
                "telegraph_shape": str(raw_comp.get("telegraph_shape") or "circle"),
                "telegraph_radius": max(0.0, float(raw_comp.get("telegraph_radius", 48))),
                "projectile_speed": max(0.0, float(raw_comp.get("projectile_speed", 240))),
                "projectile_arc": str(raw_comp.get("projectile_arc") or "straight"),
                "real_art_validated": False,
                "debug_preview_only": kind == "telegraph",
            }
            if action == "add":
                if any(str(c.get("effect_id")) == eid for c in items):
                    raise FileExistsError(f"VFX component '{eid}' already exists.")
                items.append(entry)
            else:
                updated = False
                for i, c in enumerate(items):
                    if str(c.get("effect_id")) == eid:
                        items[i] = entry
                        updated = True
                        break
                if not updated:
                    raise FileNotFoundError(f"VFX component '{eid}' not found.")
            doc["components"] = items
            _atomic_write_json(path, doc)
            return {"ok": True, "character_id": safe_cid, "action": action, "components": items, "source": "ui_fallback"}

    def _phase_manifest_path(self, pdir: Path) -> Path:
        return pdir / "phase_manifest.json"

    def get_phases(self, cid: str) -> dict[str, Any]:
        safe_cid, pdir = self._project_root_check(cid)
        try:
            from character_pixel.factory import phases as phases_mod  # type: ignore[attr-defined]

            list_fn = getattr(phases_mod, "list_phases", None)
            if callable(list_fn):
                res = list_fn(self.projects_root, safe_cid)
                plist = res.get("phases", res) if isinstance(res, dict) else (list(res) if isinstance(res, (list, tuple)) else [])
                return {
                    "ok": True,
                    "character_id": safe_cid,
                    "canonical_rev": self._load_project_canonical_rev(pdir),
                    "phases": plist,
                    "source": "factory.phases",
                }
        except ImportError:
            pass

        with self._lock:
            path = self._phase_manifest_path(pdir)
            doc = _read_json_file(path) if path.is_file() else {"schema_version": "1.0.0", "character_id": safe_cid, "phases": []}
            return {
                "ok": True,
                "character_id": safe_cid,
                "canonical_rev": self._load_project_canonical_rev(pdir),
                "phases": list(doc.get("phases") or []),
                "source": "ui_fallback",
            }

    def mutate_phase(self, cid: str, body: dict[str, Any]) -> dict[str, Any]:
        safe_cid, pdir = self._project_root_check(cid)
        action = str(body.get("action") or "add").strip().lower()
        if action not in ("add", "update", "remove"):
            raise ValueError("Phase action must be one of: add, update, remove.")

        try:
            from character_pixel.factory import phases as phases_mod  # type: ignore[attr-defined]

            if action == "add" and callable(getattr(phases_mod, "add_phase", None)):
                with self._lock:
                    res = phases_mod.add_phase(self.projects_root, safe_cid, body.get("phase") if isinstance(body.get("phase"), dict) else body)
                return {"ok": True, "character_id": safe_cid, "action": action, "result": res, "source": "factory.phases"}
            if action == "update" and callable(getattr(phases_mod, "update_phase", None)):
                raw = body.get("phase") if isinstance(body.get("phase"), dict) else body
                pid_arg = _validate_safe_id(str(body.get("phase_id") or raw.get("phase_id") or ""), "phase_id")
                with self._lock:
                    res = phases_mod.update_phase(self.projects_root, safe_cid, pid_arg, raw)
                return {"ok": True, "character_id": safe_cid, "action": action, "result": res, "source": "factory.phases"}
            if action == "remove" and callable(getattr(phases_mod, "remove_phase", None)):
                pid_arg = _validate_safe_id(str(body.get("phase_id") or ""), "phase_id")
                with self._lock:
                    res = phases_mod.remove_phase(self.projects_root, safe_cid, pid_arg)
                return {"ok": True, "character_id": safe_cid, "action": action, "result": res, "source": "factory.phases"}
        except ImportError:
            pass

        raw_phase = body.get("phase") if isinstance(body.get("phase"), dict) else body
        pid = _validate_safe_id(str(body.get("phase_id") or raw_phase.get("phase_id") or ""), "phase_id")
        with self._lock:
            path = self._phase_manifest_path(pdir)
            doc = _read_json_file(path) if path.is_file() else {"schema_version": "1.0.0", "character_id": safe_cid, "phases": []}
            items = list(doc.get("phases") or [])

            if action == "remove":
                new_items = [p for p in items if str(p.get("phase_id")) != pid]
                if len(new_items) == len(items):
                    raise FileNotFoundError(f"Phase '{pid}' not found.")
                doc["phases"] = new_items
                _atomic_write_json(path, doc)
                return {"ok": True, "character_id": safe_cid, "action": action, "phases": new_items, "source": "ui_fallback"}

            entry = {
                "phase_id": pid,
                "version": str(raw_phase.get("version") or "rev_001"),
                "display_name": str(raw_phase.get("display_name") or pid),
                "canonical_rev_hash": str(raw_phase.get("canonical_rev_hash") or self._load_project_canonical_rev(pdir)),
                "active_skill_ids": list(raw_phase.get("active_skill_ids") or []),
                "common_skill_ids": list(raw_phase.get("common_skill_ids") or []),
                "transition_animation_ref": str(raw_phase.get("transition_animation_ref") or ""),
                "transition_vfx_ref": str(raw_phase.get("transition_vfx_ref") or ""),
                "phase_appearance_ref": str(raw_phase.get("phase_appearance_ref") or ""),
                "next_phase_id": str(raw_phase.get("next_phase_id") or ""),
                "trigger_hint": str(raw_phase.get("trigger_hint") or ""),
            }
            if action == "add":
                if any(str(p.get("phase_id")) == pid for p in items):
                    raise FileExistsError(f"Phase '{pid}' already exists.")
                items.append(entry)
            else:
                updated = False
                for i, p in enumerate(items):
                    if str(p.get("phase_id")) == pid:
                        items[i] = entry
                        updated = True
                        break
                if not updated:
                    raise FileNotFoundError(f"Phase '{pid}' not found.")
            doc["phases"] = items
            _atomic_write_json(path, doc)
            return {"ok": True, "character_id": safe_cid, "action": action, "phases": items, "source": "ui_fallback"}

    def _collect_fallback_blockers(self, pdir: Path) -> list[str]:
        blockers: list[str] = []
        if not (pdir / "canonical").is_dir() or not any((pdir / "canonical").glob("*")):
            blockers.append("MISSING_CANONICAL_REF")
        if not self._skill_set_path(pdir).is_file():
            blockers.append("MISSING_SKILL_SET")
        if not self._vfx_registry_path(pdir).is_file():
            blockers.append("MISSING_VFX_REGISTRY")
        if not self._phase_manifest_path(pdir).is_file():
            blockers.append("MISSING_PHASE_MANIFEST")
        blockers.append("FALLBACK_EXPORTER_NOT_PRODUCTION_VERIFIED")
        return blockers

    def _call_export_fn(
        self,
        exp_fn: Any,
        safe_cid: str,
        out_dir: Path,
        *,
        allow_overwrite: bool,
        mode: str,
    ) -> Any:
        sig = inspect.signature(exp_fn)
        params = sig.parameters
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        supports_mode = has_var_kw or "mode" in params
        if mode == "production" and not supports_mode:
            err_payload: dict[str, Any] = {
                "ok": False,
                "production_ok": False,
                "mode": "production",
                "character_id": safe_cid,
                "blocker_codes": ["STRICT_PRODUCTION_MODE_UNSUPPORTED"],
                "error": "Underlying exporter does not support strict mode='production' validation.",
            }
            raise ProductionValidationError(err_payload["error"], payload=err_payload)
        kwargs: dict[str, Any] = {"allow_overwrite": allow_overwrite}
        if supports_mode:
            kwargs["mode"] = mode
        with self._lock:
            return exp_fn(self.projects_root, safe_cid, out_dir, **kwargs)

    def _handle_export_result(
        self,
        res: Any,
        *,
        safe_cid: str,
        out_dir: Path,
        mode: str,
        source: str,
        manifest_filename: str,
    ) -> dict[str, Any]:
        if isinstance(res, dict):
            blocker_codes = list(res.get("blocker_codes") or res.get("blockers") or [])
            prod_ok = res.get("production_ok")
            is_ok = bool(res.get("ok", True))
            if not is_ok or (mode == "production" and prod_ok is not True):
                err_payload: dict[str, Any] = {
                    **res,
                    "ok": False,
                    "production_ok": False,
                    "mode": res.get("mode", mode),
                    "character_id": safe_cid,
                    "blocker_codes": blocker_codes or ["PRODUCTION_VALIDATION_FAILED"],
                    "source": source,
                    "error": str(res.get("error") or "Export validation failed."),
                }
                raise ProductionValidationError(err_payload["error"], payload=err_payload)

            payload: dict[str, Any] = {
                "ok": is_ok,
                "character_id": safe_cid,
                "mode": res.get("mode", mode),
                "source": source,
                **res,
            }
            if prod_ok is not None:
                payload["production_ok"] = bool(prod_ok)
            if blocker_codes and "blocker_codes" not in payload:
                payload["blocker_codes"] = blocker_codes
            if "manifest" not in payload:
                manifest_obj: dict[str, Any] | None = None
                m_rel = res.get("manifest_path")
                candidates: list[Path] = []
                if isinstance(m_rel, str) and m_rel.strip():
                    p_cand = Path(m_rel)
                    candidates.append(p_cand if p_cand.is_absolute() else (out_dir / m_rel))
                candidates.append(out_dir / manifest_filename)
                for cand in candidates:
                    try:
                        resolved = cand.resolve()
                        if _is_within(resolved, out_dir) and resolved.is_file():
                            manifest_obj = _read_json_file(resolved)
                            break
                    except Exception:
                        continue
                if manifest_obj is None:
                    gates = res.get("gates") if isinstance(res.get("gates"), dict) else {}
                    manifest_obj = {
                        "game_integration_ready": bool(gates.get("game_integration_ready", res.get("game_integration_ready", False))),
                        "production_ready": bool(gates.get("production_ready", False)),
                    }
                payload["manifest"] = manifest_obj
            return payload
        return {"ok": True, "character_id": safe_cid, "mode": mode, "result": str(res), "source": source}

    def _safe_export_dir(self, kind: str, safe_cid: str) -> Path:
        """Return a default export directory guaranteed OUTSIDE projects_root (CP-05.2)."""
        base_root = self.projects_root.resolve().parent
        return (base_root / "outputs" / "exports" / kind / safe_cid).resolve()

    def export_unified(self, cid: str, body: dict[str, Any]) -> dict[str, Any]:
        safe_cid, pdir = self._project_root_check(cid)
        allow_overwrite = bool(body.get("allow_overwrite", body.get("overwrite", False)))
        mode = _parse_export_mode(body.get("mode", "preview"))
        out_dir = self._safe_export_dir("unified", safe_cid)

        try:
            from character_pixel.factory import unified_export as uexp_mod  # type: ignore[attr-defined]

            exp_fn = getattr(uexp_mod, "export_unified_package", None)
            if callable(exp_fn):
                try:
                    res = self._call_export_fn(exp_fn, safe_cid, out_dir, allow_overwrite=allow_overwrite, mode=mode)
                except (FileExistsError, FileNotFoundError, PathSecurityError, ProductionValidationError):
                    raise
                except Exception as exc:
                    blockers = getattr(exc, "blocker_codes", None) or getattr(exc, "blockers", None)
                    if mode == "production" and blockers is not None:
                        err_payload = {
                            "ok": False,
                            "production_ok": False,
                            "mode": "production",
                            "character_id": safe_cid,
                            "blocker_codes": list(blockers),
                            "source": "factory.unified_export",
                            "error": str(exc),
                        }
                        raise ProductionValidationError(str(exc), payload=err_payload) from exc
                    raise
                return self._handle_export_result(
                    res,
                    safe_cid=safe_cid,
                    out_dir=out_dir,
                    mode=mode,
                    source="factory.unified_export",
                    manifest_filename="unified_manifest.json",
                )
        except ImportError:
            pass

        with self._lock:
            blockers = self._collect_fallback_blockers(pdir)
            if mode == "production":
                err_payload = {
                    "ok": False,
                    "production_ok": False,
                    "mode": "production",
                    "character_id": safe_cid,
                    "blocker_codes": blockers,
                    "source": "ui_fallback",
                    "error": "Strict production export failed validation (fallback mode).",
                }
                raise ProductionValidationError(err_payload["error"], payload=err_payload)
            if out_dir.exists() and not allow_overwrite:
                raise FileExistsError(f"Unified export for '{safe_cid}' already exists (set allow_overwrite=true to replace).")
            out_dir.mkdir(parents=True, exist_ok=True)
            skills_doc = _read_json_file(self._skill_set_path(pdir)) if self._skill_set_path(pdir).is_file() else self._default_skill_set(safe_cid, pdir)
            vfx_doc = _read_json_file(self._vfx_registry_path(pdir)) if self._vfx_registry_path(pdir).is_file() else {"components": []}
            phases_doc = _read_json_file(self._phase_manifest_path(pdir)) if self._phase_manifest_path(pdir).is_file() else {"phases": []}
            manifest = {
                "schema_version": "1.0.0",
                "character_id": safe_cid,
                "mode": "preview",
                "canonical_rev": self._load_project_canonical_rev(pdir),
                "skills_count": len(skills_doc.get("skills") or []),
                "vfx_components_count": len(vfx_doc.get("components") or []),
                "phases_count": len(phases_doc.get("phases") or []),
                "game_integration_ready": False,
                "production_ready": False,
                "snapshot_mode": "raw_snapshot_only",
            }
            _atomic_write_json(out_dir / "unified_manifest.json", manifest)
            return {
                "ok": True,
                "character_id": safe_cid,
                "mode": "preview",
                "production_ok": False,
                "blocker_codes": blockers,
                "out_dir": _to_rel_posix(out_dir, self.projects_root.resolve().parent),
                "manifest": manifest,
                "source": "ui_fallback",
            }

    def export_runtime(self, cid: str, body: dict[str, Any]) -> dict[str, Any]:
        safe_cid, pdir = self._project_root_check(cid)
        allow_overwrite = bool(body.get("allow_overwrite", body.get("overwrite", False)))
        mode = _parse_export_mode(body.get("mode", "preview"))
        out_dir = self._safe_export_dir("runtime", safe_cid)

        try:
            exp_fn = None
            try:
                from character_pixel.factory import runtime_export as rexp_mod  # type: ignore[attr-defined]

                exp_fn = getattr(rexp_mod, "export_minimal_runtime_package", None)
            except ImportError:
                exp_fn = None
            if exp_fn is None:
                from character_pixel import factory as factory_mod  # type: ignore[attr-defined]

                exp_fn = getattr(factory_mod, "export_minimal_runtime_package", None)
            if callable(exp_fn):
                try:
                    res = self._call_export_fn(exp_fn, safe_cid, out_dir, allow_overwrite=allow_overwrite, mode=mode)
                except (FileExistsError, FileNotFoundError, PathSecurityError, ProductionValidationError):
                    raise
                except Exception as exc:
                    details = getattr(exc, "details", None)
                    blockers = (
                        getattr(exc, "blocker_codes", None)
                        or getattr(exc, "blockers", None)
                        or (details.get("blocker_codes") if isinstance(details, dict) else None)
                    )
                    if mode == "production" and blockers is not None:
                        err_payload = {
                            "ok": False,
                            "production_ok": False,
                            "mode": "production",
                            "badge": "BLOCKED",
                            "character_id": safe_cid,
                            "blocker_codes": list(blockers),
                            "source": "factory.runtime_export",
                            "error": str(exc),
                        }
                        raise ProductionValidationError(str(exc), payload=err_payload) from exc
                    raise
                return self._handle_export_result(
                    res,
                    safe_cid=safe_cid,
                    out_dir=out_dir,
                    mode=mode,
                    source="factory.runtime_export",
                    manifest_filename="runtime_manifest.json",
                )
        except ImportError:
            pass

        with self._lock:
            blockers = self._collect_fallback_blockers(pdir)
            if mode == "production":
                err_payload = {
                    "ok": False,
                    "production_ok": False,
                    "mode": "production",
                    "character_id": safe_cid,
                    "blocker_codes": blockers,
                    "source": "ui_fallback",
                    "error": "Strict production runtime export failed validation (fallback mode).",
                }
                raise ProductionValidationError(err_payload["error"], payload=err_payload)
            if out_dir.exists() and not allow_overwrite:
                raise FileExistsError(f"Runtime export for '{safe_cid}' already exists (set allow_overwrite=true to replace).")
            out_dir.mkdir(parents=True, exist_ok=True)
            manifest = {
                "schema_version": "1.0.0",
                "package_type": "minimal_runtime",
                "character_id": safe_cid,
                "mode": "preview",
                "canonical_rev": self._load_project_canonical_rev(pdir),
                "game_integration_ready": False,
                "production_ready": False,
            }
            _atomic_write_json(out_dir / "runtime_manifest.json", manifest)
            return {
                "ok": True,
                "character_id": safe_cid,
                "mode": "preview",
                "production_ok": False,
                "blocker_codes": blockers,
                "out_dir": _to_rel_posix(out_dir, self.projects_root.resolve().parent),
                "manifest": manifest,
                "source": "ui_fallback",
            }

    # ---- CP-05.2 / CP-05.2.1: Skill/VFX/Phase normalization & runtime-only playback verification ----

    def normalize_skill(self, cid: str, body: dict[str, Any]) -> dict[str, Any]:
        safe_cid, pdir = self._project_root_check(cid)
        skill_id_raw = body.get("skill_id")
        if skill_id_raw is None or not str(skill_id_raw).strip():
            raise ValueError("skill_id is required.")
        skill_id = _validate_safe_id(str(skill_id_raw), "skill_id")

        kwargs: dict[str, Any] = {}
        if body.get("source_path") is not None and str(body.get("source_path")).strip():
            allowed_src_roots = [pdir, self.projects_root, self.project_root / "outputs"]
            src_resolved = _resolve_confined(
                str(body["source_path"]).strip(),
                allowed_src_roots,
                allowed_extensions=frozenset({".png", ".jpg", ".jpeg", ".webp"}),
            )
            kwargs["source_path"] = src_resolved
        if body.get("grid") is not None:
            kwargs["grid"] = body["grid"]
        if body.get("fps") is not None:
            kwargs["fps"] = float(body["fps"])
        if body.get("phase_id") is not None and str(body.get("phase_id")).strip():
            kwargs["phase_id"] = _validate_safe_id(str(body["phase_id"]), "phase_id")
        if body.get("loop") is not None:
            kwargs["loop"] = bool(body["loop"])
        if body.get("hold") is not None:
            kwargs["hold"] = bool(body["hold"])
        if body.get("key_color") is not None and str(body.get("key_color")).strip():
            kc = str(body["key_color"]).strip()
            if not HEX_COLOR_RE.match(kc):
                raise ValueError("key_color must be #RRGGBB hex.")
            kwargs["key_color"] = kc

        try:
            from character_pixel import factory as factory_mod  # type: ignore[attr-defined]

            norm_fn = getattr(factory_mod, "normalize_skill_body_sheet", None)
            if callable(norm_fn):
                with self._lock:
                    res = norm_fn(self.projects_root, safe_cid, skill_id, **kwargs)
                payload = res if isinstance(res, dict) else {"ok": True, "skill_id": skill_id, "result": res}
                return {
                    **payload,
                    "ok": bool(payload.get("ok", True)),
                    "character_id": payload.get("character_id", safe_cid),
                    "skill_id": payload.get("skill_id", skill_id),
                    "source": "factory.normalize_skill_body_sheet",
                }
        except ImportError:
            pass

        return {
            "ok": False,
            "character_id": safe_cid,
            "skill_id": skill_id,
            "blocker_codes": ["SKILL_PLAYBACK_EMPTY"],
            "error": "factory.normalize_skill_body_sheet is not available (fallback mode).",
            "source": "ui_fallback",
        }

    def normalize_vfx(self, cid: str, body: dict[str, Any]) -> dict[str, Any]:
        safe_cid, pdir = self._project_root_check(cid)
        effect_id_raw = body.get("effect_id")
        effect_ids: list[str] = []
        if effect_id_raw is not None and str(effect_id_raw).strip():
            effect_ids = [_validate_safe_id(str(effect_id_raw), "effect_id")]

        kwargs: dict[str, Any] = {}
        if body.get("grid") is not None:
            kwargs["grid"] = body["grid"]
        if body.get("boxes") is not None:
            kwargs["boxes"] = body["boxes"]
        if body.get("key_color") is not None and str(body.get("key_color")).strip():
            kc = str(body["key_color"]).strip()
            if not HEX_COLOR_RE.match(kc):
                raise ValueError("key_color must be #RRGGBB hex.")
            kwargs["key_color"] = kc
        if body.get("tolerance") is not None:
            kwargs["tolerance"] = int(body["tolerance"])
        if body.get("chroma_margin") is not None:
            kwargs["chroma_margin"] = int(body["chroma_margin"])
        if body.get("allow_empty_frames") is not None:
            kwargs["allow_empty_frames"] = bool(body["allow_empty_frames"])
        if body.get("check_key_conflict") is not None:
            kwargs["check_key_conflict"] = bool(body["check_key_conflict"])

        try:
            from character_pixel import factory as factory_mod  # type: ignore[attr-defined]

            norm_fn = getattr(factory_mod, "normalize_component_sheet", None)
            if callable(norm_fn):
                if not effect_ids:
                    reg = self.get_vfx_components(safe_cid)
                    effect_ids = [
                        str(c.get("effect_id"))
                        for c in (reg.get("components") or [])
                        if isinstance(c, dict) and c.get("effect_id")
                    ]
                results: list[dict[str, Any]] = []
                with self._lock:
                    for eid in effect_ids:
                        res = norm_fn(self.projects_root, safe_cid, eid, **kwargs)
                        results.append(res if isinstance(res, dict) else {"ok": True, "effect_id": eid, "result": res})
                all_ok = all(bool(r.get("ok", True)) for r in results)
                return {
                    "ok": all_ok,
                    "character_id": safe_cid,
                    "normalized_count": len(results),
                    "results": results,
                    "source": "factory.normalize_component_sheet",
                }
        except ImportError:
            pass

        return {
            "ok": False,
            "character_id": safe_cid,
            "normalized_count": 0,
            "results": [],
            "blocker_codes": ["VFX_NOT_NORMALIZED"],
            "error": "factory.normalize_component_sheet is not available (fallback mode).",
            "source": "ui_fallback",
        }

    def normalize_phases(self, cid: str, body: dict[str, Any]) -> dict[str, Any]:
        safe_cid, pdir = self._project_root_check(cid)
        phase_id_raw = body.get("phase_id")
        phase_ids: list[str] = []
        if phase_id_raw is not None and str(phase_id_raw).strip():
            phase_ids = [_validate_safe_id(str(phase_id_raw), "phase_id")]

        kwargs: dict[str, Any] = {}
        if body.get("sheet_kind") is not None and str(body.get("sheet_kind")).strip():
            kwargs["sheet_kind"] = str(body["sheet_kind"]).strip()
        if body.get("source_path") is not None and str(body.get("source_path")).strip():
            allowed_src_roots = [pdir, self.projects_root, self.project_root / "outputs"]
            src_resolved = _resolve_confined(
                str(body["source_path"]).strip(),
                allowed_src_roots,
                allowed_extensions=frozenset({".png", ".jpg", ".jpeg", ".webp"}),
            )
            kwargs["source_path"] = src_resolved
        if body.get("grid") is not None:
            kwargs["grid"] = body["grid"]
        if body.get("key_color") is not None and str(body.get("key_color")).strip():
            kc = str(body["key_color"]).strip()
            if not HEX_COLOR_RE.match(kc):
                raise ValueError("key_color must be #RRGGBB hex.")
            kwargs["key_color"] = kc
        if body.get("fps") is not None:
            kwargs["fps"] = float(body["fps"])

        try:
            from character_pixel import factory as factory_mod  # type: ignore[attr-defined]

            norm_fn = getattr(factory_mod, "normalize_phase_sheet", None)
            if callable(norm_fn):
                if not phase_ids:
                    pdoc = self.get_phases(safe_cid)
                    phase_ids = [
                        str(p.get("phase_id"))
                        for p in (pdoc.get("phases") or [])
                        if isinstance(p, dict) and p.get("phase_id")
                    ]
                results: list[dict[str, Any]] = []
                with self._lock:
                    for pid in phase_ids:
                        res = norm_fn(self.projects_root, safe_cid, pid, **kwargs)
                        results.append(res if isinstance(res, dict) else {"ok": True, "phase_id": pid, "result": res})
                all_ok = all(bool(r.get("ok", True)) for r in results)
                return {
                    "ok": all_ok,
                    "character_id": safe_cid,
                    "normalized_count": len(results),
                    "results": results,
                    "source": "factory.normalize_phase_sheet",
                }
        except ImportError:
            pass

        return {
            "ok": False,
            "character_id": safe_cid,
            "normalized_count": 0,
            "results": [],
            "blocker_codes": ["PHASE_CLIPS_INCOMPLETE"],
            "error": "factory.normalize_phase_sheet is not available (fallback mode).",
            "source": "ui_fallback",
        }

    def verify_runtime(self, cid: str, body: dict[str, Any]) -> dict[str, Any]:
        safe_cid, pdir = self._project_root_check(cid)
        raw_target = body.get("runtime_path") or body.get("path")
        if raw_target is not None and str(raw_target).strip():
            raw_str = str(raw_target).strip()
            allowed_rt_roots = [self.projects_root.resolve().parent / "outputs", self.projects_root, self.project_root / "outputs"]
            decoded = urllib.parse.unquote(raw_str)
            if not decoded or "\x00" in decoded or "\\" in decoded or re.match(r"^[A-Za-z]:", decoded):
                raise PathSecurityError("Invalid runtime path syntax.")
            clean_rel = _validate_raw_rel_path(decoded)
            if not clean_rel:
                raise PathSecurityError("Empty runtime path.")
            target_path: Path | None = None
            for root in allowed_rt_roots:
                root_res = root.resolve()
                cand = (root_res / clean_rel).resolve()
                if not _is_within(cand, root_res):
                    raise PathSecurityError("Runtime path escapes allowed directories.")
                if cand.is_dir() or (cand.is_file() and cand.suffix.lower() == ".zip"):
                    target_path = cand
                    break
            if target_path is None:
                raise FileNotFoundError(f"Runtime package not found: {clean_rel}")
        else:
            target_path = self._safe_export_dir("runtime", safe_cid)
            if not target_path.exists():
                raise FileNotFoundError(f"Runtime package not found for '{safe_cid}' (export runtime first).")

        max_ratio = float(body.get("max_opaque_key_ratio", 0.02))
        if not (0.0 <= max_ratio <= 1.0):
            raise ValueError("max_opaque_key_ratio must be within [0.0, 1.0].")

        try:
            from character_pixel import factory as factory_mod  # type: ignore[attr-defined]

            verify_fn = getattr(factory_mod, "verify_runtime_only_playback", None)
            if callable(verify_fn):
                res = verify_fn(target_path, max_opaque_key_ratio=max_ratio)
                if isinstance(res, dict):
                    blocker_codes = list(res.get("blocker_codes") or res.get("blockers") or [])
                    raw_sfc = res.get("source_frame_coverage")
                    sfc_dict = raw_sfc if isinstance(raw_sfc, dict) else None
                    coverage_fields = {
                        "skills_expected": int(res.get("skills_expected", 0) or 0),
                        "skills_rendered": int(res.get("skills_rendered", 0) or 0),
                        "phase_variants_expected": int(res.get("phase_variants_expected", 0) or 0),
                        "phase_variants_rendered": int(res.get("phase_variants_rendered", 0) or 0),
                        "layers_expected": int(res.get("layers_expected", 0) or 0),
                        "layers_rendered": int(res.get("layers_rendered", 0) or 0),
                        "timeline_samples_expected": int(res.get("timeline_samples_expected", 0) or 0),
                        "timeline_samples_rendered": int(res.get("timeline_samples_rendered", 0) or 0),
                        "composites_checked": int(res.get("composites_checked", 0) or 0),
                        "events_checked": int(res.get("events_checked", 0) or 0),
                        "missing_or_skipped": list(res.get("missing_or_skipped") or []),
                        "timebase_unit": res.get("timebase_unit") if "timebase_unit" in res else "rational_ms",
                        "source_frame_coverage": sfc_dict,
                        "logical_samples_total": int(
                            res.get("logical_samples_total", res.get("timeline_samples_rendered", 0)) or 0
                        ),
                        "encoded_gif_frames_total": (
                            int(res["encoded_gif_frames_total"])
                            if res.get("encoded_gif_frames_total") is not None
                            else None
                        ),
                        "preview_timing_note": str(
                            res.get("preview_timing_note")
                            or "Pre-rendered GIF preview frames are quantized to 10ms delays; offline exact rational verification (rational_ms) is authoritative."
                        ),
                        "anchor_overlays": list(res.get("anchor_overlays") or []),
                        "scale_comparison_strips": list(res.get("scale_comparison_strips") or []),
                        "per_skill_results": list(res.get("per_skill_results") or []),
                    }
                    # Fail-closed guard: 12 skills / 0 composites, incomplete counts, or missing source frames can never look green.
                    skills_exp = coverage_fields["skills_expected"]
                    body_missing_total = int((sfc_dict or {}).get("body_missing_total", 0) or 0)
                    vfx_missing_total = int((sfc_dict or {}).get("vfx_missing_total", 0) or 0)
                    sfc_failed = sfc_dict is not None and (
                        sfc_dict.get("ok") is False or body_missing_total > 0 or vfx_missing_total > 0
                    )
                    if body_missing_total > 0 and "BODY_FRAME_COVERAGE_INCOMPLETE" not in blocker_codes:
                        blocker_codes.append("BODY_FRAME_COVERAGE_INCOMPLETE")
                    if vfx_missing_total > 0 and "VFX_FRAME_COVERAGE_INCOMPLETE" not in blocker_codes:
                        blocker_codes.append("VFX_FRAME_COVERAGE_INCOMPLETE")
                    if skills_exp > 0:
                        if coverage_fields["composites_checked"] == 0 and "SKILL_PLAYBACK_EMPTY" not in blocker_codes:
                            blocker_codes.append("SKILL_PLAYBACK_EMPTY")
                        if (
                            coverage_fields["skills_rendered"] < skills_exp
                            or coverage_fields["phase_variants_rendered"] < coverage_fields["phase_variants_expected"]
                            or coverage_fields["timeline_samples_rendered"] < coverage_fields["timeline_samples_expected"]
                        ) and "SKILL_COVERAGE_INCOMPLETE" not in blocker_codes:
                            blocker_codes.append("SKILL_COVERAGE_INCOMPLETE")

                    prod_ok = res.get("production_ok")
                    is_ok = bool(res.get("ok", True))
                    has_coverage_failure = sfc_failed or (
                        skills_exp > 0
                        and (
                            coverage_fields["composites_checked"] == 0
                            or coverage_fields["skills_rendered"] < skills_exp
                            or coverage_fields["phase_variants_rendered"] < coverage_fields["phase_variants_expected"]
                            or coverage_fields["timeline_samples_rendered"] < coverage_fields["timeline_samples_expected"]
                        )
                    )
                    if not is_ok or prod_ok is False or has_coverage_failure:
                        err_payload: dict[str, Any] = {
                            **res,
                            **coverage_fields,
                            "ok": False,
                            "production_ok": False,
                            "badge": "BLOCKED",
                            "character_id": res.get("character_id", safe_cid),
                            "blocker_codes": blocker_codes or ["RUNTIME_PLAYBACK_FAILED"],
                            "source": "factory.verify_runtime_only_playback",
                            "error": str(
                                res.get("error")
                                or (
                                    "Runtime playback coverage empty or incomplete."
                                    if has_coverage_failure
                                    else "Runtime-only playback verification failed."
                                )
                            ),
                        }
                        raise ProductionValidationError(err_payload["error"], payload=err_payload)
                    return {
                        **res,
                        **coverage_fields,
                        "ok": True,
                        "production_ok": bool(prod_ok) if prod_ok is not None else True,
                        "character_id": res.get("character_id", safe_cid),
                        "blocker_codes": blocker_codes,
                        "source": "factory.verify_runtime_only_playback",
                    }
                return {
                    "ok": True,
                    "production_ok": True,
                    "character_id": safe_cid,
                    "result": str(res),
                    "skills_expected": 0,
                    "skills_rendered": 0,
                    "phase_variants_expected": 0,
                    "phase_variants_rendered": 0,
                    "layers_expected": 0,
                    "layers_rendered": 0,
                    "timeline_samples_expected": 0,
                    "timeline_samples_rendered": 0,
                    "composites_checked": 0,
                    "events_checked": 0,
                    "missing_or_skipped": [],
                    "timebase_unit": "rational_ms",
                    "source_frame_coverage": None,
                    "logical_samples_total": 0,
                    "encoded_gif_frames_total": None,
                    "preview_timing_note": "Pre-rendered GIF preview frames are quantized to 10ms delays; offline exact rational verification (rational_ms) is authoritative.",
                    "anchor_overlays": [],
                    "scale_comparison_strips": [],
                    "per_skill_results": [],
                    "blocker_codes": [],
                    "source": "factory.verify_runtime_only_playback",
                }
        except ImportError:
            pass

        err_payload = {
            "ok": False,
            "production_ok": False,
            "character_id": safe_cid,
            "skills_expected": 0,
            "skills_rendered": 0,
            "phase_variants_expected": 0,
            "phase_variants_rendered": 0,
            "layers_expected": 0,
            "layers_rendered": 0,
            "timeline_samples_expected": 0,
            "timeline_samples_rendered": 0,
            "composites_checked": 0,
            "events_checked": 0,
            "missing_or_skipped": [],
            "timebase_unit": "rational_ms",
            "source_frame_coverage": None,
            "logical_samples_total": 0,
            "encoded_gif_frames_total": None,
            "preview_timing_note": "Pre-rendered GIF preview frames are quantized to 10ms delays; offline exact rational verification (rational_ms) is authoritative.",
            "anchor_overlays": [],
            "scale_comparison_strips": [],
            "per_skill_results": [],
            "blocker_codes": ["FALLBACK_EXPORTER_NOT_PRODUCTION_VERIFIED"],
            "source": "ui_fallback",
            "error": "factory.verify_runtime_only_playback is not available (fallback mode).",
        }
        raise ProductionValidationError(err_payload["error"], payload=err_payload)


def _make_handler(state: PreviewState) -> type[BaseHTTPRequestHandler]:
    class PreviewHandler(BaseHTTPRequestHandler):
        server_version = "CharacterPixelFactoryUI/0.2"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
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

        def _send_coded_error(self, exc: Exception) -> bool:
            code = str(getattr(exc, "code", "") or "").strip().upper()
            if not code:
                return False
            status = _factory_error_http_status(code)
            payload: dict[str, Any] = {"error": str(exc), "code": code}
            blockers = getattr(exc, "blocker_codes", None) or getattr(exc, "blockers", None)
            if blockers is not None:
                payload["blocker_codes"] = list(blockers)
            self._send_json(status, payload)
            return True

        def _validate_write_origin(self) -> tuple[bool, str]:
            host_hdr = self.headers.get("Host", "")
            if host_hdr and not _is_loopback_host(host_hdr):
                return False, "Forbidden Host header (loopback only)."
            origin_hdr = self.headers.get("Origin", "")
            if origin_hdr:
                try:
                    parsed_origin = urllib.parse.urlsplit(origin_hdr)
                except ValueError:
                    return False, "Invalid Origin header."
                if parsed_origin.scheme not in ("http", "https"):
                    return False, "Forbidden Origin scheme."
                if not _is_loopback_host(parsed_origin.netloc):
                    return False, "Cross-origin POST rejected (loopback Origin required)."
            return True, ""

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
            host_hdr = self.headers.get("Host", "")
            if host_hdr and not _is_loopback_host(host_hdr):
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden Host header (loopback only)."})
                return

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
                        "factory_ui": True,
                        "capabilities": _get_worker_capabilities(),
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

            if route == "/api/roles":
                self._send_json(HTTPStatus.OK, {"roles": _get_role_presets()})
                return

            if route == "/api/worker/status":
                proj = (params.get("project") or params.get("character_id") or [None])[0]
                try:
                    self._send_json(HTTPStatus.OK, state.get_worker_status(proj))
                except PathSecurityError as exc:
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc)})
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if route == "/api/profiles":
                self._send_json(
                    HTTPStatus.OK,
                    {"profiles": _load_profiles(state.project_root), "default_states": DEFAULT_LEGACY_STATES},
                )
                return

            if route == "/api/projects":
                q = (params.get("q") or [""])[0]
                tier = (params.get("tier") or [""])[0]
                status = (params.get("status") or [""])[0]
                profile = (params.get("profile") or [""])[0]
                projects = state.list_projects(query=q, tier=tier, status=status, profile=profile)
                self._send_json(HTTPStatus.OK, {"projects": projects, "count": len(projects)})
                return

            m_proj = PROJECT_ROUTE_RE.match(route)
            if m_proj:
                cid = urllib.parse.unquote(m_proj.group(1))
                sub = (m_proj.group(2) or "").rstrip("/")
                try:
                    if not sub:
                        self._send_json(HTTPStatus.OK, state.get_project_detail(cid))
                        return
                    if sub == "skills":
                        self._send_json(HTTPStatus.OK, state.get_skills(cid))
                        return
                    if sub == "vfx":
                        self._send_json(HTTPStatus.OK, state.get_vfx_components(cid))
                        return
                    if sub == "phases":
                        self._send_json(HTTPStatus.OK, state.get_phases(cid))
                        return
                except PathSecurityError as exc:
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc)})
                    return
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                except FileNotFoundError:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Project '{cid}' not found."})
                    return

            if route == "/api/batch":
                self._send_json(HTTPStatus.OK, state.get_batch_status())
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
                scope = (params.get("scope") or [""])[0]
                if scope == "projects":
                    roots = [state.projects_root]
                else:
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
            ok_origin, origin_err = self._validate_write_origin()
            if not ok_origin:
                self._send_json(HTTPStatus.FORBIDDEN, {"error": origin_err})
                return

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

            if route == "/api/projects":
                try:
                    detail = state.create_project(body)
                except FileExistsError as exc:
                    self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})
                    return
                except PathSecurityError as exc:
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc)})
                    return
                except (UploadValidationError, ValueError) as exc:
                    if not self._send_coded_error(exc):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                except Exception as exc:
                    if not self._send_coded_error(exc):
                        raise
                    return
                self._send_json(HTTPStatus.CREATED, detail)
                return

            if route == "/api/batch/action":
                try:
                    res = state.batch_action(body)
                except PathSecurityError as exc:
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc)})
                    return
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                self._send_json(HTTPStatus.OK, res)
                return

            if route == "/api/worker/reconcile":
                try:
                    res = state.reconcile_worker(body)
                except FileNotFoundError as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                    return
                except PathSecurityError as exc:
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc)})
                    return
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                self._send_json(HTTPStatus.OK, res)
                return

            if route == "/api/projects/bundle/import":
                try:
                    res = state.import_portable_bundle(body)
                except FileExistsError as exc:
                    self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})
                    return
                except FileNotFoundError as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                    return
                except PathSecurityError as exc:
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc)})
                    return
                except ValueError as exc:
                    if not self._send_coded_error(exc):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                except Exception as exc:
                    if not self._send_coded_error(exc):
                        raise
                    return
                self._send_json(HTTPStatus.OK, res)
                return

            m_proj = PROJECT_ROUTE_RE.match(route)
            if m_proj and m_proj.group(2):
                cid = urllib.parse.unquote(m_proj.group(1))
                sub = m_proj.group(2).rstrip("/")
                try:
                    if sub == "canonical/upload":
                        self._send_json(HTTPStatus.OK, state.upload_canonical(cid, body))
                        return
                    if sub == "canonical/review":
                        self._send_json(HTTPStatus.OK, state.review_canonical(cid, body))
                        return
                    if sub == "jobs/generate":
                        self._send_json(HTTPStatus.OK, state.generate_jobs(cid, body))
                        return
                    if sub == "jobs/action":
                        self._send_json(HTTPStatus.OK, state.job_action(cid, body))
                        return
                    if sub == "raw/upload":
                        self._send_json(HTTPStatus.OK, state.upload_raw_sheet(cid, body))
                        return
                    if sub == "build":
                        self._send_json(HTTPStatus.OK, state.build_project(cid, body))
                        return
                    if sub == "bundle/export":
                        self._send_json(HTTPStatus.OK, state.export_portable_bundle(cid, body))
                        return
                    if sub == "skills":
                        self._send_json(HTTPStatus.OK, state.mutate_skills(cid, body))
                        return
                    if sub == "skills/propose":
                        self._send_json(HTTPStatus.OK, state.propose_skills(cid, body))
                        return
                    if sub == "skills/normalize":
                        res = state.normalize_skill(cid, body)
                        status = HTTPStatus.OK if res.get("ok", True) else HTTPStatus.UNPROCESSABLE_ENTITY
                        self._send_json(status, res)
                        return
                    if sub == "vfx":
                        self._send_json(HTTPStatus.OK, state.mutate_vfx_component(cid, body))
                        return
                    if sub == "vfx/normalize":
                        res = state.normalize_vfx(cid, body)
                        status = HTTPStatus.OK if res.get("ok", True) else HTTPStatus.UNPROCESSABLE_ENTITY
                        self._send_json(status, res)
                        return
                    if sub == "phases":
                        self._send_json(HTTPStatus.OK, state.mutate_phase(cid, body))
                        return
                    if sub == "phases/normalize":
                        res = state.normalize_phases(cid, body)
                        status = HTTPStatus.OK if res.get("ok", True) else HTTPStatus.UNPROCESSABLE_ENTITY
                        self._send_json(status, res)
                        return
                    if sub == "export/unified":
                        self._send_json(HTTPStatus.OK, state.export_unified(cid, body))
                        return
                    if sub == "export/runtime":
                        self._send_json(HTTPStatus.OK, state.export_runtime(cid, body))
                        return
                    if sub == "export/verify-runtime":
                        self._send_json(HTTPStatus.OK, state.verify_runtime(cid, body))
                        return
                except ProductionValidationError as exc:
                    self._send_json(HTTPStatus.UNPROCESSABLE_ENTITY, exc.payload)
                    return
                except FileExistsError as exc:
                    self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})
                    return
                except FileNotFoundError as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                    return
                except PathSecurityError as exc:
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc)})
                    return
                except (UploadValidationError, ValueError) as exc:
                    if not self._send_coded_error(exc):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                except Exception as exc:
                    if not self._send_coded_error(exc):
                        raise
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
    projects_root: Path | None = None,
) -> ThreadingHTTPServer:
    """Create a configured ThreadingHTTPServer without starting its loop.

    Pass port=0 to bind an ephemeral localhost port for automated tests.
    """
    project_root = _find_project_root(bundle_dir)
    state = PreviewState(
        project_root=project_root,
        explicit_bundle=bundle_dir,
        projects_root=projects_root,
    )
    handler_cls = _make_handler(state)
    httpd = ThreadingHTTPServer((host, port), handler_cls)
    httpd.daemon_threads = True
    return httpd


def serve_preview(
    bundle_dir: Path | None = None,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = False,
    projects_root: Path | None = None,
) -> None:
    """Start the local authoring preview & Character Factory UI server."""
    httpd = create_server(bundle_dir=bundle_dir, host=host, port=port, projects_root=projects_root)
    bound_host, bound_port = httpd.server_address[:2]
    url = f"http://{bound_host}:{bound_port}/"
    print(f"Character-Pixel Factory UI running at {url} (Ctrl+C to stop)")
    if open_browser:
        threading.Timer(0.25, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
