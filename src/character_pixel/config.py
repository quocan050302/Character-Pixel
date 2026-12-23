"""Configuration models, canonical 9-state contract, and portable file utilities."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from character_pixel import (
    CANONICAL_STATE_ORDER,
    STANDARD_ATLAS_MAX_SIZE,
    STANDARD_CELL,
    STANDARD_PIVOT,
)

SNAKE_CASE_RE = re.compile(r"^[a-z][a-z0-9_]*$")
HEX_COLOR_RE = re.compile(r"^#?([0-9A-Fa-f]{6})$")
RELATIVE_POSIX_RE = re.compile(r"^(?!/)(?!.*\\)(?![A-Za-z]:)(?!.*\.\./).*$")
VALID_TIERS: tuple[str, ...] = ("standard", "elite", "boss")

POC03_STATES: tuple[str, ...] = ("idle", "attack", "hit", "defeat")

CANONICAL_STATE_DEFAULTS: dict[str, dict[str, Any]] = {
    "idle": {
        "rows": 2,
        "cols": 3,
        "frames": 6,
        "fps": 8,
        "loop": True,
        "hold": False,
        "events": [],
    },
    "run": {
        "rows": 2,
        "cols": 3,
        "frames": 6,
        "fps": 10,
        "loop": True,
        "hold": False,
        "events": [],
    },
    "attack": {
        "rows": 2,
        "cols": 3,
        "frames": 6,
        "fps": 12,
        "loop": False,
        "hold": False,
        "events": [{"name": "hit", "frame": 3}],
    },
    "cast": {
        "rows": 2,
        "cols": 4,
        "frames": 8,
        "fps": 12,
        "loop": False,
        "hold": False,
        "events": [{"name": "charge", "frame": 2}],
    },
    "ultimate": {
        "rows": 2,
        "cols": 5,
        "frames": 10,
        "fps": 12,
        "loop": False,
        "hold": False,
        "events": [{"name": "hit", "frame": 3}],
    },
    "hit": {
        "rows": 1,
        "cols": 3,
        "frames": 3,
        "fps": 12,
        "loop": False,
        "hold": False,
        "events": [],
    },
    "defeat": {
        "rows": 2,
        "cols": 3,
        "frames": 6,
        "fps": 10,
        "loop": False,
        "hold": True,
        "events": [],
    },
    "victory": {
        "rows": 2,
        "cols": 3,
        "frames": 6,
        "fps": 8,
        "loop": True,
        "hold": False,
        "events": [],
    },
    "awaken": {
        "rows": 3,
        "cols": 4,
        "frames": 12,
        "fps": 8,
        "loop": False,
        "hold": False,
        "events": [{"name": "charge", "frame": 2}],
    },
}


class ConfigError(ValueError):
    """Raised when build configuration or path containment fails validation."""


def is_valid_snake_case(value: str) -> bool:
    return isinstance(value, str) and bool(SNAKE_CASE_RE.match(value))


def parse_hex_color(color: str) -> tuple[int, int, int]:
    if not isinstance(color, str):
        raise ConfigError(f"Invalid hex color: {color!r}")
    match = HEX_COLOR_RE.match(color.strip())
    if not match:
        raise ConfigError(f"Expected #RRGGBB hex color, got: {color!r}")
    hex_str = match.group(1)
    return (int(hex_str[0:2], 16), int(hex_str[2:4], 16), int(hex_str[4:6], 16))


def normalize_hex_color(color: str) -> str:
    r, g, b = parse_hex_color(color)
    return f"#{r:02X}{g:02X}{b:02X}"


def parse_grid_spec(grid: str | list[int] | tuple[int, int]) -> tuple[int, int]:
    if isinstance(grid, (list, tuple)) and len(grid) == 2:
        rows, cols = int(grid[0]), int(grid[1])
    elif isinstance(grid, str):
        parts = grid.lower().replace("×", "x").split("x")
        if len(parts) != 2:
            raise ConfigError(f"Invalid grid specification {grid!r}; expected ROWSxCOLS")
        rows, cols = int(parts[0].strip()), int(parts[1].strip())
    else:
        raise ConfigError(f"Invalid grid specification: {grid!r}")
    if rows < 1 or cols < 1:
        raise ConfigError(f"Grid dimensions must be >= 1, got {rows}x{cols}")
    return rows, cols


def to_relative_posix(path: Path, base_dir: Path) -> str:
    """Convert path to a strict relative POSIX path anchored inside base_dir."""
    resolved_base = base_dir.resolve()
    resolved_path = path.resolve()
    try:
        rel = resolved_path.relative_to(resolved_base)
    except ValueError as exc:
        raise ConfigError(
            f"Path escapes project root ({path.name} is outside {resolved_base.name})"
        ) from exc
    rel_posix = PurePosixPath(*rel.parts).as_posix()
    return validate_relative_posix_path(rel_posix)


def validate_relative_posix_path(path_str: str) -> str:
    if not isinstance(path_str, str) or not path_str:
        raise ConfigError("Path must be a non-empty relative POSIX string")
    if "\\" in path_str or path_str.startswith("/") or re.match(r"^[A-Za-z]:", path_str):
        raise ConfigError(f"Path must be relative POSIX without drive or leading slash: {path_str!r}")
    parts = PurePosixPath(path_str).parts
    if any(part == ".." for part in parts):
        raise ConfigError(f"Parent traversal ('..') is forbidden in path: {path_str!r}")
    if not RELATIVE_POSIX_RE.match(path_str):
        raise ConfigError(f"Invalid relative POSIX path: {path_str!r}")
    return path_str


def resolve_contained_path(base_dir: Path, target: str | Path) -> Path:
    """Safely resolve a relative path inside base_dir, rejecting path traversal."""
    base_resolved = base_dir.resolve()
    target_path = Path(target)
    if target_path.is_absolute():
        candidate = target_path.resolve()
    else:
        raw_str = str(target).replace("\\", "/")
        if ".." in PurePosixPath(raw_str).parts:
            raise ConfigError(f"Path traversal rejected: {target!r}")
        candidate = (base_resolved / target_path).resolve()
    try:
        candidate.relative_to(base_resolved)
    except ValueError as exc:
        raise ConfigError(f"Path escapes allowed root directory: {target!r}") from exc
    return candidate


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def atomic_write_text(path: Path, text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


def atomic_write_json(path: Path, payload: Any, *, sort_keys: bool = True) -> None:
    serialized = json.dumps(payload, indent=2, sort_keys=sort_keys, ensure_ascii=False) + "\n"
    atomic_write_text(path, serialized)


def find_repo_root(start: Path | None = None) -> Path:
    """Locate the Character-Pixel repository root without hardcoded absolute paths."""
    candidates: list[Path] = []
    if start is not None:
        candidates.append(start.resolve())
    candidates.append(Path.cwd().resolve())
    candidates.append(Path(__file__).resolve().parent)

    for origin in candidates:
        current = origin if origin.is_dir() else origin.parent
        for ancestor in (current, *current.parents):
            if (ancestor / "pyproject.toml").is_file() and (
                ancestor / "schemas" / "manifest.schema.json"
            ).is_file():
                return ancestor
    return Path.cwd().resolve()


@dataclass
class StateConfig:
    name: str
    source: str
    rows: int
    cols: int
    expected_frames: int
    fps: float
    loop: bool
    hold: bool = False
    events: list[dict[str, Any]] = field(default_factory=list)
    optional: bool = False
    key_color: str | None = None
    row_splits: list[int] | None = None
    col_splits: list[int] | None = None
    scale_override: float | None = None
    is_alias: bool = False
    alias_of: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "source": self.source,
            "grid": f"{self.rows}x{self.cols}",
            "frames": self.expected_frames,
            "fps": self.fps,
            "loop": self.loop,
            "hold": self.hold,
            "events": list(self.events),
            "optional": self.optional,
        }
        if self.key_color is not None:
            out["key_color"] = self.key_color
        if self.row_splits is not None:
            out["row_splits"] = list(self.row_splits)
        if self.col_splits is not None:
            out["col_splits"] = list(self.col_splits)
        if self.scale_override is not None:
            out["scale_override"] = self.scale_override
        if self.is_alias:
            out["is_alias"] = True
        if self.alias_of is not None:
            out["alias_of"] = self.alias_of
        return out


@dataclass
class BuildConfig:
    id: str
    tier: str
    cell: tuple[int, int] = STANDARD_CELL
    pivot: tuple[int, int] = STANDARD_PIVOT
    key_color: str = "#00FF00"
    component_mode: str = "all"
    pixel_profile: bool = True
    atlas_max_size: tuple[int, int] = STANDARD_ATLAS_MAX_SIZE
    atlas_gutter: int = 2
    atlas_margin: int = 2
    safe_margin: int = 4
    target_body_width: int | None = None
    scale_multiplier: float = 1.0
    scale_reference_state: str = "idle"
    reference_path: str | None = None
    canonical_path: str | None = None
    origin: str = "local_import"
    license: dict[str, Any] | str = field(
        default_factory=lambda: {
            "code": "MIT",
            "assets": "OWNER-RIGHTS-RESERVED",
        }
    )
    notes: str | None = None
    states: list[StateConfig] = field(default_factory=list)
    base_dir: Path = field(default_factory=Path.cwd)
    config_path: Path | None = None


def _normalize_events(raw_events: Any, state_name: str, expected_frames: int) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    if raw_events is None:
        return events
    if isinstance(raw_events, dict):
        for k, v in sorted(raw_events.items(), key=lambda kv: int(kv[0])):
            events.append({"name": str(v), "frame": int(k)})
    elif isinstance(raw_events, list):
        for item in raw_events:
            if not isinstance(item, dict) or "name" not in item or "frame" not in item:
                raise ConfigError(f"State '{state_name}' has malformed event entry: {item!r}")
            events.append({"name": str(item["name"]), "frame": int(item["frame"])})
    else:
        raise ConfigError(f"State '{state_name}' events must be list or dict, got {type(raw_events).__name__}")

    for ev in events:
        if not is_valid_snake_case(ev["name"]):
            raise ConfigError(f"State '{state_name}' event name must be ASCII snake_case: {ev['name']!r}")
        if ev["frame"] < 0 or ev["frame"] >= expected_frames:
            raise ConfigError(
                f"State '{state_name}' event '{ev['name']}' frame {ev['frame']} out of range [0, {expected_frames - 1}]"
            )
    return events


def load_build_config(
    config_path: Path,
    *,
    overrides: dict[str, Any] | None = None,
) -> BuildConfig:
    """Load and validate a build configuration JSON file with optional overrides."""
    cfg_path = config_path.resolve()
    if not cfg_path.is_file():
        raise ConfigError(f"Build config file not found: {cfg_path.name}")

    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Invalid JSON in {cfg_path.name}: {exc}") from exc

    if not isinstance(raw, dict):
        raise ConfigError("Build config root must be a JSON object")

    data = dict(raw)
    if overrides:
        for k, v in overrides.items():
            if v is not None:
                data[k] = v

    char_id = data.get("id")
    if not is_valid_snake_case(str(char_id or "")):
        raise ConfigError(f"Character 'id' must be ASCII snake_case, got: {char_id!r}")

    tier = str(data.get("tier", "standard"))
    if tier not in VALID_TIERS:
        raise ConfigError(f"Invalid tier {tier!r}; expected one of {VALID_TIERS}")

    cell_raw = data.get("cell", list(STANDARD_CELL))
    if not isinstance(cell_raw, (list, tuple)) or len(cell_raw) != 2:
        raise ConfigError(f"'cell' must be [width, height], got: {cell_raw!r}")
    cell = (int(cell_raw[0]), int(cell_raw[1]))
    if cell[0] < 1 or cell[1] < 1:
        raise ConfigError(f"'cell' dimensions must be >= 1, got: {cell}")

    pivot_raw = data.get("pivot", list(STANDARD_PIVOT))
    if not isinstance(pivot_raw, (list, tuple)) or len(pivot_raw) != 2:
        raise ConfigError(f"'pivot' must be [x, y], got: {pivot_raw!r}")
    pivot = (int(pivot_raw[0]), int(pivot_raw[1]))
    if pivot[0] < 0 or pivot[1] < 0 or pivot[0] > cell[0] or pivot[1] > cell[1]:
        raise ConfigError(f"'pivot' {pivot} out of bounds for cell {cell}")

    key_color = normalize_hex_color(str(data.get("key_color", "#00FF00")))
    component_mode = str(data.get("component_mode", "all"))
    if component_mode not in ("all", "largest"):
        raise ConfigError(f"Invalid component_mode {component_mode!r}; expected 'all' or 'largest'")

    atlas_raw = data.get("atlas_max_size", list(STANDARD_ATLAS_MAX_SIZE))
    if not isinstance(atlas_raw, (list, tuple)) or len(atlas_raw) != 2:
        raise ConfigError(f"'atlas_max_size' must be [width, height], got: {atlas_raw!r}")
    atlas_max_size = (int(atlas_raw[0]), int(atlas_raw[1]))
    if atlas_max_size[0] < cell[0] or atlas_max_size[1] < cell[1]:
        raise ConfigError(f"atlas_max_size {atlas_max_size} is smaller than cell {cell}")
    if atlas_max_size[0] > 1024 or atlas_max_size[1] > 1024:
        raise ConfigError(f"atlas_max_size {atlas_max_size} exceeds maximum 1024x1024")

    atlas_gutter = int(data.get("atlas_gutter", 2))
    atlas_margin = int(data.get("atlas_margin", 2))
    safe_margin = int(data.get("safe_margin", 4))
    if atlas_gutter < 0 or atlas_margin < 0 or safe_margin < 0:
        raise ConfigError("atlas_gutter, atlas_margin, and safe_margin must be >= 0")

    target_body_width = data.get("target_body_width")
    if target_body_width is not None:
        target_body_width = int(target_body_width)
        if target_body_width < 1:
            raise ConfigError("target_body_width must be >= 1")

    scale_multiplier = float(data.get("scale", data.get("scale_multiplier", 1.0)))
    if scale_multiplier <= 0:
        raise ConfigError(f"scale multiplier must be > 0, got {scale_multiplier}")
    if scale_multiplier != 1.0 and target_body_width is not None:
        target_body_width = max(1, int(round(target_body_width * scale_multiplier)))

    # Determine base_dir safely: support repo-relative configs (e.g. configs/gate_warden.json,
    # examples/gate_warden/build_config.json) or standalone workspace configs.
    base_dir_setting = data.get("base_dir")
    if base_dir_setting is not None:
        base_str = str(base_dir_setting).replace("\\", "/")
        base_dir = (cfg_path.parent / base_str).resolve()
    else:
        repo_root = find_repo_root(cfg_path.parent)
        try:
            cfg_path.relative_to(repo_root)
            base_dir = repo_root
        except ValueError:
            if cfg_path.parent.name == "configs":
                base_dir = cfg_path.parent.parent
            else:
                base_dir = cfg_path.parent

    ref_path = data.get("reference_path")
    if ref_path is not None:
        ref_path = validate_relative_posix_path(str(ref_path))

    canonical_path = data.get("canonical_path")
    if canonical_path is not None:
        canonical_path = validate_relative_posix_path(str(canonical_path))

    raw_states = data.get("states")
    if not isinstance(raw_states, dict) or not raw_states:
        raise ConfigError("'states' must be a non-empty mapping of state_name -> state config")

    # Preserve canonical order first, then any custom states in sorted ASCII order.
    ordered_names = [s for s in CANONICAL_STATE_ORDER if s in raw_states]
    ordered_names.extend(sorted(s for s in raw_states if s not in CANONICAL_STATE_ORDER))

    seen_states: set[str] = set()
    states: list[StateConfig] = []
    for state_name in ordered_names:
        if not is_valid_snake_case(state_name):
            raise ConfigError(f"State name must be ASCII snake_case, got: {state_name!r}")
        if state_name in seen_states:
            raise ConfigError(f"Duplicate state name: {state_name!r}")
        seen_states.add(state_name)

        entry = raw_states[state_name]
        if not isinstance(entry, dict):
            raise ConfigError(f"State '{state_name}' entry must be a JSON object")

        defaults = CANONICAL_STATE_DEFAULTS.get(state_name, {})
        source = entry.get("source")
        if not source:
            raise ConfigError(f"State '{state_name}' missing required 'source' path")
        source = validate_relative_posix_path(str(source))

        if "grid" in entry:
            rows, cols = parse_grid_spec(entry["grid"])
        else:
            rows = int(entry.get("rows", defaults.get("rows", 1)))
            cols = int(entry.get("cols", defaults.get("cols", 1)))
            if rows < 1 or cols < 1:
                raise ConfigError(f"State '{state_name}' grid rows/cols must be >= 1")

        expected_frames = int(entry.get("frames", defaults.get("frames", rows * cols)))
        if expected_frames < 1 or expected_frames > rows * cols:
            raise ConfigError(
                f"State '{state_name}' expected_frames={expected_frames} invalid for {rows}x{cols} grid"
            )

        fps = float(entry.get("fps", defaults.get("fps", 8)))
        if fps <= 0:
            raise ConfigError(f"State '{state_name}' fps must be > 0, got {fps}")

        loop = bool(entry.get("loop", defaults.get("loop", False)))
        hold = bool(entry.get("hold", defaults.get("hold", state_name == "defeat")))
        events = _normalize_events(entry.get("events", defaults.get("events", [])), state_name, expected_frames)
        optional = bool(entry.get("optional", False))

        st_key_color = entry.get("key_color")
        if st_key_color is not None:
            st_key_color = normalize_hex_color(str(st_key_color))

        row_splits = [int(v) for v in entry["row_splits"]] if entry.get("row_splits") is not None else None
        col_splits = [int(v) for v in entry["col_splits"]] if entry.get("col_splits") is not None else None
        scale_override = float(entry["scale_override"]) if entry.get("scale_override") is not None else None
        is_alias = bool(entry.get("is_alias", False))
        alias_of = entry.get("alias_of")
        if alias_of is not None and not is_valid_snake_case(str(alias_of)):
            raise ConfigError(f"State '{state_name}' alias_of must be ASCII snake_case: {alias_of!r}")

        states.append(
            StateConfig(
                name=state_name,
                source=source,
                rows=rows,
                cols=cols,
                expected_frames=expected_frames,
                fps=fps,
                loop=loop,
                hold=hold,
                events=events,
                optional=optional,
                key_color=st_key_color,
                row_splits=row_splits,
                col_splits=col_splits,
                scale_override=scale_override,
                is_alias=is_alias,
                alias_of=str(alias_of) if alias_of is not None else None,
            )
        )

    license_info = data.get(
        "license",
        {"code": "MIT", "assets": "OWNER-RIGHTS-RESERVED"},
    )
    if not isinstance(license_info, (str, dict)):
        raise ConfigError("'license' must be a string or object")

    return BuildConfig(
        id=str(char_id),
        tier=tier,
        cell=cell,
        pivot=pivot,
        key_color=key_color,
        component_mode=component_mode,
        pixel_profile=bool(data.get("pixel_profile", True)),
        atlas_max_size=atlas_max_size,
        atlas_gutter=atlas_gutter,
        atlas_margin=atlas_margin,
        safe_margin=safe_margin,
        target_body_width=target_body_width,
        scale_multiplier=scale_multiplier,
        scale_reference_state=str(data.get("scale_reference_state", "idle")),
        reference_path=ref_path,
        canonical_path=canonical_path,
        origin=str(data.get("origin", "local_import")),
        license=license_info,
        notes=str(data["notes"]) if data.get("notes") is not None else None,
        states=states,
        base_dir=base_dir,
        config_path=cfg_path,
    )
