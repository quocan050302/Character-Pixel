"""Portable cross-OS CP-05.2.2-HF1 re-export and verification helper.

Intended to be executed on the owner's local Windows or macOS machine holding
the four private character projects (``shrine_guard``, ``gate_warden``,
``obsidian_regent``, ``lantern_archer``). Never hardcodes private paths.

Example:
    python scripts/hf1_reexport_and_verify.py \
        --projects-root <projects_dir> \
        --out-dir outputs/CHARACTER-PIXEL-05.2.2-HF1-REAL-ART-FINAL \
        --baseline-dir <cp0522_baseline_dir_or_runtime_dir>
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import stat
import sys
import tempfile
from typing import Any
import zipfile

from PIL import Image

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


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _decoded_rgba_sha256_bytes(png_bytes: bytes) -> str:
    with Image.open(io.BytesIO(png_bytes)) as im:
        rgba = im.convert("RGBA")
        return hashlib.sha256(rgba.tobytes()).hexdigest()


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


def _collect_png_hashes_dir(root: Path) -> tuple[dict[str, str], dict[str, str]]:
    raw_map: dict[str, str] = {}
    rgba_map: dict[str, str] = {}
    if not root.is_dir():
        return raw_map, rgba_map
    for p in sorted(root.rglob("*.png"), key=lambda x: x.relative_to(root).as_posix()):
        if p.is_file() and not p.is_symlink():
            rel = p.relative_to(root).as_posix()
            data = p.read_bytes()
            raw_map[rel] = _sha256_bytes(data)
            rgba_map[rel] = _decoded_rgba_sha256_bytes(data)
    return raw_map, rgba_map


def _validate_zip_member_name(name: str) -> str:
    if "\\" in name or "\x00" in name:
        raise ValueError(f"Unsafe ZIP member path: {name!r}")
    if name.startswith("/") or (len(name) >= 2 and name[1] == ":"):
        raise ValueError(f"Absolute ZIP member path rejected: {name!r}")
    parts = PurePosixPath(name).parts
    if any(part == ".." for part in parts):
        raise ValueError(f"Path traversal ZIP member rejected: {name!r}")
    return PurePosixPath(name).as_posix()


def _collect_png_hashes_zip(zip_path: Path) -> tuple[dict[str, str], dict[str, str], bool]:
    """Safely inspect a baseline runtime ZIP and return (raw_sha256, rgba_sha256, checksums_ok)."""
    if zip_path.is_symlink():
        raise ValueError(f"Symlink ZIP rejected: {zip_path.name}")
    raw_map: dict[str, str] = {}
    rgba_map: dict[str, str] = {}
    checksums_ok = True

    with zipfile.ZipFile(zip_path, "r") as zf:
        bad_member = zf.testzip()
        if bad_member is not None:
            raise ValueError(f"Corrupt ZIP CRC member: {bad_member!r}")

        seen_exact: set[str] = set()
        seen_lower: set[str] = set()
        file_infos: list[tuple[str, zipfile.ZipInfo]] = []

        for info in zf.infolist():
            mode = (info.external_attr >> 16) & 0o170000
            if stat.S_ISLNK(mode):
                raise ValueError(f"Symlink member rejected in ZIP: {info.filename!r}")
            norm = _validate_zip_member_name(info.filename)
            if norm in seen_exact:
                raise ValueError(f"Duplicate ZIP member rejected: {norm!r}")
            lower = norm.lower()
            if lower in seen_lower:
                raise ValueError(f"Case-insensitive collision in ZIP: {norm!r}")
            seen_exact.add(norm)
            seen_lower.add(lower)
            if not info.is_dir():
                file_infos.append((norm, info))

        by_name = {norm: info for norm, info in file_infos}
        if "SHA256SUMS.txt" in by_name:
            sums_text = zf.read(by_name["SHA256SUMS.txt"]).decode("utf-8")
            for raw_line in sums_text.splitlines():
                line = raw_line.strip()
                if not line:
                    continue
                parts = line.split(None, 1)
                if len(parts) != 2:
                    checksums_ok = False
                    continue
                exp_hash, rel_raw = parts
                rel_norm = _validate_zip_member_name(rel_raw.lstrip("*"))
                if rel_norm not in by_name:
                    checksums_ok = False
                    continue
                actual_hash = _sha256_bytes(zf.read(by_name[rel_norm]))
                if actual_hash != exp_hash.lower():
                    checksums_ok = False

        for norm, info in sorted(file_infos, key=lambda kv: kv[0]):
            if norm.lower().endswith(".png"):
                data = zf.read(info)
                raw_map[norm] = _sha256_bytes(data)
                rgba_map[norm] = _decoded_rgba_sha256_bytes(data)

    return raw_map, rgba_map, checksums_ok


def _locate_baseline(baseline_dir: Path, char_id: str) -> tuple[Path | None, str | None]:
    candidates: list[tuple[Path, str]] = [
        (baseline_dir / f"{char_id}_runtime.zip", "zip"),
        (baseline_dir / "runtime" / f"{char_id}_runtime.zip", "zip"),
        (baseline_dir / f"{char_id}_runtime", "dir"),
        (baseline_dir / "runtime" / f"{char_id}_runtime", "dir"),
        (baseline_dir / char_id, "dir"),
    ]
    for path, kind in candidates:
        if kind == "zip" and path.is_file():
            return path, "zip"
        if kind == "dir" and path.is_dir():
            return path, "dir"
    return None, None


def _compare_pngs_against_baseline(
    *,
    char_id: str,
    runtime_dir: Path,
    baseline_dir: Path,
) -> dict[str, Any]:
    cand_raw, cand_rgba = _collect_png_hashes_dir(runtime_dir)
    base_path, base_kind = _locate_baseline(baseline_dir, char_id)
    if base_path is None or base_kind is None:
        return {
            "baseline_found": False,
            "baseline_source_type": None,
            "checksums_ok": False,
            "total": len(cand_raw),
            "matched": 0,
            "rgba_matched": 0,
            "mismatched": [],
            "rgba_mismatched": [],
            "missing_in_baseline": sorted(cand_raw.keys()),
            "extra_in_baseline": [],
            "ok": False,
        }

    checksums_ok = True
    try:
        if base_kind == "zip":
            base_raw, base_rgba, checksums_ok = _collect_png_hashes_zip(base_path)
        else:
            base_raw, base_rgba = _collect_png_hashes_dir(base_path)
    except Exception as exc:  # noqa: BLE001
        return {
            "baseline_found": True,
            "baseline_source_type": base_kind,
            "baseline_name": base_path.name,
            "checksums_ok": False,
            "error": f"{type(exc).__name__}: {exc}",
            "total": len(cand_raw),
            "matched": 0,
            "rgba_matched": 0,
            "mismatched": [],
            "rgba_mismatched": [],
            "missing_in_baseline": [],
            "extra_in_baseline": [],
            "ok": False,
        }

    matched = 0
    rgba_matched = 0
    mismatched: list[str] = []
    rgba_mismatched: list[str] = []
    missing_in_baseline: list[str] = []
    for rel, ch in sorted(cand_raw.items()):
        if rel not in base_raw:
            missing_in_baseline.append(rel)
            continue
        if base_raw[rel] == ch:
            matched += 1
        else:
            mismatched.append(rel)
        if base_rgba.get(rel) == cand_rgba.get(rel):
            rgba_matched += 1
        else:
            rgba_mismatched.append(rel)
    extra_in_baseline = sorted(set(base_raw.keys()) - set(cand_raw.keys()))
    ok = (
        len(cand_raw) > 0
        and checksums_ok
        and not mismatched
        and not rgba_mismatched
        and not missing_in_baseline
        and not extra_in_baseline
        and matched == len(cand_raw)
        and rgba_matched == len(cand_raw)
    )
    return {
        "baseline_found": True,
        "baseline_source_type": base_kind,
        "baseline_name": base_path.name,
        "checksums_ok": checksums_ok,
        "total": len(cand_raw),
        "matched": matched,
        "rgba_matched": rgba_matched,
        "mismatched": mismatched,
        "rgba_mismatched": rgba_mismatched,
        "missing_in_baseline": missing_in_baseline,
        "extra_in_baseline": extra_in_baseline,
        "ok": ok,
    }


def _extract_semantic_contract(rt_dir: Path, cons_res: dict[str, Any]) -> dict[str, Any]:
    rm = json.loads((rt_dir / "runtime_manifest.json").read_text(encoding="utf-8"))
    summary = cons_res.get("summary") or {}
    return {
        "schema_version": rm.get("schema_version"),
        "playback_contract_version": rm.get("playback_contract_version"),
        "timebase_unit": rm.get("timebase_unit"),
        "canonical_rev_hash": rm.get("canonical_rev_hash"),
        "executable_timings": rm.get("executable_timings"),
        "body_transforms": rm.get("body_transforms"),
        "phase_ownership": rm.get("phase_ownership"),
        "variants_executed": summary.get("variants_executed"),
        "logical_samples_total": summary.get("logical_samples_total"),
        "events_verified": summary.get("events_verified"),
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
            rt_exp_ok = bool(exp_rt.get("production_ok") if mode == "production" else exp_rt.get("ok"))
            rt_files_zipped = _zip_directory_deterministic(rt_dir, rt_zip) if rt_exp_ok else 0
            entry["runtime_export"] = {
                "ok": rt_exp_ok,
                "badge": exp_rt.get("badge"),
                "files_zipped": rt_files_zipped,
                "runtime_zip": rt_zip.name,
            }
            if not rt_exp_ok:
                all_ok = False
                results[cid] = entry
                continue

            vr_dir = verify_runtime_only_playback(rt_dir)
            vr_zip = verify_runtime_only_playback(rt_zip)
            entry["verify_runtime"] = {
                "dir_ok": bool(vr_dir.get("production_ok") if mode == "production" else vr_dir.get("ok")),
                "zip_ok": bool(vr_zip.get("production_ok") if mode == "production" else vr_zip.get("ok")),
                "blocker_codes": sorted(set((vr_dir.get("blocker_codes") or []) + (vr_zip.get("blocker_codes") or []))),
                "logical_samples_total": vr_zip.get("logical_samples_total"),
            }

            cons_dir = consume_runtime_package(rt_dir)
            cons_zip = consume_runtime_package(rt_zip)
            entry["independent_consumer"] = {
                "dir_ok": bool(cons_dir.get("production_ok") if mode == "production" else cons_dir.get("ok")),
                "zip_ok": bool(cons_zip.get("production_ok") if mode == "production" else cons_zip.get("ok")),
                "blocker_codes": sorted(set((cons_dir.get("blocker_codes") or []) + (cons_zip.get("blocker_codes") or []))),
                "variants_executed": (cons_zip.get("summary") or {}).get("variants_executed"),
                "logical_samples_total": (cons_zip.get("summary") or {}).get("logical_samples_total"),
                "events_verified": (cons_zip.get("summary") or {}).get("events_verified"),
            }

            exp_port = export_portable_bundle(
                projects_root,
                cid,
                port_zip,
                allow_overwrite=True,
            )
            ver_port = verify_portable_bundle(port_zip)

            # True portable roundtrip: import into clean Unicode/spaces dir -> RE-EXPORT -> verify -> consume -> diff
            with tempfile.TemporaryDirectory(prefix="hf1_port_rt_") as td:
                td_path = Path(td).resolve()
                unicode_root = td_path / "clean import é 日本語"
                unicode_root.mkdir(parents=True, exist_ok=True)
                imp = import_portable_bundle(port_zip, unicode_root)
                imp_ok = bool(imp.get("ok", False))

                restored_reexport_ok = False
                restored_verify_dir_ok = False
                restored_verify_zip_ok = False
                restored_consumer_dir_ok = False
                restored_consumer_zip_ok = False
                restored_png_match = False
                restored_rgba_match = False
                restored_semantic_match = False
                restored_error: str | None = None

                if imp_ok:
                    restored_rt_dir = td_path / "restored runtime é" / f"{cid}_runtime"
                    restored_rt_zip = td_path / "restored runtime é" / f"{cid}_runtime.zip"
                    try:
                        exp_restored = export_minimal_runtime_package(
                            unicode_root,
                            cid,
                            restored_rt_dir,
                            mode=mode,
                            allow_overwrite=False,
                        )
                        restored_reexport_ok = bool(
                            exp_restored.get("production_ok") if mode == "production" else exp_restored.get("ok")
                        )
                        if restored_reexport_ok:
                            _zip_directory_deterministic(restored_rt_dir, restored_rt_zip)
                            rv_dir = verify_runtime_only_playback(restored_rt_dir)
                            rv_zip = verify_runtime_only_playback(restored_rt_zip)
                            restored_verify_dir_ok = bool(
                                rv_dir.get("production_ok") if mode == "production" else rv_dir.get("ok")
                            )
                            restored_verify_zip_ok = bool(
                                rv_zip.get("production_ok") if mode == "production" else rv_zip.get("ok")
                            )
                            rc_dir = consume_runtime_package(restored_rt_dir)
                            rc_zip = consume_runtime_package(restored_rt_zip)
                            restored_consumer_dir_ok = bool(
                                rc_dir.get("production_ok") if mode == "production" else rc_dir.get("ok")
                            )
                            restored_consumer_zip_ok = bool(
                                rc_zip.get("production_ok") if mode == "production" else rc_zip.get("ok")
                            )
                            orig_raw, orig_rgba = _collect_png_hashes_dir(rt_dir)
                            rest_raw, rest_rgba = _collect_png_hashes_dir(restored_rt_dir)
                            restored_png_match = len(orig_raw) > 0 and orig_raw == rest_raw
                            restored_rgba_match = len(orig_rgba) > 0 and orig_rgba == rest_rgba
                            sem_orig = _extract_semantic_contract(rt_dir, cons_zip)
                            sem_rest = _extract_semantic_contract(restored_rt_dir, rc_zip)
                            restored_semantic_match = sem_orig == sem_rest
                    except Exception as re_exc:  # noqa: BLE001
                        restored_error = f"{type(re_exc).__name__}: {re_exc}"

                entry["portable_bundle"] = {
                    "portable_zip": port_zip.name,
                    "export_ok": bool(exp_port.get("ok", False)) if isinstance(exp_port, dict) else False,
                    "verify_ok": bool(ver_port.get("ok", False)) if isinstance(ver_port, dict) else False,
                    "unicode_roundtrip_ok": imp_ok,
                    "restored_reexport_ok": restored_reexport_ok,
                    "restored_verify_dir_ok": restored_verify_dir_ok,
                    "restored_verify_zip_ok": restored_verify_zip_ok,
                    "restored_consumer_dir_ok": restored_consumer_dir_ok,
                    "restored_consumer_zip_ok": restored_consumer_zip_ok,
                    "restored_png_match": restored_png_match,
                    "restored_rgba_match": restored_rgba_match,
                    "restored_semantic_match": restored_semantic_match,
                    "restored_error": restored_error,
                    "schema_version": ver_port.get("schema_version") if isinstance(ver_port, dict) else None,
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
                local_raw, _ = _collect_png_hashes_dir(rt_dir)
                png_total += len(local_raw)
                entry["png_count"] = len(local_raw)

            pb = entry["portable_bundle"]
            char_ok = (
                entry["runtime_export"]["ok"]
                and entry["verify_runtime"]["dir_ok"]
                and entry["verify_runtime"]["zip_ok"]
                and entry["independent_consumer"]["dir_ok"]
                and entry["independent_consumer"]["zip_ok"]
                and pb["export_ok"]
                and pb["verify_ok"]
                and pb["unicode_roundtrip_ok"]
                and pb["restored_reexport_ok"]
                and pb["restored_verify_dir_ok"]
                and pb["restored_verify_zip_ok"]
                and pb["restored_consumer_dir_ok"]
                and pb["restored_consumer_zip_ok"]
                and pb["restored_png_match"]
                and pb["restored_rgba_match"]
                and pb["restored_semantic_match"]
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
        "bundle_tag": "CHARACTER-PIXEL-05.2.2-HF1-REAL-ART-FINAL",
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
        description="Cross-OS CP-05.2.2-HF1 re-export, baseline ZIP/dir PNG byte-identity, and true restored roundtrip verifier."
    )
    parser.add_argument("--projects-root", required=True, help="Directory holding character project folders")
    parser.add_argument(
        "--out-dir",
        default="outputs/CHARACTER-PIXEL-05.2.2-HF1-REAL-ART-FINAL",
        help="Output handoff directory",
    )
    parser.add_argument(
        "--baseline-dir",
        default=None,
        help="Optional CP-05.2.2 baseline directory supporting <cid>_runtime.zip, runtime/<cid>_runtime.zip, <cid>_runtime/, or <cid>/",
    )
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
