"""Strict manifest schema, geometry, gutter, SHA-256, pixel QC, and security validator."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from character_pixel import CANONICAL_STATE_ORDER
from character_pixel.config import (
    IDENTITY_FIELD_NAMES,
    KNOWN_ACTION_EVENTS,
    RELATIVE_POSIX_RE,
    SNAKE_CASE_RE,
    VALID_TIERS,
    ConfigError,
    parse_hex_color,
    parse_json_strict,
    resolve_contained_path,
    sha256_file,
)
from character_pixel.pipeline.chroma_key import compute_residual_chroma_mask

SCHEMA_VER_RE = re.compile(r"^[0-9]+\.[0-9]+(\.[0-9]+)?$")
SHA256_RE = re.compile(r"^[a-f0-9]{64}$")
CANONICAL_PAGE_KEY_RE = re.compile(r"^(?:0|[1-9][0-9]*)$")
SUPPORTED_MANIFEST_MAJORS = frozenset({"1", "2"})

FORBIDDEN_TIMESTAMP_KEYS = frozenset(
    {
        "created_at",
        "updated_at",
        "generated_at",
        "built_at",
        "timestamp",
        "build_time",
    }
)

ALLOWED_TOP_KEYS_V1 = frozenset(
    {
        "schema_version",
        "id",
        "tier",
        "cell",
        "pivot",
        "pages",
        "states",
        "is_alias",
        "alias_of",
        "source_lineage",
        "license",
    }
)
ALLOWED_TOP_KEYS_V2 = ALLOWED_TOP_KEYS_V1 | frozenset(
    {
        "profile",
        "profile_version",
        "identity",
        "gates",
        "event_cues",
        "vfx_separation_required",
        "runtime_contract_status",
    }
)
REQUIRED_TOP_KEYS = frozenset(
    {
        "schema_version",
        "id",
        "tier",
        "cell",
        "pivot",
        "pages",
        "states",
        "source_lineage",
        "license",
    }
)
ALLOWED_STATE_KEYS_V1 = frozenset({"frames", "fps", "loop", "hold", "events", "is_alias", "alias_of"})
ALLOWED_STATE_KEYS_V2 = ALLOWED_STATE_KEYS_V1 | frozenset(
    {
        "vfx_separation_required",
        "vfx_note",
        "event_cues",
        "airborne_frames",
        "frame_offsets",
    }
)
REQUIRED_STATE_KEYS = frozenset({"frames", "fps", "loop", "events"})
ALLOWED_LINEAGE_KEYS = frozenset({"origin", "reference_path", "reference_sha256", "inputs", "notes"})

SECRET_AND_ABS_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("abs_macos_path", re.compile(r"/Users/")),
    ("abs_linux_path", re.compile(r"/home/")),
    ("abs_windows_path", re.compile(r"[A-Za-z]:\\")),
    ("file_uri", re.compile(r"file://")),
    ("aws_key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("github_token", re.compile(r"gh[pousr]_[A-Za-z0-9_]{20,}")),
    ("google_api_key", re.compile(r"AIza[0-9A-Za-z\-_]{20,}")),
    ("openai_key", re.compile(r"sk-[A-Za-z0-9]{20,}")),
    ("private_key_block", re.compile(r"BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY")),
)


@dataclass
class ValidationResult:
    ok: bool
    errors: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)
    gates: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "error_count": len(self.errors),
            "warning_count": len(self.warnings),
            "errors": self.errors,
            "warnings": self.warnings,
            "gates": self.gates,
            "summary": self.summary,
        }


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _is_strict_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def _check_rel_posix(val: Any) -> bool:
    if not isinstance(val, str) or not val:
        return False
    if "\\" in val or val.startswith("/") or re.match(r"^[A-Za-z]:", val) or "../" in val or val == "..":
        return False
    return bool(RELATIVE_POSIX_RE.match(val))


def _rects_overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax < bx + bw and ax + aw > bx and ay < by + bh and ay + ah > by


def _rect_gutter_violation(
    a: tuple[int, int, int, int],
    b: tuple[int, int, int, int],
    min_gutter_px: int,
) -> bool:
    """Return True if two non-overlapping rects are closer than min_gutter_px (Chebyshev/axis separation)."""
    if min_gutter_px <= 0:
        return False
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    dx = max(0, max(ax - (bx + bw), bx - (ax + aw)))
    dy = max(0, max(ay - (by + bh), by - (ay + ah)))
    # Separation on at least one axis must be >= min_gutter_px
    return max(dx, dy) < min_gutter_px


def _scan_forbidden_strings(obj: Any, path: str, errors: list[dict[str, Any]]) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if str(k) in FORBIDDEN_TIMESTAMP_KEYS:
                errors.append(
                    {
                        "code": "FORBIDDEN_TIMESTAMP",
                        "path": f"{path}.{k}",
                        "message": f"Timestamp key forbidden: {k}",
                    }
                )
            _scan_forbidden_strings(v, f"{path}.{k}" if path else str(k), errors)
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            _scan_forbidden_strings(item, f"{path}[{i}]", errors)
    elif isinstance(obj, str):
        for pat_name, pat in SECRET_AND_ABS_PATTERNS:
            if pat.search(obj):
                errors.append(
                    {
                        "code": "FORBIDDEN_CONTENT",
                        "path": path,
                        "message": f"Manifest contains forbidden pattern ({pat_name})",
                    }
                )


def _compute_gates(
    *,
    technical_export_valid: bool,
    contract_compatible: bool,
    owner_approved: bool,
    has_aliases: bool,
    vfx_separation_required: bool,
    runtime_contract_status: str | None = None,
) -> dict[str, Any]:
    runtime_blocked = runtime_contract_status == "BLOCKED_RUNTIME_CONTRACT"
    production_ready = bool(
        technical_export_valid
        and contract_compatible
        and owner_approved
        and not has_aliases
        and not vfx_separation_required
        and not runtime_blocked
    )
    block_reasons: list[str] = []
    if not technical_export_valid:
        block_reasons.append("technical_export_invalid")
    if not contract_compatible:
        block_reasons.append("contract_not_verified_or_incompatible")
    if not owner_approved:
        block_reasons.append("owner_approval_missing")
    if has_aliases:
        block_reasons.append("contains_aliased_states")
    if vfx_separation_required:
        block_reasons.append("vfx_separation_required")
    if runtime_blocked:
        block_reasons.append("BLOCKED_RUNTIME_CONTRACT")

    return {
        "technical_export_valid": technical_export_valid,
        "contract_compatible": contract_compatible,
        "owner_approved": owner_approved,
        "production_ready": production_ready,
        "runtime_contract_status": runtime_contract_status or "UNVERIFIED",
        "block_reasons": block_reasons,
    }


def validate_bundle(
    manifest_or_dir: Path,
    *,
    schema_path: Path | None = None,
    strict_pixel: bool = True,
    key_color: str = "#00FF00",
    max_residual_chroma_pixels: int = 0,
    min_gutter_px: int = 1,
    allowed_events: frozenset[str] | None = KNOWN_ACTION_EVENTS,
    allow_multiple_events_per_frame: bool = False,
    profile_check: dict[str, Any] | None = None,
    owner_approved: bool = False,
) -> ValidationResult:
    """Validate a built Character-Pixel bundle against manifest schema, contract, and pixel QC rules."""
    target = Path(manifest_or_dir).resolve()
    if target.is_dir():
        bundle_dir = target
        manifest_path = bundle_dir / "manifest.json"
    else:
        manifest_path = target
        bundle_dir = manifest_path.parent

    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    def err(code: str, message: str, path: str = "") -> None:
        errors.append({"code": code, "path": path, "message": message})

    def warn(code: str, message: str, path: str = "") -> None:
        warnings.append({"code": code, "path": path, "message": message})

    if schema_path is not None and not Path(schema_path).is_file():
        err("SCHEMA_MISSING", f"Schema file not found: {Path(schema_path).name}")

    if not manifest_path.is_file():
        err("MANIFEST_MISSING", f"Manifest not found: {manifest_path.name}")
        gates = _compute_gates(
            technical_export_valid=False,
            contract_compatible=False,
            owner_approved=False,
            has_aliases=False,
            vfx_separation_required=False,
        )
        return ValidationResult(ok=False, errors=errors, warnings=warnings, summary={}, gates=gates)

    try:
        raw_text = manifest_path.read_text(encoding="utf-8")
        manifest, dup_keys = parse_json_strict(raw_text)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        err("INVALID_JSON", f"Failed to parse manifest JSON: {exc}")
        gates = _compute_gates(
            technical_export_valid=False,
            contract_compatible=False,
            owner_approved=False,
            has_aliases=False,
            vfx_separation_required=False,
        )
        return ValidationResult(ok=False, errors=errors, warnings=warnings, summary={}, gates=gates)

    for dk in dup_keys:
        err("DUPLICATE_KEY", f"Duplicate JSON object key detected: {dk!r}")

    if not isinstance(manifest, dict):
        err("SCHEMA_TYPE", "Manifest root must be a JSON object")
        gates = _compute_gates(
            technical_export_valid=False,
            contract_compatible=False,
            owner_approved=False,
            has_aliases=False,
            vfx_separation_required=False,
        )
        return ValidationResult(ok=False, errors=errors, warnings=warnings, summary={}, gates=gates)

    # Scan for forbidden timestamps, absolute paths, and secrets
    _scan_forbidden_strings(manifest, "", errors)

    # Schema version dispatch (v1.0.0 strict, v2.0.0 extended)
    schema_version = manifest.get("schema_version")
    schema_major = "1"
    if not isinstance(schema_version, str) or not SCHEMA_VER_RE.match(schema_version):
        err("SCHEMA_VERSION", f"Invalid schema_version: {schema_version!r}", "schema_version")
    else:
        schema_major = schema_version.split(".", 1)[0]
        if schema_major not in SUPPORTED_MANIFEST_MAJORS:
            err(
                "UNSUPPORTED_SCHEMA_VERSION",
                f"Unsupported manifest schema major version: {schema_version!r}",
                "schema_version",
            )

    allowed_top = ALLOWED_TOP_KEYS_V2 if schema_major == "2" else ALLOWED_TOP_KEYS_V1
    allowed_state = ALLOWED_STATE_KEYS_V2 if schema_major == "2" else ALLOWED_STATE_KEYS_V1

    # Top-level schema checks
    for k in sorted(REQUIRED_TOP_KEYS - set(manifest.keys())):
        err("SCHEMA_REQUIRED", f"Missing required top-level property: {k}", k)
    for k in sorted(set(manifest.keys()) - allowed_top):
        err("SCHEMA_ADDITIONAL_PROP", f"Unexpected top-level property: {k}", k)

    char_id = manifest.get("id")
    if not isinstance(char_id, str) or not SNAKE_CASE_RE.match(char_id):
        err("INVALID_ID", f"Character id must be ASCII snake_case: {char_id!r}", "id")

    tier = manifest.get("tier")
    if tier not in VALID_TIERS:
        err("INVALID_TIER", f"tier must be one of {VALID_TIERS}, got {tier!r}", "tier")

    cell = manifest.get("cell")
    cell_w = cell_h = 0
    if not (isinstance(cell, list) and len(cell) == 2 and all(_is_strict_int(v) and v >= 1 for v in cell)):
        err("INVALID_CELL", f"cell must be [w, h] positive integers, got {cell!r}", "cell")
    else:
        cell_w, cell_h = cell[0], cell[1]

    pivot = manifest.get("pivot")
    if not (isinstance(pivot, list) and len(pivot) == 2 and all(_is_strict_int(v) and v >= 0 for v in pivot)):
        err("INVALID_PIVOT", f"pivot must be [x, y] non-negative integers, got {pivot!r}", "pivot")
    elif cell_w > 0 and (pivot[0] > cell_w or pivot[1] > cell_h):
        err("PIVOT_OUT_OF_BOUNDS", f"pivot {pivot} exceeds cell {cell}", "pivot")

    has_aliases = bool(manifest.get("is_alias", False))
    if "is_alias" in manifest and not isinstance(manifest["is_alias"], bool):
        err("INVALID_IS_ALIAS", "is_alias must be boolean", "is_alias")
    if "alias_of" in manifest and (
        not isinstance(manifest["alias_of"], str) or not SNAKE_CASE_RE.match(manifest["alias_of"])
    ):
        err("INVALID_ALIAS_OF", "alias_of must be ASCII snake_case", "alias_of")

    # Optional v2 identity separation check
    if "identity" in manifest:
        ident = manifest["identity"]
        if not isinstance(ident, dict):
            err("INVALID_IDENTITY", "identity must be an object", "identity")
        else:
            for ik, iv in ident.items():
                if ik not in IDENTITY_FIELD_NAMES:
                    err("SCHEMA_ADDITIONAL_PROP", f"Unknown identity field: {ik}", f"identity.{ik}")
                elif not isinstance(iv, str) or not iv.strip():
                    err("INVALID_IDENTITY", f"identity.{ik} must be a non-empty string", f"identity.{ik}")

    vfx_sep_required = bool(manifest.get("vfx_separation_required", False))
    runtime_status = manifest.get("runtime_contract_status")
    if runtime_status is not None and not isinstance(runtime_status, str):
        err("INVALID_RUNTIME_STATUS", "runtime_contract_status must be string", "runtime_contract_status")

    # Validate license
    lic = manifest.get("license")
    if isinstance(lic, str):
        if not lic.strip():
            err("INVALID_LICENSE", "license string must be non-empty", "license")
    elif isinstance(lic, dict):
        allowed_lic = {"code", "assets", "notice"}
        for k in set(lic.keys()) - allowed_lic:
            err("SCHEMA_ADDITIONAL_PROP", f"Unexpected license property: {k}", f"license.{k}")
        for req in ("code", "assets"):
            if not isinstance(lic.get(req), str) or not lic[req].strip():
                err("INVALID_LICENSE", f"license.{req} must be a non-empty string", f"license.{req}")
    else:
        err("INVALID_LICENSE", "license must be a string or object", "license")

    # Validate source_lineage
    lineage = manifest.get("source_lineage")
    if not isinstance(lineage, dict):
        err("INVALID_LINEAGE", "source_lineage must be an object", "source_lineage")
    else:
        for k in set(lineage.keys()) - ALLOWED_LINEAGE_KEYS:
            err("SCHEMA_ADDITIONAL_PROP", f"Unexpected source_lineage key: {k}", f"source_lineage.{k}")
        if not isinstance(lineage.get("origin"), str) or not lineage["origin"].strip():
            err("INVALID_LINEAGE", "source_lineage.origin must be a non-empty string", "source_lineage.origin")
        if "reference_path" in lineage and not _check_rel_posix(lineage["reference_path"]):
            err("INVALID_PATH", "source_lineage.reference_path must be relative POSIX", "source_lineage.reference_path")
        if "reference_sha256" in lineage and (
            not isinstance(lineage["reference_sha256"], str)
            or not SHA256_RE.match(lineage["reference_sha256"])
        ):
            err("INVALID_SHA256", "source_lineage.reference_sha256 invalid", "source_lineage.reference_sha256")
        inputs = lineage.get("inputs")
        if not isinstance(inputs, list):
            err("INVALID_LINEAGE", "source_lineage.inputs must be an array", "source_lineage.inputs")
        else:
            for idx, inp in enumerate(inputs):
                ip = f"source_lineage.inputs[{idx}]"
                if not isinstance(inp, dict):
                    err("INVALID_LINEAGE", "input entry must be object", ip)
                    continue
                for k in set(inp.keys()) - {"state", "path", "sha256"}:
                    err("SCHEMA_ADDITIONAL_PROP", f"Unexpected input key: {k}", f"{ip}.{k}")
                if "state" in inp and (
                    not isinstance(inp["state"], str) or not SNAKE_CASE_RE.match(inp["state"])
                ):
                    err("INVALID_STATE_NAME", f"Invalid input state name: {inp['state']!r}", f"{ip}.state")
                if not _check_rel_posix(inp.get("path")):
                    err("INVALID_PATH", f"Invalid relative path: {inp.get('path')!r}", f"{ip}.path")
                if not isinstance(inp.get("sha256"), str) or not SHA256_RE.match(inp["sha256"]):
                    err("INVALID_SHA256", "Invalid input sha256", f"{ip}.sha256")

    # Validate pages (ordered page indexes + case collision checks)
    pages_raw = manifest.get("pages")
    pages_by_index: dict[int, dict[str, Any]] = {}
    ordered_page_indices: list[int] = []
    loaded_pages: dict[int, np.ndarray] = {}
    seen_page_paths: set[str] = set()
    seen_page_paths_lower: dict[str, str] = {}

    def _validate_page_entry(p_idx: int, entry: Any, p_path: str, require_index_field: bool) -> None:
        if not isinstance(entry, dict):
            err("INVALID_PAGE", "Page entry must be an object", p_path)
            return
        allowed = (
            {"index", "path", "width", "height", "sha256"}
            if require_index_field
            else {"path", "width", "height", "sha256"}
        )
        for k in set(entry.keys()) - allowed:
            err("SCHEMA_ADDITIONAL_PROP", f"Unexpected page key: {k}", f"{p_path}.{k}")
        if p_idx in pages_by_index:
            err("DUPLICATE_PAGE_INDEX", f"Duplicate page index: {p_idx}", p_path)
            return
        rel_path = entry.get("path")
        pw = entry.get("width")
        ph = entry.get("height")
        psha = entry.get("sha256")
        if not _check_rel_posix(rel_path):
            err("INVALID_PATH", f"Invalid page relative path: {rel_path!r}", f"{p_path}.path")
            return
        if rel_path in seen_page_paths:
            err("DUPLICATE_PAGE_PATH", f"Duplicate page path: {rel_path!r}", f"{p_path}.path")
        elif rel_path.lower() in seen_page_paths_lower:
            err(
                "CASE_COLLISION",
                f"Page path case collision: {seen_page_paths_lower[rel_path.lower()]!r} vs {rel_path!r}",
                f"{p_path}.path",
            )
        seen_page_paths.add(rel_path)
        seen_page_paths_lower[rel_path.lower()] = rel_path

        if not (_is_strict_int(pw) and 1 <= pw <= 1024):
            err("INVALID_PAGE_DIM", f"Page width must be 1..1024, got {pw!r}", f"{p_path}.width")
        if not (_is_strict_int(ph) and 1 <= ph <= 1024):
            err("INVALID_PAGE_DIM", f"Page height must be 1..1024, got {ph!r}", f"{p_path}.height")
        if not (isinstance(psha, str) and SHA256_RE.match(psha)):
            err("INVALID_SHA256", f"Invalid page sha256: {psha!r}", f"{p_path}.sha256")

        pages_by_index[p_idx] = {"path": rel_path, "width": pw, "height": ph, "sha256": psha}
        ordered_page_indices.append(p_idx)
        try:
            full_path = resolve_contained_path(bundle_dir, rel_path)
        except ConfigError as exc:
            err("PATH_TRAVERSAL", str(exc), f"{p_path}.path")
            return
        if not full_path.is_file():
            err("PAGE_MISSING", f"Atlas page file not found: {rel_path}", f"{p_path}.path")
            return

        actual_sha = sha256_file(full_path)
        if isinstance(psha, str) and actual_sha != psha:
            err(
                "SHA256_MISMATCH",
                f"Page {rel_path} sha256 mismatch (expected {psha[:12]}, got {actual_sha[:12]})",
                f"{p_path}.sha256",
            )

        try:
            with Image.open(full_path) as im:
                aw, ah = im.size
                if _is_strict_int(pw) and _is_strict_int(ph) and (aw != pw or ah != ph):
                    err(
                        "PAGE_SIZE_MISMATCH",
                        f"Page {rel_path} actual size {aw}x{ah} != manifest {pw}x{ph}",
                        p_path,
                    )
                if aw > 1024 or ah > 1024:
                    err("PAGE_OVER_1024", f"Page {rel_path} exceeds 1024x1024 ({aw}x{ah})", p_path)
                loaded_pages[p_idx] = np.array(im.convert("RGBA"), dtype=np.uint8)
        except OSError as exc:
            err("PAGE_UNREADABLE", f"Cannot open page PNG {rel_path}: {exc}", p_path)

    if isinstance(pages_raw, list):
        if len(pages_raw) < 1:
            err("INVALID_PAGES", "pages array must have at least 1 entry", "pages")
        for i, entry in enumerate(pages_raw):
            p_idx = entry.get("index") if isinstance(entry, dict) else None
            if not (_is_strict_int(p_idx) and p_idx >= 0):
                err("INVALID_PAGE_INDEX", f"pages[{i}].index must be non-negative int", f"pages[{i}].index")
                continue
            _validate_page_entry(p_idx, entry, f"pages[{i}]", require_index_field=True)
    elif isinstance(pages_raw, dict):
        if len(pages_raw) < 1:
            err("INVALID_PAGES", "pages object must have at least 1 entry", "pages")
        for k, entry in pages_raw.items():
            if not isinstance(k, str) or not CANONICAL_PAGE_KEY_RE.match(k):
                err(
                    "INVALID_PAGE_INDEX",
                    f"pages map key must be canonical non-negative integer string (no leading zeros): {k!r}",
                    f"pages.{k}",
                )
                continue
            _validate_page_entry(int(k), entry, f"pages.{k}", require_index_field=False)
    else:
        err("INVALID_PAGES", "pages must be an array or object", "pages")

    if pages_by_index:
        expected_indices = list(range(len(pages_by_index)))
        if sorted(pages_by_index.keys()) != expected_indices:
            err(
                "NON_SEQUENTIAL_PAGES",
                f"Page indices must be 0..{len(pages_by_index) - 1}, got {sorted(pages_by_index.keys())}",
                "pages",
            )
        elif isinstance(pages_raw, list) and ordered_page_indices != expected_indices:
            err(
                "UNORDERED_PAGES",
                f"Page array must be strictly ordered 0..{len(pages_by_index) - 1}, got {ordered_page_indices}",
                "pages",
            )

    # Validate states, case collisions, rects, overlaps, gutter, events, and pixel QC
    states_raw = manifest.get("states")
    key_rgb = parse_hex_color(key_color)
    rects_by_page: dict[int, list[tuple[tuple[int, int, int, int], str]]] = {}
    total_frames = 0
    total_semi_alpha = 0
    total_residual_chroma = 0
    gutter_violations = 0
    edge_touch_frames: list[str] = []
    state_frame_counts: dict[str, int] = {}
    seen_states_lower: dict[str, str] = {}

    if not isinstance(states_raw, dict) or not states_raw:
        err("INVALID_STATES", "states must be a non-empty object", "states")
    else:
        for st_name, st_entry in states_raw.items():
            sp = f"states.{st_name}"
            if not isinstance(st_name, str) or not SNAKE_CASE_RE.match(st_name):
                err("INVALID_STATE_NAME", f"State name must be ASCII snake_case: {st_name!r}", sp)
            if isinstance(st_name, str):
                if st_name.lower() in seen_states_lower and seen_states_lower[st_name.lower()] != st_name:
                    err(
                        "CASE_COLLISION",
                        f"State name case collision: {seen_states_lower[st_name.lower()]!r} vs {st_name!r}",
                        sp,
                    )
                seen_states_lower[st_name.lower()] = st_name

            if not isinstance(st_entry, dict):
                err("INVALID_STATE", "State entry must be an object", sp)
                continue
            for req in sorted(REQUIRED_STATE_KEYS - set(st_entry.keys())):
                err("SCHEMA_REQUIRED", f"Missing required state property: {req}", f"{sp}.{req}")
            for extra in sorted(set(st_entry.keys()) - allowed_state):
                err("SCHEMA_ADDITIONAL_PROP", f"Unexpected state property: {extra}", f"{sp}.{extra}")

            if st_entry.get("is_alias"):
                has_aliases = True
            if st_entry.get("vfx_separation_required"):
                vfx_sep_required = True

            fps = st_entry.get("fps")
            if not (_is_strict_number(fps) and fps > 0):
                err("INVALID_FPS", f"fps must be > 0, got {fps!r}", f"{sp}.fps")
            if not isinstance(st_entry.get("loop"), bool):
                err("INVALID_LOOP", "loop must be boolean", f"{sp}.loop")
            if "hold" in st_entry and not isinstance(st_entry["hold"], bool):
                err("INVALID_HOLD", "hold must be boolean", f"{sp}.hold")

            frames = st_entry.get("frames")
            if not isinstance(frames, list) or len(frames) < 1:
                err("INVALID_FRAMES", "frames must be a non-empty list", f"{sp}.frames")
                continue

            state_frame_counts[st_name] = len(frames)
            total_frames += len(frames)

            # Validate events (unknown event rejection + duplicate rejection)
            events = st_entry.get("events")
            if not isinstance(events, list):
                err("INVALID_EVENTS", "events must be an array", f"{sp}.events")
            else:
                seen_events: set[tuple[str, int]] = set()
                seen_event_frames: set[int] = set()
                for e_idx, ev in enumerate(events):
                    ep = f"{sp}.events[{e_idx}]"
                    if not isinstance(ev, dict):
                        err("INVALID_EVENT", "event must be object", ep)
                        continue
                    for extra in set(ev.keys()) - {"name", "frame"}:
                        err("SCHEMA_ADDITIONAL_PROP", f"Unexpected event key: {extra}", f"{ep}.{extra}")
                    ev_name = ev.get("name")
                    ev_frame = ev.get("frame")
                    if not isinstance(ev_name, str) or not SNAKE_CASE_RE.match(ev_name):
                        err("INVALID_EVENT_NAME", f"Invalid event name: {ev_name!r}", f"{ep}.name")
                    elif allowed_events is not None and ev_name not in allowed_events:
                        err(
                            "UNKNOWN_EVENT",
                            f"Unknown action event {ev_name!r}; allowed: {', '.join(sorted(allowed_events))}",
                            f"{ep}.name",
                        )
                    if not (_is_strict_int(ev_frame) and 0 <= ev_frame < len(frames)):
                        err(
                            "EVENT_OUT_OF_RANGE",
                            f"Event frame {ev_frame!r} out of [0, {len(frames) - 1}]",
                            f"{ep}.frame",
                        )
                    elif isinstance(ev_name, str):
                        pair = (ev_name, ev_frame)
                        if pair in seen_events:
                            err("DUPLICATE_EVENT", f"Duplicate event {pair}", ep)
                        elif not allow_multiple_events_per_frame and ev_frame in seen_event_frames:
                            err(
                                "DUPLICATE_EVENT_FRAME",
                                f"Multiple events on frame {ev_frame} in state '{st_name}'",
                                ep,
                            )
                        seen_events.add(pair)
                        seen_event_frames.add(ev_frame)

            # Validate every frame tuple, bounds, overlap, gutter, and pixel QC
            for f_idx, tup in enumerate(frames):
                fp = f"{sp}.frames[{f_idx}]"
                if not (isinstance(tup, list) and len(tup) == 5 and all(_is_strict_int(v) for v in tup)):
                    err("INVALID_FRAME_TUPLE", f"Frame tuple must be 5 ints [x,y,w,h,page], got {tup!r}", fp)
                    continue
                x, y, w, h, p_idx = tup
                if x < 0 or y < 0 or w < 1 or h < 1 or p_idx < 0:
                    err("INVALID_RECT", f"Invalid rect values {tup}", fp)
                    continue
                if p_idx not in pages_by_index:
                    err("INVALID_PAGE_REF", f"Frame references missing page index {p_idx}", fp)
                    continue

                p_meta = pages_by_index[p_idx]
                pw, ph = p_meta["width"], p_meta["height"]
                if _is_strict_int(pw) and _is_strict_int(ph) and (x + w > pw or y + h > ph):
                    err("RECT_OUT_OF_BOUNDS", f"Rect [{x},{y},{w},{h}] exceeds page {p_idx} ({pw}x{ph})", fp)
                    continue

                rect = (x, y, w, h)
                label = f"{st_name}[{f_idx}]"
                prev_rects = rects_by_page.setdefault(p_idx, [])
                for other_rect, other_label in prev_rects:
                    if _rects_overlap(rect, other_rect):
                        err("RECT_OVERLAP", f"Rect {label} overlaps {other_label} on page {p_idx}", fp)
                    elif _rect_gutter_violation(rect, other_rect, min_gutter_px):
                        gutter_violations += 1
                        err(
                            "GUTTER_VIOLATION",
                            f"Rect {label} and {other_label} on page {p_idx} violate min gutter {min_gutter_px}px",
                            fp,
                        )
                prev_rects.append((rect, label))

                # Pixel-level QC directly on atlas page slice
                if p_idx in loaded_pages:
                    crop = loaded_pages[p_idx][y : y + h, x : x + w]
                    alpha = crop[:, :, 3]
                    opaque_mask = alpha > 0
                    opaque_cnt = int(opaque_mask.sum())
                    if opaque_cnt == 0:
                        err("EMPTY_FRAME", f"Frame {label} is completely transparent", fp)
                        continue
                    semi_cnt = int(((alpha > 0) & (alpha < 255)).sum())
                    total_semi_alpha += semi_cnt
                    if strict_pixel and semi_cnt > 0:
                        err("SEMI_ALPHA_VIOLATION", f"Frame {label} has {semi_cnt} semi-transparent pixel(s)", fp)

                    ys, xs = np.where(opaque_mask)
                    touches_edge = bool(
                        int(xs.min()) == 0
                        or int(ys.min()) == 0
                        or int(xs.max()) == w - 1
                        or int(ys.max()) == h - 1
                    )
                    if touches_edge:
                        edge_touch_frames.append(label)
                        err("EDGE_TOUCH_VIOLATION", f"Frame {label} touches outer cell boundary", fp)

                    res_chroma = int(compute_residual_chroma_mask(crop, key_rgb).sum())
                    total_residual_chroma += res_chroma
                    if res_chroma > max_residual_chroma_pixels:
                        err(
                            "RESIDUAL_CHROMA_VIOLATION",
                            f"Frame {label} has {res_chroma} residual chroma pixel(s) for {key_color}",
                            fp,
                        )

    missing_canonical = [s for s in CANONICAL_STATE_ORDER if s not in state_frame_counts]
    if missing_canonical:
        warn(
            "PARTIAL_CANONICAL_STATES",
            f"Bundle has {len(state_frame_counts)}/{len(CANONICAL_STATE_ORDER)} canonical states; missing: {', '.join(missing_canonical)}",
            "states",
        )

    # Fail-closed: also inspect sibling build_report.json (for v1.0.0 manifests that omit vfx flags)
    report_path = bundle_dir / "build_report.json"
    if not vfx_sep_required and report_path.is_file():
        try:
            rep_data, _ = parse_json_strict(report_path.read_text(encoding="utf-8"))
            if isinstance(rep_data, dict):
                norm_block = rep_data.get("normalization")
                if isinstance(norm_block, dict):
                    norm_summary = norm_block.get("summary")
                    if isinstance(norm_summary, dict) and norm_summary.get("vfx_separation_required_states"):
                        vfx_sep_required = True
                    norm_states = norm_block.get("states")
                    if not vfx_sep_required and isinstance(norm_states, dict):
                        for st_qc in norm_states.values():
                            if isinstance(st_qc, dict) and st_qc.get("vfx_separation_required"):
                                vfx_sep_required = True
                                break
        except (OSError, ValueError):
            pass

    technical_ok = len(errors) == 0
    contract_ok = False
    if profile_check is not None:
        contract_ok = bool(profile_check.get("contract_compatible", False))
        runtime_status = profile_check.get("runtime_contract_status", runtime_status)
    else:
        # Without explicit profile verification, contract_compatible stays fail-closed False
        contract_ok = False

    gates = _compute_gates(
        technical_export_valid=technical_ok,
        contract_compatible=contract_ok,
        owner_approved=bool(owner_approved),
        has_aliases=has_aliases,
        vfx_separation_required=vfx_sep_required,
        runtime_contract_status=runtime_status,
    )

    summary = {
        "id": char_id,
        "tier": tier,
        "schema_version": schema_version,
        "pages_count": len(pages_by_index),
        "states_count": len(state_frame_counts),
        "total_frames": total_frames,
        "state_frame_counts": state_frame_counts,
        "missing_canonical_states": missing_canonical,
        "total_semi_alpha_pixels": total_semi_alpha,
        "total_residual_chroma_pixels": total_residual_chroma,
        "gutter_violations": gutter_violations,
        "min_gutter_px": min_gutter_px,
        "edge_touch_frames": edge_touch_frames,
        "has_aliases": has_aliases,
        "vfx_separation_required": vfx_sep_required,
        "strict_pixel": strict_pixel,
    }
    return ValidationResult(
        ok=technical_ok,
        errors=errors,
        warnings=warnings,
        summary=summary,
        gates=gates,
    )
