"""Read-only inspection, deterministic planning, and verification for the APL bridge."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from PIL import Image

from character_pixel.integrations.apl.contract import (
    APL_BRIDGE_VERSION,
    APL_CONTRACT_VERSION,
    AUDIO_DIR,
    CATALOG_LUAU_PATH,
    DEFAULT_ACTOR_ANCHOR_POINT,
    DEFAULT_RESAMPLE_MODE,
    FORBIDDEN_SPRITE_STAGING_NAMES,
    KEY_SHEETS_DIR,
    LEGACY_9_STATES,
    LEGACY_9_STATE_CONTRACT,
    MAX_ATLAS_PAGE_SIZE,
    PACKER_SCRIPT_PATH,
    PLAN_SCHEMA_VERSION,
    PREREQUISITE_PATHS,
    PROTECTED_WHOLE_REPLACE_PATHS,
    RECTS_LUAU_PATH,
    RUNTIME_BLOCKED_PROFILES,
    SPRITES_DIR,
    SUPPORTED_PROFILES,
    UI_DIR,
)
from character_pixel.integrations.apl.packer import (
    find_forbidden_sprite_staging,
    scan_preexisting_stem_collisions,
    scan_stem_collisions,
)
from character_pixel.integrations.apl.patches import (
    build_catalog_patch,
    render_rects_patch_luau,
    serialize_pack_actor_json,
)
from character_pixel.integrations.apl.security import (
    AplBridgeError,
    canonical_json_bytes,
    inspect_git_state,
    resolve_safe_child,
    sha256_bytes,
    sha256_file,
    sha_matches,
    validate_actor_id,
    validate_relative_posix,
    write_deterministic_json,
)


def _compute_plan_digest(plan: dict[str, Any]) -> str:
    body = {k: v for k, v in plan.items() if k not in ("plan_digest", "plan_id")}
    return sha256_bytes(canonical_json_bytes(body))


def _infer_gutter_from_states(states: dict[str, dict[str, Any]]) -> int:
    """Deterministically infer minimum positive spacing between adjacent frames on a page."""
    by_page_row: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for st in states.values():
        for x, y, w, _h, p_idx in st["frames"]:
            by_page_row.setdefault((int(p_idx), int(y)), []).append((int(x), int(x) + int(w)))
    gaps: list[int] = []
    for intervals in by_page_row.values():
        ordered = sorted(set(intervals))
        for (_, end_a), (start_b, _) in zip(ordered, ordered[1:]):
            gap = start_b - end_a
            if gap > 0:
                gaps.append(gap)
    return min(gaps) if gaps else 0


def _load_json_object(path: Path, label: str) -> dict[str, Any]:
    if not path.is_file():
        raise AplBridgeError("MISSING_FILE", f"{label} not found: {path.name}")
    try:
        # utf-8-sig handles UTF-8 BOM files emitted by Windows PowerShell 5.1.
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AplBridgeError("MALFORMED_JSON", f"Invalid JSON in {label}: {exc}") from exc
    if not isinstance(data, dict):
        raise AplBridgeError("MALFORMED_JSON", f"{label} root must be a JSON object")
    return data


def _resolve_bundle_manifest(bundle: Path) -> tuple[Path, Path]:
    if bundle.is_file():
        return bundle.parent, bundle
    manifest_path = bundle / "manifest.json"
    if manifest_path.is_file():
        return bundle, manifest_path
    raise AplBridgeError("MISSING_BUNDLE", "Bundle manifest.json not found")


def _normalize_events(raw_events: Any, state_name: str, frame_count: int) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    if raw_events is None:
        return events
    if isinstance(raw_events, dict):
        for k, v in raw_events.items():
            try:
                fi = int(k)
            except (TypeError, ValueError) as exc:
                raise AplBridgeError("INVALID_EVENT", f"Non-integer event frame {k!r} in state {state_name!r}") from exc
            events.append({"name": str(v), "frame": fi})
    elif isinstance(raw_events, list):
        for item in raw_events:
            if not isinstance(item, dict) or "name" not in item or "frame" not in item:
                raise AplBridgeError("INVALID_EVENT", f"Malformed event entry in state {state_name!r}")
            events.append({"name": str(item["name"]), "frame": int(item["frame"])})
    else:
        raise AplBridgeError("INVALID_EVENT", f"Unsupported events format in state {state_name!r}")

    seen: set[tuple[int, str]] = set()
    for ev in events:
        validate_actor_id(ev["name"], label=f"states.{state_name}.events.name")
        if ev["frame"] < 0 or ev["frame"] >= frame_count:
            raise AplBridgeError(
                "EVENT_OUT_OF_RANGE",
                f"State {state_name!r} event {ev['name']!r} frame {ev['frame']} out of range [0, {frame_count - 1}]",
            )
        key = (ev["frame"], ev["name"])
        if key in seen:
            raise AplBridgeError("DUPLICATE_EVENT", f"Duplicate event {ev['name']!r} at frame {ev['frame']} in {state_name!r}")
        seen.add(key)

    events.sort(key=lambda e: (e["frame"], e["name"]))
    return events


def _parse_bundle_pages(bundle_dir: Path, manifest: dict[str, Any], filename_stem: str) -> list[dict[str, Any]]:
    raw_pages = manifest.get("pages")
    parsed: list[tuple[int, str, dict[str, Any]]] = []

    if isinstance(raw_pages, list):
        for pos, entry in enumerate(raw_pages):
            if not isinstance(entry, dict) or "path" not in entry:
                raise AplBridgeError("INVALID_PAGE", f"Malformed page entry at index {pos}")
            idx = int(entry.get("index", pos))
            rel = validate_relative_posix(entry["path"], f"pages[{pos}].path")
            parsed.append((idx, rel, entry))
    elif isinstance(raw_pages, dict):
        for pos, (key, value) in enumerate(raw_pages.items()):
            if isinstance(value, dict) and "path" in value:
                idx = int(key) if str(key).isdigit() else pos
                rel = validate_relative_posix(value["path"], f"pages[{key}].path")
                parsed.append((idx, rel, value))
            elif isinstance(value, str):
                rel = validate_relative_posix(key, f"pages[{key}]")
                parsed.append((pos, rel, {"sha256": value}))
            else:
                raise AplBridgeError("INVALID_PAGE", f"Unsupported page entry for {key!r}")
    else:
        raise AplBridgeError("INVALID_PAGE", "Manifest 'pages' must be a list or object")

    if not parsed:
        raise AplBridgeError("INVALID_PAGE", "Manifest contains zero atlas pages")

    parsed.sort(key=lambda item: item[0])
    indices = [item[0] for item in parsed]
    if len(indices) != len(set(indices)):
        raise AplBridgeError("DUPLICATE_PAGE_INDEX", f"Duplicate page indices in manifest: {indices}")
    if indices != list(range(len(indices))):
        raise AplBridgeError("UNORDERED_PAGE_INDEX", f"Page indices must be contiguous 0..N-1, got {indices}")

    pages: list[dict[str, Any]] = []
    for idx, rel, entry in parsed:
        src_path = resolve_safe_child(bundle_dir, rel, allow_missing=False)
        actual_sha = sha256_file(src_path)
        expected_sha = entry.get("sha256")
        if expected_sha is not None and str(expected_sha).lower() != actual_sha:
            raise AplBridgeError(
                "PAGE_HASH_MISMATCH",
                f"Atlas page {rel} SHA-256 mismatch against manifest",
                details={"page": rel},
            )

        with Image.open(src_path) as img:
            width, height = img.size
        if width <= 0 or height <= 0 or width > MAX_ATLAS_PAGE_SIZE or height > MAX_ATLAS_PAGE_SIZE:
            raise AplBridgeError(
                "PAGE_SIZE_EXCEEDED",
                f"Atlas page {rel} dimensions {width}x{height} exceed max {MAX_ATLAS_PAGE_SIZE}x{MAX_ATLAS_PAGE_SIZE}",
            )

        staged_filename = f"{filename_stem}.png" if idx == 0 else f"{filename_stem}_{idx}.png"
        staged_path = f"{SPRITES_DIR}/{staged_filename}"
        if staged_filename.lower() in FORBIDDEN_SPRITE_STAGING_NAMES:
            raise AplBridgeError("FORBIDDEN_SPRITE_STAGING", f"Forbidden staged filename: {staged_filename}")

        pages.append(
            {
                "index": idx,
                "source_rel": rel,
                "source_abs": src_path,
                "staged_filename": staged_filename,
                "staged_path": staged_path,
                "stem": Path(staged_filename).stem,
                "width": width,
                "height": height,
                "sha256": actual_sha,
                "size_bytes": src_path.stat().st_size,
            }
        )
    return pages


def _collect_prerequisite_hashes(game_root: Path) -> tuple[dict[str, str], list[str]]:
    hashes: dict[str, str] = {}
    missing: list[str] = []

    for req in PREREQUISITE_PATHS:
        target = resolve_safe_child(game_root, req, allow_missing=True)
        if not target.exists():
            missing.append(req)
        elif target.is_file():
            hashes[req] = sha256_file(target)

    # Record Catalog.luau hash if present (optional prerequisite).
    catalog = resolve_safe_child(game_root, CATALOG_LUAU_PATH, allow_missing=True)
    if catalog.is_file():
        hashes[CATALOG_LUAU_PATH] = sha256_file(catalog)

    return dict(sorted(hashes.items())), missing


def inspect_game_repo(game_root: Path, *, expected_ref: str | None = None) -> dict[str, Any]:
    """Strictly read-only inspection of a target APL repository copy."""
    root = Path(game_root)
    if not root.is_dir():
        raise AplBridgeError("MISSING_GAME_ROOT", "Target game root directory does not exist")

    git_info = inspect_git_state(root)
    prereq_hashes, missing_prereqs = _collect_prerequisite_hashes(root)
    forbidden_in_sprites = find_forbidden_sprite_staging(root)

    # Inventory assets deterministically using relative POSIX paths only.
    def list_files(rel_dir: str, exts: set[str]) -> list[str]:
        d = resolve_safe_child(root, rel_dir, allow_missing=True)
        if not d.is_dir():
            return []
        return sorted(
            p.relative_to(root).as_posix()
            for p in d.rglob("*")
            if p.is_file() and not p.is_symlink() and p.suffix.lower() in exts
        )

    sprite_jsons = list_files(SPRITES_DIR, {".json"})
    sprite_pngs = list_files(SPRITES_DIR, {".png"})
    key_pngs = list_files(KEY_SHEETS_DIR, {".png"})
    ui_pngs = list_files(UI_DIR, {".png"})
    audio_wavs = list_files(AUDIO_DIR, {".wav"})
    preexisting_collisions = scan_preexisting_stem_collisions(root)

    errors: list[dict[str, str]] = []
    warnings: list[dict[str, Any]] = []
    if preexisting_collisions:
        warnings.append(
            {
                "code": "PREEXISTING_STEM_COLLISIONS",
                "message": (
                    f"Target has {len(preexisting_collisions)} pre-existing duplicate PNG/WAV stem(s); "
                    "direct pack.py may fail until resolved. Use asset-only compile/patch workflow."
                ),
                "count": len(preexisting_collisions),
            }
        )
    if missing_prereqs:
        errors.append(
            {
                "code": "MISSING_PREREQUISITES",
                "message": f"Missing prerequisite paths: {', '.join(missing_prereqs)}",
            }
        )
    if forbidden_in_sprites:
        errors.append(
            {
                "code": "FORBIDDEN_SPRITE_STAGING",
                "message": f"Forbidden files found in {SPRITES_DIR}/: {', '.join(forbidden_in_sprites)}",
            }
        )
    if expected_ref is not None:
        head_match = sha_matches(git_info["head_sha"], expected_ref)
        branch_match = git_info["branch"] == expected_ref
        if not (head_match or branch_match):
            errors.append(
                {
                    "code": "TARGET_REF_MISMATCH",
                    "message": (
                        f"Expected ref/SHA {expected_ref!r} does not match "
                        f"HEAD {git_info['head_sha']!r} (branch {git_info['branch']!r})"
                    ),
                }
            )

    repo_identity = root.name
    return {
        "ok": len(errors) == 0,
        "bridge_version": APL_BRIDGE_VERSION,
        "contract_version": APL_CONTRACT_VERSION,
        "read_only": True,
        "target": {
            "repo_identity": repo_identity,
            "is_git_repo": git_info["is_git_repo"],
            "branch": git_info["branch"],
            "head_sha": git_info["head_sha"],
            "expected_ref": expected_ref,
            "is_dirty": git_info["is_dirty"],
            "dirty_paths": git_info["dirty_paths"],
        },
        "prerequisite_hashes": prereq_hashes,
        "missing_prerequisites": missing_prereqs,
        "forbidden_sprite_staging": forbidden_in_sprites,
        "inventory": {
            "sprite_jsons": sprite_jsons,
            "sprite_pngs": sprite_pngs,
            "key_pngs": key_pngs,
            "ui_pngs": ui_pngs,
            "audio_wavs": audio_wavs,
        },
        "preexisting_stem_collisions": preexisting_collisions,
        "warnings": warnings,
        "errors": errors,
    }


def _parse_identity(manifest: dict[str, Any], mapping: dict[str, Any]) -> dict[str, str]:
    manifest_id = validate_actor_id(manifest.get("id"), label="manifest.id")
    actor_id = validate_actor_id(mapping.get("actor_id", manifest_id), label="mapping.actor_id")
    character_id = validate_actor_id(mapping.get("character_id", actor_id), label="mapping.character_id")
    content_id = validate_actor_id(mapping.get("content_id", actor_id), label="mapping.content_id")
    ast_art_id = validate_actor_id(mapping.get("ast_art_id", actor_id), label="mapping.ast_art_id")
    sprite_key = validate_actor_id(mapping.get("sprite_key", actor_id), label="mapping.sprite_key")
    entity_id = validate_actor_id(mapping.get("entity_id", actor_id), label="mapping.entity_id")
    filename_stem = validate_actor_id(mapping.get("filename_stem", actor_id), label="mapping.filename_stem")
    variant = validate_actor_id(mapping.get("variant", "default"), label="mapping.variant")
    return {
        "character_id": character_id,
        "actor_id": actor_id,
        "content_id": content_id,
        "ast_art_id": ast_art_id,
        "sprite_key": sprite_key,
        "entity_id": entity_id,
        "filename_stem": filename_stem,
        "variant": variant,
    }


def _validate_target_and_paths(
    *,
    game_root: Path,
    inspect_result: dict[str, Any],
    expected_sha: str | None,
    allow_dirty: bool,
    operations: list[dict[str, Any]],
    planned_page_targets: list[tuple[str, str]],
    allow_overwrite: bool,
    allow_delete: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    if inspect_result["missing_prerequisites"]:
        errors.append(
            {
                "code": "MISSING_PREREQUISITES",
                "message": f"Missing prerequisites: {', '.join(inspect_result['missing_prerequisites'])}",
            }
        )

    if inspect_result["forbidden_sprite_staging"]:
        errors.append(
            {
                "code": "FORBIDDEN_SPRITE_STAGING",
                "message": (
                    f"Forbidden files already in {SPRITES_DIR}/: "
                    + ", ".join(inspect_result["forbidden_sprite_staging"])
                ),
            }
        )

    target = inspect_result["target"]
    if expected_sha is not None and not sha_matches(target["head_sha"], expected_sha):
        errors.append(
            {
                "code": "WRONG_TARGET_SHA",
                "message": f"Expected SHA {expected_sha!r}, got {target['head_sha']!r}",
            }
        )

    if target["is_dirty"] and not allow_dirty:
        errors.append(
            {
                "code": "DIRTY_TARGET_TREE",
                "message": f"Target repo tree is dirty: {', '.join(target['dirty_paths'][:5])}",
                "dirty_paths": target["dirty_paths"],
            }
        )

    # Check duplicate paths and staging safety
    seen_exact: set[str] = set()
    seen_lower: set[str] = set()
    for op in operations:
        rel = validate_relative_posix(op["path"], "operation.path")
        if rel in seen_exact or rel.lower() in seen_lower:
            errors.append(
                {
                    "code": "DUPLICATE_PATH",
                    "message": f"Duplicate or case-colliding target path: {rel}",
                }
            )
        seen_exact.add(rel)
        seen_lower.add(rel.lower())

        # Whole-file replacement of Rects.luau / Catalog.luau is forbidden.
        if rel.lower() in PROTECTED_WHOLE_REPLACE_PATHS:
            errors.append(
                {
                    "code": "PROTECTED_REPLACE_FORBIDDEN",
                    "message": f"Wholesale replacement of {rel} is forbidden; emit patch artifact instead",
                }
            )

        # Sprites directory staging allowlist
        if rel.startswith(f"{SPRITES_DIR}/"):
            base_name = Path(rel).name
            if base_name.lower() in FORBIDDEN_SPRITE_STAGING_NAMES:
                errors.append(
                    {
                        "code": "FORBIDDEN_SPRITE_STAGING",
                        "message": f"Forbidden file staged into {SPRITES_DIR}/: {base_name}",
                    }
                )

        if op["action"] == "delete" and not allow_delete:
            errors.append(
                {
                    "code": "DELETE_DISALLOWED",
                    "message": f"Delete action disallowed by default: {rel}",
                }
            )

        if op["action"] == "replace" and not allow_overwrite:
            errors.append(
                {
                    "code": "UNAPPROVED_OVERWRITE",
                    "message": f"Overwriting existing file requires explicit approval: {rel}",
                }
            )

    # Check PNG / WAV filename-stem collisions across assets/original/
    collisions = scan_stem_collisions(game_root, planned_page_targets)
    for col in collisions:
        errors.append(
            {
                "code": col["code"],
                "message": (
                    f"Stem collision for {col['stem']!r}: "
                    f"{col.get('planned_path', col.get('planned_paths'))} vs {col.get('existing_path', 'planned')}"
                ),
                "collision": col,
            }
        )

    return errors, warnings


def plan_apl_integration(
    *,
    bundle_path: Path,
    game_root: Path,
    profile: str,
    mapping_path: Path,
    output_dir: Path,
    expected_ref: str | None = None,
    allow_overwrite: bool = False,
    allow_delete: bool = False,
    allow_aliases: bool = False,
    production_ready: bool = False,
    allow_dirty: bool = False,
) -> dict[str, Any]:
    """Build a deterministic integration plan artifact (strictly read-only on game_root)."""
    game_root = Path(game_root)
    output_dir = Path(output_dir)

    if profile not in SUPPORTED_PROFILES:
        raise AplBridgeError(
            "UNSUPPORTED_PROFILE",
            f"Unsupported profile {profile!r}; expected one of {', '.join(SUPPORTED_PROFILES)}",
        )

    # Prevent writing plan output inside target game's sprites directory.
    try:
        output_dir.resolve().relative_to((game_root / SPRITES_DIR).resolve())
        inside_sprites = True
    except ValueError:
        inside_sprites = False
    if inside_sprites:
        raise AplBridgeError(
            "FORBIDDEN_OUTPUT_DIR",
            f"Plan output directory must never be inside {SPRITES_DIR}/",
        )

    bundle_dir, manifest_path = _resolve_bundle_manifest(Path(bundle_path))
    manifest = _load_json_object(manifest_path, "bundle manifest")
    manifest_sha = sha256_file(manifest_path)
    mapping = _load_json_object(Path(mapping_path), "mapping.json")

    identity = _parse_identity(manifest, mapping)
    filename_stem = identity["filename_stem"]

    # Fail closed on blocked runtime profiles (e.g., A8.5 candidate / authoring_highres).
    if profile in RUNTIME_BLOCKED_PROFILES:
        raise AplBridgeError(
            RUNTIME_BLOCKED_PROFILES[profile],
            (
                f"Profile {profile!r} is not directly stageable into the legacy 9-state APL runtime "
                f"({RUNTIME_BLOCKED_PROFILES[profile]}). Never fake-alias non-legacy role states."
            ),
            details={"profile": profile, "actor_id": identity["actor_id"]},
        )

    # Validate explicit extra staging overrides in mapping if provided (catches stray/traversal tests!).
    extra_stage = mapping.get("stage_files", [])
    if not isinstance(extra_stage, list):
        raise AplBridgeError("MALFORMED_MAPPING", "mapping.stage_files must be a list")
    for raw_entry in extra_stage:
        if not isinstance(raw_entry, dict) or "target_path" not in raw_entry:
            raise AplBridgeError("MALFORMED_MAPPING", "Each mapping.stage_files entry needs target_path")
        t_rel = validate_relative_posix(raw_entry["target_path"], "mapping.stage_files.target_path")
        if t_rel.lower() in PROTECTED_WHOLE_REPLACE_PATHS:
            raise AplBridgeError(
                "PROTECTED_REPLACE_FORBIDDEN",
                f"Wholesale replacement of {t_rel} is forbidden (never replace Rects.luau with RectsPreview.luau)",
            )
        if t_rel.startswith(f"{SPRITES_DIR}/") and Path(t_rel).name.lower() in FORBIDDEN_SPRITE_STAGING_NAMES:
            raise AplBridgeError(
                "FORBIDDEN_SPRITE_STAGING",
                f"Forbidden file staged into {SPRITES_DIR}/: {Path(t_rel).name}",
            )
        if raw_entry.get("action") == "delete" and not allow_delete:
            raise AplBridgeError("DELETE_DISALLOWED", f"Delete disallowed by default: {t_rel}")
        # Validate containment in game_root (reject symlink escape too).
        resolve_safe_child(game_root, t_rel, allow_missing=True)

    # Approvals resolution
    raw_approvals = mapping.get("approvals", {})
    if raw_approvals is None:
        raw_approvals = {}
    if not isinstance(raw_approvals, dict):
        raise AplBridgeError("MALFORMED_MAPPING", "mapping.approvals must be an object")

    owner_approved = bool(raw_approvals.get("owner_approved", False))
    eff_allow_overwrite = bool(allow_overwrite or raw_approvals.get("allow_overwrite", False))
    eff_allow_delete = bool(allow_delete or raw_approvals.get("allow_delete", False))
    prod_requested = bool(production_ready or raw_approvals.get("production_ready_requested", False))

    # Optional expected ref / SHA from CLI or mapping
    eff_expected_ref = expected_ref or mapping.get("expected_sha") or mapping.get("target_ref")
    expected_sha = mapping.get("expected_sha") or (
        expected_ref if expected_ref and len(expected_ref) >= 7 and all(c in "0123456789abcdefABCDEF" for c in expected_ref) else None
    )

    inspect_result = inspect_game_repo(game_root, expected_ref=eff_expected_ref)
    if expected_sha is not None and not sha_matches(inspect_result["target"]["head_sha"], expected_sha):
        raise AplBridgeError(
            "WRONG_TARGET_SHA",
            f"Target HEAD {inspect_result['target']['head_sha']!r} does not match expected SHA {expected_sha!r}",
        )
    for err in inspect_result["errors"]:
        if err["code"] == "TARGET_REF_MISMATCH":
            raise AplBridgeError("WRONG_TARGET_SHA", err["message"])

    # Parse and validate pages (checks order, size <= 1024, sha256, symlink escape).
    pages = _parse_bundle_pages(bundle_dir, manifest, filename_stem)
    page_dims = {p["index"]: (p["width"], p["height"]) for p in pages}

    # Parse and validate states strictly against LEGACY_9_STATE_CONTRACT.
    raw_states = manifest.get("states")
    if not isinstance(raw_states, dict) or not raw_states:
        raise AplBridgeError("INVALID_STATES", "Manifest contains no animation states")

    unsupported_states = sorted(s for s in raw_states if s not in LEGACY_9_STATES)
    if unsupported_states:
        raise AplBridgeError(
            "UNSUPPORTED_RUNTIME_STATE",
            f"Manifest contains state(s) unsupported by {profile}: {', '.join(unsupported_states)}",
            details={"unsupported_states": unsupported_states},
        )

    missing_states = [s for s in LEGACY_9_STATES if s not in raw_states]
    if missing_states:
        raise AplBridgeError(
            "MISSING_CANONICAL_STATE",
            f"Missing canonical state(s) for {profile}: {', '.join(missing_states)}",
            details={"missing_states": missing_states},
        )

    normalized_states: dict[str, dict[str, Any]] = {}
    aliased_states: list[str] = []
    contract_mismatches: list[dict[str, Any]] = []
    for state_name in LEGACY_9_STATES:
        src_st = raw_states[state_name]
        if not isinstance(src_st, dict):
            raise AplBridgeError("INVALID_STATES", f"State {state_name!r} must be an object")
        frames = src_st.get("frames")
        if not isinstance(frames, list) or not frames:
            raise AplBridgeError("INVALID_FRAMES", f"State {state_name!r} has no frames")
        clean_frames: list[list[int]] = []
        for fi, fr in enumerate(frames):
            if not isinstance(fr, (list, tuple)) or len(fr) != 5:
                raise AplBridgeError("INVALID_FRAMES", f"State {state_name!r} frame {fi} must be [x,y,w,h,page]")
            x, y, w, h, p_idx = (int(v) for v in fr)
            if p_idx not in page_dims:
                raise AplBridgeError("INVALID_PAGE_REF", f"State {state_name!r} frame {fi} unknown page {p_idx}")
            pw, ph = page_dims[p_idx]
            if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > pw or y + h > ph:
                raise AplBridgeError(
                    "FRAME_OUT_OF_BOUNDS",
                    f"State {state_name!r} frame {fi} [{x},{y},{w},{h}] exceeds page {p_idx} ({pw}x{ph})",
                )
            clean_frames.append([x, y, w, h, p_idx])

        contract = LEGACY_9_STATE_CONTRACT[state_name]
        if len(clean_frames) != int(contract["frames"]):
            raise AplBridgeError(
                "FRAME_COUNT_MISMATCH",
                (
                    f"State {state_name!r} has {len(clean_frames)} frame(s); "
                    f"{profile} requires exactly {contract['frames']}"
                ),
            )
        fps = src_st.get("fps", contract["fps"])
        loop = bool(src_st.get("loop", contract["loop"]))
        hold = bool(src_st.get("hold", contract["hold"]))
        events = _normalize_events(src_st.get("events", contract["events"]), state_name, len(clean_frames))
        expected_events = _normalize_events(contract["events"], state_name, len(clean_frames))

        if float(fps) != float(contract["fps"]):
            contract_mismatches.append(
                {
                    "code": "CONTRACT_FPS_MISMATCH",
                    "state": state_name,
                    "expected": contract["fps"],
                    "actual": fps,
                }
            )
        if loop != bool(contract["loop"]):
            contract_mismatches.append(
                {
                    "code": "CONTRACT_LOOP_MISMATCH",
                    "state": state_name,
                    "expected": bool(contract["loop"]),
                    "actual": loop,
                }
            )
        if hold != bool(contract["hold"]):
            contract_mismatches.append(
                {
                    "code": "CONTRACT_HOLD_MISMATCH",
                    "state": state_name,
                    "expected": bool(contract["hold"]),
                    "actual": hold,
                }
            )
        if events != expected_events:
            contract_mismatches.append(
                {
                    "code": "CONTRACT_EVENT_MISMATCH",
                    "state": state_name,
                    "expected": expected_events,
                    "actual": events,
                }
            )

        is_alias = bool(src_st.get("is_alias", False))
        alias_of = src_st.get("alias_of") if is_alias else None
        if is_alias:
            aliased_states.append(state_name)

        normalized_states[state_name] = {
            "frames": clean_frames,
            "fps": fps,
            "loop": loop,
            "hold": hold,
            "events": events,
            "is_alias": is_alias,
            "alias_of": alias_of,
        }

    # Check alias, contract drift, & production_ready policy (fail closed).
    manifest_prod_flag = manifest.get("production_ready")
    has_aliases = bool(aliased_states)
    contract_compatible = (not has_aliases) and (len(contract_mismatches) == 0)
    if has_aliases and not allow_aliases and not prod_requested:
        raise AplBridgeError(
            "ALIAS_STATE_REJECTED",
            f"Aliased state(s) rejected without explicit allow_aliases: {', '.join(aliased_states)}",
            details={"aliased_states": aliased_states},
        )
    if prod_requested and (has_aliases or manifest_prod_flag is False):
        raise AplBridgeError(
            "ALIAS_IN_PRODUCTION_READY",
            "Refusing production_ready plan with aliased states or production_ready=false manifest",
            details={"aliased_states": aliased_states},
        )
    if prod_requested and contract_mismatches:
        raise AplBridgeError(
            "CONTRACT_MISMATCH_IN_PRODUCTION_READY",
            f"Refusing production_ready plan with {len(contract_mismatches)} contract drift item(s) vs {profile}",
            details={"contract_mismatches": contract_mismatches},
        )

    missing_approvals: list[str] = []
    if prod_requested and not owner_approved:
        missing_approvals.append("owner_approved")

    if missing_approvals:
        raise AplBridgeError(
            "MISSING_APPROVAL",
            f"Missing required approval(s): {', '.join(missing_approvals)}",
            details={"missing_approvals": missing_approvals},
        )

    # Extract geometry and options
    cell_raw = manifest.get("cell", [192, 192])
    cell = [int(cell_raw[0]), int(cell_raw[1])]
    pivot_raw = manifest.get("pivot", [cell[0] // 2, cell[1] - 8])
    pivot = [int(pivot_raw[0]), int(pivot_raw[1])]
    if "gutter" in manifest and manifest["gutter"] is not None:
        gutter = int(manifest["gutter"])
        gutter_inferred = False
    else:
        gutter = _infer_gutter_from_states(normalized_states)
        gutter_inferred = True
    license_info = manifest.get("license", "UNKNOWN")

    options = mapping.get("options", {}) if isinstance(mapping.get("options"), dict) else {}
    render_size_raw = options.get("render_size", cell)
    render_size = [int(render_size_raw[0]), int(render_size_raw[1])]
    anchor_raw = options.get("anchor_point", list(DEFAULT_ACTOR_ANCHOR_POINT))
    anchor_point = [float(anchor_raw[0]), float(anchor_raw[1])]
    preload = bool(options.get("preload", True))

    # Build deterministic <filename_stem>.json payload (pack.py compatible).
    actor_json_bytes = serialize_pack_actor_json(
        filename_stem=filename_stem,
        cell=cell,
        gutter=gutter,
        pivot=pivot,
        license_info=license_info,
        pages=pages,
        states=normalized_states,
    )
    actor_json_sha = sha256_bytes(actor_json_bytes)
    actor_json_rel = f"{SPRITES_DIR}/{filename_stem}.json"

    # Build exact staging operations (ONLY <filename_stem>.json + <filename_stem>[_N].png).
    staged_payloads: list[tuple[str, bytes]] = [(f"staged/{filename_stem}.json", actor_json_bytes)]
    operations: list[dict[str, Any]] = []
    planned_page_targets: list[tuple[str, str]] = []

    def make_op(target_rel: str, staged_rel: str, new_sha: str, size_bytes: int, kind: str) -> dict[str, Any]:
        target_abs = resolve_safe_child(game_root, target_rel, allow_missing=True)
        old_sha = sha256_file(target_abs) if target_abs.is_file() else None
        action = "replace" if old_sha is not None else "add"
        backup_rel = f"backups/{target_rel}" if old_sha is not None else None
        return {
            "action": action,
            "path": target_rel,
            "staging_kind": kind,
            "staged_rel": staged_rel,
            "expected_old_sha256": old_sha,
            "expected_new_sha256": new_sha,
            "backup_rel": backup_rel,
            "size_bytes": int(size_bytes),
        }

    operations.append(
        make_op(actor_json_rel, f"staged/{filename_stem}.json", actor_json_sha, len(actor_json_bytes), "actor_json")
    )
    for page in pages:
        staged_rel = f"staged/{page['staged_filename']}"
        staged_payloads.append((staged_rel, page["source_abs"].read_bytes()))
        planned_page_targets.append((page["staged_path"], page["stem"]))
        operations.append(
            make_op(page["staged_path"], staged_rel, page["sha256"], page["size_bytes"], "atlas_page_png")
        )

    operations.sort(key=lambda op: op["path"])

    # Fail-closed validation checks BEFORE writing any plan output.
    val_errors, val_warnings = _validate_target_and_paths(
        game_root=game_root,
        inspect_result=inspect_result,
        expected_sha=expected_sha,
        allow_dirty=allow_dirty,
        operations=operations,
        planned_page_targets=planned_page_targets,
        allow_overwrite=eff_allow_overwrite,
        allow_delete=eff_allow_delete,
    )
    if val_errors:
        first = val_errors[0]
        raise AplBridgeError(
            first["code"],
            first["message"],
            details={"errors": val_errors, "warnings": val_warnings},
        )

    # Check if any replace operation exists — surface explicit approval tracking.
    has_replace = any(op["action"] == "replace" for op in operations)
    approvals_required: list[str] = []
    if has_replace:
        approvals_required.append("allow_overwrite")
    if prod_requested:
        approvals_required.append("owner_approved")

    is_production_ready = bool(prod_requested and owner_approved and contract_compatible)

    # Record non-blocking diagnostics (contract drift + pre-existing target stem collisions).
    if contract_mismatches:
        for mm in contract_mismatches:
            val_warnings.append(
                {
                    "code": mm["code"],
                    "message": (
                        f"State {mm['state']!r} differs from {profile} contract: "
                        f"expected {mm['expected']!r}, got {mm['actual']!r}"
                    ),
                }
            )
    if inspect_result["preexisting_stem_collisions"]:
        val_warnings.append(
            {
                "code": "PREEXISTING_STEM_COLLISIONS",
                "message": (
                    f"Target has {len(inspect_result['preexisting_stem_collisions'])} pre-existing "
                    "duplicate PNG/WAV stem(s); direct pack.py may fail until resolved."
                ),
                "count": len(inspect_result["preexisting_stem_collisions"]),
            }
        )

    # Write staged payloads & deterministic patches into output_dir (NOT game_root!).
    output_dir.mkdir(parents=True, exist_ok=True)
    for rel, raw_bytes in staged_payloads:
        dest = output_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw_bytes)

    patches_dir = output_dir / "patches"
    patches_dir.mkdir(parents=True, exist_ok=True)

    rects_patch_text = render_rects_patch_luau(
        identity=identity,
        cell=cell,
        pivot=pivot,
        pages=pages,
        states=normalized_states,
        production_ready=is_production_ready,
        render_size=render_size,
        anchor_point=anchor_point,
    )
    rects_patch_bytes = rects_patch_text.encode("utf-8")
    rects_patch_rel = "patches/rects_patch.luau"
    (output_dir / rects_patch_rel).write_bytes(rects_patch_bytes)
    rects_patch_sha = sha256_bytes(rects_patch_bytes)

    catalog_patch_obj = build_catalog_patch(
        identity=identity,
        cell=cell,
        pivot=pivot,
        pages=pages,
        states=normalized_states,
        production_ready=is_production_ready,
        render_size=render_size,
        anchor_point=anchor_point,
        preload=preload,
    )
    catalog_patch_rel = "patches/catalog_patch.json"
    catalog_patch_sha = write_deterministic_json(output_dir / catalog_patch_rel, catalog_patch_obj)

    proposed_add = sorted(op["path"] for op in operations if op["action"] == "add")
    proposed_replace = sorted(op["path"] for op in operations if op["action"] == "replace")
    proposed_delete = sorted(op["path"] for op in operations if op["action"] == "delete")

    rollback_plan = []
    for op in operations:
        if op["action"] == "add":
            rollback_plan.append(
                {
                    "action": "delete_added",
                    "path": op["path"],
                    "expected_current_sha256": op["expected_new_sha256"],
                    "restore_sha256": None,
                    "backup_rel": None,
                }
            )
        elif op["action"] == "replace":
            rollback_plan.append(
                {
                    "action": "restore_backup",
                    "path": op["path"],
                    "expected_current_sha256": op["expected_new_sha256"],
                    "restore_sha256": op["expected_old_sha256"],
                    "backup_rel": op["backup_rel"],
                }
            )
    rollback_plan.sort(key=lambda r: r["path"])

    plan: dict[str, Any] = {
        "schema_version": PLAN_SCHEMA_VERSION,
        "bridge_version": APL_BRIDGE_VERSION,
        "contract_version": APL_CONTRACT_VERSION,
        "profile": profile,
        "target": {
            "repo_identity": inspect_result["target"]["repo_identity"],
            "is_git_repo": inspect_result["target"]["is_git_repo"],
            "branch": inspect_result["target"]["branch"],
            "head_sha": inspect_result["target"]["head_sha"],
            "expected_ref": eff_expected_ref,
            "is_dirty": inspect_result["target"]["is_dirty"],
        },
        "prerequisite_hashes": inspect_result["prerequisite_hashes"],
        "identity": identity,
        "bundle_hashes": {
            "manifest_sha256": manifest_sha,
            "pages": {p["staged_filename"]: p["sha256"] for p in pages},
        },
        "validation_evidence": {
            "technical_export_valid": True,
            "contract_compatible": contract_compatible,
            "contract_mismatches": contract_mismatches,
            "gutter": gutter,
            "gutter_inferred": gutter_inferred,
            "owner_approved": owner_approved,
            "production_ready": is_production_ready,
            "aliased_states": aliased_states,
            "states_count": len(normalized_states),
            "total_frames": sum(len(s["frames"]) for s in normalized_states.values()),
            "pages_count": len(pages),
        },
        "approvals": {
            "required": approvals_required,
            "missing": missing_approvals,
            "owner_approved": owner_approved,
            "allow_overwrite": eff_allow_overwrite,
            "allow_delete": eff_allow_delete,
            "production_ready_requested": prod_requested,
        },
        "drift_check": {
            "conflicts": [],
            "collisions": [],
            "preexisting_stem_collisions": inspect_result["preexisting_stem_collisions"],
            "forbidden_staging_present": [],
            "dirty_paths": inspect_result["target"]["dirty_paths"],
        },
        "proposed_paths": {
            "add": proposed_add,
            "replace": proposed_replace,
            "delete": proposed_delete,
        },
        "operations": operations,
        "patches": {
            "rects_patch_rel": rects_patch_rel,
            "rects_patch_sha256": rects_patch_sha,
            "catalog_patch_rel": catalog_patch_rel,
            "catalog_patch_sha256": catalog_patch_sha,
        },
        "staging_notes": [
            f"Stage ONLY {filename_stem}.json and page PNGs into {SPRITES_DIR}/.",
            f"NEVER stage catalog_mapping.json or manifest.json into {SPRITES_DIR}/ ({PACKER_SCRIPT_PATH} globs *.json).",
            f"NEVER replace {RECTS_LUAU_PATH} wholesale with RectsPreview.luau; review {rects_patch_rel}.",
            f"Render contract: resampleMode={DEFAULT_RESAMPLE_MODE}, default actor anchor={list(DEFAULT_ACTOR_ANCHOR_POINT)}.",
            "Cloud media registry is fail-closed; upload and approve asset IDs separately before enabling cloud media.",
            f"Preload recommended: {'true' if preload else 'false'}.",
            "No live repository writes permitted; apply requires --confirm-sandbox and sandbox marker.",
        ],
        "diagnostics": {
            "errors": val_errors,
            "warnings": val_warnings,
        },
        "rollback_plan": rollback_plan,
    }

    digest = _compute_plan_digest(plan)
    plan["plan_digest"] = digest
    plan["plan_id"] = digest[:16]

    plan_path = output_dir / "plan.json"
    write_deterministic_json(plan_path, plan)
    return {
        "ok": True,
        "plan_path": plan_path.name,
        "plan_id": plan["plan_id"],
        "plan_digest": digest,
        "proposed_add": proposed_add,
        "proposed_replace": proposed_replace,
        "proposed_delete": proposed_delete,
        "production_ready": is_production_ready,
    }


def load_and_check_plan_integrity(plan_path: Path) -> tuple[dict[str, Any], Path]:
    """Load plan.json and verify its deterministic digest + staged payloads."""
    p_path = Path(plan_path)
    plan = _load_json_object(p_path, "plan.json")
    plan_dir = p_path.parent

    recorded_digest = plan.get("plan_digest")
    actual_digest = _compute_plan_digest(plan)
    if not isinstance(recorded_digest, str) or recorded_digest != actual_digest:
        raise AplBridgeError(
            "PLAN_TAMPERED",
            "Plan digest verification failed; plan.json was modified after generation",
        )

    # Verify staged payload integrity
    operations = plan.get("operations", [])
    if not isinstance(operations, list) or not operations:
        raise AplBridgeError("INVALID_PLAN", "Plan contains zero operations")

    seen_lower: set[str] = set()
    for op in operations:
        rel = validate_relative_posix(op["path"], "operation.path")
        if rel.lower() in seen_lower:
            raise AplBridgeError("DUPLICATE_PATH", f"Duplicate target path in plan: {rel}")
        seen_lower.add(rel.lower())

        if rel.lower() in PROTECTED_WHOLE_REPLACE_PATHS:
            raise AplBridgeError("PROTECTED_REPLACE_FORBIDDEN", f"Protected path in plan: {rel}")
        if rel.startswith(f"{SPRITES_DIR}/") and Path(rel).name.lower() in FORBIDDEN_SPRITE_STAGING_NAMES:
            raise AplBridgeError("FORBIDDEN_SPRITE_STAGING", f"Forbidden file in sprites dir: {rel}")
        if op["action"] == "delete" and not plan.get("approvals", {}).get("allow_delete", False):
            raise AplBridgeError("DELETE_DISALLOWED", f"Unapproved delete in plan: {rel}")

        staged_rel = validate_relative_posix(op["staged_rel"], "operation.staged_rel")
        staged_file = resolve_safe_child(plan_dir, staged_rel, allow_missing=False)
        actual_sha = sha256_file(staged_file)
        if actual_sha != op["expected_new_sha256"]:
            raise AplBridgeError(
                "STAGED_HASH_MISMATCH",
                f"Staged payload hash mismatch for {staged_rel}",
            )

    return plan, plan_dir


def verify_apl_plan(plan_path: Path, game_root: Path) -> dict[str, Any]:
    """Strictly read-only verification of a plan against a target game root."""
    root = Path(game_root)
    plan, _ = load_and_check_plan_integrity(plan_path)
    inspect_result = inspect_game_repo(root)

    errors: list[dict[str, Any]] = []

    # Target SHA drift check
    plan_sha = plan["target"]["head_sha"]
    actual_sha = inspect_result["target"]["head_sha"]
    if plan_sha != actual_sha:
        errors.append(
            {
                "code": "WRONG_TARGET_SHA",
                "message": f"Plan targets SHA {plan_sha!r}, actual HEAD is {actual_sha!r}",
            }
        )

    # Prerequisite hash drift check
    for rel, expected_hash in sorted(plan.get("prerequisite_hashes", {}).items()):
        target_file = resolve_safe_child(root, rel, allow_missing=True)
        if not target_file.is_file():
            errors.append({"code": "STALE_PREIMAGE", "message": f"Prerequisite missing: {rel}"})
        elif sha256_file(target_file) != expected_hash:
            errors.append({"code": "STALE_PREIMAGE", "message": f"Prerequisite hash drifted: {rel}"})

    # Forbidden sprite staging check
    if inspect_result["forbidden_sprite_staging"]:
        errors.append(
            {
                "code": "FORBIDDEN_SPRITE_STAGING",
                "message": (
                    f"Forbidden files in {SPRITES_DIR}/: "
                    + ", ".join(inspect_result["forbidden_sprite_staging"])
                ),
            }
        )

    # Per-operation preimage vs already-applied (idempotent) state
    all_applied = True
    any_applied = False
    for op in plan["operations"]:
        rel = op["path"]
        target_file = resolve_safe_child(root, rel, allow_missing=True)
        current_sha = sha256_file(target_file) if target_file.is_file() else None
        if current_sha == op["expected_new_sha256"]:
            any_applied = True
        else:
            all_applied = False
            if current_sha != op["expected_old_sha256"]:
                errors.append(
                    {
                        "code": "STALE_PREIMAGE",
                        "message": (
                            f"Preimage mismatch at {rel}: expected {op['expected_old_sha256']}, "
                            f"found {current_sha}"
                        ),
                    }
                )

    state = "already_applied" if (all_applied and not errors) else ("ready" if not errors else "drifted")
    return {
        "ok": len(errors) == 0,
        "read_only": True,
        "plan_id": plan["plan_id"],
        "state": state,
        "already_applied": all_applied and any_applied and len(errors) == 0,
        "errors": errors,
    }
