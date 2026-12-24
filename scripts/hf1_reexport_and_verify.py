"""Portable cross-OS CP-05.2.2-HF1 re-export and verification helper.

Intended to be executed on the owner's local Windows or macOS machine holding
the four private character projects (``shrine_guard``, ``gate_warden``,
``obsidian_regent``, ``lantern_archer``). Never hardcodes private paths.

Example:
    python scripts/hf1_reexport_and_verify.py \
        --projects-root <projects_dir> \
        --out-dir outputs/CHARACTER-PIXEL-05.2.2-HF1 \
        --baseline-dir <cp0522_baseline_dir>
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import zipfile
from typing import Any

from character_pixel.factory.portable import (
    export_portable_bundle,
    import_portable_bundle,
    verify_portable_bundle,
)
from character_pixel.factory.runtime_export import (
    export_minimal_runtime_package,
    verify_runtime_only_playback,
)
from character_pixel.integrations.apl.runtime_consumer import consume_runtime_package

DEFAULT_CHARACTERS: tuple[str, ...] = (
    "shrine_guard",
    "gate_warden",
    "obsidian_regent",
    "lantern_archer",
)
FIXED_ZIP_DATE_TIME: tuple[int, int, int, int, int, int] = (2025, 1, 1, 0, 0, 0)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _zip_directory_deterministic(src_dir: Path, dst_zip: Path) -> int:
    dst_zip.parent.mkdir(parents=True, exist_ok=True)
    files = sorted(
        (p for p in src_dir.rglob("*") if p.is_file() and not p.is_symlink()),
        key=lambda p: p.relative_to(src_dir).as_posix(),
    )
    with zipfile.ZipFile(dst_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for fpath in files:
            arcname = fpath.relative_to(src_dir).as_posix()
            info = zipfile.ZipInfo(filename=arcname, date_time=FIXED_ZIP_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, fpath.read_bytes())
    return len(files)


def _collect_png_hashes(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not root.is_dir():
        return out
    for p in sorted(root.rglob("*.png")):
        if p.is_file() and not p.is_symlink():
            rel = p.relative_to(root).as_posix()
            out[rel] = _sha256_file(p)
    return out


def _compare_pngs_against_baseline(
    *,
    char_id: str,
    runtime_dir: Path,
    baseline_dir: Path,
) -> dict[str, Any]:
    cand_hashes = _collect_png_hashes(runtime_dir)
    # Support baseline layout <baseline>/<cid>_runtime/ or <baseline>/<cid>/
    base_dir = baseline_dir / f"{char_id}_runtime"
    if not base_dir.is_dir():
        base_dir = baseline_dir / char_id
    if not base_dir.is_dir():
        return {
            "baseline_found": False,
            "total": len(cand_hashes),
            "matched": 0,
            "mismatched": [],
            "missing_in_baseline": sorted(cand_hashes.keys()),
            "extra_in_baseline": [],
            "ok": False,
        }
    base_hashes = _collect_png_hashes(base_dir)
    matched = 0
    mismatched: list[str] = []
    missing_in_baseline: list[str] = []
    for rel, ch in sorted(cand_hashes.items()):
        if rel not in base_hashes:
            missing_in_baseline.append(rel)
        elif base_hashes[rel] == ch:
            matched += 1
        else:
            mismatched.append(rel)
    extra_in_baseline = sorted(set(base_hashes.keys()) - set(cand_hashes.keys()))
    ok = not mismatched and not missing_in_baseline and not extra_in_baseline and matched == len(cand_hashes)
    return {
        "baseline_found": True,
        "total": len(cand_hashes),
        "matched": matched,
        "mismatched": mismatched,
        "missing_in_baseline": missing_in_baseline,
        "extra_in_baseline": extra_in_baseline,
        "ok": ok,
    }


def _write_sha256sums(out_dir: Path) -> Path:
    sums_path = out_dir / "SHA256SUMS.txt"
    entries: list[str] = []
    for p in sorted(out_dir.rglob("*"), key=lambda x: x.relative_to(out_dir).as_posix()):
        if not p.is_file() or p.is_symlink() or p == sums_path:
            continue
        rel = p.relative_to(out_dir).as_posix()
        entries.append(f"{_sha256_file(p)}  {rel}")
    sums_path.write_text("\n".join(entries) + "\n", encoding="utf-8")
    return sums_path


def run_hf1_reexport(
    *,
    projects_root: Path,
    out_dir: Path,
    characters: list[str],
    baseline_dir: Path | None = None,
    mode: str = "production",
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    results: dict[str, Any] = {}
    png_total = 0
    png_matched = 0
    all_ok = True

    for cid in characters:
        char_dir = projects_root / cid
        if not char_dir.is_dir():
            results[cid] = {"ok": False, "error": f"Project directory missing: {cid}"}
            all_ok = False
            continue

        rt_dir = out_dir / f"{cid}_runtime"
        rt_zip = out_dir / f"{cid}_runtime.zip"
        port_zip = out_dir / f"{cid}_portable.zip"
        entry: dict[str, Any] = {"character_id": cid, "ok": False}

        try:
            exp_rt = export_minimal_runtime_package(
                projects_root,
                cid,
                rt_dir,
                mode=mode,
                allow_overwrite=True,
            )
            rt_files_zipped = _zip_directory_deterministic(rt_dir, rt_zip)
            entry["runtime_export"] = {
                "ok": bool(exp_rt.get("production_ok") if mode == "production" else exp_rt.get("ok", True)),
                "badge": exp_rt.get("badge"),
                "files_zipped": rt_files_zipped,
                "runtime_zip": rt_zip.name,
            }

            vr_dir = verify_runtime_only_playback(rt_dir)
            vr_zip = verify_runtime_only_playback(rt_zip)
            entry["verify_runtime"] = {
                "dir_ok": bool(vr_dir.get("production_ok")),
                "zip_ok": bool(vr_zip.get("production_ok")),
                "blocker_codes": sorted(set((vr_dir.get("blocker_codes") or []) + (vr_zip.get("blocker_codes") or []))),
                "logical_samples_total": vr_zip.get("logical_samples_total"),
            }

            cons_dir = consume_runtime_package(rt_dir)
            cons_zip = consume_runtime_package(rt_zip)
            entry["independent_consumer"] = {
                "dir_ok": bool(cons_dir.get("ok")),
                "zip_ok": bool(cons_zip.get("ok")),
                "blocker_codes": sorted(set((cons_dir.get("blocker_codes") or []) + (cons_zip.get("blocker_codes") or []))),
                "variants_executed": cons_zip["summary"].get("variants_executed"),
                "logical_samples_total": cons_zip["summary"].get("logical_samples_total"),
            }

            exp_port = export_portable_bundle(
                projects_root,
                cid,
                port_zip,
                allow_overwrite=True,
            )
            ver_port = verify_portable_bundle(port_zip)

            # Portable roundtrip in a clean temp directory with spaces & Unicode
            with tempfile.TemporaryDirectory(prefix="hf1_port_rt_") as td:
                unicode_root = Path(td) / "clean import é 日本語"
                unicode_root.mkdir(parents=True, exist_ok=True)
                imp = import_portable_bundle(port_zip, unicode_root)
                entry["portable_bundle"] = {
                    "portable_zip": port_zip.name,
                    "export_ok": bool(exp_port.get("ok", True)),
                    "verify_ok": bool(ver_port.get("ok", False)),
                    "unicode_roundtrip_ok": bool(imp.get("ok", True)),
                    "schema_version": ver_port.get("schema_version"),
                }

            png_check: dict[str, Any] | None = None
            if baseline_dir is not None:
                png_check = _compare_pngs_against_baseline(
                    char_id=cid,
                    runtime_dir=rt_dir,
                    baseline_dir=baseline_dir,
                )
                png_total += png_check["total"]
                png_matched += png_check["matched"]
                entry["png_byte_identity"] = png_check
            else:
                local_pngs = _collect_png_hashes(rt_dir)
                png_total += len(local_pngs)
                entry["png_count"] = len(local_pngs)

            char_ok = (
                entry["verify_runtime"]["dir_ok"]
                and entry["verify_runtime"]["zip_ok"]
                and entry["independent_consumer"]["dir_ok"]
                and entry["independent_consumer"]["zip_ok"]
                and entry["portable_bundle"]["verify_ok"]
                and entry["portable_bundle"]["unicode_roundtrip_ok"]
                and (png_check["ok"] if png_check is not None else True)
            )
            entry["ok"] = char_ok
            if not char_ok:
                all_ok = False
        except Exception as exc:  # noqa: BLE001
            entry["ok"] = False
            entry["error"] = f"{type(exc).__name__}: {exc}"
            all_ok = False

        results[cid] = entry

    manifest: dict[str, Any] = {
        "bundle_tag": "CHARACTER-PIXEL-05.2.2-HF1",
        "mode": mode,
        "platform": sys.platform,
        "python": sys.version.split()[0],
        "characters_requested": list(characters),
        "all_ok": all_ok,
        "png_total": png_total,
        "png_matched_baseline": png_matched if baseline_dir is not None else None,
        "baseline_compared": baseline_dir is not None,
        "game_integration_ready": False,
        "characters": results,
    }
    manifest_path = out_dir / "HANDOFF_MANIFEST.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    _write_sha256sums(out_dir)
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Cross-OS CP-05.2.2-HF1 re-export, PNG byte-identity, and independent consumer verifier."
    )
    parser.add_argument("--projects-root", required=True, help="Directory holding character project folders")
    parser.add_argument("--out-dir", default="outputs/CHARACTER-PIXEL-05.2.2-HF1", help="Output handoff directory")
    parser.add_argument("--baseline-dir", default=None, help="Optional CP-05.2.2 baseline dir for PNG byte-identity check")
    parser.add_argument("--characters", nargs="+", default=list(DEFAULT_CHARACTERS), help="Character IDs to export")
    parser.add_argument("--mode", choices=("production", "preview"), default="production", help="Runtime export mode")
    args = parser.parse_args(argv)

    manifest = run_hf1_reexport(
        projects_root=Path(args.projects_root).resolve(),
        out_dir=Path(args.out_dir).resolve(),
        characters=list(args.characters),
        baseline_dir=Path(args.baseline_dir).resolve() if args.baseline_dir else None,
        mode=args.mode,
    )
    print(json.dumps(manifest, indent=2, sort_keys=True))
    return 0 if manifest["all_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
