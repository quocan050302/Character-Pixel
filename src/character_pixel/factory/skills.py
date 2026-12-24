"""R3+R4: Data-driven Skill Design Engine (versioned skill_set.json + skills/<id>/<rev>/)."""

from __future__ import annotations

from fractions import Fraction
import json
import math
from pathlib import Path
from typing import Any

from character_pixel.config import atomic_write_json, is_valid_snake_case, parse_json_strict
from character_pixel.factory.playback_contract import (
    SUPPORTED_COORDINATE_SPACES,
    format_fraction,
    to_exact_fraction,
)
from character_pixel.factory.project import load_project, project_dir_for
from character_pixel.factory.security import (
    FactoryError,
    next_revision_id,
    resolve_safe_path,
    validate_character_id,
    validate_revision_id,
    validate_safe_relpath,
)
from character_pixel.factory.vfx_components import (
    BEHIND_LAYER_NAMES,
    DEFAULT_MAX_ATLAS_PAGE,
    TELEGRAPH_SHAPES,
    load_component_registry,
    normalize_sheet_to_rgba_atlas,
    parse_grid_spec,
    validate_telegraph_geometry,
)
from character_pixel.config import normalize_hex_color

SKILL_SET_SCHEMA_VERSION = "1.0.0"

SKILL_CATEGORIES: tuple[str, ...] = (
    "melee",
    "ranged",
    "magic",
    "buff",
    "support",
    "area_burst",
    "summon",
    "dash",
    "transformation",
)

SKILL_TIERS: tuple[str, ...] = (
    "standard",
    "elite",
    "mini_boss",
    "boss",
    "raid_boss",
)

DEFAULT_TIER_SKILL_COUNTS: dict[str, int] = {
    "standard": 2,
    "elite": 3,
    "mini_boss": 4,
    "boss": 5,
    "raid_boss": 6,
}

SPEED_MULTIPLIERS: tuple[float, ...] = (0.25, 1.0, 2.0)

_ROLE_CATEGORY_TEMPLATES: dict[str, list[tuple[str, str, str]]] = {
    "tank_shield": [
        ("shield_bash", "melee", "attack"),
        ("aegis_ward", "buff", "cast"),
        ("bastion_slam", "area_burst", "ultimate"),
        ("vanguard_charge", "dash", "run"),
        ("fortress_oath", "support", "cast"),
        ("titan_bulwark", "transformation", "awaken"),
    ],
    "melee": [
        ("crescent_slash", "melee", "attack"),
        ("shadow_step", "dash", "run"),
        ("blade_tempest", "area_burst", "ultimate"),
        ("edge_focus", "buff", "cast"),
        ("spirit_feint", "ranged", "attack"),
        ("eclipse_form", "transformation", "awaken"),
    ],
    "ranged_archer": [
        ("piercing_shot", "ranged", "attack"),
        ("volley_rain", "area_burst", "ultimate"),
        ("backflip_evade", "dash", "run"),
        ("hawk_focus", "buff", "cast"),
        ("snare_bolt", "magic", "cast"),
        ("starfall_quiver", "transformation", "awaken"),
    ],
    "mage": [
        ("arcane_bolt", "magic", "cast"),
        ("rune_burst", "area_burst", "ultimate"),
        ("mana_ward", "buff", "cast"),
        ("blink_shift", "dash", "run"),
        ("familiar_call", "summon", "cast"),
        ("archon_ascension", "transformation", "awaken"),
    ],
    "floating_support": [
        ("mending_pulse", "support", "cast"),
        ("sanctuary_halo", "buff", "cast"),
        ("radiant_nova", "area_burst", "ultimate"),
        ("spirit_glide", "dash", "run"),
        ("wisp_beacon", "summon", "cast"),
        ("seraph_grace", "transformation", "awaken"),
    ],
    "boss": [
        ("sovereign_cleave", "melee", "attack"),
        ("void_lance", "ranged", "cast"),
        ("cataclysm_ring", "area_burst", "ultimate"),
        ("royal_aegis", "buff", "cast"),
        ("phantom_retinue", "summon", "cast"),
        ("crowned_apotheosis", "transformation", "awaken"),
    ],
}


def _skill_set_path(pdir: Path) -> Path:
    return resolve_safe_path(pdir, "skill_set.json")


def _active_canonical(proj: dict[str, Any]) -> tuple[str | None, str | None]:
    canon_rev = proj.get("current_canonical_rev")
    canon_hash = None
    if canon_rev:
        meta = proj.get("revisions", {}).get("canonical", {}).get(canon_rev)
        if isinstance(meta, dict):
            canon_hash = meta.get("sha256")
    return canon_rev, canon_hash


def _is_finite_nonneg(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    f = float(value)
    return math.isfinite(f) and f >= 0.0


def _list_skill_revs(pdir: Path, skill_id: str) -> list[str]:
    sdir = resolve_safe_path(pdir, f"skills/{skill_id}")
    if not sdir.is_dir():
        return []
    return sorted(p.name for p in sdir.iterdir() if p.is_dir() and p.name.startswith("rev_"))


def load_skill_set(projects_root: Path, character_id: str) -> dict[str, Any]:
    """Load skill_set.json (returns an empty valid skill set if not yet created)."""
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    spath = _skill_set_path(pdir)
    if not spath.is_file():
        canon_rev, canon_hash = _active_canonical(proj)
        return {
            "schema_version": SKILL_SET_SCHEMA_VERSION,
            "character_id": proj["character_id"],
            "tier": proj.get("tier", "standard"),
            "role": proj.get("role", "combatant"),
            "element": None,
            "weapon": None,
            "canonical_rev": canon_rev,
            "canonical_rev_hash": canon_hash,
            "skill_order": [],
            "skills": {},
        }
    try:
        data, dup_keys = parse_json_strict(spath.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, ValueError) as exc:
        raise FactoryError("INVALID_SKILL_SET", f"Malformed skill_set.json: {exc}") from exc
    if dup_keys:
        raise FactoryError("INVALID_SKILL_SET", f"Duplicate keys in skill_set.json: {dup_keys}")
    if not isinstance(data, dict) or not isinstance(data.get("skills"), dict):
        raise FactoryError("INVALID_SKILL_SET", "skill_set.json must contain a 'skills' object")
    return data


def save_skill_set(projects_root: Path, character_id: str, data: dict[str, Any]) -> Path:
    """Persist skill_set.json atomically."""
    cid = validate_character_id(character_id)
    pdir = project_dir_for(projects_root, cid)
    payload = dict(data)
    payload["schema_version"] = SKILL_SET_SCHEMA_VERSION
    payload["character_id"] = cid
    spath = _skill_set_path(pdir)
    atomic_write_json(spath, payload, sort_keys=True)
    return spath


def check_event_marker_crossings(
    event_markers: list[dict[str, Any]],
    *,
    fps: float,
    frame_count: int,
    duration_ms: float | None = None,
    speeds: tuple[float, ...] = SPEED_MULTIPLIERS,
) -> dict[str, Any]:
    """Validate 0-based event markers, distinct multi-hit markers, and 0.25x/1x/2x crossing integrity."""
    if not math.isfinite(float(fps)) or float(fps) <= 0.0:
        return {"ok": False, "errors": [{"code": "INVALID_FPS", "message": "fps must be finite and > 0"}], "speeds": {}}
    fc = int(frame_count)
    if fc < 1:
        return {"ok": False, "errors": [{"code": "INVALID_FRAME_COUNT", "message": "frame_count must be >= 1"}], "speeds": {}}

    clip_ms = float(duration_ms) if duration_ms is not None else (fc * 1000.0 / float(fps))
    errors: list[dict[str, Any]] = []
    seen_name_frame: set[tuple[str, int]] = set()
    seen_hit_index: set[tuple[str, int]] = set()

    normalized_markers: list[dict[str, Any]] = []
    for idx, ev in enumerate(event_markers):
        if not isinstance(ev, dict):
            errors.append({"code": "INVALID_EVENT_MARKER", "message": f"event_markers[{idx}] must be an object"})
            continue
        name = str(ev.get("name", "")).strip()
        if not name:
            errors.append({"code": "INVALID_EVENT_MARKER", "message": f"event_markers[{idx}].name cannot be empty"})
            continue
        frame = ev.get("frame")
        if isinstance(frame, bool) or not isinstance(frame, int) or frame < 0 or frame >= fc:
            errors.append(
                {
                    "code": "EVENT_FRAME_OUT_OF_RANGE",
                    "message": f"marker '{name}' frame {frame!r} outside 0..{fc - 1}",
                }
            )
            continue
        t_ms = ev.get("time_ms")
        if not _is_finite_nonneg(t_ms) or float(t_ms) > clip_ms + 1e-6:
            errors.append(
                {
                    "code": "EVENT_TIME_OUT_OF_RANGE",
                    "message": f"marker '{name}' time_ms {t_ms!r} outside 0..{clip_ms:.2f}",
                }
            )
            continue
        if (name, frame) in seen_name_frame:
            errors.append(
                {
                    "code": "DUPLICATE_EVENT_MARKER",
                    "message": f"duplicate marker ('{name}', frame={frame}); multi-hit markers must be distinct",
                }
            )
            continue
        seen_name_frame.add((name, frame))
        hit_idx = ev.get("hit_index")
        if hit_idx is not None:
            if isinstance(hit_idx, bool) or not isinstance(hit_idx, int) or hit_idx < 0:
                errors.append({"code": "INVALID_HIT_INDEX", "message": f"marker '{name}' hit_index must be int >= 0"})
                continue
            if (name, hit_idx) in seen_hit_index:
                errors.append(
                    {
                        "code": "DUPLICATE_HIT_INDEX",
                        "message": f"duplicate hit_index {hit_idx} for marker '{name}'",
                    }
                )
                continue
            seen_hit_index.add((name, hit_idx))
        normalized_markers.append({"name": name, "frame": frame, "time_ms": float(t_ms), "hit_index": hit_idx})

    # Simulate playback stepping at exact rational 60Hz tick * speed multiplier (0.25x, 1x, 2x)
    speed_results: dict[str, dict[str, Any]] = {}
    tick_q = Fraction(1000, 60)
    clip_q = to_exact_fraction(clip_ms, field_name="duration_ms", allow_zero=True, allow_negative=False)
    fps_q = to_exact_fraction(fps, field_name="fps", allow_zero=False, allow_negative=False)
    exact_markers: list[tuple[int, str, int, Fraction]] = []
    for mi, m in enumerate(normalized_markers):
        tm_q = to_exact_fraction(m["time_ms"], field_name=f"event.{m['name']}.time_ms", allow_zero=True, allow_negative=False)
        f_exact = (Fraction(int(m["frame"]), 1) * Fraction(1000, 1)) / fps_q
        if abs(tm_q - f_exact) <= Fraction(1, 1000):
            tm_q = f_exact
        if tm_q > clip_q:
            tm_q = clip_q
        exact_markers.append((mi, m["name"], int(m["frame"]), tm_q))

    for spd in speeds:
        spd_key = f"{spd:g}x"
        spd_q = to_exact_fraction(spd, field_name="speed", allow_zero=False, allow_negative=False)
        step_q = tick_q * spd_q
        crossed: list[tuple[str, int]] = []
        fired: set[int] = set()
        t_prev = Fraction(-1, 1)
        t_curr = Fraction(0, 1)
        while True:
            t_eff = min(t_curr, clip_q)
            for mi, m_name, m_frame, m_tq in exact_markers:
                if mi not in fired and t_prev < m_tq <= t_eff:
                    fired.add(mi)
                    crossed.append((m_name, m_frame))
            if t_curr >= clip_q:
                break
            t_prev = t_curr
            t_curr = min(clip_q, t_curr + step_q) if t_curr + step_q > clip_q and t_curr < clip_q else t_curr + step_q

        expected_pairs = sorted((m["name"], m["frame"]) for m in normalized_markers)
        actual_pairs = sorted(crossed)
        speed_ok = actual_pairs == expected_pairs and len(crossed) == len(normalized_markers)
        speed_results[spd_key] = {
            "ok": speed_ok,
            "crossed_count": len(crossed),
            "expected_count": len(normalized_markers),
        }
        if not speed_ok:
            errors.append(
                {
                    "code": "EVENT_CROSSING_MISMATCH",
                    "message": f"speed {spd_key} crossed {len(crossed)}/{len(normalized_markers)} unique marker(s)",
                }
            )

    return {"ok": not errors, "duration_ms": round(clip_ms, 3), "errors": errors, "speeds": speed_results}


def _normalize_skill_spec(
    raw: dict[str, Any],
    *,
    skill_id: str,
    revision: str,
    default_role: str,
    default_element: str | None,
    default_weapon: str | None,
    canonical_rev: str | None,
    canonical_hash: str | None,
) -> dict[str, Any]:
    sid = validate_character_id(skill_id)
    rev = validate_revision_id(revision)
    category = str(raw.get("category", "melee")).strip().lower()
    if category not in SKILL_CATEGORIES:
        raise FactoryError(
            "INVALID_SKILL_CATEGORY",
            f"category must be one of {SKILL_CATEGORIES}, got {category!r}",
        )

    display_name = str(raw.get("display_name") or sid.replace("_", " ").title()).strip()
    if not display_name:
        raise FactoryError("INVALID_SKILL_SPEC", "display_name cannot be empty")

    timing_in = raw.get("timing") or {}
    if not isinstance(timing_in, dict):
        raise FactoryError("INVALID_SKILL_SPEC", "timing must be an object")
    fps = float(timing_in.get("fps", 12.0))
    frame_count = int(timing_in.get("frame_count", 6))
    if not math.isfinite(fps) or fps <= 0:
        raise FactoryError("INVALID_SKILL_TIMING", f"skill '{sid}' fps must be finite > 0")
    if frame_count < 1:
        raise FactoryError("INVALID_SKILL_TIMING", f"skill '{sid}' frame_count must be >= 1")
    default_dur = round((frame_count * 1000.0) / fps, 3)
    windup = float(timing_in.get("windup_ms", round(default_dur * 0.3, 3)))
    active = float(timing_in.get("active_ms", round(default_dur * 0.3, 3)))
    recovery = float(timing_in.get("recovery_ms", round(max(0.0, default_dur - windup - active), 3)))
    duration = float(timing_in.get("duration_ms", max(default_dur, windup + active + recovery)))
    cooldown = float(timing_in.get("cooldown_ms", 2000.0))
    for k, val in (
        ("windup_ms", windup),
        ("active_ms", active),
        ("recovery_ms", recovery),
        ("duration_ms", duration),
        ("cooldown_ms", cooldown),
    ):
        if not _is_finite_nonneg(val):
            raise FactoryError("INVALID_SKILL_TIMING", f"skill '{sid}' timing.{k} must be finite >= 0")

    clip_in = raw.get("clip_refs") or {}
    phase_body_clips_in = clip_in.get("phase_body_clips") or clip_in.get("phase_clip_map") or raw.get("phase_clip_map") or {}
    phase_body_clips: dict[str, str] = {}
    if isinstance(phase_body_clips_in, dict):
        for raw_pid, raw_ref in sorted(phase_body_clips_in.items()):
            pid_key = validate_character_id(str(raw_pid))
            if raw_ref is not None and str(raw_ref).strip():
                phase_body_clips[pid_key] = str(raw_ref).strip()
    body_clip_grid = None
    if clip_in.get("body_clip_grid") is not None:
        gr, gc = parse_grid_spec(clip_in["body_clip_grid"])
        body_clip_grid = [gr, gc]
    clip_refs: dict[str, Any] = {
        "body_state": str(clip_in["body_state"]) if clip_in.get("body_state") else None,
        "raw_rev": str(clip_in["raw_rev"]) if clip_in.get("raw_rev") else None,
        "animation_ref": str(clip_in["animation_ref"]) if clip_in.get("animation_ref") else None,
    }
    if clip_in.get("body_clip_ref"):
        clip_refs["body_clip_ref"] = str(clip_in["body_clip_ref"]).strip()
    if clip_in.get("body_clip_qa_path"):
        clip_refs["body_clip_qa_path"] = str(clip_in["body_clip_qa_path"]).strip()
    if clip_in.get("body_clip_source_path"):
        clip_refs["body_clip_source_path"] = str(clip_in["body_clip_source_path"]).strip()
    if body_clip_grid is not None:
        clip_refs["body_clip_grid"] = body_clip_grid
    if phase_body_clips:
        clip_refs["phase_body_clips"] = phase_body_clips

    markers_in = raw.get("event_markers")
    if markers_in is None:
        hit_frame = min(frame_count - 1, max(0, frame_count // 2))
        markers_in = [
            {"name": "telegraph", "frame": 0, "time_ms": 0.0},
            {"name": "hit", "frame": hit_frame, "time_ms": round(hit_frame * (1000.0 / fps), 3), "hit_index": 0},
        ]
    markers: list[dict[str, Any]] = []
    for m in markers_in:
        item: dict[str, Any] = {
            "name": str(m["name"]).strip(),
            "frame": int(m["frame"]),
            "time_ms": float(m.get("time_ms", round(int(m["frame"]) * (1000.0 / fps), 3))),
        }
        if "hit_index" in m and m["hit_index"] is not None:
            item["hit_index"] = int(m["hit_index"])
        if "label" in m and m["label"] is not None:
            item["label"] = str(m["label"])
        markers.append(item)

    crossing = check_event_marker_crossings(markers, fps=fps, frame_count=frame_count, duration_ms=duration)
    if not crossing["ok"]:
        raise FactoryError("INVALID_EVENT_MARKERS", f"skill '{sid}': {crossing['errors'][0]['message']}")

    anchors_in = raw.get("anchors") or {}
    off = anchors_in.get("offset", [0, 0])
    anchors: dict[str, Any] = {
        "origin": str(anchors_in.get("origin", "hand_weapon")),
        "offset": [float(off[0]), float(off[1])],
    }
    if anchors_in.get("coordinate_space") is not None:
        cs = str(anchors_in["coordinate_space"]).strip().lower()
        if cs not in SUPPORTED_COORDINATE_SPACES:
            raise FactoryError("VFX_ANCHOR_UNRESOLVED", f"skill '{sid}' anchors.coordinate_space invalid: {cs!r}")
        anchors["coordinate_space"] = cs
    if isinstance(anchors_in.get("points"), dict):
        anchors["points"] = dict(anchors_in["points"])
    for extra_k, extra_v in anchors_in.items():
        if extra_k not in ("origin", "offset", "coordinate_space", "points"):
            anchors[extra_k] = extra_v

    telegraph = None
    if raw.get("telegraph") is not None:
        telegraph = validate_telegraph_geometry(raw["telegraph"])

    projectile = None
    if raw.get("projectile") is not None:
        p = raw["projectile"]
        if not isinstance(p, dict):
            raise FactoryError("INVALID_SKILL_SPEC", "projectile must be an object")
        speed = float(p.get("speed_px_s", 0.0))
        rng = float(p.get("range_px", 0.0))
        arc = float(p.get("arc_height_px", 0.0))
        if not (_is_finite_nonneg(speed) and _is_finite_nonneg(rng) and _is_finite_nonneg(arc)):
            raise FactoryError("INVALID_SKILL_SPEC", "projectile numeric values must be finite and >= 0")
        eff_id = p.get("effect_id")
        if eff_id is not None:
            eff_id = validate_character_id(str(eff_id))
        projectile = {
            "effect_id": eff_id,
            "speed_px_s": speed,
            "range_px": rng,
            "arc_height_px": arc,
            "pierce": bool(p.get("pierce", False)),
            "homing": bool(p.get("homing", False)),
        }

    vfx_layers: list[dict[str, Any]] = []
    for vl in raw.get("vfx_layers") or []:
        eff_id = validate_character_id(str(vl["effect_id"]))
        voff = vl.get("offset", [0, 0])
        raw_layer = vl.get("layer")
        raw_order = vl.get("layer_order")
        eff_layer_str = str(raw_layer if raw_layer is not None else (raw_order if raw_order is not None else "vfx_only"))
        start_val = vl.get("start_offset_ms") if vl.get("start_offset_ms") is not None else vl.get("start_ms", 0.0)
        start_f = float(start_val)
        if not _is_finite_nonneg(start_f):
            raise FactoryError("INVALID_SKILL_SPEC", f"skill '{sid}' vfx_layer '{eff_id}' start_offset_ms must be finite >= 0")
        vl_entry: dict[str, Any] = {
            "effect_id": eff_id,
            "layer": eff_layer_str,
            "offset": [float(voff[0]), float(voff[1])],
            "start_ms": start_f,
        }
        if raw_order is not None:
            order_norm = "behind" if str(raw_order).strip().lower() in BEHIND_LAYER_NAMES else "front"
            vl_entry["layer_order"] = order_norm
        if vl.get("start_offset_ms") is not None:
            vl_entry["start_offset_ms"] = start_f
        if vl.get("fps") is not None:
            vl_fps = float(vl["fps"])
            if not math.isfinite(vl_fps) or vl_fps <= 0.0:
                raise FactoryError("INVALID_SKILL_SPEC", f"skill '{sid}' vfx_layer '{eff_id}' fps must be finite > 0")
            vl_entry["fps"] = vl_fps
        if vl.get("loop") is not None:
            vl_entry["loop"] = bool(vl["loop"])
        if vl.get("anchor") is not None:
            vl_entry["anchor"] = str(vl["anchor"])
        if vl.get("role") is not None:
            vl_entry["role"] = str(vl["role"])
        if vl.get("instance_id") is not None:
            vl_entry["instance_id"] = str(vl["instance_id"])
        if vl.get("hold") is not None:
            vl_entry["hold"] = bool(vl["hold"])
        if vl.get("anchor_point") is not None:
            vl_entry["anchor_point"] = vl["anchor_point"]
        if vl.get("coordinate_space") is not None:
            cs_vl = str(vl["coordinate_space"]).strip().lower()
            if cs_vl not in SUPPORTED_COORDINATE_SPACES:
                raise FactoryError("VFX_ANCHOR_UNRESOLVED", f"skill '{sid}' vfx_layer '{eff_id}' invalid coordinate_space {cs_vl!r}")
            vl_entry["coordinate_space"] = cs_vl
        if vl.get("vfx_scale") is not None:
            vs = float(vl["vfx_scale"])
            if not math.isfinite(vs) or vs <= 0.0:
                raise FactoryError("INVALID_TRANSFORM_CONTRACT", f"skill '{sid}' vfx_layer '{eff_id}' vfx_scale must be finite > 0")
            vl_entry["vfx_scale"] = vs
        if vl.get("vfx_pivot") is not None:
            vp = vl["vfx_pivot"]
            if not isinstance(vp, (list, tuple)) or len(vp) != 2 or not all(math.isfinite(float(x)) for x in vp):
                raise FactoryError("INVALID_TRANSFORM_CONTRACT", f"skill '{sid}' vfx_layer '{eff_id}' vfx_pivot must be [x, y]")
            vl_entry["vfx_pivot"] = [float(vp[0]), float(vp[1])]
        if vl.get("local_offset") is not None:
            lo = vl["local_offset"]
            if not isinstance(lo, (list, tuple)) or len(lo) != 2 or not all(math.isfinite(float(x)) for x in lo):
                raise FactoryError("INVALID_TRANSFORM_CONTRACT", f"skill '{sid}' vfx_layer '{eff_id}' local_offset must be [dx, dy]")
            vl_entry["local_offset"] = [float(lo[0]), float(lo[1])]
        if vl.get("world_offset") is not None:
            wo = vl["world_offset"]
            if not isinstance(wo, (list, tuple)) or len(wo) != 2 or not all(math.isfinite(float(x)) for x in wo):
                raise FactoryError("INVALID_TRANSFORM_CONTRACT", f"skill '{sid}' vfx_layer '{eff_id}' world_offset must be [dx, dy]")
            vl_entry["world_offset"] = [float(wo[0]), float(wo[1])]
        vfx_layers.append(vl_entry)

    uses_vfx: list[str] = []
    for raw_eid in raw.get("uses_vfx") or []:
        eid_norm = validate_character_id(str(raw_eid))
        if eid_norm not in uses_vfx:
            uses_vfx.append(eid_norm)
    body_only_skill = bool(raw.get("body_only_skill", False)) or bool(raw.get("vfx_not_applicable", False))
    vfx_applicable = bool(raw.get("vfx_applicable", not bool(raw.get("vfx_not_applicable", False))))

    phase_ids = [validate_character_id(str(p)) for p in (raw.get("phase_ids") or [])]
    prereqs = [validate_character_id(str(p)) for p in (raw.get("prerequisite_skill_ids") or [])]
    aliases: list[str] = []
    for raw_alias in raw.get("aliases") or []:
        alias_id = validate_character_id(str(raw_alias))
        if alias_id == sid:
            raise FactoryError("DUPLICATE_ALIAS_ID", f"Skill '{sid}' cannot list itself as an alias")
        if alias_id not in aliases:
            aliases.append(alias_id)
    if sid in prereqs:
        raise FactoryError("SKILL_CYCLE", f"Skill '{sid}' cannot depend on itself")

    gh_in = raw.get("gameplay_hints") or {}
    gameplay_hints = {
        "authoritative": False,
        "damage_scale": float(gh_in.get("damage_scale", 1.0)),
        "target_scope": str(gh_in.get("target_scope", "single")),
        "interruptible": bool(gh_in.get("interruptible", True)),
        "notes": str(gh_in.get("notes", "Descriptive non-authoritative hint only.")),
    }

    out_spec: dict[str, Any] = {
        "schema_version": SKILL_SET_SCHEMA_VERSION,
        "skill_id": sid,
        "revision": rev,
        "display_name": display_name,
        "category": category,
        "role": raw.get("role", default_role),
        "element": raw.get("element", default_element),
        "weapon": raw.get("weapon", default_weapon),
        "description": str(raw.get("description", "")),
        "canonical_rev": raw.get("canonical_rev", canonical_rev),
        "canonical_rev_hash": raw.get("canonical_rev_hash", canonical_hash),
        "aliases": aliases,
        "phase_ids": phase_ids,
        "prerequisite_skill_ids": prereqs,
        "timing": {
            "windup_ms": windup,
            "active_ms": active,
            "recovery_ms": recovery,
            "duration_ms": duration,
            "fps": fps,
            "frame_count": frame_count,
            "cooldown_ms": cooldown,
        },
        "clip_refs": clip_refs,
        "event_markers": markers,
        "anchors": anchors,
        "telegraph": telegraph,
        "projectile": projectile,
        "vfx_layers": vfx_layers,
        "uses_vfx": uses_vfx,
        "body_only_skill": body_only_skill,
        "vfx_applicable": vfx_applicable,
        "gameplay_hints": gameplay_hints,
        "art_status": str(raw.get("art_status", "MISSING_ART")),
        "status": str(raw.get("status", "DESIGNED")),
        "spec_path": f"skills/{sid}/{rev}/skill.json",
    }
    if isinstance(raw.get("executable_timing"), dict):
        out_spec["executable_timing"] = dict(raw["executable_timing"])
    if isinstance(raw.get("design_intent_timing"), dict):
        dit = dict(raw["design_intent_timing"])
        dit["authoritative"] = False
        out_spec["design_intent_timing"] = dit
    if isinstance(raw.get("body_transform"), dict):
        out_spec["body_transform"] = dict(raw["body_transform"])
    if isinstance(raw.get("anchor_definitions"), dict):
        out_spec["anchor_definitions"] = dict(raw["anchor_definitions"])
    return out_spec


def propose_skill_set(
    projects_root: Path,
    character_id: str,
    *,
    tier: str | None = None,
    role: str | None = None,
    element: str | None = None,
    weapon: str | None = None,
    count: int | None = None,
    tier_counts: dict[str, int] | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Deterministically propose a versioned skill set tailored to tier/role/element/weapon.

    Does NOT modify animation_plan.json or the legacy 9-state contract.
    """
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    spath = _skill_set_path(pdir)
    if spath.is_file() and not overwrite:
        raise FactoryError("SKILL_SET_EXISTS", f"skill_set.json already exists for '{character_id}' (pass overwrite=True)")

    resolved_tier = str(tier or proj.get("tier") or "standard").strip().lower()
    if resolved_tier not in SKILL_TIERS:
        raise FactoryError("INVALID_TIER", f"tier must be one of {SKILL_TIERS}, got {resolved_tier!r}")
    resolved_role = str(role or proj.get("role") or "melee").strip().lower()
    counts_map = {**DEFAULT_TIER_SKILL_COUNTS, **(tier_counts or {})}
    target_count = int(count) if count is not None else int(counts_map[resolved_tier])
    if target_count < 1:
        raise FactoryError("INVALID_SKILL_COUNT", "skill count must be >= 1")

    canon_rev, canon_hash = _active_canonical(proj)
    templates = list(_ROLE_CATEGORY_TEMPLATES.get(resolved_role, _ROLE_CATEGORY_TEMPLATES["melee"]))
    # Extend deterministically if requested count exceeds built-in template list
    idx_extra = 1
    while len(templates) < target_count:
        cat = SKILL_CATEGORIES[(len(templates)) % len(SKILL_CATEGORIES)]
        templates.append((f"signature_skill_{idx_extra}", cat, "ultimate"))
        idx_extra += 1

    elem_prefix = f"{element.strip().lower()} " if element else ""
    weapon_note = f" using {weapon}" if weapon else ""

    skills_map: dict[str, dict[str, Any]] = {}
    skill_order: list[str] = []

    for i in range(target_count):
        base_id, cat, body_state = templates[i]
        sid = base_id
        fps = 12.0
        frame_count = 10 if cat == "area_burst" else (8 if cat in ("magic", "summon", "transformation") else 6)
        dur_ms = round((frame_count * 1000.0) / fps, 3)

        if cat == "area_burst":
            markers = [
                {"name": "telegraph", "frame": 0, "time_ms": 0.0},
                {"name": "hit", "frame": 3, "time_ms": round(3 * 1000.0 / fps, 3), "hit_index": 0},
                {"name": "hit", "frame": 6, "time_ms": round(6 * 1000.0 / fps, 3), "hit_index": 1},
            ]
        elif cat in ("buff", "support", "transformation"):
            markers = [
                {"name": "charge", "frame": 0, "time_ms": 0.0},
                {"name": "release", "frame": frame_count // 2, "time_ms": round((frame_count // 2) * 1000.0 / fps, 3)},
            ]
        else:
            hit_f = min(frame_count - 1, max(1, frame_count // 2))
            markers = [
                {"name": "telegraph", "frame": 0, "time_ms": 0.0},
                {"name": "hit", "frame": hit_f, "time_ms": round(hit_f * 1000.0 / fps, 3), "hit_index": 0},
            ]

        telegraph = None
        if cat == "area_burst":
            telegraph = {"shape": "circle", "duration_ms": 250.0, "params": {"radius": 84.0}}
        elif cat == "ranged":
            telegraph = {"shape": "line", "duration_ms": 200.0, "params": {"length": 220.0, "width": 24.0, "direction_deg": 0.0}}
        elif cat == "melee" and resolved_tier in ("boss", "raid_boss", "mini_boss"):
            telegraph = {"shape": "cone", "duration_ms": 250.0, "params": {"radius": 100.0, "angle_deg": 90.0, "direction_deg": 0.0}}

        projectile = None
        if cat in ("ranged", "magic"):
            projectile = {
                "effect_id": None,
                "speed_px_s": 420.0 if cat == "ranged" else 320.0,
                "range_px": 360.0 if cat == "ranged" else 280.0,
                "arc_height_px": 18.0 if cat == "ranged" else 0.0,
                "pierce": resolved_tier in ("boss", "raid_boss"),
                "homing": False,
            }

        raw_spec: dict[str, Any] = {
            "display_name": f"{elem_prefix}{base_id.replace('_', ' ')}".strip().title(),
            "category": cat,
            "role": resolved_role,
            "element": element,
            "weapon": weapon,
            "description": f"Proposed {resolved_tier} {cat} skill{weapon_note}.",
            "phase_ids": [],
            "prerequisite_skill_ids": [],
            "timing": {
                "windup_ms": round(dur_ms * 0.3, 3),
                "active_ms": round(dur_ms * 0.35, 3),
                "recovery_ms": round(dur_ms * 0.35, 3),
                "duration_ms": dur_ms,
                "fps": fps,
                "frame_count": frame_count,
                "cooldown_ms": 4000.0 if cat == "area_burst" else 2000.0,
            },
            "clip_refs": {"body_state": body_state, "raw_rev": None, "animation_ref": None},
            "event_markers": markers,
            "anchors": {"origin": "hand_weapon", "offset": [0, 0]},
            "telegraph": telegraph,
            "projectile": projectile,
            "vfx_layers": [],
            "gameplay_hints": {
                "authoritative": False,
                "damage_scale": 2.0 if cat == "area_burst" else 1.0,
                "target_scope": "aoe" if cat == "area_burst" else ("self" if cat in ("buff", "transformation") else ("ally" if cat == "support" else "single")),
                "interruptible": cat not in ("transformation", "area_burst"),
                "notes": "Proposed non-authoritative hint; game engine owns gameplay balance.",
            },
            "art_status": "MISSING_ART",
            "status": "DESIGNED",
        }
        norm = _normalize_skill_spec(
            raw_spec,
            skill_id=sid,
            revision="rev_001",
            default_role=resolved_role,
            default_element=element,
            default_weapon=weapon,
            canonical_rev=canon_rev,
            canonical_hash=canon_hash,
        )
        sp = resolve_safe_path(pdir, norm["spec_path"])
        sp.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(sp, norm, sort_keys=True)
        skills_map[sid] = norm
        skill_order.append(sid)

    skill_set = {
        "schema_version": SKILL_SET_SCHEMA_VERSION,
        "character_id": character_id,
        "tier": resolved_tier,
        "role": resolved_role,
        "element": element,
        "weapon": weapon,
        "canonical_rev": canon_rev,
        "canonical_rev_hash": canon_hash,
        "skill_order": skill_order,
        "skills": skills_map,
    }
    save_skill_set(projects_root, character_id, skill_set)
    return skill_set


def add_skill(
    projects_root: Path,
    character_id: str,
    skill_spec: dict[str, Any],
    *,
    allow_existing: bool = False,
) -> dict[str, Any]:
    """Add a versioned skill entry to skill_set.json and skills/<skill_id>/<rev>/skill.json."""
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    canon_rev, canon_hash = _active_canonical(proj)

    sid = validate_character_id(str(skill_spec.get("skill_id", "")))
    sset = load_skill_set(projects_root, character_id)
    skills_map = sset.setdefault("skills", {})
    if sid in skills_map and not allow_existing:
        raise FactoryError("SKILL_EXISTS", f"Skill '{sid}' already exists (pass allow_existing=True to update)")

    rev = "rev_001"
    if sid in skills_map:
        rev = next_revision_id(_list_skill_revs(pdir, sid) or [skills_map[sid]["revision"]])

    norm = _normalize_skill_spec(
        skill_spec,
        skill_id=sid,
        revision=rev,
        default_role=str(sset.get("role") or proj.get("role") or "combatant"),
        default_element=sset.get("element"),
        default_weapon=sset.get("weapon"),
        canonical_rev=canon_rev,
        canonical_hash=canon_hash,
    )
    sp = resolve_safe_path(pdir, norm["spec_path"])
    sp.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(sp, norm, sort_keys=True)

    skills_map[sid] = norm
    order = list(sset.get("skill_order", []))
    if sid not in order:
        order.append(sid)
    sset["skill_order"] = order
    save_skill_set(projects_root, character_id, sset)
    return norm


def update_skill(
    projects_root: Path,
    character_id: str,
    skill_id: str,
    updates: dict[str, Any],
    *,
    bump_revision: bool = True,
) -> dict[str, Any]:
    """Update an existing skill, creating a new revision under skills/<id>/<rev>/skill.json."""
    sid = validate_character_id(skill_id)
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    canon_rev, canon_hash = _active_canonical(proj)

    sset = load_skill_set(projects_root, character_id)
    skills_map = sset.get("skills", {})
    if sid not in skills_map:
        raise FactoryError("SKILL_NOT_FOUND", f"Skill '{sid}' not found")

    prev = dict(skills_map[sid])
    rev = next_revision_id(_list_skill_revs(pdir, sid) or [prev["revision"]]) if bump_revision else prev["revision"]
    merged = {**prev, **updates, "skill_id": sid}
    if "timing" in updates and isinstance(updates["timing"], dict):
        merged["timing"] = {**prev.get("timing", {}), **updates["timing"]}
    if "clip_refs" in updates and isinstance(updates["clip_refs"], dict):
        prev_clips = dict(prev.get("clip_refs") or {})
        upd_clips = dict(updates["clip_refs"])
        merged_clips = {**prev_clips, **upd_clips}
        if isinstance(prev_clips.get("phase_body_clips"), dict) and isinstance(upd_clips.get("phase_body_clips"), dict):
            merged_clips["phase_body_clips"] = {
                **prev_clips["phase_body_clips"],
                **upd_clips["phase_body_clips"],
            }
        merged["clip_refs"] = merged_clips
    if "gameplay_hints" in updates and isinstance(updates["gameplay_hints"], dict):
        merged["gameplay_hints"] = {**prev.get("gameplay_hints", {}), **updates["gameplay_hints"]}

    norm = _normalize_skill_spec(
        merged,
        skill_id=sid,
        revision=rev,
        default_role=str(sset.get("role") or proj.get("role") or "combatant"),
        default_element=sset.get("element"),
        default_weapon=sset.get("weapon"),
        canonical_rev=canon_rev,
        canonical_hash=canon_hash,
    )
    sp = resolve_safe_path(pdir, norm["spec_path"])
    sp.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(sp, norm, sort_keys=True)

    skills_map[sid] = norm
    save_skill_set(projects_root, character_id, sset)
    return norm


def normalize_skill_body_sheet(
    projects_root: Path,
    character_id: str,
    skill_id: str,
    *,
    source_path: Path | str,
    grid: Any,
    fps: float | None = None,
    key_color: str | None = None,
    tolerance: int = 72,
    chroma_margin: int = 45,
    fringe_passes: int = 2,
    despill_edge: bool = True,
    hard_alpha: bool = True,
    cell: tuple[int, int] | None = None,
    pivot: tuple[int, int] | None = None,
    loop: bool = False,
    hold: bool = False,
    phase_id: str | None = None,
    max_page_size: tuple[int, int] = DEFAULT_MAX_ATLAS_PAGE,
    row_splits: list[int] | None = None,
    col_splits: list[int] | None = None,
    allow_empty_frames: bool = False,
    check_key_conflict: bool = True,
) -> dict[str, Any]:
    """Normalize a dedicated skill body sprite sheet (e.g. warding_slash.jpg) into a clean RGBA PNG atlas.

    Stores output under ``skills/<skill_id>/<rev>/normalized/body/`` (or ``normalized/phase_<phase_id>/``
    when ``phase_id`` is provided) and updates ``skill_set.json`` + revision ``skill.json`` cleanly.
    """
    sid = validate_character_id(skill_id)
    pid_clean = validate_character_id(phase_id) if phase_id is not None else None
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    sset = load_skill_set(projects_root, character_id)
    skills_map = sset.get("skills", {})
    if sid not in skills_map:
        raise FactoryError("SKILL_NOT_FOUND", f"Skill '{sid}' not found")

    srec = dict(skills_map[sid])
    rev = validate_revision_id(str(srec["revision"]))
    eff_key = normalize_hex_color(key_color or proj.get("key_color") or "#00FF00")
    eff_fps = float(fps if fps is not None else (srec.get("timing") or {}).get("fps", 12.0))
    if not math.isfinite(eff_fps) or eff_fps <= 0.0:
        raise FactoryError("INVALID_SKILL_TIMING", f"skill '{sid}' fps must be finite > 0")
    gr, gc = parse_grid_spec(grid)

    if isinstance(source_path, Path):
        src_p = source_path
        rel_hint = src_p.name
    else:
        raw_src = str(source_path).strip()
        cand = Path(raw_src)
        if cand.is_absolute() and cand.is_file():
            src_p = cand
            rel_hint = cand.name
        else:
            validate_safe_relpath(raw_src)
            src_p = resolve_safe_path(pdir, raw_src)
            rel_hint = raw_src

    out_sub = f"phase_{pid_clean}" if pid_clean else "body"
    norm_rel = f"skills/{sid}/{rev}/normalized/{out_sub}"
    norm_dir = resolve_safe_path(pdir, norm_rel)
    eff_cell = tuple(int(v) for v in cell) if cell is not None else None
    eff_pivot = tuple(int(v) for v in pivot) if pivot is not None else None

    result = normalize_sheet_to_rgba_atlas(
        src_p,
        norm_dir,
        sheet_id=f"{sid}_{out_sub}",
        role_profile="body",
        grid=[gr, gc],
        key_color=eff_key,
        tolerance=tolerance,
        chroma_margin=chroma_margin,
        fringe_passes=fringe_passes,
        despill_edge=despill_edge,
        preserve_glow=False,
        hard_alpha=hard_alpha,
        cell=eff_cell,
        pivot=eff_pivot,
        fps=eff_fps,
        loop=loop,
        hold=hold,
        max_page_size=max_page_size,
        row_splits=row_splits,
        col_splits=col_splits,
        allow_empty_frames=allow_empty_frames,
        check_key_conflict=check_key_conflict,
        source_relpath=rel_hint,
    )

    am_rel = f"{norm_rel}/atlas_manifest.json"
    qa_rel = f"{norm_rel}/normalization_qa.json"
    qa = result["qa"]
    am = result["atlas_manifest"]

    clip_refs = dict(srec.get("clip_refs") or {})
    if pid_clean:
        pbc = dict(clip_refs.get("phase_body_clips") or {})
        pbc[pid_clean] = am_rel
        clip_refs["phase_body_clips"] = pbc
    else:
        clip_refs["body_clip_ref"] = am_rel
        clip_refs["body_clip_qa_path"] = qa_rel
        clip_refs["body_clip_source_path"] = rel_hint
        clip_refs["body_clip_grid"] = [gr, gc]
        clip_refs["animation_ref"] = am_rel
    srec["clip_refs"] = clip_refs
    srec["art_status"] = "VERIFIED" if qa["qa_status"] == "PASS" else "NEEDS_REPAIR"

    sp = resolve_safe_path(pdir, srec["spec_path"])
    sp.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(sp, srec, sort_keys=True)
    skills_map[sid] = srec
    save_skill_set(projects_root, character_id, sset)

    return {
        "ok": bool(result["ok"]),
        "character_id": character_id,
        "skill_id": sid,
        "revision": rev,
        "phase_id": pid_clean,
        "normalized_dir": norm_rel,
        "atlas_manifest_path": am_rel,
        "normalized_qa_path": qa_rel,
        "qa_status": qa["qa_status"],
        "opaque_key_ratio_max": qa["opaque_key_ratio"]["max"],
        "atlas_roundtrip_ok": qa["atlas_roundtrip_ok"],
        "frame_count": am["frame_count"],
        "grid": list(am["grid"]),
        "qa": qa,
        "atlas_manifest": am,
        "skill": srec,
    }


def remove_skill(
    projects_root: Path,
    character_id: str,
    skill_id: str,
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Remove a skill from active skill_set.json (fails closed if depended upon unless force=True)."""
    sid = validate_character_id(skill_id)
    sset = load_skill_set(projects_root, character_id)
    skills_map = sset.get("skills", {})
    if sid not in skills_map:
        raise FactoryError("SKILL_NOT_FOUND", f"Skill '{sid}' not found")

    if not force:
        dependents = sorted(
            other_id
            for other_id, rec in skills_map.items()
            if other_id != sid and sid in (rec.get("prerequisite_skill_ids") or [])
        )
        if dependents:
            raise FactoryError(
                "SKILL_DEPENDENCY_CONFLICT",
                f"Cannot remove '{sid}'; referenced as prerequisite by: {dependents}",
            )

    removed = skills_map.pop(sid)
    sset["skill_order"] = [x for x in sset.get("skill_order", []) if x != sid]
    save_skill_set(projects_root, character_id, sset)
    return {"ok": True, "removed": removed}


def list_skills(
    projects_root: Path,
    character_id: str,
    *,
    category: str | None = None,
    phase_id: str | None = None,
) -> list[dict[str, Any]]:
    """List skills in configured skill_order, optionally filtered by category or phase_id."""
    sset = load_skill_set(projects_root, character_id)
    skills_map = sset.get("skills", {})
    ordered = [sid for sid in sset.get("skill_order", []) if sid in skills_map]
    for sid in sorted(skills_map.keys()):
        if sid not in ordered:
            ordered.append(sid)

    out: list[dict[str, Any]] = []
    for sid in ordered:
        rec = dict(skills_map[sid])
        if category is not None and rec.get("category") != category:
            continue
        if phase_id is not None and phase_id not in (rec.get("phase_ids") or []):
            continue
        out.append(rec)
    return out


def _detect_skill_dag(skills_map: dict[str, dict[str, Any]]) -> tuple[list[str], list[dict[str, Any]]]:
    """3-color DFS cycle detection on prerequisite_skill_ids."""
    errors: list[dict[str, Any]] = []
    color: dict[str, int] = {}  # 0=white, 1=gray, 2=black
    order: list[str] = []

    def dfs(node: str, trail: list[str]) -> None:
        color[node] = 1
        rec = skills_map.get(node, {})
        for dep in rec.get("prerequisite_skill_ids") or []:
            if dep not in skills_map:
                errors.append(
                    {
                        "skill_id": node,
                        "code": "MISSING_PREREQ_SKILL",
                        "message": f"Skill '{node}' references unknown prerequisite '{dep}'",
                    }
                )
                continue
            c = color.get(dep, 0)
            if c == 1:
                errors.append(
                    {
                        "skill_id": node,
                        "code": "SKILL_CYCLE",
                        "message": f"Cycle detected in skill prerequisites: {' -> '.join([*trail, node, dep])}",
                    }
                )
            elif c == 0:
                dfs(dep, [*trail, node])
        color[node] = 2
        order.append(node)

    for sid in sorted(skills_map.keys()):
        if color.get(sid, 0) == 0:
            dfs(sid, [])

    return order, errors


def reconcile_skill_registry(
    projects_root: Path,
    character_id: str,
    *,
    skill_set: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Reconcile canonical skill IDs and alias mappings so aliases are never double-counted."""
    sset = skill_set if skill_set is not None else load_skill_set(projects_root, character_id)
    skills_map = sset.get("skills", {})
    canonical_ids = sorted(skills_map.keys())
    alias_map: dict[str, str] = {}
    alias_owners: dict[str, list[str]] = {}
    duplicate_alias_ids: set[str] = set()
    errors: list[dict[str, Any]] = []

    # Check top-level alias_map if present in skill_set.json
    top_aliases = sset.get("aliases") or {}
    if isinstance(top_aliases, dict):
        for raw_alias, target in sorted(top_aliases.items()):
            aid = str(raw_alias)
            tgt = str(target)
            if not is_valid_snake_case(aid):
                errors.append({"skill_id": tgt, "code": "INVALID_ALIAS_ID", "message": f"Invalid alias_id {aid!r}"})
                continue
            if tgt not in skills_map:
                errors.append({"skill_id": tgt, "code": "DANGLING_ALIAS_TARGET", "message": f"Alias '{aid}' targets unknown skill '{tgt}'"})
                continue
            alias_owners.setdefault(aid, []).append(tgt)
            if aid in skills_map and aid != tgt:
                duplicate_alias_ids.add(aid)
                errors.append(
                    {
                        "skill_id": aid,
                        "code": "DUPLICATE_ALIAS_ID",
                        "message": f"Alias '{aid}' of '{tgt}' is also registered as a distinct skill entry",
                    }
                )
            elif aid == tgt:
                duplicate_alias_ids.add(aid)
                errors.append(
                    {
                        "skill_id": tgt,
                        "code": "DUPLICATE_ALIAS_ID",
                        "message": f"Skill '{tgt}' cannot alias itself",
                    }
                )
            else:
                alias_map[aid] = tgt

    # Check per-skill aliases arrays
    for sid in canonical_ids:
        rec = skills_map.get(sid) or {}
        for raw_alias in rec.get("aliases") or []:
            aid = str(raw_alias)
            if not is_valid_snake_case(aid):
                errors.append({"skill_id": sid, "code": "INVALID_ALIAS_ID", "message": f"Invalid alias_id {aid!r}"})
                continue
            owners = alias_owners.setdefault(aid, [])
            if sid not in owners:
                owners.append(sid)
            if aid == sid:
                duplicate_alias_ids.add(aid)
                errors.append(
                    {"skill_id": sid, "code": "DUPLICATE_ALIAS_ID", "message": f"Skill '{sid}' cannot alias itself"}
                )
                continue
            if aid in skills_map:
                duplicate_alias_ids.add(aid)
                errors.append(
                    {
                        "skill_id": aid,
                        "code": "DUPLICATE_ALIAS_ID",
                        "message": f"Alias '{aid}' of '{sid}' is double-counted as a distinct skill entry",
                    }
                )
                continue
            if aid in alias_map and alias_map[aid] != sid:
                duplicate_alias_ids.add(aid)
                errors.append(
                    {
                        "skill_id": sid,
                        "code": "DUPLICATE_ALIAS_ID",
                        "message": f"Alias '{aid}' maps to multiple canonical skills: {sorted(set(owners))}",
                    }
                )
                continue
            alias_map[aid] = sid

    # Flag any alias claimed by >1 canonical skill
    for aid, owners in sorted(alias_owners.items()):
        uniq_owners = sorted(set(owners))
        if len(uniq_owners) > 1:
            duplicate_alias_ids.add(aid)

    # Check skill_order duplicates or alias entries
    seen_order: set[str] = set()
    for item in sset.get("skill_order") or []:
        if item in seen_order:
            duplicate_alias_ids.add(item)
            errors.append(
                {
                    "skill_id": item,
                    "code": "DUPLICATE_ALIAS_ID",
                    "message": f"Duplicate entry '{item}' in skill_order",
                }
            )
        seen_order.add(item)
        if item in alias_map:
            duplicate_alias_ids.add(item)
            errors.append(
                {
                    "skill_id": item,
                    "code": "DUPLICATE_ALIAS_ID",
                    "message": f"Alias '{item}' (canonical '{alias_map[item]}') must not appear in skill_order as a distinct skill",
                }
            )

    # Also detect alias_of field on skill entries counted as distinct keys
    for sid in canonical_ids:
        rec = skills_map.get(sid) or {}
        alias_of = rec.get("alias_of")
        if alias_of is not None:
            duplicate_alias_ids.add(sid)
            errors.append(
                {
                    "skill_id": sid,
                    "code": "DUPLICATE_ALIAS_ID",
                    "message": f"Skill entry '{sid}' declares alias_of='{alias_of}' and must not be counted as a distinct skill",
                }
            )

    required_ids = [
        sid
        for sid in canonical_ids
        if not bool((skills_map.get(sid) or {}).get("optional", False))
        and (skills_map.get(sid) or {}).get("alias_of") is None
        and sid not in duplicate_alias_ids
    ]

    return {
        "ok": not errors,
        "character_id": character_id,
        "canonical_skills": canonical_ids,
        "canonical_count": len(canonical_ids),
        "required_skill_ids": required_ids,
        "required_skill_count": len(required_ids),
        "alias_map": dict(sorted(alias_map.items())),
        "duplicate_alias_ids": sorted(duplicate_alias_ids),
        "errors": errors,
    }


def validate_skill_set(
    projects_root: Path,
    character_id: str,
    *,
    strict_refs: bool = False,
) -> dict[str, Any]:
    """Validate skill_set.json: categories, timing, event crossings, telegraph, DAG cycles, aliases, refs, staleness."""
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    sset = load_skill_set(projects_root, character_id)
    skills_map = sset.get("skills", {})
    _, active_canon_hash = _active_canonical(proj)

    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    crossing_checks: dict[str, dict[str, Any]] = {}
    stale_skills: list[str] = []

    reg = reconcile_skill_registry(projects_root, character_id, skill_set=sset)
    errors.extend(reg["errors"])

    reg_exists = (pdir / "component_registry.json").is_file()
    known_effects: set[str] = set()
    if reg_exists:
        known_effects = set(load_component_registry(projects_root, character_id).get("components", {}).keys())

    phase_file = pdir / "phase_manifest.json"
    phase_exists = phase_file.is_file()
    known_phases: set[str] = set()
    if phase_exists:
        pdata = json.loads(phase_file.read_text(encoding="utf-8"))
        known_phases = set((pdata.get("phases") or {}).keys())

    known_states = set(proj.get("state_selection") or [])

    for sid in sorted(skills_map.keys()):
        rec = skills_map[sid]
        if not is_valid_snake_case(sid):
            errors.append({"skill_id": sid, "code": "INVALID_SKILL_ID", "message": f"Invalid skill_id {sid!r}"})
        if rec.get("category") not in SKILL_CATEGORIES:
            errors.append(
                {"skill_id": sid, "code": "INVALID_SKILL_CATEGORY", "message": f"Invalid category {rec.get('category')!r}"}
            )

        timing = rec.get("timing") or {}
        fps = float(timing.get("fps", 0))
        fc = int(timing.get("frame_count", 0))
        dur = float(timing.get("duration_ms", 0))
        chk = check_event_marker_crossings(rec.get("event_markers") or [], fps=fps, frame_count=fc, duration_ms=dur)
        crossing_checks[sid] = chk
        for err in chk["errors"]:
            errors.append({"skill_id": sid, **err})

        if rec.get("telegraph") is not None:
            try:
                validate_telegraph_geometry(rec["telegraph"])
            except FactoryError as exc:
                errors.append({"skill_id": sid, "code": exc.code, "message": exc.message})

        if isinstance(rec.get("gameplay_hints"), dict) and rec["gameplay_hints"].get("authoritative") is True:
            errors.append(
                {"skill_id": sid, "code": "AUTHORITATIVE_HINT_FORBIDDEN", "message": "gameplay_hints.authoritative must be False"}
            )

        # Cross-refs: body_state
        body_st = (rec.get("clip_refs") or {}).get("body_state")
        if body_st and known_states and body_st not in known_states:
            target_list = errors if strict_refs else warnings
            target_list.append(
                {"skill_id": sid, "code": "UNKNOWN_BODY_STATE", "message": f"body_state '{body_st}' not in project state_selection"}
            )

        # Cross-refs: VFX & projectile components
        layer_eff_ids = [vl.get("effect_id") for vl in (rec.get("vfx_layers") or []) if vl.get("effect_id")]
        uses_vfx_ids = list(rec.get("uses_vfx") or [])
        effect_refs = [*layer_eff_ids, *uses_vfx_ids]
        proj_eff = (rec.get("projectile") or {}).get("effect_id") if isinstance(rec.get("projectile"), dict) else None
        if proj_eff:
            effect_refs.append(proj_eff)
        for eff_id in effect_refs:
            if (reg_exists or strict_refs) and eff_id not in known_effects:
                errors.append(
                    {"skill_id": sid, "code": "MISSING_EFFECT_REF", "message": f"effect_id '{eff_id}' not found in component_registry.json"}
                )

        # Strict uses_vfx vs executable vfx_layers reconciliation
        if strict_refs:
            missing_bindings = sorted(set(uses_vfx_ids) - set(layer_eff_ids))
            if missing_bindings:
                errors.append(
                    {
                        "skill_id": sid,
                        "code": "SKILL_BINDING_MISSING",
                        "message": f"Skill '{sid}' declares uses_vfx {missing_bindings} without executable vfx_layers binding",
                    }
                )
            is_body_only = (
                bool(rec.get("body_only_skill", False))
                or bool(rec.get("vfx_not_applicable", False))
                or (rec.get("vfx_applicable", True) is False)
            )
            if not layer_eff_ids and not is_body_only and not bool(rec.get("optional", False)):
                errors.append(
                    {
                        "skill_id": sid,
                        "code": "SKILL_BINDING_MISSING",
                        "message": f"Skill '{sid}' has zero executable vfx_layers and is not marked body_only_skill/vfx_applicable=false",
                    }
                )
            clip_refs = rec.get("clip_refs") or {}
            has_any_body_ref = bool(
                clip_refs.get("body_state")
                or clip_refs.get("body_clip_ref")
                or clip_refs.get("animation_ref")
                or clip_refs.get("phase_body_clips")
            )
            if not has_any_body_ref and not bool(rec.get("optional", False)):
                errors.append(
                    {
                        "skill_id": sid,
                        "code": "SKILL_BINDING_MISSING",
                        "message": f"Skill '{sid}' has no body_state, body_clip_ref, animation_ref, or phase_body_clips",
                    }
                )

        # Cross-refs: phase_ids
        for pid in rec.get("phase_ids") or []:
            if (phase_exists or strict_refs) and pid not in known_phases:
                errors.append(
                    {"skill_id": sid, "code": "MISSING_PHASE_REF", "message": f"phase_id '{pid}' not found in phase_manifest.json"}
                )

        # Staleness check
        rec_hash = rec.get("canonical_rev_hash")
        if active_canon_hash and rec_hash and rec_hash != active_canon_hash:
            stale_skills.append(sid)
            warnings.append(
                {"skill_id": sid, "code": "STALE_CANONICAL_HASH", "message": f"Skill '{sid}' locked to stale canonical hash"}
            )

    dag_order, dag_errors = _detect_skill_dag(skills_map)
    errors.extend(dag_errors)

    return {
        "ok": not errors,
        "character_id": character_id,
        "tier": sset.get("tier"),
        "skill_count": len(skills_map),
        "canonical_count": reg["canonical_count"],
        "required_skill_count": reg["required_skill_count"],
        "alias_map": reg["alias_map"],
        "duplicate_alias_ids": reg["duplicate_alias_ids"],
        "dag_order": dag_order,
        "stale_skills": stale_skills,
        "crossing_checks": crossing_checks,
        "errors": errors,
        "warnings": warnings,
    }
