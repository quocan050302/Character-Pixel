"""Preview exports: transparent GIFs, contact sheets, and canonical comparisons."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

from character_pixel.config import atomic_write_bytes, resolve_contained_path
from character_pixel.pipeline.atlas_pack import encode_deterministic_png


def _rgba_to_transparent_gif_frame(
    rgba_img: Image.Image,
    transparent_key_rgb: tuple[int, int, int] = (0, 255, 0),
) -> Image.Image:
    """Quantize RGBA sprite frame to 255 colors + index 0 reserved for transparent key RGB.

    Using #00FF00 as the GIF transparency index avoids dropping purple/gold/magenta pixels.
    """
    arr = np.array(rgba_img.convert("RGBA"), dtype=np.uint8)
    opaque = arr[:, :, 3] >= 128

    # Composite onto transparent_key_rgb for clean quantization of opaque pixels only
    rgb_only = arr[:, :, :3].copy()
    rgb_only[~opaque] = np.array(transparent_key_rgb, dtype=np.uint8)
    rgb_im = Image.fromarray(rgb_only, mode="RGB")

    # Quantize to 255 colors using MEDIANCUT, then shift indices by +1 so index 0 is transparent
    quant = rgb_im.quantize(colors=255, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    src_pal = quant.getpalette() or [0] * 768
    src_idx = np.array(quant, dtype=np.uint8)

    new_pal = [transparent_key_rgb[0], transparent_key_rgb[1], transparent_key_rgb[2]] + src_pal[: 255 * 3]
    if len(new_pal) < 768:
        new_pal.extend([0] * (768 - len(new_pal)))

    out_idx = np.where(opaque, (src_idx.astype(np.uint16) + 1).clip(1, 255).astype(np.uint8), np.uint8(0))
    pal_img = Image.fromarray(out_idx, mode="P")
    pal_img.putpalette(new_pal)
    return pal_img


def _encode_transparent_gif(
    frames: list[Image.Image],
    *,
    fps: float,
    loop: bool,
    transparent_key_rgb: tuple[int, int, int] = (0, 255, 0),
) -> bytes:
    pal_frames = [_rgba_to_transparent_gif_frame(fr, transparent_key_rgb) for fr in frames]
    duration_ms = max(20, int(round(1000.0 / max(0.1, float(fps)))))
    buf = io.BytesIO()
    pal_frames[0].save(
        buf,
        format="GIF",
        save_all=True,
        append_images=pal_frames[1:],
        duration=duration_ms,
        loop=0 if loop else 1,
        transparency=0,
        disposal=2,
        optimize=False,
    )
    return buf.getvalue()


def _load_state_frames_from_manifest(
    bundle_dir: Path,
    manifest: dict[str, Any],
) -> dict[str, list[Image.Image]]:
    pages_raw = manifest["pages"]
    page_paths: dict[int, Path] = {}
    if isinstance(pages_raw, list):
        for entry in pages_raw:
            page_paths[int(entry["index"])] = resolve_contained_path(bundle_dir, entry["path"])
    else:
        for k, entry in pages_raw.items():
            page_paths[int(k)] = resolve_contained_path(bundle_dir, entry["path"])

    loaded_pages: dict[int, Image.Image] = {}
    for p_idx, p_path in page_paths.items():
        with Image.open(p_path) as im:
            loaded_pages[p_idx] = im.convert("RGBA")

    out: dict[str, list[Image.Image]] = {}
    for st_name, st_meta in manifest["states"].items():
        st_frames: list[Image.Image] = []
        for x, y, w, h, p_idx in st_meta["frames"]:
            st_frames.append(loaded_pages[int(p_idx)].crop((x, y, x + w, y + h)))
        out[st_name] = st_frames
    return out


def _render_contact_sheet(
    state_frames: dict[str, list[Image.Image]],
    manifest: dict[str, Any],
) -> Image.Image:
    cell_w, cell_h = int(manifest["cell"][0]), int(manifest["cell"][1])
    pivot_x, pivot_y = int(manifest["pivot"][0]), int(manifest["pivot"][1])
    max_cols = max(len(frs) for frs in state_frames.values())
    row_count = len(state_frames)

    label_w = 136
    pad = 8
    header_h = 34
    canvas_w = label_w + max_cols * (cell_w + pad) + pad
    canvas_h = header_h + row_count * (cell_h + pad) + pad

    sheet = Image.new("RGBA", (canvas_w, canvas_h), (10, 14, 30, 255))
    draw = ImageDraw.Draw(sheet)
    draw.text(
        (pad, 10),
        f"{manifest['id']} ({manifest['tier']}) | cell {cell_w}x{cell_h} | pivot {pivot_x},{pivot_y}",
        fill=(242, 208, 107, 255),
    )

    for r_idx, (st_name, frames) in enumerate(state_frames.items()):
        st_meta = manifest["states"][st_name]
        event_by_frame = {int(ev["frame"]): str(ev["name"]) for ev in st_meta.get("events", [])}
        row_y = header_h + r_idx * (cell_h + pad)

        draw.rectangle([pad, row_y, label_w - pad, row_y + cell_h - 1], fill=(18, 25, 52, 255), outline=(56, 84, 142, 255))
        draw.text((pad + 8, row_y + 12), st_name, fill=(104, 232, 255, 255))
        draw.text((pad + 8, row_y + 30), f"{len(frames)}f @ {st_meta['fps']}fps", fill=(210, 220, 240, 255))
        draw.text(
            (pad + 8, row_y + 48),
            "loop" if st_meta.get("loop") else ("hold" if st_meta.get("hold") else "once"),
            fill=(165, 178, 210, 255),
        )

        for c_idx, frame in enumerate(frames):
            cx = label_w + c_idx * (cell_w + pad)
            is_event = c_idx in event_by_frame
            border_col = (242, 208, 107, 255) if is_event else (42, 58, 98, 255)
            draw.rectangle([cx, row_y, cx + cell_w - 1, row_y + cell_h - 1], fill=(14, 18, 38, 255), outline=border_col)
            # Foot baseline guide
            draw.line([(cx + 1, row_y + pivot_y), (cx + cell_w - 2, row_y + pivot_y)], fill=(45, 92, 128, 160), width=1)
            sheet.alpha_composite(frame, (cx, row_y))
            tag = f"{c_idx}:{event_by_frame[c_idx]}" if is_event else str(c_idx)
            draw.text((cx + 4, row_y + 3), tag, fill=(242, 208, 107, 255) if is_event else (140, 160, 198, 255))

    return sheet


def _render_canonical_comparison(
    state_frames: dict[str, list[Image.Image]],
    manifest: dict[str, Any],
    canonical_path: Path | None,
) -> Image.Image:
    cell_w, cell_h = int(manifest["cell"][0]), int(manifest["cell"][1])
    pivot_x, pivot_y = int(manifest["pivot"][0]), int(manifest["pivot"][1])

    tiles: list[tuple[str, Image.Image]] = []
    if canonical_path is not None and canonical_path.is_file():
        with Image.open(canonical_path) as im:
            can_rgba = im.convert("RGBA")
        if can_rgba.size != (cell_w, cell_h):
            can_rgba = can_rgba.resize((cell_w, cell_h), resample=Image.Resampling.NEAREST)
        tiles.append(("canonical", can_rgba))

    for st_name, frames in state_frames.items():
        if frames:
            tiles.append((f"{st_name}[0]", frames[0]))

    pad = 10
    header_h = 34
    label_h = 22
    canvas_w = pad + len(tiles) * (cell_w + pad)
    canvas_h = header_h + cell_h + label_h + pad

    comp = Image.new("RGBA", (canvas_w, canvas_h), (8, 12, 26, 255))
    draw = ImageDraw.Draw(comp)
    draw.text(
        (pad, 10),
        f"Canonical & Cross-State Baseline Lock Comparison - {manifest['id']} (pivot y={pivot_y})",
        fill=(242, 208, 107, 255),
    )

    for idx, (label, tile_img) in enumerate(tiles):
        tx = pad + idx * (cell_w + pad)
        ty = header_h
        is_can = idx == 0 and label == "canonical"
        outline = (104, 232, 255, 255) if is_can else (56, 76, 122, 255)
        draw.rectangle([tx, ty, tx + cell_w - 1, ty + cell_h - 1], fill=(16, 22, 46, 255), outline=outline)
        # Shared foot baseline & vertical center pivot guides
        draw.line([(tx + 1, ty + pivot_y), (tx + cell_w - 2, ty + pivot_y)], fill=(255, 198, 70, 200), width=1)
        draw.line([(tx + pivot_x, ty + 1), (tx + pivot_x, ty + cell_h - 2)], fill=(70, 140, 180, 120), width=1)
        comp.alpha_composite(tile_img, (tx, ty))
        draw.text((tx + 4, ty + cell_h + 4), label, fill=(104, 232, 255, 255) if is_can else (220, 228, 245, 255))

    return comp


def export_previews(
    bundle_dir: Path,
    manifest: dict[str, Any],
    *,
    canonical_path: Path | None = None,
    transparent_key_rgb: tuple[int, int, int] = (0, 255, 0),
) -> dict[str, Any]:
    """Export transparent GIFs, contact sheet, and canonical comparison inside bundle_dir."""
    root = bundle_dir.resolve()
    state_frames = _load_state_frames_from_manifest(root, manifest)

    gif_paths: dict[str, str] = {}
    for st_name, frames in state_frames.items():
        st_meta = manifest["states"][st_name]
        gif_bytes = _encode_transparent_gif(
            frames,
            fps=float(st_meta["fps"]),
            loop=bool(st_meta.get("loop", False)),
            transparent_key_rgb=transparent_key_rgb,
        )
        rel_gif = f"gifs/{st_name}.gif"
        atomic_write_bytes(root / rel_gif, gif_bytes)
        gif_paths[st_name] = rel_gif

    contact_rel = "previews/contact_sheet.png"
    contact_img = _render_contact_sheet(state_frames, manifest)
    atomic_write_bytes(root / contact_rel, encode_deterministic_png(contact_img))

    comparison_rel = "previews/canonical_comparison.png"
    comparison_img = _render_canonical_comparison(state_frames, manifest, canonical_path)
    atomic_write_bytes(root / comparison_rel, encode_deterministic_png(comparison_img))

    return {
        "gifs": gif_paths,
        "contact_sheet": contact_rel,
        "canonical_comparison": comparison_rel,
        "transparent_key_rgb": list(transparent_key_rgb),
    }
