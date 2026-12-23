"""Character workspace scaffolding, reference registration, and raw sheet import."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from PIL import Image

from character_pixel import CANONICAL_STATE_ORDER, STANDARD_ATLAS_MAX_SIZE, STANDARD_CELL, STANDARD_PIVOT
from character_pixel.config import (
    CANONICAL_STATE_DEFAULTS,
    VALID_TIERS,
    ConfigError,
    atomic_write_json,
    is_valid_snake_case,
    normalize_hex_color,
    parse_grid_spec,
    resolve_contained_path,
    sha256_file,
    to_relative_posix,
)


def init_character_workspace(
    character_id: str,
    workspace_dir: Path,
    *,
    tier: str = "standard",
    cell: tuple[int, int] = STANDARD_CELL,
    pivot: tuple[int, int] = STANDARD_PIVOT,
    key_color: str = "#00FF00",
    force: bool = False,
) -> dict[str, Any]:
    """Scaffold a new character build config and directory layout with 9-state defaults."""
    if not is_valid_snake_case(character_id):
        raise ConfigError(f"Character ID must be ASCII snake_case: {character_id!r}")
    if tier not in VALID_TIERS:
        raise ConfigError(f"Tier must be one of {VALID_TIERS}, got: {tier!r}")
    key_hex = normalize_hex_color(key_color)

    root = workspace_dir.resolve()
    root.mkdir(parents=True, exist_ok=True)
    for sub in ("assets/references", "assets/canonical", "assets/raw", "configs"):
        (root / sub).mkdir(parents=True, exist_ok=True)

    config_path = root / "configs" / f"{character_id}.json"
    if config_path.exists() and not force:
        raise ConfigError(f"Config already exists: {config_path.name} (pass --force to overwrite)")

    states_cfg: dict[str, Any] = {}
    for state_name in CANONICAL_STATE_ORDER:
        defaults = CANONICAL_STATE_DEFAULTS[state_name]
        states_cfg[state_name] = {
            "source": f"assets/raw/{character_id}_{state_name}.png",
            "grid": f"{defaults['rows']}x{defaults['cols']}",
            "frames": defaults["frames"],
            "fps": defaults["fps"],
            "loop": defaults["loop"],
            "hold": defaults["hold"],
            "events": list(defaults["events"]),
            "optional": state_name != "idle",
        }

    config_payload: dict[str, Any] = {
        "id": character_id,
        "tier": tier,
        "cell": [int(cell[0]), int(cell[1])],
        "pivot": [int(pivot[0]), int(pivot[1])],
        "key_color": key_hex,
        "component_mode": "all",
        "pixel_profile": True,
        "atlas_max_size": [STANDARD_ATLAS_MAX_SIZE[0], STANDARD_ATLAS_MAX_SIZE[1]],
        "atlas_gutter": 2,
        "atlas_margin": 2,
        "safe_margin": 4,
        "scale_reference_state": "idle",
        "origin": "local_import",
        "license": {
            "code": "MIT",
            "assets": "OWNER-RIGHTS-RESERVED",
        },
        "states": states_cfg,
    }
    atomic_write_json(config_path, config_payload)

    return {
        "id": character_id,
        "tier": tier,
        "config_path": to_relative_posix(config_path, root),
        "states": list(CANONICAL_STATE_ORDER),
    }


def _resolve_config_base(config_path: Path) -> tuple[Path, dict[str, Any]]:
    cfg = config_path.resolve()
    if not cfg.is_file():
        raise ConfigError(f"Config not found: {cfg.name}")
    data = json.loads(cfg.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "id" not in data:
        raise ConfigError(f"Invalid character config: {cfg.name}")
    if cfg.parent.name == "configs":
        base_dir = cfg.parent.parent
    else:
        base_dir = cfg.parent
    return base_dir.resolve(), data


def import_reference_image(
    config_path: Path,
    source_image: Path,
    *,
    canonical: bool = False,
) -> dict[str, Any]:
    """Import and hash-register a character reference or canonical PNG into the workspace."""
    base_dir, data = _resolve_config_base(config_path)
    char_id = str(data["id"])
    if not is_valid_snake_case(char_id):
        raise ConfigError(f"Invalid character id in config: {char_id!r}")

    src = source_image.resolve()
    if not src.is_file():
        raise ConfigError(f"Source image not found: {src.name}")

    with Image.open(src) as im:
        width, height = im.size
        mode = im.mode

    subdir = "assets/canonical" if canonical else "assets/references"
    dest = resolve_contained_path(base_dir, f"{subdir}/{char_id}.png")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if src != dest:
        shutil.copy2(src, dest)

    digest = sha256_file(dest)
    rel_dest = to_relative_posix(dest, base_dir)
    field_key = "canonical_path" if canonical else "reference_path"
    data[field_key] = rel_dest
    atomic_write_json(config_path.resolve(), data)

    registry_path = base_dir / "manifests" / "references.json"
    registry: dict[str, Any] = {}
    if registry_path.is_file():
        try:
            loaded = json.loads(registry_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                registry = loaded
        except json.JSONDecodeError:
            registry = {}
    entries = registry.setdefault("references", {})
    entries[f"{char_id}:{'canonical' if canonical else 'reference'}"] = {
        "id": char_id,
        "kind": "canonical" if canonical else "reference",
        "path": rel_dest,
        "sha256": digest,
        "dimensions": [width, height],
        "mode": mode,
    }
    atomic_write_json(registry_path, registry)

    return {
        "id": char_id,
        "kind": "canonical" if canonical else "reference",
        "path": rel_dest,
        "sha256": digest,
        "dimensions": [width, height],
        "mode": mode,
    }


def import_raw_sheet(
    config_path: Path,
    state_name: str,
    source_image: Path,
    *,
    grid: str | None = None,
    expected_frames: int | None = None,
    fps: float | None = None,
    loop: bool | None = None,
    hold: bool | None = None,
) -> dict[str, Any]:
    """Import a raw sprite sheet PNG for a state, validating basic image & grid constraints."""
    if not is_valid_snake_case(state_name):
        raise ConfigError(f"State name must be ASCII snake_case: {state_name!r}")

    base_dir, data = _resolve_config_base(config_path)
    char_id = str(data["id"])
    src = source_image.resolve()
    if not src.is_file():
        raise ConfigError(f"Source sprite sheet not found: {src.name}")

    with Image.open(src) as im:
        width, height = im.size
        mode = im.mode
        if width < 8 or height < 8:
            raise ConfigError(f"Sprite sheet dimensions too small: {width}x{height}")

    defaults = CANONICAL_STATE_DEFAULTS.get(state_name, {"rows": 2, "cols": 3, "frames": 6, "fps": 8, "loop": False, "hold": False, "events": []})
    states = data.setdefault("states", {})
    existing = states.get(state_name, {})

    if grid is not None:
        rows, cols = parse_grid_spec(grid)
    elif "grid" in existing:
        rows, cols = parse_grid_spec(existing["grid"])
    else:
        rows, cols = int(defaults["rows"]), int(defaults["cols"])

    frames_count = expected_frames if expected_frames is not None else int(existing.get("frames", defaults.get("frames", rows * cols)))
    if frames_count < 1 or frames_count > rows * cols:
        raise ConfigError(f"frames={frames_count} incompatible with {rows}x{cols} grid")

    if width < cols * 8 or height < rows * 8:
        raise ConfigError(f"Image {width}x{height} too small for {rows}x{cols} grid")

    dest = resolve_contained_path(base_dir, f"assets/raw/{char_id}_{state_name}.png")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if src != dest:
        shutil.copy2(src, dest)

    digest = sha256_file(dest)
    rel_dest = to_relative_posix(dest, base_dir)

    updated = dict(existing)
    updated["source"] = rel_dest
    updated["grid"] = f"{rows}x{cols}"
    updated["frames"] = frames_count
    updated["fps"] = float(fps) if fps is not None else float(existing.get("fps", defaults.get("fps", 8)))
    updated["loop"] = bool(loop) if loop is not None else bool(existing.get("loop", defaults.get("loop", False)))
    updated["hold"] = bool(hold) if hold is not None else bool(existing.get("hold", defaults.get("hold", state_name == "defeat")))
    updated.setdefault("events", list(defaults.get("events", [])))
    updated["optional"] = False
    states[state_name] = updated
    atomic_write_json(config_path.resolve(), data)

    return {
        "id": char_id,
        "state": state_name,
        "path": rel_dest,
        "sha256": digest,
        "dimensions": [width, height],
        "mode": mode,
        "grid": f"{rows}x{cols}",
        "frames": frames_count,
    }
