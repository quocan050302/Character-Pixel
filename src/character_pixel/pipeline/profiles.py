"""Config-driven versioned target profile loader and contract checker."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from character_pixel.config import (
    ConfigError,
    find_repo_root,
    is_valid_snake_case,
    parse_json_strict,
    resolve_contained_path,
)

DEFAULT_PROFILES_DIR = "configs/profiles"


@dataclass(frozen=True)
class TargetProfile:
    profile_id: str
    profile_version: str
    description: str
    immutable_authoring: bool
    runtime_contract_status: str
    max_atlas_size: tuple[int, int]
    min_gutter_px: int
    allowed_cell_sizes: tuple[int, ...]
    tier_cell_sizes: dict[str, tuple[int, ...]]
    row_order: tuple[str, ...]
    allowed_events: frozenset[str]
    states: dict[str, dict[str, Any]]
    tier_role_states: dict[str, tuple[str, ...]]
    require_exact_frame_counts: bool
    require_exact_fps: bool
    require_exact_loop: bool
    require_exact_row_order: bool
    allow_silent_resample: bool
    allow_silent_pad: bool
    allow_silent_event_clamp: bool
    allow_alias_fallback: bool
    allow_fake_legacy_alias: bool
    blocked_reason: str | None
    preview_policy_notes: str | None
    total_frames: int | None
    raw: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return dict(self.raw)


def _profiles_dir(repo_root: Path | None = None) -> Path:
    root = repo_root.resolve() if repo_root is not None else find_repo_root()
    return root / DEFAULT_PROFILES_DIR


def list_profiles(repo_root: Path | None = None) -> list[str]:
    pdir = _profiles_dir(repo_root)
    if not pdir.is_dir():
        return []
    return sorted(p.stem for p in pdir.glob("*.json") if p.is_file())


def load_profile(profile_ref: str | Path, *, repo_root: Path | None = None) -> TargetProfile:
    """Load a versioned target profile by profile ID (under configs/profiles/) or JSON path."""
    ref_str = str(profile_ref)
    candidate = Path(ref_str)
    if candidate.is_file():
        path = candidate.resolve()
    else:
        pdir = _profiles_dir(repo_root)
        if not is_valid_snake_case(ref_str):
            raise ConfigError(f"Unknown or invalid target profile name: {profile_ref!r}")
        path = resolve_contained_path(pdir, f"{ref_str}.json")
        if not path.is_file():
            available = ", ".join(list_profiles(repo_root)) or "(none)"
            raise ConfigError(f"Target profile {ref_str!r} not found; available: {available}")

    try:
        raw, dup_keys = parse_json_strict(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"Failed to parse profile JSON {path.name}: {exc}") from exc
    if dup_keys:
        raise ConfigError(f"Duplicate JSON keys in profile {path.name}: {', '.join(dup_keys)}")
    if not isinstance(raw, dict):
        raise ConfigError(f"Profile {path.name} root must be a JSON object")

    for req in ("profile_id", "profile_version", "max_atlas_size", "min_gutter_px", "allowed_cell_sizes", "row_order", "states"):
        if req not in raw:
            raise ConfigError(f"Profile {path.name} missing required key: {req}")

    profile_id = str(raw["profile_id"])
    if not is_valid_snake_case(profile_id):
        raise ConfigError(f"Invalid profile_id: {profile_id!r}")

    max_atlas = raw["max_atlas_size"]
    if not (isinstance(max_atlas, list) and len(max_atlas) == 2):
        raise ConfigError(f"Profile {profile_id}: max_atlas_size must be [w, h]")
    max_atlas_size = (int(max_atlas[0]), int(max_atlas[1]))
    if max_atlas_size[0] > 1024 or max_atlas_size[1] > 1024 or max_atlas_size[0] < 1 or max_atlas_size[1] < 1:
        raise ConfigError(f"Profile {profile_id}: max_atlas_size must be within 1..1024")

    min_gutter_px = int(raw["min_gutter_px"])
    if min_gutter_px < 0:
        raise ConfigError(f"Profile {profile_id}: min_gutter_px must be >= 0")

    allowed_cells = tuple(int(c) for c in raw["allowed_cell_sizes"])
    tier_cells = {
        str(k): tuple(int(c) for c in v)
        for k, v in (raw.get("tier_cell_sizes") or {}).items()
    }
    tier_role_states = {
        str(k): tuple(str(s) for s in v)
        for k, v in (raw.get("tier_role_states") or {}).items()
    }
    row_order = tuple(str(s) for s in raw["row_order"])
    allowed_events = frozenset(str(e) for e in raw.get("allowed_events", ()))

    return TargetProfile(
        profile_id=profile_id,
        profile_version=str(raw["profile_version"]),
        description=str(raw.get("description", "")),
        immutable_authoring=bool(raw.get("immutable_authoring", False)),
        runtime_contract_status=str(raw.get("runtime_contract_status", "UNVERIFIED")),
        max_atlas_size=max_atlas_size,
        min_gutter_px=min_gutter_px,
        allowed_cell_sizes=allowed_cells,
        tier_cell_sizes=tier_cells,
        row_order=row_order,
        allowed_events=allowed_events,
        states={str(k): dict(v) for k, v in raw["states"].items()},
        tier_role_states=tier_role_states,
        require_exact_frame_counts=bool(raw.get("require_exact_frame_counts", False)),
        require_exact_fps=bool(raw.get("require_exact_fps", False)),
        require_exact_loop=bool(raw.get("require_exact_loop", False)),
        require_exact_row_order=bool(raw.get("require_exact_row_order", False)),
        allow_silent_resample=bool(raw.get("allow_silent_resample", False)),
        allow_silent_pad=bool(raw.get("allow_silent_pad", False)),
        allow_silent_event_clamp=bool(raw.get("allow_silent_event_clamp", False)),
        allow_alias_fallback=bool(raw.get("allow_alias_fallback", False)),
        allow_fake_legacy_alias=bool(raw.get("allow_fake_legacy_alias", False)),
        blocked_reason=str(raw["blocked_reason"]) if raw.get("blocked_reason") else None,
        preview_policy_notes=str(raw["preview_policy_notes"]) if raw.get("preview_policy_notes") else None,
        total_frames=int(raw["total_frames"]) if raw.get("total_frames") is not None else None,
        raw=dict(raw),
    )


def check_manifest_against_profile(
    manifest: dict[str, Any],
    profile: TargetProfile,
    *,
    preview_policy: str | None = None,
    allow_aliases: bool = False,
) -> dict[str, Any]:
    """Check a manifest strictly against a versioned target profile without silent mutation.

    Returns a structured compatibility report where ``contract_compatible`` is strictly
    fail-closed (False when blocked runtime contract, missing states, aliases, cell mismatch,
    frame/fps/loop drift, or unsupported events are detected).
    """
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []

    def err(code: str, msg: str, path: str = "") -> None:
        errors.append({"code": code, "path": path, "message": msg})

    def warn(code: str, msg: str, path: str = "") -> None:
        warnings.append({"code": code, "path": path, "message": msg})

    tier = str(manifest.get("tier", "standard"))
    cell = manifest.get("cell", [0, 0])
    cw, ch = int(cell[0]), int(cell[1])
    if cw != ch or cw not in profile.allowed_cell_sizes:
        err(
            "PROFILE_CELL_UNSUPPORTED",
            f"Cell {cw}x{ch} not allowed by profile '{profile.profile_id}' (allowed square sizes: {list(profile.allowed_cell_sizes)})",
            "cell",
        )
    elif tier in profile.tier_cell_sizes and cw not in profile.tier_cell_sizes[tier]:
        err(
            "PROFILE_TIER_CELL_MISMATCH",
            f"Tier '{tier}' cell {cw}x{ch} not in profile '{profile.profile_id}' allowed tier sizes {list(profile.tier_cell_sizes[tier])}",
            "cell",
        )

    # Enforce atlas size <= profile max
    pages_raw = manifest.get("pages", [])
    page_items = pages_raw if isinstance(pages_raw, list) else list(pages_raw.values())
    for i, p in enumerate(page_items):
        if isinstance(p, dict):
            pw, ph = int(p.get("width", 0)), int(p.get("height", 0))
            if pw > profile.max_atlas_size[0] or ph > profile.max_atlas_size[1]:
                err(
                    "PROFILE_PAGE_TOO_LARGE",
                    f"Page size {pw}x{ph} exceeds profile max {profile.max_atlas_size}",
                    f"pages[{i}]",
                )

    states = manifest.get("states", {})
    if not isinstance(states, dict) or not states:
        err("PROFILE_NO_STATES", "Manifest has no animation states", "states")
        states = {}

    required_states = profile.tier_role_states.get(tier, profile.row_order)
    missing_states = [s for s in required_states if s not in states]
    extra_states = [s for s in states.keys() if s not in profile.states]
    aliased_states = [s for s, st in states.items() if isinstance(st, dict) and st.get("is_alias")]

    if missing_states:
        if allow_aliases and not profile.immutable_authoring and profile.runtime_contract_status != "BLOCKED_RUNTIME_CONTRACT":
            warn(
                "PREVIEW_ALIAS_POLICY_USED",
                f"Missing state(s) for '{profile.profile_id}' ({', '.join(missing_states)}) require explicit preview aliasing; unsupported for production_ready.",
                "states",
            )
        else:
            err(
                "PROFILE_MISSING_STATES",
                f"Missing required state(s) for profile '{profile.profile_id}': {', '.join(missing_states)}",
                "states",
            )

    if extra_states:
        err(
            "PROFILE_UNSUPPORTED_STATES",
            f"State(s) not defined in profile '{profile.profile_id}': {', '.join(sorted(extra_states))}",
            "states",
        )

    if aliased_states:
        err(
            "PROFILE_ALIAS_FORBIDDEN_FOR_PROD",
            f"Aliased state(s) cannot satisfy production contract for '{profile.profile_id}': {', '.join(sorted(aliased_states))}",
            "states",
        )

    if profile.require_exact_row_order and not missing_states and not extra_states:
        actual_order = [s for s in states.keys() if s in profile.row_order]
        expected_order = list(profile.row_order)
        if actual_order != expected_order:
            warn(
                "PROFILE_ROW_ORDER_REORDERED",
                f"Manifest state key order differs from profile row order {expected_order}; exporter must emit canonical row order.",
                "states",
            )

    total_frames = 0
    for st_name, st_entry in states.items():
        if not isinstance(st_entry, dict):
            continue
        frames = st_entry.get("frames", [])
        fcount = len(frames) if isinstance(frames, list) else 0
        total_frames += fcount
        spec = profile.states.get(st_name)
        if spec is None:
            continue

        if profile.require_exact_frame_counts and "frames" in spec:
            exp_f = int(spec["frames"])
            if fcount != exp_f:
                err(
                    "PROFILE_FRAME_COUNT_MISMATCH",
                    f"State '{st_name}' has {fcount} frame(s), profile '{profile.profile_id}' requires {exp_f}",
                    f"states.{st_name}.frames",
                )

        if profile.require_exact_fps and "fps" in spec:
            exp_fps = float(spec["fps"])
            act_fps = float(st_entry.get("fps", 0))
            if abs(act_fps - exp_fps) > 1e-6:
                err(
                    "PROFILE_FPS_MISMATCH",
                    f"State '{st_name}' fps={act_fps}, profile '{profile.profile_id}' requires {exp_fps}",
                    f"states.{st_name}.fps",
                )

        if profile.require_exact_loop and "loop" in spec:
            exp_loop = bool(spec["loop"])
            act_loop = bool(st_entry.get("loop", False))
            if act_loop != exp_loop:
                err(
                    "PROFILE_LOOP_MISMATCH",
                    f"State '{st_name}' loop={act_loop}, profile '{profile.profile_id}' requires {exp_loop}",
                    f"states.{st_name}.loop",
                )

        # Strict event validation (no silent clamp!)
        events = st_entry.get("events", [])
        if isinstance(events, list):
            for e_idx, ev in enumerate(events):
                if not isinstance(ev, dict):
                    continue
                ev_name = ev.get("name")
                ev_frame = ev.get("frame")
                if profile.allowed_events and ev_name not in profile.allowed_events:
                    err(
                        "PROFILE_UNKNOWN_EVENT",
                        f"State '{st_name}' event {ev_name!r} not allowed by profile '{profile.profile_id}'",
                        f"states.{st_name}.events[{e_idx}]",
                    )
                if isinstance(ev_frame, int) and (ev_frame < 0 or ev_frame >= fcount):
                    err(
                        "PROFILE_EVENT_OUT_OF_RANGE",
                        f"State '{st_name}' event {ev_name!r} frame {ev_frame} out of range [0, {fcount - 1}] (silent clamp forbidden)",
                        f"states.{st_name}.events[{e_idx}]",
                    )

    if profile.total_frames is not None and profile.require_exact_frame_counts and total_frames != profile.total_frames:
        err(
            "PROFILE_TOTAL_FRAMES_MISMATCH",
            f"Total frames {total_frames} != profile '{profile.profile_id}' required {profile.total_frames}",
            "states",
        )

    runtime_blocked = profile.runtime_contract_status == "BLOCKED_RUNTIME_CONTRACT"
    if runtime_blocked:
        err(
            "BLOCKED_RUNTIME_CONTRACT",
            profile.blocked_reason or f"Profile '{profile.profile_id}' is blocked by runtime contract.",
            "profile",
        )

    unsupported_for_production = bool(
        runtime_blocked
        or bool(aliased_states)
        or (bool(missing_states) and allow_aliases)
        or preview_policy is not None
    )
    contract_compatible = len(errors) == 0 and not unsupported_for_production

    return {
        "profile_id": profile.profile_id,
        "profile_version": profile.profile_version,
        "runtime_contract_status": profile.runtime_contract_status,
        "immutable_authoring": profile.immutable_authoring,
        "contract_compatible": contract_compatible,
        "unsupported_for_production": unsupported_for_production,
        "preview_policy": preview_policy,
        "missing_states": missing_states,
        "extra_states": extra_states,
        "aliased_states": aliased_states,
        "total_frames": total_frames,
        "expected_total_frames": profile.total_frames,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
    }
