"""Cross-OS/Python determinism aggregator for Character-Pixel CI.

Two modes:
  1. Dump hashes for a single CI job's built demo bundle:
       python scripts/compare_cross_os.py --dump-hashes outputs/ci_demo outputs/ci_evidence/atlas_pixel_hashes.json
  2. Compare evidence directories downloaded from all matrix jobs:
       python scripts/compare_cross_os.py --compare outputs/all_ci_evidence --report outputs/cross_os_report.json

Distinguishes raw PNG file byte hashes (may vary with zlib/libpng version) from
decoded RGBA pixel hashes (must be identical across Windows/macOS and Python 3.11/3.12).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

from PIL import Image


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def decode_rgba_sha256(png_path: Path) -> tuple[str, list[int]]:
    with Image.open(png_path) as img:
        rgba = img.convert("RGBA")
        return sha256_bytes(rgba.tobytes()), [rgba.width, rgba.height]


def canonical_manifest_subset(manifest: dict[str, Any]) -> dict[str, Any]:
    """Return semantic manifest fields that must match identically across OS/Python."""
    states = manifest.get("states", {})
    rects: dict[str, Any] = {}
    for state_name in sorted(states.keys()):
        st = states[state_name]
        frames = st.get("frames", [])
        rects[state_name] = {
            "fps": st.get("fps"),
            "loop": st.get("loop"),
            "hold": st.get("hold"),
            "events": st.get("events"),
            "frames": [
                {
                    "index": f.get("index"),
                    "page": f.get("page"),
                    "rect": f.get("rect"),
                    "duration_ms": f.get("duration_ms"),
                }
                if isinstance(f, dict)
                else f
                for f in frames
            ],
        }
    return {
        "schema_version": manifest.get("schema_version"),
        "id": manifest.get("id") or manifest.get("character_id"),
        "tier": manifest.get("tier"),
        "cell": manifest.get("cell") or manifest.get("cell_size"),
        "pivot": manifest.get("pivot"),
        "pages": [
            {
                "index": p.get("index"),
                "path": p.get("path") or p.get("file"),
                "width": p.get("width"),
                "height": p.get("height"),
            }
            for p in manifest.get("pages", [])
        ],
        "states": rects,
    }


def dump_hashes(bundle_dir: Path, out_json: Path) -> int:
    manifest_path = bundle_dir / "manifest.json"
    if not manifest_path.is_file():
        print(f"ERROR: manifest not found: {manifest_path}", file=sys.stderr)
        return 1

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    pages_info: dict[str, dict[str, Any]] = {}
    for page in manifest.get("pages", []):
        rel_file = page.get("path") or page["file"]
        png_path = bundle_dir / rel_file
        if not png_path.is_file():
            print(f"ERROR: atlas page not found: {png_path}", file=sys.stderr)
            return 1
        rgba_hash, dims = decode_rgba_sha256(png_path)
        raw_hash = sha256_bytes(png_path.read_bytes())
        pages_info[rel_file] = {
            "dimensions": dims,
            "decoded_rgba_sha256": rgba_hash,
            "png_bytes_sha256": raw_hash,
        }

    canonical = canonical_manifest_subset(manifest)
    canonical_json = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
    payload = {
        "id": manifest.get("id") or manifest.get("character_id"),
        "pages": pages_info,
        "canonical_manifest_sha256": sha256_bytes(canonical_json.encode("utf-8")),
        "canonical_manifest": canonical,
    }
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"DUMP_HASHES_OK pages={len(pages_info)} canonical={payload['canonical_manifest_sha256'][:12]}")
    return 0


def _parse_sha256sums(path: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) == 2:
            result[parts[1].strip().replace("\\", "/")] = parts[0].strip()
    return result


def compare_evidence(
    evidence_root: Path,
    report_path: Path | None,
    min_jobs: int = 2,
    required_jobs: list[str] | None = None,
) -> int:
    hash_files = sorted(evidence_root.rglob("atlas_pixel_hashes.json"))
    found_labels = {p.parent.name for p in hash_files}
    missing_required = [j for j in (required_jobs or []) if j not in found_labels]
    if missing_required:
        print(
            f"ERROR: missing required matrix job artifact(s): {missing_required} (found={sorted(found_labels)})",
            file=sys.stderr,
        )
        return 1
    if len(hash_files) < min_jobs:
        print(
            f"ERROR: expected >= {min_jobs} atlas_pixel_hashes.json files under {evidence_root}, found {len(hash_files)}",
            file=sys.stderr,
        )
        return 1

    baseline_path = hash_files[0]
    baseline_dir = baseline_path.parent
    baseline_label = baseline_dir.name
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))

    errors: list[str] = []
    warnings: list[str] = []
    compared: list[str] = []

    for candidate_path in hash_files[1:]:
        candidate_dir = candidate_path.parent
        label = candidate_dir.name
        compared.append(label)
        candidate = json.loads(candidate_path.read_text(encoding="utf-8"))

        if candidate["canonical_manifest_sha256"] != baseline["canonical_manifest_sha256"]:
            errors.append(
                f"canonical_manifest_sha256 mismatch: {baseline_label}="
                f"{baseline['canonical_manifest_sha256']} vs {label}="
                f"{candidate['canonical_manifest_sha256']}"
            )

        base_pages = baseline.get("pages", {})
        cand_pages = candidate.get("pages", {})
        if sorted(base_pages.keys()) != sorted(cand_pages.keys()):
            errors.append(f"atlas page list mismatch: {baseline_label} vs {label}")
            continue

        for page_name in sorted(base_pages.keys()):
            bp = base_pages[page_name]
            cp = cand_pages[page_name]
            if bp["dimensions"] != cp["dimensions"]:
                errors.append(f"{page_name} dimensions mismatch: {baseline_label}={bp['dimensions']} vs {label}={cp['dimensions']}")
            if bp["decoded_rgba_sha256"] != cp["decoded_rgba_sha256"]:
                errors.append(
                    f"{page_name} decoded_rgba_sha256 mismatch: {baseline_label}="
                    f"{bp['decoded_rgba_sha256']} vs {label}={cp['decoded_rgba_sha256']}"
                )
            elif bp["png_bytes_sha256"] != cp["png_bytes_sha256"]:
                warnings.append(
                    f"{page_name} PNG raw bytes differ (compression only, decoded RGBA matches): "
                    f"{baseline_label} vs {label}"
                )

        # Compare exported generic/roblox SHA256SUMS.txt when present in both job dirs
        for sums_name in ("generic_SHA256SUMS.txt", "roblox_SHA256SUMS.txt"):
            bs = baseline_dir / sums_name
            cs = candidate_dir / sums_name
            if not (bs.is_file() and cs.is_file()):
                continue
            b_map = _parse_sha256sums(bs)
            c_map = _parse_sha256sums(cs)
            if sorted(b_map.keys()) != sorted(c_map.keys()):
                errors.append(f"{sums_name} file list mismatch: {baseline_label} vs {label}")
                continue
            for rel_key in sorted(b_map.keys()):
                if b_map[rel_key] == c_map[rel_key]:
                    continue
                if rel_key.lower().endswith(".png"):
                    warnings.append(
                        f"{sums_name}:{rel_key} PNG bytes differ (check decoded RGBA): "
                        f"{baseline_label} vs {label}"
                    )
                else:
                    errors.append(
                        f"{sums_name}:{rel_key} metadata/rect hash mismatch: "
                        f"{baseline_label}={b_map[rel_key][:12]} vs {label}={c_map[rel_key][:12]}"
                    )

    report = {
        "ok": len(errors) == 0,
        "baseline": baseline_label,
        "compared": compared,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
    }
    if report_path is not None:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    for w in warnings:
        print(f"WARN: {w}")
    for e in errors:
        print(f"ERROR: {e}", file=sys.stderr)

    if errors:
        print(f"CROSS_OS_FAIL errors={len(errors)} warnings={len(warnings)}", file=sys.stderr)
        return 1

    print(f"CROSS_OS_PASS jobs={len(hash_files)} warnings={len(warnings)}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Cross-OS/Python determinism aggregator")
    parser.add_argument("--dump-hashes", nargs=2, metavar=("BUNDLE_DIR", "OUT_JSON"))
    parser.add_argument("--compare", metavar="EVIDENCE_ROOT")
    parser.add_argument("--report", metavar="REPORT_JSON")
    parser.add_argument("--min-jobs", type=int, default=2, help="Minimum number of job artifacts required")
    parser.add_argument(
        "--require-jobs",
        nargs="+",
        default=None,
        help="Exact matrix artifact directory names that must all be present",
    )
    args = parser.parse_args()

    if args.dump_hashes:
        return dump_hashes(Path(args.dump_hashes[0]), Path(args.dump_hashes[1]))
    if args.compare:
        return compare_evidence(
            Path(args.compare),
            Path(args.report) if args.report else None,
            min_jobs=args.min_jobs,
            required_jobs=args.require_jobs,
        )

    parser.error("Specify either --dump-hashes or --compare")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
