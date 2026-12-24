"""Deterministic additive Luau/catalog patch generators for APL integration.

NEVER replaces src/client/Rects.luau wholesale with RectsPreview.luau.
All generated outputs are standalone reviewable patch artifacts with zero
timestamps, hostnames, or absolute paths.
"""

from __future__ import annotations

import json
from typing import Any

from character_pixel.integrations.apl.contract import (
    CATALOG_LUAU_PATH,
    LEGACY_9_STATES,
    RECTS_LUAU_PATH,
)


def render_rects_patch_luau(
    *,
    identity: dict[str, str],
    cell: list[int],
    pivot: list[int],
    pages: list[dict[str, Any]],
    states: dict[str, dict[str, Any]],
    production_ready: bool,
    render_size: list[int],
    anchor_point: list[float],
) -> str:
    """Render an additive Luau Rects patch snippet (never a full file overwrite)."""
    sprite_key = identity["sprite_key"]
    lines: list[str] = [
        "-- Auto-generated additive Rects patch snippet by Character-Pixel APL bridge.",
        f"-- Target module to merge into (DO NOT wholesale-replace with RectsPreview.luau): {RECTS_LUAU_PATH}",
        f"-- Actor: {identity['actor_id']} | Content: {identity['content_id']} | Variant: {identity['variant']}",
        f"-- ProductionReady: {'true' if production_ready else 'false'}",
        "",
        "local PatchEntry = {",
        f'\tspriteKey = "{sprite_key}",',
        f'\tactorId = "{identity["actor_id"]}",',
        f'\tcontentId = "{identity["content_id"]}",',
        f'\tastArtId = "{identity["ast_art_id"]}",',
        f'\tfilenameStem = "{identity["filename_stem"]}",',
        f'\tvariant = "{identity["variant"]}",',
        f"\tcell = {{ {int(cell[0])}, {int(cell[1])} }},",
        f"\tpivot = {{ {int(pivot[0])}, {int(pivot[1])} }},",
        f"\trenderSize = {{ {int(render_size[0])}, {int(render_size[1])} }},",
        f"\tanchorPoint = {{ {anchor_point[0]:.6f}, {anchor_point[1]:.6f} }},",
        f"\tproductionReady = {'true' if production_ready else 'false'},",
        "\tpages = {",
    ]
    for page in pages:
        lines.append(
            f'\t\t["{page["index"]}"] = {{ '
            f'filename = "{page["staged_filename"]}", '
            f'width = {int(page["width"])}, '
            f'height = {int(page["height"])}, '
            f'sha256 = "{page["sha256"]}" '
            f"}},",
        )
    lines.append("\t},")
    lines.append("\tstates = {")

    for state_name in LEGACY_9_STATES:
        if state_name not in states:
            continue
        st = states[state_name]
        lines.append(f"\t\t{state_name} = {{")
        lines.append(f"\t\t\tfps = {st['fps']},")
        lines.append(f"\t\t\tloop = {'true' if st['loop'] else 'false'},")
        lines.append(f"\t\t\thold = {'true' if st['hold'] else 'false'},")
        lines.append(f"\t\t\tisAlias = {'true' if st.get('is_alias', False) else 'false'},")
        if st.get("alias_of"):
            lines.append(f'\t\t\taliasOf = "{st["alias_of"]}",')
        events = st.get("events", [])
        if events:
            lines.append("\t\t\tevents = {")
            for ev in events:
                lines.append(f'\t\t\t\t{{ name = "{ev["name"]}", frame = {int(ev["frame"])} }},')
            lines.append("\t\t\t},")
        else:
            lines.append("\t\t\tevents = {},")
        lines.append("\t\t\tframes = {")
        for x, y, w, h, p_idx in st["frames"]:
            lines.append(
                f'\t\t\t\t{{ x = {int(x)}, y = {int(y)}, w = {int(w)}, h = {int(h)}, pageKey = "{int(p_idx)}" }},'
            )
        lines.append("\t\t\t},")
        lines.append("\t\t},")

    lines.append("\t},")
    lines.append("}")
    lines.append("")
    lines.append("return PatchEntry")
    lines.append("")
    return "\n".join(lines)


def build_catalog_patch(
    *,
    identity: dict[str, str],
    cell: list[int],
    pivot: list[int],
    pages: list[dict[str, Any]],
    states: dict[str, dict[str, Any]],
    production_ready: bool,
    render_size: list[int],
    anchor_point: list[float],
    preload: bool,
) -> dict[str, Any]:
    """Build deterministic additive catalog patch metadata."""
    state_summary: dict[str, dict[str, Any]] = {}
    for state_name in LEGACY_9_STATES:
        if state_name not in states:
            continue
        st = states[state_name]
        entry: dict[str, Any] = {
            "fps": st["fps"],
            "frame_count": len(st["frames"]),
            "loop": bool(st["loop"]),
            "hold": bool(st["hold"]),
            "events": list(st.get("events", [])),
            "is_alias": bool(st.get("is_alias", False)),
        }
        if st.get("alias_of"):
            entry["alias_of"] = str(st["alias_of"])
        state_summary[state_name] = entry

    return {
        "schema_version": "1.0.0",
        "patch_mode": "additive_merge_only",
        "target_catalog_path": CATALOG_LUAU_PATH,
        "target_rects_path": RECTS_LUAU_PATH,
        "identity": dict(identity),
        "cell": [int(cell[0]), int(cell[1])],
        "pivot": [int(pivot[0]), int(pivot[1])],
        "render_size": [int(render_size[0]), int(render_size[1])],
        "anchor_point": [round(float(anchor_point[0]), 6), round(float(anchor_point[1]), 6)],
        "preload": bool(preload),
        "production_ready": bool(production_ready),
        "pages": [
            {
                "index": int(p["index"]),
                "staged_path": p["staged_path"],
                "filename": p["staged_filename"],
                "stem": p["stem"],
                "width": int(p["width"]),
                "height": int(p["height"]),
                "sha256": p["sha256"],
                "asset_id": "",
            }
            for p in pages
        ],
        "states": state_summary,
    }


def serialize_pack_actor_json(
    *,
    filename_stem: str,
    cell: list[int],
    gutter: int,
    pivot: list[int],
    license_info: Any,
    pages: list[dict[str, Any]],
    states: dict[str, dict[str, Any]],
) -> bytes:
    """Serialize deterministic pack.py-compatible <filename_stem>.json bytes."""
    pack_pages = {p["staged_filename"]: p["sha256"] for p in pages}
    pack_states: dict[str, dict[str, Any]] = {}
    for state_name in LEGACY_9_STATES:
        if state_name not in states:
            continue
        st = states[state_name]
        ev_map = {str(int(ev["frame"])): str(ev["name"]) for ev in st.get("events", [])}
        entry: dict[str, Any] = {
            "frames": [[int(v) for v in fr] for fr in st["frames"]],
            "fps": st["fps"],
            "loop": bool(st["loop"]),
            "events": ev_map,
        }
        if st.get("hold"):
            entry["hold"] = True
        if st.get("is_alias"):
            entry["is_alias"] = True
            entry["alias_of"] = st.get("alias_of")
            entry["production_ready"] = False
        pack_states[state_name] = entry

    payload = {
        "id": filename_stem,
        "cell": [int(cell[0]), int(cell[1])],
        "gutter": int(gutter),
        "pivot": [int(pivot[0]), int(pivot[1])],
        "license": license_info,
        "pages": pack_pages,
        "states": pack_states,
    }
    return (json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("utf-8")
