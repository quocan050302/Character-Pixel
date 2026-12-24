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
from character_pixel.factory.roles import (
    ROLE_PRESET_SCHEMA_VERSION,
    check_key_color_safety,
    get_role_preset,
    resolve_role_choreography,
)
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
    role: str | None = None,
    states: list[str] | None = None,
    custom_states: dict[str, dict[str, Any]] | None = None,
    preserve_existing_status: bool = True,
) -> dict[str, Any]:
    """Build and save animation_plan.json from a target profile & role preset without fake aliasing."""
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    prof = load_profile(profile or proj["profile"])
    tier = proj["tier"]
    resolved_role = str(role or proj.get("role") or "combatant").strip()
    role_preset = get_role_preset(resolved_role, strict=False)
    anchor_mode = str(role_preset.get("anchor_mode", "ground"))
    exempt_height_states = set(role_preset.get("exempt_height_states", ["defeat"]))

    # Optional palette safety advisory using identity.json if present
    id_palette: list[str] | None = None
    id_path = pdir / "identity.json"
    if id_path.is_file():
        try:
            id_data, _ = parse_json_strict(id_path.read_text(encoding="utf-8"))
            if isinstance(id_data, dict) and isinstance(id_data.get("palette"), list):
                id_palette = [str(c) for c in id_data["palette"]]
        except (OSError, ValueError, json.JSONDecodeError):
            id_palette = None
    key_color_advisory = check_key_color_safety(str(proj.get("key_color", "#00FF00")), id_palette)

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
    raw_revs_root = proj.get("revisions", {}).get("raw", {})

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
        default_beat = resolve_role_choreography(
            resolved_role,
            st_name,
            DEFAULT_BEAT_DESCRIPTIONS.get(st_name, f"{st_name} action cycle"),
        )
        beat = str(custom_spec.get("beat_description", default_beat))
        vfx_layer = bool(custom_spec.get("vfx_layer", DEFAULT_VFX_FLAGS.get(st_name, False)))
        vfx_note = custom_spec.get("vfx_note") or (
            str(role_preset.get("vfx_notes") or "separate VFX layer recommended when effects extend past character body")
            if vfx_layer
            else None
        )

        prev = existing_states.get(st_name, {})
        prev_hash = prev.get("canonical_hash")
        prev_status = str(prev.get("status", "PENDING"))
        raw_rev_val = prev.get("raw_rev")
        stale_reason = prev.get("stale_reason")
        status = prev_status
        recorded_canon_hash = canonical_hash

        # R4 fix: inspect verified raw sheets in project.json (e.g. after migrate_legacy_config)
        # so matching raw revisions mark state GENERATED instead of PENDING, while still
        # flagging STALE whenever canonical_rev / canonical_hash bumps!
        revs_for_st = raw_revs_root.get(st_name, {}) if isinstance(raw_revs_root, dict) else {}
        matched_raw_rev = None
        if isinstance(revs_for_st, dict) and revs_for_st:
            candidate_rev = raw_rev_val if (raw_rev_val and raw_rev_val in revs_for_st) else max(revs_for_st.keys())
            raw_entry = revs_for_st.get(candidate_rev, {})
            raw_rel = raw_entry.get("path")
            raw_exists = False
            if isinstance(raw_rel, str) and raw_rel:
                try:
                    raw_exists = resolve_safe_path(pdir, raw_rel).is_file()
                except FactoryError:
                    raw_exists = False
            if raw_exists:
                matched_raw_rev = candidate_rev
                raw_canon_rev = raw_entry.get("canonical_rev")
                raw_canon_hash = raw_entry.get("canonical_hash")
                canon_mismatch = False
                if canonical_rev and raw_canon_rev and raw_canon_rev != canonical_rev:
                    canon_mismatch = True
                if canonical_hash and raw_canon_hash and raw_canon_hash != canonical_hash:
                    canon_mismatch = True
                if canon_mismatch:
                    status = "STALE"
                    stale_reason = (
                        f"raw {candidate_rev} belongs to canonical {raw_canon_rev}, "
                        f"active canonical is {canonical_rev}"
                    )
                    recorded_canon_hash = raw_canon_hash or prev_hash
                else:
                    if prev_status in ("TECHNICAL_PASS", "REVIEW_PENDING", "APPROVED") and (
                        not prev_hash or not canonical_hash or prev_hash == canonical_hash
                    ):
                        status = prev_status
                    else:
                        status = "GENERATED"
                    stale_reason = None
                    raw_rev_val = candidate_rev
                    recorded_canon_hash = canonical_hash

        if matched_raw_rev is None and prev and prev_hash and canonical_hash and prev_hash != canonical_hash:
            status = "STALE"
            stale_reason = f"canonical_rev changed to {canonical_rev}"
            recorded_canon_hash = prev_hash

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
            "anchor_mode": anchor_mode,
            "height_exempt": st_name in exempt_height_states,
            "vfx_layer": vfx_layer,
            "vfx_note": vfx_note,
            "requires_canonical_lock": True,
            "is_alias": False,
            "alias_of": None,
            "optional": bool(custom_spec.get("optional", False)),
            "status": status,
            "stale_reason": stale_reason,
            "canonical_rev": canonical_rev,
            "canonical_hash": recorded_canon_hash,
            "raw_rev": raw_rev_val if matched_raw_rev is None else matched_raw_rev,
            "attempts": int(prev.get("attempts", 0)),
        }

    plan: dict[str, Any] = {
        "schema_version": PLAN_SCHEMA_VERSION,
        "character_id": character_id,
        "tier": tier,
        "role": resolved_role,
        "role_preset_version": ROLE_PRESET_SCHEMA_VERSION,
        "anchor_mode": anchor_mode,
        "key_color_advisory": key_color_advisory,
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


def refresh_stale_plan_from_raw(
    projects_root: Path,
    character_id: str,
) -> dict[str, Any]:
    """Self-heal a stale migrated animation_plan.json when verified raw sheets match current canonical.

    CP-04 P2 fix:
    - If a state's raw sheet exists on disk safely inside the project and its recorded
      canonical_rev/canonical_hash match the project's active canonical revision, promote
      PENDING / WAITING_FOR_AGENT / STALE states to GENERATED (preserving TECHNICAL_PASS,
      REVIEW_PENDING, APPROVED, and BLOCKED).
    - If the project's canonical revision bumped past the raw sheet or plan state, mark
      the state STALE with a clear stale_reason (never silently skip stale art!).
    """
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    plan = load_animation_plan(projects_root, character_id)

    canonical_rev = proj.get("current_canonical_rev")
    canonical_hash = None
    if canonical_rev:
        cmeta = proj.get("revisions", {}).get("canonical", {}).get(canonical_rev)
        if isinstance(cmeta, dict):
            canonical_hash = cmeta.get("sha256")

    raw_revs_root = proj.get("revisions", {}).get("raw", {})
    healed_states: list[str] = []
    stale_states: list[str] = []
    changed = False

    for st_name, st_plan in sorted(plan.get("states", {}).items()):
        curr_status = str(st_plan.get("status", "PENDING"))
        revs_for_st = raw_revs_root.get(st_name, {}) if isinstance(raw_revs_root, dict) else {}
        if isinstance(revs_for_st, dict) and revs_for_st:
            prev_raw = st_plan.get("raw_rev")
            candidate_rev = prev_raw if (prev_raw and prev_raw in revs_for_st) else max(revs_for_st.keys())
            raw_entry = revs_for_st.get(candidate_rev, {})
            raw_rel = raw_entry.get("path")
            raw_ok = False
            if isinstance(raw_rel, str) and raw_rel:
                try:
                    raw_path = resolve_safe_path(pdir, raw_rel)
                    raw_ok = raw_path.is_file()
                except FactoryError:
                    raw_ok = False
            if raw_ok:
                raw_canon_rev = raw_entry.get("canonical_rev")
                raw_canon_hash = raw_entry.get("canonical_hash")
                canon_mismatch = False
                if canonical_rev and raw_canon_rev and raw_canon_rev != canonical_rev:
                    canon_mismatch = True
                if canonical_hash and raw_canon_hash and raw_canon_hash != canonical_hash:
                    canon_mismatch = True
                if canon_mismatch:
                    reason = (
                        f"raw {candidate_rev} belongs to canonical {raw_canon_rev}, "
                        f"active canonical is {canonical_rev}"
                    )
                    if curr_status != "STALE" or st_plan.get("stale_reason") != reason:
                        st_plan["status"] = "STALE"
                        st_plan["stale_reason"] = reason
                        st_plan["raw_rev"] = candidate_rev
                        st_plan["canonical_hash"] = raw_canon_hash or st_plan.get("canonical_hash")
                        stale_states.append(st_name)
                        changed = True
                else:
                    if curr_status in ("PENDING", "WAITING_FOR_AGENT", "STALE", "NEEDS_REPAIR"):
                        st_plan["status"] = "GENERATED"
                        st_plan["stale_reason"] = None
                        st_plan["raw_rev"] = candidate_rev
                        st_plan["canonical_rev"] = canonical_rev
                        st_plan["canonical_hash"] = canonical_hash
                        healed_states.append(st_name)
                        changed = True
                    elif (
                        st_plan.get("raw_rev") != candidate_rev
                        or st_plan.get("canonical_rev") != canonical_rev
                        or st_plan.get("canonical_hash") != canonical_hash
                    ):
                        st_plan["raw_rev"] = candidate_rev
                        st_plan["canonical_rev"] = canonical_rev
                        st_plan["canonical_hash"] = canonical_hash
                        st_plan["stale_reason"] = None
                        changed = True
                continue

        # No matching verified raw sheet: still flag STALE if canonical bumped past recorded state hash
        prev_hash = st_plan.get("canonical_hash")
        prev_canon_rev = st_plan.get("canonical_rev")
        if (
            (prev_hash and canonical_hash and prev_hash != canonical_hash)
            or (prev_canon_rev and canonical_rev and prev_canon_rev != canonical_rev)
        ):
            reason = f"canonical_rev changed to {canonical_rev}"
            if curr_status != "STALE" or st_plan.get("stale_reason") != reason:
                st_plan["status"] = "STALE"
                st_plan["stale_reason"] = reason
                stale_states.append(st_name)
                changed = True

    if healed_states and not stale_states:
        if plan.get("canonical_rev") != canonical_rev or plan.get("canonical_hash") != canonical_hash:
            plan["canonical_rev"] = canonical_rev
            plan["canonical_hash"] = canonical_hash
            changed = True

    if changed:
        save_animation_plan(projects_root, plan)

    return {
        "plan": plan,
        "healed_states": healed_states,
        "stale_states": stale_states,
        "changed": changed,
    }
