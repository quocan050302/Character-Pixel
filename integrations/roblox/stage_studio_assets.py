#!/usr/bin/env python3
"""Portable cross-platform helper to stage exported PNG atlases into Roblox Studio.

Copies PNG pages from an exported Character-Pixel Roblox bundle into a local
Roblox Studio ``content`` directory so they can be previewed offline via
``rbxasset://`` URIs before uploading to the cloud as ``rbxassetid://``.

Supports macOS and Windows with zero hardcoded personal paths.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import platform
import shutil
import sys
from pathlib import Path


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def detect_studio_content_dir() -> Path | None:
    """Best-effort detection of Roblox Studio's local content directory."""
    env_override = os.environ.get("ROBLOX_STUDIO_CONTENT_DIR", "").strip()
    if env_override:
        return Path(env_override).expanduser()

    system = platform.system()
    if system == "Darwin":
        candidates = [
            Path("/Applications/RobloxStudio.app/Contents/Resources/content"),
            Path.home() / "Applications/RobloxStudio.app/Contents/Resources/content",
        ]
        for candidate in candidates:
            if candidate.is_dir():
                return candidate
    elif system == "Windows":
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app_data:
            versions_dir = Path(local_app_data) / "Roblox" / "Versions"
            if versions_dir.is_dir():
                version_dirs = sorted(
                    (p for p in versions_dir.iterdir() if p.is_dir() and (p / "RobloxStudioBeta.exe").is_file()),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
                for ver in version_dirs:
                    content = ver / "content"
                    if content.is_dir():
                        return content
    return None


def stage_assets(
    bundle_dir: Path,
    studio_content_dir: Path,
    subdir: str,
    dry_run: bool = False,
) -> list[tuple[Path, Path, str, str]]:
    """Copy PNG atlas pages into studio_content_dir/subdir and verify SHA-256."""
    bundle_dir = bundle_dir.resolve()
    if not bundle_dir.is_dir():
        raise FileNotFoundError(f"Exported bundle directory not found: {bundle_dir}")

    png_files = sorted(p for p in bundle_dir.iterdir() if p.is_file() and p.suffix.lower() == ".png")
    if not png_files:
        raise FileNotFoundError(f"No PNG files found in bundle directory: {bundle_dir}")

    clean_subdir = Path(subdir)
    if clean_subdir.is_absolute() or ".." in clean_subdir.parts:
        raise ValueError(f"Unsafe subdir (must be relative without '..'): {subdir!r}")

    target_dir = studio_content_dir / clean_subdir
    results: list[tuple[Path, Path, str, str]] = []

    if not dry_run:
        target_dir.mkdir(parents=True, exist_ok=True)

    for src in png_files:
        dst = target_dir / src.name
        src_hash = sha256_file(src)
        if not dry_run:
            shutil.copy2(src, dst)
            dst_hash = sha256_file(dst)
            if src_hash != dst_hash:
                raise RuntimeError(f"SHA-256 mismatch after staging {src.name}: {src_hash} != {dst_hash}")
        rbxasset_uri = f"rbxasset://{clean_subdir.as_posix()}/{src.name}"
        results.append((src, dst, src_hash, rbxasset_uri))

    return results


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Stage exported Character-Pixel Roblox PNG atlases into Roblox Studio's content directory."
    )
    parser.add_argument(
        "--bundle-dir",
        type=Path,
        required=True,
        help="Path to the exported Roblox bundle directory containing PNG atlas pages.",
    )
    parser.add_argument(
        "--studio-content-dir",
        type=Path,
        default=None,
        help="Target Roblox Studio content directory (overrides ROBLOX_STUDIO_CONTENT_DIR env var).",
    )
    parser.add_argument(
        "--subdir",
        type=str,
        default=None,
        help="Relative subdirectory under content/ (default: character_pixel/<bundle_dir.name>).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print planned copies and rbxasset:// URIs without writing files.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    content_dir = args.studio_content_dir or detect_studio_content_dir()
    if content_dir is None:
        print(
            "ERROR: Could not auto-detect Roblox Studio content directory. "
            "Pass --studio-content-dir or set ROBLOX_STUDIO_CONTENT_DIR.",
            file=sys.stderr,
        )
        return 2

    subdir = args.subdir or f"character_pixel/{args.bundle_dir.name}"
    results = stage_assets(
        bundle_dir=args.bundle_dir,
        studio_content_dir=content_dir,
        subdir=subdir,
        dry_run=args.dry_run,
    )

    mode = "DRY-RUN" if args.dry_run else "STAGED"
    print(f"[{mode}] Destination: {content_dir / subdir}")
    for _src, dst, digest, uri in results:
        print(f"  {dst.name}  sha256={digest[:12]}...  uri={uri}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
