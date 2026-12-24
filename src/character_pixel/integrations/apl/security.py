"""Security, path containment, determinism, and read-only git checks for the APL bridge."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path, PurePosixPath
from typing import Any

from character_pixel.integrations.apl.contract import SANDBOX_MARKER_FILENAME

ASCII_SNAKE_RE = re.compile(r"^[a-z][a-z0-9_]*$")
HEX_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")
_ABS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_FORBIDDEN_KEY_NAMES = frozenset(
    {
        "timestamp",
        "created_at",
        "updated_at",
        "generated_at",
        "hostname",
        "machine",
        "user",
        "username",
    }
)


class AplBridgeError(ValueError):
    """Fail-closed error raised by the APL integration bridge."""

    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message
        self.details = details or {}


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_actor_id(value: Any, label: str = "actor_id") -> str:
    if not isinstance(value, str) or not ASCII_SNAKE_RE.match(value):
        raise AplBridgeError(
            "INVALID_ID",
            f"{label} must be ASCII snake_case matching ^[a-z][a-z0-9_]*$, got {value!r}",
        )
    return value


def validate_relative_posix(path_str: Any, label: str = "path") -> str:
    """Validate strict relative POSIX path with no traversal, drive, or backslashes."""
    if not isinstance(path_str, str) or not path_str:
        raise AplBridgeError("INVALID_PATH", f"{label} must be a non-empty string")
    if "\\" in path_str or path_str.startswith("/") or _ABS_DRIVE_RE.match(path_str):
        raise AplBridgeError("UNSAFE_PATH", f"{label} must be relative POSIX without drive/root: {path_str!r}")
    if "\x00" in path_str:
        raise AplBridgeError("UNSAFE_PATH", f"{label} contains null byte")
    parts = path_str.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise AplBridgeError("PATH_TRAVERSAL", f"{label} contains forbidden segment: {path_str!r}")
    normalized = PurePosixPath(*parts).as_posix()
    if normalized != path_str:
        raise AplBridgeError("INVALID_PATH", f"{label} must be normalized POSIX path: {path_str!r}")
    return normalized


def _is_symlink_or_reparse(path: Path) -> bool:
    if path.is_symlink():
        return True
    # Windows directory junction / reparse point check (best-effort, cross-platform safe).
    if hasattr(os, "stat") and hasattr(os.path, "islink"):
        try:
            st = os.lstat(path)
            if hasattr(st, "st_file_attributes") and (st.st_file_attributes & 0x400):
                return True
        except OSError:
            pass
    return False


def resolve_safe_child(root: Path, rel_posix: str, *, allow_missing: bool = True) -> Path:
    """Resolve a relative POSIX path inside root, rejecting traversal and symlink escapes."""
    clean = validate_relative_posix(rel_posix)
    root_resolved = root.resolve(strict=False)
    current = root_resolved

    for part in clean.split("/"):
        current = current / part
        if current.exists() or current.is_symlink():
            if _is_symlink_or_reparse(current):
                raise AplBridgeError(
                    "SYMLINK_ESCAPE",
                    f"Symlink/reparse point forbidden in managed path: {clean}",
                    details={"path": clean},
                )

    candidate = (root_resolved / clean).resolve(strict=False)
    try:
        candidate.relative_to(root_resolved)
    except ValueError as exc:
        raise AplBridgeError(
            "PATH_TRAVERSAL",
            f"Resolved path escapes target root: {clean}",
            details={"path": clean},
        ) from exc

    if not allow_missing and not candidate.exists():
        raise AplBridgeError("MISSING_FILE", f"Required file does not exist: {clean}", details={"path": clean})
    return candidate


def assert_deterministic_payload(obj: Any, location: str = "$") -> None:
    """Ensure JSON payload contains zero timestamps, hostnames, absolute paths, or URIs."""
    file_uri = "file:" + "//"
    if isinstance(obj, dict):
        for key, value in obj.items():
            if str(key).lower() in _FORBIDDEN_KEY_NAMES:
                raise AplBridgeError(
                    "NONDETERMINISTIC_FIELD",
                    f"Forbidden nondeterministic key {key!r} at {location}",
                )
            assert_deterministic_payload(value, f"{location}.{key}")
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            assert_deterministic_payload(item, f"{location}[{idx}]")
    elif isinstance(obj, str):
        if (
            obj.startswith("/Users/")
            or obj.startswith("/home/")
            or obj.startswith("/tmp/")
            or obj.startswith("/var/")
            or obj.startswith("/private/")
            or obj.startswith(file_uri)
            or re.match(r"^[A-Za-z]:[\\/]", obj)
            or re.match(r"^\\\\[^\\]+\\", obj)
        ):
            raise AplBridgeError(
                "ABSOLUTE_PATH_LEAK",
                f"Forbidden absolute path or URI in artifact at {location}",
                details={"location": location},
            )


def canonical_json_bytes(payload: dict[str, Any]) -> bytes:
    """Serialize deterministic UTF-8 JSON with sorted keys and LF newline."""
    assert_deterministic_payload(payload)
    text = json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=True) + "\n"
    return text.encode("utf-8")


def write_deterministic_json(path: Path, payload: dict[str, Any]) -> str:
    """Write deterministic JSON atomically and return its SHA-256 digest."""
    raw = canonical_json_bytes(payload)
    atomic_write_bytes(path, raw)
    return sha256_bytes(raw)


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write bytes atomically via sibling temp file + fsync + os.replace."""
    import tempfile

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


def _run_git_readonly(repo_root: Path, args: list[str]) -> tuple[int, str, str]:
    """Execute a strictly read-only git command (no locks, no writes)."""
    env = dict(os.environ)
    env["GIT_OPTIONAL_LOCKS"] = "0"
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), *args],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
            env=env,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, "", str(exc)


def inspect_git_state(repo_root: Path) -> dict[str, Any]:
    """Inspect git metadata in strictly read-only mode (works for non-git fixtures too)."""
    if not (repo_root / ".git").exists():
        return {
            "is_git_repo": False,
            "head_sha": "NON_GIT_FIXTURE",
            "branch": "non_git",
            "is_dirty": False,
            "dirty_paths": [],
        }

    rc_sha, head_sha, _ = _run_git_readonly(repo_root, ["rev-parse", "HEAD"])
    rc_br, branch, _ = _run_git_readonly(repo_root, ["rev-parse", "--abbrev-ref", "HEAD"])
    rc_st, status_out, _ = _run_git_readonly(repo_root, ["status", "--porcelain=v1", "-uall"])

    dirty_paths: list[str] = []
    if rc_st == 0 and status_out:
        for line in status_out.splitlines():
            if len(line) >= 4:
                raw_path = line[3:].strip().replace("\\", "/")
                # Ignore sandbox marker file when checking target cleanliness.
                if raw_path == SANDBOX_MARKER_FILENAME:
                    continue
                if " -> " in raw_path:
                    raw_path = raw_path.split(" -> ", 1)[1]
                dirty_paths.append(raw_path)

    return {
        "is_git_repo": True,
        "head_sha": head_sha if rc_sha == 0 and head_sha else "UNKNOWN",
        "branch": branch if rc_br == 0 and branch else "DETACHED",
        "is_dirty": bool(dirty_paths),
        "dirty_paths": sorted(dirty_paths),
    }


def sha_matches(actual_sha: str, expected_ref: str) -> bool:
    """Return True if actual_sha matches expected_ref (exact or >=7-char hex prefix)."""
    exp = expected_ref.strip().lower()
    act = actual_sha.strip().lower()
    if not HEX_SHA_RE.match(exp):
        return act == exp
    return act == exp or act.startswith(exp)


def verify_sandbox_marker(sandbox_root: Path, *, confirm_sandbox: bool) -> dict[str, Any]:
    """Fail-closed check refusing live/unmarked trees for any mutation."""
    if not confirm_sandbox:
        raise AplBridgeError(
            "SANDBOX_CONFIRM_REQUIRED",
            "apply refuses to mutate without explicit --confirm-sandbox",
        )
    if not sandbox_root.is_dir():
        raise AplBridgeError("MISSING_SANDBOX", "Sandbox root directory does not exist")

    # Never allow mutating the Character-Pixel repository itself.
    if (sandbox_root / "src" / "character_pixel" / "integrations" / "apl").is_dir():
        raise AplBridgeError(
            "REFUSE_SELF_REPO",
            "Refusing to apply APL bridge plan onto Character-Pixel repository itself",
        )

    marker_path = sandbox_root / SANDBOX_MARKER_FILENAME
    if not marker_path.is_file() or _is_symlink_or_reparse(marker_path):
        raise AplBridgeError(
            "UNMARKED_TREE",
            f"Refusing to mutate unmarked/live tree: missing {SANDBOX_MARKER_FILENAME}",
        )
    try:
        marker = json.loads(marker_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AplBridgeError("INVALID_SANDBOX_MARKER", f"Malformed {SANDBOX_MARKER_FILENAME}: {exc}") from exc

    if not isinstance(marker, dict) or marker.get("sandbox") is not True:
        raise AplBridgeError(
            "UNMARKED_TREE",
            f"{SANDBOX_MARKER_FILENAME} must contain {{\"sandbox\": true}}",
        )
    if marker.get("live") is True or marker.get("allow_mutation") is False:
        raise AplBridgeError(
            "LIVE_TREE_REFUSED",
            f"{SANDBOX_MARKER_FILENAME} marks tree as live/immutable; refusing mutation",
        )
    return marker
