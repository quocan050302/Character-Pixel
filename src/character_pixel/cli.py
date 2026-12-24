"""Command-line interface for Character-Pixel."""

from __future__ import annotations

import argparse
import importlib
import inspect
import json
import logging
import sys
from pathlib import Path
from typing import Any, Sequence

from character_pixel import STANDARD_CELL, STANDARD_PIVOT, __version__
from character_pixel.config import (
    ConfigError,
    find_repo_root,
    normalize_hex_color,
)
from character_pixel.integrations.apl import (
    SUPPORTED_PROFILES as APL_SUPPORTED_PROFILES,
    apply_apl_plan,
    inspect_game_repo,
    plan_apl_integration,
    rollback_apl_receipt,
    verify_apl_plan,
)
from character_pixel.integrations.apl.security import AplBridgeError
from character_pixel.pipeline import (
    BuildError,
    ExtractionError,
    NormalizationError,
    PackError,
    build_character,
    export_previews,
    validate_bundle,
)
from character_pixel.registry import (
    import_raw_sheet,
    import_reference_image,
    init_character_workspace,
)

logger = logging.getLogger("character_pixel")


def _configure_logging(verbose: bool, quiet: bool) -> None:
    level = logging.WARNING if quiet else (logging.DEBUG if verbose else logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(levelname)s %(name)s: %(message)s",
        force=True,
    )


def _parse_pair(spec: str, sep: str = "x") -> tuple[int, int]:
    cleaned = spec.strip().lower().replace(",", "x").replace("×", "x")
    parts = cleaned.split("x")
    if len(parts) != 2:
        raise ConfigError(f"Expected two integers separated by '{sep}', got: {spec!r}")
    return (int(parts[0].strip()), int(parts[1].strip()))


def _emit(payload: dict[str, Any], as_json: bool, summary_lines: list[str] | None = None) -> None:
    if as_json:
        print(json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False))
        return
    if summary_lines:
        for line in summary_lines:
            print(line)
    else:
        print(json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False))


def _cmd_doctor(args: argparse.Namespace) -> int:
    checks: dict[str, Any] = {}
    ok = True

    py_ver = sys.version_info
    py_ok = (3, 11) <= (py_ver.major, py_ver.minor) < (3, 14)
    checks["python"] = {
        "version": f"{py_ver.major}.{py_ver.minor}.{py_ver.micro}",
        "required": ">=3.11,<3.14",
        "ok": py_ok,
    }
    if not py_ok:
        ok = False

    for mod_name, required in (("PIL", True), ("numpy", True), ("pytest", False)):
        try:
            mod = importlib.import_module(mod_name)
            ver = getattr(mod, "__version__", "unknown")
            checks[mod_name.lower()] = {"installed": True, "version": str(ver), "ok": True}
        except ImportError:
            checks[mod_name.lower()] = {"installed": False, "version": None, "ok": not required}
            if required:
                ok = False

    repo_root = find_repo_root()
    schema_file = repo_root / "schemas" / "manifest.schema.json"
    schema_ok = schema_file.is_file()
    checks["schema"] = {"present": schema_ok, "ok": schema_ok}
    if not schema_ok:
        ok = False

    out_dir = Path(args.output_dir)
    writable = False
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        probe = out_dir / ".doctor_write_probe"
        probe.write_bytes(b"ok")
        probe.unlink()
        writable = True
    except OSError:
        writable = False
    checks["output_writable"] = {"ok": writable}
    if not writable:
        ok = False

    # Check offline demo fixtures
    demo_cfg = repo_root / "configs" / "gate_warden.json"
    checks["demo_config"] = {"present": demo_cfg.is_file(), "ok": demo_cfg.is_file()}

    payload = {
        "ok": ok,
        "version": __version__,
        "offline_ready": ok,
        "checks": checks,
    }
    lines = [
        f"character-pixel v{__version__} doctor: {'PASS' if ok else 'FAIL'}",
        f"  python: {checks['python']['version']} ({'ok' if py_ok else 'FAIL'})",
        f"  pillow: {checks['pil']['version']} ({'ok' if checks['pil']['ok'] else 'FAIL'})",
        f"  numpy:  {checks['numpy']['version']} ({'ok' if checks['numpy']['ok'] else 'FAIL'})",
        f"  pytest: {checks['pytest']['version'] or 'not installed'}",
        f"  schema: {'ok' if schema_ok else 'MISSING'} | writable_outputs: {'ok' if writable else 'FAIL'}",
    ]
    _emit(payload, args.json, lines)
    return 0 if ok else 1


def _cmd_init(args: argparse.Namespace) -> int:
    cell = _parse_pair(args.cell, "x") if args.cell else STANDARD_CELL
    pivot = _parse_pair(args.pivot, ",") if args.pivot else STANDARD_PIVOT
    result = init_character_workspace(
        character_id=args.character_id,
        workspace_dir=Path(args.output_dir),
        tier=args.tier,
        cell=cell,
        pivot=pivot,
        key_color=args.key_color,
        force=args.force,
    )
    _emit(
        {"ok": True, **result},
        args.json,
        [f"Initialized character '{result['id']}' ({result['tier']}) -> {result['config_path']}"],
    )
    return 0


def _cmd_import_reference(args: argparse.Namespace) -> int:
    result = import_reference_image(
        config_path=Path(args.config),
        source_image=Path(args.image),
        canonical=args.canonical,
    )
    _emit(
        {"ok": True, **result},
        args.json,
        [f"Imported {result['kind']} for '{result['id']}': {result['path']} (sha256={result['sha256'][:12]})"],
    )
    return 0


def _cmd_import_sheet(args: argparse.Namespace) -> int:
    result = import_raw_sheet(
        config_path=Path(args.config),
        state_name=args.state,
        source_image=Path(args.image),
        grid=args.grid,
        expected_frames=args.frames,
        fps=args.fps,
        loop=args.loop,
        hold=args.hold,
    )
    _emit(
        {"ok": True, **result},
        args.json,
        [
            f"Imported sheet '{result['state']}' for '{result['id']}': "
            f"{result['path']} ({result['grid']}, {result['frames']}f, sha256={result['sha256'][:12]})"
        ],
    )
    return 0


def _cmd_build(args: argparse.Namespace) -> int:
    overrides: dict[str, Any] = {}
    if args.cell:
        overrides["cell"] = list(_parse_pair(args.cell, "x"))
    if args.pivot:
        overrides["pivot"] = list(_parse_pair(args.pivot, ","))
    if args.key_color:
        overrides["key_color"] = normalize_hex_color(args.key_color)
    if args.target_body_width is not None:
        overrides["target_body_width"] = int(args.target_body_width)

    out_dir = Path(args.output_dir) if args.output_dir else Path("outputs") / Path(args.config).stem
    result = build_character(
        config=Path(args.config),
        output_dir=out_dir,
        overrides=overrides or None,
        export_preview_artifacts=not args.no_previews,
        poc03_golden=args.poc03_golden,
        validate_output=not args.skip_validate,
    )
    lines = [
        f"Built '{result['id']}' ({result['tier']}): {result['total_frames']} frames across {result['pages_count']} page(s)",
        f"  states: {', '.join(result['built_states'])}",
    ]
    if result["skipped_optional_states"]:
        lines.append(f"  skipped optional: {', '.join(result['skipped_optional_states'])}")
    _emit(result, args.json, lines)
    return 0


def _cmd_validate(args: argparse.Namespace) -> int:
    schema_path = Path(args.schema) if args.schema else None
    res = validate_bundle(
        Path(args.target),
        schema_path=schema_path,
        strict_pixel=not args.no_strict_pixel,
        key_color=args.key_color,
    )
    payload = res.to_dict()
    lines = [
        f"Validation {'PASS' if res.ok else 'FAIL'}: "
        f"{len(res.errors)} error(s), {len(res.warnings)} warning(s)",
    ]
    if res.summary:
        lines.append(
            f"  id={res.summary.get('id')} pages={res.summary.get('pages_count')} "
            f"states={res.summary.get('states_count')} frames={res.summary.get('total_frames')} "
            f"semi_alpha={res.summary.get('total_semi_alpha_pixels')} "
            f"residual_chroma={res.summary.get('total_residual_chroma_pixels')}"
        )
    for err in res.errors[:10]:
        lines.append(f"  ERROR [{err['code']}] {err['path']}: {err['message']}")
    for warn in res.warnings[:5]:
        lines.append(f"  WARN  [{warn['code']}] {warn['path']}: {warn['message']}")
    _emit(payload, args.json, lines)
    return 0 if res.ok else 1


def _cmd_preview(args: argparse.Namespace) -> int:
    bundle_dir: Path | None = None
    if args.bundle:
        p = Path(args.bundle).resolve()
        bundle_dir = p.parent if p.is_file() else p

    if args.artifacts_only:
        if bundle_dir is None:
            raise ConfigError("--artifacts-only requires a bundle directory or manifest.json path")
        manifest_path = bundle_dir / "manifest.json"
        if not manifest_path.is_file():
            raise ConfigError(f"manifest.json not found in {bundle_dir.name}")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        info = export_previews(bundle_dir, manifest)
        _emit({"ok": True, **info}, args.json, [f"Exported preview artifacts into {bundle_dir.name}"])
        return 0

    try:
        from character_pixel.preview.server import serve_preview
    except ImportError as exc:
        logger.error("Preview server module not available: %s", exc)
        return 1

    serve_preview(
        bundle_dir=bundle_dir,
        host=args.host,
        port=args.port,
        open_browser=args.open,
    )
    return 0


def _cmd_export(args: argparse.Namespace) -> int:
    target_path = Path(args.source).resolve()
    bundle_dir = target_path.parent if target_path.is_file() else target_path
    if not (bundle_dir / "manifest.json").is_file():
        raise ConfigError(f"Bundle manifest.json not found in {bundle_dir.name}")

    try:
        from character_pixel.exporters import export_bundle
    except ImportError as exc:
        logger.error("Exporters module not available: %s", exc)
        return 1

    out_dir = Path(args.output_dir).resolve()
    sig = inspect.signature(export_bundle)
    kwargs: dict[str, Any] = {
        "bundle_dir": bundle_dir,
        "target": args.target,
        "out_dir": out_dir,
    }
    if "allow_aliases" in sig.parameters:
        kwargs["allow_aliases"] = args.allow_aliases
    if "allow_overwrite" in sig.parameters:
        kwargs["allow_overwrite"] = args.allow_overwrite
    result = export_bundle(**kwargs)

    lines = [f"Exported '{args.target}' bundle -> {out_dir.name}"]
    _emit(result if isinstance(result, dict) else {"ok": True, "result": result}, args.json, lines)
    return 0


def _cmd_apl_inspect(args: argparse.Namespace) -> int:
    res = inspect_game_repo(Path(args.game_root), expected_ref=args.ref)
    lines = [
        f"APL inspect {'PASS' if res['ok'] else 'FAIL'} "
        f"(branch={res['target']['branch']}, sha={res['target']['head_sha'][:12]}, "
        f"dirty={res['target']['is_dirty']})",
        f"  sprites={len(res['inventory']['sprite_jsons'])} json / {len(res['inventory']['sprite_pngs'])} png "
        f"| ui={len(res['inventory']['ui_pngs'])} png | audio={len(res['inventory']['audio_wavs'])} wav",
    ]
    for err in res["errors"]:
        lines.append(f"  ERROR [{err['code']}] {err['message']}")
    _emit(res, args.json, lines)
    return 0 if res["ok"] else 1


def _cmd_apl_plan(args: argparse.Namespace) -> int:
    res = plan_apl_integration(
        bundle_path=Path(args.bundle),
        game_root=Path(args.game_root),
        profile=args.profile,
        mapping_path=Path(args.mapping),
        output_dir=Path(args.output_dir),
        expected_ref=args.ref,
        allow_overwrite=args.allow_overwrite,
        allow_delete=args.allow_delete,
        allow_aliases=args.allow_aliases,
        production_ready=args.production_ready,
    )
    lines = [
        f"APL plan PASS: id={res['plan_id']} -> {res['plan_path']}",
        f"  add={len(res['proposed_add'])} replace={len(res['proposed_replace'])} "
        f"delete={len(res['proposed_delete'])} production_ready={res['production_ready']}",
    ]
    _emit(res, args.json, lines)
    return 0


def _cmd_apl_verify(args: argparse.Namespace) -> int:
    res = verify_apl_plan(Path(args.plan), Path(args.game_root))
    lines = [
        f"APL verify {'PASS' if res['ok'] else 'FAIL'}: "
        f"plan_id={res['plan_id']} state={res['state']}",
    ]
    for err in res["errors"]:
        lines.append(f"  ERROR [{err['code']}] {err['message']}")
    _emit(res, args.json, lines)
    return 0 if res["ok"] else 1


def _cmd_apl_apply(args: argparse.Namespace) -> int:
    res = apply_apl_plan(
        plan_path=Path(args.plan),
        sandbox_root=Path(args.sandbox_root),
        confirm_sandbox=args.confirm_sandbox,
        run_packer=args.run_packer,
        receipt_dir=Path(args.receipt_dir) if args.receipt_dir else None,
    )
    lines = [
        f"APL apply {res['status'].upper()}: plan_id={res['plan_id']} "
        f"applied={res['applied_count']} idempotent={res['idempotent']}",
    ]
    _emit(res, args.json, lines)
    return 0


def _cmd_apl_rollback(args: argparse.Namespace) -> int:
    res = rollback_apl_receipt(
        receipt_path=Path(args.receipt),
        sandbox_root=Path(args.sandbox_root),
        confirm_sandbox=True,
    )
    lines = [
        f"APL rollback {res['status'].upper()}: plan_id={res['plan_id']} "
        f"restored={res['restored_count']} idempotent={res['idempotent']}",
    ]
    _emit(res, args.json, lines)
    return 0


def _cmd_demo(args: argparse.Namespace) -> int:
    repo_root = find_repo_root()
    candidates = [
        repo_root / "configs" / "gate_warden.json",
        repo_root / "examples" / "gate_warden" / "build_config.json",
    ]
    config_path = next((p for p in candidates if p.is_file()), None)
    if config_path is None:
        raise ConfigError("Offline demo config (configs/gate_warden.json) not found")

    out_dir = Path(args.output_dir)
    result = build_character(
        config=config_path,
        output_dir=out_dir,
        export_preview_artifacts=not args.no_previews,
        poc03_golden=args.poc03_golden,
        validate_output=True,
    )
    lines = [
        f"Demo build PASS for '{result['id']}' ({result['total_frames']} frames, {result['pages_count']} page(s))",
        f"  states: {', '.join(result['built_states'])}",
    ]
    if result["skipped_optional_states"]:
        lines.append(f"  optional states not present: {', '.join(result['skipped_optional_states'])}")
    _emit(result, args.json, lines)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="character-pixel",
        description="Deterministic offline-first 2D pixel-art sprite pipeline.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable debug logging")
    parser.add_argument("-q", "--quiet", action="store_true", help="Only print warnings/errors")

    sub = parser.add_subparsers(dest="command", required=True)

    # doctor
    p_doc = sub.add_parser("doctor", help="Inspect Python, dependencies, and offline readiness")
    p_doc.add_argument("--output-dir", default="outputs", help="Output directory to probe for writability")
    p_doc.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    p_doc.set_defaults(func=_cmd_doctor)

    # init
    p_init = sub.add_parser("init", help="Scaffold a new character workspace and 9-state config")
    p_init.add_argument("character_id", help="ASCII snake_case character ID")
    p_init.add_argument("--tier", default="standard", choices=("standard", "elite", "boss"))
    p_init.add_argument("--output-dir", default=".", help="Workspace directory")
    p_init.add_argument("--cell", default="192x192", help="Cell dimensions WxH")
    p_init.add_argument("--pivot", default="96,184", help="Ground pivot X,Y")
    p_init.add_argument("--key-color", default="#00FF00", help="Default chroma-key hex color")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing config")
    p_init.add_argument("--json", action="store_true")
    p_init.set_defaults(func=_cmd_init)

    # import-reference
    p_ref = sub.add_parser("import-reference", help="Import and hash-register a character reference PNG")
    p_ref.add_argument("config", help="Path to character build config JSON")
    p_ref.add_argument("image", help="Path to reference PNG image")
    p_ref.add_argument("--canonical", action="store_true", help="Register as canonical pixel sprite")
    p_ref.add_argument("--json", action="store_true")
    p_ref.set_defaults(func=_cmd_import_reference)

    # import-sheet
    p_sh = sub.add_parser("import-sheet", help="Import a raw sprite sheet PNG for a character state")
    p_sh.add_argument("config", help="Path to character build config JSON")
    p_sh.add_argument("--state", required=True, help="ASCII snake_case state name (e.g. idle, attack)")
    p_sh.add_argument("image", help="Path to raw sprite sheet PNG")
    p_sh.add_argument("--grid", help="Grid layout ROWSxCOLS (e.g. 2x3, 1x3, 2x4, 2x5, 3x4)")
    p_sh.add_argument("--frames", type=int, help="Expected frame count")
    p_sh.add_argument("--fps", type=float, help="Playback FPS")
    p_sh.add_argument("--loop", action=argparse.BooleanOptionalAction, default=None)
    p_sh.add_argument("--hold", action=argparse.BooleanOptionalAction, default=None)
    p_sh.add_argument("--json", action="store_true")
    p_sh.set_defaults(func=_cmd_import_sheet)

    # build
    p_bld = sub.add_parser("build", help="Run full offline sprite pipeline and pack atlas pages")
    p_bld.add_argument("config", help="Path to character build config JSON")
    p_bld.add_argument("-o", "--output-dir", help="Output bundle directory")
    p_bld.add_argument("--poc03-golden", action="store_true", help="Build only the 4 POC-03 golden states")
    p_bld.add_argument("--cell", help="Override cell dimensions WxH")
    p_bld.add_argument("--pivot", help="Override pivot X,Y")
    p_bld.add_argument("--key-color", help="Override chroma key hex color")
    p_bld.add_argument("--target-body-width", type=int, help="Override canonical target body width")
    p_bld.add_argument("--no-previews", action="store_true", help="Skip GIF and contact sheet generation")
    p_bld.add_argument("--skip-validate", action="store_true", help="Skip post-build validation")
    p_bld.add_argument("--json", action="store_true")
    p_bld.set_defaults(func=_cmd_build)

    # validate
    p_val = sub.add_parser("validate", help="Validate manifest schema, checksums, geometry, and pixel QC")
    p_val.add_argument("target", help="Path to manifest.json or built bundle directory")
    p_val.add_argument("--schema", help="Optional path to manifest.schema.json")
    p_val.add_argument("--key-color", default="#00FF00", help="Chroma key color for residual check")
    p_val.add_argument("--no-strict-pixel", action="store_true", help="Allow semi-transparent alpha pixels")
    p_val.add_argument("--json", action="store_true")
    p_val.set_defaults(func=_cmd_validate)

    # preview
    p_prv = sub.add_parser("preview", help="Launch local preview server or export static preview artifacts")
    p_prv.add_argument("bundle", nargs="?", help="Optional bundle directory or manifest.json path")
    p_prv.add_argument("--host", default="127.0.0.1", help="Bind host (default 127.0.0.1)")
    p_prv.add_argument("--port", type=int, default=8765, help="Bind port (default 8765)")
    p_prv.add_argument("--open", action="store_true", help="Open browser automatically")
    p_prv.add_argument("--artifacts-only", action="store_true", help="Only write GIFs & contact sheets")
    p_prv.add_argument("--json", action="store_true")
    p_prv.set_defaults(func=_cmd_preview)

    # export
    p_exp = sub.add_parser("export", help="Export built bundle to target engine layout")
    p_exp.add_argument("source", help="Path to manifest.json or built bundle directory")
    p_exp.add_argument("--target", required=True, choices=("generic", "roblox"), help="Export target")
    p_exp.add_argument("-o", "--output-dir", required=True, help="Export output directory")
    p_exp.add_argument("--allow-aliases", action="store_true", help="Allow explicit aliased missing states")
    p_exp.add_argument("--allow-overwrite", action="store_true", help="Allow overwriting existing export files")
    p_exp.add_argument("--json", action="store_true")
    p_exp.set_defaults(func=_cmd_export)

    # demo
    p_demo = sub.add_parser("demo", help="Run offline end-to-end Gate Warden sample build")
    p_demo.add_argument("-o", "--output-dir", default="outputs/demo", help="Demo output directory")
    p_demo.add_argument("--poc03-golden", action="store_true", help="Build only the 4 POC-03 golden states")
    p_demo.add_argument("--no-previews", action="store_true", help="Skip GIF and contact sheet generation")
    p_demo.add_argument("--json", action="store_true")
    p_demo.set_defaults(func=_cmd_demo)

    # apl bridge
    p_apl = sub.add_parser("apl", help="Reusable APL integration bridge (plan/verify/sandbox-apply/rollback)")
    apl_sub = p_apl.add_subparsers(dest="apl_command", required=True)

    p_apl_ins = apl_sub.add_parser("inspect", help="Read-only inspection of an APL repository copy")
    p_apl_ins.add_argument("--game-root", required=True, help="Path to APL repository copy")
    p_apl_ins.add_argument("--ref", help="Optional expected branch name or commit SHA prefix")
    p_apl_ins.add_argument("--json", action="store_true")
    p_apl_ins.set_defaults(func=_cmd_apl_inspect)

    p_apl_plan = apl_sub.add_parser("plan", help="Generate deterministic read-only integration plan")
    p_apl_plan.add_argument("--bundle", required=True, help="Path to bundle manifest.json or directory")
    p_apl_plan.add_argument("--game-root", required=True, help="Path to APL repository copy")
    p_apl_plan.add_argument("--profile", required=True, choices=APL_SUPPORTED_PROFILES, help="Target runtime profile")
    p_apl_plan.add_argument("--mapping", required=True, help="Path to identity/approval mapping JSON")
    p_apl_plan.add_argument("--output-dir", required=True, help="Output directory for plan, staged files, and patches")
    p_apl_plan.add_argument("--ref", help="Optional expected branch name or commit SHA prefix")
    p_apl_plan.add_argument("--allow-overwrite", action="store_true", help="Allow replacing existing actor files")
    p_apl_plan.add_argument("--allow-delete", action="store_true", help="Allow delete operations")
    p_apl_plan.add_argument("--allow-aliases", action="store_true", help="Allow non-production aliased states")
    p_apl_plan.add_argument("--production-ready", action="store_true", help="Require production_ready approvals & non-alias states")
    p_apl_plan.add_argument("--json", action="store_true")
    p_apl_plan.set_defaults(func=_cmd_apl_plan)

    p_apl_ver = apl_sub.add_parser("verify", help="Read-only verification of plan against target game root")
    p_apl_ver.add_argument("--plan", required=True, help="Path to plan.json")
    p_apl_ver.add_argument("--game-root", required=True, help="Path to APL repository copy")
    p_apl_ver.add_argument("--json", action="store_true")
    p_apl_ver.set_defaults(func=_cmd_apl_verify)

    p_apl_app = apl_sub.add_parser("apply", help="Atomically apply plan into a marked disposable sandbox")
    p_apl_app.add_argument("--plan", required=True, help="Path to plan.json")
    p_apl_app.add_argument("--sandbox-root", required=True, help="Path to marked disposable sandbox copy")
    p_apl_app.add_argument("--confirm-sandbox", action="store_true", help="Explicit confirmation for sandbox mutation")
    p_apl_app.add_argument("--run-packer", action="store_true", help="Run tools/ui/pack.py isolation check inside sandbox")
    p_apl_app.add_argument("--receipt-dir", help="Optional directory for backups and receipt.json")
    p_apl_app.add_argument("--json", action="store_true")
    p_apl_app.set_defaults(func=_cmd_apl_apply)

    p_apl_rb = apl_sub.add_parser("rollback", help="Verify and roll back a sandbox using receipt.json")
    p_apl_rb.add_argument("--receipt", required=True, help="Path to receipt.json")
    p_apl_rb.add_argument("--sandbox-root", required=True, help="Path to marked disposable sandbox copy")
    p_apl_rb.add_argument("--json", action="store_true")
    p_apl_rb.set_defaults(func=_cmd_apl_rollback)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _configure_logging(args.verbose, args.quiet)

    try:
        return int(args.func(args))
    except AplBridgeError as exc:
        if getattr(args, "json", False):
            print(
                json.dumps(
                    {
                        "ok": False,
                        "code": exc.code,
                        "message": exc.message,
                        "details": exc.details,
                    },
                    indent=2,
                    sort_keys=True,
                    ensure_ascii=True,
                )
            )
        else:
            logger.error("%s", exc)
        return 2
    except (ConfigError, ExtractionError, NormalizationError, PackError) as exc:
        logger.error("%s", exc)
        return 2
    except (BuildError, ValueError, FileNotFoundError, FileExistsError) as exc:
        if getattr(args, "json", False) and isinstance(exc, FileExistsError):
            print(
                json.dumps(
                    {"ok": False, "code": "FILE_EXISTS", "message": str(exc)},
                    indent=2,
                    sort_keys=True,
                    ensure_ascii=True,
                )
            )
            return 2
        logger.error("%s", exc)
        return 2 if isinstance(exc, FileExistsError) else 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
