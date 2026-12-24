"""R9: Self-contained versioned portable project bundle (.zip) export, verify, and atomic import."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

from character_pixel.config import atomic_write_json, parse_json_strict, sha256_file
from character_pixel.factory.project import load_project, project_dir_for
from character_pixel.factory.security import (
    FactoryError,
    check_case_collision,
    resolve_safe_path,
    validate_character_id,
    validate_safe_relpath,
)

LEGACY_PORTABLE_BUNDLE_SCHEMA_VERSION = "1.0.0"
PORTABLE_BUNDLE_SCHEMA_VERSION = "2.0.0"
SUPPORTED_BUNDLE_SCHEMA_VERSIONS: frozenset[str] = frozenset({"1.0.0", "2.0.0"})
UNIFIED_TOP_LEVEL_FILES: tuple[str, ...] = (
    "skill_set.json",
    "phase_manifest.json",
    "component_registry.json",
)
UNIFIED_TOP_LEVEL_DIRS: tuple[str, ...] = ("skills", "effects", "phases")
FIXED_ZIP_DATE_TIME: tuple[int, int, int, int, int, int] = (2025, 1, 1, 0, 0, 0)

MAX_BUNDLE_ENTRIES = 10_000
MAX_ENTRY_BYTES = 100 * 1024 * 1024  # 100 MiB
MAX_TOTAL_UNCOMPRESSED_BYTES = 512 * 1024 * 1024  # 512 MiB
MAX_COMPRESSION_RATIO = 200.0

MANIFEST_ENTRY = "bundle_manifest.json"
CHECKSUMS_ENTRY = "SHA256SUMS.txt"

_SECRET_KEY_RE = re.compile(r"(api[_-]?key|secret|password|auth[_-]?token|bearer|private[_-]?key)", re.IGNORECASE)
_ABS_LOCAL_PATH_RE = re.compile(r"(file://|/[Uu]sers/[^/\s]+|/home/[^/\s]+|[A-Za-z]:\\[Uu]sers\\[^\\\s]+)")


def _sanitize_json_value(val: Any) -> tuple[Any, bool]:
    """Redact secret-like keys and local user home paths; returns (value, changed)."""
    if isinstance(val, dict):
        cleaned: dict[str, Any] = {}
        any_changed = False
        for k, v in val.items():
            if _SECRET_KEY_RE.search(str(k)):
                cleaned[k] = "[REDACTED]"
                any_changed = True
            else:
                new_v, ch = _sanitize_json_value(v)
                cleaned[k] = new_v
                any_changed = any_changed or ch
        return cleaned, any_changed
    if isinstance(val, list):
        out_list: list[Any] = []
        any_changed = False
        for item in val:
            new_item, ch = _sanitize_json_value(item)
            out_list.append(new_item)
            any_changed = any_changed or ch
        return out_list, any_changed
    if isinstance(val, str):
        if _ABS_LOCAL_PATH_RE.search(val):
            return _ABS_LOCAL_PATH_RE.sub("<REDACTED_LOCAL_PATH>", val), True
        return val, False
    return val, False


def _is_zip_symlink(info: zipfile.ZipInfo) -> bool:
    unix_mode = (info.external_attr >> 16) & 0o170000
    return unix_mode == stat.S_IFLNK


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _iter_project_files(pdir: Path) -> list[tuple[str, Path]]:
    """Collect all regular non-symlink files inside a project directory in sorted POSIX order."""
    out: list[tuple[str, Path]] = []
    for root, dirs, files in os.walk(pdir, followlinks=False):
        root_path = Path(root)
        # Skip symlink dirs & reject hidden temp dirs
        dirs[:] = sorted(d for d in dirs if not (root_path / d).is_symlink() and not d.startswith("."))
        for fname in sorted(files):
            if fname.startswith("."):
                continue
            fpath = root_path / fname
            if fpath.is_symlink():
                raise FactoryError("SYMLINK_REJECTED", f"Refusing to bundle symlink: {fname}")
            if not fpath.is_file():
                continue
            rel = fpath.relative_to(pdir).as_posix()
            validate_safe_relpath(rel)
            out.append((rel, fpath))
    out.sort(key=lambda item: item[0])
    return out


def export_portable_bundle(
    projects_root: Path,
    character_id: str,
    output_zip: Path,
    *,
    allow_overwrite: bool = False,
) -> dict[str, Any]:
    """Export a self-contained deterministic portable project .zip bundle."""
    cid = validate_character_id(character_id)
    proj = load_project(projects_root, cid)
    pdir = project_dir_for(projects_root, cid)

    out_path = Path(output_zip).resolve()
    if out_path.exists() and not allow_overwrite:
        raise FactoryError(
            "OVERWRITE_REFUSED",
            f"Bundle already exists at {out_path.name}; pass allow_overwrite=True to replace",
        )
    out_path.parent.mkdir(parents=True, exist_ok=True)

    proj_files = _iter_project_files(pdir)
    if not proj_files:
        raise FactoryError("EMPTY_PROJECT", f"No files found to bundle for '{cid}'")

    # Check case collisions across entries
    seen_low: dict[str, str] = {}
    for rel, _ in proj_files:
        low = rel.lower()
        if low in seen_low and seen_low[low] != rel:
            raise FactoryError("CASE_COLLISION", f"Case collision in project: {seen_low[low]!r} vs {rel!r}")
        seen_low[low] = rel

    manifest_files: list[dict[str, Any]] = []
    checksum_lines: list[str] = []
    prepared_entries: list[tuple[str, bytes]] = []
    total_bytes = 0

    for rel, fpath in proj_files:
        arcname = f"project/{rel}"
        validate_safe_relpath(arcname)
        if fpath.suffix.lower() == ".json":
            raw_bytes = fpath.read_bytes()
            try:
                parsed = json.loads(raw_bytes.decode("utf-8"))
                sanitized, changed = _sanitize_json_value(parsed)
                if changed:
                    data = (json.dumps(sanitized, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
                else:
                    # W3: preserve exact source bytes when no redaction occurred (hash lineage!)
                    data = raw_bytes
            except (UnicodeDecodeError, json.JSONDecodeError):
                data = raw_bytes
        else:
            data = fpath.read_bytes()

        if len(data) > MAX_ENTRY_BYTES:
            raise FactoryError("ENTRY_TOO_LARGE", f"Entry '{arcname}' exceeds max size ({MAX_ENTRY_BYTES} bytes)")
        total_bytes += len(data)
        if total_bytes > MAX_TOTAL_UNCOMPRESSED_BYTES:
            raise FactoryError("BUNDLE_TOO_LARGE", "Total bundle size exceeds limit")

        digest = _sha256_bytes(data)
        prepared_entries.append((arcname, data))
        manifest_files.append({"path": arcname, "size_bytes": len(data), "sha256": digest})
        checksum_lines.append(f"{digest}  {arcname}")

    has_skills = any(
        rel == "skill_set.json" or rel.startswith("skills/") for rel, _ in proj_files
    )
    has_effects = any(
        rel == "component_registry.json" or rel.startswith("effects/") for rel, _ in proj_files
    )
    has_phases = any(
        rel == "phase_manifest.json" or rel.startswith("phases/") for rel, _ in proj_files
    )
    has_unified = has_skills or has_effects or has_phases
    chosen_schema_version = PORTABLE_BUNDLE_SCHEMA_VERSION if has_unified else LEGACY_PORTABLE_BUNDLE_SCHEMA_VERSION

    bundle_manifest: dict[str, Any] = {
        "schema_version": chosen_schema_version,
        "character_id": cid,
        "tier": proj.get("tier"),
        "role": proj.get("role"),
        "profile": proj.get("profile"),
        "current_canonical_rev": proj.get("current_canonical_rev"),
        "current_build_rev": proj.get("current_build_rev"),
        "owner_approved": bool(proj.get("owner_approved", False)),
        "game_integration_ready": False,
        "secret_sanitized": True,
        "files_count": len(manifest_files),
        "total_bytes": total_bytes,
        "files": manifest_files,
    }
    if has_unified:
        bundle_manifest["includes_skills"] = has_skills
        bundle_manifest["includes_effects"] = has_effects
        bundle_manifest["includes_phases"] = has_phases
        bundle_manifest["unified_content_summary"] = {
            "skills_files": sum(1 for r, _ in proj_files if r == "skill_set.json" or r.startswith("skills/")),
            "effects_files": sum(1 for r, _ in proj_files if r == "component_registry.json" or r.startswith("effects/")),
            "phases_files": sum(1 for r, _ in proj_files if r == "phase_manifest.json" or r.startswith("phases/")),
        }
    manifest_bytes = (json.dumps(bundle_manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    checksum_lines.append(f"{_sha256_bytes(manifest_bytes)}  {MANIFEST_ENTRY}")
    checksum_lines.sort(key=lambda ln: ln.split("  ", 1)[1])
    checksums_bytes = ("\n".join(checksum_lines) + "\n").encode("utf-8")

    # Write atomically via temp file in same directory
    fd, tmp_name = tempfile.mkstemp(prefix=".bundle_", suffix=".tmp", dir=str(out_path.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        with zipfile.ZipFile(tmp_path, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            all_items = sorted(
                [(MANIFEST_ENTRY, manifest_bytes), (CHECKSUMS_ENTRY, checksums_bytes), *prepared_entries],
                key=lambda item: item[0],
            )
            for arcname, payload in all_items:
                zi = zipfile.ZipInfo(filename=arcname, date_time=FIXED_ZIP_DATE_TIME)
                zi.compress_type = zipfile.ZIP_DEFLATED
                zi.external_attr = 0o100644 << 16
                zf.writestr(zi, payload)
        os.replace(tmp_path, out_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)

    zip_sha = sha256_file(out_path)
    return {
        "ok": True,
        "schema_version": chosen_schema_version,
        "character_id": cid,
        "bundle_path": out_path.name,
        "bundle_size_bytes": out_path.stat().st_size,
        "bundle_sha256": zip_sha,
        "files_count": len(manifest_files),
        "total_uncompressed_bytes": total_bytes,
        "includes_skills": has_skills,
        "includes_effects": has_effects,
        "includes_phases": has_phases,
    }


def _validate_zip_members(zf: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    """Fail-closed validation of all ZIP entries before reading/extracting any data."""
    infos = zf.infolist()
    if len(infos) > MAX_BUNDLE_ENTRIES:
        raise FactoryError("BUNDLE_TOO_MANY_ENTRIES", f"Bundle has {len(infos)} entries (limit {MAX_BUNDLE_ENTRIES})")

    seen_low: dict[str, str] = {}
    total_size = 0
    valid_files: list[zipfile.ZipInfo] = []

    for info in infos:
        name = info.filename
        if _is_zip_symlink(info):
            raise FactoryError("SYMLINK_REJECTED", f"Symlink entry forbidden in bundle: {name!r}")
        if info.is_dir():
            # Still validate dir path
            stripped = name.rstrip("/")
            if stripped:
                validate_safe_relpath(stripped)
            continue
        validate_safe_relpath(name)
        low = name.lower()
        if low in seen_low:
            if seen_low[low] == name:
                raise FactoryError("DUPLICATE_ENTRY", f"Duplicate ZIP entry: {name!r}")
            raise FactoryError("CASE_COLLISION", f"Case collision in bundle: {seen_low[low]!r} vs {name!r}")
        seen_low[low] = name

        if info.file_size < 0 or info.file_size > MAX_ENTRY_BYTES:
            raise FactoryError("ENTRY_TOO_LARGE", f"Entry '{name}' size {info.file_size} exceeds limit")
        total_size += info.file_size
        if total_size > MAX_TOTAL_UNCOMPRESSED_BYTES:
            raise FactoryError("BUNDLE_TOO_LARGE", f"Total uncompressed size {total_size} exceeds limit")
        if info.compress_size > 0 and info.file_size / max(1, info.compress_size) > MAX_COMPRESSION_RATIO:
            raise FactoryError("ZIP_BOMB_DETECTED", f"Suspicious compression ratio on entry '{name}'")
        valid_files.append(info)

    return valid_files


def _parse_checksums(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        ln = line.strip()
        if not ln:
            continue
        if "  " not in ln:
            raise FactoryError("INVALID_CHECKSUMS", f"Malformed SHA256SUMS line: {ln!r}")
        digest, rel = ln.split("  ", 1)
        if not re.fullmatch(r"[a-fA-F0-9]{64}", digest):
            raise FactoryError("INVALID_CHECKSUMS", f"Invalid SHA-256 digest in SHA256SUMS.txt: {digest!r}")
        validate_safe_relpath(rel)
        if rel in out:
            raise FactoryError("INVALID_CHECKSUMS", f"Duplicate path in SHA256SUMS.txt: {rel!r}")
        out[rel] = digest.lower()
    return out


def verify_portable_bundle(bundle_zip: Path) -> dict[str, Any]:
    """Fail-closed verification of a portable project bundle without extracting to disk."""
    zpath = Path(bundle_zip)
    if zpath.is_symlink():
        raise FactoryError("SYMLINK_REJECTED", f"Symlink bundle rejected: {zpath.name}")
    if not zpath.is_file():
        raise FactoryError("FILE_NOT_FOUND", f"Bundle not found: {zpath.name}")
    if not zipfile.is_zipfile(zpath):
        raise FactoryError("INVALID_BUNDLE", f"File is not a valid ZIP archive: {zpath.name}")

    with zipfile.ZipFile(zpath, mode="r") as zf:
        valid_files = _validate_zip_members(zf)
        by_name = {info.filename: info for info in valid_files}

        if MANIFEST_ENTRY not in by_name:
            raise FactoryError("MISSING_BUNDLE_MANIFEST", f"Missing {MANIFEST_ENTRY}")
        if CHECKSUMS_ENTRY not in by_name:
            raise FactoryError("MISSING_CHECKSUMS", f"Missing {CHECKSUMS_ENTRY}")

        manifest_raw = zf.read(MANIFEST_ENTRY).decode("utf-8")
        if _ABS_LOCAL_PATH_RE.search(manifest_raw):
            raise FactoryError("ABSOLUTE_PATH_LEAK", "bundle_manifest.json contains local absolute/home path")
        manifest, dup_keys = parse_json_strict(manifest_raw)
        if dup_keys:
            raise FactoryError("INVALID_BUNDLE_MANIFEST", f"Duplicate keys in bundle_manifest.json: {dup_keys}")
        if not isinstance(manifest, dict):
            raise FactoryError("INVALID_BUNDLE_MANIFEST", "bundle_manifest.json root must be an object")
        if manifest.get("schema_version") not in SUPPORTED_BUNDLE_SCHEMA_VERSIONS:
            raise FactoryError(
                "UNSUPPORTED_BUNDLE_SCHEMA",
                f"Unsupported bundle schema_version: {manifest.get('schema_version')!r}",
            )
        cid = validate_character_id(str(manifest.get("character_id", "")))

        checksums = _parse_checksums(zf.read(CHECKSUMS_ENTRY).decode("utf-8"))
        expected_manifest_sha = checksums.get(MANIFEST_ENTRY)
        actual_manifest_sha = _sha256_bytes(zf.read(MANIFEST_ENTRY))
        if expected_manifest_sha != actual_manifest_sha:
            raise FactoryError("SHA256_MISMATCH", f"Checksum mismatch for {MANIFEST_ENTRY}")

        listed_files: dict[str, str] = {}
        for item in manifest.get("files", []):
            p = validate_safe_relpath(str(item["path"]))
            s = str(item["sha256"]).lower()
            listed_files[p] = s

        actual_project_entries = {n for n in by_name.keys() if n not in (MANIFEST_ENTRY, CHECKSUMS_ENTRY)}
        if set(listed_files.keys()) != actual_project_entries:
            raise FactoryError(
                "BUNDLE_INVENTORY_MISMATCH",
                "ZIP contents do not exactly match bundle_manifest.json file inventory",
            )

        for rel in sorted(actual_project_entries):
            if not rel.startswith("project/"):
                raise FactoryError("INVALID_BUNDLE_PATH", f"Unexpected top-level entry: {rel!r}")
            data = zf.read(rel)
            if len(data) > MAX_ENTRY_BYTES:
                raise FactoryError("ENTRY_TOO_LARGE", f"Decoded entry '{rel}' exceeds limit")
            digest = _sha256_bytes(data)
            if digest != listed_files[rel]:
                raise FactoryError("SHA256_MISMATCH", f"Manifest SHA-256 mismatch for '{rel}'")
            if checksums.get(rel) != digest:
                raise FactoryError("SHA256_MISMATCH", f"SHA256SUMS.txt mismatch for '{rel}'")

    return {
        "ok": True,
        "schema_version": manifest.get("schema_version"),
        "character_id": cid,
        "bundle_sha256": sha256_file(zpath),
        "files_verified": len(actual_project_entries),
        "total_bytes": int(manifest.get("total_bytes", 0)),
        "profile": manifest.get("profile"),
        "current_build_rev": manifest.get("current_build_rev"),
        "includes_skills": bool(manifest.get("includes_skills", False)),
        "includes_effects": bool(manifest.get("includes_effects", False)),
        "includes_phases": bool(manifest.get("includes_phases", False)),
        "game_integration_ready": False,
    }


def import_portable_bundle(
    bundle_zip: Path,
    target_projects_root: Path,
    *,
    character_id: str | None = None,
    allow_overwrite: bool = False,
) -> dict[str, Any]:
    """Verify and atomically restore a portable bundle into target_projects_root/<character_id>."""
    verification = verify_portable_bundle(bundle_zip)
    cid = validate_character_id(character_id or str(verification["character_id"]))

    root = Path(target_projects_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    check_case_collision(root, cid)
    dest_dir = resolve_safe_path(root, cid)
    if dest_dir.exists() and not allow_overwrite:
        raise FactoryError(
            "OVERWRITE_REFUSED",
            f"Destination project '{cid}' already exists; pass allow_overwrite=True to replace",
        )

    staging_dir = Path(tempfile.mkdtemp(prefix=".import_staging_", dir=str(root)))
    try:
        with zipfile.ZipFile(Path(bundle_zip), mode="r") as zf:
            valid_files = _validate_zip_members(zf)
            for info in valid_files:
                name = info.filename
                if name in (MANIFEST_ENTRY, CHECKSUMS_ENTRY):
                    continue
                if not name.startswith("project/"):
                    continue
                inner_rel = name[len("project/") :]
                validate_safe_relpath(inner_rel)
                target_file = staging_dir / Path(*PurePosixPath(inner_rel).parts)
                target_file.parent.mkdir(parents=True, exist_ok=True)
                data = zf.read(name)
                if len(data) > MAX_ENTRY_BYTES:
                    raise FactoryError("ENTRY_TOO_LARGE", f"Entry '{name}' exceeds max bytes")
                target_file.write_bytes(data)

        # If restoring under a renamed character_id, rewrite project.json character_id safely
        proj_json_path = staging_dir / "project.json"
        if not proj_json_path.is_file():
            raise FactoryError("INVALID_BUNDLE", "Restored bundle missing project/project.json")
        proj_data = json.loads(proj_json_path.read_text(encoding="utf-8"))
        if proj_data.get("character_id") != cid:
            proj_data["character_id"] = cid
            proj_data["game_integration_ready"] = False
            atomic_write_json(proj_json_path, proj_data, sort_keys=True)

        # Atomic swap (backup old dir if overwriting)
        backup_dir: Path | None = None
        if dest_dir.exists():
            backup_dir = Path(tempfile.mkdtemp(prefix=".import_backup_", dir=str(root)))
            backup_dir.rmdir()
            os.replace(dest_dir, backup_dir)
        try:
            os.replace(staging_dir, dest_dir)
        except Exception:
            if backup_dir is not None and backup_dir.exists():
                os.replace(backup_dir, dest_dir)
            raise
        if backup_dir is not None and backup_dir.exists():
            shutil.rmtree(backup_dir, ignore_errors=True)
    except Exception:
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)
        raise

    # Sanity-check restored project loads cleanly
    restored_proj = load_project(root, cid)
    return {
        "ok": True,
        "character_id": cid,
        "source_character_id": verification["character_id"],
        "files_restored": verification["files_verified"],
        "bundle_sha256": verification["bundle_sha256"],
        "profile": restored_proj.get("profile"),
        "current_build_rev": restored_proj.get("current_build_rev"),
        "game_integration_ready": False,
    }
