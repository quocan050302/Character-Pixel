"""Canonical APL bridge contract constants and staging rules.

Values align with docs/PROJECT_CONTRACT.md and can be updated cleanly once
an external contract snapshot is frozen without changing adapter logic.
"""

from __future__ import annotations

from typing import Any

APL_BRIDGE_VERSION = "1.0.0"
APL_CONTRACT_VERSION = "apl_legacy_9state_v1"
PLAN_SCHEMA_VERSION = "1.0.0"
RECEIPT_SCHEMA_VERSION = "1.0.0"
SANDBOX_MARKER_FILENAME = ".character_pixel_sandbox.json"

SUPPORTED_PROFILES: tuple[str, ...] = (
    "apl_legacy_9state",
    "apl_a85_candidate",
    "authoring_highres",
)

# Relative POSIX paths in a target APL-contract repository.
SPRITES_DIR = "assets/original/sprites"
KEY_SHEETS_DIR = "assets/original/key"
UI_DIR = "assets/original/ui"
AUDIO_DIR = "assets/original/audio"
RECTS_LUAU_PATH = "src/client/Rects.luau"
CATALOG_LUAU_PATH = "src/shared/Catalog.luau"
PACKER_SCRIPT_PATH = "tools/ui/pack.py"

DEFAULT_ACTOR_ANCHOR_POINT: tuple[float, float] = (0.0, 0.0)
DEFAULT_SHADOW_ANCHOR_POINT: tuple[float, float] = (0.5, 0.5)
DEFAULT_BOSS_SCALE_MULTIPLIER: float = 1.42
DEFAULT_RESAMPLE_MODE: str = "Pixelated"

PREREQUISITE_PATHS: tuple[str, ...] = (
    SPRITES_DIR,
    RECTS_LUAU_PATH,
    PACKER_SCRIPT_PATH,
)

# Files that pack.py globs or that must NEVER be placed into assets/original/sprites/.
FORBIDDEN_SPRITE_STAGING_NAMES: frozenset[str] = frozenset(
    {
        "manifest.json",
        "catalog_mapping.json",
        "build_report.json",
        "plan.json",
        "receipt.json",
        "mapping.json",
        "rects.luau",
        "rectspreview.luau",
        "sha256sums.txt",
    }
)

# Target files that must NEVER be overwritten wholesale by a generated preview module.
PROTECTED_WHOLE_REPLACE_PATHS: frozenset[str] = frozenset(
    {
        RECTS_LUAU_PATH.lower(),
        CATALOG_LUAU_PATH.lower(),
    }
)

# Directories scanned for case-insensitive filename-stem collisions (PNG / WAV keys).
COLLISION_SCAN_EXTENSIONS: frozenset[str] = frozenset({".png", ".wav"})
COLLISION_SCAN_ROOTS: tuple[str, ...] = (
    "assets/original",
)

# Canonical 9-state runtime contract (legacy 9-state).
LEGACY_9_STATES: tuple[str, ...] = (
    "idle",
    "run",
    "attack",
    "cast",
    "ultimate",
    "hit",
    "defeat",
    "victory",
    "awaken",
)

LEGACY_9_STATE_CONTRACT: dict[str, dict[str, Any]] = {
    "idle": {"frames": 6, "fps": 8, "loop": True, "hold": False, "events": []},
    "run": {"frames": 6, "fps": 10, "loop": True, "hold": False, "events": []},
    "attack": {"frames": 6, "fps": 12, "loop": False, "hold": False, "events": [{"name": "hit", "frame": 3}]},
    "cast": {"frames": 8, "fps": 12, "loop": False, "hold": False, "events": [{"name": "charge", "frame": 2}]},
    "ultimate": {"frames": 10, "fps": 12, "loop": False, "hold": False, "events": [{"name": "hit", "frame": 3}]},
    "hit": {"frames": 3, "fps": 12, "loop": False, "hold": False, "events": []},
    "defeat": {"frames": 6, "fps": 10, "loop": False, "hold": True, "events": []},
    "victory": {"frames": 6, "fps": 8, "loop": True, "hold": False, "events": []},
    "awaken": {"frames": 12, "fps": 8, "loop": False, "hold": False, "events": [{"name": "charge", "frame": 2}]},
}

# Max single atlas page size for Roblox/APL sprite contracts.
MAX_ATLAS_PAGE_SIZE = 1024

# Candidate profiles blocked from direct legacy 9-state runtime staging.
RUNTIME_BLOCKED_PROFILES: dict[str, str] = {
    "apl_a85_candidate": "BLOCKED_RUNTIME_CONTRACT",
    "authoring_highres": "AUTHORING_ONLY_NOT_RUNTIME_TARGET",
}
