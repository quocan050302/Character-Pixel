"""Generic engine-agnostic bundle exporter for Character-Pixel."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import Any

_ASCII_SNAKE_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_ABS_OR_DRIVE_RE = re.compile(r"^(?:[A-Za-z]:|/|\\)")


def sha256_file(path: Path) -> str:
    """Compute lowercase hexadecimal SHA-256 digest of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ensure_relative_posix(value: str, label: str = "path") -> str:
    """Validate that a string is a safe relative POSIX path with no traversal."""
    if not value or _ABS_OR_DRIVE_RE.match(value) or "\\" in value:
        raise ValueError(f"Unsafe or non-relative {label}: {value!r}")
    parts = value.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"Invalid path segment in {label}: {value!r}")
    return value


def _assert_no_absolute_paths(obj: Any, location: str = "$") -> None:
    """Recursively ensure exported JSON contains zero absolute paths or drives."""
    if isinstance(obj, dict):
        for key, value in obj.items():
            _assert_no_absolute_paths(value, f"{location}.{key}")
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _assert_no_absolute_paths(item, f"{location}[{idx}]")
    elif isinstance(obj, str):
        forbidden_uri_prefix = "file:" + "//"
        if (
            obj.startswith("/Users/")
            or obj.startswith("/home/")
            or obj.startswith(forbidden_uri_prefix)
            or re.match(r"^[A-Za-z]:[\\/]", obj)
        ):
            raise ValueError(f"Forbidden absolute path or URI at {location}: {obj!r}")


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    """Write deterministic UTF-8 JSON with sorted keys and trailing newline."""
    _assert_no_absolute_paths(payload)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=True) + "\n"
    path.write_text(text, encoding="utf-8", newline="\n")


def _write_sha256sums(out_dir: Path) -> Path:
    """Write deterministic SHA256SUMS.txt covering all files in out_dir."""
    sums_path = out_dir / "SHA256SUMS.txt"
    entries: list[str] = []
    for file_path in sorted(out_dir.rglob("*"), key=lambda p: p.relative_to(out_dir).as_posix()):
        if not file_path.is_file() or file_path == sums_path:
            continue
        rel = file_path.relative_to(out_dir).as_posix()
        entries.append(f"{sha256_file(file_path)}  {rel}")
    sums_path.write_text("\n".join(entries) + ("\n" if entries else ""), encoding="utf-8", newline="\n")
    return sums_path


def _load_manifest(bundle_dir: Path) -> dict[str, Any]:
    manifest_path = bundle_dir / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Bundle manifest not found: {manifest_path}")
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Manifest must be a JSON object: {manifest_path}")
    actor_id = data.get("id", "")
    if not isinstance(actor_id, str) or not _ASCII_SNAKE_RE.match(actor_id):
        raise ValueError(f"Invalid ASCII snake_case actor id in manifest: {actor_id!r}")
    return data


def _resolve_page_entries(bundle_dir: Path, manifest: dict[str, Any]) -> list[tuple[int, str, Path]]:
    """Normalize manifest pages (list or dict) to (index, rel_name, source_path)."""
    raw_pages = manifest.get("pages")
    resolved: list[tuple[int, str, Path]] = []

    def find_file(rel: str) -> Path:
        candidates = [bundle_dir / rel, bundle_dir / "atlas" / Path(rel).name, bundle_dir / Path(rel).name]
        for candidate in candidates:
            if candidate.is_file():
                return candidate
        raise FileNotFoundError(f"Atlas page PNG not found for {rel!r} in {bundle_dir}")

    if isinstance(raw_pages, list):
        for pos, entry in enumerate(raw_pages):
            if not isinstance(entry, dict):
                raise ValueError(f"Invalid page entry at index {pos}")
            idx = int(entry.get("index", pos))
            rel = ensure_relative_posix(str(entry["path"]), f"pages[{pos}].path")
            src = find_file(rel)
            resolved.append((idx, Path(rel).name, src))
    elif isinstance(raw_pages, dict):
        items = list(raw_pages.items())
        for pos, (key, value) in enumerate(items):
            if isinstance(value, dict) and "path" in value:
                idx = int(key) if str(key).isdigit() else pos
                rel = ensure_relative_posix(str(value["path"]), f"pages[{key}].path")
                src = find_file(rel)
                resolved.append((idx, Path(rel).name, src))
            elif isinstance(value, str):
                # POC-03 / pack.py style: {"page_filename.png": "<sha256>"}
                rel = ensure_relative_posix(str(key), f"pages[{key}]")
                src = find_file(rel)
                resolved.append((pos, Path(rel).name, src))
            else:
                raise ValueError(f"Unsupported page entry format for key {key!r}")
    else:
        raise ValueError("Manifest 'pages' must be a list or object")

    resolved.sort(key=lambda item: item[0])
    if not resolved:
        raise ValueError("Manifest contains zero atlas pages")
    return resolved


def _copy_asset_subdir(src_dir: Path, dst_dir: Path) -> int:
    """Copy PNG/GIF assets from a bundle subdirectory preserving relative layout."""
    if not src_dir.is_dir():
        return 0
    count = 0
    for file_path in sorted(src_dir.rglob("*")):
        if not file_path.is_file():
            continue
        if file_path.suffix.lower() not in {".png", ".gif"}:
            continue
        rel = file_path.relative_to(src_dir)
        target = dst_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(file_path, target)
        count += 1
    return count


def export_generic(bundle_dir: Path, out_dir: Path) -> dict[str, Any]:
    """Export a clean engine-agnostic bundle with zero absolute paths.

    Outputs:
        - ``manifest.json`` (normalized relative POSIX paths, deterministic JSON)
        - atlas PNG pages at bundle root
        - ``frames/`` (if present in source bundle)
        - ``gifs/`` (if present in source bundle)
        - ``SHA256SUMS.txt``
    """
    bundle_dir = Path(bundle_dir)
    out_dir = Path(out_dir)
    manifest = _load_manifest(bundle_dir)
    actor_id = manifest["id"]

    pages = _resolve_page_entries(bundle_dir, manifest)
    out_dir.mkdir(parents=True, exist_ok=True)

    exported_pages: list[dict[str, Any]] = []
    for idx, filename, src_path in pages:
        dst_path = out_dir / filename
        shutil.copy2(src_path, dst_path)
        digest = sha256_file(dst_path)

        page_info: dict[str, Any] = {
            "index": idx,
            "path": filename,
            "sha256": digest,
        }
        # Preserve width/height if present in source manifest
        raw_pages = manifest.get("pages")
        if isinstance(raw_pages, list):
            for entry in raw_pages:
                if isinstance(entry, dict) and int(entry.get("index", -1)) == idx:
                    if "width" in entry:
                        page_info["width"] = int(entry["width"])
                    if "height" in entry:
                        page_info["height"] = int(entry["height"])
                    break
        elif isinstance(raw_pages, dict) and isinstance(raw_pages.get(str(idx)), dict):
            entry = raw_pages[str(idx)]
            if "width" in entry:
                page_info["width"] = int(entry["width"])
            if "height" in entry:
                page_info["height"] = int(entry["height"])

        exported_pages.append(page_info)

    clean_manifest = json.loads(json.dumps(manifest))
    clean_manifest["pages"] = exported_pages
    if isinstance(clean_manifest.get("source_lineage"), dict):
        lineage = clean_manifest["source_lineage"]
        if isinstance(lineage.get("reference_path"), str):
            lineage["reference_path"] = ensure_relative_posix(
                lineage["reference_path"], "source_lineage.reference_path"
            )
        if isinstance(lineage.get("inputs"), list):
            for i, inp in enumerate(lineage["inputs"]):
                if isinstance(inp, dict) and isinstance(inp.get("path"), str):
                    inp["path"] = ensure_relative_posix(
                        inp["path"], f"source_lineage.inputs[{i}].path"
                    )

    _write_json(out_dir / "manifest.json", clean_manifest)

    frames_copied = _copy_asset_subdir(bundle_dir / "frames", out_dir / "frames")
    gifs_copied = _copy_asset_subdir(bundle_dir / "gifs", out_dir / "gifs")
    sums_path = _write_sha256sums(out_dir)

    total_files = sum(1 for p in out_dir.rglob("*") if p.is_file())
    states = sorted(clean_manifest.get("states", {}).keys())

    return {
        "target": "generic",
        "id": actor_id,
        "out_dir": str(out_dir),
        "pages": [p["path"] for p in exported_pages],
        "states": states,
        "frames_copied": frames_copied,
        "gifs_copied": gifs_copied,
        "file_count": total_files,
        "sha256sums": sums_path.name,
    }
