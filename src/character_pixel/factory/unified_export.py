"""R6/R9: Standalone two-mode unified package export with strict production gates and safe atomic writes."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import Any

import numpy as np
from PIL import Image

from character_pixel.config import (
    atomic_write_json,
    find_repo_root,
    parse_json_strict,
    sha256_file,
)
from character_pixel.factory.orchestrator import list_jobs
from character_pixel.factory.phases import (
    _verify_normalized_atlas_bundle,
    load_phase_manifest,
    resolve_phase_art_status,
    validate_phase_manifest,
)
from character_pixel.factory.playback_contract import (
    PLAYBACK_CONTRACT_SCHEMA_VERSION,
    TIMEBASE_UNIT,
    is_cross_phase_or_base_ref,
    resolve_phase_ownership,
)
from character_pixel.factory.project import load_project, project_dir_for
from character_pixel.factory.security import (
    WINDOWS_RESERVED_NAMES,
    FactoryError,
    resolve_safe_path,
    validate_character_id,
    validate_image_file,
    validate_revision_id,
    validate_safe_relpath,
)
from character_pixel.factory.skills import (
    load_skill_set,
    reconcile_skill_registry,
    validate_skill_set,
)
from character_pixel.factory.vfx_components import (
    BODY_VFX_ENGINE_VALIDATED_KEY,
    BODY_VFX_REAL_ART_VALIDATED_KEY,
    MAX_OPAQUE_KEY_RATIO,
    compute_opaque_key_ratio,
    load_component_registry,
    load_normalized_component_frames,
    validate_vfx_components,
)
from character_pixel.pipeline.profiles import load_profile

UNIFIED_EXPORT_SCHEMA_VERSION = "1.0.0"
EXPORT_MODES: tuple[str, ...] = ("preview", "production")
MANAGED_EXPORT_MARKER_FILE = ".character_pixel_managed_export.json"

_PLACEHOLDER_SOURCE_KINDS: frozenset[str] = frozenset(
    {
        "debug_metadata",
        "placeholder",
        "synthetic_debug",
        "synthetic",
        "fixture",
        "mock",
        "fake",
        "preview_only",
    }
)
_FAKE_PROVIDERS: frozenset[str] = frozenset({"fake", "mock", "synthetic", "fixture", "stub", "placeholder"})
_WAITING_JOB_STATUSES: frozenset[str] = frozenset(
    {
        "PENDING",
        "WAITING_FOR_AGENT",
        "DISPATCH_PENDING",
        "RUNNING",
        "UNKNOWN_PROVIDER_RESULT",
        "NEEDS_REPAIR",
        "FAILED",
    }
)
_COMPLETED_JOB_STATUSES: frozenset[str] = frozenset({"GENERATED", "TECHNICAL_PASS", "REVIEW_PENDING", "APPROVED"})
_RASTER_SUFFIXES: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".webp"})


def validate_export_mode(mode: str) -> str:
    """Validate unified/runtime export mode ('preview' or 'production')."""
    if not isinstance(mode, str):
        raise FactoryError("INVALID_EXPORT_MODE", f"Export mode must be one of {EXPORT_MODES}, got {mode!r}")
    norm = mode.strip().lower()
    if norm not in EXPORT_MODES:
        raise FactoryError("INVALID_EXPORT_MODE", f"Export mode must be one of {EXPORT_MODES}, got {mode!r}")
    return norm


def _is_windows_reserved_segment(segment: str) -> bool:
    stem = segment.split(".", 1)[0].strip().upper()
    return stem in WINDOWS_RESERVED_NAMES


def _is_symlink_or_junction(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        if os.name == "nt" and hasattr(path, "is_junction") and path.is_junction():
            return True
    except OSError:
        return False
    return False


def _is_same_or_ancestor(candidate: Path, protected: Path) -> bool:
    """Return True if candidate == protected or protected is inside candidate."""
    try:
        protected.relative_to(candidate)
        return True
    except ValueError:
        return False


def _is_same_or_descendant(candidate: Path, protected: Path) -> bool:
    """Return True if candidate == protected or candidate is strictly inside protected."""
    try:
        candidate.relative_to(protected)
        return True
    except ValueError:
        return False


def build_managed_export_marker(character_id: str, package_kind: str) -> dict[str, Any]:
    """Build deterministic marker payload written inside managed export directories."""
    return {
        "character_id": validate_character_id(character_id),
        "managed_by": "character_pixel",
        "package_kind": str(package_kind),
        "schema_version": "1.0.0",
    }


def write_managed_export_marker(target_dir: Path, character_id: str, package_kind: str) -> Path:
    """Atomically write .character_pixel_managed_export.json inside target_dir."""
    marker_path = target_dir / MANAGED_EXPORT_MARKER_FILE
    atomic_write_json(marker_path, build_managed_export_marker(character_id, package_kind), sort_keys=True)
    return marker_path


def verify_managed_export_marker(target_dir: Path, character_id: str) -> dict[str, Any]:
    """Verify target_dir carries a valid managed-export marker matching character_id."""
    cid = validate_character_id(character_id)
    marker_path = target_dir / MANAGED_EXPORT_MARKER_FILE
    if not marker_path.is_file():
        return {"ok": False, "reason": "missing_marker"}
    if _is_symlink_or_junction(marker_path):
        return {"ok": False, "reason": "symlink_marker"}
    try:
        data, dup_keys = parse_json_strict(marker_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return {"ok": False, "reason": "malformed_marker"}
    if dup_keys or not isinstance(data, dict):
        return {"ok": False, "reason": "invalid_marker"}
    if data.get("managed_by") != "character_pixel":
        return {"ok": False, "reason": "wrong_owner"}
    if data.get("character_id") != cid:
        return {"ok": False, "reason": f"character_id_mismatch:{data.get('character_id')!r}!={cid!r}"}
    return {"ok": True, "marker": data}


def validate_safe_output_dir(
    output_dir: Path | str,
    *,
    projects_root: Path,
    character_id: str,
    allow_overwrite: bool = False,
    protected_paths: list[Path] | tuple[Path, ...] | None = None,
) -> Path:
    """Validate export output_dir before staging or replacing anything on disk.

    Rejects filesystem roots, user home dir (or its ancestors), repo root (or its ancestors),
    projects_root / project_dir (or their ancestors AND descendants — even with allow_overwrite!),
    symlinks/junctions, Windows reserved names, existing non-directory paths, non-empty
    directories when allow_overwrite=False, and non-empty UNMANAGED directories even when
    allow_overwrite=True (requires .character_pixel_managed_export.json matching character_id).
    """
    raw_str = str(output_dir)
    if not raw_str or not raw_str.strip() or "\x00" in raw_str:
        raise FactoryError("UNSAFE_OUTPUT_DIR", "output_dir must be a non-empty path without NUL bytes")

    raw_path = Path(raw_str)
    if _is_symlink_or_junction(raw_path):
        raise FactoryError("SYMLINK_REJECTED", f"Symlink/junction output_dir rejected: {raw_path.name}")

    # Check unresolved path components for symlinks/junctions (skipping anchor)
    anchor_path = Path(raw_path.anchor) if raw_path.is_absolute() and raw_path.anchor else None
    check_parts = raw_path.parts[1:] if anchor_path is not None else raw_path.parts
    cur = anchor_path if anchor_path is not None else Path(".")
    for part in check_parts:
        if part in ("", "."):
            continue
        if part != ".." and _is_windows_reserved_segment(part):
            raise FactoryError("RESERVED_NAME", f"Windows reserved name forbidden in output_dir: {part!r}")
        cur = cur / part
        if _is_symlink_or_junction(cur):
            raise FactoryError("SYMLINK_REJECTED", f"Symlink/junction segment rejected in output_dir: {part!r}")

    out = raw_path.resolve()
    if out == out.parent:
        raise FactoryError("UNSAFE_OUTPUT_DIR", f"Refusing to export to filesystem root: {out}")

    home: Path | None = None
    try:
        home = Path.home().resolve()
    except RuntimeError:
        home = None
    if home is not None and _is_same_or_ancestor(out, home):
        raise FactoryError("UNSAFE_OUTPUT_DIR", "Refusing to export to user home directory or its ancestor")

    repo_root: Path | None = None
    try:
        repo_root = find_repo_root().resolve()
    except Exception:
        repo_root = None
    if repo_root is not None and _is_same_or_ancestor(out, repo_root):
        raise FactoryError("UNSAFE_OUTPUT_DIR", "Refusing to export to repository root or its ancestor")

    proot = Path(projects_root).resolve()
    pdir = project_dir_for(proot, character_id).resolve()
    if _is_same_or_ancestor(out, proot):
        raise FactoryError("UNSAFE_OUTPUT_DIR", "Refusing to export to projects_root or its ancestor")
    if _is_same_or_ancestor(out, pdir):
        raise FactoryError("UNSAFE_OUTPUT_DIR", "Refusing to export to project directory or its ancestor")

    # CP-05.2 P0: Protect descendants of projects_root, project_dir, project inputs, and caller-protected dirs!
    if out != proot and _is_same_or_descendant(out, proot):
        raise FactoryError(
            "PROTECTED_DESCENDANT_DIR",
            f"Refusing to export inside projects_root descendant: {out.name}",
        )
    if out != pdir and _is_same_or_descendant(out, pdir):
        raise FactoryError(
            "PROTECTED_DESCENDANT_DIR",
            f"Refusing to export inside project directory descendant: {out.name}",
        )
    for extra in protected_paths or ():
        ep = Path(extra).resolve()
        if _is_same_or_ancestor(out, ep):
            raise FactoryError("UNSAFE_OUTPUT_DIR", f"Refusing to export to protected path or ancestor: {ep.name}")
        if _is_same_or_descendant(out, ep):
            raise FactoryError("PROTECTED_DESCENDANT_DIR", f"Refusing to export inside protected descendant: {ep.name}")

    if out.exists() and not out.is_dir():
        raise FactoryError("UNSAFE_OUTPUT_DIR", f"output_dir exists and is not a directory: {out.name}")
    if out.exists() and any(out.iterdir()):
        if not allow_overwrite:
            raise FactoryError(
                "OVERWRITE_REFUSED",
                f"Export directory '{out.name}' is not empty; pass allow_overwrite=True to replace",
            )
        marker_chk = verify_managed_export_marker(out, character_id)
        if not marker_chk["ok"]:
            raise FactoryError(
                "UNMANAGED_OUTPUT_DIR",
                (
                    f"Refusing to overwrite non-empty unmanaged directory '{out.name}' "
                    f"(reason={marker_chk['reason']}; requires {MANAGED_EXPORT_MARKER_FILE} matching '{character_id}')"
                ),
            )
    return out


def _decoded_rgba_sha256(path: Path) -> str | None:
    try:
        with Image.open(path) as im:
            arr = np.array(im.convert("RGBA"), dtype=np.uint8)
        return hashlib.sha256(arr.tobytes()).hexdigest()
    except Exception:
        return None


def _scan_dir_security(src_dir: Path, *, label: str) -> list[dict[str, str]]:
    """Inspect a directory tree for symlinks, junctions, Windows reserved names, and case collisions."""
    issues: list[dict[str, str]] = []
    if not src_dir.is_dir():
        return issues
    for root, dirs, files in os.walk(src_dir, followlinks=False):
        rpath = Path(root)
        # Check directories
        seen_names: dict[str, str] = {}
        for d in sorted(dirs):
            if d.startswith("."):
                continue
            dpath = rpath / d
            if _is_symlink_or_junction(dpath):
                issues.append({"code": "SYMLINK_REJECTED", "section": label, "message": f"Symlink/junction dir in {label}: {d}"})
                continue
            if _is_windows_reserved_segment(d):
                issues.append({"code": "RESERVED_NAME", "section": label, "message": f"Reserved name dir in {label}: {d}"})
            low = d.lower()
            if low in seen_names and seen_names[low] != d:
                issues.append(
                    {
                        "code": "CASE_COLLISION",
                        "section": label,
                        "message": f"Case collision in {label}: {seen_names[low]!r} vs {d!r}",
                    }
                )
            seen_names[low] = d
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not _is_symlink_or_junction(rpath / d))

        for fname in sorted(files):
            if fname.startswith("."):
                continue
            fpath = rpath / fname
            if _is_symlink_or_junction(fpath):
                issues.append({"code": "SYMLINK_REJECTED", "section": label, "message": f"Symlink file in {label}: {fname}"})
                continue
            if _is_windows_reserved_segment(fname):
                issues.append({"code": "RESERVED_NAME", "section": label, "message": f"Reserved name file in {label}: {fname}"})
            low = fname.lower()
            if low in seen_names and seen_names[low] != fname:
                issues.append(
                    {
                        "code": "CASE_COLLISION",
                        "section": label,
                        "message": f"Case collision in {label}: {seen_names[low]!r} vs {fname!r}",
                    }
                )
            seen_names[low] = fname
            rel = fpath.relative_to(src_dir).as_posix()
            try:
                validate_safe_relpath(rel)
            except FactoryError as exc:
                issues.append({"code": exc.code, "section": label, "message": exc.message})
    return issues


def _copy_tree_safe(src_dir: Path, dst_dir: Path) -> list[str]:
    """Copy non-hidden, non-symlink files deterministically, returning relative POSIX paths."""
    copied: list[str] = []
    if not src_dir.is_dir():
        return copied
    for root, dirs, files in os.walk(src_dir, followlinks=False):
        rpath = Path(root)
        dirs[:] = sorted(d for d in dirs if not _is_symlink_or_junction(rpath / d) and not d.startswith("."))
        for fname in sorted(files):
            if fname.startswith("."):
                continue
            fpath = rpath / fname
            if _is_symlink_or_junction(fpath) or not fpath.is_file():
                continue
            rel = fpath.relative_to(src_dir).as_posix()
            validate_safe_relpath(rel)
            dest = dst_dir / Path(*PurePosixPath(rel).parts)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(fpath, dest)
            copied.append(rel)
    return sorted(copied)


def _create_staging_dir(target_dir: Path) -> Path:
    target_dir.parent.mkdir(parents=True, exist_ok=True)
    if _is_symlink_or_junction(target_dir.parent):
        raise FactoryError("SYMLINK_REJECTED", f"Parent directory is a symlink/junction: {target_dir.parent.name}")
    prefix = f".{target_dir.name}.staging_"
    return Path(tempfile.mkdtemp(prefix=prefix, dir=str(target_dir.parent)))


def _write_sha256sums(staging_dir: Path) -> tuple[list[str], str]:
    all_rels: list[str] = []
    for root, dirs, files in os.walk(staging_dir, followlinks=False):
        rpath = Path(root)
        dirs.sort()
        for fname in sorted(files):
            rel = (rpath / fname).relative_to(staging_dir).as_posix()
            if rel != "SHA256SUMS.txt":
                all_rels.append(rel)
    all_rels.sort()
    lines = [f"{sha256_file(staging_dir / Path(*rel.split('/')))}  {rel}" for rel in all_rels]
    sums_path = staging_dir / "SHA256SUMS.txt"
    sums_path.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
    return all_rels, sha256_file(sums_path)


def _verify_staged_checksums(staging_dir: Path) -> None:
    """Verify every file and SHA-256 entry in staging_dir before committing swap."""
    sums_path = staging_dir / "SHA256SUMS.txt"
    if not sums_path.is_file():
        raise FactoryError("CHECKSUM_MISMATCH", "Staged export is missing SHA256SUMS.txt")
    recorded: dict[str, str] = {}
    for line in sums_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        if "  " not in line:
            raise FactoryError("CHECKSUM_MISMATCH", f"Malformed SHA256SUMS.txt line: {line!r}")
        digest, rel = line.split("  ", 1)
        validate_safe_relpath(rel)
        if rel in recorded:
            raise FactoryError("CHECKSUM_MISMATCH", f"Duplicate SHA256SUMS.txt entry: {rel}")
        fpath = resolve_safe_path(staging_dir, rel)
        if not fpath.is_file():
            raise FactoryError("CHECKSUM_MISMATCH", f"Staged file missing for checksum entry: {rel}")
        actual = sha256_file(fpath)
        if actual != digest:
            raise FactoryError("CHECKSUM_MISMATCH", f"Checksum mismatch for staged file '{rel}'")
        recorded[rel] = digest

    # Ensure no unlisted files snuck in
    actual_rels: set[str] = set()
    for root, dirs, files in os.walk(staging_dir, followlinks=False):
        rpath = Path(root)
        dirs.sort()
        for fname in sorted(files):
            rel = (rpath / fname).relative_to(staging_dir).as_posix()
            if rel != "SHA256SUMS.txt":
                actual_rels.add(rel)
    if actual_rels != set(recorded.keys()):
        raise FactoryError("CHECKSUM_MISMATCH", "Staged file list does not match SHA256SUMS.txt")


def _os_replace_with_retry(src: Path, dst: Path, *, attempts: int = 5, delay_s: float = 0.05) -> None:
    """Windows lock-aware directory replace/rename with bounded retry."""
    last_exc: OSError | None = None
    for i in range(max(1, attempts)):
        try:
            os.replace(src, dst)
            return
        except PermissionError as exc:
            last_exc = exc
            if i + 1 < attempts:
                time.sleep(delay_s * (i + 1))
        except OSError as exc:
            winerr = getattr(exc, "winerror", None)
            if os.name == "nt" and winerr in (5, 32) and i + 1 < attempts:
                last_exc = exc
                time.sleep(delay_s * (i + 1))
                continue
            raise
    if last_exc is not None:
        raise FactoryError("TARGET_LOCKED", f"Could not atomically replace '{dst.name}': {last_exc}") from last_exc


def _commit_staged_dir(staging_dir: Path, target_dir: Path, *, allow_overwrite: bool) -> None:
    """Rollback-safe atomic swap of staging_dir -> target_dir (never deletes target before swap)."""
    if target_dir.exists() and any(target_dir.iterdir()) and not allow_overwrite:
        raise FactoryError(
            "OVERWRITE_REFUSED",
            f"Export directory '{target_dir.name}' is not empty; pass allow_overwrite=True to replace",
        )
    backup_dir: Path | None = None
    if target_dir.exists():
        backup_dir = target_dir.parent / f".{target_dir.name}.backup_{os.getpid()}_{time.time_ns()}"
        _os_replace_with_retry(target_dir, backup_dir)
    try:
        _os_replace_with_retry(staging_dir, target_dir)
    except Exception:
        if backup_dir is not None and backup_dir.exists() and not target_dir.exists():
            try:
                _os_replace_with_retry(backup_dir, target_dir)
            except Exception:
                pass
        raise
    if backup_dir is not None and backup_dir.exists():
        shutil.rmtree(backup_dir, ignore_errors=True)


def _check_placeholder_obj(obj: dict[str, Any]) -> bool:
    if obj.get("is_placeholder") is True or obj.get("is_fixture") is True or obj.get("preview_only") is True:
        return True
    if obj.get("placeholder") is True or obj.get("fixture") is True or obj.get("synthetic") is True:
        return True
    if obj.get("is_fake") is True or obj.get("fake") is True or obj.get("simulated") is True:
        return True
    sk = str(obj.get("source_kind", "")).strip().lower()
    if sk in _PLACEHOLDER_SOURCE_KINDS:
        return True
    origin = str(obj.get("origin", "")).strip().lower()
    if origin in _PLACEHOLDER_SOURCE_KINDS:
        return True
    prov = str(obj.get("provider", "")).strip().lower()
    if prov in _FAKE_PROVIDERS:
        return True
    return False


def _validate_receipt_file(pdir: Path, receipt_rel: str, *, expected_sha256: str | None = None, label: str = "receipt") -> list[dict[str, str]]:
    issues: list[dict[str, str]] = []
    try:
        rpath = resolve_safe_path(pdir, receipt_rel)
    except FactoryError as exc:
        return [{"code": exc.code, "section": label, "message": exc.message}]
    if not rpath.is_file():
        return [{"code": "INVALID_RECEIPT", "section": label, "message": f"Receipt file missing: {receipt_rel}"}]
    try:
        data, dup_keys = parse_json_strict(rpath.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        return [{"code": "INVALID_RECEIPT", "section": label, "message": f"Malformed receipt '{receipt_rel}': {exc}"}]
    if dup_keys or not isinstance(data, dict):
        return [{"code": "INVALID_RECEIPT", "section": label, "message": f"Invalid receipt object '{receipt_rel}'"}]
    if _check_placeholder_obj(data):
        issues.append(
            {
                "code": "PLACEHOLDER_OR_FIXTURE_ART",
                "section": label,
                "message": f"Receipt '{receipt_rel}' indicates fake/placeholder/fixture art",
            }
        )
    rec_sha = data.get("output_sha256") or data.get("image_sha256") or data.get("sha256")
    if expected_sha256 and rec_sha and str(rec_sha).lower() != expected_sha256.lower():
        issues.append(
            {
                "code": "INVALID_RECEIPT",
                "section": label,
                "message": f"Receipt '{receipt_rel}' SHA-256 does not match asset bytes",
            }
        )
    return issues


def _build_asset_graph(
    character_id: str,
    *,
    skill_set: dict[str, Any],
    registry: dict[str, Any],
    phase_manifest: dict[str, Any],
    skill_val: dict[str, Any],
    vfx_val: dict[str, Any],
    phase_val: dict[str, Any],
) -> dict[str, Any]:
    nodes: list[dict[str, Any]] = [{"id": f"character:{character_id}", "kind": "character"}]
    edges: list[dict[str, str]] = []

    for sid in sorted(skill_set.get("skills", {}).keys()):
        srec = skill_set["skills"][sid]
        snode = f"skill:{sid}"
        nodes.append({"id": snode, "kind": "skill", "revision": srec.get("revision"), "category": srec.get("category")})
        edges.append({"from": f"character:{character_id}", "to": snode, "rel": "owns_skill"})
        for pre in srec.get("prerequisite_skill_ids") or []:
            edges.append({"from": snode, "to": f"skill:{pre}", "rel": "requires_skill"})
        seen_vfx_edges: set[str] = set()
        for vl in srec.get("vfx_layers") or []:
            eid = vl.get("effect_id")
            if eid and eid not in seen_vfx_edges:
                seen_vfx_edges.add(eid)
                edges.append({"from": snode, "to": f"effect:{eid}", "rel": "uses_vfx"})
        for eid in srec.get("uses_vfx") or []:
            if eid and eid not in seen_vfx_edges:
                seen_vfx_edges.add(eid)
                edges.append({"from": snode, "to": f"effect:{eid}", "rel": "uses_vfx"})
        if isinstance(srec.get("projectile"), dict) and srec["projectile"].get("effect_id"):
            edges.append({"from": snode, "to": f"effect:{srec['projectile']['effect_id']}", "rel": "spawns_projectile"})
        for pid in srec.get("phase_ids") or []:
            edges.append({"from": snode, "to": f"phase:{pid}", "rel": "used_in_phase"})

    for eid in sorted(registry.get("components", {}).keys()):
        crec = registry["components"][eid]
        nodes.append({"id": f"effect:{eid}", "kind": crec.get("kind", "vfx"), "revision": crec.get("revision")})
        edges.append({"from": f"character:{character_id}", "to": f"effect:{eid}", "rel": "owns_effect"})

    for pid in sorted(phase_manifest.get("phases", {}).keys()):
        prec = phase_manifest["phases"][pid]
        pnode = f"phase:{pid}"
        nodes.append({"id": pnode, "kind": "phase", "version": prec.get("version")})
        edges.append({"from": f"character:{character_id}", "to": pnode, "rel": "has_phase"})
        if prec.get("next_phase_id"):
            edges.append({"from": pnode, "to": f"phase:{prec['next_phase_id']}", "rel": "transitions_to"})
        if prec.get("transition_vfx_ref"):
            edges.append({"from": pnode, "to": f"effect:{prec['transition_vfx_ref']}", "rel": "transition_vfx"})
        for sid in prec.get("active_skill_ids") or []:
            edges.append({"from": pnode, "to": f"skill:{sid}", "rel": "activates_skill"})
        for sid in prec.get("common_skill_ids") or []:
            edges.append({"from": pnode, "to": f"skill:{sid}", "rel": "shares_skill"})

    errors = [
        *[{"section": "skills", **e} for e in skill_val.get("errors", [])],
        *[{"section": "effects", **e} for e in vfx_val.get("errors", [])],
        *[{"section": "phases", **e} for e in phase_val.get("errors", [])],
    ]
    warnings = [
        *[{"section": "skills", **w} for w in skill_val.get("warnings", [])],
        *[{"section": "effects", **w} for w in vfx_val.get("warnings", [])],
        *[{"section": "phases", **w} for w in phase_val.get("warnings", [])],
    ]
    edges.sort(key=lambda e: (e["from"], e["rel"], e["to"]))
    nodes.sort(key=lambda n: n["id"])

    return {
        "ok": not errors,
        "nodes_count": len(nodes),
        "edges_count": len(edges),
        "nodes": nodes,
        "edges": edges,
        "errors": errors,
        "warnings": warnings,
    }


def _extract_page_entries(manifest: dict[str, Any]) -> list[tuple[int, str, str | None]]:
    """Return list of (page_index, rel_path, expected_sha256_or_none)."""
    raw_pages = manifest.get("pages")
    entries: list[tuple[int, str, str | None]] = []
    if isinstance(raw_pages, list):
        for i, p in enumerate(raw_pages):
            if isinstance(p, dict):
                idx = int(p.get("index", i))
                rel = str(p.get("path") or p.get("file") or "")
                sha = p.get("sha256")
            else:
                idx = i
                rel = str(p)
                sha = None
            entries.append((idx, rel, str(sha) if sha else None))
    elif isinstance(raw_pages, dict):
        for k, p in sorted(raw_pages.items(), key=lambda kv: int(kv[0]) if str(kv[0]).isdigit() else str(kv[0])):
            idx = int(k)
            if isinstance(p, dict):
                rel = str(p.get("path") or p.get("file") or "")
                sha = p.get("sha256")
            else:
                rel = str(p)
                sha = None
            entries.append((idx, rel, str(sha) if sha else None))
    return entries


def _validate_build_manifest_strict(
    build_dir: Path,
    manifest: dict[str, Any],
    *,
    key_color: str = "#00FF00",
) -> tuple[list[dict[str, str]], dict[int, tuple[int, int]], list[str]]:
    """Strictly verify body atlas pages, SHA-256, frame rects, and state event indices."""
    blockers: list[dict[str, str]] = []
    page_dims: dict[int, tuple[int, int]] = {}
    page_rels: list[str] = []

    pages = _extract_page_entries(manifest)
    if not pages:
        blockers.append({"code": "MISSING_BODY_ART", "section": "character", "message": "Build manifest has no atlas pages"})
    for idx, rel, expected_sha in pages:
        if not rel:
            blockers.append({"code": "MISSING_BODY_ART", "section": "character", "message": f"Atlas page {idx} has empty path"})
            continue
        try:
            ppath = resolve_safe_path(build_dir, rel)
        except FactoryError as exc:
            blockers.append({"code": exc.code, "section": "character", "message": exc.message})
            continue
        if not ppath.is_file():
            blockers.append({"code": "MISSING_BODY_ART", "section": "character", "message": f"Atlas page missing: {rel}"})
            continue
        try:
            info = validate_image_file(ppath)
        except FactoryError as exc:
            blockers.append({"code": "UNREADABLE_BODY_ART", "section": "character", "message": f"Unreadable atlas page '{rel}': {exc.message}"})
            continue
        page_dims[idx] = (info["width"], info["height"])
        page_rels.append(rel)
        if expected_sha and sha256_file(ppath) != expected_sha:
            blockers.append({"code": "CHECKSUM_MISMATCH", "section": "character", "message": f"Atlas page SHA-256 mismatch: {rel}"})
        if ppath.suffix.lower() != ".png" or info["format"].upper() != "PNG":
            blockers.append({"code": "RAW_JPEG_IN_RUNTIME", "section": "character", "message": f"Body atlas page must be PNG RGBA, got {info['format']}: {rel}"})
        else:
            try:
                with Image.open(ppath) as pim:
                    kr = compute_opaque_key_ratio(pim, key_color)
                if kr["opaque_key_ratio"] > MAX_OPAQUE_KEY_RATIO:
                    blockers.append(
                        {
                            "code": "OPAQUE_KEY_FLOOD",
                            "section": "character",
                            "message": f"Body atlas page '{rel}' opaque_key_ratio={kr['opaque_key_ratio']:.4f} exceeds {MAX_OPAQUE_KEY_RATIO}",
                        }
                    )
            except Exception:
                pass

    states = manifest.get("states")
    if not isinstance(states, dict) or not states:
        blockers.append({"code": "MISSING_BODY_ART", "section": "character", "message": "Build manifest has no animation states"})
        return blockers, page_dims, page_rels

    for st_name in sorted(states.keys()):
        st_meta = states[st_name]
        if not isinstance(st_meta, dict):
            blockers.append({"code": "UNREADABLE_BODY_ART", "section": "character", "message": f"State '{st_name}' metadata invalid"})
            continue
        frames = st_meta.get("frames") or []
        if not isinstance(frames, list) or not frames:
            blockers.append({"code": "MISSING_BODY_ART", "section": "character", "message": f"State '{st_name}' has no frames"})
            continue
        for fi, fr in enumerate(frames):
            try:
                if isinstance(fr, (list, tuple)) and len(fr) >= 4:
                    x, y, w, h = int(fr[0]), int(fr[1]), int(fr[2]), int(fr[3])
                    p_idx = int(fr[4]) if len(fr) >= 5 else 0
                elif isinstance(fr, dict):
                    rect = fr.get("rect")
                    if isinstance(rect, (list, tuple)) and len(rect) == 4:
                        x, y, w, h = (int(v) for v in rect)
                    else:
                        x, y, w, h = int(fr["x"]), int(fr["y"]), int(fr["w"]), int(fr["h"])
                    p_idx = int(fr.get("page", 0))
                else:
                    raise ValueError("unrecognized frame entry")
            except (KeyError, TypeError, ValueError):
                blockers.append(
                    {"code": "OUT_OF_BOUNDS_ATLAS_RECT", "section": "character", "message": f"State '{st_name}' frame {fi} has invalid rect"}
                )
                continue
            if p_idx not in page_dims:
                blockers.append(
                    {"code": "OUT_OF_BOUNDS_ATLAS_RECT", "section": "character", "message": f"State '{st_name}' frame {fi} references missing page {p_idx}"}
                )
                continue
            pw, ph = page_dims[p_idx]
            if w <= 0 or h <= 0 or x < 0 or y < 0 or x + w > pw or y + h > ph:
                blockers.append(
                    {
                        "code": "OUT_OF_BOUNDS_ATLAS_RECT",
                        "section": "character",
                        "message": f"State '{st_name}' frame {fi} rect ({x},{y},{w},{h}) exceeds page {p_idx} bounds {pw}x{ph}",
                    }
                )

        # Event index validation
        for ei, ev in enumerate(st_meta.get("events") or []):
            if not isinstance(ev, dict):
                blockers.append({"code": "INVALID_EVENT_INDEX", "section": "character", "message": f"State '{st_name}' event[{ei}] must be an object"})
                continue
            ef = ev.get("frame")
            if isinstance(ef, bool) or not isinstance(ef, int) or ef < 0 or ef >= len(frames):
                blockers.append(
                    {
                        "code": "INVALID_EVENT_INDEX",
                        "section": "character",
                        "message": f"State '{st_name}' event[{ei}] frame {ef!r} out of range 0..{len(frames) - 1}",
                    }
                )

    return blockers, page_dims, page_rels


def run_strict_export_validation(
    projects_root: Path,
    character_id: str,
    *,
    build_rev: str | None = None,
) -> dict[str, Any]:
    """Run full production-grade validation against actual filesystem bytes, hashes, and asset graph."""
    cid = validate_character_id(character_id)
    proj = load_project(projects_root, cid)
    pdir = project_dir_for(projects_root, cid)
    blockers: list[dict[str, str]] = []

    def _add(code: str, section: str, message: str) -> None:
        blockers.append({"code": code, "section": section, "message": message})

    # Project placeholder/fixture check
    if _check_placeholder_obj(proj):
        _add("PLACEHOLDER_OR_FIXTURE_ART", "project", "Project metadata is flagged as placeholder/fixture/preview_only")

    # Canonical revision & SHA-256 verification
    canon_rev = proj.get("current_canonical_rev")
    canon_hash: str | None = None
    if canon_rev:
        cmeta = proj.get("revisions", {}).get("canonical", {}).get(canon_rev)
        if isinstance(cmeta, dict):
            canon_hash = cmeta.get("sha256")
            cpath_rel = cmeta.get("path")
            if isinstance(cpath_rel, str) and cpath_rel:
                try:
                    cpath = resolve_safe_path(pdir, cpath_rel)
                    if not cpath.is_file():
                        _add("MISSING_BODY_ART", "canonical", f"Canonical image missing: {cpath_rel}")
                    else:
                        validate_image_file(cpath)
                        if canon_hash and sha256_file(cpath) != canon_hash:
                            _add("CHECKSUM_MISMATCH", "canonical", f"Canonical SHA-256 mismatch: {cpath_rel}")
                except FactoryError as exc:
                    _add(exc.code, "canonical", exc.message)

    # 1. Core build validation
    selected_build_rev = build_rev or proj.get("current_build_rev")
    core_build_present = False
    build_dir: Path | None = None
    build_manifest: dict[str, Any] | None = None
    bundle_rgba_sha256: str | None = None
    core_gates: dict[str, Any] = {}
    atlas_page_rels: list[str] = []

    if not selected_build_rev:
        _add("MISSING_BODY_ART", "character", "No current build revision present")
    else:
        rev_clean = validate_revision_id(str(selected_build_rev))
        build_dir = resolve_safe_path(pdir, f"builds/{rev_clean}")
        mpath = build_dir / "manifest.json"
        if not mpath.is_file():
            _add("MISSING_BODY_ART", "character", f"Build manifest missing for revision '{rev_clean}'")
        else:
            core_build_present = True
            selected_build_rev = rev_clean
            blockers.extend(_scan_dir_security(build_dir, label="character"))
            try:
                parsed, dup_keys = parse_json_strict(mpath.read_text(encoding="utf-8"))
                if dup_keys or not isinstance(parsed, dict):
                    _add("UNREADABLE_BODY_ART", "character", f"Malformed build manifest.json (dup_keys={dup_keys})")
                else:
                    build_manifest = parsed
                    b_issues, _, atlas_page_rels = _validate_build_manifest_strict(
                        build_dir,
                        build_manifest,
                        key_color=str(proj.get("key_color") or "#00FF00"),
                    )
                    blockers.extend(b_issues)
            except (OSError, json.JSONDecodeError, ValueError) as exc:
                _add("UNREADABLE_BODY_ART", "character", f"Could not parse build manifest.json: {exc}")

            fg_path = build_dir / "factory_gates.json"
            if fg_path.is_file():
                try:
                    fg = json.loads(fg_path.read_text(encoding="utf-8"))
                    core_gates = dict(fg.get("gates") or {})
                except (OSError, json.JSONDecodeError, ValueError):
                    pass
            build_meta = proj.get("revisions", {}).get("builds", {}).get(rev_clean, {})
            if isinstance(build_meta, dict):
                bundle_rgba_sha256 = build_meta.get("bundle_rgba_sha256")
                b_canon = build_meta.get("canonical_rev")
                if canon_rev and b_canon and b_canon != canon_rev:
                    _add(
                        "STALE_CANONICAL_HASH",
                        "character",
                        f"Build '{rev_clean}' built from canonical '{b_canon}', active is '{canon_rev}'",
                    )

    # Raw revision receipts & placeholder checks
    for st_name, st_revs in sorted((proj.get("revisions", {}).get("raw") or {}).items()):
        if not isinstance(st_revs, dict):
            continue
        for rname, rmeta in sorted(st_revs.items()):
            if not isinstance(rmeta, dict):
                continue
            if _check_placeholder_obj(rmeta):
                _add("PLACEHOLDER_OR_FIXTURE_ART", "character", f"Raw sheet {st_name}/{rname} flagged as placeholder/fixture")
            rec_rel = rmeta.get("receipt_path")
            if isinstance(rec_rel, str) and rec_rel:
                blockers.extend(
                    _validate_receipt_file(pdir, rec_rel, expected_sha256=rmeta.get("sha256"), label="receipts")
                )

    # Waiting / failed jobs affecting output (read per-state raw/<state>/<rev>/journal.json via list_jobs)
    try:
        all_jobs = list_jobs(projects_root, cid)
    except FactoryError as exc:
        all_jobs = []
        _add("INVALID_RECEIPT", "jobs", exc.message)

    latest_by_target: dict[tuple[str, str], tuple[str, str, dict[str, Any]]] = {}
    for jrec in sorted(
        all_jobs,
        key=lambda j: (str(j.get("raw_rev") or ""), str(j.get("job_id") or "")),
    ):
        jid = str(jrec.get("job_id") or "")
        rev_key = str(jrec.get("raw_rev") or "")
        target_key = (
            str(jrec.get("entity_kind") or "body"),
            str(jrec.get("state") or jrec.get("skill_id") or jrec.get("phase_id") or jrec.get("component_id") or jid),
        )
        latest_by_target[target_key] = (rev_key, jid, jrec)
        rec_rel = jrec.get("receipt_path")
        if isinstance(rec_rel, str) and rec_rel:
            blockers.extend(
                _validate_receipt_file(pdir, rec_rel, expected_sha256=jrec.get("output_sha256"), label="receipts")
            )
    for (ek, tgt), (rev_key, jid, jrec) in sorted(latest_by_target.items()):
        jst = str(jrec.get("status", "")).upper()
        if jst in _WAITING_JOB_STATUSES:
            _add(
                "WAITING_JOBS_AFFECTING_OUTPUT",
                "jobs",
                f"Active job '{jid}' ({ek}:{tgt}/{rev_key}) has incomplete status '{jst}'",
            )

    # Security scan for skills, effects, phases dirs
    for sec_name in ("skills", "effects", "phases"):
        blockers.extend(_scan_dir_security(pdir / sec_name, label=sec_name))

    # 2. Skills & canonical registry reconciliation
    skill_set = load_skill_set(projects_root, cid)
    reg_reconcile = reconcile_skill_registry(projects_root, cid, skill_set=skill_set)
    skill_val = validate_skill_set(projects_root, cid, strict_refs=True)
    for err in skill_val.get("errors", []):
        ecode = str(err.get("code", "SKILL_VALIDATION_ERROR"))
        if ecode == "MISSING_EFFECT_REF":
            mapped = "DANGLING_VFX_REF"
        elif ecode == "MISSING_PHASE_REF":
            mapped = "DANGLING_PHASE_REF"
        elif ecode == "UNKNOWN_BODY_STATE":
            mapped = "DANGLING_CLIP_REF"
        elif ecode in ("EVENT_FRAME_OUT_OF_RANGE", "EVENT_TIME_OUT_OF_RANGE", "INVALID_EVENT_MARKER", "EVENT_CROSSING_MISMATCH"):
            mapped = "INVALID_EVENT_INDEX"
        else:
            mapped = ecode
        _add(mapped, "skills", f"{err.get('skill_id', '')}: {err.get('message', '')}")

    # 3. VFX / Effects registry
    registry = load_component_registry(projects_root, cid)
    vfx_val = validate_vfx_components(projects_root, cid)
    comps = registry.get("components", {})
    for err in vfx_val.get("errors", []):
        ecode = str(err.get("code", "VFX_VALIDATION_ERROR"))
        if ecode == "SHA256_MISMATCH":
            mapped = "CHECKSUM_MISMATCH"
        elif ecode == "MISSING_SHEET_FILE":
            mapped = "MISSING_VFX_ART"
        else:
            mapped = ecode
        _add(mapped, "effects", f"{err.get('effect_id', '')}: {err.get('message', '')}")

    # CP-05.2 P0: Portfolio completeness check (4-state synthetic fixture must NOT pass 9-state full portfolio!)
    if core_build_present and isinstance(build_manifest, dict):
        prof_id = str(build_manifest.get("profile") or proj.get("profile") or "")
        built_states = set((build_manifest.get("states") or {}).keys())
        if prof_id:
            try:
                prof = load_profile(prof_id)
                if prof.require_exact_row_order and prof.row_order:
                    missing_states = [s for s in prof.row_order if s not in built_states]
                    if missing_states:
                        _add(
                            "PORTFOLIO_INCOMPLETE",
                            "character",
                            f"Profile '{prof_id}' requires full state portfolio; missing: {missing_states}",
                        )
            except Exception:
                pass

    # Validate individual component files, placeholder flags, normalization & opaque key ratio
    for eid in sorted(comps.keys()):
        comp = comps[eid]
        if comp.get("kind") == "telegraph" or comp.get("debug_preview_only") is True:
            continue
        if _check_placeholder_obj(comp):
            _add("PLACEHOLDER_OR_FIXTURE_ART", "effects", f"Component '{eid}' flagged as placeholder/fixture art")
        if comp.get("art_status") == "MISSING_ART":
            _add("MISSING_VFX_ART", "effects", f"Component '{eid}' is MISSING_ART")
        has_verified_art = False
        for key in ("sheet_path", "atlas_path"):
            rel = comp.get(key)
            if isinstance(rel, str) and rel:
                try:
                    epath = resolve_safe_path(pdir, rel)
                    if not epath.is_file():
                        _add("MISSING_VFX_ART", "effects", f"Component '{eid}' {key} missing: {rel}")
                    else:
                        validate_image_file(epath)
                        if key == "sheet_path" and comp.get("sheet_sha256") and sha256_file(epath) != comp["sheet_sha256"]:
                            _add("CHECKSUM_MISMATCH", "effects", f"Component '{eid}' SHA-256 mismatch on {rel}")
                        else:
                            has_verified_art = True
                except FactoryError as exc:
                    _add(exc.code, "effects", f"Component '{eid}': {exc.message}")
        if not has_verified_art:
            _add("MISSING_VFX_ART", "effects", f"Component '{eid}' has no verified runtime art file")
        else:
            # Strict CP-05.2: VFX runtime assets MUST be normalized transparent RGBA PNG atlases with clean QA
            try:
                load_normalized_component_frames(pdir, comp)
            except FactoryError as exc:
                _add(exc.code, "effects", f"Component '{eid}': {exc.message}")

    # Explicit skill -> uses_vfx, clip, canonical hash & required skill art checks
    for sid in sorted(skill_set.get("skills", {}).keys()):
        srec = skill_set["skills"][sid]
        if _check_placeholder_obj(srec):
            _add("PLACEHOLDER_OR_FIXTURE_ART", "skills", f"Skill '{sid}' flagged as placeholder/fixture art")
        is_optional = bool(srec.get("optional", False))
        if not is_optional and srec.get("art_status") == "MISSING_ART":
            _add("MISSING_SKILL_ART", "skills", f"Required skill '{sid}' has art_status=MISSING_ART")
        shash = srec.get("canonical_rev_hash")
        if canon_hash and shash and shash != canon_hash:
            _add("STALE_CANONICAL_HASH", "skills", f"Skill '{sid}' locked to stale canonical_rev_hash")
        clip_refs = srec.get("clip_refs") or {}
        clip_ref = clip_refs.get("animation_ref")
        body_clip_ref = clip_refs.get("body_clip_ref")
        known_b_states = set((build_manifest or {}).get("states", {}).keys()) if isinstance(build_manifest, dict) else set()
        if isinstance(clip_ref, str) and clip_ref:
            if clip_ref.startswith("character/manifest.json#"):
                st_frag = clip_ref.split("#", 1)[1]
                if st_frag not in known_b_states:
                    _add("DANGLING_CLIP_REF", "skills", f"Skill '{sid}' animation_ref state '{st_frag}' missing from build")
            else:
                try:
                    cfile = resolve_safe_path(pdir, clip_ref)
                    if not cfile.is_file():
                        _add("DANGLING_CLIP_REF", "skills", f"Skill '{sid}' animation_ref missing: {clip_ref}")
                    elif cfile.suffix.lower() in (".jpg", ".jpeg", ".webp"):
                        _add("RAW_JPEG_IN_RUNTIME", "skills", f"Skill '{sid}' animation_ref is non-PNG raw sheet: {clip_ref}")
                except FactoryError as exc:
                    _add(exc.code, "skills", f"Skill '{sid}': {exc.message}")
        if isinstance(body_clip_ref, str) and body_clip_ref and not body_clip_ref.startswith("character/manifest.json#"):
            if body_clip_ref.lower().endswith(".json"):
                chk = _verify_normalized_atlas_bundle(
                    pdir,
                    body_clip_ref,
                    clip_refs.get("body_clip_qa_path"),
                    source_rel=clip_refs.get("body_clip_source_path"),
                    key_color=str(proj.get("key_color") or "#00FF00"),
                )
                if not chk["ok"]:
                    _add("VFX_NOT_NORMALIZED", "skills", f"Skill '{sid}' dedicated body_clip_ref invalid: {','.join(chk['issues'])}")
            elif Path(body_clip_ref).suffix.lower() in (".jpg", ".jpeg", ".webp"):
                _add("RAW_JPEG_IN_RUNTIME", "skills", f"Skill '{sid}' body_clip_ref is non-PNG raw sheet: {body_clip_ref}")
            else:
                try:
                    if not resolve_safe_path(pdir, body_clip_ref).is_file():
                        _add("DANGLING_CLIP_REF", "skills", f"Skill '{sid}' body_clip_ref missing: {body_clip_ref}")
                except FactoryError as exc:
                    _add(exc.code, "skills", f"Skill '{sid}': {exc.message}")

        vfx_layers = srec.get("vfx_layers") or []
        layer_eff_ids = set()
        for vl in vfx_layers:
            eff_id = vl.get("effect_id")
            if not eff_id or eff_id not in comps:
                _add("DANGLING_VFX_REF", "skills", f"Skill '{sid}' references missing VFX '{eff_id}'")
            elif comps[eff_id].get("debug_preview_only") or comps[eff_id].get("kind") == "telegraph":
                _add("PLACEHOLDER_OR_FIXTURE_ART", "skills", f"Skill '{sid}' vfx_layer '{eff_id}' is debug_preview_only telegraph")
            else:
                layer_eff_ids.add(eff_id)
        uses_vfx_ids = set(srec.get("uses_vfx") or [])
        missing_bindings = sorted(uses_vfx_ids - layer_eff_ids)
        if missing_bindings and not is_optional:
            _add(
                "SKILL_BINDING_MISSING",
                "skills",
                f"Skill '{sid}' declares uses_vfx {missing_bindings} without executable vfx_layers",
            )
        has_any_body_ref = bool(
            clip_refs.get("body_state")
            or clip_refs.get("body_clip_ref")
            or clip_refs.get("animation_ref")
            or clip_refs.get("phase_body_clips")
            or srec.get("phase_clip_map")
        )
        if not has_any_body_ref and not is_optional:
            _add(
                "SKILL_BINDING_MISSING",
                "skills",
                f"Skill '{sid}' has no body_state, body_clip_ref, animation_ref, or phase_body_clips",
            )
        is_body_only = (
            bool(srec.get("body_only_skill", False))
            or bool(srec.get("vfx_not_applicable", False))
            or (srec.get("vfx_applicable", True) is False)
        )
        if not vfx_layers and not is_body_only and not is_optional:
            _add(
                "SKILL_BINDING_MISSING",
                "skills",
                f"Skill '{sid}' has zero executable vfx_layers and is not marked body_only_skill/vfx_applicable=false",
            )
        proj_eff = (srec.get("projectile") or {}).get("effect_id") if isinstance(srec.get("projectile"), dict) else None
        if proj_eff and proj_eff not in comps:
            _add("DANGLING_VFX_REF", "skills", f"Skill '{sid}' projectile references missing VFX '{proj_eff}'")

    # 4. Boss phases & reachability
    phase_manifest = load_phase_manifest(projects_root, cid)
    phase_val = validate_phase_manifest(projects_root, cid, strict_refs=True)
    for err in phase_val.get("errors", []):
        ecode = str(err.get("code", "PHASE_VALIDATION_ERROR"))
        if ecode == "MISSING_VFX_REF":
            mapped = "DANGLING_VFX_REF"
        elif ecode == "MISSING_SKILL_REF":
            mapped = "DANGLING_SKILL_REF"
        elif ecode == "MISSING_REF_FILE":
            mapped = "MISSING_PHASE_ART"
        else:
            mapped = ecode
        _add(mapped, "phases", f"{err.get('phase_id', '')}: {err.get('message', '')}")

    phases = phase_manifest.get("phases", {})
    phase_art_status_map: dict[str, str] = {}
    for pid in sorted(phases.keys()):
        prec = phases[pid]
        if _check_placeholder_obj(prec):
            _add("PLACEHOLDER_OR_FIXTURE_ART", "phases", f"Phase '{pid}' flagged as placeholder/fixture art")
        ph_hash = prec.get("canonical_rev_hash")
        if canon_hash and ph_hash and ph_hash != canon_hash:
            _add("STALE_CANONICAL_HASH", "phases", f"Phase '{pid}' locked to stale canonical_rev_hash")
        art_info = resolve_phase_art_status(
            pdir,
            prec,
            build_manifest=build_manifest,
            key_color=str(proj.get("key_color") or "#00FF00"),
        )
        phase_art_status_map[pid] = art_info["art_status"]
        if art_info["art_status"] == "MISSING_ART":
            _add("MISSING_PHASE_ART", "phases", f"Phase '{pid}' has art_status=MISSING_ART")
        if art_info.get("raw_jpeg_refs"):
            _add("RAW_JPEG_IN_RUNTIME", "phases", f"Phase '{pid}' references non-PNG runtime art: {art_info['raw_jpeg_refs']}")
        if art_info.get("qa_stale"):
            _add("STALE_NORMALIZATION_QA", "phases", f"Phase '{pid}' normalization QA is stale")
        if float(art_info.get("opaque_key_max", 0.0)) > MAX_OPAQUE_KEY_RATIO:
            _add(
                "OPAQUE_KEY_FLOOD",
                "phases",
                f"Phase '{pid}' opaque_key_ratio={art_info['opaque_key_max']:.4f} exceeds {MAX_OPAQUE_KEY_RATIO}",
            )
        if art_info.get("missing_combat_clips") and not art_info.get("is_base_phase"):
            _add(
                "PHASE_CLIPS_INCOMPLETE",
                "phases",
                f"Phase '{pid}' missing normalized combat clip(s): {art_info['missing_combat_clips']}",
            )
        elif art_info["art_status"] not in ("PHASE_RUNTIME_VERIFIED", "DESIGNED"):
            _add(
                "PHASE_CLIPS_INCOMPLETE",
                "phases",
                f"Phase '{pid}' status '{art_info['art_status']}' is not PHASE_RUNTIME_VERIFIED",
            )
        tvfx = prec.get("transition_vfx_ref")
        if tvfx is not None and tvfx not in comps:
            _add("DANGLING_VFX_REF", "phases", f"Phase '{pid}' transition_vfx_ref '{tvfx}' missing")

        # CP-05.2.1 / CP-05.2.2: Strict boss phase ownership & zero silent Phase 1 fallback
        own_chk = resolve_phase_ownership(
            phases,
            target_phase_id=pid,
            phase_rec=prec,
            skill_set=skill_set,
            require_runtime_namespace=False,
        )
        for o_iss in own_chk["issues"]:
            _add(o_iss["code"], o_iss["section"], o_iss["message"])
        is_base_order = bool(own_chk["is_base_phase"])
        if not is_base_order and own_chk["order"] is not None:
            p_clips = prec.get("combat_clips") if isinstance(prec.get("combat_clips"), dict) else {}
            phase_skills = list(dict.fromkeys([*(prec.get("active_skill_ids") or []), *(prec.get("common_skill_ids") or [])]))
            skills_map = skill_set.get("skills") or {}
            for sid in phase_skills:
                srec = skills_map.get(sid)
                if not isinstance(srec, dict):
                    continue
                s_clips = srec.get("clip_refs") or {}
                raw_pbc = s_clips.get("phase_body_clips") or s_clips.get("phase_clip_map") or srec.get("phase_clip_map")
                pbc = raw_pbc if isinstance(raw_pbc, dict) else {}
                explicit_ref = pbc.get(pid)
                if isinstance(explicit_ref, str) and explicit_ref:
                    is_bad, bad_code = is_cross_phase_or_base_ref(explicit_ref, target_phase_id=pid, skill_id=sid)
                    if is_bad and bad_code:
                        _add(
                            bad_code,
                            "phases",
                            f"Phase '{pid}' skill '{sid}' explicitly falls back/crosses phase: {explicit_ref}",
                        )
                    elif explicit_ref.lower().endswith(".json"):
                        chk = _verify_normalized_atlas_bundle(pdir, explicit_ref, key_color=str(proj.get("key_color") or "#00FF00"))
                        if not chk["ok"]:
                            _add(
                                "PHASE_SKILL_CLIP_MISSING",
                                "phases",
                                f"Phase '{pid}' skill '{sid}' override clip invalid: {','.join(chk['issues'])}",
                            )
                else:
                    bst = s_clips.get("body_state")
                    ce = p_clips.get(bst) if bst else None
                    has_own_clip = isinstance(ce, dict) and bool(ce.get("atlas_manifest_path"))
                    has_idle_app = (bst == "idle") and bool(prec.get("normalized_appearance_path"))
                    if not has_own_clip and not has_idle_app:
                        _add(
                            "PHASE_SKILL_CLIP_MISSING",
                            "phases",
                            f"Phase '{pid}' skill '{sid}' (body_state={bst!r}) has no phase_body_clips['{pid}'] or phase combat clip",
                        )

    # Reachability from entry phase(s)
    if phases:
        porder = [p for p in (phase_manifest.get("phase_order") or []) if p in phases]
        entry = porder[0] if porder else sorted(phases.keys())[0]
        visited: set[str] = set()
        curr: str | None = entry
        while curr and curr in phases and curr not in visited:
            visited.add(curr)
            curr = phases[curr].get("next_phase_id")
        unreachable = sorted(set(phases.keys()) - visited)
        for upid in unreachable:
            _add("UNREACHABLE_PHASE", "phases", f"Phase '{upid}' is not reachable from entry phase '{entry}'")

    # Asset graph
    asset_graph = _build_asset_graph(
        cid,
        skill_set=skill_set,
        registry=registry,
        phase_manifest=phase_manifest,
        skill_val=skill_val,
        vfx_val=vfx_val,
        phase_val=phase_val,
    )

    # Deduplicate blockers deterministically
    unique_blockers = sorted(
        {(b["code"], b["section"], b["message"]) for b in blockers},
        key=lambda t: (t[0], t[1], t[2]),
    )
    blocker_list = [{"code": c, "section": s, "message": m} for c, s, m in unique_blockers]
    blocker_codes = sorted({c for c, _, _ in unique_blockers})

    return {
        "production_ok": len(blocker_list) == 0,
        "blocker_codes": blocker_codes,
        "blockers": blocker_list,
        "proj": proj,
        "pdir": pdir,
        "canon_rev": canon_rev,
        "canon_hash": canon_hash,
        "selected_build_rev": selected_build_rev,
        "core_build_present": core_build_present,
        "build_dir": build_dir,
        "build_manifest": build_manifest,
        "atlas_page_rels": atlas_page_rels,
        "core_gates": core_gates,
        "bundle_rgba_sha256": bundle_rgba_sha256,
        "skill_set": skill_set,
        "skill_val": skill_val,
        "registry_reconcile": reg_reconcile,
        "registry": registry,
        "vfx_val": vfx_val,
        "phase_manifest": phase_manifest,
        "phase_val": phase_val,
        "phase_art_status": phase_art_status_map,
        "asset_graph": asset_graph,
    }


def export_unified_package(
    projects_root: Path,
    character_id: str,
    output_dir: Path,
    *,
    build_rev: str | None = None,
    allow_overwrite: bool = False,
    mode: str = "preview",
) -> dict[str, Any]:
    """Export a standalone deterministic unified package combining character, skills, VFX, and boss phases.

    mode="preview" (default): allows partial/missing art with explicit PREVIEW_ONLY badge + blocker list.
    mode="production": STRICT fail-closed; rejects any blocker without touching output_dir.
    Uses sibling temp staging + SHA-256 verification + rollback-safe atomic swap (Windows lock-aware).
    ``game_integration_ready`` is ALWAYS False inside the standalone factory.
    """
    export_mode = validate_export_mode(mode)
    cid = validate_character_id(character_id)
    out = validate_safe_output_dir(
        output_dir,
        projects_root=Path(projects_root),
        character_id=cid,
        allow_overwrite=allow_overwrite,
    )

    val = run_strict_export_validation(Path(projects_root), cid, build_rev=build_rev)
    proj = val["proj"]
    pdir = val["pdir"]
    production_ok = bool(val["production_ok"])
    blocker_codes = list(val["blocker_codes"])
    blockers = list(val["blockers"])

    if export_mode == "production" and not production_ok:
        return {
            "ok": False,
            "mode": export_mode,
            "badge": "BLOCKED",
            "preview_ok": False,
            "production_ok": False,
            "wrote_output": False,
            "blocker_codes": blocker_codes,
            "blockers": blockers,
            "character_id": cid,
            "schema_version": UNIFIED_EXPORT_SCHEMA_VERSION,
            "asset_graph_ok": bool(val["asset_graph"]["ok"]),
            "gates": {
                "core_build_present": val["core_build_present"],
                "technical_pass": bool(val["core_gates"].get("technical_pass", False)) if val["core_build_present"] else False,
                "skill_graph_valid": bool(val["skill_val"]["ok"]),
                "vfx_registry_valid": bool(val["vfx_val"]["ok"]),
                "phase_dag_valid": bool(val["phase_val"]["ok"]),
                BODY_VFX_ENGINE_VALIDATED_KEY: bool(val["vfx_val"][BODY_VFX_ENGINE_VALIDATED_KEY]),
                BODY_VFX_REAL_ART_VALIDATED_KEY: bool(val["vfx_val"][BODY_VFX_REAL_ART_VALIDATED_KEY]),
                "visual_reviewer_pass": bool(val["core_gates"].get("visual_reviewer_pass", False)),
                "owner_approved": bool(proj.get("owner_approved", False)),
                "export_compatible": bool(val["core_gates"].get("export_compatible", False)) if val["core_build_present"] else False,
                "game_integration_ready": False,
            },
        }

    badge = "PRODUCTION_VERIFIED" if (export_mode == "production" and production_ok) else "PREVIEW_ONLY"
    staging_dir = _create_staging_dir(out)
    try:
        core_build_present = bool(val["core_build_present"])
        selected_build_rev = val["selected_build_rev"]
        build_dir = val["build_dir"]
        core_gates = val["core_gates"]
        bundle_rgba_sha256 = val["bundle_rgba_sha256"]

        # 1. Core character build
        char_files: list[str] = []
        if core_build_present and build_dir is not None:
            char_files = _copy_tree_safe(build_dir, staging_dir / "character")

        # 2. Skills
        skill_set = val["skill_set"]
        skill_val = val["skill_val"]
        skill_files: list[str] = []
        if (pdir / "skill_set.json").is_file():
            (staging_dir / "skills").mkdir(parents=True, exist_ok=True)
            shutil.copy2(pdir / "skill_set.json", staging_dir / "skills" / "skill_set.json")
            skill_files.append("skill_set.json")
        skill_files.extend(_copy_tree_safe(pdir / "skills", staging_dir / "skills" / "entries"))

        # 3. Effects / VFX / Projectile / Telegraph / Impact
        registry = val["registry"]
        vfx_val = val["vfx_val"]
        effect_files: list[str] = []
        if (pdir / "component_registry.json").is_file():
            (staging_dir / "effects").mkdir(parents=True, exist_ok=True)
            shutil.copy2(pdir / "component_registry.json", staging_dir / "effects" / "component_registry.json")
            effect_files.append("component_registry.json")
        effect_files.extend(_copy_tree_safe(pdir / "effects", staging_dir / "effects" / "entries"))

        # 4. Boss phases
        phase_manifest = val["phase_manifest"]
        phase_val = val["phase_val"]
        phase_files: list[str] = []
        if (pdir / "phase_manifest.json").is_file():
            (staging_dir / "phases").mkdir(parents=True, exist_ok=True)
            shutil.copy2(pdir / "phase_manifest.json", staging_dir / "phases" / "phase_manifest.json")
            phase_files.append("phase_manifest.json")
        phase_files.extend(_copy_tree_safe(pdir / "phases", staging_dir / "phases" / "entries"))

        # 5. Asset graph (preview mode reports non-strict graph so partial fixtures remain exportable with PREVIEW_ONLY badge)
        if export_mode == "preview":
            eff_skill_val = validate_skill_set(Path(projects_root), cid, strict_refs=False)
            eff_phase_val = validate_phase_manifest(Path(projects_root), cid, strict_refs=False)
            asset_graph = _build_asset_graph(
                cid,
                skill_set=skill_set,
                registry=registry,
                phase_manifest=phase_manifest,
                skill_val=eff_skill_val,
                vfx_val=vfx_val,
                phase_val=eff_phase_val,
            )
        else:
            eff_skill_val = skill_val
            eff_phase_val = phase_val
            asset_graph = val["asset_graph"]
        atomic_write_json(staging_dir / "asset_graph.json", asset_graph, sort_keys=True)

        # 6. Decoded RGBA hashes for every raster image packaged
        decoded_rgba_hashes: dict[str, str] = {}
        for root, dirs, files in os.walk(staging_dir, followlinks=False):
            rpath = Path(root)
            dirs.sort()
            for fname in sorted(files):
                fpath = rpath / fname
                if fpath.suffix.lower() in _RASTER_SUFFIXES:
                    rel = fpath.relative_to(staging_dir).as_posix()
                    digest = _decoded_rgba_sha256(fpath)
                    if digest:
                        decoded_rgba_hashes[rel] = digest

        # 7. Decoupled honest gates
        gates: dict[str, Any] = {
            "core_build_present": core_build_present,
            "technical_pass": bool(core_gates.get("technical_pass", False)) if core_build_present else False,
            "skill_graph_valid": bool(eff_skill_val["ok"]),
            "vfx_registry_valid": bool(vfx_val["ok"]),
            "phase_dag_valid": bool(eff_phase_val["ok"]),
            BODY_VFX_ENGINE_VALIDATED_KEY: bool(vfx_val[BODY_VFX_ENGINE_VALIDATED_KEY]),
            BODY_VFX_REAL_ART_VALIDATED_KEY: bool(vfx_val[BODY_VFX_REAL_ART_VALIDATED_KEY]),
            "visual_reviewer_pass": bool(core_gates.get("visual_reviewer_pass", False)),
            "owner_approved": bool(proj.get("owner_approved", False)),
            "export_compatible": bool(core_gates.get("export_compatible", False)) if core_build_present else False,
            "game_integration_ready": False,
        }

        existing_files: list[str] = []
        for root, dirs, files in os.walk(staging_dir, followlinks=False):
            rpath = Path(root)
            dirs.sort()
            for fname in sorted(files):
                existing_files.append((rpath / fname).relative_to(staging_dir).as_posix())
        existing_files.sort()

        unified_manifest: dict[str, Any] = {
            "schema_version": UNIFIED_EXPORT_SCHEMA_VERSION,
            "playback_contract_version": PLAYBACK_CONTRACT_SCHEMA_VERSION,
            "timebase_unit": TIMEBASE_UNIT,
            "character_id": cid,
            "mode": export_mode,
            "badge": badge,
            "preview_ok": True,
            "production_ok": production_ok,
            "blocker_codes": blocker_codes,
            "blockers": blockers,
            "tier": proj.get("tier"),
            "role": proj.get("role"),
            "profile": proj.get("profile"),
            "canonical_rev": val["canon_rev"],
            "canonical_rev_hash": val["canon_hash"],
            "build_rev": selected_build_rev if core_build_present else None,
            "bundle_rgba_sha256": bundle_rgba_sha256,
            "sections": {
                "character": {
                    "present": core_build_present,
                    "build_rev": selected_build_rev if core_build_present else None,
                    "files_count": len(char_files),
                },
                "skills": {
                    "present": bool(skill_set.get("skills")),
                    "skills_count": len(skill_set.get("skills", {})),
                    "canonical_count": val["registry_reconcile"]["canonical_count"],
                    "required_skill_count": val["registry_reconcile"]["required_skill_count"],
                    "duplicate_alias_ids": val["registry_reconcile"]["duplicate_alias_ids"],
                    "stale_skills": skill_val.get("stale_skills", []),
                    "files_count": len(skill_files),
                },
                "effects": {
                    "present": bool(registry.get("components")),
                    "components_count": len(registry.get("components", {})),
                    "debug_preview_only": vfx_val.get("debug_preview_only_components", []),
                    "files_count": len(effect_files),
                },
                "phases": {
                    "present": bool(phase_manifest.get("phases")),
                    "phases_count": len(phase_manifest.get("phases", {})),
                    "phase_art_status": val["phase_art_status"],
                    "stale_phases": phase_val.get("stale_phases", []),
                    "files_count": len(phase_files),
                },
            },
            "asset_graph": {
                "ok": asset_graph["ok"],
                "nodes_count": asset_graph["nodes_count"],
                "edges_count": asset_graph["edges_count"],
                "errors": asset_graph["errors"],
                "warnings": asset_graph["warnings"],
                "path": "asset_graph.json",
            },
            "decoded_rgba_hashes": dict(sorted(decoded_rgba_hashes.items())),
            "gates": gates,
            "files_count": len(existing_files) + 1,
            "checksums_path": "SHA256SUMS.txt",
        }
        atomic_write_json(staging_dir / "unified_manifest.json", unified_manifest, sort_keys=True)
        write_managed_export_marker(staging_dir, cid, "unified")

        # 8. Deterministic SHA256SUMS.txt & pre-commit verification
        all_rels, checksums_sha = _write_sha256sums(staging_dir)
        _verify_staged_checksums(staging_dir)

        manifest_sha = sha256_file(staging_dir / "unified_manifest.json")
        # 9. Atomic rollback-safe commit
        _commit_staged_dir(staging_dir, out, allow_overwrite=allow_overwrite)
    except Exception:
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)
        raise

    return {
        "ok": asset_graph["ok"] if export_mode == "preview" else production_ok,
        "mode": export_mode,
        "badge": badge,
        "preview_ok": True,
        "production_ok": production_ok,
        "wrote_output": True,
        "blocker_codes": blocker_codes,
        "blockers": blockers,
        "character_id": cid,
        "schema_version": UNIFIED_EXPORT_SCHEMA_VERSION,
        "manifest_path": "unified_manifest.json",
        "manifest_sha256": manifest_sha,
        "checksums_sha256": checksums_sha,
        "files_count": len(all_rels),
        "decoded_rgba_count": len(decoded_rgba_hashes),
        "asset_graph_ok": asset_graph["ok"],
        "gates": gates,
    }
