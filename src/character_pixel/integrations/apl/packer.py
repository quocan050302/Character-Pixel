"""Packer isolation runner and asset-stem collision detection."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

from character_pixel.integrations.apl.contract import (
    COLLISION_SCAN_EXTENSIONS,
    COLLISION_SCAN_ROOTS,
    FORBIDDEN_SPRITE_STAGING_NAMES,
    PACKER_SCRIPT_PATH,
    SANDBOX_MARKER_FILENAME,
    SPRITES_DIR,
)
from character_pixel.integrations.apl.security import (
    AplBridgeError,
    resolve_safe_child,
    sha256_file,
)


def _should_skip_snapshot_path(rel_posix: str) -> bool:
    parts = rel_posix.split("/")
    if ".git" in parts or "__pycache__" in parts:
        return True
    if rel_posix == SANDBOX_MARKER_FILENAME:
        return True
    return False


def snapshot_tree_hashes(root: Path) -> dict[str, str]:
    """Return deterministic {relative_posix: sha256} map for regular files under root."""
    out: dict[str, str] = {}
    if not root.is_dir():
        return out
    for item in sorted(root.rglob("*"), key=lambda p: p.relative_to(root).as_posix()):
        if not item.is_file() or item.is_symlink():
            continue
        rel = item.relative_to(root).as_posix()
        if _should_skip_snapshot_path(rel):
            continue
        out[rel] = sha256_file(item)
    return out


def find_forbidden_sprite_staging(game_root: Path) -> list[str]:
    """Detect forbidden JSON/Luau files sitting inside assets/original/sprites/."""
    found: list[str] = []
    sprites_dir = resolve_safe_child(game_root, SPRITES_DIR, allow_missing=True)
    if not sprites_dir.is_dir():
        return found
    for item in sorted(sprites_dir.iterdir(), key=lambda p: p.name.lower()):
        if item.name.lower() in FORBIDDEN_SPRITE_STAGING_NAMES:
            found.append(f"{SPRITES_DIR}/{item.name}")
    return found


def _collect_existing_stems(game_root: Path) -> dict[str, list[str]]:
    existing_by_stem: dict[str, list[str]] = {}
    for scan_root in COLLISION_SCAN_ROOTS:
        root_dir = resolve_safe_child(game_root, scan_root, allow_missing=True)
        if not root_dir.is_dir():
            continue
        for item in sorted(root_dir.rglob("*"), key=lambda p: p.relative_to(game_root).as_posix()):
            if not item.is_file() or item.is_symlink():
                continue
            if item.suffix.lower() not in COLLISION_SCAN_EXTENSIONS:
                continue
            rel = item.relative_to(game_root).as_posix()
            stem_key = item.stem.lower()
            existing_by_stem.setdefault(stem_key, []).append(rel)
    return existing_by_stem


def scan_preexisting_stem_collisions(game_root: Path) -> list[dict[str, Any]]:
    """List pre-existing duplicate PNG/WAV stems across game assets (sorted deterministically)."""
    existing_by_stem = _collect_existing_stems(game_root)
    duplicates: list[dict[str, Any]] = []
    for stem_key in sorted(existing_by_stem.keys()):
        paths = sorted(existing_by_stem[stem_key])
        if len(paths) > 1:
            duplicates.append({"stem": stem_key, "paths": paths})
    return duplicates


def scan_stem_collisions(
    game_root: Path,
    planned_page_targets: list[tuple[str, str]],
) -> list[dict[str, Any]]:
    """Detect PNG/WAV filename-stem collisions (case-insensitive) across game assets.

    Args:
        game_root: Root of the target game repository copy.
        planned_page_targets: List of (staged_rel_posix, stem) tuples for planned PNG pages.
    """
    existing_by_stem = _collect_existing_stems(game_root)
    planned_by_stem: dict[str, list[str]] = {}
    collisions: list[dict[str, Any]] = []

    for rel, stem in planned_page_targets:
        stem_key = stem.lower()
        planned_by_stem.setdefault(stem_key, []).append(rel)

        # Collide if any existing PNG or WAV with same stem sits at a DIFFERENT path.
        for existing_rel in existing_by_stem.get(stem_key, []):
            if existing_rel.lower() != rel.lower():
                collisions.append(
                    {
                        "code": "PAGE_KEY_COLLISION",
                        "stem": stem_key,
                        "planned_path": rel,
                        "existing_path": existing_rel,
                    }
                )
            elif existing_rel != rel:
                collisions.append(
                    {
                        "code": "CASE_COLLISION",
                        "stem": stem_key,
                        "planned_path": rel,
                        "existing_path": existing_rel,
                    }
                )

    for stem_key, rels in sorted(planned_by_stem.items()):
        if len(rels) > 1:
            collisions.append(
                {
                    "code": "DUPLICATE_PLANNED_STEM",
                    "stem": stem_key,
                    "planned_paths": sorted(rels),
                }
            )

    collisions.sort(
        key=lambda c: (
            c["code"],
            c["stem"],
            c.get("planned_path", ""),
            c.get("existing_path", ""),
        )
    )
    return collisions


def run_packer_isolated(
    sandbox_root: Path,
    *,
    allowed_diff_paths: set[str],
    packer_rel_path: str = PACKER_SCRIPT_PATH,
    timeout_seconds: int = 60,
) -> dict[str, Any]:
    """Run tools/ui/pack.py inside sandbox and verify unrelated UI/audio/rects are untouched."""
    forbidden_before = find_forbidden_sprite_staging(sandbox_root)
    if forbidden_before:
        raise AplBridgeError(
            "FORBIDDEN_SPRITE_STAGING",
            f"Forbidden files present in {SPRITES_DIR}/ before packing: {', '.join(forbidden_before)}",
            details={"paths": forbidden_before},
        )

    packer_script = resolve_safe_child(sandbox_root, packer_rel_path, allow_missing=False)
    before = snapshot_tree_hashes(sandbox_root)

    try:
        proc = subprocess.run(
            [sys.executable, str(packer_script)],
            cwd=str(sandbox_root),
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "ok": False,
            "status": "PACKER_EXECUTION_ERROR",
            "direct_packer_blocked": True,
            "returncode": -1,
            "error": str(exc),
            "allowed_diffs": [],
            "unrelated_diffs": [],
            "asset_only_compile_option": {
                "recommended": True,
                "reason": "Direct pack.py failed to execute; use deterministic asset-only staging and patch artifacts.",
            },
        }

    after = snapshot_tree_hashes(sandbox_root)

    allowed_diffs: list[dict[str, Any]] = []
    unrelated_diffs: list[dict[str, Any]] = []

    all_paths = sorted(set(before.keys()) | set(after.keys()))
    for rel in all_paths:
        old_sha = before.get(rel)
        new_sha = after.get(rel)
        if old_sha == new_sha:
            continue
        change = "added" if old_sha is None else ("deleted" if new_sha is None else "modified")
        entry = {
            "path": rel,
            "change": change,
            "old_sha256": old_sha,
            "new_sha256": new_sha,
        }
        if rel in allowed_diff_paths:
            allowed_diffs.append(entry)
        else:
            unrelated_diffs.append(entry)

    if proc.returncode != 0:
        return {
            "ok": False,
            "status": "PACKER_FAILED",
            "direct_packer_blocked": True,
            "returncode": proc.returncode,
            "stdout_tail": proc.stdout[-1000:],
            "stderr_tail": proc.stderr[-1000:],
            "allowed_diffs": allowed_diffs,
            "unrelated_diffs": unrelated_diffs,
            "asset_only_compile_option": {
                "recommended": True,
                "reason": "pack.py exited non-zero; inspect diagnostics or use asset-only deterministic patch option.",
            },
        }

    if unrelated_diffs:
        return {
            "ok": False,
            "status": "PACKER_UNRELATED_DIFF",
            "direct_packer_blocked": True,
            "returncode": proc.returncode,
            "allowed_diffs": allowed_diffs,
            "unrelated_diffs": unrelated_diffs,
            "asset_only_compile_option": {
                "recommended": True,
                "reason": (
                    "Direct pack.py mutated unrelated UI sheets, audio, or Rects outside the "
                    "planned actor scope; direct packer workflow is blocked. Use the emitted "
                    "asset-only deterministic compile/patch artifacts instead."
                ),
                "unrelated_paths": [d["path"] for d in unrelated_diffs],
            },
        }

    return {
        "ok": True,
        "status": "PACKER_ISOLATED_OK",
        "direct_packer_blocked": False,
        "returncode": proc.returncode,
        "allowed_diffs": allowed_diffs,
        "unrelated_diffs": [],
        "asset_only_compile_option": {
            "recommended": False,
            "reason": "Direct pack.py respected actor scope with zero unrelated diffs.",
        },
    }
