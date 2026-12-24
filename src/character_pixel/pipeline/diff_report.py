"""Versioned decoded RGBA pixel hashing and deterministic bundle diff reporting."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from character_pixel.config import resolve_contained_path, sha256_bytes


def _load_manifest_or_legacy(bundle_dir: Path) -> tuple[dict[str, Any], str]:
    """Load manifest.json or legacy POC-03 *_animation.json from bundle_dir (read-only)."""
    root = Path(bundle_dir).resolve()
    manifest_path = root / "manifest.json"
    if manifest_path.is_file():
        return json.loads(manifest_path.read_text(encoding="utf-8")), "manifest"

    atlas_dir = root / "atlas"
    if atlas_dir.is_dir():
        candidates = sorted(atlas_dir.glob("*_animation.json"))
        if candidates:
            return json.loads(candidates[0].read_text(encoding="utf-8")), "legacy_poc"

    raise FileNotFoundError(f"No manifest.json or legacy *_animation.json found in {root.name}")


def _resolve_pages(root: Path, manifest: dict[str, Any], kind: str) -> dict[int, tuple[str, Path]]:
    raw_pages = manifest.get("pages")
    pages: dict[int, tuple[str, Path]] = {}

    def _locate(rel: str) -> Path:
        candidates = [
            rel,
            f"atlas/{rel}",
            f"atlas/{Path(rel).name}",
            rel.replace("-", "_"),
            f"atlas/{rel.replace('-', '_')}",
        ]
        for cand in candidates:
            try:
                p = resolve_contained_path(root, cand)
                if p.is_file():
                    return p
            except Exception:
                continue
        raise FileNotFoundError(f"Atlas page not found for {rel!r} in {root.name}")

    if isinstance(raw_pages, list):
        for entry in raw_pages:
            idx = int(entry["index"])
            rel = str(entry["path"])
            pages[idx] = (rel, _locate(rel))
    elif isinstance(raw_pages, dict):
        for pos, (key, value) in enumerate(raw_pages.items()):
            if isinstance(value, dict) and "path" in value:
                idx = int(key) if str(key).isdigit() else pos
                rel = str(value["path"])
                pages[idx] = (rel, _locate(rel))
            elif isinstance(value, str):
                # Legacy format: {"gate-warden_atlas.png": "<sha256>"}
                rel = str(key)
                pages[pos] = (rel, _locate(rel))
    else:
        raise ValueError(f"Unsupported pages format in {kind} manifest")
    return pages


def _frame_geometry(rgba: np.ndarray, pivot_x: int, pivot_y: int) -> dict[str, Any]:
    fg = rgba[:, :, 3] > 0
    if not np.any(fg):
        return {
            "empty": True,
            "bbox": None,
            "opaque_pixels": 0,
            "foot_y": None,
            "foot_drift_px": None,
            "bbox_cx": None,
        }
    ys, xs = np.where(fg)
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    return {
        "empty": False,
        "bbox": [x0, y0, x1 - x0, y1 - y0],
        "opaque_pixels": int(fg.sum()),
        "foot_y": y1,
        "foot_drift_px": y1 - pivot_y,
        "bbox_cx": round(0.5 * (x0 + x1), 2),
        "center_drift_px": round(0.5 * (x0 + x1) - pivot_x, 2),
    }


def compute_bundle_pixel_hashes(
    bundle_dir: Path,
    *,
    version_label: str | None = None,
) -> dict[str, Any]:
    """Compute deterministic decoded RGBA pixel hashes for a bundle or golden fixture."""
    root = Path(bundle_dir).resolve()
    manifest, kind = _load_manifest_or_legacy(root)
    pages_map = _resolve_pages(root, manifest, kind)

    cell = [int(manifest["cell"][0]), int(manifest["cell"][1])]
    pivot = [int(manifest["pivot"][0]), int(manifest["pivot"][1])]
    char_id = str(manifest.get("id", "unknown"))
    label = version_label or f"{char_id}_v{manifest.get('schema_version', 'legacy')}"

    loaded_pages: dict[int, np.ndarray] = {}
    page_hashes: list[dict[str, Any]] = []
    for p_idx in sorted(pages_map.keys()):
        rel_name, p_path = pages_map[p_idx]
        with Image.open(p_path) as im:
            rgba = np.array(im.convert("RGBA"), dtype=np.uint8)
        loaded_pages[p_idx] = rgba
        page_hashes.append(
            {
                "index": p_idx,
                "path": Path(rel_name).name,
                "width": int(rgba.shape[1]),
                "height": int(rgba.shape[0]),
                "rgba_sha256": sha256_bytes(rgba.tobytes()),
            }
        )

    states_raw = manifest.get("states", {})
    frame_hashes: dict[str, list[dict[str, Any]]] = {}
    state_hashes: dict[str, str] = {}
    total_frames = 0
    overall_parts: list[str] = []

    for st_name in sorted(states_raw.keys()):
        st_meta = states_raw[st_name]
        rects = st_meta.get("frames", [])
        st_frames: list[dict[str, Any]] = []
        st_hash_parts: list[str] = []
        for idx, (x, y, w, h, p_idx) in enumerate(rects):
            x, y, w, h, p_idx = int(x), int(y), int(w), int(h), int(p_idx)
            crop = loaded_pages[p_idx][y : y + h, x : x + w]
            rgba_sha = sha256_bytes(crop.tobytes())
            geom = _frame_geometry(crop, pivot[0], pivot[1])
            st_frames.append(
                {
                    "frame": idx,
                    "rgba_sha256": rgba_sha,
                    "rect": [x, y, w, h, p_idx],
                    **geom,
                }
            )
            st_hash_parts.append(f"{idx}:{rgba_sha}")
            overall_parts.append(f"{st_name}[{idx}]:{rgba_sha}")
            total_frames += 1

        frame_hashes[st_name] = st_frames
        state_hashes[st_name] = sha256_bytes("|".join(st_hash_parts).encode("utf-8"))

    bundle_rgba_sha = sha256_bytes("|".join(overall_parts).encode("utf-8"))
    return {
        "version_label": label,
        "id": char_id,
        "format": kind,
        "schema_version": str(manifest.get("schema_version", "legacy")),
        "cell": cell,
        "pivot": pivot,
        "total_frames": total_frames,
        "state_counts": {st: len(frame_hashes[st]) for st in sorted(frame_hashes.keys())},
        "bundle_rgba_sha256": bundle_rgba_sha,
        "pages": page_hashes,
        "states": state_hashes,
        "frames": frame_hashes,
    }


def _silhouette_iou_from_hashes(
    base_dir: Path,
    cand_dir: Path,
    base_rect: list[int],
    cand_rect: list[int],
    base_pages: dict[int, np.ndarray],
    cand_pages: dict[int, np.ndarray],
) -> float:
    bx, by, bw, bh, bp = base_rect
    cx, cy, cw, ch, cp = cand_rect
    a = base_pages[bp][by : by + bh, bx : bx + bw]
    b = cand_pages[cp][cy : cy + ch, cx : cx + cw]
    if a.shape != b.shape:
        return 0.0
    ma = a[:, :, 3] > 0
    mb = b[:, :, 3] > 0
    inter = int((ma & mb).sum())
    union = int((ma | mb).sum())
    return round(float(inter) / float(max(1, union)), 4)


def diff_bundles(
    baseline_dir: Path,
    candidate_dir: Path,
    *,
    baseline_version: str = "baseline",
    candidate_version: str = "candidate",
) -> dict[str, Any]:
    """Produce a deterministic pixel-hash and geometry diff report between two bundle versions."""
    base_info = compute_bundle_pixel_hashes(baseline_dir, version_label=baseline_version)
    cand_info = compute_bundle_pixel_hashes(candidate_dir, version_label=candidate_version)

    base_root = Path(baseline_dir).resolve()
    cand_root = Path(candidate_dir).resolve()
    base_man, base_kind = _load_manifest_or_legacy(base_root)
    cand_man, cand_kind = _load_manifest_or_legacy(cand_root)
    base_pages_map = _resolve_pages(base_root, base_man, base_kind)
    cand_pages_map = _resolve_pages(cand_root, cand_man, cand_kind)

    base_pages: dict[int, np.ndarray] = {}
    for p_idx, (_, p_path) in base_pages_map.items():
        with Image.open(p_path) as im:
            base_pages[p_idx] = np.array(im.convert("RGBA"), dtype=np.uint8)

    cand_pages: dict[int, np.ndarray] = {}
    for p_idx, (_, p_path) in cand_pages_map.items():
        with Image.open(p_path) as im:
            cand_pages[p_idx] = np.array(im.convert("RGBA"), dtype=np.uint8)

    base_states = set(base_info["frames"].keys())
    cand_states = set(cand_info["frames"].keys())
    added_states = sorted(cand_states - base_states)
    removed_states = sorted(base_states - cand_states)
    common_states = sorted(base_states & cand_states)

    changed_frames: list[dict[str, Any]] = []
    unchanged_frames = 0
    state_diffs: dict[str, dict[str, Any]] = {}

    for st_name in common_states:
        b_frs = base_info["frames"][st_name]
        c_frs = cand_info["frames"][st_name]
        st_changed = 0
        min_iou = 1.0
        for i in range(min(len(b_frs), len(c_frs))):
            bf, cf = b_frs[i], c_frs[i]
            if bf["rgba_sha256"] == cf["rgba_sha256"]:
                unchanged_frames += 1
                continue
            st_changed += 1
            iou = _silhouette_iou_from_hashes(
                base_root,
                cand_root,
                bf["rect"],
                cf["rect"],
                base_pages,
                cand_pages,
            )
            min_iou = min(min_iou, iou)
            bbox_b = bf["bbox"]
            bbox_c = cf["bbox"]
            changed_frames.append(
                {
                    "state": st_name,
                    "frame": i,
                    "baseline_rgba_sha256": bf["rgba_sha256"],
                    "candidate_rgba_sha256": cf["rgba_sha256"],
                    "silhouette_iou": iou,
                    "baseline_bbox": bbox_b,
                    "candidate_bbox": bbox_c,
                    "baseline_foot_drift_px": bf["foot_drift_px"],
                    "candidate_foot_drift_px": cf["foot_drift_px"],
                    "baseline_center_drift_px": bf.get("center_drift_px"),
                    "candidate_center_drift_px": cf.get("center_drift_px"),
                    "opaque_pixel_delta": int(cf["opaque_pixels"]) - int(bf["opaque_pixels"]),
                }
            )
        state_diffs[st_name] = {
            "baseline_state_sha256": base_info["states"][st_name],
            "candidate_state_sha256": cand_info["states"][st_name],
            "baseline_frame_count": len(b_frs),
            "candidate_frame_count": len(c_frs),
            "changed_frame_count": st_changed,
            "identical": (
                base_info["states"][st_name] == cand_info["states"][st_name]
                and len(b_frs) == len(c_frs)
            ),
            "min_silhouette_iou": round(min_iou, 4) if st_changed > 0 else 1.0,
        }

    return {
        "schema_version": "1.0.0",
        "baseline_version": baseline_version,
        "candidate_version": candidate_version,
        "baseline_bundle_rgba_sha256": base_info["bundle_rgba_sha256"],
        "candidate_bundle_rgba_sha256": cand_info["bundle_rgba_sha256"],
        "identical_pixels": (
            base_info["bundle_rgba_sha256"] == cand_info["bundle_rgba_sha256"]
            and not added_states
            and not removed_states
        ),
        "added_states": added_states,
        "removed_states": removed_states,
        "common_states": common_states,
        "unchanged_frame_count": unchanged_frames,
        "changed_frame_count": len(changed_frames),
        "states": state_diffs,
        "changed_frames": changed_frames,
    }
