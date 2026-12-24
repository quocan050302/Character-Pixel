"""Profile-driven Roblox-compatible sprite atlas bundle exporter for Character-Pixel."""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any

from PIL import Image

from character_pixel.config import KNOWN_ACTION_EVENTS
from character_pixel.exporters.generic import (
    _check_case_collisions,
    _check_overwrite_guard,
    _load_manifest,
    _resolve_identity,
    _resolve_page_entries,
    _write_json,
    _write_sha256sums,
    sha256_file,
)
from character_pixel.pipeline.profiles import check_manifest_against_profile, load_profile
from character_pixel.pipeline.validate import _rect_gutter_violation, _rects_overlap

MAX_PAGE_DIM = 1024
_ASCII_SNAKE_RE = re.compile(r"^[a-z][a-z0-9_]*$")

# Default legacy 9-state row order (loaded authoritatively from configs/profiles/apl_legacy_9state.json)
CANONICAL_9_STATES: tuple[str, ...] = (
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

STATE_DEFAULTS: dict[str, dict[str, Any]] = {
    "idle": {"fps": 8, "loop": True, "hold": False, "events": []},
    "run": {"fps": 10, "loop": True, "hold": False, "events": []},
    "attack": {"fps": 12, "loop": False, "hold": False, "events": [{"name": "hit", "frame": 3}]},
    "cast": {"fps": 12, "loop": False, "hold": False, "events": [{"name": "charge", "frame": 2}]},
    "ultimate": {"fps": 12, "loop": False, "hold": False, "events": [{"name": "hit", "frame": 3}]},
    "hit": {"fps": 12, "loop": False, "hold": False, "events": []},
    "defeat": {"fps": 10, "loop": False, "hold": True, "events": []},
    "victory": {"fps": 8, "loop": True, "hold": False, "events": []},
    "awaken": {"fps": 8, "loop": False, "hold": False, "events": [{"name": "charge", "frame": 2}]},
}

ALIAS_FALLBACKS: dict[str, tuple[str, ...]] = {
    "idle": ("victory", "run"),
    "run": ("idle",),
    "attack": ("cast", "ultimate", "idle"),
    "cast": ("attack", "ultimate", "idle"),
    "ultimate": ("attack", "cast", "idle"),
    "hit": ("idle",),
    "defeat": ("hit", "idle"),
    "victory": ("idle",),
    "awaken": ("cast", "idle"),
}


def _page_filename(stem: str, page_index: int) -> str:
    """Return canonical deterministic page filename: <stem>.png, <stem>_1.png, ..."""
    if page_index == 0:
        return f"{stem}.png"
    return f"{stem}_{page_index}.png"


def _normalize_and_validate_events(
    raw_events: Any,
    state_name: str,
    frame_count: int,
    *,
    allowed_events: frozenset[str] = KNOWN_ACTION_EVENTS,
    preview_clamp_events: bool = False,
) -> tuple[list[dict[str, Any]], bool]:
    """Validate events strictly (reject unknown, duplicate, or out-of-range unless explicit preview clamp)."""
    events: list[dict[str, Any]] = []
    if isinstance(raw_events, dict):
        for frame_key, event_name in raw_events.items():
            try:
                f_idx = int(frame_key)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"State {state_name!r} has invalid event frame key: {frame_key!r}") from exc
            events.append({"name": str(event_name), "frame": f_idx})
    elif isinstance(raw_events, list):
        for entry in raw_events:
            if not isinstance(entry, dict) or "name" not in entry or "frame" not in entry:
                raise ValueError(f"State {state_name!r} has malformed event entry: {entry!r}")
            f_idx = entry["frame"]
            if isinstance(f_idx, bool) or not isinstance(f_idx, int):
                raise ValueError(f"State {state_name!r} event frame must be int, got {f_idx!r}")
            events.append({"name": str(entry["name"]), "frame": int(f_idx)})
    elif raw_events is None:
        return [], False
    else:
        raise ValueError(f"State {state_name!r} events must be list or dict, got {type(raw_events).__name__}")

    seen_pairs: set[tuple[str, int]] = set()
    seen_frames: set[int] = set()
    validated: list[dict[str, Any]] = []
    clamped_any = False

    for ev in events:
        name = ev["name"]
        frame_idx = ev["frame"]
        if not _ASCII_SNAKE_RE.match(name):
            raise ValueError(f"State {state_name!r} event name must be ASCII snake_case: {name!r}")
        if name not in allowed_events:
            raise ValueError(
                f"State {state_name!r} contains unknown action event {name!r}; "
                f"allowed: {', '.join(sorted(allowed_events))}"
            )
        pair = (name, frame_idx)
        if pair in seen_pairs:
            raise ValueError(f"State {state_name!r} contains duplicate event {pair}")
        if frame_idx in seen_frames:
            raise ValueError(
                f"State {state_name!r} contains multiple events on frame {frame_idx} "
                "(legacy pack dict supports at most one event per frame)"
            )
        seen_pairs.add(pair)
        seen_frames.add(frame_idx)

        if frame_idx < 0 or frame_idx >= frame_count:
            if preview_clamp_events:
                clamped_any = True
                continue
            raise ValueError(
                f"State {state_name!r} event {name!r} frame {frame_idx} out of range [0, {frame_count - 1}]; "
                "silent event clamping is forbidden."
            )
        validated.append({"name": name, "frame": frame_idx})

    validated.sort(key=lambda e: (e["frame"], e["name"]))
    return validated, clamped_any


def _events_to_pack_dict(events: list[dict[str, Any]]) -> dict[str, str]:
    """Convert validated event list to pack.py format {"3": "hit"} (rejecting collisions)."""
    result: dict[str, str] = {}
    for ev in events:
        key = str(int(ev["frame"]))
        if key in result:
            raise ValueError(f"Duplicate event frame key collision in pack dict: frame {key}")
        result[key] = str(ev["name"])
    return result


def _resolve_alias_source(target_state: str, available_states: dict[str, Any]) -> str:
    for candidate in ALIAS_FALLBACKS.get(target_state, ("idle",)):
        if candidate in available_states:
            return candidate
    if "idle" in available_states:
        return "idle"
    return sorted(available_states.keys())[0]


def _render_rects_preview_luau(
    actor_id: str,
    state_order: tuple[str, ...],
    cell: list[int],
    pivot: list[int],
    pages: list[dict[str, Any]],
    states: dict[str, dict[str, Any]],
    gates: dict[str, Any],
) -> str:
    """Render a standalone Luau module table for isolated Studio preview."""
    production_ready = bool(gates["production_ready"])
    lines: list[str] = [
        "-- Auto-generated by Character-Pixel Roblox exporter.",
        "-- Standalone preview table (rects + metadata) for PreviewHarness.client.luau.",
        "-- Zero game dependencies; original public tooling output.",
        "",
        "local RectsPreview = {",
        f'\tId = "{actor_id}",',
        f"\tCell = {{ {int(cell[0])}, {int(cell[1])} }},",
        f"\tPivot = {{ {int(pivot[0])}, {int(pivot[1])} }},",
        f"\tNormalizedPivot = {{ {pivot[0] / cell[0]:.6f}, {pivot[1] / cell[1]:.6f} }},",
        f"\tTechnicalExportValid = {'true' if gates['technical_export_valid'] else 'false'},",
        f"\tContractCompatible = {'true' if gates['contract_compatible'] else 'false'},",
        f"\tOwnerApproved = {'true' if gates['owner_approved'] else 'false'},",
        f"\tProductionReady = {'true' if production_ready else 'false'},",
        f'\tRuntimeContractStatus = "{gates["runtime_contract_status"]}",',
        "\tPages = {",
    ]
    for page in pages:
        page_key = str(page["index"])
        lines.append(
            f'\t\t["{page_key}"] = {{ '
            f'filename = "{page["filename"]}", '
            f'width = {page["width"]}, '
            f'height = {page["height"]}, '
            f'sha256 = "{page["sha256"]}" '
            f"}},",
        )
    lines.append("\t},")
    lines.append("\tStates = {")

    for state_name in state_order:
        st = states[state_name]
        lines.append(f"\t\t{state_name} = {{")
        lines.append(f"\t\t\tfps = {st['fps']},")
        lines.append(f"\t\t\tloop = {'true' if st['loop'] else 'false'},")
        lines.append(f"\t\t\thold = {'true' if st['hold'] else 'false'},")
        lines.append(f"\t\t\tisAlias = {'true' if st['is_alias'] else 'false'},")
        if st.get("alias_of"):
            lines.append(f'\t\t\taliasOf = "{st["alias_of"]}",')
        lines.append(f"\t\t\tproductionReady = {'true' if st['production_ready'] else 'false'},")

        if st["events"]:
            lines.append("\t\t\tevents = {")
            for ev in st["events"]:
                lines.append(f'\t\t\t\t{{ name = "{ev["name"]}", frame = {int(ev["frame"])} }},')
            lines.append("\t\t\t},")
        else:
            lines.append("\t\t\tevents = {},")

        lines.append("\t\t\tframes = {")
        for x, y, w, h, page_idx in st["frames"]:
            lines.append(
                f'\t\t\t\t{{ x = {x}, y = {y}, w = {w}, h = {h}, pageKey = "{page_idx}" }},'
            )
        lines.append("\t\t\t},")
        lines.append("\t\t},")

    lines.append("\t},")
    lines.append("}")
    lines.append("")
    lines.append("return RectsPreview")
    lines.append("")
    return "\n".join(lines)


def export_roblox(
    bundle_dir: Path,
    out_dir: Path,
    allow_aliases: bool = False,
    *,
    profile: str = "apl_legacy_9state",
    allow_overwrite: bool = False,
    owner_approved: bool = False,
    preview_policy: str | None = None,
    identity: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Export a profile-driven Roblox-compatible sprite bundle with decoupled fail-closed gates.

    Enforces:
        - Config-driven target profile (default ``apl_legacy_9state``; also supports
          ``authoring_highres`` and ``apl_a85_candidate``).
        - ``apl_a85_candidate`` NEVER fake-aliases role states into the legacy 9-row catalog
          and marks ``runtime_contract_status="BLOCKED_RUNTIME_CONTRACT"``.
        - No silent event clamping (requires explicit ``preview_policy="clamp_events"``).
        - Strict ordered page indices, <= 1024x1024, actual >= 1px gutter verification.
        - Rejects duplicate events, unknown events, case collisions, and unapproved overwrites.
        - Decoupled ``technical_export_valid``, ``contract_compatible``, ``owner_approved``,
          and ``production_ready`` (fail-closed: never auto-sets ``production_ready=True``).
    """
    bundle_dir = Path(bundle_dir)
    out_dir = Path(out_dir)
    manifest = _load_manifest(bundle_dir)
    prof = load_profile(profile)

    actor_id = str(manifest["id"])
    if not _ASCII_SNAKE_RE.match(actor_id):
        raise ValueError(f"Actor id must be ASCII snake_case: {actor_id!r}")

    resolved_identity = _resolve_identity(actor_id, manifest, identity)
    stem = resolved_identity["filename_stem"]

    cell = [int(manifest.get("cell", [192, 192])[0]), int(manifest.get("cell", [192, 192])[1])]
    pivot = [int(manifest.get("pivot", [96, 184])[0]), int(manifest.get("pivot", [96, 184])[1])]
    gutter = int(manifest.get("gutter", 0))
    tier = str(manifest.get("tier", "standard"))
    license_field = manifest.get("license", "UNKNOWN")

    if cell[0] <= 0 or cell[1] <= 0:
        raise ValueError(f"Invalid cell dimensions: {cell}")

    source_states = manifest.get("states")
    if not isinstance(source_states, dict) or not source_states:
        raise ValueError("Manifest contains no animation states")
    _check_case_collisions(list(source_states.keys()), "state names")

    # Never allow fake-aliasing role-based candidate states into legacy 9-row catalog
    if prof.profile_id == "apl_a85_candidate":
        required_order = prof.tier_role_states.get(tier, prof.row_order)
        if allow_aliases and not prof.allow_fake_legacy_alias:
            raise ValueError(
                "Refusing to fake-alias A8.5 role states into legacy 9-row catalog; "
                "profile 'apl_a85_candidate' is BLOCKED_RUNTIME_CONTRACT."
            )
        missing_states = [s for s in required_order if s not in source_states]
        if missing_states:
            raise ValueError(
                f"Missing role states for profile '{prof.profile_id}' ({tier}): {', '.join(missing_states)}"
            )
        target_state_order = tuple(required_order)
    else:
        target_state_order = prof.row_order
        missing_states = [s for s in target_state_order if s not in source_states]
        if missing_states and not allow_aliases:
            missing_str = ", ".join(missing_states)
            raise ValueError(
                f"Missing canonical Roblox states for {actor_id!r}: {missing_str}. "
                "Provide all 9 authored states or pass allow_aliases=True for explicit non-production aliases."
            )

    raw_pages = _resolve_page_entries(bundle_dir, manifest)
    planned_pages = [_page_filename(stem, i) for i in range(len(raw_pages))]
    _check_case_collisions(planned_pages, "exported page filenames")
    planned_files = [
        f"{stem}.json",
        "catalog_mapping.json",
        "RectsPreview.luau",
        "SHA256SUMS.txt",
        *planned_pages,
    ]
    _check_overwrite_guard(out_dir, planned_files, allow_overwrite=allow_overwrite)

    # Validate page dimensions and prepare metadata before mutating output dir
    page_index_map: dict[int, int] = {}
    page_dims_by_idx: dict[int, tuple[int, int]] = {}
    staged_page_sources: list[tuple[int, str, Path, int, int]] = []
    max_w, max_h = prof.max_atlas_size
    for new_idx, (old_idx, _orig_name, src_path) in enumerate(raw_pages):
        with Image.open(src_path) as img:
            width, height = img.size
        if width <= 0 or height <= 0 or width > min(MAX_PAGE_DIM, max_w) or height > min(MAX_PAGE_DIM, max_h):
            raise ValueError(
                f"Atlas page {src_path.name} has dimensions {width}x{height}, "
                f"exceeding max {min(MAX_PAGE_DIM, max_w)}x{min(MAX_PAGE_DIM, max_h)}"
            )
        dst_name = _page_filename(stem, new_idx)
        page_index_map[old_idx] = new_idx
        page_dims_by_idx[new_idx] = (width, height)
        staged_page_sources.append((new_idx, dst_name, src_path, width, height))

    def remap_and_check_frames(frames: list[Any], state_name: str) -> list[list[int]]:
        if not isinstance(frames, list) or not frames:
            raise ValueError(f"State {state_name!r} has no frames")
        out_frames: list[list[int]] = []
        for fi, frame in enumerate(frames):
            if not isinstance(frame, (list, tuple)) or len(frame) != 5:
                raise ValueError(f"State {state_name!r} frame {fi} must be [x, y, w, h, page_index]")
            x, y, w, h, old_page_idx = (int(v) for v in frame)
            if old_page_idx not in page_index_map:
                raise ValueError(
                    f"State {state_name!r} frame {fi} references unknown page index {old_page_idx}"
                )
            new_page_idx = page_index_map[old_page_idx]
            pw, ph = page_dims_by_idx[new_page_idx]
            if x < 0 or y < 0 or w <= 0 or h <= 0 or (x + w) > pw or (y + h) > ph:
                raise ValueError(
                    f"State {state_name!r} frame {fi} rect [{x}, {y}, {w}, {h}] "
                    f"exceeds page {new_page_idx} bounds ({pw}x{ph})"
                )
            out_frames.append([x, y, w, h, new_page_idx])
        return out_frames

    allowed_events = prof.allowed_events if prof.allowed_events else KNOWN_ACTION_EVENTS
    preview_clamp_events = preview_policy == "clamp_events"

    pack_states: dict[str, dict[str, Any]] = {}
    catalog_states: dict[str, dict[str, Any]] = {}
    event_cues: list[dict[str, Any]] = []
    aliased_states: list[str] = []
    any_event_clamped = False
    vfx_sep_required = bool(manifest.get("vfx_separation_required", False))
    # Fail-closed: also inspect sibling build_report.json (for v1.0.0 manifests that omit vfx flags)
    report_path = bundle_dir / "build_report.json"
    if not vfx_sep_required and report_path.is_file():
        try:
            import json as _json
            _rep = _json.loads(report_path.read_text(encoding="utf-8"))
            _norm = _rep.get("normalization", {}) if isinstance(_rep, dict) else {}
            if isinstance(_norm, dict):
                _vfx_list = (_norm.get("summary") or {}).get("vfx_separation_required_states") or []
                if _vfx_list:
                    vfx_sep_required = True
                for _st_qc in (_norm.get("states") or {}).values():
                    if isinstance(_st_qc, dict) and _st_qc.get("vfx_separation_required"):
                        vfx_sep_required = True
                        break
        except (OSError, ValueError):
            pass
    non_alias_rects_by_page: dict[int, list[tuple[tuple[int, int, int, int], str]]] = {}

    # Validate & build state entries BEFORE writing any files to out_dir
    for state_name in target_state_order:
        defaults = STATE_DEFAULTS.get(state_name, {"fps": 10, "loop": False, "hold": False, "events": []})
        if state_name in source_states:
            src_st = source_states[state_name]
            is_alias = bool(src_st.get("is_alias", False))
            alias_of = src_st.get("alias_of") if is_alias else None
            if src_st.get("vfx_separation_required"):
                vfx_sep_required = True
            frames = remap_and_check_frames(src_st["frames"], state_name)
            fps = src_st.get("fps", defaults["fps"])
            loop = bool(src_st.get("loop", defaults["loop"]))
            hold = bool(src_st.get("hold", defaults["hold"]))
            events, clamped_here = _normalize_and_validate_events(
                src_st.get("events", defaults["events"]),
                state_name,
                len(frames),
                allowed_events=allowed_events,
                preview_clamp_events=preview_clamp_events,
            )
            any_event_clamped = any_event_clamped or clamped_here
        else:
            src_name = _resolve_alias_source(state_name, source_states)
            src_st = source_states[src_name]
            is_alias = True
            alias_of = src_name
            frames = remap_and_check_frames(src_st["frames"], f"{state_name}<-{src_name}")
            fps = defaults["fps"]
            loop = defaults["loop"]
            hold = defaults["hold"]
            events, clamped_here = _normalize_and_validate_events(
                defaults["events"],
                state_name,
                len(frames),
                allowed_events=allowed_events,
                preview_clamp_events=True if allow_aliases else False,
            )
            any_event_clamped = any_event_clamped or clamped_here

        # Enforce actual min_gutter_px (default 1px) across non-aliased rects on each page
        if not is_alias:
            for fi, (x, y, w, h, p_idx) in enumerate(frames):
                rect = (x, y, w, h)
                label = f"{state_name}[{fi}]"
                prev = non_alias_rects_by_page.setdefault(p_idx, [])
                for other_rect, other_label in prev:
                    if _rects_overlap(rect, other_rect):
                        raise ValueError(f"Rect {label} overlaps {other_label} on page {p_idx}")
                    if _rect_gutter_violation(rect, other_rect, prof.min_gutter_px):
                        raise ValueError(
                            f"Rect {label} and {other_label} on page {p_idx} violate "
                            f"profile '{prof.profile_id}' min gutter {prof.min_gutter_px}px"
                        )
                prev.append((rect, label))

        if is_alias:
            aliased_states.append(state_name)

        for ev in events:
            event_cues.append(
                {
                    "state": state_name,
                    "frame": int(ev["frame"]),
                    "cue": str(ev["name"]),
                    "authority": "presentation_only",
                }
            )

        pack_entry: dict[str, Any] = {
            "frames": frames,
            "fps": fps,
            "loop": loop,
            "events": _events_to_pack_dict(events),
        }
        if hold:
            pack_entry["hold"] = True
        if is_alias:
            pack_entry["is_alias"] = True
            pack_entry["alias_of"] = alias_of
            pack_entry["production_ready"] = False
        pack_states[state_name] = pack_entry

        catalog_states[state_name] = {
            "fps": fps,
            "loop": loop,
            "hold": hold,
            "frame_count": len(frames),
            "events": events,
            "is_alias": is_alias,
            "production_ready": False,  # Updated after computing fail-closed gates below
            **({"alias_of": alias_of} if is_alias and alias_of else {}),
        }

    # Check compatibility against versioned target profile
    effective_preview_policy = preview_policy or ("allow_aliases" if (allow_aliases and aliased_states) else None)
    profile_check = check_manifest_against_profile(
        manifest,
        prof,
        preview_policy=effective_preview_policy,
        allow_aliases=allow_aliases,
    )

    runtime_status = prof.runtime_contract_status
    technical_export_valid = True
    contract_compatible = bool(
        profile_check["contract_compatible"]
        and not aliased_states
        and not any_event_clamped
        and runtime_status != "BLOCKED_RUNTIME_CONTRACT"
    )
    resolved_owner_approved = bool(owner_approved)
    overall_production_ready = bool(
        technical_export_valid
        and contract_compatible
        and resolved_owner_approved
        and not aliased_states
        and not vfx_sep_required
        and runtime_status != "BLOCKED_RUNTIME_CONTRACT"
    )

    block_reasons: list[str] = []
    if not contract_compatible:
        block_reasons.append("contract_incompatible")
    if not resolved_owner_approved:
        block_reasons.append("owner_approval_missing")
    if aliased_states:
        block_reasons.append("contains_aliased_states")
    if any_event_clamped:
        block_reasons.append("events_clamped_under_preview_policy")
    if vfx_sep_required:
        block_reasons.append("vfx_separation_required")
    if runtime_status == "BLOCKED_RUNTIME_CONTRACT":
        block_reasons.append("BLOCKED_RUNTIME_CONTRACT")

    gates = {
        "technical_export_valid": technical_export_valid,
        "contract_compatible": contract_compatible,
        "owner_approved": resolved_owner_approved,
        "production_ready": overall_production_ready,
        "runtime_contract_status": runtime_status,
        "unsupported_for_production": bool(not contract_compatible or aliased_states or effective_preview_policy),
        "block_reasons": block_reasons,
    }

    for st_name in target_state_order:
        catalog_states[st_name]["production_ready"] = bool(
            overall_production_ready and not catalog_states[st_name]["is_alias"]
        )

    # All fail-closed checks passed -> write output artifacts
    out_dir.mkdir(parents=True, exist_ok=True)

    exported_pages: list[dict[str, Any]] = []
    pack_pages_map: dict[str, str] = {}
    for new_idx, dst_name, src_path, width, height in staged_page_sources:
        dst_path = out_dir / dst_name
        shutil.copy2(src_path, dst_path)
        digest = sha256_file(dst_path)
        pack_pages_map[dst_name] = digest
        exported_pages.append(
            {
                "index": new_idx,
                "key": str(new_idx),
                "filename": dst_name,
                "width": width,
                "height": height,
                "sha256": digest,
                "asset_id": "",
            }
        )

    # Guard pack.py page ordering: sort_keys=True reorders foo_10.png before foo_2.png
    if len(exported_pages) > 10:
        raise ValueError(
            f"Legacy pack.py dict format supports at most 10 pages without lexicographic index reordering; got {len(exported_pages)}"
        )
    pack_json: dict[str, Any] = {
        "id": stem,
        "cell": cell,
        "gutter": gutter,
        "pivot": pivot,
        "license": license_field,
        "pages": pack_pages_map,
        "states": pack_states,
    }
    _write_json(out_dir / f"{stem}.json", pack_json)

    catalog_mapping: dict[str, Any] = {
        "schema_version": "2.0.0",
        "id": actor_id,
        "identity": resolved_identity,
        "profile": prof.profile_id,
        "profile_version": prof.profile_version,
        "runtime_contract_status": runtime_status,
        "tier": tier,
        "cell": cell,
        "pivot": pivot,
        "normalized_pivot": [round(pivot[0] / cell[0], 6), round(pivot[1] / cell[1], 6)],
        "technical_export_valid": gates["technical_export_valid"],
        "contract_compatible": gates["contract_compatible"],
        "owner_approved": gates["owner_approved"],
        "production_ready": gates["production_ready"],
        "unsupported_for_production": gates["unsupported_for_production"],
        "preview_policy": effective_preview_policy,
        "gates": gates,
        "profile_check": profile_check,
        "aliased_states": aliased_states,
        "event_cues": event_cues,
        "pages": exported_pages,
        "states": catalog_states,
    }
    _write_json(out_dir / "catalog_mapping.json", catalog_mapping)

    rects_luau = _render_rects_preview_luau(
        actor_id=actor_id,
        state_order=target_state_order,
        cell=cell,
        pivot=pivot,
        pages=exported_pages,
        states={
            s: {
                "frames": pack_states[s]["frames"],
                "fps": catalog_states[s]["fps"],
                "loop": catalog_states[s]["loop"],
                "hold": catalog_states[s]["hold"],
                "events": catalog_states[s]["events"],
                "is_alias": catalog_states[s]["is_alias"],
                "alias_of": catalog_states[s].get("alias_of"),
                "production_ready": catalog_states[s]["production_ready"],
            }
            for s in target_state_order
        },
        gates=gates,
    )
    (out_dir / "RectsPreview.luau").write_text(rects_luau, encoding="utf-8", newline="\n")

    sums_path = _write_sha256sums(out_dir)
    total_files = sum(1 for p in out_dir.rglob("*") if p.is_file())

    return {
        "target": "roblox",
        "id": actor_id,
        "identity": resolved_identity,
        "profile": prof.profile_id,
        "profile_version": prof.profile_version,
        "runtime_contract_status": runtime_status,
        "out_dir": str(out_dir),
        "pages": [p["filename"] for p in exported_pages],
        "states": list(target_state_order),
        "missing_states": missing_states,
        "aliased_states": aliased_states,
        "technical_export_valid": gates["technical_export_valid"],
        "contract_compatible": gates["contract_compatible"],
        "owner_approved": gates["owner_approved"],
        "production_ready": gates["production_ready"],
        "unsupported_for_production": gates["unsupported_for_production"],
        "gates": gates,
        "pack_json": f"{stem}.json",
        "catalog_mapping": "catalog_mapping.json",
        "rects_preview": "RectsPreview.luau",
        "file_count": total_files,
        "sha256sums": sums_path.name,
    }
