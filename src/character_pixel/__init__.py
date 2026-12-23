"""Character-Pixel: deterministic offline-first 2D pixel-art sprite pipeline."""

from __future__ import annotations

__version__ = "0.1.0"
SCHEMA_VERSION = "1.0.0"

STANDARD_CELL: tuple[int, int] = (192, 192)
STANDARD_PIVOT: tuple[int, int] = (96, 184)
STANDARD_ATLAS_MAX_SIZE: tuple[int, int] = (1024, 1024)

CANONICAL_STATE_ORDER: tuple[str, ...] = (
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

__all__ = [
    "__version__",
    "SCHEMA_VERSION",
    "STANDARD_CELL",
    "STANDARD_PIVOT",
    "STANDARD_ATLAS_MAX_SIZE",
    "CANONICAL_STATE_ORDER",
]
