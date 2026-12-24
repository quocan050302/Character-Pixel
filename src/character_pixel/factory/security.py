"""Security, path containment, symlink, Windows-reserved-name, and image validation helpers."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path, PurePosixPath
from typing import Any

from PIL import Image

from character_pixel.config import ConfigError, is_valid_snake_case

WINDOWS_RESERVED_NAMES: frozenset[str] = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        "COM1",
        "COM2",
        "COM3",
        "COM4",
        "COM5",
        "COM6",
        "COM7",
        "COM8",
        "COM9",
        "LPT1",
        "LPT2",
        "LPT3",
        "LPT4",
        "LPT5",
        "LPT6",
        "LPT7",
        "LPT8",
        "LPT9",
    }
)

REV_ID_RE = re.compile(r"^rev_[0-9]{3,}$")
ALLOWED_IMAGE_FORMATS: frozenset[str] = frozenset({"PNG", "JPEG", "WEBP"})
DEFAULT_MAX_IMAGE_BYTES = 50 * 1024 * 1024  # 50 MiB


class FactoryError(ConfigError):
    """Structured error raised by factory modules."""

    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message
        self.details = dict(details or {})

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": False,
            "code": self.code,
            "message": self.message,
            "details": self.details,
        }


def _is_windows_reserved(segment: str) -> bool:
    stem = segment.split(".", 1)[0].strip().upper()
    return stem in WINDOWS_RESERVED_NAMES


def validate_character_id(character_id: str) -> str:
    """Validate an ASCII snake_case character ID safe on both macOS and Windows."""
    if not isinstance(character_id, str) or not character_id:
        raise FactoryError("INVALID_CHARACTER_ID", f"Character ID must be non-empty ASCII snake_case: {character_id!r}")
    if len(character_id) > 64:
        raise FactoryError("INVALID_CHARACTER_ID", f"Character ID exceeds 64 chars: {character_id!r}")
    if not is_valid_snake_case(character_id):
        raise FactoryError("INVALID_CHARACTER_ID", f"Character ID must be ASCII snake_case: {character_id!r}")
    if _is_windows_reserved(character_id):
        raise FactoryError("RESERVED_NAME", f"Character ID uses reserved Windows device name: {character_id!r}")
    return character_id


def validate_revision_id(rev: str) -> str:
    """Validate a canonical/build/raw revision identifier (e.g. rev_001)."""
    if not isinstance(rev, str) or not REV_ID_RE.match(rev):
        raise FactoryError("INVALID_REVISION_ID", f"Revision ID must match 'rev_NNN', got: {rev!r}")
    return rev


def next_revision_id(existing_revs: list[str] | set[str]) -> str:
    """Return the next sequential revision identifier (rev_001, rev_002, ...)."""
    highest = 0
    for rev in existing_revs:
        if isinstance(rev, str) and REV_ID_RE.match(rev):
            highest = max(highest, int(rev.split("_", 1)[1]))
    return f"rev_{highest + 1:03d}"


def validate_safe_relpath(path_str: str) -> str:
    """Strictly validate a relative POSIX path with no traversal, drives, or reserved segments."""
    if not isinstance(path_str, str) or not path_str:
        raise FactoryError("INVALID_PATH", "Path must be a non-empty relative POSIX string")
    if "\x00" in path_str:
        raise FactoryError("INVALID_PATH", "NUL byte forbidden in path")
    if "\\" in path_str:
        raise FactoryError("INVALID_PATH", f"Backslashes forbidden in manifest/project path: {path_str!r}")
    if path_str.startswith("/") or re.match(r"^[A-Za-z]:", path_str):
        raise FactoryError("PATH_ESCAPE", f"Absolute path forbidden: {path_str!r}")
    pure = PurePosixPath(path_str)
    for part in pure.parts:
        if part in ("..", ""):
            raise FactoryError("PATH_ESCAPE", f"Parent traversal forbidden in path: {path_str!r}")
        if ":" in part:
            raise FactoryError("INVALID_PATH", f"Colon (Windows invalid char / ADS) forbidden in path: {path_str!r}")
        if part.endswith(".") or part.endswith(" "):
            raise FactoryError("INVALID_PATH", f"Trailing dot/space forbidden on Windows: {path_str!r}")
        if _is_windows_reserved(part):
            raise FactoryError("RESERVED_NAME", f"Windows reserved path segment forbidden: {part!r}")
    return pure.as_posix()


def _check_no_symlinks_between(base_dir: Path, candidate: Path) -> None:
    """Reject symlinks/junctions anywhere from base_dir down to candidate."""
    if base_dir.is_symlink():
        raise FactoryError("SYMLINK_REJECTED", f"Symlink root rejected: {base_dir.name}")
    try:
        rel = candidate.relative_to(base_dir)
    except ValueError:
        return
    current = base_dir
    for part in rel.parts:
        current = current / part
        if current.is_symlink():
            raise FactoryError("SYMLINK_REJECTED", f"Symlink path segment rejected: {part!r}")
        if os.name == "nt" and hasattr(current, "is_junction"):
            try:
                if current.is_junction():
                    raise FactoryError("SYMLINK_REJECTED", f"Junction path segment rejected: {part!r}")
            except OSError:
                pass


def resolve_safe_path(
    base_dir: Path,
    target: str | Path,
    *,
    reject_symlinks: bool = True,
) -> Path:
    """Resolve a relative path safely inside base_dir, rejecting traversal and symlinks."""
    base_resolved = base_dir.resolve()
    if isinstance(target, Path):
        if target.is_absolute():
            raise FactoryError("PATH_ESCAPE", f"Absolute path rejected: {target.name}")
        raw_str = target.as_posix()
    else:
        raw_str = str(target)
    rel_posix = validate_safe_relpath(raw_str)

    unres_candidate = base_resolved / Path(*PurePosixPath(rel_posix).parts)
    if reject_symlinks:
        _check_no_symlinks_between(base_resolved, unres_candidate)

    resolved = unres_candidate.resolve()
    try:
        resolved.relative_to(base_resolved)
    except ValueError as exc:
        raise FactoryError("PATH_ESCAPE", f"Path escapes root directory: {rel_posix!r}") from exc
    return resolved


def check_case_collision(parent_dir: Path, desired_name: str) -> None:
    """Raise if parent_dir already contains an entry matching desired_name case-insensitively."""
    if not parent_dir.is_dir():
        return
    target_low = desired_name.lower()
    for entry in parent_dir.iterdir():
        if entry.name.lower() == target_low and entry.name != desired_name:
            raise FactoryError(
                "CASE_COLLISION",
                f"Case collision between existing {entry.name!r} and requested {desired_name!r}",
            )


def detect_image_format_magic(header: bytes) -> str | None:
    """Detect PNG/JPEG/WEBP strictly from magic bytes (never trusting extension)."""
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG"
    if header.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    if len(header) >= 12 and header[0:4] == b"RIFF" and header[8:12] == b"WEBP":
        return "WEBP"
    return None


def validate_image_file(
    path: Path,
    *,
    allowed_formats: frozenset[str] = ALLOWED_IMAGE_FORMATS,
    max_bytes: int = DEFAULT_MAX_IMAGE_BYTES,
) -> dict[str, Any]:
    """Validate an image file via magic bytes and PIL header decode."""
    if not path.is_file():
        raise FactoryError("FILE_NOT_FOUND", f"Image file not found: {path.name}")
    if path.is_symlink():
        raise FactoryError("SYMLINK_REJECTED", f"Symlink image rejected: {path.name}")

    size = path.stat().st_size
    if size == 0:
        raise FactoryError("INVALID_IMAGE", f"Image file is empty: {path.name}")
    if size > max_bytes:
        raise FactoryError(
            "IMAGE_TOO_LARGE",
            f"Image {path.name} ({size} bytes) exceeds limit ({max_bytes} bytes)",
        )

    with path.open("rb") as fh:
        header = fh.read(16)
    magic_fmt = detect_image_format_magic(header)
    if magic_fmt is None or magic_fmt not in allowed_formats:
        raise FactoryError(
            "UNSUPPORTED_IMAGE_FORMAT",
            f"Image {path.name} failed magic-byte check (detected={magic_fmt}, allowed={sorted(allowed_formats)})",
        )

    try:
        with Image.open(path) as im:
            im.load()
            width, height = im.size
            mode = im.mode
            pil_fmt = (im.format or "").upper()
    except Exception as exc:
        raise FactoryError("INVALID_IMAGE", f"Failed to decode image {path.name}: {exc}") from exc

    if pil_fmt and pil_fmt != magic_fmt:
        raise FactoryError(
            "UNSUPPORTED_IMAGE_FORMAT",
            f"Image {path.name} format mismatch (magic={magic_fmt}, decoded={pil_fmt})",
        )
    if width < 1 or height < 1:
        raise FactoryError("INVALID_IMAGE", f"Image {path.name} has invalid dimensions {width}x{height}")

    return {
        "format": magic_fmt,
        "width": int(width),
        "height": int(height),
        "mode": mode,
        "size_bytes": int(size),
    }


def validate_crop_box(
    crop_box: tuple[int, int, int, int] | list[int],
    width: int,
    height: int,
) -> tuple[int, int, int, int]:
    """Validate a pixel crop box [x0, y0, x1, y1] within image bounds."""
    if not isinstance(crop_box, (tuple, list)) or len(crop_box) != 4:
        raise FactoryError("INVALID_CROP_BOX", f"Crop box must be [x0, y0, x1, y1], got {crop_box!r}")
    x0, y0, x1, y1 = (int(v) for v in crop_box)
    if x0 < 0 or y0 < 0 or x1 > width or y1 > height:
        raise FactoryError(
            "INVALID_CROP_BOX",
            f"Crop box {(x0, y0, x1, y1)} out of bounds for image {width}x{height}",
        )
    if x1 <= x0 or y1 <= y0:
        raise FactoryError("INVALID_CROP_BOX", f"Crop box must have positive area: {(x0, y0, x1, y1)}")
    return (x0, y0, x1, y1)


def loads_strict_json(
    raw_text: str,
    *,
    source_name: str = "json",
    error_code: str = "RUNTIME_CONTRACT_MISSING",
) -> Any:
    """Parse JSON strictly, failing closed on duplicate object keys and NaN/Infinity constants."""

    def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k, v in pairs:
            if k in out:
                raise FactoryError(
                    error_code,
                    f"Duplicate JSON key '{k}' rejected in {source_name}",
                )
            out[k] = v
        return out

    def _reject_non_finite_constant(token: str) -> Any:
        raise FactoryError(
            error_code,
            f"Non-standard JSON numeric constant '{token}' rejected in {source_name}",
        )

    try:
        return json.loads(
            raw_text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_non_finite_constant,
        )
    except FactoryError:
        raise
    except (json.JSONDecodeError, ValueError) as exc:
        raise FactoryError(
            error_code,
            f"Invalid JSON in {source_name}: {exc}",
        ) from exc
