"""CP-05.2.2 Single-Source-of-Truth Playback Contract.

Provides exact rational tick timebase & source-frame coverage (B01),
strict boss phase ownership validation with zero silent fallback (B02),
non-destructive canonical body scale/pivot/foot baseline transforms (B03),
authoritative executable_timing vs non-authoritative design_intent_timing (B04),
and named VFX anchor resolution with stable logical viewport compositing (B05).
"""

from __future__ import annotations

from collections import Counter
from fractions import Fraction
import math
import re
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageOps

from character_pixel.config import is_valid_snake_case
from character_pixel.factory.security import FactoryError

PLAYBACK_CONTRACT_SCHEMA_VERSION = "1.2.0"
SUPPORTED_PLAYBACK_CONTRACT_VERSIONS: frozenset[str] = frozenset({PLAYBACK_CONTRACT_SCHEMA_VERSION})
TIMEBASE_UNIT = "rational_ms"
SUPPORTED_TIMEBASE_UNITS: frozenset[str] = frozenset({TIMEBASE_UNIT})
DUAL_NUMERIC_RATIONAL_TOLERANCE = Fraction(1, 500_000)  # 2e-6 (accommodates 6-decimal round(float(q), 6))

SUPPORTED_VFX_ANCHORS: tuple[str, ...] = (
    "body_center",
    "ground",
    "hand_weapon",
    "weapon_tip",
    "projectile_origin",
)
VFX_ANCHOR_ALIASES: dict[str, str] = {
    "root": "ground",
    "center": "body_center",
}
_LANDMARK_DERIVED_ANCHORS: frozenset[str] = frozenset({"body_center", "ground"})
_COORD_REQUIRED_ANCHORS: frozenset[str] = frozenset({"hand_weapon", "weapon_tip", "projectile_origin"})

SUPPORTED_COORDINATE_SPACES: tuple[str, ...] = ("native", "logical", "normalized")
SUPPORTED_FACINGS: tuple[str, ...] = ("right", "left", "front", "back")

MAX_TIMELINE_SAMPLES = 4096
MAX_PLAYBACK_FPS = 1000
MAX_TIMELINE_DURATION_MS = 600_000
DEFAULT_HOLD_TAIL_MS = 150
LEGACY_TIMESTAMP_ROUND_TOLERANCE_MS = Fraction(1, 1000)

CP0522_BLOCKER_CODES: tuple[str, ...] = (
    "INVALID_PLAYBACK_TIMING",
    "BODY_FRAME_COVERAGE_INCOMPLETE",
    "VFX_FRAME_COVERAGE_INCOMPLETE",
    "PHASE_OWNERSHIP_VIOLATION",
    "TIMING_CONTRACT_CONFLICT",
    "INVALID_EVENT_TIMESTAMP",
    "VFX_ANCHOR_UNRESOLVED",
    "INVALID_TRANSFORM_CONTRACT",
    "RUNTIME_CONTRACT_MISSING",
    "RUNTIME_SCHEMA_UNSUPPORTED",
    "PLAYBACK_CONTRACT_UNSUPPORTED",
    "BODY_TRANSFORM_MISSING",
    "BODY_TRANSFORM_CONFLICT",
    "PHASE_VARIANT_CONTRACT_CONFLICT",
    "ANCHOR_CONTRACT_CONFLICT",
)

_BEHIND_LAYER_NAMES: frozenset[str] = frozenset({"behind", "background", "back", "under", "ground_fx"})
_AUTHORING_PATH_RE = re.compile(
    r"(^|/)(raw|inputs|canonical|builds|reviews)(/|$)|"
    r"/rev_[0-9]{3,}/|"
    r"^[A-Za-z]:|"
    r"^/|"
    r"(^|/)\.\.(/|$)"
)
_DEFAULT_IRREGULAR_DTS_MS: tuple[Fraction, ...] = (
    Fraction(11, 1),
    Fraction(73, 2),
    Fraction(5, 3),
    Fraction(120, 1),
    Fraction(16, 1),
    Fraction(400, 1),
)
_THOUSAND = Fraction(1000, 1)


# ---------------------------------------------------------------------------
# B01: Exact Rational Timebase & Source-Frame Coverage
# ---------------------------------------------------------------------------


def to_exact_fraction(
    value: Any,
    *,
    field_name: str = "value",
    allow_zero: bool = True,
    allow_negative: bool = False,
    error_code: str = "INVALID_PLAYBACK_TIMING",
) -> Fraction:
    """Convert numeric or rational string input to exact ``fractions.Fraction`` without float drift."""
    if isinstance(value, bool) or value is None:
        raise FactoryError(error_code, f"{field_name} must be a finite number, got {value!r}")
    if isinstance(value, Fraction):
        q = value
    elif isinstance(value, int):
        q = Fraction(value, 1)
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise FactoryError(error_code, f"{field_name} must be finite, got {value!r}")
        q = Fraction(str(value))
    elif isinstance(value, str):
        raw = value.strip()
        if not raw:
            raise FactoryError(error_code, f"{field_name} cannot be empty")
        try:
            q = Fraction(raw)
        except (ValueError, ZeroDivisionError) as exc:
            raise FactoryError(error_code, f"{field_name} is not a valid rational number: {value!r}") from exc
    else:
        raise FactoryError(error_code, f"{field_name} must be numeric/rational, got {type(value).__name__}")

    if not allow_negative and q < 0:
        raise FactoryError(error_code, f"{field_name} must be >= 0, got {q}")
    if not allow_zero and q == 0:
        raise FactoryError(error_code, f"{field_name} must be > 0, got {q}")
    return q


def format_fraction(q: Fraction) -> str:
    """Deterministic reduced rational string ``num/den``."""
    return f"{q.numerator}/{q.denominator}"


def fraction_dict(q: Fraction) -> dict[str, Any]:
    """Serializable exact rational representation plus display approximation."""
    return {
        "num": int(q.numerator),
        "den": int(q.denominator),
        "exact": format_fraction(q),
        "approx_ms": round(float(q), 6),
    }


def _validate_fps_and_count(
    fps: Any,
    frame_count: Any,
    *,
    label: str = "clip",
) -> tuple[Fraction, int]:
    fps_q = to_exact_fraction(fps, field_name=f"{label}.fps", allow_zero=False, allow_negative=False)
    if fps_q > MAX_PLAYBACK_FPS:
        raise FactoryError("INVALID_PLAYBACK_TIMING", f"{label}.fps={float(fps_q)} exceeds MAX_PLAYBACK_FPS={MAX_PLAYBACK_FPS}")
    if isinstance(frame_count, bool) or not isinstance(frame_count, int) or frame_count < 1:
        raise FactoryError("INVALID_PLAYBACK_TIMING", f"{label}.frame_count must be int >= 1, got {frame_count!r}")
    return fps_q, int(frame_count)


def resolve_frame_index_exact(
    time_ms: Fraction | int | float | str,
    fps: Fraction | int | float | str,
    frame_count: int,
    *,
    loop: bool,
    hold: bool,
    start_offset_ms: Fraction | int | float | str = 0,
    clamp_when_not_loop: bool = False,
) -> int | None:
    """Exact half-open ``[k/fps, (k+1)/fps)`` frame index resolution using ``fractions.Fraction``.

    Returns ``None`` if before ``start_offset_ms`` or after expiry (when not looping and not holding).
    """
    t_q = to_exact_fraction(time_ms, field_name="time_ms", allow_zero=True, allow_negative=False)
    start_q = to_exact_fraction(start_offset_ms, field_name="start_offset_ms", allow_zero=True, allow_negative=False)
    fps_q, fc = _validate_fps_and_count(fps, frame_count)
    rel_ms = t_q - start_q
    if rel_ms < 0:
        return None
    raw_idx = math.floor((rel_ms * fps_q) / _THOUSAND)
    if hold or (clamp_when_not_loop and not loop):
        return min(raw_idx, fc - 1)
    if loop:
        return raw_idx % fc
    if raw_idx < fc:
        return raw_idx
    return None


def _resolve_event_time_q(
    ev: dict[str, Any],
    *,
    duration_q: Fraction,
    fps_q: Fraction | None = None,
    frame_count: int | None = None,
    allow_legacy_rounding: bool = True,
) -> Fraction:
    """Parse an event timestamp as exact Fraction and reject out-of-range/invalid values."""
    name = str(ev.get("name") or "").strip()
    if not name:
        raise FactoryError("INVALID_EVENT_TIMESTAMP", "Event marker name cannot be empty")
    if ev.get("time_ms_rational") is not None:
        t_q = to_exact_fraction(
            ev["time_ms_rational"],
            field_name=f"event.{name}.time_ms_rational",
            allow_zero=True,
            allow_negative=False,
            error_code="INVALID_EVENT_TIMESTAMP",
        )
    elif ev.get("time_ms") is not None:
        t_q = to_exact_fraction(
            ev["time_ms"],
            field_name=f"event.{name}.time_ms",
            allow_zero=True,
            allow_negative=False,
            error_code="INVALID_EVENT_TIMESTAMP",
        )
    else:
        raise FactoryError("INVALID_EVENT_TIMESTAMP", f"Event '{name}' missing time_ms")

    # Legacy round(..., 3) migration tolerance only when exact frame boundary is within 0.001ms
    if allow_legacy_rounding and fps_q is not None and isinstance(ev.get("frame"), int) and not isinstance(ev.get("frame"), bool):
        f_idx = int(ev["frame"])
        if frame_count is not None and 0 <= f_idx < frame_count:
            exact_f_ms = (Fraction(f_idx, 1) * _THOUSAND) / fps_q
            if abs(t_q - exact_f_ms) <= LEGACY_TIMESTAMP_ROUND_TOLERANCE_MS:
                t_q = exact_f_ms

    if t_q > duration_q + (LEGACY_TIMESTAMP_ROUND_TOLERANCE_MS if allow_legacy_rounding else Fraction(0, 1)):
        raise FactoryError(
            "INVALID_EVENT_TIMESTAMP",
            f"Event '{name}' time_ms={float(t_q):.6f} exceeds duration_ms={float(duration_q):.6f}",
        )
    if t_q > duration_q:
        t_q = duration_q
    return t_q


def build_exact_timeline_schedule(
    *,
    body_frame_count: int,
    body_fps: Any,
    body_loop: bool,
    body_hold: bool,
    vfx_layers: list[dict[str, Any]],
    event_markers: list[dict[str, Any]] | None = None,
    horizon_ms: Any = None,
    hold_tail_ms: Any = DEFAULT_HOLD_TAIL_MS,
    max_samples: int = MAX_TIMELINE_SAMPLES,
) -> dict[str, Any]:
    """Build exact rational boundary union covering body, all VFX instances, repeats, events & hold."""
    if isinstance(max_samples, bool) or not isinstance(max_samples, int) or max_samples < 1:
        raise FactoryError("INVALID_PLAYBACK_TIMING", f"max_samples must be int >= 1, got {max_samples!r}")

    body_fps_q, body_fc = _validate_fps_and_count(body_fps, body_frame_count, label="body")
    hold_tail_q = to_exact_fraction(hold_tail_ms, field_name="hold_tail_ms", allow_zero=True, allow_negative=False)
    body_dur_q = (Fraction(body_fc, 1) * _THOUSAND) / body_fps_q
    if body_dur_q > MAX_TIMELINE_DURATION_MS:
        raise FactoryError("INVALID_PLAYBACK_TIMING", f"body duration {float(body_dur_q)}ms exceeds cap")

    # Normalize each VFX layer instance independently (never collapsed by effect_id!)
    vfx_meta: list[dict[str, Any]] = []
    comp_dur_q = body_dur_q
    for idx, vl in enumerate(vfx_layers):
        eid = str(vl.get("effect_id") or "")
        inst_idx = int(vl.get("instance_index", idx))
        inst_id = str(vl.get("instance_id") or f"vfx_inst_{inst_idx:02d}:{eid}")
        v_frames_len = vl.get("frame_count")
        if v_frames_len is None and vl.get("frames") is not None:
            v_frames_len = len(vl["frames"])
        v_fps_q, v_fc = _validate_fps_and_count(vl.get("fps"), v_frames_len, label=inst_id)
        start_raw = vl.get("start_offset_ms") if vl.get("start_offset_ms") is not None else vl.get("start_ms", 0)
        start_q = to_exact_fraction(start_raw, field_name=f"{inst_id}.start_offset_ms", allow_zero=True, allow_negative=False)
        v_loop = bool(vl.get("loop", False))
        v_hold = bool(vl.get("hold", False))
        v_dur_q = (Fraction(v_fc, 1) * _THOUSAND) / v_fps_q
        v_end_q = start_q + v_dur_q
        if v_end_q > MAX_TIMELINE_DURATION_MS:
            raise FactoryError("INVALID_PLAYBACK_TIMING", f"{inst_id} end {float(v_end_q)}ms exceeds cap")
        if not v_loop and not v_hold and v_end_q > comp_dur_q:
            comp_dur_q = v_end_q
        elif v_hold and v_end_q > comp_dur_q:
            comp_dur_q = v_end_q
        vfx_meta.append(
            {
                "instance_index": inst_idx,
                "instance_id": inst_id,
                "effect_id": eid,
                "frame_count": v_fc,
                "fps_q": v_fps_q,
                "loop": v_loop,
                "hold": v_hold,
                "start_q": start_q,
                "duration_q": v_dur_q,
                "end_q": v_end_q,
                "layer_order": "behind"
                if str(vl.get("layer_order") if vl.get("layer_order") is not None else vl.get("layer", "front")).strip().lower()
                in _BEHIND_LAYER_NAMES
                else "front",
                "anchor": vl.get("anchor"),
            }
        )

    if horizon_ms is not None:
        h_q = to_exact_fraction(horizon_ms, field_name="horizon_ms", allow_zero=False, allow_negative=False)
        if h_q > MAX_TIMELINE_DURATION_MS:
            raise FactoryError("INVALID_PLAYBACK_TIMING", f"horizon_ms={float(h_q)} exceeds cap")
        effective_horizon_q = h_q
    else:
        effective_horizon_q = comp_dur_q

    def _add_ts(ts_set: set[Fraction], t_val: Fraction) -> None:
        ts_set.add(t_val)
        if len(ts_set) > max_samples:
            raise FactoryError(
                "INVALID_PLAYBACK_TIMING",
                f"Timeline sample count exceeds cap max_samples={max_samples} (unbounded loop or extreme fps/horizon)",
            )

    ts_set: set[Fraction] = set()
    _add_ts(ts_set, Fraction(0, 1))

    # Body exact boundaries (including loop repeats over finite horizon)
    body_step_q = _THOUSAND / body_fps_q
    if body_loop and not body_hold:
        max_k = math.ceil(effective_horizon_q / body_step_q)
        if max_k > max_samples + 1:
            raise FactoryError(
                "INVALID_PLAYBACK_TIMING",
                f"Body loop boundary count ({max_k}) exceeds max_samples={max_samples}",
            )
        for k in range(max_k):
            bt = Fraction(k, 1) * body_step_q
            if bt < effective_horizon_q:
                _add_ts(ts_set, bt)
    else:
        for k in range(body_fc):
            bt = Fraction(k, 1) * body_step_q
            if bt <= effective_horizon_q or k < body_fc:
                _add_ts(ts_set, bt)

    # VFX instance exact boundaries + activation/expiry + loop repeats
    for vm in vfx_meta:
        v_step_q = _THOUSAND / vm["fps_q"]
        s_q: Fraction = vm["start_q"]
        if 0 <= s_q <= effective_horizon_q:
            _add_ts(ts_set, s_q)
        if vm["loop"] and not vm["hold"]:
            if s_q < effective_horizon_q:
                active_span = effective_horizon_q - s_q
                max_vk = math.ceil(active_span / v_step_q)
                if max_vk > max_samples + 1:
                    raise FactoryError(
                        "INVALID_PLAYBACK_TIMING",
                        f"VFX instance '{vm['instance_id']}' loop boundary count ({max_vk}) exceeds max_samples={max_samples}",
                    )
                for k in range(max_vk):
                    vt = s_q + Fraction(k, 1) * v_step_q
                    if vt < effective_horizon_q:
                        _add_ts(ts_set, vt)
                # Compute expected indices reachable over [start, horizon)
                if active_span >= vm["duration_q"]:
                    vm["expected_indices"] = list(range(vm["frame_count"]))
                else:
                    vm["expected_indices"] = sorted({k % vm["frame_count"] for k in range(max_vk)})
            else:
                # Starts at or after horizon -> never plays; fail closed by expecting full cycle
                vm["expected_indices"] = list(range(vm["frame_count"]))
        else:
            for k in range(vm["frame_count"]):
                vt = s_q + Fraction(k, 1) * v_step_q
                if vt <= effective_horizon_q + hold_tail_q:
                    _add_ts(ts_set, vt)
            if not vm["hold"]:
                # Include exact expiry timestamp so deactivation is verified
                if vm["end_q"] <= effective_horizon_q:
                    _add_ts(ts_set, vm["end_q"])
            vm["expected_indices"] = list(range(vm["frame_count"]))

    # Event markers (best-effort parse; strict range errors caught in event verification)
    for ev in event_markers or []:
        if not isinstance(ev, dict):
            continue
        raw_t = ev.get("time_ms_rational") if ev.get("time_ms_rational") is not None else ev.get("time_ms")
        if raw_t is None:
            continue
        try:
            t_ev = _resolve_event_time_q(
                ev,
                duration_q=effective_horizon_q,
                fps_q=body_fps_q,
                frame_count=body_fc,
                allow_legacy_rounding=True,
            )
            if 0 <= t_ev <= effective_horizon_q:
                _add_ts(ts_set, t_ev)
        except FactoryError:
            pass

    # Final hold check
    if body_hold or not body_loop:
        _add_ts(ts_set, effective_horizon_q)
        if hold_tail_q > 0:
            _add_ts(ts_set, effective_horizon_q + hold_tail_q)

    timestamps_q = sorted(ts_set)
    body_expected = list(range(body_fc))
    return {
        "timebase_unit": TIMEBASE_UNIT,
        "timestamps_q": timestamps_q,
        "timestamps_ms_exact": [format_fraction(t) for t in timestamps_q],
        "timestamps_ms": [round(float(t), 6) for t in timestamps_q],
        "body_fps_q": body_fps_q,
        "body_duration_ms_q": body_dur_q,
        "composite_duration_ms_q": comp_dur_q,
        "horizon_ms_q": effective_horizon_q,
        "body_expected_indices": body_expected,
        "vfx_instances": vfx_meta,
    }


def _coverage_entry(expected: list[int], visited_seq: list[int]) -> dict[str, Any]:
    exp_set = sorted(set(int(i) for i in expected))
    vis_counter = Counter(int(i) for i in visited_seq)
    vis_set = sorted(vis_counter.keys())
    missing = sorted(set(exp_set) - set(vis_set))
    unexpected = sorted(set(vis_set) - set(exp_set))
    return {
        "expected": exp_set,
        "visited": vis_set,
        "missing": missing,
        "unexpected": unexpected,
        "expected_count": len(exp_set),
        "visited_count": len(vis_set),
        "sample_visits_total": len(visited_seq),
        "duplicate_visits": sum(max(0, c - 1) for c in vis_counter.values()),
        "visit_counts": {str(k): int(vis_counter[k]) for k in vis_set},
        "ok": (len(missing) == 0 and len(unexpected) == 0 and len(exp_set) > 0),
    }


def evaluate_source_frame_coverage(
    *,
    body_frame_count: int,
    body_expected_indices: list[int],
    body_visited_sequence: list[int],
    vfx_instances: list[dict[str, Any]],
) -> dict[str, Any]:
    """Verify independent source-frame index coverage for body + EVERY distinct VFX layer instance.

    Fails closed even if ``len(body_visited_sequence) >= body_frame_count`` when any required
    source frame index is missing due to duplicates (e.g. ``[0, 0, 2, 3, 3, 5]``).
    """
    body_cov = _coverage_entry(body_expected_indices, body_visited_sequence)
    if body_frame_count < 1:
        body_cov["ok"] = False

    vfx_cov_list: list[dict[str, Any]] = []
    blockers: list[dict[str, str]] = []
    if not body_cov["ok"]:
        blockers.append(
            {
                "code": "BODY_FRAME_COVERAGE_INCOMPLETE",
                "section": "coverage",
                "message": (
                    f"Body source-frame coverage incomplete: visited={body_cov['visited']} "
                    f"expected={body_cov['expected']} missing={body_cov['missing']} "
                    f"unexpected={body_cov['unexpected']}"
                ),
            }
        )

    for inst in vfx_instances:
        cov = _coverage_entry(inst["expected_indices"], inst.get("visited_sequence") or [])
        rec = {
            "instance_index": int(inst["instance_index"]),
            "instance_id": str(inst["instance_id"]),
            "effect_id": str(inst["effect_id"]),
            **cov,
        }
        vfx_cov_list.append(rec)
        if not cov["ok"]:
            blockers.append(
                {
                    "code": "VFX_FRAME_COVERAGE_INCOMPLETE",
                    "section": "coverage",
                    "message": (
                        f"VFX instance '{rec['instance_id']}' coverage incomplete: "
                        f"visited={cov['visited']} expected={cov['expected']} "
                        f"missing={cov['missing']} unexpected={cov['unexpected']}"
                    ),
                }
            )

    return {
        "ok": len(blockers) == 0,
        "body": body_cov,
        "vfx_instances": vfx_cov_list,
        "blocker_codes": sorted({b["code"] for b in blockers}),
        "blockers": blockers,
    }


def verify_event_marker_crossings_exact(
    event_markers: list[dict[str, Any]],
    *,
    duration_ms: Fraction | int | float | str,
    fps: Fraction | int | float | str | None = None,
    frame_count: int | None = None,
    speeds: tuple[Any, ...] = (Fraction(1, 2), Fraction(1, 1), Fraction(2, 1)),
    irregular_dts_ms: tuple[Any, ...] | None = None,
) -> dict[str, Any]:
    """Exact rational visual marker crossing verifier (0.5x/1x/2x + irregular dt + long dt + replay reset)."""
    clip_dur_q = to_exact_fraction(duration_ms, field_name="duration_ms", allow_zero=True, allow_negative=False)
    fps_q = to_exact_fraction(fps, field_name="fps", allow_zero=False, allow_negative=False) if fps is not None else None
    valid_markers: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []

    for idx, ev in enumerate(event_markers):
        if not isinstance(ev, dict):
            errors.append({"code": "INVALID_EVENT_TIMESTAMP", "message": f"event_markers[{idx}] must be an object"})
            continue
        name = str(ev.get("name") or "").strip()
        raw_frame = ev.get("frame", 0)
        if isinstance(raw_frame, bool) or not isinstance(raw_frame, int) or raw_frame < 0:
            errors.append({"code": "INVALID_EVENT_INDEX", "message": f"event '{name}' frame must be int >= 0"})
            continue
        if frame_count is not None and raw_frame >= frame_count:
            errors.append(
                {
                    "code": "INVALID_EVENT_INDEX",
                    "message": f"event '{name}' frame={raw_frame} out of range 0..{frame_count - 1}",
                }
            )
            continue
        try:
            t_ev_q = _resolve_event_time_q(
                ev,
                duration_q=clip_dur_q,
                fps_q=fps_q,
                frame_count=frame_count,
                allow_legacy_rounding=True,
            )
        except FactoryError as exc:
            errors.append({"code": exc.code, "message": exc.message})
            continue
        valid_markers.append(
            {
                "marker_index": idx,
                "name": name,
                "frame": int(raw_frame),
                "time_ms_q": t_ev_q,
                "category": "visual_only",
                "authoritative_damage": False,
            }
        )

    expected_keys = sorted(m["marker_index"] for m in valid_markers)

    def _run_dt_sequence(dt_seq_gen: list[Fraction]) -> list[int]:
        fired: set[int] = set()
        crossed: list[int] = []
        t_prev = Fraction(-1, 1)
        t_curr = Fraction(0, 1)
        overshoot_end = clip_dur_q + Fraction(200, 1)
        idx_dt = 0
        while True:
            t_eff = min(t_curr, clip_dur_q)
            for m in valid_markers:
                mi = m["marker_index"]
                if mi not in fired and t_prev < m["time_ms_q"] <= t_eff:
                    fired.add(mi)
                    crossed.append(mi)
            if t_curr >= overshoot_end:
                break
            dt = dt_seq_gen[idx_dt] if idx_dt < len(dt_seq_gen) else dt_seq_gen[-1]
            idx_dt += 1
            if dt <= 0:
                raise FactoryError("INVALID_PLAYBACK_TIMING", f"Simulation dt must be > 0, got {dt}")
            t_prev = t_curr
            t_curr = t_curr + dt
            if idx_dt > MAX_TIMELINE_SAMPLES * 4:
                raise FactoryError("INVALID_PLAYBACK_TIMING", "Event simulation exceeded safety step limit")
        return crossed

    tick_q = Fraction(1000, 60)
    speed_report: dict[str, Any] = {}
    dt_stress_report: dict[str, Any] = {}
    events_checked = 0

    scenarios: list[tuple[str, list[Fraction], bool]] = []
    for spd in speeds:
        sq = to_exact_fraction(spd, field_name="speed", allow_zero=False, allow_negative=False)
        scenarios.append((f"{float(sq):g}x", [tick_q * sq], True))
    irr_seq = (
        tuple(to_exact_fraction(d, field_name="irregular_dt", allow_zero=False, allow_negative=False) for d in irregular_dts_ms)
        if irregular_dts_ms is not None
        else _DEFAULT_IRREGULAR_DTS_MS
    )
    scenarios.append(("irregular_dt", list(irr_seq), False))
    scenarios.append(("long_dt_spike", [clip_dur_q + Fraction(500, 1)], False))

    for sc_name, dt_list, is_speed in scenarios:
        pass1 = _run_dt_sequence(dt_list)
        pass2 = _run_dt_sequence(dt_list)  # Replay reset
        ok_sc = (
            sorted(pass1) == expected_keys
            and len(pass1) == len(valid_markers)
            and sorted(pass2) == expected_keys
            and len(pass2) == len(valid_markers)
        )
        entry = {
            "ok": ok_sc,
            "pass1_count": len(pass1),
            "pass2_count": len(pass2),
            "expected_count": len(valid_markers),
        }
        if is_speed:
            speed_report[sc_name] = entry
            events_checked += len(valid_markers)
        else:
            dt_stress_report[sc_name] = entry
        if not ok_sc:
            errors.append(
                {
                    "code": "EVENT_CROSSING_MISMATCH",
                    "message": f"Event crossing mismatch at {sc_name}: pass1={len(pass1)} pass2={len(pass2)} expected={len(valid_markers)}",
                }
            )

    return {
        "ok": not errors,
        "events_checked": events_checked,
        "speeds": speed_report,
        "dt_stress": dt_stress_report,
        "markers": [
            {
                "name": m["name"],
                "frame": m["frame"],
                "time_ms": round(float(m["time_ms_q"]), 6),
                "time_ms_rational": format_fraction(m["time_ms_q"]),
                "category": "visual_only",
                "authoritative_damage": False,
            }
            for m in valid_markers
        ],
        "errors": errors,
    }


# ---------------------------------------------------------------------------
# B02: Boss Phase Ownership Resolver (Zero Silent Fallback)
# ---------------------------------------------------------------------------


def is_cross_phase_or_base_ref(
    ref: str,
    *,
    target_phase_id: str | None = None,
    skill_id: str | None = None,
) -> tuple[bool, str | None]:
    """Detect phase_1/base fallback OR cross-phase clip leak.

    Returns ``(is_violation, blocker_code)`` where blocker_code is either
    ``PHASE_FALLBACK_TO_PHASE1`` or ``PHASE_OWNERSHIP_VIOLATION``.
    """
    low = ref.strip().lower().replace("\\", "/")
    tgt = target_phase_id.strip().lower() if target_phase_id else None
    is_non_base_tgt = bool(tgt and tgt != "phase_1")

    if is_non_base_tgt:
        if low.startswith("character/manifest.json#"):
            return True, "PHASE_FALLBACK_TO_PHASE1"
        if low.startswith("phases/phase_1/") or "/phase_1/" in low:
            return True, "PHASE_FALLBACK_TO_PHASE1"
        if re.search(r"(^|/)skills/media/[^/]+/body(/|$)", low):
            return True, "PHASE_FALLBACK_TO_PHASE1"

    m_ph = re.search(r"(^|/)phases/([^/]+)/", low)
    if m_ph and tgt:
        ref_pid = m_ph.group(2)
        if ref_pid != "media" and ref_pid != tgt:
            code = "PHASE_FALLBACK_TO_PHASE1" if (is_non_base_tgt and ref_pid == "phase_1") else "PHASE_OWNERSHIP_VIOLATION"
            return True, code

    m_skp = re.search(r"(^|/)skills/media/([^/]+)/phases/([^/]+)/", low)
    if m_skp and tgt:
        ref_sid, ref_pid = m_skp.group(2), m_skp.group(3)
        if ref_pid != tgt:
            code = "PHASE_FALLBACK_TO_PHASE1" if (is_non_base_tgt and ref_pid == "phase_1") else "PHASE_OWNERSHIP_VIOLATION"
            return True, code
        if skill_id and ref_sid != skill_id.strip().lower():
            return True, "PHASE_OWNERSHIP_VIOLATION"

    return False, None


def check_phase_clip_ownership(
    *,
    phase_id: str,
    is_base_phase: bool,
    clip_kind: str,
    clip_name: str,
    ref_path: str,
    atlas_manifest: dict[str, Any] | None = None,
    skill_id: str | None = None,
    require_runtime_namespace: bool = True,
) -> list[dict[str, str]]:
    """Validate namespace + semantic owner metadata + target identity for a single phase clip."""
    issues: list[dict[str, str]] = []
    if not isinstance(ref_path, str) or not ref_path.strip():
        issues.append(
            {
                "code": "PHASE_OWNERSHIP_VIOLATION",
                "section": "phases",
                "message": f"Phase '{phase_id}' {clip_kind}:{clip_name} has empty ref path",
            }
        )
        return issues

    ref_s = ref_path.strip().replace("\\", "/")
    if _AUTHORING_PATH_RE.search(ref_s) and require_runtime_namespace:
        issues.append(
            {
                "code": "AUTHORING_REF_IN_RUNTIME",
                "section": "phases",
                "message": f"Phase '{phase_id}' {clip_kind}:{clip_name} leaks authoring path: {ref_s}",
            }
        )

    is_bad, bad_code = is_cross_phase_or_base_ref(ref_s, target_phase_id=phase_id, skill_id=skill_id)
    if is_bad and bad_code:
        issues.append(
            {
                "code": bad_code,
                "section": "phases",
                "message": f"Phase '{phase_id}' {clip_kind}:{clip_name} references wrong owner clip: {ref_s}",
            }
        )
        return issues

    if require_runtime_namespace:
        low = ref_s.lower()
        if clip_kind == "skill_override" and skill_id:
            allowed_prefixes = (
                f"phases/{phase_id.lower()}/",
                f"skills/media/{skill_id.lower()}/phases/{phase_id.lower()}/",
            )
            if is_base_phase and low.startswith("character/manifest.json#"):
                allowed_prefixes = ("character/manifest.json#", *allowed_prefixes)
            if not any(low.startswith(pref) for pref in allowed_prefixes):
                issues.append(
                    {
                        "code": "PHASE_OWNERSHIP_VIOLATION",
                        "section": "phases",
                        "message": f"Phase '{phase_id}' skill override '{skill_id}' outside owner namespace: {ref_s}",
                    }
                )
        elif not (is_base_phase and low.startswith("character/manifest.json#")):
            expected_pref = f"phases/{phase_id.lower()}/"
            if not low.startswith(expected_pref):
                issues.append(
                    {
                        "code": "PHASE_OWNERSHIP_VIOLATION",
                        "section": "phases",
                        "message": f"Phase '{phase_id}' {clip_kind}:{clip_name} must live under '{expected_pref}', got '{ref_s}'",
                    }
                )
            elif clip_kind == "combat_clip" and clip_name:
                expected_combat_pref = f"phases/{phase_id.lower()}/combat/{clip_name.lower()}/"
                if not low.startswith(expected_combat_pref):
                    issues.append(
                        {
                            "code": "PHASE_OWNERSHIP_VIOLATION",
                            "section": "phases",
                            "message": (
                                f"Phase '{phase_id}' combat_clip:{clip_name} must live under "
                                f"'{expected_combat_pref}', got '{ref_s}' (cross-state alias forbidden)"
                            ),
                        }
                    )

    # Semantic owner metadata check on atlas manifest
    if isinstance(atlas_manifest, dict):
        for owner_key in ("owner_phase_id", "phase_id"):
            if owner_key in atlas_manifest and atlas_manifest[owner_key] is not None:
                owner_val = str(atlas_manifest[owner_key]).strip()
                if owner_val != phase_id:
                    code = "PHASE_FALLBACK_TO_PHASE1" if (not is_base_phase and owner_val in ("phase_1", "base", "")) else "PHASE_OWNERSHIP_VIOLATION"
                    issues.append(
                        {
                            "code": code,
                            "section": "phases",
                            "message": (
                                f"Phase '{phase_id}' {clip_kind}:{clip_name} atlas {owner_key}='{owner_val}' "
                                f"does not match target phase '{phase_id}'"
                            ),
                        }
                    )
        sheet_id = str(atlas_manifest.get("sheet_id") or "").strip().lower()
        if sheet_id:
            if not is_base_phase and sheet_id.startswith("phase_1_"):
                issues.append(
                    {
                        "code": "PHASE_FALLBACK_TO_PHASE1",
                        "section": "phases",
                        "message": f"Phase '{phase_id}' {clip_kind}:{clip_name} atlas sheet_id='{sheet_id}' belongs to phase_1",
                    }
                )
            else:
                m_sid = re.match(r"^(phase_[a-z0-9]+)_", sheet_id)
                if m_sid and m_sid.group(1) != phase_id.lower():
                    issues.append(
                        {
                            "code": "PHASE_OWNERSHIP_VIOLATION",
                            "section": "phases",
                            "message": f"Phase '{phase_id}' {clip_kind}:{clip_name} atlas sheet_id='{sheet_id}' belongs to '{m_sid.group(1)}'",
                        }
                    )
    return issues


def resolve_phase_ownership(
    phases_map: dict[str, Any],
    *,
    target_phase_id: str,
    phase_rec: dict[str, Any] | None = None,
    atlas_manifests: dict[str, dict[str, Any]] | None = None,
    skill_set: dict[str, Any] | None = None,
    phase_order: list[str] | None = None,
    require_runtime_namespace: bool = True,
) -> dict[str, Any]:
    """Strict shared boss phase ownership resolver (explicit phase_id, order, ALL clips, skill overrides & aliases)."""
    issues: list[dict[str, str]] = []
    if not isinstance(target_phase_id, str) or not is_valid_snake_case(target_phase_id):
        issues.append({"code": "PHASE_OWNERSHIP_VIOLATION", "section": "phases", "message": f"Invalid target phase_id: {target_phase_id!r}"})
        return {"ok": False, "phase_id": target_phase_id, "order": None, "is_base_phase": False, "issues": issues}

    rec = phase_rec if phase_rec is not None else phases_map.get(target_phase_id)
    if not isinstance(rec, dict):
        issues.append({"code": "PHASE_OWNERSHIP_VIOLATION", "section": "phases", "message": f"Phase '{target_phase_id}' missing from phase manifest"})
        return {"ok": False, "phase_id": target_phase_id, "order": None, "is_base_phase": False, "issues": issues}

    declared_pid = rec.get("phase_id")
    if not isinstance(declared_pid, str) or declared_pid != target_phase_id:
        issues.append(
            {
                "code": "PHASE_OWNERSHIP_VIOLATION",
                "section": "phases",
                "message": f"Phase key '{target_phase_id}' disagrees with phase_id={declared_pid!r}",
            }
        )

    order = rec.get("order")
    if isinstance(order, bool) or not isinstance(order, int) or order < 0:
        issues.append(
            {
                "code": "PHASE_OWNERSHIP_VIOLATION",
                "section": "phases",
                "message": f"Phase '{target_phase_id}' missing or invalid explicit integer order={order!r} (implicit order=0 forbidden)",
            }
        )
        return {"ok": False, "phase_id": target_phase_id, "order": None, "is_base_phase": False, "issues": issues}

    # Check duplicate order values (both order=0 and any non-zero order!)
    order_owners: dict[int, list[str]] = {}
    for pid, p in phases_map.items():
        if isinstance(p, dict) and isinstance(p.get("order"), int) and not isinstance(p.get("order"), bool) and p.get("order") >= 0:
            order_owners.setdefault(int(p["order"]), []).append(pid)
    if len(order_owners.get(order, [])) > 1:
        issues.append(
            {
                "code": "PHASE_OWNERSHIP_VIOLATION",
                "section": "phases",
                "message": f"Multiple phases share duplicate order={order}: {sorted(order_owners[order])}",
            }
        )
    if isinstance(phase_order, list) and phase_order:
        valid_order_map = {
            pid: int(p["order"])
            for pid, p in phases_map.items()
            if isinstance(p, dict) and isinstance(p.get("order"), int) and not isinstance(p.get("order"), bool) and p.get("order") >= 0
        }
        expected_seq = [pid for pid, _ord in sorted(valid_order_map.items(), key=lambda kv: (kv[1], kv[0]))]
        present_seq = [str(pid) for pid in phase_order if str(pid) in valid_order_map]
        if present_seq != expected_seq or len(present_seq) != len(set(present_seq)):
            issues.append(
                {
                    "code": "PHASE_OWNERSHIP_VIOLATION",
                    "section": "phases",
                    "message": f"phase_order={phase_order} disagrees with ascending order sequence {expected_seq}",
                }
            )
    if target_phase_id != "phase_1" and order == 0 and "phase_1" in phases_map:
        issues.append(
            {
                "code": "PHASE_OWNERSHIP_VIOLATION",
                "section": "phases",
                "message": f"Phase '{target_phase_id}' cannot claim base order=0 when 'phase_1' exists",
            }
        )
    if target_phase_id == "phase_1" and order != 0:
        issues.append(
            {
                "code": "PHASE_OWNERSHIP_VIOLATION",
                "section": "phases",
                "message": f"Base 'phase_1' must have order=0, got {order}",
            }
        )

    is_base = (order == 0) and (target_phase_id == "phase_1" or "phase_1" not in phases_map)
    am_map = atlas_manifests or {}

    # Check appearance & transition refs
    for ref_key, kind in (
        ("normalized_appearance_path", "appearance"),
        ("phase_appearance_ref", "appearance"),
        ("normalized_transition_path", "transition"),
        ("transition_animation_ref", "transition"),
    ):
        rv = rec.get(ref_key)
        if isinstance(rv, str) and rv.strip():
            issues.extend(
                check_phase_clip_ownership(
                    phase_id=target_phase_id,
                    is_base_phase=is_base,
                    clip_kind=kind,
                    clip_name=ref_key,
                    ref_path=rv,
                    atlas_manifest=am_map.get(rv.strip()),
                    require_runtime_namespace=require_runtime_namespace,
                )
            )

    # Check ALL combat_clips (including idle, attack, cast, ultimate, hit, defeat, and any custom key!)
    clips = rec.get("combat_clips") if isinstance(rec.get("combat_clips"), dict) else {}
    for st_name in sorted(clips.keys()):
        ce = clips[st_name]
        if not isinstance(ce, dict):
            issues.append(
                {
                    "code": "PHASE_OWNERSHIP_VIOLATION",
                    "section": "phases",
                    "message": f"Phase '{target_phase_id}' combat_clips.{st_name} must be an object",
                }
            )
            continue
        if "owner_phase_id" in ce and ce["owner_phase_id"] is not None and str(ce["owner_phase_id"]) != target_phase_id:
            code = "PHASE_FALLBACK_TO_PHASE1" if (not is_base and str(ce["owner_phase_id"]) == "phase_1") else "PHASE_OWNERSHIP_VIOLATION"
            issues.append(
                {
                    "code": code,
                    "section": "phases",
                    "message": f"Phase '{target_phase_id}' combat_clips.{st_name}.owner_phase_id='{ce['owner_phase_id']}' mismatch",
                }
            )
        for ck in ("atlas_manifest_path", "atlas_path"):
            cv = ce.get(ck)
            if isinstance(cv, str) and cv.strip():
                issues.extend(
                    check_phase_clip_ownership(
                        phase_id=target_phase_id,
                        is_base_phase=is_base,
                        clip_kind="combat_clip",
                        clip_name=st_name,
                        ref_path=cv,
                        atlas_manifest=am_map.get(cv.strip()),
                        require_runtime_namespace=require_runtime_namespace,
                    )
                )

    # Check skill phase_body_clips / phase_clip_map & aliases
    if isinstance(skill_set, dict):
        skills_map = skill_set.get("skills") or {}
        phase_skills = set(rec.get("active_skill_ids") or []) | set(rec.get("common_skill_ids") or [])
        for sid, srec in sorted(skills_map.items()):
            if not isinstance(srec, dict):
                continue
            declared_in_phase = (sid in phase_skills) or (target_phase_id in (srec.get("phase_ids") or []))
            if not declared_in_phase:
                continue
            c_refs = srec.get("clip_refs") or {}
            pbc_cand = c_refs.get("phase_body_clips") or c_refs.get("phase_clip_map") or srec.get("phase_clip_map")
            if isinstance(pbc_cand, dict) and target_phase_id in pbc_cand:
                pref = pbc_cand[target_phase_id]
                if isinstance(pref, str) and pref.strip():
                    issues.extend(
                        check_phase_clip_ownership(
                            phase_id=target_phase_id,
                            is_base_phase=is_base,
                            clip_kind="skill_override",
                            clip_name=sid,
                            ref_path=pref,
                            atlas_manifest=am_map.get(pref.strip()),
                            skill_id=sid,
                            require_runtime_namespace=require_runtime_namespace,
                        )
                    )
            for alias_id in srec.get("aliases") or []:
                if alias_id in skills_map:
                    issues.append(
                        {
                            "code": "PHASE_OWNERSHIP_VIOLATION",
                            "section": "phases",
                            "message": f"Skill '{sid}' alias '{alias_id}' collides with registered skill key in phase '{target_phase_id}'",
                        }
                    )

    unique = sorted({(b["code"], b["section"], b["message"]) for b in issues})
    issue_list = [{"code": c, "section": s, "message": m} for c, s, m in unique]
    return {
        "ok": len(issue_list) == 0,
        "phase_id": target_phase_id,
        "order": order,
        "is_base_phase": is_base,
        "issues": issue_list,
    }


# ---------------------------------------------------------------------------
# B03: Canonical Body Scale, Pivot & Foot Baseline (Non-Destructive)
# ---------------------------------------------------------------------------


def measure_clip_body_landmarks(
    frames: list[Image.Image],
    *,
    alpha_threshold: int = 128,
) -> dict[str, Any]:
    """Extract physical alpha body landmarks (bbox, median height/width, foot baseline) across frames."""
    if not frames:
        raise FactoryError("INVALID_TRANSFORM_CONTRACT", "Cannot measure landmarks on empty frame list")
    heights: list[int] = []
    widths: list[int] = []
    bottoms: list[int] = []
    tops: list[int] = []
    lefts: list[int] = []
    rights: list[int] = []
    center_xs: list[float] = []
    native_w, native_h = int(frames[0].width), int(frames[0].height)

    for fr in frames:
        arr = np.array(fr.convert("RGBA"), dtype=np.uint8)
        fg = arr[:, :, 3] >= alpha_threshold
        if not np.any(fg):
            fg = arr[:, :, 3] > 0
        if not np.any(fg):
            continue
        ys, xs = np.where(fg)
        x0, x1 = int(xs.min()), int(xs.max()) + 1
        y0, y1 = int(ys.min()), int(ys.max()) + 1
        lefts.append(x0)
        rights.append(x1)
        tops.append(y0)
        bottoms.append(y1)
        widths.append(x1 - x0)
        heights.append(y1 - y0)
        center_xs.append(0.5 * (x0 + x1))

    if not heights:
        raise FactoryError("INVALID_TRANSFORM_CONTRACT", "All frames are completely transparent; cannot derive body landmarks")

    med_x0 = int(round(float(np.median(lefts))))
    med_x1 = int(round(float(np.median(rights))))
    med_y0 = int(round(float(np.median(tops))))
    med_y1 = int(round(float(np.median(bottoms))))
    return {
        "native_size": [native_w, native_h],
        "landmark_bbox": [med_x0, med_y0, med_x1, med_y1],
        "union_bbox": [min(lefts), min(tops), max(rights), max(bottoms)],
        "median_width": float(np.median(widths)),
        "median_height": float(np.median(heights)),
        "median_top_y": float(np.median(tops)),
        "median_foot_y": float(np.median(bottoms)),
        "median_center_x": float(np.median(center_xs)),
        "measured_frame_count": len(heights),
    }


def _validate_positive_finite(value: Any, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise FactoryError("INVALID_TRANSFORM_CONTRACT", f"{field_name} must be a positive finite number, got {value!r}")
    f = float(value)
    if not math.isfinite(f) or f <= 0.0:
        raise FactoryError("INVALID_TRANSFORM_CONTRACT", f"{field_name} must be finite and > 0, got {value!r}")
    return f


def _validate_finite_pair(value: Any, field_name: str) -> tuple[float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise FactoryError("INVALID_TRANSFORM_CONTRACT", f"{field_name} must be a 2-element numeric pair")
    vals: list[float] = []
    for i, item in enumerate(value):
        if isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(float(item)):
            raise FactoryError("INVALID_TRANSFORM_CONTRACT", f"{field_name}[{i}] must be finite number, got {item!r}")
        vals.append(float(item))
    return vals[0], vals[1]


def compute_body_transform(
    *,
    frames: list[Image.Image],
    source_pivot: tuple[float, float] | list[float] | None = None,
    reference_frames: list[Image.Image] | None = None,
    reference_landmark_height: float | None = None,
    reference_foot_baseline_y: float | None = None,
    reference_cell: tuple[int, int] | list[int] | None = None,
    facing: str = "right",
    scale_policy: str | None = None,
    intentional_scale_factor: float = 1.0,
    uniform_scale_override: float | None = None,
    is_defeat: bool = False,
) -> dict[str, Any]:
    """Compute non-destructive ``body_transform`` metadata from real alpha silhouette landmarks.

    Never alters native PNG frames or their RGBA crop hashes.
    """
    eff_facing = str(facing or "right").strip().lower()
    if eff_facing not in SUPPORTED_FACINGS:
        raise FactoryError("INVALID_TRANSFORM_CONTRACT", f"facing must be one of {SUPPORTED_FACINGS}, got {facing!r}")
    intent_factor = _validate_positive_finite(intentional_scale_factor, "intentional_scale_factor")

    lm = measure_clip_body_landmarks(frames)
    nw, nh = int(lm["native_size"][0]), int(lm["native_size"][1])
    meas_h = float(lm["median_height"])

    ref_h: float
    if reference_landmark_height is not None:
        ref_h = _validate_positive_finite(reference_landmark_height, "reference_landmark_height")
    elif reference_frames:
        ref_lm = measure_clip_body_landmarks(reference_frames)
        ref_h = float(ref_lm["median_height"])
        if reference_foot_baseline_y is None:
            reference_foot_baseline_y = float(ref_lm["median_foot_y"])
    else:
        ref_h = meas_h

    if uniform_scale_override is not None:
        u_scale = _validate_positive_finite(uniform_scale_override, "uniform_scale_override") * intent_factor
        eff_policy = scale_policy or "inherited_standing_phase_scale"
        cal_status = "inherited_standing_scale"
    elif is_defeat and reference_cell is not None:
        ref_ch = _validate_positive_finite(reference_cell[1], "reference_cell.height")
        u_scale = (ref_ch / float(nh)) * intent_factor
        eff_policy = scale_policy or "defeat_cell_proportional"
        cal_status = "inherited_standing_scale"
    elif abs(meas_h - ref_h) <= 0.5 and abs(intent_factor - 1.0) <= 1e-6:
        u_scale = 1.0
        eff_policy = scale_policy or "reference_native"
        cal_status = "reference_native"
    else:
        u_scale = (ref_h / meas_h) * intent_factor
        eff_policy = scale_policy or "match_reference_landmark_height"
        cal_status = "calibrated"

    u_scale = _validate_positive_finite(u_scale, "uniform_scale")
    u_scale_canon = round(u_scale, 6)
    mcx = round(float(lm["median_center_x"]), 3)
    mfy = round(float(lm["median_foot_y"]), 3)
    lw = max(1, int(round(nw * u_scale_canon)))
    lh = max(1, int(round(nh * u_scale_canon)))

    # Source pivot defaults to bottom-center of physical body if absent
    if source_pivot is not None:
        spx, spy = _validate_finite_pair(source_pivot, "source_pivot")
    else:
        spx, spy = float(lm["median_center_x"]), float(lm["median_foot_y"])

    # Logical pivot is anchored to the canonical rounded physical median center & foot baseline
    lpx = int(round(mcx * u_scale_canon))
    lpy = int(round(mfy * u_scale_canon))
    foot_baseline_y = int(round(reference_foot_baseline_y)) if reference_foot_baseline_y is not None else lpy

    # Check resulting transformed landmark height vs target reference height * intent_factor
    scaled_h = meas_h * u_scale_canon
    target_h = ref_h * intent_factor
    rel_err = abs(scaled_h - target_h) / max(1e-6, target_h)
    if not is_defeat and cal_status == "calibrated" and rel_err > 0.05:
        raise FactoryError(
            "INVALID_TRANSFORM_CONTRACT",
            f"Calibrated landmark height {scaled_h:.2f} deviates >5% from target {target_h:.2f}",
        )

    return {
        "native_size": [nw, nh],
        "logical_size": [lw, lh],
        "landmark_bbox": [int(v) for v in lm["landmark_bbox"]],
        "median_center_x": mcx,
        "median_foot_y": mfy,
        "reference_landmark_height": round(ref_h, 3),
        "measured_landmark_height": round(meas_h, 3),
        "uniform_scale": u_scale_canon,
        "intentional_scale_factor": round(intent_factor, 6),
        "source_pivot": [round(spx, 3), round(spy, 3)],
        "logical_pivot": [lpx, lpy],
        "foot_baseline_y": foot_baseline_y,
        "facing": eff_facing,
        "scale_policy": eff_policy,
        "calibration_status": cal_status,
    }


def _validate_strict_int(value: Any, field_name: str, *, minimum: int | None = None, error_code: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise FactoryError(error_code, f"{field_name} must be an integer, got {value!r}")
    if minimum is not None and value < minimum:
        raise FactoryError(error_code, f"{field_name} must be >= {minimum}, got {value!r}")
    return int(value)


def _validate_strict_number(
    value: Any,
    field_name: str,
    *,
    allow_zero: bool = True,
    allow_negative: bool = False,
    error_code: str = "INVALID_PLAYBACK_TIMING",
) -> Fraction:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise FactoryError(error_code, f"{field_name} must be a finite number, got {value!r}")
    if isinstance(value, float) and not math.isfinite(value):
        raise FactoryError(error_code, f"{field_name} must be finite, got {value!r}")
    return to_exact_fraction(
        value,
        field_name=field_name,
        allow_zero=allow_zero,
        allow_negative=allow_negative,
        error_code=error_code,
    )


def _validate_strict_rational_str(
    value: Any,
    field_name: str,
    *,
    allow_zero: bool = True,
    allow_negative: bool = False,
    error_code: str = "INVALID_PLAYBACK_TIMING",
) -> Fraction:
    if not isinstance(value, str) or not value.strip() or "/" not in value:
        raise FactoryError(error_code, f"{field_name} must be a rational 'num/den' string, got {value!r}")
    return to_exact_fraction(
        value,
        field_name=field_name,
        allow_zero=allow_zero,
        allow_negative=allow_negative,
        error_code=error_code,
    )


_REQUIRED_BODY_TRANSFORM_FIELDS: tuple[str, ...] = (
    "native_size",
    "logical_size",
    "landmark_bbox",
    "median_center_x",
    "median_foot_y",
    "reference_landmark_height",
    "measured_landmark_height",
    "uniform_scale",
    "intentional_scale_factor",
    "source_pivot",
    "logical_pivot",
    "foot_baseline_y",
    "facing",
    "scale_policy",
    "calibration_status",
)


def validate_body_transform(
    declared: Any,
    *,
    expected: dict[str, Any] | None = None,
    scope_label: str = "body_transform",
) -> list[dict[str, str]]:
    """Fail-closed structural + semantic validator for declared ``body_transform`` contracts.

    Validates required fields, strict types (rejecting bool-as-int / NaN / Inf / <=0 scales),
    internal geometric invariants, and exact agreement against an independently derived oracle
    when ``expected`` is provided. NEVER repairs or substitutes the declared object.
    """
    issues: list[dict[str, str]] = []
    if declared is None:
        return [{"code": "BODY_TRANSFORM_MISSING", "section": "transform", "message": f"{scope_label}: body_transform is missing"}]
    if not isinstance(declared, dict) or not declared:
        return [
            {
                "code": "INVALID_TRANSFORM_CONTRACT",
                "section": "transform",
                "message": f"{scope_label}: body_transform must be a non-empty object",
            }
        ]

    missing_fields = [k for k in _REQUIRED_BODY_TRANSFORM_FIELDS if k not in declared or declared[k] is None]
    if missing_fields:
        issues.append(
            {
                "code": "INVALID_TRANSFORM_CONTRACT",
                "section": "transform",
                "message": f"{scope_label}: body_transform missing required fields {missing_fields}",
            }
        )
        return issues

    def _check_int_pair(val: Any, name: str, *, min_val: int | None = None) -> tuple[int, int] | None:
        if not isinstance(val, (list, tuple)) or len(val) != 2:
            issues.append({"code": "INVALID_TRANSFORM_CONTRACT", "section": "transform", "message": f"{scope_label}.{name} must be a 2-int array"})
            return None
        try:
            a = _validate_strict_int(val[0], f"{scope_label}.{name}[0]", minimum=min_val, error_code="INVALID_TRANSFORM_CONTRACT")
            b = _validate_strict_int(val[1], f"{scope_label}.{name}[1]", minimum=min_val, error_code="INVALID_TRANSFORM_CONTRACT")
            return a, b
        except FactoryError as exc:
            issues.append({"code": exc.code, "section": "transform", "message": exc.message})
            return None

    ns = _check_int_pair(declared["native_size"], "native_size", min_val=1)
    ls = _check_int_pair(declared["logical_size"], "logical_size", min_val=1)
    lp = _check_int_pair(declared["logical_pivot"], "logical_pivot", min_val=None)

    bbox_vals: tuple[int, int, int, int] | None = None
    raw_bbox = declared["landmark_bbox"]
    if not isinstance(raw_bbox, (list, tuple)) or len(raw_bbox) != 4:
        issues.append({"code": "INVALID_TRANSFORM_CONTRACT", "section": "transform", "message": f"{scope_label}.landmark_bbox must be a 4-int array"})
    else:
        try:
            bx0 = _validate_strict_int(raw_bbox[0], f"{scope_label}.landmark_bbox[0]", minimum=0, error_code="INVALID_TRANSFORM_CONTRACT")
            by0 = _validate_strict_int(raw_bbox[1], f"{scope_label}.landmark_bbox[1]", minimum=0, error_code="INVALID_TRANSFORM_CONTRACT")
            bx1 = _validate_strict_int(raw_bbox[2], f"{scope_label}.landmark_bbox[2]", minimum=0, error_code="INVALID_TRANSFORM_CONTRACT")
            by1 = _validate_strict_int(raw_bbox[3], f"{scope_label}.landmark_bbox[3]", minimum=0, error_code="INVALID_TRANSFORM_CONTRACT")
            if bx1 <= bx0 or by1 <= by0:
                issues.append({"code": "INVALID_TRANSFORM_CONTRACT", "section": "transform", "message": f"{scope_label}.landmark_bbox must have positive area"})
            elif ns is not None and (bx1 > ns[0] or by1 > ns[1]):
                issues.append({"code": "INVALID_TRANSFORM_CONTRACT", "section": "transform", "message": f"{scope_label}.landmark_bbox exceeds native_size {list(ns)}"})
            else:
                bbox_vals = (bx0, by0, bx1, by1)
        except FactoryError as exc:
            issues.append({"code": exc.code, "section": "transform", "message": exc.message})

    try:
        u_scale = _validate_positive_finite(declared["uniform_scale"], f"{scope_label}.uniform_scale")
    except FactoryError as exc:
        u_scale = None
        issues.append({"code": exc.code, "section": "transform", "message": exc.message})
    try:
        intent_f = _validate_positive_finite(declared["intentional_scale_factor"], f"{scope_label}.intentional_scale_factor")
    except FactoryError as exc:
        intent_f = None
        issues.append({"code": exc.code, "section": "transform", "message": exc.message})
    try:
        ref_h = _validate_positive_finite(declared["reference_landmark_height"], f"{scope_label}.reference_landmark_height")
    except FactoryError as exc:
        ref_h = None
        issues.append({"code": exc.code, "section": "transform", "message": exc.message})
    try:
        mcx_f = float(
            _validate_strict_number(
                declared["median_center_x"],
                f"{scope_label}.median_center_x",
                allow_zero=True,
                allow_negative=False,
                error_code="INVALID_TRANSFORM_CONTRACT",
            )
        )
        if ns is not None and mcx_f > float(ns[0]):
            issues.append(
                {
                    "code": "INVALID_TRANSFORM_CONTRACT",
                    "section": "transform",
                    "message": f"{scope_label}.median_center_x={mcx_f} exceeds native_size[0]={ns[0]}",
                }
            )
    except FactoryError as exc:
        mcx_f = None
        issues.append({"code": exc.code, "section": "transform", "message": exc.message})
    try:
        mfy_f = float(
            _validate_strict_number(
                declared["median_foot_y"],
                f"{scope_label}.median_foot_y",
                allow_zero=True,
                allow_negative=False,
                error_code="INVALID_TRANSFORM_CONTRACT",
            )
        )
        if ns is not None and mfy_f > float(ns[1]):
            issues.append(
                {
                    "code": "INVALID_TRANSFORM_CONTRACT",
                    "section": "transform",
                    "message": f"{scope_label}.median_foot_y={mfy_f} exceeds native_size[1]={ns[1]}",
                }
            )
    except FactoryError as exc:
        mfy_f = None
        issues.append({"code": exc.code, "section": "transform", "message": exc.message})
    try:
        meas_h = _validate_positive_finite(declared["measured_landmark_height"], f"{scope_label}.measured_landmark_height")
    except FactoryError as exc:
        meas_h = None
        issues.append({"code": exc.code, "section": "transform", "message": exc.message})
    try:
        sp = _validate_finite_pair(declared["source_pivot"], f"{scope_label}.source_pivot")
    except FactoryError as exc:
        sp = None
        issues.append({"code": exc.code, "section": "transform", "message": exc.message})
    try:
        foot_y = _validate_strict_int(declared["foot_baseline_y"], f"{scope_label}.foot_baseline_y", error_code="INVALID_TRANSFORM_CONTRACT")
    except FactoryError as exc:
        foot_y = None
        issues.append({"code": exc.code, "section": "transform", "message": exc.message})

    facing_raw = declared["facing"]
    if not isinstance(facing_raw, str) or facing_raw.strip().lower() not in SUPPORTED_FACINGS:
        issues.append({"code": "INVALID_TRANSFORM_CONTRACT", "section": "transform", "message": f"{scope_label}.facing={facing_raw!r} unsupported"})
    for sk in ("scale_policy", "calibration_status"):
        if not isinstance(declared[sk], str) or not declared[sk].strip():
            issues.append({"code": "INVALID_TRANSFORM_CONTRACT", "section": "transform", "message": f"{scope_label}.{sk} must be a non-empty string"})

    # Internal consistency: logical_size must match round(native_size * uniform_scale)
    if ns is not None and ls is not None and u_scale is not None:
        exp_lw = max(1, int(round(ns[0] * u_scale)))
        exp_lh = max(1, int(round(ns[1] * u_scale)))
        if ls != (exp_lw, exp_lh):
            issues.append(
                {
                    "code": "BODY_TRANSFORM_CONFLICT",
                    "section": "transform",
                    "message": f"{scope_label}.logical_size={list(ls)} inconsistent with native_size={list(ns)} * uniform_scale={u_scale}",
                }
            )

    # Internal consistency: logical_pivot must match round([median_center_x, median_foot_y] * uniform_scale)
    if lp is not None and mcx_f is not None and mfy_f is not None and u_scale is not None:
        exp_lpx = int(round(mcx_f * u_scale))
        exp_lpy = int(round(mfy_f * u_scale))
        if lp != (exp_lpx, exp_lpy):
            issues.append(
                {
                    "code": "BODY_TRANSFORM_CONFLICT",
                    "section": "transform",
                    "message": (
                        f"{scope_label}.logical_pivot={list(lp)} inconsistent with "
                        f"[median_center_x={mcx_f}, median_foot_y={mfy_f}] * uniform_scale={u_scale} ({[exp_lpx, exp_lpy]})"
                    ),
                }
            )

    if issues or expected is None:
        return issues

    # Semantic agreement against independently derived oracle
    if list(ns or ()) != list(expected["native_size"]):
        issues.append({"code": "BODY_TRANSFORM_CONFLICT", "section": "transform", "message": f"{scope_label}.native_size={list(ns or ())} != expected {expected['native_size']}"})
    if list(ls or ()) != list(expected["logical_size"]):
        issues.append({"code": "BODY_TRANSFORM_CONFLICT", "section": "transform", "message": f"{scope_label}.logical_size={list(ls or ())} != expected {expected['logical_size']}"})
    if bbox_vals is not None and list(bbox_vals) != list(expected["landmark_bbox"]):
        issues.append({"code": "BODY_TRANSFORM_CONFLICT", "section": "transform", "message": f"{scope_label}.landmark_bbox={list(bbox_vals)} != expected {expected['landmark_bbox']}"})
    if mcx_f is not None and abs(mcx_f - float(expected["median_center_x"])) > 1e-2:
        issues.append({"code": "BODY_TRANSFORM_CONFLICT", "section": "transform", "message": f"{scope_label}.median_center_x={mcx_f} != expected {expected['median_center_x']}"})
    if mfy_f is not None and abs(mfy_f - float(expected["median_foot_y"])) > 1e-2:
        issues.append({"code": "BODY_TRANSFORM_CONFLICT", "section": "transform", "message": f"{scope_label}.median_foot_y={mfy_f} != expected {expected['median_foot_y']}"})
    if u_scale is not None and abs(u_scale - float(expected["uniform_scale"])) > 1e-5:
        issues.append({"code": "BODY_TRANSFORM_CONFLICT", "section": "transform", "message": f"{scope_label}.uniform_scale={u_scale} != expected {expected['uniform_scale']}"})
    if intent_f is not None and abs(intent_f - float(expected["intentional_scale_factor"])) > 1e-5:
        issues.append({"code": "BODY_TRANSFORM_CONFLICT", "section": "transform", "message": f"{scope_label}.intentional_scale_factor={intent_f} != expected {expected['intentional_scale_factor']}"})
    if ref_h is not None and abs(ref_h - float(expected["reference_landmark_height"])) > 1e-2:
        issues.append({"code": "BODY_TRANSFORM_CONFLICT", "section": "transform", "message": f"{scope_label}.reference_landmark_height={ref_h} != expected {expected['reference_landmark_height']}"})
    if meas_h is not None and abs(meas_h - float(expected["measured_landmark_height"])) > 1e-2:
        issues.append({"code": "BODY_TRANSFORM_CONFLICT", "section": "transform", "message": f"{scope_label}.measured_landmark_height={meas_h} != expected {expected['measured_landmark_height']}"})
    if sp is not None and (
        abs(sp[0] - float(expected["source_pivot"][0])) > 1e-2
        or abs(sp[1] - float(expected["source_pivot"][1])) > 1e-2
    ):
        issues.append({"code": "BODY_TRANSFORM_CONFLICT", "section": "transform", "message": f"{scope_label}.source_pivot={list(sp)} != expected {expected['source_pivot']}"})
    if list(lp or ()) != list(expected["logical_pivot"]):
        issues.append({"code": "BODY_TRANSFORM_CONFLICT", "section": "transform", "message": f"{scope_label}.logical_pivot={list(lp or ())} != expected {expected['logical_pivot']}"})
    if foot_y != int(expected["foot_baseline_y"]):
        issues.append({"code": "BODY_TRANSFORM_CONFLICT", "section": "transform", "message": f"{scope_label}.foot_baseline_y={foot_y} != expected {expected['foot_baseline_y']}"})
    if str(facing_raw).strip().lower() != str(expected["facing"]).strip().lower():
        issues.append({"code": "BODY_TRANSFORM_CONFLICT", "section": "transform", "message": f"{scope_label}.facing={facing_raw!r} != expected {expected['facing']!r}"})
    for sk in ("scale_policy", "calibration_status"):
        if str(declared[sk]) != str(expected[sk]):
            issues.append({"code": "BODY_TRANSFORM_CONFLICT", "section": "transform", "message": f"{scope_label}.{sk}={declared[sk]!r} != expected {expected[sk]!r}"})

    return issues


def contracts_semantically_equal(a: Any, b: Any, *, float_tol: float = 1e-6) -> bool:
    """Strict structural & semantic equality for contract mirrors (rejecting bool-as-int aliasing)."""
    if type(a) is bool or type(b) is bool:
        return type(a) is type(b) and a == b
    if a is None or b is None:
        return a is b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        fa, fb = float(a), float(b)
        if not (math.isfinite(fa) and math.isfinite(fb)):
            return False
        return abs(fa - fb) <= float_tol
    if isinstance(a, str) and isinstance(b, str):
        return a == b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(contracts_semantically_equal(x, y, float_tol=float_tol) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return set(a.keys()) == set(b.keys()) and all(
            contracts_semantically_equal(a[k], b[k], float_tol=float_tol) for k in a
        )
    return False


def apply_body_transform_to_frame(
    frame: Image.Image,
    body_transform: dict[str, Any],
    *,
    render_facing: str | None = None,
) -> Image.Image:
    """Apply non-destructive nearest-neighbor uniform logical scaling + optional facing mirror."""
    rgba = frame.convert("RGBA")
    lw, lh = int(body_transform["logical_size"][0]), int(body_transform["logical_size"][1])
    if lw < 1 or lh < 1:
        raise FactoryError("INVALID_TRANSFORM_CONTRACT", f"Invalid logical_size {[lw, lh]}")
    if (rgba.width, rgba.height) != (lw, lh):
        out = rgba.resize((lw, lh), resample=Image.Resampling.NEAREST)
    else:
        out = rgba.copy()
    native_facing = str(body_transform.get("facing") or "right").lower()
    target_facing = str(render_facing or native_facing).lower()
    if target_facing not in SUPPORTED_FACINGS:
        raise FactoryError("INVALID_TRANSFORM_CONTRACT", f"Invalid render_facing {render_facing!r}")
    if native_facing in ("left", "right") and target_facing in ("left", "right") and native_facing != target_facing:
        out = ImageOps.mirror(out)
    return out


# ---------------------------------------------------------------------------
# B04: Authoritative Executable Timing vs Legacy Design Intent Timing
# ---------------------------------------------------------------------------


def build_executable_timing(
    *,
    body_clip_ref: str,
    body_frame_count: int,
    body_fps: Any,
    body_loop: bool,
    body_hold_last_frame: bool,
    layer_timings: list[dict[str, Any]],
    event_markers: list[dict[str, Any]] | None = None,
    timebase_unit: str = TIMEBASE_UNIT,
) -> dict[str, Any]:
    """Construct authoritative ``executable_timing`` with exact rational durations."""
    body_fps_q, body_fc = _validate_fps_and_count(body_fps, body_frame_count, label="body")
    body_dur_q = (Fraction(body_fc, 1) * _THOUSAND) / body_fps_q
    comp_dur_q = body_dur_q
    clean_layers: list[dict[str, Any]] = []

    for idx, lt in enumerate(layer_timings):
        eid = str(lt.get("effect_id") or "")
        inst_idx = int(lt.get("instance_index", idx))
        inst_id = str(lt.get("instance_id") or f"vfx_inst_{inst_idx:02d}:{eid}")
        v_fps_q, v_fc = _validate_fps_and_count(lt.get("fps"), lt.get("frame_count"), label=inst_id)
        start_raw = lt.get("start_offset_ms") if lt.get("start_offset_ms") is not None else lt.get("start_ms", 0)
        start_q = to_exact_fraction(start_raw, field_name=f"{inst_id}.start_offset_ms", allow_zero=True, allow_negative=False)
        v_loop = bool(lt.get("loop", False))
        v_hold = bool(lt.get("hold", False))
        v_dur_q = (Fraction(v_fc, 1) * _THOUSAND) / v_fps_q
        v_end_q = start_q + v_dur_q
        if not v_loop and v_end_q > comp_dur_q:
            comp_dur_q = v_end_q
        clean_layers.append(
            {
                "instance_index": inst_idx,
                "instance_id": inst_id,
                "effect_id": eid,
                "frame_count": v_fc,
                "fps": float(v_fps_q),
                "fps_rational": format_fraction(v_fps_q),
                "duration_ms": round(float(v_dur_q), 6),
                "duration_ms_rational": format_fraction(v_dur_q),
                "start_offset_ms": round(float(start_q), 6),
                "start_offset_ms_rational": format_fraction(start_q),
                "end_ms": round(float(v_end_q), 6),
                "end_ms_rational": format_fraction(v_end_q),
                "loop": v_loop,
                "hold": v_hold,
                "layer_order": "behind"
                if str(lt.get("layer_order") if lt.get("layer_order") is not None else lt.get("layer", "front")).strip().lower()
                in _BEHIND_LAYER_NAMES
                else "front",
                "anchor": lt.get("anchor"),
            }
        )

    norm_events: list[dict[str, Any]] = []
    for ev in event_markers or []:
        if not isinstance(ev, dict):
            raise FactoryError("INVALID_EVENT_TIMESTAMP", "event marker must be an object")
        t_q = _resolve_event_time_q(
            ev,
            duration_q=comp_dur_q,
            fps_q=body_fps_q,
            frame_count=body_fc,
            allow_legacy_rounding=True,
        )
        raw_frame = ev.get("frame", 0)
        if isinstance(raw_frame, bool) or not isinstance(raw_frame, int) or raw_frame < 0 or raw_frame >= body_fc:
            raise FactoryError("INVALID_EVENT_INDEX", f"event '{ev.get('name')}' frame={raw_frame!r} out of range 0..{body_fc - 1}")
        ev_out: dict[str, Any] = {
            "name": str(ev["name"]).strip(),
            "frame": int(raw_frame),
            "time_ms": round(float(t_q), 6),
            "time_ms_rational": format_fraction(t_q),
            "category": "visual_only",
            "authoritative_damage": False,
        }
        if ev.get("hit_index") is not None:
            ev_out["hit_index"] = int(ev["hit_index"])
        norm_events.append(ev_out)

    return {
        "schema_version": PLAYBACK_CONTRACT_SCHEMA_VERSION,
        "authoritative": True,
        "body_clip_ref": str(body_clip_ref),
        "body_frame_count": body_fc,
        "body_fps": float(body_fps_q),
        "body_fps_rational": format_fraction(body_fps_q),
        "body_duration_ms": round(float(body_dur_q), 6),
        "body_duration_ms_rational": format_fraction(body_dur_q),
        "body_loop": bool(body_loop),
        "body_hold_last_frame": bool(body_hold_last_frame),
        "layer_timings": clean_layers,
        "composite_duration_ms": round(float(comp_dur_q), 6),
        "composite_duration_ms_rational": format_fraction(comp_dur_q),
        "timebase_unit": timebase_unit,
        "events": norm_events,
    }


_REQUIRED_EXEC_TIMING_FIELDS: tuple[str, ...] = (
    "schema_version",
    "authoritative",
    "body_clip_ref",
    "body_frame_count",
    "body_fps",
    "body_fps_rational",
    "body_duration_ms",
    "body_duration_ms_rational",
    "body_loop",
    "body_hold_last_frame",
    "layer_timings",
    "composite_duration_ms",
    "composite_duration_ms_rational",
    "timebase_unit",
    "events",
)

_REQUIRED_LAYER_TIMING_FIELDS: tuple[str, ...] = (
    "instance_index",
    "instance_id",
    "effect_id",
    "frame_count",
    "fps",
    "fps_rational",
    "duration_ms",
    "duration_ms_rational",
    "start_offset_ms",
    "start_offset_ms_rational",
    "end_ms",
    "end_ms_rational",
    "loop",
    "hold",
    "layer_order",
    "anchor",
)


def validate_executable_timing(
    declared: dict[str, Any],
    *,
    actual_body_clip_ref: str | None,
    actual_body_frame_count: int,
    actual_body_fps: Any,
    actual_body_loop: bool,
    actual_body_hold: bool,
    actual_layer_timings: list[dict[str, Any]],
    actual_event_markers: list[dict[str, Any]] | None = None,
) -> list[dict[str, str]]:
    """Fail-closed structural + semantic check comparing declared ``executable_timing`` against resolved runtime assets.

    Rejects empty/partial objects, unsupported schema/timebase versions, bool-as-int, NaN/Inf,
    zero-denominator rationals, and numeric-vs-rational drift. NEVER silently patches with ``max()``.
    """
    issues: list[dict[str, str]] = []
    if declared is None:
        return [{"code": "RUNTIME_CONTRACT_MISSING", "section": "timing", "message": "executable_timing is missing"}]
    if not isinstance(declared, dict) or not declared:
        return [
            {
                "code": "RUNTIME_CONTRACT_MISSING",
                "section": "timing",
                "message": "executable_timing must be a non-empty object",
            }
        ]

    # Version & authoritative header allowlists
    sv = declared.get("schema_version")
    if sv is None:
        issues.append({"code": "RUNTIME_CONTRACT_MISSING", "section": "timing", "message": "executable_timing missing required 'schema_version'"})
    elif not isinstance(sv, str) or sv not in SUPPORTED_PLAYBACK_CONTRACT_VERSIONS:
        issues.append(
            {
                "code": "PLAYBACK_CONTRACT_UNSUPPORTED",
                "section": "timing",
                "message": f"executable_timing.schema_version={sv!r} unsupported (allowed={sorted(SUPPORTED_PLAYBACK_CONTRACT_VERSIONS)})",
            }
        )

    tb = declared.get("timebase_unit")
    if tb is None:
        issues.append({"code": "RUNTIME_CONTRACT_MISSING", "section": "timing", "message": "executable_timing missing required 'timebase_unit'"})
    elif not isinstance(tb, str) or tb not in SUPPORTED_TIMEBASE_UNITS:
        issues.append(
            {
                "code": "PLAYBACK_CONTRACT_UNSUPPORTED",
                "section": "timing",
                "message": f"executable_timing.timebase_unit={tb!r} unsupported (allowed={sorted(SUPPORTED_TIMEBASE_UNITS)})",
            }
        )

    auth = declared.get("authoritative")
    if "authoritative" not in declared:
        issues.append({"code": "RUNTIME_CONTRACT_MISSING", "section": "timing", "message": "executable_timing missing required 'authoritative'"})
    elif auth is not True:
        issues.append({"code": "TIMING_CONTRACT_CONFLICT", "section": "timing", "message": f"executable_timing.authoritative must be true, got {auth!r}"})

    missing_top = [k for k in _REQUIRED_EXEC_TIMING_FIELDS if k not in declared or declared[k] is None]
    if missing_top:
        issues.append(
            {
                "code": "RUNTIME_CONTRACT_MISSING",
                "section": "timing",
                "message": f"executable_timing missing required field(s): {missing_top}",
            }
        )

    expected = build_executable_timing(
        body_clip_ref=actual_body_clip_ref or str(declared.get("body_clip_ref") or ""),
        body_frame_count=actual_body_frame_count,
        body_fps=actual_body_fps,
        body_loop=actual_body_loop,
        body_hold_last_frame=actual_body_hold,
        layer_timings=actual_layer_timings,
        event_markers=actual_event_markers,
    )

    def _check_dual_pair(
        obj: dict[str, Any],
        num_key: str,
        rat_key: str,
        expected_rat: str,
        *,
        label_prefix: str,
        allow_zero: bool = False,
        tol: Fraction = DUAL_NUMERIC_RATIONAL_TOLERANCE,
    ) -> None:
        has_num = num_key in obj and obj[num_key] is not None
        has_rat = rat_key in obj and obj[rat_key] is not None
        if not has_num or not has_rat:
            return
        e_q = to_exact_fraction(expected_rat, field_name=f"expected.{label_prefix}.{num_key}", allow_zero=allow_zero)
        d_rat_q: Fraction | None = None
        d_num_q: Fraction | None = None
        try:
            d_rat_q = _validate_strict_rational_str(obj[rat_key], f"{label_prefix}.{rat_key}", allow_zero=allow_zero)
        except FactoryError as exc:
            issues.append({"code": "INVALID_PLAYBACK_TIMING", "section": "timing", "message": exc.message})
        try:
            d_num_q = _validate_strict_number(obj[num_key], f"{label_prefix}.{num_key}", allow_zero=allow_zero)
        except FactoryError as exc:
            issues.append({"code": "INVALID_PLAYBACK_TIMING", "section": "timing", "message": exc.message})
        if d_rat_q is not None and d_rat_q != e_q:
            issues.append(
                {
                    "code": "TIMING_CONTRACT_CONFLICT",
                    "section": "timing",
                    "message": f"{label_prefix}.{rat_key}={format_fraction(d_rat_q)} conflicts with resolved {format_fraction(e_q)}",
                }
            )
        if d_num_q is not None and d_rat_q is not None and abs(d_num_q - d_rat_q) > tol:
            issues.append(
                {
                    "code": "TIMING_CONTRACT_CONFLICT",
                    "section": "timing",
                    "message": (
                        f"{label_prefix}.{num_key}={float(d_num_q):.6f} conflicts with "
                        f"{label_prefix}.{rat_key}={format_fraction(d_rat_q)} ({float(d_rat_q):.6f})"
                    ),
                }
            )
        elif d_num_q is not None and abs(d_num_q - e_q) > tol:
            issues.append(
                {
                    "code": "TIMING_CONTRACT_CONFLICT",
                    "section": "timing",
                    "message": f"{label_prefix}.{num_key}={float(d_num_q):.6f} conflicts with resolved {float(e_q):.6f}",
                }
            )

    if "body_frame_count" in declared and declared["body_frame_count"] is not None:
        raw_bfc = declared["body_frame_count"]
        if isinstance(raw_bfc, bool) or not isinstance(raw_bfc, int) or raw_bfc < 1:
            issues.append(
                {
                    "code": "INVALID_PLAYBACK_TIMING",
                    "section": "timing",
                    "message": f"executable_timing.body_frame_count must be int >= 1, got {raw_bfc!r}",
                }
            )
        elif raw_bfc != expected["body_frame_count"]:
            issues.append(
                {
                    "code": "TIMING_CONTRACT_CONFLICT",
                    "section": "timing",
                    "message": (
                        f"executable_timing.body_frame_count={raw_bfc} "
                        f"conflicts with resolved frame_count={expected['body_frame_count']}"
                    ),
                }
            )

    if "body_clip_ref" in declared and declared["body_clip_ref"] is not None:
        if not isinstance(declared["body_clip_ref"], str) or not declared["body_clip_ref"].strip():
            issues.append({"code": "INVALID_PLAYBACK_TIMING", "section": "timing", "message": "executable_timing.body_clip_ref must be a non-empty string"})
        elif actual_body_clip_ref and declared["body_clip_ref"] != str(actual_body_clip_ref):
            issues.append(
                {
                    "code": "TIMING_CONTRACT_CONFLICT",
                    "section": "timing",
                    "message": f"executable_timing.body_clip_ref='{declared['body_clip_ref']}' != resolved '{actual_body_clip_ref}'",
                }
            )

    _check_dual_pair(declared, "body_fps", "body_fps_rational", expected["body_fps_rational"], label_prefix="executable_timing", allow_zero=False)
    _check_dual_pair(declared, "body_duration_ms", "body_duration_ms_rational", expected["body_duration_ms_rational"], label_prefix="executable_timing", allow_zero=False)
    _check_dual_pair(declared, "composite_duration_ms", "composite_duration_ms_rational", expected["composite_duration_ms_rational"], label_prefix="executable_timing", allow_zero=False)

    for b_key in ("body_loop", "body_hold_last_frame"):
        if b_key in declared and declared[b_key] is not None:
            if not isinstance(declared[b_key], bool):
                issues.append({"code": "INVALID_PLAYBACK_TIMING", "section": "timing", "message": f"executable_timing.{b_key} must be boolean, got {declared[b_key]!r}"})
            elif declared[b_key] != bool(expected[b_key]):
                issues.append(
                    {
                        "code": "TIMING_CONTRACT_CONFLICT",
                        "section": "timing",
                        "message": f"executable_timing.{b_key}={declared[b_key]} conflicts with resolved {expected[b_key]}",
                    }
                )

    if "layer_timings" in declared and declared["layer_timings"] is not None:
        d_layers = declared["layer_timings"]
        if not isinstance(d_layers, list) or len(d_layers) != len(expected["layer_timings"]):
            issues.append(
                {
                    "code": "TIMING_CONTRACT_CONFLICT",
                    "section": "timing",
                    "message": (
                        f"executable_timing.layer_timings count={len(d_layers) if isinstance(d_layers, list) else 'invalid'} "
                        f"conflicts with resolved count={len(expected['layer_timings'])}"
                    ),
                }
            )
        else:
            seen_inst_ids: set[str] = set()
            seen_inst_idxs: set[int] = set()
            for dl, el in zip(d_layers, expected["layer_timings"]):
                if not isinstance(dl, dict) or not dl:
                    issues.append(
                        {
                            "code": "RUNTIME_CONTRACT_MISSING",
                            "section": "timing",
                            "message": f"executable_timing.layer_timings entry for '{el['instance_id']}' must be a non-empty object",
                        }
                    )
                    continue
                missing_lf = [k for k in _REQUIRED_LAYER_TIMING_FIELDS if k not in dl or (k != "anchor" and dl[k] is None)]
                if missing_lf:
                    issues.append(
                        {
                            "code": "RUNTIME_CONTRACT_MISSING",
                            "section": "timing",
                            "message": f"layer '{el['instance_id']}' missing required field(s): {missing_lf}",
                        }
                    )
                if str(dl.get("effect_id") or "") != el["effect_id"]:
                    issues.append(
                        {
                            "code": "TIMING_CONTRACT_CONFLICT",
                            "section": "timing",
                            "message": f"executable_timing.layer_timings entry effect_id={dl.get('effect_id')!r} != '{el['effect_id']}'",
                        }
                    )
                    continue
                d_iid = dl.get("instance_id")
                if isinstance(d_iid, str):
                    if d_iid in seen_inst_ids:
                        issues.append({"code": "TIMING_CONTRACT_CONFLICT", "section": "timing", "message": f"duplicate layer instance_id '{d_iid}'"})
                    seen_inst_ids.add(d_iid)
                    if d_iid != el["instance_id"]:
                        issues.append({"code": "TIMING_CONTRACT_CONFLICT", "section": "timing", "message": f"layer instance_id={d_iid!r} != {el['instance_id']!r}"})
                d_iidx = dl.get("instance_index")
                if "instance_index" in dl and d_iidx is not None:
                    if isinstance(d_iidx, bool) or not isinstance(d_iidx, int) or d_iidx < 0:
                        issues.append({"code": "INVALID_PLAYBACK_TIMING", "section": "timing", "message": f"layer '{el['instance_id']}' instance_index must be int >= 0, got {d_iidx!r}"})
                    else:
                        if d_iidx in seen_inst_idxs:
                            issues.append({"code": "TIMING_CONTRACT_CONFLICT", "section": "timing", "message": f"duplicate layer instance_index {d_iidx}"})
                        seen_inst_idxs.add(d_iidx)
                        if d_iidx != el["instance_index"]:
                            issues.append({"code": "TIMING_CONTRACT_CONFLICT", "section": "timing", "message": f"layer '{el['instance_id']}' instance_index={d_iidx} != {el['instance_index']}"})
                if "frame_count" in dl and dl["frame_count"] is not None:
                    raw_lfc = dl["frame_count"]
                    if isinstance(raw_lfc, bool) or not isinstance(raw_lfc, int) or raw_lfc < 1:
                        issues.append({"code": "INVALID_PLAYBACK_TIMING", "section": "timing", "message": f"layer '{el['instance_id']}' frame_count must be int >= 1, got {raw_lfc!r}"})
                    elif raw_lfc != el["frame_count"]:
                        issues.append({"code": "TIMING_CONTRACT_CONFLICT", "section": "timing", "message": f"layer '{el['instance_id']}' frame_count={raw_lfc} != {el['frame_count']}"})

                _check_dual_pair(dl, "fps", "fps_rational", el["fps_rational"], label_prefix=f"layer[{el['instance_id']}]", allow_zero=False)
                _check_dual_pair(dl, "start_offset_ms", "start_offset_ms_rational", el["start_offset_ms_rational"], label_prefix=f"layer[{el['instance_id']}]", allow_zero=True)
                _check_dual_pair(dl, "duration_ms", "duration_ms_rational", el["duration_ms_rational"], label_prefix=f"layer[{el['instance_id']}]", allow_zero=False)
                _check_dual_pair(dl, "end_ms", "end_ms_rational", el["end_ms_rational"], label_prefix=f"layer[{el['instance_id']}]", allow_zero=False)

                for l_bool_key in ("loop", "hold"):
                    if l_bool_key in dl and dl[l_bool_key] is not None:
                        if not isinstance(dl[l_bool_key], bool):
                            issues.append({"code": "INVALID_PLAYBACK_TIMING", "section": "timing", "message": f"layer '{el['instance_id']}' {l_bool_key} must be boolean, got {dl[l_bool_key]!r}"})
                        elif dl[l_bool_key] != bool(el[l_bool_key]):
                            issues.append(
                                {
                                    "code": "TIMING_CONTRACT_CONFLICT",
                                    "section": "timing",
                                    "message": f"layer '{el['instance_id']}' {l_bool_key}={dl[l_bool_key]} != {el[l_bool_key]}",
                                }
                            )
                if "layer_order" in dl and dl["layer_order"] is not None:
                    raw_lo = dl["layer_order"]
                    if not isinstance(raw_lo, str) or raw_lo.strip().lower() not in ({"front"} | _BEHIND_LAYER_NAMES):
                        issues.append({"code": "TIMING_CONTRACT_CONFLICT", "section": "timing", "message": f"layer '{el['instance_id']}' invalid layer_order={raw_lo!r}"})
                    else:
                        d_ord = "behind" if raw_lo.strip().lower() in _BEHIND_LAYER_NAMES else "front"
                        if d_ord != el["layer_order"]:
                            issues.append(
                                {
                                    "code": "TIMING_CONTRACT_CONFLICT",
                                    "section": "timing",
                                    "message": f"layer '{el['instance_id']}' layer_order={d_ord!r} != {el['layer_order']!r}",
                                }
                            )
                if "anchor" in dl:
                    da = dl["anchor"]
                    ea = el.get("anchor")
                    if da is not None and not isinstance(da, str):
                        issues.append({"code": "ANCHOR_CONTRACT_CONFLICT", "section": "anchors", "message": f"layer '{el['instance_id']}' anchor must be string or null, got {da!r}"})
                    elif (da is None) != (ea is None):
                        issues.append({"code": "ANCHOR_CONTRACT_CONFLICT", "section": "anchors", "message": f"layer '{el['instance_id']}' anchor={da!r} != {ea!r}"})
                    elif isinstance(da, str) and isinstance(ea, str):
                        try:
                            _, da_c, _ = _canonicalize_anchor_name(da)
                            _, ea_c, _ = _canonicalize_anchor_name(ea)
                            if da_c != ea_c:
                                issues.append(
                                    {
                                        "code": "ANCHOR_CONTRACT_CONFLICT",
                                        "section": "anchors",
                                        "message": f"layer '{el['instance_id']}' anchor={da!r} ({da_c}) != {ea!r} ({ea_c})",
                                    }
                                )
                        except FactoryError as exc:
                            issues.append({"code": exc.code, "section": "anchors", "message": f"layer '{el['instance_id']}': {exc.message}"})

    if "events" in declared and declared["events"] is not None:
        d_events = declared["events"]
        if not isinstance(d_events, list):
            issues.append(
                {
                    "code": "TIMING_CONTRACT_CONFLICT",
                    "section": "timing",
                    "message": "executable_timing.events must be a list",
                }
            )
        else:
            comp_dur_q = to_exact_fraction(expected["composite_duration_ms_rational"], field_name="composite_duration_ms", allow_zero=False)
            body_fps_q = to_exact_fraction(expected["body_fps_rational"], field_name="body_fps", allow_zero=False)
            if actual_event_markers is not None and len(d_events) != len(expected["events"]):
                issues.append(
                    {
                        "code": "TIMING_CONTRACT_CONFLICT",
                        "section": "timing",
                        "message": f"executable_timing.events count={len(d_events)} != expected {len(expected['events'])}",
                    }
                )
            seen_event_keys: set[tuple[str, int]] = set()
            for ei, ev in enumerate(d_events):
                if not isinstance(ev, dict):
                    issues.append({"code": "INVALID_EVENT_TIMESTAMP", "section": "timing", "message": f"events[{ei}] must be an object"})
                    continue
                ef = ev.get("frame")
                if isinstance(ef, bool) or not isinstance(ef, int) or ef < 0 or ef >= expected["body_frame_count"]:
                    issues.append(
                        {
                            "code": "TIMING_CONTRACT_CONFLICT",
                            "section": "timing",
                            "message": f"events[{ei}] frame={ef!r} out of range 0..{expected['body_frame_count'] - 1}",
                        }
                    )
                else:
                    ev_key_name = str(ev.get("event_id") or ev.get("id") or ev.get("name") or "").strip()
                    if ev_key_name:
                        ev_key = (ev_key_name, ef)
                        if ev_key in seen_event_keys:
                            issues.append(
                                {
                                    "code": "TIMING_CONTRACT_CONFLICT",
                                    "section": "timing",
                                    "message": f"events[{ei}] duplicate event {ev_key_name!r} at frame {ef}",
                                }
                            )
                        seen_event_keys.add(ev_key)
                if ev.get("time_ms_rational") is None:
                    issues.append(
                        {
                            "code": "RUNTIME_CONTRACT_MISSING",
                            "section": "timing",
                            "message": f"events[{ei}] missing required time_ms_rational",
                        }
                    )
                try:
                    t_res_q = _resolve_event_time_q(
                        ev,
                        duration_q=comp_dur_q,
                        fps_q=body_fps_q,
                        frame_count=expected["body_frame_count"],
                        allow_legacy_rounding=(ev.get("time_ms_rational") is None),
                    )
                    if ev.get("time_ms_rational") is not None and ev.get("time_ms") is not None:
                        t_num_q = _validate_strict_number(
                            ev["time_ms"],
                            f"events[{ei}].time_ms",
                            allow_zero=True,
                            error_code="INVALID_EVENT_TIMESTAMP",
                        )
                        if abs(t_num_q - t_res_q) > DUAL_NUMERIC_RATIONAL_TOLERANCE:
                            issues.append(
                                {
                                    "code": "TIMING_CONTRACT_CONFLICT",
                                    "section": "timing",
                                    "message": f"events[{ei}].time_ms={float(t_num_q):.6f} conflicts with time_ms_rational={format_fraction(t_res_q)}",
                                }
                            )
                except FactoryError as exc:
                    issues.append({"code": exc.code, "section": "timing", "message": f"events[{ei}]: {exc.message}"})
                if actual_event_markers is not None and ei < len(expected["events"]):
                    eev = expected["events"][ei]
                    if str(ev.get("name") or "").strip() != eev["name"]:
                        issues.append(
                            {
                                "code": "TIMING_CONTRACT_CONFLICT",
                                "section": "timing",
                                "message": f"events[{ei}].name={ev.get('name')!r} != expected {eev['name']!r}",
                            }
                        )
                    if ef == eev["frame"] and ev.get("time_ms_rational") is not None:
                        try:
                            ev_rq = _validate_strict_rational_str(ev["time_ms_rational"], f"events[{ei}].time_ms_rational", allow_zero=True, error_code="INVALID_EVENT_TIMESTAMP")
                            exp_rq = to_exact_fraction(eev["time_ms_rational"], field_name=f"expected.events[{ei}]", allow_zero=True)
                            if ev_rq != exp_rq:
                                issues.append(
                                    {
                                        "code": "TIMING_CONTRACT_CONFLICT",
                                        "section": "timing",
                                        "message": f"events[{ei}].time_ms_rational={format_fraction(ev_rq)} != expected {format_fraction(exp_rq)}",
                                    }
                                )
                        except FactoryError as exc:
                            issues.append({"code": exc.code, "section": "timing", "message": exc.message})

    return issues


def extract_design_intent_timing(skill_rec: dict[str, Any]) -> dict[str, Any]:
    """Read-adapter preserving legacy ``timing`` (e.g. 6f/500ms) explicitly as non-authoritative."""
    raw = skill_rec.get("design_intent_timing") if isinstance(skill_rec.get("design_intent_timing"), dict) else (skill_rec.get("timing") or {})
    out = dict(raw)
    out["authoritative"] = False
    out.setdefault("source", "legacy_skill_timing")
    return out


# ---------------------------------------------------------------------------
# B05: Named VFX Anchor Resolver & Stable Logical Viewport Compositor
# ---------------------------------------------------------------------------


def _canonicalize_anchor_name(raw_anchor: str | None) -> tuple[str, str, bool]:
    """Return ``(requested, canonical, alias_used)``; rejects unknown names with ``VFX_ANCHOR_UNRESOLVED``."""
    if raw_anchor is None or not str(raw_anchor).strip():
        return "body_center", "body_center", False
    req = str(raw_anchor).strip().lower()
    if req in VFX_ANCHOR_ALIASES:
        return req, VFX_ANCHOR_ALIASES[req], True
    if req in SUPPORTED_VFX_ANCHORS:
        return req, req, False
    raise FactoryError(
        "VFX_ANCHOR_UNRESOLVED",
        f"Unknown VFX anchor '{raw_anchor}'. Supported: {list(SUPPORTED_VFX_ANCHORS)} (aliases: {VFX_ANCHOR_ALIASES})",
    )


def resolve_vfx_anchor_point(
    *,
    anchor_name: str | None,
    body_transform: dict[str, Any],
    body_root_xy: tuple[int, int],
    skill_anchors: dict[str, Any] | None = None,
    layer_spec: dict[str, Any] | None = None,
    facing: str | None = None,
    vfx_native_size: tuple[int, int] = (1, 1),
    vfx_pivot: tuple[float, float] | None = None,
    vfx_scale: float | None = None,
    vfx_local_offset: tuple[float, float] | None = None,
    world_offset: tuple[float, float] | None = None,
) -> dict[str, Any]:
    """Resolve named VFX anchor in logical viewport space with NO silent canvas-center fallback.

    Body scale is applied ONCE (only when converting ``native`` anchor coords to logical).
    VFX scale is completely independent of body scale.
    """
    req_anchor, canon_anchor, alias_used = _canonicalize_anchor_name(anchor_name)
    u_scale = _validate_positive_finite(body_transform.get("uniform_scale"), "body_transform.uniform_scale")
    lw, lh = int(body_transform["logical_size"][0]), int(body_transform["logical_size"][1])
    lpx, lpy = int(body_transform["logical_pivot"][0]), int(body_transform["logical_pivot"][1])
    foot_y = int(body_transform["foot_baseline_y"])
    bx0, by0, bx1, by1 = (float(v) for v in body_transform["landmark_bbox"])
    native_facing = str(body_transform.get("facing") or "right").strip().lower()
    eff_facing = str(facing or native_facing).strip().lower()
    if eff_facing not in SUPPORTED_FACINGS or native_facing not in SUPPORTED_FACINGS:
        raise FactoryError("INVALID_TRANSFORM_CONTRACT", f"Unsupported facing: native={native_facing!r}, eff={eff_facing!r}")
    flipped_x = native_facing in ("left", "right") and eff_facing in ("left", "right") and native_facing != eff_facing

    ls = layer_spec or {}
    eff_vfx_scale = _validate_positive_finite(vfx_scale if vfx_scale is not None else ls.get("vfx_scale", 1.0), "vfx_scale")
    vnw, vnh = int(vfx_native_size[0]), int(vfx_native_size[1])
    if vnw < 1 or vnh < 1:
        raise FactoryError("INVALID_TRANSFORM_CONTRACT", f"Invalid VFX native size {[vnw, vnh]}")
    vlw = max(1, int(round(vnw * eff_vfx_scale)))
    vlh = max(1, int(round(vnh * eff_vfx_scale)))

    # Offsets
    loc_raw = vfx_local_offset if vfx_local_offset is not None else (ls.get("local_offset") or ls.get("offset") or (0.0, 0.0))
    wld_raw = world_offset if world_offset is not None else (ls.get("world_offset") or (0.0, 0.0))
    loc_dx, loc_dy = _validate_finite_pair(loc_raw, "vfx_local_offset")
    wld_dx, wld_dy = _validate_finite_pair(wld_raw, "world_offset")

    # VFX pivot (default center of VFX frame, scaled by independent vfx_scale)
    if vfx_pivot is not None:
        vpx_n, vpy_n = _validate_finite_pair(vfx_pivot, "vfx_pivot")
    elif ls.get("vfx_pivot") is not None:
        vpx_n, vpy_n = _validate_finite_pair(ls["vfx_pivot"], "vfx_pivot")
    else:
        vpx_n, vpy_n = vnw / 2.0, vnh / 2.0
    vpx_l = vpx_n * eff_vfx_scale
    vpy_l = vpy_n * eff_vfx_scale

    # Mirror-aware body origin (top-left of logical body image inside viewport)
    eff_lpx = (lw - lpx) if flipped_x else lpx
    body_tl_x = float(body_root_xy[0]) - float(eff_lpx)
    body_tl_y = float(body_root_xy[1]) - float(lpy)

    # Check for explicit coordinate definition on layer -> skill.anchors.points -> skill.anchors -> body_transform.named_anchors
    sa = skill_anchors if isinstance(skill_anchors, dict) else {}
    explicit_entry: Any = None
    explicit_space: str | None = None
    anchor_source = ""
    if ls.get("anchor_point") is not None:
        explicit_entry = ls["anchor_point"]
        explicit_space = ls.get("coordinate_space") or sa.get("coordinate_space")
        anchor_source = "vfx_layer.anchor_point"
    elif isinstance(sa.get("points"), dict) and canon_anchor in sa["points"]:
        explicit_entry = sa["points"][canon_anchor]
        explicit_space = sa.get("coordinate_space")
        anchor_source = f"skill.anchors.points.{canon_anchor}"
    elif isinstance(sa.get("points"), dict) and req_anchor in sa["points"]:
        explicit_entry = sa["points"][req_anchor]
        explicit_space = sa.get("coordinate_space")
        anchor_source = f"skill.anchors.points.{req_anchor}"
    elif canon_anchor in sa and isinstance(sa[canon_anchor], (dict, list, tuple)):
        explicit_entry = sa[canon_anchor]
        explicit_space = sa.get("coordinate_space")
        anchor_source = f"skill.anchors.{canon_anchor}"
    elif isinstance(body_transform.get("named_anchors"), dict) and canon_anchor in body_transform["named_anchors"]:
        explicit_entry = body_transform["named_anchors"][canon_anchor]
        explicit_space = body_transform.get("coordinate_space")
        anchor_source = f"body_transform.named_anchors.{canon_anchor}"

    # Convert anchor point into logical coordinates relative to body top-left
    if explicit_entry is not None:
        if isinstance(explicit_entry, dict):
            if explicit_entry.get("x") is None or explicit_entry.get("y") is None:
                raise FactoryError("VFX_ANCHOR_UNRESOLVED", f"Anchor '{canon_anchor}' entry missing x/y coordinates")
            ax_raw, ay_raw = _validate_finite_pair([explicit_entry["x"], explicit_entry["y"]], f"anchor.{canon_anchor}")
            space = str(explicit_entry.get("coordinate_space") or explicit_space or "").strip().lower()
        else:
            ax_raw, ay_raw = _validate_finite_pair(explicit_entry, f"anchor.{canon_anchor}")
            space = str(explicit_space or "").strip().lower()
        if space not in SUPPORTED_COORDINATE_SPACES:
            raise FactoryError(
                "VFX_ANCHOR_UNRESOLVED",
                f"Anchor '{canon_anchor}' requires explicit coordinate_space in {list(SUPPORTED_COORDINATE_SPACES)}, got {space!r}",
            )
        if space == "native":
            # Body scale applied ONCE
            ax_log = ax_raw * u_scale
            ay_log = ay_raw * u_scale
        elif space == "logical":
            ax_log = ax_raw
            ay_log = ay_raw
        else:  # normalized [0..1] over logical body bbox
            lb_x0, lb_y0 = bx0 * u_scale, by0 * u_scale
            lb_w, lb_h = (bx1 - bx0) * u_scale, (by1 - by0) * u_scale
            ax_log = lb_x0 + ax_raw * lb_w
            ay_log = lb_y0 + ay_raw * lb_h
        if flipped_x:
            ax_log = float(lw) - ax_log
        vx_anchor = body_tl_x + ax_log
        vy_anchor = body_tl_y + ay_log
        coord_space = space
    elif canon_anchor == "ground":
        vx_anchor = float(body_root_xy[0])
        vy_anchor = float(body_root_xy[1])
        coord_space = "logical"
        anchor_source = "body_landmark.ground"
    elif canon_anchor == "body_center":
        cx_log = 0.5 * (bx0 + bx1) * u_scale
        cy_log = 0.5 * (by0 + by1) * u_scale
        if flipped_x:
            cx_log = float(lw) - cx_log
        vx_anchor = body_tl_x + cx_log
        vy_anchor = body_tl_y + cy_log
        coord_space = "logical"
        anchor_source = "default_body_center" if not anchor_name else "body_landmark.body_center"
    else:
        # hand_weapon / weapon_tip / projectile_origin MUST NEVER silently fall back to canvas center!
        raise FactoryError(
            "VFX_ANCHOR_UNRESOLVED",
            f"Named anchor '{canon_anchor}' requires explicit coordinates (native/logical/normalized); silent center fallback forbidden",
        )

    eff_loc_dx = -loc_dx if flipped_x else loc_dx
    final_anchor_x = vx_anchor + eff_loc_dx + wld_dx
    final_anchor_y = vy_anchor + loc_dy + wld_dy

    vfx_tl_x = int(round(final_anchor_x - vpx_l))
    vfx_tl_y = int(round(final_anchor_y - vpy_l))

    return {
        "requested_anchor": req_anchor,
        "resolved_anchor": canon_anchor,
        "alias_used": alias_used,
        "coordinate_space": coord_space,
        "anchor_source": anchor_source,
        "anchor_xy_logical": [round(final_anchor_x, 3), round(final_anchor_y, 3)],
        "vfx_origin_xy_logical": [vfx_tl_x, vfx_tl_y],
        "vfx_logical_size": [vlw, vlh],
        "vfx_scale": round(eff_vfx_scale, 6),
        "vfx_pivot_logical": [round(vpx_l, 3), round(vpy_l, 3)],
        "facing": eff_facing,
        "flipped_x": flipped_x,
        "body_scale_applied_once": True,
    }


def precompute_stable_logical_viewport(
    *,
    body_transform: dict[str, Any],
    body_frames: list[Image.Image],
    resolved_vfx_layers: list[dict[str, Any]],
    skill_anchors: dict[str, Any] | None = None,
    facing: str | None = None,
    base_canvas_size: tuple[int, int] | None = None,
) -> dict[str, Any]:
    """Precompute ONE stable logical viewport across ALL transformed body + VFX frames before compositing.

    Guarantees ``body_root_xy`` is constant on every timestamp (body NEVER jumps when VFX appears/expires).
    """
    lw, lh = int(body_transform["logical_size"][0]), int(body_transform["logical_size"][1])
    lpx, lpy = int(body_transform["logical_pivot"][0]), int(body_transform["logical_pivot"][1])
    native_facing = str(body_transform.get("facing") or "right").lower()
    eff_facing = str(facing or native_facing).lower()
    flipped_x = native_facing in ("left", "right") and eff_facing in ("left", "right") and native_facing != eff_facing
    eff_lpx = (lw - lpx) if flipped_x else lpx

    # Work in root-relative logical coordinates where body planted foot pivot == (0, 0)
    min_x = -eff_lpx
    min_y = -lpy
    max_x = min_x + lw
    max_y = min_y + lh

    if base_canvas_size is not None:
        bw, bh = int(base_canvas_size[0]), int(base_canvas_size[1])
        min_x = min(min_x, -bw // 2)
        max_x = max(max_x, bw - bw // 2)
        min_y = min(min_y, -bh)
        max_y = max(max_y, 0)

    resolved_anchors_rel: list[dict[str, Any]] = []
    for idx, vl in enumerate(resolved_vfx_layers):
        v_frames: list[Image.Image] = vl.get("frames") or []
        if not v_frames:
            continue
        vnw, vnh = int(v_frames[0].width), int(v_frames[0].height)
        anc = resolve_vfx_anchor_point(
            anchor_name=vl.get("anchor"),
            body_transform=body_transform,
            body_root_xy=(0, 0),
            skill_anchors=skill_anchors,
            layer_spec=vl,
            facing=eff_facing,
            vfx_native_size=(vnw, vnh),
            vfx_pivot=vl.get("vfx_pivot"),
            vfx_scale=vl.get("vfx_scale"),
            vfx_local_offset=vl.get("local_offset") or vl.get("offset"),
            world_offset=vl.get("world_offset"),
        )
        v_tl_x, v_tl_y = anc["vfx_origin_xy_logical"]
        vlw, vlh = anc["vfx_logical_size"]
        # Expand viewport strictly for opaque pixels across ALL frames of this VFX instance
        for vf in v_frames:
            vf_s = vf.convert("RGBA")
            if (vf_s.width, vf_s.height) != (vlw, vlh):
                vf_s = vf_s.resize((vlw, vlh), resample=Image.Resampling.NEAREST)
            v_arr = np.array(vf_s, dtype=np.uint8)
            v_fg = v_arr[:, :, 3] > 0
            if np.any(v_fg):
                vys, vxs = np.where(v_fg)
                min_x = min(min_x, v_tl_x + int(vxs.min()))
                min_y = min(min_y, v_tl_y + int(vys.min()))
                max_x = max(max_x, v_tl_x + int(vxs.max()) + 1)
                max_y = max(max_y, v_tl_y + int(vys.max()) + 1)
        resolved_anchors_rel.append(
            {
                "instance_index": int(vl.get("instance_index", idx)),
                "instance_id": str(vl.get("instance_id") or f"vfx_inst_{idx:02d}:{vl.get('effect_id', '')}"),
                "effect_id": str(vl.get("effect_id") or ""),
                "layer_order": "behind"
                if str(vl.get("layer_order") if vl.get("layer_order") is not None else vl.get("layer", "front")).strip().lower()
                in _BEHIND_LAYER_NAMES
                else "front",
                **anc,
            }
        )

    shift_x = -min_x
    shift_y = -min_y
    cw = max(1, max_x - min_x)
    ch = max(1, max_y - min_y)
    body_root_xy = [shift_x, shift_y]
    body_tl_xy = [shift_x - eff_lpx, shift_y - lpy]

    resolved_anchors_abs: list[dict[str, Any]] = []
    for ra in resolved_anchors_rel:
        item = dict(ra)
        item["anchor_xy_logical"] = [
            round(ra["anchor_xy_logical"][0] + shift_x, 3),
            round(ra["anchor_xy_logical"][1] + shift_y, 3),
        ]
        item["vfx_origin_xy_logical"] = [
            int(ra["vfx_origin_xy_logical"][0] + shift_x),
            int(ra["vfx_origin_xy_logical"][1] + shift_y),
        ]
        resolved_anchors_abs.append(item)

    return {
        "canvas_size": [cw, ch],
        "body_root_xy": body_root_xy,
        "body_tl_xy": body_tl_xy,
        "facing": eff_facing,
        "flipped_x": flipped_x,
        "stable_across_timeline": True,
        "resolved_anchors": resolved_anchors_abs,
    }


def render_anchor_overlay_png(
    composite_image: Image.Image,
    *,
    body_transform: dict[str, Any],
    viewport: dict[str, Any],
    out_path: Path,
    label: str = "",
) -> Path:
    """Render an anchor/landmark/foot-baseline diagnostic overlay PNG."""
    base = composite_image.convert("RGBA").copy()
    draw = ImageDraw.Draw(base)
    cw, ch = base.size
    rx, ry = int(viewport["body_root_xy"][0]), int(viewport["body_root_xy"][1])
    btx, bty = int(viewport["body_tl_xy"][0]), int(viewport["body_tl_xy"][1])
    u_scale = float(body_transform["uniform_scale"])
    bx0, by0, bx1, by1 = (float(v) for v in body_transform["landmark_bbox"])
    lw = int(body_transform["logical_size"][0])
    if viewport.get("flipped_x"):
        lx0, lx1 = lw - bx1 * u_scale, lw - bx0 * u_scale
    else:
        lx0, lx1 = bx0 * u_scale, bx1 * u_scale
    ly0, ly1 = by0 * u_scale, by1 * u_scale

    # Foot baseline line (cyan)
    draw.line([(0, ry), (cw - 1, ry)], fill=(0, 230, 255, 220), width=1)
    # Body landmark bbox (yellow)
    draw.rectangle([btx + lx0, bty + ly0, btx + lx1, bty + ly1], outline=(255, 220, 40, 220), width=1)
    # Root / ground pivot crosshair (lime)
    draw.line([(rx - 5, ry), (rx + 5, ry)], fill=(60, 255, 100, 255), width=2)
    draw.line([(rx, ry - 5), (rx, ry + 5)], fill=(60, 255, 100, 255), width=2)

    # VFX anchors (magenta / orange)
    for ra in viewport.get("resolved_anchors") or []:
        ax, ay = int(round(ra["anchor_xy_logical"][0])), int(round(ra["anchor_xy_logical"][1]))
        col = (255, 80, 220, 255) if ra["resolved_anchor"] != "ground" else (255, 170, 40, 255)
        draw.ellipse([ax - 4, ay - 4, ax + 4, ay + 4], outline=col, width=2)
        draw.text((ax + 6, max(2, ay - 6)), ra["resolved_anchor"], fill=col)

    if label:
        draw.text((4, 2), label, fill=(255, 255, 255, 240))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    base.save(out_path, format="PNG")
    return out_path


def render_logical_scale_strip_png(
    entries: list[tuple[str, Image.Image, dict[str, Any]]],
    out_path: Path,
) -> Path:
    """Render side-by-side logical-scale comparison strip aligned on one shared foot baseline."""
    if not entries:
        raise FactoryError("EMPTY_FRAME_REJECTED", "Cannot render empty scale comparison strip")
    pad = 16
    label_h = 22
    scaled_items: list[tuple[str, Image.Image, int]] = []
    max_above = 0
    max_below = 0
    for lbl, fr, bt in entries:
        t_fr = apply_body_transform_to_frame(fr, bt)
        lpy = int(bt["logical_pivot"][1])
        max_above = max(max_above, lpy)
        max_below = max(max_below, t_fr.height - lpy)
        scaled_items.append((lbl, t_fr, lpy))

    strip_h = label_h + pad + max_above + max_below + pad
    strip_w = pad + sum(it[1].width + pad for it in scaled_items)
    canvas = Image.new("RGBA", (max(1, strip_w), max(1, strip_h)), (24, 28, 36, 255))
    draw = ImageDraw.Draw(canvas)
    foot_y = label_h + pad + max_above
    draw.line([(0, foot_y), (strip_w - 1, foot_y)], fill=(0, 230, 255, 190), width=1)

    cur_x = pad
    for lbl, t_fr, lpy in scaled_items:
        dy = foot_y - lpy
        canvas.alpha_composite(t_fr, (cur_x, dy))
        draw.text((cur_x, 4), lbl, fill=(240, 244, 255, 255))
        cur_x += t_fr.width + pad

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, format="PNG")
    return out_path
