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
    """Render an additive Luau Rects patch snippet (never a full file overwrite).

    The ``actors.<stem>`` block matches the 9-row positional runtime layout
    expected by APL ``src/client/Rects.luau``: each row is a 1-based array of
    ``{ x, y, w, h, "<page_stem>" }`` tuples in canonical 9-state order.
    """
    filename_stem = identity["filename_stem"]
    page_stem_by_idx = {int(p["index"]): str(p["stem"]) for p in pages}
    lines: list[str] = [
        "-- Auto-generated additive Rects patch snippet by Character-Pixel APL bridge.",
        f"-- Target module to merge into (DO NOT wholesale-replace with RectsPreview.luau): {RECTS_LUAU_PATH}",
        f"-- Actor: {identity['actor_id']} | Content: {identity['content_id']} | Variant: {identity['variant']}",
        f"-- ProductionReady: {'true' if production_ready else 'false'}",
        "",
        "local PatchEntry = {",
        "\tactors = {",
        f"\t\t{filename_stem} = {{",
    ]

    # Exact 9-row positional array: { x, y, w, h, "<page_stem>" }
    for row_idx, state_name in enumerate(LEGACY_9_STATES, start=1):
        st = states[state_name]
        lines.append(f"\t\t\t-- Row {row_idx}: {state_name} (fps={st['fps']}, loop={'true' if st['loop'] else 'false'}, hold={'true' if st['hold'] else 'false'})")
        lines.append("\t\t\t{")
        for x, y, w, h, p_idx in st["frames"]:
            p_stem = page_stem_by_idx[int(p_idx)]
            lines.append(
                f'\t\t\t\t{{ {int(x)}, {int(y)}, {int(w)}, {int(h)}, "{p_stem}" }},'
            )
        lines.append("\t\t\t},")

    lines.append("\t\t},")
    lines.append("\t},")
    lines.append("\tmetadata = {")
    lines.append(f'\t\tspriteKey = "{identity["sprite_key"]}",')
    lines.append(f'\t\tactorId = "{identity["actor_id"]}",')
    lines.append(f'\t\tcontentId = "{identity["content_id"]}",')
    lines.append(f'\t\tastArtId = "{identity["ast_art_id"]}",')
    lines.append(f'\t\tfilenameStem = "{filename_stem}",')
    lines.append(f'\t\tvariant = "{identity["variant"]}",')
    lines.append(f"\t\tcell = {{ {int(cell[0])}, {int(cell[1])} }},")
    lines.append(f"\t\tpivot = {{ {int(pivot[0])}, {int(pivot[1])} }},")
    lines.append(f"\t\trenderSize = {{ {int(render_size[0])}, {int(render_size[1])} }},")
    lines.append(f"\t\tanchorPoint = {{ {anchor_point[0]:.6f}, {anchor_point[1]:.6f} }},")
    lines.append(f"\t\tproductionReady = {'true' if production_ready else 'false'},")
    lines.append("\t\tpages = {")
    for page in sorted(pages, key=lambda item: int(item["index"])):
        lines.append(
            f'\t\t\t["{page["index"]}"] = {{ '
            f'filename = "{page["staged_filename"]}", '
            f'stem = "{page["stem"]}", '
            f'width = {int(page["width"])}, '
            f'height = {int(page["height"])}, '
            f'sha256 = "{page["sha256"]}" '
            f"}},",
        )
    lines.append("\t\t},")
    lines.append("\t\tstateNames = { " + ", ".join(f'"{s}"' for s in LEGACY_9_STATES) + " },")
    lines.append("\t\tevents = {")
    for state_name in LEGACY_9_STATES:
        events = states[state_name].get("events", [])
        if events:
            ev_items = ", ".join(f'{{ name = "{ev["name"]}", frame = {int(ev["frame"])} }}' for ev in events)
            lines.append(f"\t\t\t{state_name} = {{ {ev_items} }},")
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
    """Serialize deterministic pack.py-compatible <filename_stem>.json bytes.

    Preserves numeric page index insertion order in ``pages`` (so ``foo_10.png``
    never sorts ahead of ``foo_2.png`` when ``pack.py`` indexes ``list(m['pages'])``)
    while keeping all other dict keys explicitly sorted for byte determinism.
    """
    ordered_pages = sorted(pages, key=lambda p: int(p["index"]))
    pack_pages = {p["staged_filename"]: p["sha256"] for p in ordered_pages}
    pack_states: dict[str, dict[str, Any]] = {}
    for state_name in sorted(s for s in LEGACY_9_STATES if s in states):
        st = states[state_name]
        ev_sorted = sorted(st.get("events", []), key=lambda ev: (str(int(ev["frame"])), str(ev["name"])))
        ev_map = {str(int(ev["frame"])): str(ev["name"]) for ev in ev_sorted}
        entry: dict[str, Any] = {
            "events": ev_map,
            "fps": st["fps"],
            "frames": [[int(v) for v in fr] for fr in st["frames"]],
        }
        if st.get("hold"):
            entry["hold"] = True
        if st.get("is_alias"):
            entry["alias_of"] = st.get("alias_of")
            entry["is_alias"] = True
        entry["loop"] = bool(st["loop"])
        if st.get("is_alias"):
            entry["production_ready"] = False
        pack_states[state_name] = {k: entry[k] for k in sorted(entry.keys())}

    license_out = (
        {k: license_info[k] for k in sorted(license_info.keys())}
        if isinstance(license_info, dict)
        else license_info
    )
    payload = {
        "cell": [int(cell[0]), int(cell[1])],
        "gutter": int(gutter),
        "id": filename_stem,
        "license": license_out,
        "pages": pack_pages,
        "pivot": [int(pivot[0]), int(pivot[1])],
        "states": pack_states,
    }
    return (json.dumps(payload, indent=2, sort_keys=False, ensure_ascii=True) + "\n").encode("utf-8")
