"""Independent serialized runtime contract consumer for APL-compatible engines.

Strictly decoupled from ``character_pixel.factory``: reads ONLY serialized JSON
metadata and RGBA PNG atlas files from an extracted runtime directory or ZIP.
Never recomputes ``body_transform`` or ``executable_timing`` from pixels, never
falls back to ``design_intent_timing`` or ``phase_1``, and never mutates input.

CLI usage:
    python -m character_pixel.integrations.apl.runtime_consumer <zip_or_dir> --json
"""

from __future__ import annotations

import argparse
from collections import Counter
from fractions import Fraction
import hashlib
import json
import math
from pathlib import Path, PurePosixPath
import re
import sys
import tempfile
from typing import Any
import zipfile

from PIL import Image, UnidentifiedImageError

EXPECTED_SCHEMA_VERSION = "1.0.0"
EXPECTED_PACKAGE_KIND = "minimal_runtime"
EXPECTED_PLAYBACK_CONTRACT_VERSION = "1.2.0"
EXPECTED_TIMEBASE_UNIT = "rational_ms"

MAX_TIMELINE_SAMPLES = 4096
MAX_ATLAS_DIMENSION = 1024
MAX_PLAYBACK_FPS = 1000
MAX_TIMELINE_DURATION_MS = 600_000
MAX_ZIP_ENTRIES = 10_000
MAX_ZIP_ENTRY_BYTES = 100 * 1024 * 1024
MAX_ZIP_TOTAL_BYTES = 512 * 1024 * 1024
MAX_ZIP_COMPRESSION_RATIO = 200.0

NUMERIC_MIRROR_TOLERANCE_MS = Fraction(1, 100_000)
NUMERIC_FPS_TOLERANCE = Fraction(1, 10_000)
_THOUSAND = Fraction(1000, 1)

SUPPORTED_VFX_ANCHORS: frozenset[str] = frozenset(
    {
        "body_center",
        "ground",
        "hand_weapon",
        "weapon_tip",
        "projectile_origin",
    }
)
VFX_ANCHOR_ALIASES: dict[str, str] = {
    "root": "ground",
    "center": "body_center",
}
_COORD_REQUIRED_ANCHORS: frozenset[str] = frozenset(
    {"hand_weapon", "weapon_tip", "projectile_origin"}
)
SUPPORTED_COORDINATE_SPACES: frozenset[str] = frozenset(
    {"native", "logical", "normalized"}
)
SUPPORTED_FACINGS: frozenset[str] = frozenset({"right", "left", "front", "back"})
_BEHIND_LAYER_NAMES: frozenset[str] = frozenset(
    {"behind", "background", "back", "under", "ground_fx"}
)
_WINDOWS_RESERVED_RE = re.compile(
    r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\..*)?$", re.IGNORECASE
)
_AUTHORING_PATH_RE = re.compile(
    r"(^|/)(raw|inputs|canonical|builds|reviews)(/|$)|"
    r"/rev_[0-9]{3,}/|"
    r"^[A-Za-z]:|"
    r"^/|"
    r"(^|/)\.\.(/|$)"
)
_PHASE_PATH_RE = re.compile(r"^phases/([^/]+)/")
_RATIONAL_RE = re.compile(r"^[+-]?\d+(?:/[+-]?\d+)?$")
_DEFAULT_SPEEDS: tuple[Fraction, ...] = (
    Fraction(1, 2),
    Fraction(1, 1),
    Fraction(2, 1),
    Fraction(4, 1),
)


class _ConsumerError(Exception):
    """Internal fail-closed validation error carrying a canonical blocker code."""

    def __init__(self, code: str, section: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.section = section
        self.message = message


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _format_fraction(q: Fraction) -> str:
    return f"{q.numerator}/{q.denominator}"


def _parse_rational(
    value: Any,
    *,
    field_name: str,
    code: str = "TIMING_CONTRACT_CONFLICT",
    section: str = "timing",
    allow_zero: bool = True,
    allow_negative: bool = False,
) -> Fraction:
    if isinstance(value, bool) or value is None:
        raise _ConsumerError(code, section, f"{field_name} must be a rational string or finite number, got {value!r}")
    q: Fraction
    if isinstance(value, int):
        q = Fraction(value, 1)
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise _ConsumerError(code, section, f"{field_name} must be finite, got {value!r}")
        q = Fraction(str(value))
    elif isinstance(value, str):
        raw = value.strip()
        if not raw or raw.lower() in {"nan", "inf", "+inf", "-inf", "infinity", "+infinity", "-infinity"}:
            raise _ConsumerError(code, section, f"{field_name} must be a finite rational, got {value!r}")
        if "/" in raw:
            if not _RATIONAL_RE.match(raw):
                raise _ConsumerError(code, section, f"{field_name} malformed rational string: {value!r}")
            num_s, den_s = raw.split("/", 1)
            den = int(den_s)
            if den == 0:
                raise _ConsumerError(code, section, f"{field_name} has zero denominator: {value!r}")
            q = Fraction(int(num_s), den)
        else:
            try:
                q = Fraction(raw)
            except (ValueError, ZeroDivisionError) as exc:
                raise _ConsumerError(code, section, f"{field_name} invalid rational {value!r}: {exc}") from exc
    else:
        raise _ConsumerError(code, section, f"{field_name} unsupported type {type(value).__name__}")
    if not allow_negative and q < 0:
        raise _ConsumerError(code, section, f"{field_name} must be >= 0, got {value!r}")
    if not allow_zero and q == 0:
        raise _ConsumerError(code, section, f"{field_name} must be > 0, got {value!r}")
    return q


def _check_numeric_mirror(
    num_value: Any,
    rational_q: Fraction,
    *,
    field_name: str,
    tolerance: Fraction,
    code: str = "TIMING_CONTRACT_CONFLICT",
) -> None:
    if num_value is None:
        return
    if not _is_num(num_value):
        raise _ConsumerError(code, "timing", f"{field_name} must be a finite number, got {num_value!r}")
    num_q = Fraction(str(float(num_value)))
    if abs(num_q - rational_q) > tolerance:
        raise _ConsumerError(
            code,
            "timing",
            f"{field_name}={num_value!r} conflicts with rational {_format_fraction(rational_q)} (diff={float(abs(num_q - rational_q)):.6g})",
        )


def _strict_pairs_hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise _ConsumerError("RUNTIME_CONTRACT_MISSING", "json", f"Duplicate JSON key detected: {key!r}")
        out[key] = value
    return out


def _reject_json_constant(token: str) -> Any:
    raise _ConsumerError("INVALID_PLAYBACK_TIMING", "json", f"Forbidden non-finite JSON constant: {token}")


def _load_json_strict(path: Path, *, rel_label: str) -> Any:
    if not path.is_file():
        raise _ConsumerError("RUNTIME_REF_UNRESOLVED", "integrity", f"Missing JSON file: {rel_label}")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise _ConsumerError("RUNTIME_REF_UNRESOLVED", "integrity", f"Unreadable JSON '{rel_label}': {exc}") from exc
    try:
        return json.loads(
            text,
            object_pairs_hook=_strict_pairs_hook,
            parse_constant=_reject_json_constant,
        )
    except _ConsumerError:
        raise
    except (json.JSONDecodeError, ValueError) as exc:
        raise _ConsumerError("RUNTIME_CONTRACT_MISSING", "json", f"Malformed JSON '{rel_label}': {exc}") from exc


def _validate_safe_relpath(raw: str, *, field_name: str = "path") -> PurePosixPath:
    if not isinstance(raw, str) or not raw or "\x00" in raw or "\\" in raw:
        raise _ConsumerError("INVALID_PATH", "security", f"Unsafe relative path in {field_name}: {raw!r}")
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise _ConsumerError("INVALID_PATH", "security", f"Absolute/drive path forbidden in {field_name}: {raw!r}")
    p = PurePosixPath(raw)
    if p.is_absolute() or any(part in ("", ".", "..") for part in raw.split("/")):
        raise _ConsumerError("INVALID_PATH", "security", f"Invalid segment in {field_name}: {raw!r}")
    for part in p.parts:
        if _WINDOWS_RESERVED_RE.match(part):
            raise _ConsumerError("RESERVED_NAME", "security", f"Reserved Windows name in {field_name}: {part!r}")
    return p


def _resolve_safe_path(root: Path, rel: str, *, field_name: str = "path") -> Path:
    pp = _validate_safe_relpath(rel, field_name=field_name)
    root_res = root.resolve()
    candidate = root_res.joinpath(*pp.parts)
    if candidate.is_symlink():
        raise _ConsumerError("SYMLINK_REJECTED", "security", f"Symlink rejected: {rel}")
    # Also ensure no parent directory component inside root is a symlink
    cur = root_res
    for part in pp.parts:
        cur = cur / part
        if cur.is_symlink():
            raise _ConsumerError("SYMLINK_REJECTED", "security", f"Symlink rejected in path: {rel}")
    resolved = candidate.resolve()
    try:
        resolved.relative_to(root_res)
    except ValueError as exc:
        raise _ConsumerError("INVALID_PATH", "security", f"Path escapes package root: {rel}") from exc
    return resolved


def _safe_extract_zip(zip_path: Path, dst_dir: Path) -> None:
    try:
        zf = zipfile.ZipFile(zip_path, "r")
    except (OSError, zipfile.BadZipFile) as exc:
        raise _ConsumerError("RUNTIME_CONTRACT_MISSING", "archive", f"Unreadable runtime ZIP: {exc}") from exc

    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise _ConsumerError("INVALID_PATH", "archive", f"ZIP entry count {len(infos)} exceeds limit {MAX_ZIP_ENTRIES}")
        seen_lower: dict[str, str] = {}
        total_bytes = 0
        dst_root = dst_dir.resolve()
        for info in infos:
            name = info.filename
            # Reject symlinks stored via POSIX mode bits
            unix_mode = (info.external_attr >> 16) & 0o170000
            if unix_mode == 0o120000:
                raise _ConsumerError("SYMLINK_REJECTED", "archive", f"ZIP symlink rejected: {name}")
            if info.is_dir():
                clean_dir = name.rstrip("/")
                if not clean_dir:
                    continue
                rel_p = _validate_safe_relpath(clean_dir, field_name="zip_entry")
                target_d = dst_root.joinpath(*rel_p.parts)
                target_d.mkdir(parents=True, exist_ok=True)
                continue
            rel_p = _validate_safe_relpath(name, field_name="zip_entry")
            low = rel_p.as_posix().lower()
            if low in seen_lower and seen_lower[low] != rel_p.as_posix():
                raise _ConsumerError("CASE_COLLISION", "archive", f"Case collision in ZIP: {seen_lower[low]!r} vs {name!r}")
            seen_lower[low] = rel_p.as_posix()
            if info.file_size > MAX_ZIP_ENTRY_BYTES:
                raise _ConsumerError("INVALID_PATH", "archive", f"ZIP entry too large: {name}")
            total_bytes += info.file_size
            if total_bytes > MAX_ZIP_TOTAL_BYTES:
                raise _ConsumerError("INVALID_PATH", "archive", f"ZIP total uncompressed bytes exceeds {MAX_ZIP_TOTAL_BYTES}")
            if info.compress_size > 0 and (info.file_size / info.compress_size) > MAX_ZIP_COMPRESSION_RATIO:
                raise _ConsumerError("INVALID_PATH", "archive", f"ZIP compression ratio too high: {name}")
            target = dst_root.joinpath(*rel_p.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, target.open("wb") as out:
                while True:
                    chunk = src.read(65536)
                    if not chunk:
                        break
                    out.write(chunk)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _decoded_rgba_sha256(path: Path) -> str:
    with Image.open(path) as img:
        return hashlib.sha256(img.convert("RGBA").tobytes()).hexdigest()


def _validate_sha256sums(root: Path, add_blocker: Any) -> int:
    sums_path = root / "SHA256SUMS.txt"
    if not sums_path.is_file():
        return 0
    checked = 0
    try:
        lines = sums_path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        add_blocker("CHECKSUM_MISMATCH", "integrity", f"Unreadable SHA256SUMS.txt: {exc}")
        return 0
    for lineno, raw in enumerate(lines, start=1):
        line = raw.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            add_blocker("CHECKSUM_MISMATCH", "integrity", f"Malformed SHA256SUMS.txt line {lineno}: {raw!r}")
            continue
        expected_hex, rel_raw = parts[0].strip().lower(), parts[1].strip()
        rel_norm = rel_raw[1:].strip() if rel_raw.startswith("*") else rel_raw
        if not re.fullmatch(r"[a-f0-9]{64}", expected_hex):
            add_blocker("CHECKSUM_MISMATCH", "integrity", f"Invalid SHA-256 hex on line {lineno}")
            continue
        try:
            target = _resolve_safe_path(root, rel_norm, field_name="SHA256SUMS.txt")
        except _ConsumerError as exc:
            add_blocker(exc.code, exc.section, exc.message)
            continue
        if not target.is_file():
            add_blocker("CHECKSUM_MISMATCH", "integrity", f"SHA256SUMS target missing: {rel_norm}")
            continue
        actual_hex = _sha256_file(target)
        if actual_hex != expected_hex:
            add_blocker("CHECKSUM_MISMATCH", "integrity", f"SHA-256 mismatch for '{rel_norm}'")
        checked += 1
    return checked


def _validate_png_page(page_path: Path, rel_label: str) -> tuple[int, int, str]:
    if not page_path.is_file():
        raise _ConsumerError("RUNTIME_REF_UNRESOLVED", "atlas", f"Atlas page missing: {rel_label}")
    if page_path.suffix.lower() != ".png":
        raise _ConsumerError("RAW_JPEG_IN_RUNTIME", "atlas", f"Runtime atlas page must be .png: {rel_label}")
    try:
        with Image.open(page_path) as img:
            if img.format != "PNG":
                raise _ConsumerError("RAW_JPEG_IN_RUNTIME", "atlas", f"Runtime atlas page is not PNG format ({img.format}): {rel_label}")
            w, h = img.width, img.height
            if w <= 0 or h <= 0:
                raise _ConsumerError("CORRUPT_RUNTIME_IMAGE", "atlas", f"Invalid atlas dimensions {[w, h]} for {rel_label}")
            if w > MAX_ATLAS_DIMENSION or h > MAX_ATLAS_DIMENSION:
                raise _ConsumerError("ATLAS_TOO_LARGE", "atlas", f"Atlas page exceeds {MAX_ATLAS_DIMENSION}x{MAX_ATLAS_DIMENSION}: {rel_label}")
            rgba_hash = hashlib.sha256(img.convert("RGBA").tobytes()).hexdigest()
            return w, h, rgba_hash
    except _ConsumerError:
        raise
    except (OSError, UnidentifiedImageError, ValueError) as exc:
        raise _ConsumerError("CORRUPT_RUNTIME_IMAGE", "atlas", f"Corrupt/unreadable PNG '{rel_label}': {exc}") from exc


def _load_atlas_descriptor(root: Path, am_rel: str) -> dict[str, Any]:
    if _AUTHORING_PATH_RE.search(am_rel):
        raise _ConsumerError("AUTHORING_REF_IN_RUNTIME", "atlas", f"Authoring path leak in atlas ref: {am_rel}")
    am_path = _resolve_safe_path(root, am_rel, field_name="atlas_manifest_path")
    am = _load_json_strict(am_path, rel_label=am_rel)
    if not isinstance(am, dict):
        raise _ConsumerError("RUNTIME_REF_UNRESOLVED", "atlas", f"Atlas manifest must be an object: {am_rel}")
    raw_pages = am.get("pages")
    if not isinstance(raw_pages, list) or not raw_pages:
        raise _ConsumerError("OUT_OF_BOUNDS_ATLAS_RECT", "atlas", f"Atlas manifest has no pages: {am_rel}")
    pages: dict[int, dict[str, Any]] = {}
    for idx, p_entry in enumerate(raw_pages):
        if not isinstance(p_entry, dict):
            raise _ConsumerError("OUT_OF_BOUNDS_ATLAS_RECT", "atlas", f"Atlas page[{idx}] invalid in {am_rel}")
        raw_pi = p_entry.get("index")
        if not _is_int(raw_pi) or raw_pi < 0:
            raise _ConsumerError("OUT_OF_BOUNDS_ATLAS_RECT", "atlas", f"Atlas page[{idx}] invalid index {raw_pi!r} in {am_rel}")
        raw_pr = p_entry.get("path")
        if not isinstance(raw_pr, str) or not raw_pr:
            raise _ConsumerError("OUT_OF_BOUNDS_ATLAS_RECT", "atlas", f"Atlas page[{idx}] missing path in {am_rel}")
        if raw_pi in pages:
            raise _ConsumerError("OUT_OF_BOUNDS_ATLAS_RECT", "atlas", f"Duplicate page index {raw_pi} in {am_rel}")
        rel_from_root = (PurePosixPath(am_rel).parent / _validate_safe_relpath(raw_pr, field_name="page.path")).as_posix()
        p_file = _resolve_safe_path(root, rel_from_root, field_name="page.path")
        pw, ph, rgba_sha = _validate_png_page(p_file, rel_from_root)
        if p_entry.get("width") is not None:
            if not _is_int(p_entry["width"]) or p_entry["width"] != pw:
                raise _ConsumerError("OUT_OF_BOUNDS_ATLAS_RECT", "atlas", f"Atlas page width mismatch in {rel_from_root}")
        if p_entry.get("height") is not None:
            if not _is_int(p_entry["height"]) or p_entry["height"] != ph:
                raise _ConsumerError("OUT_OF_BOUNDS_ATLAS_RECT", "atlas", f"Atlas page height mismatch in {rel_from_root}")
        pages[raw_pi] = {"path": rel_from_root, "width": pw, "height": ph, "rgba_sha256": rgba_sha}

    raw_frames = am.get("frames")
    if not isinstance(raw_frames, list) or not raw_frames:
        raise _ConsumerError("EMPTY_FRAME_REJECTED", "atlas", f"Atlas manifest has zero frames: {am_rel}")
    frames: list[dict[str, Any]] = []
    for f_idx, fe in enumerate(raw_frames):
        if not isinstance(fe, dict):
            raise _ConsumerError("OUT_OF_BOUNDS_ATLAS_RECT", "atlas", f"Atlas frame[{f_idx}] invalid in {am_rel}")
        p_idx = fe.get("page")
        rect = fe.get("rect")
        if not _is_int(p_idx) or p_idx not in pages:
            raise _ConsumerError("OUT_OF_BOUNDS_ATLAS_RECT", "atlas", f"Atlas frame[{f_idx}] missing page {p_idx!r} in {am_rel}")
        if not isinstance(rect, list) or len(rect) != 4 or not all(_is_int(v) for v in rect):
            raise _ConsumerError("OUT_OF_BOUNDS_ATLAS_RECT", "atlas", f"Atlas frame[{f_idx}] invalid rect {rect!r} in {am_rel}")
        x, y, w, h = rect
        pinfo = pages[p_idx]
        if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > pinfo["width"] or y + h > pinfo["height"]:
            raise _ConsumerError(
                "OUT_OF_BOUNDS_ATLAS_RECT",
                "atlas",
                f"Atlas frame[{f_idx}] rect {rect} out of bounds for {pinfo['width']}x{pinfo['height']} in {am_rel}",
            )
        frames.append({"page": p_idx, "page_path": pinfo["path"], "rect": [x, y, w, h]})
    return {"manifest": am, "pages": pages, "frames": frames, "ref": am_rel}


def _load_character_states(root: Path) -> dict[str, dict[str, Any]]:
    bm_rel = "character/manifest.json"
    bm_path = root / "character" / "manifest.json"
    if not bm_path.is_file():
        return {}
    bm = _load_json_strict(bm_path, rel_label=bm_rel)
    if not isinstance(bm, dict):
        raise _ConsumerError("RUNTIME_REF_UNRESOLVED", "atlas", "character/manifest.json must be an object")
    pages: dict[int, dict[str, Any]] = {}
    for i, p_entry in enumerate(bm.get("pages") or []):
        if isinstance(p_entry, dict):
            raw_pi = p_entry.get("index", i)
            if not _is_int(raw_pi) or raw_pi < 0:
                raise _ConsumerError("OUT_OF_BOUNDS_ATLAS_RECT", "atlas", f"Invalid character page index {raw_pi!r}")
            p_rel = p_entry.get("path")
            if not isinstance(p_rel, str) or not p_rel:
                raise _ConsumerError("OUT_OF_BOUNDS_ATLAS_RECT", "atlas", "Character page missing path")
            p_idx = raw_pi
        elif isinstance(p_entry, str):
            p_idx = i
            p_rel = p_entry
        else:
            raise _ConsumerError("OUT_OF_BOUNDS_ATLAS_RECT", "atlas", f"Invalid character page entry {p_entry!r}")
        rel_from_root = (PurePosixPath("character") / _validate_safe_relpath(p_rel, field_name="character.page")).as_posix()
        p_file = _resolve_safe_path(root, rel_from_root, field_name="character.page")
        pw, ph, rgba_sha = _validate_png_page(p_file, rel_from_root)
        pages[p_idx] = {"path": rel_from_root, "width": pw, "height": ph, "rgba_sha256": rgba_sha}

    states: dict[str, dict[str, Any]] = {}
    raw_states = bm.get("states") or {}
    if not isinstance(raw_states, dict):
        raise _ConsumerError("RUNTIME_REF_UNRESOLVED", "atlas", "character/manifest.json states must be an object")
    for st_name, st_meta in sorted(raw_states.items()):
        if not isinstance(st_meta, dict):
            continue
        frames: list[dict[str, Any]] = []
        for f_idx, fr in enumerate(st_meta.get("frames") or []):
            if isinstance(fr, (list, tuple)):
                if len(fr) < 4 or not all(_is_int(v) for v in fr[:4]):
                    raise _ConsumerError("OUT_OF_BOUNDS_ATLAS_RECT", "atlas", f"Invalid rect in character state {st_name}[{f_idx}]")
                x, y, w, h = int(fr[0]), int(fr[1]), int(fr[2]), int(fr[3])
                p_idx = int(fr[4]) if len(fr) >= 5 and _is_int(fr[4]) else 0
            elif isinstance(fr, dict):
                rect = fr.get("rect")
                if rect is None:
                    rect = [fr.get("x"), fr.get("y"), fr.get("w"), fr.get("h")]
                if not isinstance(rect, list) or len(rect) != 4 or not all(_is_int(v) for v in rect):
                    raise _ConsumerError("OUT_OF_BOUNDS_ATLAS_RECT", "atlas", f"Invalid rect in character state {st_name}[{f_idx}]")
                x, y, w, h = rect
                raw_p = fr.get("page", 0)
                if not _is_int(raw_p):
                    raise _ConsumerError("OUT_OF_BOUNDS_ATLAS_RECT", "atlas", f"Invalid page in character state {st_name}[{f_idx}]")
                p_idx = raw_p
            else:
                raise _ConsumerError("OUT_OF_BOUNDS_ATLAS_RECT", "atlas", f"Invalid frame entry in character state {st_name}[{f_idx}]")
            if p_idx not in pages:
                raise _ConsumerError("OUT_OF_BOUNDS_ATLAS_RECT", "atlas", f"Missing page {p_idx} in character state {st_name}[{f_idx}]")
            pinfo = pages[p_idx]
            if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > pinfo["width"] or y + h > pinfo["height"]:
                raise _ConsumerError("OUT_OF_BOUNDS_ATLAS_RECT", "atlas", f"Out of bounds rect in character state {st_name}[{f_idx}]")
            frames.append({"page": p_idx, "page_path": pinfo["path"], "rect": [x, y, w, h]})
        if frames:
            states[st_name] = {
                "frames": frames,
                "fps": st_meta.get("fps"),
                "loop": st_meta.get("loop"),
                "hold": st_meta.get("hold"),
                "ref": f"{bm_rel}#{st_name}",
            }
    return states


def _validate_body_transform(bt: Any, *, key: str) -> dict[str, Any]:
    if not isinstance(bt, dict):
        raise _ConsumerError("BODY_TRANSFORM_CONFLICT", "transform", f"body_transforms[{key!r}] must be an object")
    for req in (
        "native_size",
        "logical_size",
        "landmark_bbox",
        "median_center_x",
        "median_foot_y",
        "uniform_scale",
        "logical_pivot",
        "foot_baseline_y",
        "facing",
    ):
        if req not in bt or bt[req] is None:
            raise _ConsumerError("BODY_TRANSFORM_MISSING", "transform", f"body_transforms[{key!r}] missing required field {req!r}")
    ns = bt["native_size"]
    ls = bt["logical_size"]
    bbox = bt["landmark_bbox"]
    lp = bt["logical_pivot"]
    if not (isinstance(ns, list) and len(ns) == 2 and all(_is_int(v) and v > 0 for v in ns)):
        raise _ConsumerError("BODY_TRANSFORM_CONFLICT", "transform", f"body_transforms[{key!r}].native_size invalid: {ns!r}")
    if not (isinstance(ls, list) and len(ls) == 2 and all(_is_int(v) and v > 0 for v in ls)):
        raise _ConsumerError("BODY_TRANSFORM_CONFLICT", "transform", f"body_transforms[{key!r}].logical_size invalid: {ls!r}")
    if not (isinstance(bbox, list) and len(bbox) == 4 and all(_is_int(v) for v in bbox)):
        raise _ConsumerError("BODY_TRANSFORM_CONFLICT", "transform", f"body_transforms[{key!r}].landmark_bbox invalid: {bbox!r}")
    if bbox[2] <= bbox[0] or bbox[3] <= bbox[1]:
        raise _ConsumerError("BODY_TRANSFORM_CONFLICT", "transform", f"body_transforms[{key!r}].landmark_bbox degenerate: {bbox!r}")
    if not (isinstance(lp, list) and len(lp) == 2 and all(_is_int(v) for v in lp)):
        raise _ConsumerError("BODY_TRANSFORM_CONFLICT", "transform", f"body_transforms[{key!r}].logical_pivot invalid: {lp!r}")
    u_scale = bt["uniform_scale"]
    if not _is_num(u_scale) or float(u_scale) <= 0.0:
        raise _ConsumerError("BODY_TRANSFORM_CONFLICT", "transform", f"body_transforms[{key!r}].uniform_scale must be finite > 0, got {u_scale!r}")
    if "intentional_scale_factor" in bt and bt["intentional_scale_factor"] is not None:
        isf = bt["intentional_scale_factor"]
        if not _is_num(isf) or float(isf) <= 0.0:
            raise _ConsumerError("BODY_TRANSFORM_CONFLICT", "transform", f"body_transforms[{key!r}].intentional_scale_factor invalid: {isf!r}")
    if not _is_int(bt["foot_baseline_y"]):
        raise _ConsumerError("BODY_TRANSFORM_CONFLICT", "transform", f"body_transforms[{key!r}].foot_baseline_y must be int")
    facing = str(bt["facing"]).strip().lower()
    if facing not in SUPPORTED_FACINGS:
        raise _ConsumerError("BODY_TRANSFORM_CONFLICT", "transform", f"body_transforms[{key!r}].facing unsupported: {bt['facing']!r}")
    # Verify logical_size is consistent with native_size * uniform_scale (within 1px rounding)
    exp_lw = max(1, int(round(ns[0] * float(u_scale))))
    exp_lh = max(1, int(round(ns[1] * float(u_scale))))
    if abs(ls[0] - exp_lw) > 1 or abs(ls[1] - exp_lh) > 1:
        raise _ConsumerError(
            "BODY_TRANSFORM_CONFLICT",
            "transform",
            f"body_transforms[{key!r}].logical_size {ls} conflicts with native_size {ns} * uniform_scale {u_scale}",
        )
    # Verify source_pivot & logical_pivot consistency (catches A02/A02b)
    if "source_pivot" in bt and bt["source_pivot"] is not None:
        sp = bt["source_pivot"]
        if not (isinstance(sp, list) and len(sp) == 2 and all(_is_num(v) and float(v) >= 0.0 for v in sp)):
            raise _ConsumerError("BODY_TRANSFORM_CONFLICT", "transform", f"body_transforms[{key!r}].source_pivot invalid: {sp!r}")
        if float(sp[0]) > float(ns[0]) or float(sp[1]) > float(ns[1]):
            raise _ConsumerError("BODY_TRANSFORM_CONFLICT", "transform", f"body_transforms[{key!r}].source_pivot {sp} outside native_size {ns}")
    mcx = bt["median_center_x"]
    mfy = bt["median_foot_y"]
    if not _is_num(mcx) or float(mcx) < 0.0 or float(mcx) > float(ns[0]):
        raise _ConsumerError(
            "BODY_TRANSFORM_CONFLICT",
            "transform",
            f"body_transforms[{key!r}].median_center_x invalid or out of native bounds [0, {ns[0]}]: {mcx!r}",
        )
    if not _is_num(mfy) or float(mfy) < 0.0 or float(mfy) > float(ns[1]):
        raise _ConsumerError(
            "BODY_TRANSFORM_CONFLICT",
            "transform",
            f"body_transforms[{key!r}].median_foot_y invalid or out of native bounds [0, {ns[1]}]: {mfy!r}",
        )
    exp_lpx = int(round(float(mcx) * float(u_scale)))
    exp_lpy = int(round(float(mfy) * float(u_scale)))
    if lp[0] != exp_lpx or lp[1] != exp_lpy:
        raise _ConsumerError(
            "BODY_TRANSFORM_CONFLICT",
            "transform",
            f"body_transforms[{key!r}].logical_pivot {lp} conflicts with [median_center_x={mcx}, median_foot_y={mfy}] * uniform_scale {u_scale} ({[exp_lpx, exp_lpy]})",
        )
    if lp[0] < 0 or lp[0] > ls[0] or lp[1] < 0 or lp[1] > ls[1]:
        raise _ConsumerError(
            "BODY_TRANSFORM_CONFLICT",
            "transform",
            f"body_transforms[{key!r}].logical_pivot {lp} outside logical_size {ls}",
        )
    return bt


def _check_transform_mirror_equal(primary: dict[str, Any], mirror: Any, *, label: str) -> None:
    if not isinstance(mirror, dict):
        raise _ConsumerError("BODY_TRANSFORM_CONFLICT", "transform", f"Secondary mirror {label} is not an object")
    for field in ("native_size", "logical_size", "landmark_bbox", "source_pivot", "logical_pivot", "foot_baseline_y", "facing"):
        if field in mirror and mirror[field] != primary.get(field):
            raise _ConsumerError(
                "BODY_TRANSFORM_CONFLICT",
                "transform",
                f"Secondary mirror {label}.{field}={mirror[field]!r} conflicts with authoritative {primary.get(field)!r}",
            )
    if "uniform_scale" in mirror and mirror["uniform_scale"] is not None:
        if not _is_num(mirror["uniform_scale"]) or abs(float(mirror["uniform_scale"]) - float(primary["uniform_scale"])) > 1e-6:
            raise _ConsumerError(
                "BODY_TRANSFORM_CONFLICT",
                "transform",
                f"Secondary mirror {label}.uniform_scale={mirror['uniform_scale']!r} conflicts with authoritative {primary['uniform_scale']!r}",
            )
    for num_field in ("median_center_x", "median_foot_y"):
        if num_field in mirror:
            if not _is_num(mirror[num_field]) or abs(float(mirror[num_field]) - float(primary[num_field])) > 1e-6:
                raise _ConsumerError(
                    "BODY_TRANSFORM_CONFLICT",
                    "transform",
                    f"Secondary mirror {label}.{num_field}={mirror[num_field]!r} conflicts with authoritative {primary[num_field]!r}",
                )


def _check_timing_mirror_equal(primary: dict[str, Any], mirror: Any, *, label: str) -> None:
    if not isinstance(mirror, dict):
        raise _ConsumerError("TIMING_CONTRACT_CONFLICT", "timing", f"Secondary mirror {label} is not an object")
    for field in (
        "schema_version",
        "body_clip_ref",
        "body_frame_count",
        "body_fps_rational",
        "body_duration_ms_rational",
        "body_loop",
        "body_hold_last_frame",
        "composite_duration_ms_rational",
        "timebase_unit",
        "layer_timings",
        "events",
    ):
        if field in mirror and mirror[field] != primary.get(field):
            raise _ConsumerError(
                "TIMING_CONTRACT_CONFLICT",
                "timing",
                f"Secondary mirror {label}.{field}={mirror[field]!r} conflicts with authoritative {primary.get(field)!r}",
            )


def _parse_and_validate_exec_timing(
    exec_t: Any,
    *,
    variant_key: str,
) -> dict[str, Any]:
    if not isinstance(exec_t, dict):
        raise _ConsumerError("TIMING_CONTRACT_CONFLICT", "timing", f"executable_timings[{variant_key!r}] must be an object")
    if not exec_t:
        raise _ConsumerError("RUNTIME_CONTRACT_MISSING", "timing", f"executable_timings[{variant_key!r}] is empty")
    if exec_t.get("authoritative") is False:
        raise _ConsumerError("TIMING_CONTRACT_CONFLICT", "timing", f"executable_timings[{variant_key!r}] marked authoritative=false")
    if exec_t.get("timebase_unit") != EXPECTED_TIMEBASE_UNIT:
        raise _ConsumerError(
            "PLAYBACK_CONTRACT_UNSUPPORTED",
            "timing",
            f"executable_timings[{variant_key!r}].timebase_unit={exec_t.get('timebase_unit')!r} != {EXPECTED_TIMEBASE_UNIT!r}",
        )
    if exec_t.get("schema_version") != EXPECTED_PLAYBACK_CONTRACT_VERSION:
        raise _ConsumerError(
            "PLAYBACK_CONTRACT_UNSUPPORTED",
            "timing",
            f"executable_timings[{variant_key!r}].schema_version={exec_t.get('schema_version')!r} != {EXPECTED_PLAYBACK_CONTRACT_VERSION!r}",
        )
    body_clip_ref = exec_t.get("body_clip_ref")
    if not isinstance(body_clip_ref, str) or not body_clip_ref.strip():
        raise _ConsumerError("RUNTIME_REF_UNRESOLVED", "timing", f"executable_timings[{variant_key!r}] missing body_clip_ref")
    if _AUTHORING_PATH_RE.search(body_clip_ref):
        raise _ConsumerError("AUTHORING_REF_IN_RUNTIME", "timing", f"Authoring path leak in body_clip_ref: {body_clip_ref}")

    body_fc = exec_t.get("body_frame_count")
    if not _is_int(body_fc) or body_fc < 1:
        raise _ConsumerError("INVALID_PLAYBACK_TIMING", "timing", f"executable_timings[{variant_key!r}].body_frame_count invalid: {body_fc!r}")

    if "body_fps_rational" not in exec_t:
        raise _ConsumerError("TIMING_CONTRACT_CONFLICT", "timing", f"executable_timings[{variant_key!r}] missing body_fps_rational")
    body_fps_q = _parse_rational(
        exec_t["body_fps_rational"],
        field_name=f"{variant_key}.body_fps_rational",
        code="INVALID_PLAYBACK_TIMING",
        allow_zero=False,
    )
    if body_fps_q > MAX_PLAYBACK_FPS:
        raise _ConsumerError("INVALID_PLAYBACK_TIMING", "timing", f"{variant_key}.body_fps_rational exceeds {MAX_PLAYBACK_FPS}")
    _check_numeric_mirror(
        exec_t.get("body_fps"),
        body_fps_q,
        field_name=f"{variant_key}.body_fps",
        tolerance=NUMERIC_FPS_TOLERANCE,
    )

    exp_body_dur_q = (Fraction(body_fc, 1) * _THOUSAND) / body_fps_q
    if "body_duration_ms_rational" in exec_t:
        body_dur_q = _parse_rational(
            exec_t["body_duration_ms_rational"],
            field_name=f"{variant_key}.body_duration_ms_rational",
            code="TIMING_CONTRACT_CONFLICT",
            allow_zero=False,
        )
        if body_dur_q != exp_body_dur_q:
            raise _ConsumerError(
                "TIMING_CONTRACT_CONFLICT",
                "timing",
                f"{variant_key}.body_duration_ms_rational={_format_fraction(body_dur_q)} != expected {_format_fraction(exp_body_dur_q)}",
            )
    else:
        raise _ConsumerError("TIMING_CONTRACT_CONFLICT", "timing", f"executable_timings[{variant_key!r}] missing body_duration_ms_rational")
    _check_numeric_mirror(
        exec_t.get("body_duration_ms"),
        body_dur_q,
        field_name=f"{variant_key}.body_duration_ms",
        tolerance=NUMERIC_MIRROR_TOLERANCE_MS,
    )

    body_loop = exec_t.get("body_loop")
    body_hold = exec_t.get("body_hold_last_frame")
    if not isinstance(body_loop, bool) or not isinstance(body_hold, bool):
        raise _ConsumerError("TIMING_CONTRACT_CONFLICT", "timing", f"{variant_key} body_loop/body_hold_last_frame must be booleans")

    raw_layers = exec_t.get("layer_timings", [])
    if not isinstance(raw_layers, list):
        raise _ConsumerError("TIMING_CONTRACT_CONFLICT", "timing", f"{variant_key}.layer_timings must be a list")

    exp_comp_dur_q = body_dur_q
    layers: list[dict[str, Any]] = []
    seen_inst_ids: set[str] = set()
    for idx, lt in enumerate(raw_layers):
        if not isinstance(lt, dict):
            raise _ConsumerError("TIMING_CONTRACT_CONFLICT", "timing", f"{variant_key}.layer_timings[{idx}] must be an object")
        eid = lt.get("effect_id")
        if not isinstance(eid, str) or not eid.strip():
            raise _ConsumerError("RUNTIME_REF_UNRESOLVED", "vfx", f"{variant_key}.layer_timings[{idx}] missing effect_id")
        inst_idx = lt.get("instance_index", idx)
        if not _is_int(inst_idx) or inst_idx < 0:
            raise _ConsumerError("TIMING_CONTRACT_CONFLICT", "vfx", f"{variant_key}.layer_timings[{idx}] invalid instance_index")
        inst_id = str(lt.get("instance_id") or f"vfx_inst_{inst_idx:02d}:{eid}")
        if inst_id in seen_inst_ids:
            raise _ConsumerError("TIMING_CONTRACT_CONFLICT", "vfx", f"{variant_key} duplicate VFX instance_id {inst_id!r}")
        seen_inst_ids.add(inst_id)

        v_fc = lt.get("frame_count")
        if not _is_int(v_fc) or v_fc < 1:
            raise _ConsumerError("INVALID_PLAYBACK_TIMING", "vfx", f"{variant_key}.{inst_id}.frame_count invalid: {v_fc!r}")
        if "fps_rational" not in lt:
            raise _ConsumerError("TIMING_CONTRACT_CONFLICT", "vfx", f"{variant_key}.{inst_id} missing fps_rational")
        v_fps_q = _parse_rational(
            lt["fps_rational"],
            field_name=f"{variant_key}.{inst_id}.fps_rational",
            code="INVALID_PLAYBACK_TIMING",
            allow_zero=False,
        )
        if v_fps_q > MAX_PLAYBACK_FPS:
            raise _ConsumerError("INVALID_PLAYBACK_TIMING", "vfx", f"{variant_key}.{inst_id}.fps_rational exceeds {MAX_PLAYBACK_FPS}")
        _check_numeric_mirror(lt.get("fps"), v_fps_q, field_name=f"{variant_key}.{inst_id}.fps", tolerance=NUMERIC_FPS_TOLERANCE)

        start_rat_raw = lt.get("start_offset_ms_rational")
        if start_rat_raw is None:
            raise _ConsumerError("TIMING_CONTRACT_CONFLICT", "vfx", f"{variant_key}.{inst_id} missing start_offset_ms_rational")
        start_q = _parse_rational(
            start_rat_raw,
            field_name=f"{variant_key}.{inst_id}.start_offset_ms_rational",
            code="INVALID_PLAYBACK_TIMING",
            allow_zero=True,
        )
        _check_numeric_mirror(
            lt.get("start_offset_ms"),
            start_q,
            field_name=f"{variant_key}.{inst_id}.start_offset_ms",
            tolerance=NUMERIC_MIRROR_TOLERANCE_MS,
        )

        exp_v_dur_q = (Fraction(v_fc, 1) * _THOUSAND) / v_fps_q
        if "duration_ms_rational" in lt:
            v_dur_q = _parse_rational(
                lt["duration_ms_rational"],
                field_name=f"{variant_key}.{inst_id}.duration_ms_rational",
                code="TIMING_CONTRACT_CONFLICT",
                allow_zero=False,
            )
            if v_dur_q != exp_v_dur_q:
                raise _ConsumerError(
                    "TIMING_CONTRACT_CONFLICT",
                    "vfx",
                    f"{variant_key}.{inst_id}.duration_ms_rational={_format_fraction(v_dur_q)} != {_format_fraction(exp_v_dur_q)}",
                )
        else:
            v_dur_q = exp_v_dur_q
        _check_numeric_mirror(
            lt.get("duration_ms"),
            v_dur_q,
            field_name=f"{variant_key}.{inst_id}.duration_ms",
            tolerance=NUMERIC_MIRROR_TOLERANCE_MS,
        )

        exp_v_end_q = start_q + v_dur_q
        if "end_ms_rational" in lt:
            v_end_q = _parse_rational(
                lt["end_ms_rational"],
                field_name=f"{variant_key}.{inst_id}.end_ms_rational",
                code="TIMING_CONTRACT_CONFLICT",
                allow_zero=False,
            )
            if v_end_q != exp_v_end_q:
                raise _ConsumerError(
                    "TIMING_CONTRACT_CONFLICT",
                    "vfx",
                    f"{variant_key}.{inst_id}.end_ms_rational={_format_fraction(v_end_q)} != {_format_fraction(exp_v_end_q)}",
                )
        else:
            v_end_q = exp_v_end_q
        _check_numeric_mirror(
            lt.get("end_ms"),
            v_end_q,
            field_name=f"{variant_key}.{inst_id}.end_ms",
            tolerance=NUMERIC_MIRROR_TOLERANCE_MS,
        )

        v_loop = lt.get("loop", False)
        v_hold = lt.get("hold", False)
        if not isinstance(v_loop, bool) or not isinstance(v_hold, bool):
            raise _ConsumerError("TIMING_CONTRACT_CONFLICT", "vfx", f"{variant_key}.{inst_id} loop/hold must be booleans")
        if not v_loop and v_end_q > exp_comp_dur_q:
            exp_comp_dur_q = v_end_q
        raw_order = str(lt.get("layer_order", "front")).strip().lower()
        layer_order = "behind" if raw_order in _BEHIND_LAYER_NAMES else "front"
        layers.append(
            {
                "instance_index": inst_idx,
                "instance_id": inst_id,
                "effect_id": eid,
                "frame_count": v_fc,
                "fps_q": v_fps_q,
                "duration_q": v_dur_q,
                "start_q": start_q,
                "end_q": v_end_q,
                "loop": v_loop,
                "hold": v_hold,
                "layer_order": layer_order,
                "anchor": lt.get("anchor"),
                "raw": lt,
            }
        )

    if "composite_duration_ms_rational" not in exec_t:
        raise _ConsumerError("TIMING_CONTRACT_CONFLICT", "timing", f"{variant_key} missing composite_duration_ms_rational")
    comp_dur_q = _parse_rational(
        exec_t["composite_duration_ms_rational"],
        field_name=f"{variant_key}.composite_duration_ms_rational",
        code="TIMING_CONTRACT_CONFLICT",
        allow_zero=False,
    )
    if comp_dur_q != exp_comp_dur_q:
        raise _ConsumerError(
            "TIMING_CONTRACT_CONFLICT",
            "timing",
            f"{variant_key}.composite_duration_ms_rational={_format_fraction(comp_dur_q)} != expected {_format_fraction(exp_comp_dur_q)}",
        )
    if comp_dur_q > MAX_TIMELINE_DURATION_MS:
        raise _ConsumerError("INVALID_PLAYBACK_TIMING", "timing", f"{variant_key} duration exceeds {MAX_TIMELINE_DURATION_MS}ms")
    _check_numeric_mirror(
        exec_t.get("composite_duration_ms"),
        comp_dur_q,
        field_name=f"{variant_key}.composite_duration_ms",
        tolerance=NUMERIC_MIRROR_TOLERANCE_MS,
    )

    raw_events = exec_t.get("events", [])
    if not isinstance(raw_events, list):
        raise _ConsumerError("TIMING_CONTRACT_CONFLICT", "events", f"{variant_key}.events must be a list")
    events: list[dict[str, Any]] = []
    seen_event_keys: set[tuple[str, int]] = set()
    for ei, ev in enumerate(raw_events):
        if not isinstance(ev, dict):
            raise _ConsumerError("INVALID_EVENT_TIMESTAMP", "events", f"{variant_key}.events[{ei}] must be an object")
        name = str(ev.get("name") or "").strip()
        if not name:
            raise _ConsumerError("INVALID_EVENT_TIMESTAMP", "events", f"{variant_key}.events[{ei}] missing name")
        frame_idx = ev.get("frame", 0)
        if not _is_int(frame_idx) or frame_idx < 0 or frame_idx >= body_fc:
            raise _ConsumerError("INVALID_EVENT_INDEX", "events", f"{variant_key}.events[{ei}] frame={frame_idx!r} out of 0..{body_fc - 1}")
        ev_id = str(ev.get("event_id") or ev.get("id") or name).strip()
        ev_dedup_key = (ev_id, frame_idx)
        if ev_dedup_key in seen_event_keys:
            raise _ConsumerError("TIMING_CONTRACT_CONFLICT", "events", f"{variant_key}.events[{ei}] duplicate event {ev_id!r} at frame {frame_idx}")
        seen_event_keys.add(ev_dedup_key)
        if ev.get("category") != "visual_only" or ev.get("authoritative_damage") is not False:
            raise _ConsumerError(
                "TIMING_CONTRACT_CONFLICT",
                "events",
                f"{variant_key}.events[{ei}] must declare category='visual_only' and authoritative_damage=false",
            )
        if "time_ms_rational" not in ev:
            raise _ConsumerError("INVALID_EVENT_TIMESTAMP", "events", f"{variant_key}.events[{ei}] missing time_ms_rational")
        t_ev_q = _parse_rational(
            ev["time_ms_rational"],
            field_name=f"{variant_key}.events[{ei}].time_ms_rational",
            code="INVALID_EVENT_TIMESTAMP",
            section="events",
            allow_zero=True,
        )
        if t_ev_q > comp_dur_q:
            raise _ConsumerError(
                "INVALID_EVENT_TIMESTAMP",
                "events",
                f"{variant_key}.events[{ei}] time {_format_fraction(t_ev_q)} > composite duration {_format_fraction(comp_dur_q)}",
            )
        _check_numeric_mirror(
            ev.get("time_ms"),
            t_ev_q,
            field_name=f"{variant_key}.events[{ei}].time_ms",
            tolerance=NUMERIC_MIRROR_TOLERANCE_MS,
            code="INVALID_EVENT_TIMESTAMP",
        )
        events.append({"name": name, "frame": frame_idx, "t_q": t_ev_q, "category": "visual_only", "authoritative_damage": False})

    return {
        "body_clip_ref": body_clip_ref,
        "body_frame_count": body_fc,
        "body_fps_q": body_fps_q,
        "body_dur_q": body_dur_q,
        "body_loop": body_loop,
        "body_hold": body_hold,
        "comp_dur_q": comp_dur_q,
        "layers": layers,
        "events": events,
    }


def _resolve_anchor_world_pos(
    *,
    raw_anchor: str | None,
    layer_spec: dict[str, Any] | None,
    skill_anchors: dict[str, Any] | None,
    body_transform: dict[str, Any],
) -> tuple[str, list[float]]:
    if raw_anchor is None or not str(raw_anchor).strip():
        req_anchor = "body_center"
    else:
        req_anchor = str(raw_anchor).strip().lower()
    if req_anchor in VFX_ANCHOR_ALIASES:
        canon = VFX_ANCHOR_ALIASES[req_anchor]
    elif req_anchor in SUPPORTED_VFX_ANCHORS:
        canon = req_anchor
    else:
        raise _ConsumerError("VFX_ANCHOR_UNRESOLVED", "anchor", f"Unknown VFX anchor {raw_anchor!r}")

    u_scale = float(body_transform["uniform_scale"])
    lw, lh = int(body_transform["logical_size"][0]), int(body_transform["logical_size"][1])
    lpx, lpy = int(body_transform["logical_pivot"][0]), int(body_transform["logical_pivot"][1])
    bx0, by0, bx1, by1 = (float(v) for v in body_transform["landmark_bbox"])
    body_tl_x = -float(lpx)
    body_tl_y = -float(lpy)

    ls = layer_spec if isinstance(layer_spec, dict) else {}
    sa = skill_anchors if isinstance(skill_anchors, dict) else {}
    bt_named = body_transform.get("named_anchors") if isinstance(body_transform.get("named_anchors"), dict) else {}

    candidates: list[tuple[str, Any, str | None]] = []
    if ls.get("anchor_point") is not None:
        candidates.append(("vfx_layer.anchor_point", ls["anchor_point"], ls.get("coordinate_space") or sa.get("coordinate_space")))
    sa_pts = sa.get("points") if isinstance(sa.get("points"), dict) else {}
    if canon in sa_pts:
        candidates.append((f"skill.anchors.points.{canon}", sa_pts[canon], sa.get("coordinate_space")))
    elif req_anchor in sa_pts:
        candidates.append((f"skill.anchors.points.{req_anchor}", sa_pts[req_anchor], sa.get("coordinate_space")))
    elif canon in sa and isinstance(sa[canon], (dict, list, tuple)):
        candidates.append((f"skill.anchors.{canon}", sa[canon], sa.get("coordinate_space")))
    if canon in bt_named:
        candidates.append((f"body_transform.named_anchors.{canon}", bt_named[canon], body_transform.get("coordinate_space")))

    def _parse_entry(src: str, entry: Any, default_space: str | None) -> tuple[float, float, str]:
        if isinstance(entry, dict):
            rx, ry = entry.get("x"), entry.get("y")
            space = str(entry.get("coordinate_space") or default_space or "").strip().lower()
        elif isinstance(entry, (list, tuple)) and len(entry) == 2:
            rx, ry = entry[0], entry[1]
            space = str(default_space or "").strip().lower()
        else:
            raise _ConsumerError("ANCHOR_CONTRACT_CONFLICT", "anchor", f"Malformed anchor definition at {src}: {entry!r}")
        if not (_is_num(rx) and _is_num(ry)):
            raise _ConsumerError("ANCHOR_CONTRACT_CONFLICT", "anchor", f"Non-finite anchor coordinates at {src}: {entry!r}")
        if space not in SUPPORTED_COORDINATE_SPACES:
            raise _ConsumerError("ANCHOR_CONTRACT_CONFLICT", "anchor", f"Unsupported coordinate_space {space!r} at {src}")
        return float(rx), float(ry), space

    def _to_logical(ax_raw: float, ay_raw: float, space: str) -> tuple[float, float]:
        if space == "native":
            return ax_raw * u_scale, ay_raw * u_scale
        if space == "logical":
            return ax_raw, ay_raw
        lb_x0, lb_y0 = bx0 * u_scale, by0 * u_scale
        lb_w, lb_h = (bx1 - bx0) * u_scale, (by1 - by0) * u_scale
        return lb_x0 + ax_raw * lb_w, lb_y0 + ay_raw * lb_h

    if candidates:
        parsed = [_parse_entry(src, entry, dsp) for src, entry, dsp in candidates]
        ax_l0, ay_l0 = _to_logical(*parsed[0])
        for ci in range(1, len(parsed)):
            ax_ci, ay_ci = _to_logical(*parsed[ci])
            if abs(ax_ci - ax_l0) > 1e-3 or abs(ay_ci - ay_l0) > 1e-3:
                raise _ConsumerError(
                    "ANCHOR_CONTRACT_CONFLICT",
                    "anchor",
                    f"Anchor '{canon}' conflict between {candidates[0][0]} and {candidates[ci][0]}",
                )
        world_x = body_tl_x + ax_l0
        world_y = body_tl_y + ay_l0
    elif canon == "ground":
        world_x, world_y = 0.0, 0.0
    elif canon == "body_center":
        cx_log = 0.5 * (bx0 + bx1) * u_scale
        cy_log = 0.5 * (by0 + by1) * u_scale
        world_x = body_tl_x + cx_log
        world_y = body_tl_y + cy_log
    elif canon in _COORD_REQUIRED_ANCHORS:
        raise _ConsumerError(
            "ANCHOR_CONTRACT_CONFLICT",
            "anchor",
            f"Named anchor '{canon}' requires explicit coordinates (native/logical/normalized); silent center fallback forbidden",
        )
    else:
        raise _ConsumerError("VFX_ANCHOR_UNRESOLVED", "anchor", f"Unresolved anchor '{canon}'")

    loc_raw = ls.get("local_offset") or ls.get("offset") or (0.0, 0.0)
    wld_raw = ls.get("world_offset") or (0.0, 0.0)
    if not (isinstance(loc_raw, (list, tuple)) and len(loc_raw) == 2 and _is_num(loc_raw[0]) and _is_num(loc_raw[1])):
        raise _ConsumerError("ANCHOR_CONTRACT_CONFLICT", "anchor", f"Invalid local_offset for anchor '{canon}': {loc_raw!r}")
    if not (isinstance(wld_raw, (list, tuple)) and len(wld_raw) == 2 and _is_num(wld_raw[0]) and _is_num(wld_raw[1])):
        raise _ConsumerError("ANCHOR_CONTRACT_CONFLICT", "anchor", f"Invalid world_offset for anchor '{canon}': {wld_raw!r}")
    final_x = round(world_x + float(loc_raw[0]) + float(wld_raw[0]), 3)
    final_y = round(world_y + float(loc_raw[1]) + float(wld_raw[1]), 3)
    _ = (lw, lh)  # validated above
    return canon, [final_x, final_y]


def _resolve_frame_index_exact(
    t_q: Fraction,
    *,
    frame_count: int,
    fps_q: Fraction,
    start_q: Fraction,
    loop: bool,
    hold: bool,
) -> int | None:
    if t_q < start_q:
        return None
    rel_ms_q = t_q - start_q
    raw_idx_q = (rel_ms_q * fps_q) / _THOUSAND
    idx = raw_idx_q.numerator // raw_idx_q.denominator
    if idx < 0:
        return None
    if loop:
        return idx % frame_count
    if idx < frame_count:
        return idx
    if hold:
        return frame_count - 1
    return None


def _build_boundary_union(timing: dict[str, Any]) -> tuple[list[Fraction], list[int], list[list[int]]]:
    ts: set[Fraction] = {Fraction(0, 1)}
    comp_dur_q: Fraction = timing["comp_dur_q"]
    b_fc: int = timing["body_frame_count"]
    b_fps_q: Fraction = timing["body_fps_q"]
    b_step_q = _THOUSAND / b_fps_q
    b_dur_q: Fraction = timing["body_dur_q"]
    b_loop: bool = timing["body_loop"]

    if b_loop:
        max_k = int((comp_dur_q * b_fps_q) // _THOUSAND) + 1
        for k in range(max_k):
            t = Fraction(k, 1) * b_step_q
            if t <= comp_dur_q:
                ts.add(t)
    else:
        for k in range(b_fc):
            t = Fraction(k, 1) * b_step_q
            if t <= comp_dur_q:
                ts.add(t)
        ts.add(b_dur_q)

    layer_expected: list[list[int]] = []
    for layer in timing["layers"]:
        s_q: Fraction = layer["start_q"]
        v_fc: int = layer["frame_count"]
        v_fps_q: Fraction = layer["fps_q"]
        v_step_q = _THOUSAND / v_fps_q
        v_end_q: Fraction = layer["end_q"]
        if s_q <= comp_dur_q:
            ts.add(s_q)
        if layer["loop"]:
            if s_q < comp_dur_q:
                max_vk = int(((comp_dur_q - s_q) * v_fps_q) // _THOUSAND) + 1
                for k in range(max_vk):
                    vt = s_q + Fraction(k, 1) * v_step_q
                    if vt <= comp_dur_q:
                        ts.add(vt)
                if max_vk >= v_fc:
                    layer_expected.append(list(range(v_fc)))
                else:
                    layer_expected.append(sorted({k % v_fc for k in range(max_vk)}))
            else:
                layer_expected.append(list(range(v_fc)))
        else:
            for k in range(v_fc):
                vt = s_q + Fraction(k, 1) * v_step_q
                if vt <= comp_dur_q:
                    ts.add(vt)
            if not layer["hold"] and v_end_q <= comp_dur_q:
                ts.add(v_end_q)
            layer_expected.append(list(range(v_fc)))

    for ev in timing["events"]:
        ts.add(ev["t_q"])
    ts.add(comp_dur_q)

    if len(ts) > MAX_TIMELINE_SAMPLES:
        raise _ConsumerError(
            "INVALID_PLAYBACK_TIMING",
            "timeline",
            f"Boundary-union sample count {len(ts)} exceeds MAX_TIMELINE_SAMPLES={MAX_TIMELINE_SAMPLES}",
        )
    return sorted(ts), list(range(b_fc)), layer_expected


def _coverage_record(expected: list[int], visited_seq: list[int]) -> dict[str, Any]:
    exp_set = sorted(set(expected))
    counter = Counter(visited_seq)
    vis_set = sorted(counter.keys())
    missing = sorted(set(exp_set) - set(vis_set))
    unexpected = sorted(set(vis_set) - set(exp_set))
    return {
        "expected": exp_set,
        "visited": vis_set,
        "missing": missing,
        "unexpected": unexpected,
        "expected_count": len(exp_set),
        "visited_count": len(vis_set),
        "sample_visits_total": len(visited_seq),
        "duplicate_visits": sum(max(0, c - 1) for c in counter.values()),
        "visit_counts": {str(k): int(counter[k]) for k in vis_set},
        "ok": (len(missing) == 0 and len(unexpected) == 0 and len(exp_set) > 0),
    }


def _simulate_event_crossings(
    events: list[dict[str, Any]],
    comp_dur_q: Fraction,
) -> list[dict[str, Any]]:
    fired_records: list[dict[str, Any]] = []
    if not events:
        return fired_records

    dt_base = Fraction(1000, 60)  # exact 60Hz tick
    for ev in events:
        speed_results: dict[str, int] = {}
        for sp in _DEFAULT_SPEEDS:
            sp_key = f"{float(sp):g}x"
            dt = dt_base * sp
            prev_t = Fraction(-1, 1)
            cur_t = Fraction(0, 1)
            fires = 0
            limit = comp_dur_q + dt
            while cur_t <= limit:
                if prev_t < ev["t_q"] <= cur_t:
                    fires += 1
                prev_t = cur_t
                cur_t = cur_t + dt
            speed_results[sp_key] = fires
        # Large single dt jump across entire clip
        jump_fires = 1 if Fraction(-1, 1) < ev["t_q"] <= (comp_dur_q + Fraction(500, 1)) else 0
        speed_results["large_dt_jump"] = jump_fires
        fired_records.append(
            {
                "name": ev["name"],
                "frame": ev["frame"],
                "t_ms": _format_fraction(ev["t_q"]),
                "t_ms_float": round(float(ev["t_q"]), 6),
                "category": "visual_only",
                "authoritative_damage": False,
                "crossings_by_speed": speed_results,
                "ok": all(v == 1 for v in speed_results.values()),
            }
        )
    return fired_records


def _is_cross_phase_ref(ref: str, *, target_phase_id: str) -> tuple[bool, str | None]:
    if ref.startswith("character/manifest.json#"):
        return True, "PHASE_FALLBACK_TO_PHASE1"
    m = _PHASE_PATH_RE.match(ref)
    if m:
        ref_pid = m.group(1)
        if ref_pid != target_phase_id:
            if ref_pid == "phase_1":
                return True, "PHASE_FALLBACK_TO_PHASE1"
            return True, "PHASE_VARIANT_CONTRACT_CONFLICT"
    return False, None


def consume_runtime_package(package_path: Path | str) -> dict[str, Any]:
    """Independently consume and verify a serialized minimal runtime ZIP or directory.

    Returns ``{ok, production_ok, blocker_codes, blockers, summary, variants}``.
    """
    pkg = Path(package_path)
    blockers: list[dict[str, str]] = []
    seen_blockers: set[tuple[str, str, str]] = set()

    def _add(code: str, section: str, message: str) -> None:
        key = (code, section, message)
        if key not in seen_blockers:
            seen_blockers.add(key)
            blockers.append({"code": code, "section": section, "message": message})

    def _finalize(summary: dict[str, Any], variants: list[dict[str, Any]]) -> dict[str, Any]:
        codes = sorted({b["code"] for b in blockers})
        ok = len(blockers) == 0
        return {
            "ok": ok,
            "production_ok": ok,
            "blocker_codes": codes,
            "blockers": blockers,
            "summary": summary,
            "variants": variants,
        }

    base_summary: dict[str, Any] = {
        "consumer": "independent_serialized_apl_consumer",
        "package_name": pkg.name,
        "character_id": None,
        "schema_version": None,
        "playback_contract_version": None,
        "timebase_unit": None,
        "checksums_checked": 0,
        "variants_executed": 0,
        "logical_samples_total": 0,
        "events_verified": 0,
        "source_frame_coverage_ok": False,
    }

    if not pkg.exists():
        _add("RUNTIME_CONTRACT_MISSING", "package", f"Runtime package not found: {pkg.name}")
        return _finalize(base_summary, [])

    tmp_ctx: tempfile.TemporaryDirectory[str] | None = None
    try:
        if pkg.is_file():
            if pkg.suffix.lower() != ".zip":
                _add("RUNTIME_CONTRACT_MISSING", "package", f"Expected runtime directory or .zip, got: {pkg.name}")
                return _finalize(base_summary, [])
            tmp_ctx = tempfile.TemporaryDirectory(prefix="apl_rt_consumer_")
            extract_dir = Path(tmp_ctx.name) / "pkg"
            extract_dir.mkdir(parents=True, exist_ok=True)
            _safe_extract_zip(pkg, extract_dir)
            if (extract_dir / "runtime_manifest.json").is_file():
                root = extract_dir
            else:
                subs = [p for p in extract_dir.iterdir() if p.is_dir()]
                if len(subs) == 1 and (subs[0] / "runtime_manifest.json").is_file():
                    root = subs[0]
                else:
                    _add("RUNTIME_CONTRACT_MISSING", "manifest", "runtime_manifest.json missing from runtime ZIP")
                    return _finalize(base_summary, [])
        elif pkg.is_dir():
            if pkg.is_symlink():
                _add("SYMLINK_REJECTED", "security", f"Symlink runtime package directory rejected: {pkg.name}")
                return _finalize(base_summary, [])
            root = pkg.resolve()
        else:
            _add("RUNTIME_CONTRACT_MISSING", "package", f"Invalid package path: {pkg.name}")
            return _finalize(base_summary, [])

        rm_path = root / "runtime_manifest.json"
        if not rm_path.is_file():
            _add("RUNTIME_CONTRACT_MISSING", "manifest", "runtime_manifest.json missing")
            return _finalize(base_summary, [])

        rm = _load_json_strict(rm_path, rel_label="runtime_manifest.json")
        if not isinstance(rm, dict):
            _add("RUNTIME_CONTRACT_MISSING", "manifest", "runtime_manifest.json must be a JSON object")
            return _finalize(base_summary, [])

        cid = rm.get("character_id")
        sv = rm.get("schema_version")
        pcv = rm.get("playback_contract_version")
        tbu = rm.get("timebase_unit")
        pk = rm.get("package_kind")
        base_summary.update(
            {
                "character_id": cid if isinstance(cid, str) else None,
                "schema_version": sv,
                "playback_contract_version": pcv,
                "timebase_unit": tbu,
            }
        )

        if sv != EXPECTED_SCHEMA_VERSION:
            _add("RUNTIME_SCHEMA_UNSUPPORTED", "manifest", f"Unsupported schema_version={sv!r}; expected {EXPECTED_SCHEMA_VERSION!r}")
        if pk != EXPECTED_PACKAGE_KIND:
            _add("RUNTIME_SCHEMA_UNSUPPORTED", "manifest", f"Unsupported package_kind={pk!r}; expected {EXPECTED_PACKAGE_KIND!r}")
        if pcv != EXPECTED_PLAYBACK_CONTRACT_VERSION:
            _add(
                "PLAYBACK_CONTRACT_UNSUPPORTED",
                "manifest",
                f"Unsupported playback_contract_version={pcv!r}; expected {EXPECTED_PLAYBACK_CONTRACT_VERSION!r}",
            )
        if tbu != EXPECTED_TIMEBASE_UNIT:
            _add(
                "PLAYBACK_CONTRACT_UNSUPPORTED",
                "manifest",
                f"Unsupported timebase_unit={tbu!r}; expected {EXPECTED_TIMEBASE_UNIT!r}",
            )

        exec_timings = rm.get("executable_timings")
        body_transforms = rm.get("body_transforms")
        if not isinstance(exec_timings, dict) or not exec_timings:
            _add("RUNTIME_CONTRACT_MISSING", "manifest", "runtime_manifest.executable_timings missing or empty")
        if not isinstance(body_transforms, dict) or not body_transforms:
            _add("BODY_TRANSFORM_MISSING", "manifest", "runtime_manifest.body_transforms missing or empty")

        if any(b["code"] in {"RUNTIME_SCHEMA_UNSUPPORTED", "PLAYBACK_CONTRACT_UNSUPPORTED"} for b in blockers):
            return _finalize(base_summary, [])
        if not isinstance(exec_timings, dict) or not exec_timings or not isinstance(body_transforms, dict) or not body_transforms:
            return _finalize(base_summary, [])

        # Integrity check: SHA256SUMS.txt & decoded RGBA hashes
        base_summary["checksums_checked"] = _validate_sha256sums(root, _add)
        rgba_map = rm.get("decoded_rgba_hashes")
        if isinstance(rgba_map, dict):
            for rel_png, exp_hash in sorted(rgba_map.items()):
                try:
                    p_png = _resolve_safe_path(root, rel_png, field_name="decoded_rgba_hashes")
                    _, _, actual_rgba = _validate_png_page(p_png, rel_png)
                    if actual_rgba != exp_hash:
                        _add("CHECKSUM_MISMATCH", "integrity", f"decoded RGBA SHA-256 mismatch for '{rel_png}'")
                except _ConsumerError as exc:
                    _add(exc.code, exc.section, exc.message)

        # Load supporting serialized manifests (strict JSON, no factory imports)
        char_states = _load_character_states(root)
        skill_set: dict[str, Any] = {}
        skills_map: dict[str, Any] = {}
        if (root / "skills" / "skill_set.json").is_file():
            ss_raw = _load_json_strict(root / "skills" / "skill_set.json", rel_label="skills/skill_set.json")
            if isinstance(ss_raw, dict):
                skill_set = ss_raw
                if isinstance(ss_raw.get("skills"), dict):
                    skills_map = ss_raw["skills"]

        phases_map: dict[str, Any] = {}
        if (root / "phases" / "phase_manifest.json").is_file():
            pm_raw = _load_json_strict(root / "phases" / "phase_manifest.json", rel_label="phases/phase_manifest.json")
            if isinstance(pm_raw, dict) and isinstance(pm_raw.get("phases"), dict):
                phases_map = pm_raw["phases"]

        components_map: dict[str, Any] = {}
        if (root / "effects" / "component_registry.json").is_file():
            cr_raw = _load_json_strict(root / "effects" / "component_registry.json", rel_label="effects/component_registry.json")
            if isinstance(cr_raw, dict) and isinstance(cr_raw.get("components"), dict):
                components_map = cr_raw["components"]

        # Validate all declared body_transforms strictly
        validated_bts: dict[str, dict[str, Any]] = {}
        for bt_key, bt_val in sorted(body_transforms.items()):
            try:
                validated_bts[bt_key] = _validate_body_transform(bt_val, key=bt_key)
            except _ConsumerError as exc:
                _add(exc.code, exc.section, exc.message)

        # Check phase ownership (incl. non-base combat_clips like defeat) & secondary mirrors
        phase_ownership = rm.get("phase_ownership") if isinstance(rm.get("phase_ownership"), dict) else {}
        for pid, prec in sorted(phases_map.items()):
            if not isinstance(prec, dict):
                continue
            po_entry = phase_ownership.get(pid)
            if isinstance(po_entry, dict) and po_entry.get("ok") is False:
                _add("PHASE_OWNERSHIP_VIOLATION", "phase", f"phase_ownership[{pid!r}].ok is false")
            raw_order = prec.get("order")
            is_base_phase = (_is_int(raw_order) and raw_order == 0) and (pid == "phase_1" or "phase_1" not in phases_map)
            if not is_base_phase:
                for clip_map_name in ("combat_clips", "state_clips", "clips"):
                    cmap = prec.get(clip_map_name)
                    if isinstance(cmap, dict):
                        for st_name, cref in sorted(cmap.items()):
                            ref_str = cref if isinstance(cref, str) else (
                                cref.get("atlas_manifest_path")
                                or cref.get("atlas_path")
                                or cref.get("atlas_manifest")
                                or cref.get("manifest")
                                or cref.get("ref")
                                or cref.get("path")
                                if isinstance(cref, dict) else None
                            )
                            if isinstance(ref_str, str) and ref_str.strip():
                                is_bad, bad_code = _is_cross_phase_ref(ref_str, target_phase_id=pid)
                                if is_bad:
                                    _add(
                                        bad_code or "PHASE_FALLBACK_TO_PHASE1",
                                        "phase",
                                        f"Non-base phase {pid!r} {clip_map_name}[{st_name!r}] points to cross-phase ref {ref_str!r}",
                                    )
                for p_ref_key in (
                    "manifest_ref",
                    "atlas_manifest",
                    "appearance_ref",
                    "transition_ref",
                    "normalized_appearance_path",
                    "phase_appearance_ref",
                    "normalized_transition_path",
                    "transition_animation_ref",
                ):
                    pref = prec.get(p_ref_key)
                    if isinstance(pref, str) and pref.strip():
                        is_bad, bad_code = _is_cross_phase_ref(pref, target_phase_id=pid)
                        if is_bad:
                            _add(
                                bad_code or "PHASE_FALLBACK_TO_PHASE1",
                                "phase",
                                f"Non-base phase {pid!r}.{p_ref_key} points to cross-phase ref {pref!r}",
                            )
            bt_key = f"phase:{pid}:idle"
            if "body_transform" in prec and prec["body_transform"] is not None:
                if bt_key not in validated_bts:
                    _add("BODY_TRANSFORM_MISSING", "phase", f"phases[{pid!r}].body_transform has no matching body_transforms[{bt_key!r}]")
                else:
                    try:
                        _check_transform_mirror_equal(validated_bts[bt_key], prec["body_transform"], label=f"phases.{pid}.body_transform")
                    except _ConsumerError as exc:
                        _add(exc.code, exc.section, exc.message)

        atlas_cache: dict[str, dict[str, Any]] = {}

        def _get_atlas(am_rel: str) -> dict[str, Any]:
            if am_rel not in atlas_cache:
                atlas_cache[am_rel] = _load_atlas_descriptor(root, am_rel)
            return atlas_cache[am_rel]

        # Derive exact expected executable variant keys independently from skills_map + phases_map
        expected_variants: list[tuple[str, str | None]] = []
        seen_expected: set[tuple[str, str | None]] = set()
        skills_in_any_phase: set[str] = set()
        for pid, prec in sorted(
            phases_map.items(),
            key=lambda kv: (kv[1].get("order", 0) if isinstance(kv[1], dict) and _is_int(kv[1].get("order")) else 0, kv[0]),
        ):
            if not isinstance(prec, dict):
                continue
            p_skills = list(dict.fromkeys([*(prec.get("active_skill_ids") or []), *(prec.get("common_skill_ids") or [])]))
            for sid_p in p_skills:
                if sid_p in skills_map and (sid_p, pid) not in seen_expected:
                    seen_expected.add((sid_p, pid))
                    expected_variants.append((sid_p, pid))
                    skills_in_any_phase.add(sid_p)
        for sid_p in sorted(skills_map.keys()):
            srec_p = skills_map[sid_p] if isinstance(skills_map[sid_p], dict) else {}
            for pid_raw in srec_p.get("phase_ids") or []:
                pid_s = str(pid_raw)
                if not pid_s:
                    continue
                if pid_s not in phases_map:
                    _add("RUNTIME_REF_UNRESOLVED", "phase", f"Skill {sid_p!r} declares phase_ids entry {pid_s!r} missing from phase_manifest.json")
                    skills_in_any_phase.add(sid_p)
                    continue
                if (sid_p, pid_s) not in seen_expected:
                    seen_expected.add((sid_p, pid_s))
                    expected_variants.append((sid_p, pid_s))
                    skills_in_any_phase.add(sid_p)
        for sid_p in sorted(skills_map.keys()):
            if sid_p not in skills_in_any_phase and (sid_p, None) not in seen_expected:
                seen_expected.add((sid_p, None))
                expected_variants.append((sid_p, None))

        expected_variant_keys: set[str] = {f"{s}@{p}" if p else s for s, p in expected_variants}
        if skills_map:
            for missing_vk in sorted(expected_variant_keys - set(exec_timings.keys())):
                _add(
                    "RUNTIME_CONTRACT_MISSING",
                    "timing",
                    f"Missing required runtime_manifest.executable_timings[{missing_vk!r}]",
                )
            for extra_vk in sorted(set(exec_timings.keys()) - expected_variant_keys):
                _add(
                    "PHASE_VARIANT_CONTRACT_CONFLICT" if "@" in extra_vk else "TIMING_CONTRACT_CONFLICT",
                    "timing",
                    f"Orphan/unknown runtime_manifest.executable_timings key {extra_vk!r}",
                )
        if "character:idle" not in validated_bts:
            _add("BODY_TRANSFORM_MISSING", "transform", "Missing required body_transforms['character:idle']")

        # Execute playback strictly from declared executable_timings + body_transforms
        variants_out: list[dict[str, Any]] = []
        all_cov_ok = True
        total_samples = 0
        total_events = 0
        non_phase_checked: set[str] = set()

        for vkey in sorted(exec_timings.keys()):
            if "@" in vkey:
                sid, phase_id = vkey.split("@", 1)
                phase_id = phase_id or None
            else:
                sid, phase_id = vkey, None

            srec = skills_map.get(sid) if isinstance(skills_map.get(sid), dict) else {}
            state_name = (srec.get("clip_refs") or {}).get("body_state") if isinstance(srec.get("clip_refs"), dict) else None
            bt_scope_key = f"skill:{vkey}"
            try:
                bt = validated_bts.get(bt_scope_key)
                if bt is None:
                    raise _ConsumerError("BODY_TRANSFORM_MISSING", "transform", f"Missing body_transforms[{bt_scope_key!r}]")
                parsed_t = _parse_and_validate_exec_timing(exec_timings[vkey], variant_key=vkey)

                # Phase ownership & anti-fallback checks FIRST (so cross-phase fallback is never masked by mirror diff)
                if phase_id is not None:
                    if phase_id not in phases_map:
                        raise _ConsumerError("PHASE_VARIANT_CONTRACT_CONFLICT", "phase", f"Variant {vkey!r} references unknown phase {phase_id!r}")
                    prec = phases_map[phase_id]
                    raw_order = prec.get("order")
                    if not _is_int(raw_order) or raw_order < 0:
                        raise _ConsumerError("PHASE_OWNERSHIP_VIOLATION", "phase", f"Phase {phase_id!r} missing valid integer order")
                    is_base = (raw_order == 0) and (phase_id == "phase_1" or "phase_1" not in phases_map)
                    if not is_base:
                        is_bad, bad_code = _is_cross_phase_ref(parsed_t["body_clip_ref"], target_phase_id=phase_id)
                        if is_bad:
                            raise _ConsumerError(
                                bad_code or "PHASE_FALLBACK_TO_PHASE1",
                                "phase",
                                f"Non-base phase variant {vkey!r} cannot use body_clip_ref {parsed_t['body_clip_ref']!r}",
                            )
                    po_entry = phase_ownership.get(phase_id)
                    if not isinstance(po_entry, dict) or po_entry.get("ok") is not True:
                        raise _ConsumerError("PHASE_OWNERSHIP_VIOLATION", "phase", f"Variant {vkey!r} lacks verified phase_ownership[{phase_id!r}]")
                    if po_entry.get("owner_phase_id") is not None and po_entry.get("owner_phase_id") != phase_id:
                        raise _ConsumerError("PHASE_VARIANT_CONTRACT_CONFLICT", "phase", f"phase_ownership[{phase_id!r}] owner_phase_id mismatch")

                # Secondary mirror checks on skills/skill_set.json (record blockers without aborting anchor/VFX checks)
                try:
                    if phase_id is None and sid not in non_phase_checked:
                        non_phase_checked.add(sid)
                        if isinstance(srec.get("executable_timing"), dict):
                            _check_timing_mirror_equal(exec_timings[vkey], srec["executable_timing"], label=f"skills.{sid}.executable_timing")
                        if isinstance(srec.get("body_transform"), dict):
                            _check_transform_mirror_equal(bt, srec["body_transform"], label=f"skills.{sid}.body_transform")
                    elif phase_id is not None:
                        p_exec = srec.get("phase_executable_timings")
                        if isinstance(p_exec, dict) and phase_id in p_exec:
                            if not isinstance(p_exec[phase_id], dict):
                                raise _ConsumerError("PHASE_VARIANT_CONTRACT_CONFLICT", "phase", f"skills.{sid}.phase_executable_timings[{phase_id!r}] must be an object")
                            _check_timing_mirror_equal(exec_timings[vkey], p_exec[phase_id], label=f"skills.{sid}.phase_executable_timings.{phase_id}")
                        p_bt = srec.get("phase_body_transforms")
                        if isinstance(p_bt, dict) and phase_id in p_bt:
                            if not isinstance(p_bt[phase_id], dict):
                                raise _ConsumerError("PHASE_VARIANT_CONTRACT_CONFLICT", "phase", f"skills.{sid}.phase_body_transforms[{phase_id!r}] must be an object")
                            _check_transform_mirror_equal(bt, p_bt[phase_id], label=f"skills.{sid}.phase_body_transforms.{phase_id}")
                except _ConsumerError as mirror_exc:
                    _add(mirror_exc.code, mirror_exc.section, mirror_exc.message)

                # Resolve body atlas frames strictly from declared body_clip_ref
                bref = parsed_t["body_clip_ref"]
                if bref.startswith("character/manifest.json#"):
                    st_frag = bref.split("#", 1)[1]
                    if st_frag not in char_states:
                        raise _ConsumerError("RUNTIME_REF_UNRESOLVED", "atlas", f"Body state {bref!r} missing from character/manifest.json")
                    body_frames = char_states[st_frag]["frames"]
                else:
                    body_atlas = _get_atlas(bref)
                    am = body_atlas["manifest"]
                    if phase_id is not None:
                        am_owner = am.get("owner_phase_id")
                        if am_owner is not None and am_owner != phase_id:
                            raise _ConsumerError(
                                "PHASE_VARIANT_CONTRACT_CONFLICT",
                                "phase",
                                f"Atlas {bref!r} owner_phase_id={am_owner!r} conflicts with variant phase {phase_id!r}",
                            )
                    body_frames = body_atlas["frames"]

                if len(body_frames) != parsed_t["body_frame_count"]:
                    raise _ConsumerError(
                        "TIMING_CONTRACT_CONFLICT",
                        "timing",
                        f"{vkey} body_frame_count={parsed_t['body_frame_count']} != loaded atlas frames={len(body_frames)}",
                    )

                # Resolve VFX layers & named anchors
                s_vfx_layers = srec.get("vfx_layers") if isinstance(srec.get("vfx_layers"), list) else []
                s_anchors = srec.get("anchor_definitions") or srec.get("anchors")
                resolved_layers: list[dict[str, Any]] = []
                for li, layer in enumerate(parsed_t["layers"]):
                    eid = layer["effect_id"]
                    comp = components_map.get(eid)
                    if not isinstance(comp, dict):
                        raise _ConsumerError("RUNTIME_REF_UNRESOLVED", "vfx", f"{vkey} references unknown effect_id {eid!r}")
                    am_rel = comp.get("atlas_manifest_path")
                    if not isinstance(am_rel, str) or not am_rel:
                        raise _ConsumerError("RUNTIME_REF_UNRESOLVED", "vfx", f"Effect {eid!r} missing atlas_manifest_path")
                    v_atlas = _get_atlas(am_rel)
                    if len(v_atlas["frames"]) != layer["frame_count"]:
                        raise _ConsumerError(
                            "TIMING_CONTRACT_CONFLICT",
                            "vfx",
                            f"{vkey}.{layer['instance_id']} frame_count={layer['frame_count']} != loaded atlas frames={len(v_atlas['frames'])}",
                        )
                    layer_spec = None
                    inst_idx = layer["instance_index"]
                    if 0 <= inst_idx < len(s_vfx_layers) and isinstance(s_vfx_layers[inst_idx], dict):
                        cand = s_vfx_layers[inst_idx]
                        if cand.get("effect_id") == eid:
                            layer_spec = cand
                    anchor_name, anchor_world_pos = _resolve_anchor_world_pos(
                        raw_anchor=layer.get("anchor"),
                        layer_spec=layer_spec,
                        skill_anchors=s_anchors if isinstance(s_anchors, dict) else None,
                        body_transform=bt,
                    )
                    resolved_layers.append(
                        {
                            **layer,
                            "atlas_frames": v_atlas["frames"],
                            "anchor_name": anchor_name,
                            "anchor_world_pos": anchor_world_pos,
                        }
                    )

                # Build exact rational boundary union and step playback
                timestamps_q, body_expected, layer_expected = _build_boundary_union(parsed_t)
                body_visited: list[int] = []
                layer_visited: list[list[int]] = [[] for _ in resolved_layers]
                logical_samples: list[dict[str, Any]] = []
                tl_origin = [-int(bt["logical_pivot"][0]), -int(bt["logical_pivot"][1])]
                tl_size = [int(bt["logical_size"][0]), int(bt["logical_size"][1])]

                for t_q in timestamps_q:
                    b_idx = _resolve_frame_index_exact(
                        t_q,
                        frame_count=parsed_t["body_frame_count"],
                        fps_q=parsed_t["body_fps_q"],
                        start_q=Fraction(0, 1),
                        loop=parsed_t["body_loop"],
                        hold=parsed_t["body_hold"],
                    )
                    if b_idx is None:
                        b_idx = parsed_t["body_frame_count"] - 1
                    body_visited.append(b_idx)
                    b_frame = body_frames[b_idx]
                    active_layers: list[dict[str, Any]] = []
                    for rli, rlayer in enumerate(resolved_layers):
                        v_idx = _resolve_frame_index_exact(
                            t_q,
                            frame_count=rlayer["frame_count"],
                            fps_q=rlayer["fps_q"],
                            start_q=rlayer["start_q"],
                            loop=rlayer["loop"],
                            hold=rlayer["hold"],
                        )
                        if v_idx is not None:
                            layer_visited[rli].append(v_idx)
                            v_fr = rlayer["atlas_frames"][v_idx]
                            active_layers.append(
                                {
                                    "instance_index": rlayer["instance_index"],
                                    "instance_id": rlayer["instance_id"],
                                    "effect_id": rlayer["effect_id"],
                                    "frame_index": v_idx,
                                    "page": v_fr["page"],
                                    "rect": v_fr["rect"],
                                    "layer_order": rlayer["layer_order"],
                                    "anchor_name": rlayer["anchor_name"],
                                    "anchor_world_pos": rlayer["anchor_world_pos"],
                                }
                            )
                    logical_samples.append(
                        {
                            "t_ms": _format_fraction(t_q),
                            "t_ms_float": round(float(t_q), 6),
                            "body_frame_index": b_idx,
                            "body_page": b_frame["page"],
                            "body_rect": b_frame["rect"],
                            "transformed_origin": tl_origin,
                            "transformed_size": tl_size,
                            "active_layers": active_layers,
                        }
                    )

                body_cov = _coverage_record(body_expected, body_visited)
                vfx_covs: list[dict[str, Any]] = []
                if not body_cov["ok"]:
                    all_cov_ok = False
                    _add("BODY_FRAME_COVERAGE_INCOMPLETE", "coverage", f"{vkey} body missing={body_cov['missing']} unexpected={body_cov['unexpected']}")
                for rli, rlayer in enumerate(resolved_layers):
                    vc = _coverage_record(layer_expected[rli], layer_visited[rli])
                    vfx_covs.append(
                        {
                            "instance_index": rlayer["instance_index"],
                            "instance_id": rlayer["instance_id"],
                            "effect_id": rlayer["effect_id"],
                            **vc,
                        }
                    )
                    if not vc["ok"]:
                        all_cov_ok = False
                        _add("VFX_FRAME_COVERAGE_INCOMPLETE", "coverage", f"{vkey}.{rlayer['instance_id']} missing={vc['missing']} unexpected={vc['unexpected']}")

                events_fired = _simulate_event_crossings(parsed_t["events"], parsed_t["comp_dur_q"])
                for ef in events_fired:
                    if not ef["ok"]:
                        _add("EVENT_CROSSING_MISMATCH", "events", f"{vkey} event {ef['name']!r} crossings={ef['crossings_by_speed']}")
                total_events += len(events_fired)
                total_samples += len(logical_samples)

                end_idx = _resolve_frame_index_exact(
                    parsed_t["comp_dur_q"] + Fraction(100, 1),
                    frame_count=parsed_t["body_frame_count"],
                    fps_q=parsed_t["body_fps_q"],
                    start_q=Fraction(0, 1),
                    loop=parsed_t["body_loop"],
                    hold=parsed_t["body_hold"],
                )
                terminal_hold = {
                    "body_loop": parsed_t["body_loop"],
                    "body_hold_last_frame": parsed_t["body_hold"],
                    "end_t_ms": _format_fraction(parsed_t["comp_dur_q"]),
                    "terminal_body_frame_index": end_idx,
                    "holds_last_frame": bool(parsed_t["body_hold"] and end_idx == parsed_t["body_frame_count"] - 1),
                }

                variants_out.append(
                    {
                        "character_id": cid,
                        "variant_key": vkey,
                        "skill_id": sid,
                        "phase_id": phase_id,
                        "state": state_name,
                        "logical_samples": logical_samples,
                        "events_fired": events_fired,
                        "terminal_hold": terminal_hold,
                        "source_frame_coverage": {
                            "ok": body_cov["ok"] and all(v["ok"] for v in vfx_covs),
                            "body": body_cov,
                            "vfx_instances": vfx_covs,
                        },
                    }
                )
            except _ConsumerError as exc:
                all_cov_ok = False
                _add(exc.code, exc.section, exc.message)

        base_summary.update(
            {
                "variants_executed": len(variants_out),
                "logical_samples_total": total_samples,
                "events_verified": total_events,
                "source_frame_coverage_ok": all_cov_ok and len(variants_out) == len(exec_timings),
            }
        )
        return _finalize(base_summary, variants_out)
    except _ConsumerError as exc:
        _add(exc.code, exc.section, exc.message)
        return _finalize(base_summary, [])
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Independent serialized runtime contract consumer (zero factory imports)."
    )
    parser.add_argument("package_path", help="Path to minimal runtime ZIP or extracted directory")
    parser.add_argument("--json", action="store_true", help="Print full JSON result report")
    args = parser.parse_args(argv)

    result = consume_runtime_package(Path(args.package_path))
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        status = "CONSUMER_OK" if result["ok"] else "CONSUMER_BLOCKED"
        s = result["summary"]
        print(
            f"{status} character={s.get('character_id')} variants={s.get('variants_executed')} "
            f"samples={s.get('logical_samples_total')} blockers={result['blocker_codes']}"
        )
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
