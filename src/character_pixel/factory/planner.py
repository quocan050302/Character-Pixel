"""R4: Data-driven animation planner supporting legacy 9-state, authoring high-res, and custom roles."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from character_pixel.config import (
    CANONICAL_STATE_DEFAULTS,
    atomic_write_json,
    is_valid_snake_case,
    parse_json_strict,
)
from character_pixel.factory.project import load_project, project_dir_for
from character_pixel.factory.security import FactoryError, resolve_safe_path
from character_pixel.pipeline.profiles import load_profile

PLAN_SCHEMA_VERSION = "1.0.0"

DEFAULT_GRIDS_BY_FRAME_COUNT: dict[int, tuple[int, int]] = {
    3: (1, 3),
    4: (2, 2),
    6: (2, 3),
    8: (2, 4),
    9: (3, 3),
    10: (2, 5),
    12: (3, 4),
}

DEFAULT_BEAT_DESCRIPTIONS: dict[str, str] = {
    "idle": "subtle breathing, cloak/crest sway, and grounded weight shift",
    "run": "coherent looping stride cycle maintaining weapon and shield grip",
    "move": "purposeful looping movement cycle aligned to foot baseline",
    "telegraph": "clear readable anticipation pose warning of incoming attack",
    "attack": "windup -> impact peak -> clean follow-through recovery",
    "attack1": "primary attack windup -> crisp impact frame -> recovery",
    "attack2": "secondary combo attack with distinct silhouette -> recovery",
    "cast": "channel energy anticipation -> release peak -> grounded settle",
    "skill": "signature role skill windup -> peak release -> recovery",
    "shield": "braced defensive guard stance holding shield clearly",
    "ultimate": "dramatic telegraph -> major impact peak -> recovery; preserve body scale",
    "hit": "braced recoil stagger -> knockback peak -> quick recovery",
    "phase": "dramatic phase transition stance -> aura surge -> new ready idle",
    "enrage": "aggressive power surge -> heightened stance -> battle-ready loop",
    "defeat": "stagger -> knee drop -> collapse flat on ground, final frame hold",
    "victory": "triumphant weapon/shield raise and subtle gleam loop",
    "awaken": "power-up stance -> sustained aura surge -> settled battle-ready pose",
}

DEFAULT_VFX_FLAGS: dict[str, bool] = {
    "cast": True,
    "ultimate": True,
    "awaken": True,
    "skill": True,
    "phase": True,
    "enrage": True,
    "shield": True,
}


def compute_grid_for_frames(frame_count: int) -> tuple[int, int]:
    """Return canonical (rows, cols) grid layout for a frame count."""
    count = int(frame_count)
    if count < 1:
        raise FactoryError("INVALID_FRAME_COUNT", f"frame_count must be >= 1, got {count}")
    if count in DEFAULT_GRIDS_BY_FRAME_COUNT:
        return DEFAULT_GRIDS_BY_FRAME_COUNT[count]
    cols = max(1, int(math.ceil(math.sqrt(count))))
    rows = max(1, int(math.ceil(count / cols)))
    return (rows, cols)


def create_animation_plan(
    projects_root: Path,
    character_id: str,
    *,
    profile: str | None = None,
    states: list[str] | None = None,
    custom_states: dict[str, dict[str, Any]] | None = None,
    preserve_existing_status: bool = True,
) -> dict[str, Any]:
    """Build and save animation_plan.json from a target profile without fake aliasing."""
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    prof = load_profile(profile or proj["profile"])
    tier = proj["tier"]

    existing_states: dict[str, dict[str, Any]] = {}
    plan_path = resolve_safe_path(pdir, "animation_plan.json")
    if preserve_existing_status and plan_path.is_file():
        try:
            old_plan, _ = parse_json_strict(plan_path.read_text(encoding="utf-8"))
            existing_states = dict(old_plan.get("states", {}))
        except (ValueError, json.JSONDecodeError):
            existing_states = {}

    canonical_rev = proj.get("current_canonical_rev")
    canonical_hash = None
    if canonical_rev:
        canon_meta = proj.get("revisions", {}).get("canonical", {}).get(canonical_rev)
        if canon_meta:
            canonical_hash = canon_meta.get("sha256")

    if states is not None:
        ordered_names = list(states)
    elif custom_states:
        base_names = list(proj.get("state_selection") or prof.tier_role_states.get(tier, prof.row_order))
        ordered_names = base_names + [k for k in sorted(custom_states.keys()) if k not in base_names]
    else:
        ordered_names = list(proj.get("state_selection") or prof.tier_role_states.get(tier, prof.row_order))

    seen_low: set[str] = set()
    plan_states: dict[str, dict[str, Any]] = {}
    total_frames = 0

    for order_idx, st_name in enumerate(ordered_names):
        if not is_valid_snake_case(st_name):
            raise FactoryError("INVALID_STATE_NAME", f"State name must be ASCII snake_case: {st_name!r}")
        if st_name.lower() in seen_low:
            raise FactoryError("CASE_COLLISION", f"State case collision: {st_name!r}")
        seen_low.add(st_name.lower())

        prof_spec = prof.states.get(st_name, {})
        legacy_def = CANONICAL_STATE_DEFAULTS.get(st_name, {})
        custom_spec = (custom_states or {}).get(st_name, {})

        frames = int(custom_spec.get("frames", prof_spec.get("frames", legacy_def.get("frames", 6))))
        if frames < 1:
            raise FactoryError("INVALID_FRAME_COUNT", f"State '{st_name}' frames must be >= 1")

        if "grid" in custom_spec:
            g_parts = str(custom_spec["grid"]).lower().split("x")
            rows, cols = int(g_parts[0]), int(g_parts[1])
        elif "rows" in legacy_def and "cols" in legacy_def and frames == legacy_def.get("frames"):
            rows, cols = int(legacy_def["rows"]), int(legacy_def["cols"])
        else:
            rows, cols = compute_grid_for_frames(frames)

        if rows * cols < frames:
            raise FactoryError(
                "INVALID_GRID",
                f"State '{st_name}' grid {rows}x{cols} cannot fit {frames} frame(s)",
            )

        fps = float(custom_spec.get("fps", prof_spec.get("fps", legacy_def.get("fps", 10))))
        loop = bool(custom_spec.get("loop", prof_spec.get("loop", legacy_def.get("loop", st_name in ("idle", "run", "move", "victory", "shield")))))
        hold = bool(custom_spec.get("hold", prof_spec.get("hold", legacy_def.get("hold", st_name == "defeat"))))
        events = list(custom_spec.get("events", prof_spec.get("events", legacy_def.get("events", []))))
        beat = str(custom_spec.get("beat_description", DEFAULT_BEAT_DESCRIPTIONS.get(st_name, f"{st_name} action cycle")))
        vfx_layer = bool(custom_spec.get("vfx_layer", DEFAULT_VFX_FLAGS.get(st_name, False)))
        vfx_note = custom_spec.get("vfx_note") or (
            "separate VFX layer recommended when effects extend past character body" if vfx_layer else None
        )

        prev = existing_states.get(st_name, {})
        prev_hash = prev.get("canonical_hash")
        if prev and prev_hash and canonical_hash and prev_hash != canonical_hash:
            status = "STALE"
            stale_reason = f"canonical_rev changed to {canonical_rev}"
        else:
            status = str(prev.get("status", "PENDING"))
            stale_reason = prev.get("stale_reason")

        total_frames += frames
        plan_states[st_name] = {
            "name": st_name,
            "order": order_idx,
            "grid": f"{rows}x{cols}",
            "rows": rows,
            "cols": cols,
            "frames": frames,
            "fps": fps,
            "loop": loop,
            "hold": hold,
            "events": events,
            "beat_description": beat,
            "vfx_layer": vfx_layer,
            "vfx_note": vfx_note,
            "requires_canonical_lock": True,
            "is_alias": False,
            "alias_of": None,
            "optional": bool(custom_spec.get("optional", False)),
            "status": status,
            "stale_reason": stale_reason,
            "canonical_rev": canonical_rev,
            "canonical_hash": prev.get("canonical_hash") if status == "STALE" else canonical_hash,
            "raw_rev": prev.get("raw_rev"),
            "attempts": int(prev.get("attempts", 0)),
        }

    plan: dict[str, Any] = {
        "schema_version": PLAN_SCHEMA_VERSION,
        "character_id": character_id,
        "tier": tier,
        "profile": prof.profile_id,
        "profile_version": prof.profile_version,
        "runtime_contract_status": prof.runtime_contract_status,
        "blocked_reason": prof.blocked_reason,
        "allow_fake_legacy_alias": False,
        "canonical_rev": canonical_rev,
        "canonical_hash": canonical_hash,
        "total_frames": total_frames,
        "state_order": ordered_names,
        "states": plan_states,
    }
    atomic_write_json(plan_path, plan, sort_keys=True)
    return plan


def load_animation_plan(projects_root: Path, character_id: str) -> dict[str, Any]:
    pdir = project_dir_for(projects_root, character_id)
    plan_path = resolve_safe_path(pdir, "animation_plan.json")
    if not plan_path.is_file():
        raise FactoryError("PLAN_NOT_FOUND", f"animation_plan.json not found for '{character_id}'")
    try:
        data, dup_keys = parse_json_strict(plan_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, ValueError) as exc:
        raise FactoryError("INVALID_PLAN_JSON", f"Malformed animation_plan.json: {exc}") from exc
    if dup_keys:
        raise FactoryError("INVALID_PLAN_JSON", f"Duplicate keys in animation_plan.json: {', '.join(dup_keys)}")
    return data


def save_animation_plan(projects_root: Path, plan: dict[str, Any]) -> Path:
    pdir = project_dir_for(projects_root, str(plan["character_id"]))
    plan_path = resolve_safe_path(pdir, "animation_plan.json")
    atomic_write_json(plan_path, plan, sort_keys=True)
    return plan_path


def get_state_grid(plan: dict[str, Any], state_name: str) -> tuple[int, int]:
    st = plan.get("states", {}).get(state_name)
    if not st:
        raise FactoryError("STATE_NOT_IN_PLAN", f"State '{state_name}' not found in animation plan")
    return (int(st["rows"]), int(st["cols"]))
