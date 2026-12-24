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
from character_pixel.factory import (
    FactoryError,
    add_phase,
    add_skill,
    add_vfx_component,
    apply_frame_patch,
    approve_canonical,
    build_identity_lock,
    build_project,
    cancel_batch,
    compose_body_and_vfx,
    create_animation_plan,
    create_batch,
    dispatch_state_job,
    export_minimal_runtime_package,
    export_portable_bundle,
    export_project,
    export_unified_package,
    get_provider_status,
    import_job_result,
    import_portable_bundle,
    import_project_reference,
    init_project,
    list_jobs,
    list_phases,
    list_projects,
    list_skills,
    list_vfx_components,
    load_animation_plan,
    load_batch,
    load_project,
    migrate_legacy_config,
    normalize_component_sheet,
    normalize_phase_sheet,
    normalize_skill_body_sheet,
    pause_batch,
    plan_targeted_repair,
    propose_skill_set,
    render_runtime_skill_previews,
    register_canonical_candidate,
    reconcile_unknown_job,
    resume_batch,
    rollback_project_release,
    rollback_state_revision,
    run_batch,
    run_project_qc,
    save_review_decision,
    validate_phase_manifest,
    validate_skill_set,
    validate_vfx_components,
    verify_portable_bundle,
    verify_runtime_only_playback,
    worker_claim,
    worker_complete,
    worker_doctor,
    worker_drain,
    worker_fail,
    worker_reconcile,
    worker_status,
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


def _parse_int_list(spec: str | None) -> list[int] | None:
    if not spec:
        return None
    return [int(tok.strip()) for tok in spec.split(",") if tok.strip()]


def _cmd_factory_init(args: argparse.Namespace) -> int:
    root = Path(args.projects_root)
    cell = _parse_pair(args.cell, "x") if args.cell else None
    pivot = _parse_pair(args.pivot, ",") if args.pivot else None
    states = [s.strip() for s in args.states.split(",") if s.strip()] if args.states else None
    proj = init_project(
        root,
        args.character_id,
        tier=args.tier,
        role=args.role,
        facing=args.facing,
        profile=args.profile,
        key_color=args.key_color,
        cell=cell,
        pivot=pivot,
        display_scale=args.display_scale,
        state_selection=states,
        notes=args.notes,
        force=args.force,
    )
    if args.reference:
        crop = [int(v.strip()) for v in args.crop_box.split(",")] if args.crop_box else None
        import_project_reference(root, args.character_id, Path(args.reference), crop_box=crop, allow_replace=args.force)
    if args.canonical:
        register_canonical_candidate(root, args.character_id, Path(args.canonical))
        build_identity_lock(root, args.character_id)
    plan = create_animation_plan(root, args.character_id)
    proj = load_project(root, args.character_id)
    payload = {"ok": True, "project": proj, "total_frames": plan["total_frames"], "state_count": len(plan["states"])}
    _emit(
        payload,
        args.json,
        [f"Initialized factory project '{proj['character_id']}' ({proj['tier']}, {proj['profile']}, {plan['total_frames']}f)"],
    )
    return 0


def _cmd_factory_status(args: argparse.Namespace) -> int:
    root = Path(args.projects_root)
    providers = get_provider_status()
    if not args.character_id:
        items = list_projects(root)
        payload = {
            "ok": True,
            "projects_count": len(items),
            "projects": [
                {
                    "character_id": p["character_id"],
                    "tier": p["tier"],
                    "profile": p["profile"],
                    "status": p["status"],
                    "current_canonical_rev": p.get("current_canonical_rev"),
                    "current_build_rev": p.get("current_build_rev"),
                    "owner_approved": p.get("owner_approved", False),
                    "game_integration_ready": False,
                }
                for p in items
            ],
            "providers": providers,
        }
        lines = [f"Factory projects: {len(items)} (direct_ai={providers['direct_ai_execution_available']})"]
        for p in payload["projects"]:
            lines.append(f"  {p['character_id']} [{p['status']}] tier={p['tier']} profile={p['profile']} build={p['current_build_rev']}")
        _emit(payload, args.json, lines)
        return 0

    proj = load_project(root, args.character_id)
    plan = None
    try:
        plan = load_animation_plan(root, args.character_id)
    except FactoryError:
        plan = None
    jobs = list_jobs(root, args.character_id)
    payload = {
        "ok": True,
        "project": proj,
        "plan": plan,
        "jobs": jobs,
        "providers": providers,
    }
    lines = [
        f"Project '{proj['character_id']}' status={proj['status']} tier={proj['tier']} profile={proj['profile']}",
        f"  canonical={proj.get('current_canonical_rev')} build={proj.get('current_build_rev')} owner_approved={proj.get('owner_approved', False)} game_integration_ready=False",
        f"  jobs={len(jobs)} direct_ai={providers['direct_ai_execution_available']}",
    ]
    _emit(payload, args.json, lines)
    return 0


def _cmd_factory_plan(args: argparse.Namespace) -> int:
    root = Path(args.projects_root)
    states = [s.strip() for s in args.states.split(",") if s.strip()] if args.states else None
    plan = create_animation_plan(root, args.character_id, profile=args.profile, states=states)
    _emit(
        {"ok": True, "plan": plan},
        args.json,
        [f"Planned '{plan['character_id']}' ({plan['profile']}): {len(plan['states'])} states, {plan['total_frames']} frames"],
    )
    return 0


def _cmd_factory_generate(args: argparse.Namespace) -> int:
    root = Path(args.projects_root)
    plan = load_animation_plan(root, args.character_id)
    target_states = [args.state] if args.state else list(plan.get("state_order", []))
    repair_frames = _parse_int_list(args.repair_frames)
    dispatched: list[dict[str, Any]] = []
    for st in target_states:
        res = dispatch_state_job(
            root,
            args.character_id,
            st,
            mode=args.mode,
            raw_rev=args.raw_rev,
            max_retries=args.max_retries,
            repair_frames=repair_frames,
        )
        dispatched.append(res)
    payload = {
        "ok": True,
        "character_id": args.character_id,
        "mode": args.mode,
        "jobs_count": len(dispatched),
        "jobs": dispatched,
        "direct_ai_execution_available": False,
    }
    lines = [f"Dispatched {len(dispatched)} {args.mode} job(s) for '{args.character_id}' (status=WAITING_FOR_AGENT):"]
    for j in dispatched:
        lines.append(f"  {j['state']}: {j['job_id']} [{j['status']}] -> {j['request_path']}")
    _emit(payload, args.json, lines)
    return 0


def _cmd_factory_import_result(args: argparse.Namespace) -> int:
    root = Path(args.projects_root)
    receipt = import_job_result(
        root,
        args.character_id,
        args.job_id,
        Path(args.image),
        receipt_path=Path(args.receipt) if args.receipt else None,
        expected_sha256=args.sha256,
        model=args.model,
    )
    _emit(
        {"ok": True, "receipt": receipt},
        args.json,
        [f"Imported '{receipt['state']}' job={receipt['job_id']} format={receipt['output_format']} sha256={receipt['output_sha256'][:12]}"],
    )
    return 0


def _cmd_factory_review(args: argparse.Namespace) -> int:
    root = Path(args.projects_root)
    result: dict[str, Any] = {"ok": True, "character_id": args.character_id}
    lines: list[str] = []
    if args.approve_canonical:
        meta = approve_canonical(
            root,
            args.character_id,
            rev=args.canonical_rev,
            reviewer=args.reviewer,
            notes=args.notes,
        )
        build_identity_lock(root, args.character_id, canonical_rev=meta["revision"])
        result["canonical_approval"] = meta
        lines.append(f"Approved canonical '{meta['revision']}' for '{args.character_id}' by {args.reviewer}")
    if args.qc or (not args.approve_canonical and not args.record_decision):
        qc = run_project_qc(root, args.character_id)
        result["qc"] = qc
        lines.append(f"QC '{args.character_id}': {qc['overall_status']} (technical_pass={qc['technical_pass']})")
    if args.record_decision:
        dec = save_review_decision(
            root,
            args.character_id,
            reviewer=args.reviewer,
            visual_reviewer_pass=args.visual_pass,
            owner_approved=args.owner_approve,
            notes=args.notes or "",
            state=args.state,
        )
        result["decision"] = dec
        lines.append(f"Recorded review decision: visual_pass={dec['visual_reviewer_pass']} owner_approved={dec['owner_approved']}")
    _emit(result, args.json, lines)
    return 0


def _cmd_factory_repair(args: argparse.Namespace) -> int:
    root = Path(args.projects_root)
    if args.rollback_rev:
        res = rollback_state_revision(root, args.character_id, args.state, args.rollback_rev)
        _emit(res, args.json, [f"Rolled back '{args.character_id}/{args.state}' -> {res['current_rev']}"])
        return 0
    if args.reconcile_job:
        res = reconcile_unknown_job(
            root,
            args.character_id,
            args.reconcile_job,
            resolution=args.resolution,
            notes=args.reason,
        )
        _emit({"ok": True, "job": res}, args.json, [f"Reconciled job '{args.reconcile_job}' -> {res['status']}"])
        return 0
    if args.patch_frame is not None:
        if not args.patch_image:
            raise FactoryError("MISSING_PATCH_IMAGE", "--patch-image is required with --patch-frame")
        res = apply_frame_patch(
            root,
            args.character_id,
            args.state,
            {args.patch_frame: Path(args.patch_image)},
            reason=args.reason,
        )
        _emit(
            {"ok": True, **res},
            args.json,
            [f"Patched '{args.character_id}/{args.state}' frame {args.patch_frame} -> {res['new_rev']}"],
        )
        return 0

    frames = _parse_int_list(args.frames)
    ticket = plan_targeted_repair(
        root,
        args.character_id,
        args.state,
        frame_indices=frames,
        reason=args.reason,
    )
    _emit(
        {"ok": True, "ticket": ticket},
        args.json,
        [f"Planned targeted repair for '{args.character_id}/{args.state}' ({ticket['scope']}) -> {ticket['ticket_path']}"],
    )
    return 0


def _cmd_factory_build(args: argparse.Namespace) -> int:
    res = build_project(
        Path(args.projects_root),
        args.character_id,
        build_rev=args.build_rev,
        profile_override=args.profile,
        schema_version=args.schema_version,
        export_previews_flag=not args.no_previews,
        validate_output=not args.skip_validate,
    )
    _emit(
        res,
        args.json,
        [
            f"Built factory project '{res['character_id']}' ({res['build_rev']}): "
            f"{res['total_frames']}f across {res['pages_count']} page(s) qc={res['qc_overall_status']}",
            f"  gates: technical={res['gates']['technical_pass']} visual={res['gates']['visual_reviewer_pass']} "
            f"owner={res['gates']['owner_approved']} export_compat={res['gates']['export_compatible']} "
            f"game_ready={res['gates']['game_integration_ready']}",
        ],
    )
    return 0


def _cmd_factory_export(args: argparse.Namespace) -> int:
    res = export_project(
        Path(args.projects_root),
        args.character_id,
        target=args.target,
        output_dir=Path(args.output_dir),
        build_rev=args.build_rev,
        allow_aliases=args.allow_aliases,
        allow_overwrite=args.allow_overwrite,
    )
    _emit(
        res,
        args.json,
        [f"Exported '{args.character_id}' ({res['build_rev']}) target={args.target} -> {args.output_dir}"],
    )
    return 0


def _cmd_factory_batch(args: argparse.Namespace) -> int:
    root = Path(args.projects_root)
    bdir = Path(args.batch_dir)
    if args.cancel:
        batch = cancel_batch(bdir, reason=args.reason or "cancelled via CLI")
    elif args.pause:
        batch = pause_batch(bdir, reason=args.reason or "paused via CLI")
    elif args.status:
        batch = load_batch(bdir)
    elif args.characters:
        cids = [c.strip() for c in args.characters.split(",") if c.strip()]
        create_batch(root, bdir, cids, batch_id=args.batch_id, mode=args.mode)
        batch = run_batch(root, bdir, force_states=args.force, max_retries=args.max_retries) if args.run else load_batch(bdir)
    else:
        batch = run_batch(root, bdir, force_states=args.force, max_retries=args.max_retries)
    _emit(
        {"ok": True, "batch": batch},
        args.json,
        [f"Batch '{batch['batch_id']}' status={batch['status']} paused={batch['paused']} cancelled={batch['cancelled']} chars={batch['summary'].get('total_characters', 0)}"],
    )
    return 0


def _cmd_factory_resume(args: argparse.Namespace) -> int:
    batch = resume_batch(Path(args.projects_root), Path(args.batch_dir), max_retries=args.max_retries)
    _emit(
        {"ok": True, "batch": batch},
        args.json,
        [f"Resumed batch '{batch['batch_id']}' status={batch['status']} chars={batch['summary'].get('total_characters', 0)}"],
    )
    return 0


def _cmd_factory_migrate(args: argparse.Namespace) -> int:
    res = migrate_legacy_config(
        Path(args.config),
        Path(args.projects_root),
        character_id=args.character_id,
        profile=args.profile,
        role=args.role,
        facing=args.facing,
        copy_assets=not args.no_copy_assets,
        force=args.force,
    )
    _emit(
        {"ok": True, **res},
        args.json,
        [f"Migrated '{args.config}' -> project '{res['project']['character_id']}' ({len(res['copied_states'])} raw states copied)"],
    )
    return 0


def _cmd_factory_rollback(args: argparse.Namespace) -> int:
    res = rollback_project_release(
        Path(args.projects_root),
        args.character_id,
        args.build_rev,
        reason=args.reason,
    )
    _emit(res, args.json, [f"Rolled back '{args.character_id}' release {res['from_rev']} -> {res['current_build_rev']}"])
    return 0


def _cmd_factory_worker_doctor(args: argparse.Namespace) -> int:
    root = Path(args.projects_root) if args.projects_root else None
    res = worker_doctor(root)
    lines = [
        f"Factory worker doctor (protocol v{res['protocol_version']}): {'PASS' if res['ok'] else 'FAIL'}",
        f"  WORKER_PROTOCOL_VALIDATED={res['WORKER_PROTOCOL_VALIDATED']}",
        f"  AI_EXECUTOR_CONNECTED={res['AI_EXECUTOR_CONNECTED']}",
        f"  OFFLINE_BUILD_AVAILABLE={res['OFFLINE_BUILD_AVAILABLE']}",
        f"  AGENT_AUTOMATED_AVAILABLE={res['AGENT_AUTOMATED_AVAILABLE']}",
        f"  DIRECT_AI_EXECUTION_AVAILABLE={res['DIRECT_AI_EXECUTION_AVAILABLE']}",
    ]
    _emit(res, args.json, lines)
    return 0 if res["ok"] else 1


def _cmd_factory_worker_status(args: argparse.Namespace) -> int:
    res = worker_status(Path(args.projects_root), character_id=args.character_id)
    lines = [
        f"Worker queue (v{res['protocol_version']}): {res['total_jobs']} job(s), "
        f"expired_leases={len(res['expired_leases'])}",
        f"  counts={res['status_counts']}",
    ]
    _emit(res, args.json, lines)
    return 0


def _cmd_factory_worker_claim(args: argparse.Namespace) -> int:
    res = worker_claim(
        Path(args.projects_root),
        worker_id=args.worker_id,
        character_id=args.character_id,
        job_id=args.job_id,
        lease_seconds=args.lease_seconds,
        dry_run=args.dry_run,
    )
    if res.get("claimed"):
        lines = [f"Claimed job '{res['job']['job_id']}' ({res['job']['character_id']}/{res['job']['state']}) lease={res['lease_token']}"]
    elif res.get("dry_run") and res.get("would_claim_job_id"):
        lines = [f"[DRY-RUN] Would claim job '{res['would_claim_job_id']}'"]
    else:
        lines = [f"No job claimed ({res.get('reason', 'none')})"]
    _emit(res, args.json, lines)
    return 0


def _cmd_factory_worker_complete(args: argparse.Namespace) -> int:
    res = worker_complete(
        Path(args.projects_root),
        args.job_id,
        Path(args.image),
        worker_id=args.worker_id,
        lease_token=args.lease_token,
        expected_sha256=args.sha256,
        receipt_path=Path(args.receipt) if args.receipt else None,
        model=args.model,
        run_qc=not args.no_qc,
        dry_run=args.dry_run,
    )
    if res.get("dry_run"):
        lines = [f"[DRY-RUN] Validated job '{res['job_id']}' sha256={res['validated_sha256'][:12]}"]
    else:
        lines = [f"Completed job '{res['job_id']}' -> {res['worker_status']} (qc={res['qc']['status'] if res.get('qc') else 'skipped'})"]
    _emit(res, args.json, lines)
    return 0


def _cmd_factory_worker_fail(args: argparse.Namespace) -> int:
    res = worker_fail(
        Path(args.projects_root),
        args.job_id,
        args.reason,
        worker_id=args.worker_id,
        failure_kind=args.failure_kind,
        lease_token=args.lease_token,
        dry_run=args.dry_run,
    )
    if res.get("dry_run"):
        lines = [f"[DRY-RUN] Would mark job '{res['job_id']}' -> {res['would_status']} (kind={res['failure_kind']})"]
    else:
        lines = [f"Failed job '{res['job_id']}' -> {res['worker_status']} (kind={res['failure_kind']}, backoff={res['backoff_seconds']}s)"]
    _emit(res, args.json, lines)
    return 0


def _cmd_factory_worker_reconcile(args: argparse.Namespace) -> int:
    res = worker_reconcile(
        Path(args.projects_root),
        job_id=args.job_id,
        resolution=args.resolution,
        notes=args.notes or "",
    )
    lines = [f"Reconciled {len(res.get('reconciled', []))} job(s): {res.get('reconciled', [])}"]
    _emit(res, args.json, lines)
    return 0


def _cmd_factory_worker_drain(args: argparse.Namespace) -> int:
    res = worker_drain(
        Path(args.projects_root),
        worker_id=args.worker_id,
        max_jobs=args.max_jobs,
        dry_run=args.dry_run,
    )
    lines = [
        f"Worker drain (status={res.get('status')}, dry_run={res['dry_run']}): eligible={res.get('eligible_count', 0)} processed={res.get('processed', 0)}",
        f"  AI_EXECUTOR_CONNECTED={res.get('AI_EXECUTOR_CONNECTED', False)} DIRECT_AI_EXECUTION_AVAILABLE={res.get('DIRECT_AI_EXECUTION_AVAILABLE', False)}",
    ]
    _emit(res, args.json, lines)
    return 0


def _load_spec_arg(spec_arg: str) -> dict[str, Any]:
    raw = str(spec_arg).strip()
    if raw.startswith("{"):
        data = json.loads(raw)
    else:
        p = Path(raw)
        if not p.is_file():
            raise FactoryError("SPEC_FILE_NOT_FOUND", f"Spec JSON file not found: {p.name}")
        data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise FactoryError("INVALID_SPEC", "Spec JSON must be an object")
    return data


def _cmd_factory_skill_propose(args: argparse.Namespace) -> int:
    res = propose_skill_set(
        Path(args.projects_root),
        args.character_id,
        tier=args.tier,
        role=args.role,
        element=args.element,
        weapon=args.weapon,
        count=args.count,
        overwrite=args.overwrite,
    )
    _emit(
        {"ok": True, "skill_set": res},
        args.json,
        [f"Proposed {len(res['skills'])} skill(s) for '{args.character_id}' (tier={res['tier']}, role={res['role']})"],
    )
    return 0


def _cmd_factory_skill_add(args: argparse.Namespace) -> int:
    spec = _load_spec_arg(args.spec)
    rec = add_skill(Path(args.projects_root), args.character_id, spec, allow_existing=args.allow_existing)
    _emit(
        {"ok": True, "skill": rec},
        args.json,
        [f"Added skill '{rec['skill_id']}' ({rec['revision']}, category={rec['category']}) for '{args.character_id}'"],
    )
    return 0


def _cmd_factory_skill_list(args: argparse.Namespace) -> int:
    items = list_skills(Path(args.projects_root), args.character_id, category=args.category, phase_id=args.phase_id)
    lines = [f"Skills for '{args.character_id}': {len(items)}"]
    for s in items:
        lines.append(f"  {s['skill_id']} ({s['revision']}) [{s['category']}] art={s.get('art_status')}")
    _emit({"ok": True, "character_id": args.character_id, "skills": items}, args.json, lines)
    return 0


def _cmd_factory_skill_validate(args: argparse.Namespace) -> int:
    res = validate_skill_set(Path(args.projects_root), args.character_id, strict_refs=args.strict_refs)
    lines = [
        f"Skill validation {'PASS' if res['ok'] else 'FAIL'} for '{args.character_id}': "
        f"skills={res['skill_count']} errors={len(res['errors'])} warnings={len(res['warnings'])}"
    ]
    _emit(res, args.json, lines)
    return 0 if res["ok"] else 1


def _cmd_factory_skill_normalize(args: argparse.Namespace) -> int:
    res = normalize_skill_body_sheet(
        Path(args.projects_root),
        args.character_id,
        args.skill_id,
        source_path=args.source,
        grid=args.grid,
        fps=args.fps,
        key_color=args.key_color,
        tolerance=args.tolerance,
        chroma_margin=args.chroma_margin,
        loop=args.loop,
        hold=args.hold,
        phase_id=args.phase_id,
        allow_empty_frames=args.allow_empty_frames,
        check_key_conflict=not args.no_key_conflict_check,
    )
    lines = [
        f"Normalized skill body '{res['skill_id']}' for '{args.character_id}': "
        f"qa={res['qa_status']} frames={res['frame_count']} grid={res['grid']} "
        f"opaque_key_max={res['opaque_key_ratio_max']} roundtrip={res['atlas_roundtrip_ok']}"
    ]
    _emit(res, args.json, lines)
    return 0 if res["ok"] else 1


def _cmd_factory_vfx_add(args: argparse.Namespace) -> int:
    spec = _load_spec_arg(args.spec)
    sheet = Path(args.sheet) if args.sheet else None
    rec = add_vfx_component(
        Path(args.projects_root),
        args.character_id,
        spec,
        sheet_image=sheet,
        allow_existing=args.allow_existing,
    )
    _emit(
        {"ok": True, "component": rec},
        args.json,
        [f"Added component '{rec['effect_id']}' ({rec['revision']}, kind={rec['kind']}, art={rec['art_status']})"],
    )
    return 0


def _cmd_factory_vfx_list(args: argparse.Namespace) -> int:
    items = list_vfx_components(Path(args.projects_root), args.character_id, kind=args.kind)
    lines = [f"VFX components for '{args.character_id}': {len(items)}"]
    for c in items:
        lines.append(f"  {c['effect_id']} ({c['revision']}) [{c['kind']}] art={c.get('art_status')}")
    _emit({"ok": True, "character_id": args.character_id, "components": items}, args.json, lines)
    return 0


def _cmd_factory_vfx_validate(args: argparse.Namespace) -> int:
    res = validate_vfx_components(Path(args.projects_root), args.character_id)
    lines = [
        f"VFX validation {'PASS' if res['ok'] else 'FAIL'} for '{args.character_id}': "
        f"ENGINE={res['BODY_VFX_ENGINE_VALIDATED']} REAL_ART={res['BODY_VFX_REAL_ART_VALIDATED']} "
        f"errors={len(res['errors'])}"
    ]
    _emit(res, args.json, lines)
    return 0 if res["ok"] else 1


def _cmd_factory_vfx_normalize(args: argparse.Namespace) -> int:
    root = Path(args.projects_root)
    cid = args.character_id
    if args.effect_id:
        res = normalize_component_sheet(
            root,
            cid,
            args.effect_id,
            grid=args.grid,
            key_color=args.key_color,
            tolerance=args.tolerance,
            chroma_margin=args.chroma_margin,
            allow_empty_frames=args.allow_empty_frames,
            check_key_conflict=not args.no_key_conflict_check,
        )
        lines = [
            f"Normalized VFX '{res['effect_id']}' for '{cid}': qa={res['qa']['qa_status']} "
            f"opaque_key_max={res['qa']['opaque_key_ratio']['max']} roundtrip={res['qa']['atlas_roundtrip_ok']}"
        ]
        _emit(res, args.json, lines)
        return 0 if res["ok"] else 1

    items = [c for c in list_vfx_components(root, cid) if c.get("kind") != "telegraph" and c.get("sheet_path")]
    results = []
    errors = []
    for c in items:
        eid = str(c["effect_id"])
        try:
            r = normalize_component_sheet(
                root,
                cid,
                eid,
                grid=args.grid,
                key_color=args.key_color,
                tolerance=args.tolerance,
                chroma_margin=args.chroma_margin,
                allow_empty_frames=args.allow_empty_frames,
                check_key_conflict=not args.no_key_conflict_check,
            )
            results.append(
                {
                    "effect_id": eid,
                    "ok": r["ok"],
                    "qa_status": r["qa"]["qa_status"],
                    "opaque_key_ratio_max": r["qa"]["opaque_key_ratio"]["max"],
                    "atlas_manifest_path": r["atlas_manifest_path"],
                }
            )
        except FactoryError as exc:
            errors.append({"effect_id": eid, "code": exc.code, "message": exc.message})
    ok = (not errors) and all(r["ok"] for r in results)
    payload = {
        "ok": ok,
        "character_id": cid,
        "normalized_count": len(results),
        "results": results,
        "errors": errors,
    }
    lines = [f"Normalized {len(results)} VFX component(s) for '{cid}': ok={ok} errors={len(errors)}"]
    _emit(payload, args.json, lines)
    return 0 if ok else 1


def _cmd_factory_vfx_compose(args: argparse.Namespace) -> int:
    ts_list = [float(t.strip()) for t in args.timestamps.split(",") if t.strip()] if args.timestamps else None
    res = compose_body_and_vfx(
        Path(args.projects_root),
        args.character_id,
        body_state=args.body_state,
        effect_id=args.effect_id,
        timestamps_ms=ts_list,
        output_dir=Path(args.output_dir) if args.output_dir else None,
        auto_normalize=not args.no_auto_normalize,
        layer_order=args.layer_order,
    )
    lines = [
        f"Composed '{args.body_state}' + '{args.effect_id}' ({len(res['samples'])} sample(s)): "
        f"ENGINE={res['BODY_VFX_ENGINE_VALIDATED']} REAL_ART={res['BODY_VFX_REAL_ART_VALIDATED']} "
        f"key_max={res['composite_qa']['opaque_key_ratio_max']}"
    ]
    _emit(res, args.json, lines)
    return 0


def _cmd_factory_phase_normalize(args: argparse.Namespace) -> int:
    root = Path(args.projects_root)
    cid = args.character_id
    if args.phase_id:
        res = normalize_phase_sheet(
            root,
            cid,
            args.phase_id,
            sheet_kind=args.sheet_kind,
            source_path=args.source,
            grid=args.grid,
            key_color=args.key_color,
            tolerance=args.tolerance,
            chroma_margin=args.chroma_margin,
            fps=args.fps,
            allow_empty_frames=args.allow_empty_frames,
            check_key_conflict=not args.no_key_conflict_check,
        )
        lines = [
            f"Normalized phase '{res['phase_id']}' for '{cid}': status={res['art_status']} "
            f"missing_clips={res['missing_combat_clips']}"
        ]
        _emit(res, args.json, lines)
        return 0 if res["ok"] else 1

    phases = [p for p in list_phases(root, cid) if p.get("phase_appearance_ref") or p.get("transition_animation_ref") or p.get("combat_clips")]
    results = []
    errors = []
    for p in phases:
        pid = str(p["phase_id"])
        try:
            r = normalize_phase_sheet(
                root,
                cid,
                pid,
                sheet_kind=args.sheet_kind,
                grid=args.grid,
                key_color=args.key_color,
                tolerance=args.tolerance,
                chroma_margin=args.chroma_margin,
                fps=args.fps,
                allow_empty_frames=args.allow_empty_frames,
                check_key_conflict=not args.no_key_conflict_check,
            )
            results.append(
                {
                    "phase_id": pid,
                    "ok": r["ok"],
                    "art_status": r["art_status"],
                    "missing_combat_clips": r["missing_combat_clips"],
                }
            )
        except FactoryError as exc:
            errors.append({"phase_id": pid, "code": exc.code, "message": exc.message})
    ok = (not errors) and all(r["ok"] for r in results)
    payload = {"ok": ok, "character_id": cid, "normalized_count": len(results), "results": results, "errors": errors}
    lines = [f"Normalized {len(results)} phase(s) for '{cid}': ok={ok} errors={len(errors)}"]
    _emit(payload, args.json, lines)
    return 0 if ok else 1


def _cmd_factory_verify_runtime(args: argparse.Namespace) -> int:
    res = verify_runtime_only_playback(
        Path(args.runtime_path),
        max_opaque_key_ratio=args.max_opaque_key_ratio,
    )
    blockers = res.get("blocker_codes") or []
    btxt = f" blockers={','.join(blockers)}" if blockers else ""
    lines = [
        f"Runtime-only verify {'PASS' if res['ok'] else 'FAIL'} for '{res.get('character_id')}': "
        f"raw_jpeg={res['raw_jpeg_count']} key_max={res['opaque_key_ratio_max']} "
        f"skills={res['skills_rendered']}/{res['skills_expected']} "
        f"phase_vars={res['phase_variants_rendered']}/{res['phase_variants_expected']} "
        f"layers={res['layers_rendered']}/{res['layers_expected']} "
        f"samples={res['timeline_samples_rendered']}/{res['timeline_samples_expected']} "
        f"composites={res['composites_checked']} events={res['events_checked']}{btxt}"
    ]
    _emit(res, args.json, lines)
    return 0 if res["ok"] else 1


def _cmd_factory_render_runtime_previews(args: argparse.Namespace) -> int:
    res = render_runtime_skill_previews(
        Path(args.runtime_path),
        Path(args.output_dir),
        max_opaque_key_ratio=args.max_opaque_key_ratio,
        render_anchor_overlays=bool(args.render_anchor_overlays),
    )
    cov = res.get("coverage") or {}
    sfc = cov.get("source_frame_coverage") or {}
    blockers = res.get("blocker_codes") or []
    btxt = f" blockers={','.join(blockers)}" if blockers else ""
    lines = [
        f"Runtime previews {'PASS' if res['ok'] else 'FAIL'} for '{res.get('character_id')}' "
        f"-> {args.output_dir}: gifs={res['gif_count']} "
        f"skills={cov.get('skills_rendered', 0)}/{cov.get('skills_expected', 0)} "
        f"logical={cov.get('logical_samples_total', cov.get('composites_checked', 0))} "
        f"encoded_gif_frames={cov.get('encoded_gif_frames_total', 0)} "
        f"src_cov={sfc.get('body_variants_full', 0)}/{sfc.get('body_variants_total', 0)}b,"
        f"{sfc.get('vfx_instances_full', 0)}/{sfc.get('vfx_instances_total', 0)}v{btxt}"
    ]
    _emit(res, args.json, lines)
    return 0 if res["ok"] else 1


def _cmd_factory_phase_add(args: argparse.Namespace) -> int:
    spec = _load_spec_arg(args.spec)
    rec = add_phase(Path(args.projects_root), args.character_id, spec, allow_existing=args.allow_existing)
    _emit(
        {"ok": True, "phase": rec},
        args.json,
        [f"Added phase '{rec['phase_id']}' ({rec['version']}) next={rec.get('next_phase_id')}"],
    )
    return 0


def _cmd_factory_phase_list(args: argparse.Namespace) -> int:
    items = list_phases(Path(args.projects_root), args.character_id)
    lines = [f"Phases for '{args.character_id}': {len(items)}"]
    for p in items:
        lines.append(f"  {p['phase_id']} ({p['version']}) -> {p.get('next_phase_id')} skills={len(p.get('active_skill_ids', []))}")
    _emit({"ok": True, "character_id": args.character_id, "phases": items}, args.json, lines)
    return 0


def _cmd_factory_phase_validate(args: argparse.Namespace) -> int:
    res = validate_phase_manifest(Path(args.projects_root), args.character_id, strict_refs=args.strict_refs)
    lines = [
        f"Phase validation {'PASS' if res['ok'] else 'FAIL'} for '{args.character_id}': "
        f"phases={res['phase_count']} errors={len(res['errors'])} warnings={len(res['warnings'])}"
    ]
    _emit(res, args.json, lines)
    return 0 if res["ok"] else 1


def _cmd_factory_export_unified(args: argparse.Namespace) -> int:
    res = export_unified_package(
        Path(args.projects_root),
        args.character_id,
        Path(args.output_dir),
        build_rev=args.build_rev,
        allow_overwrite=args.allow_overwrite,
        mode=args.mode,
    )
    blockers = res.get("blocker_codes") or []
    blocker_txt = f" blockers={','.join(blockers)}" if blockers else ""
    lines = [
        f"Unified export [{res['mode']}/{res['badge']}] {'PASS' if res['ok'] else 'BLOCKED'} for '{res['character_id']}' "
        f"-> {args.output_dir} (production_ok={res['production_ok']}{blocker_txt}, "
        f"game_integration_ready={res['gates']['game_integration_ready']})"
    ]
    _emit(res, args.json, lines)
    return 0 if res["ok"] else 1


def _cmd_factory_export_runtime(args: argparse.Namespace) -> int:
    res = export_minimal_runtime_package(
        Path(args.projects_root),
        args.character_id,
        Path(args.output_dir),
        mode=args.mode,
        allow_overwrite=args.allow_overwrite,
        build_rev=args.build_rev,
    )
    blockers = res.get("blocker_codes") or []
    blocker_txt = f" blockers={','.join(blockers)}" if blockers else ""
    lines = [
        f"Runtime export [{res['mode']}/{res['badge']}] {'PASS' if res['ok'] else 'BLOCKED'} for '{res['character_id']}' "
        f"-> {args.output_dir} (production_ok={res['production_ok']}{blocker_txt}, "
        f"game_integration_ready={res['gates']['game_integration_ready']})"
    ]
    _emit(res, args.json, lines)
    return 0 if res["ok"] else 1


def _cmd_factory_bundle_export(args: argparse.Namespace) -> int:
    res = export_portable_bundle(
        Path(args.projects_root),
        args.character_id,
        Path(args.output),
        allow_overwrite=args.allow_overwrite,
    )
    lines = [
        f"Exported portable bundle '{res['character_id']}' -> {res['bundle_path']} "
        f"({res['files_count']} files, {res['bundle_size_bytes']} bytes, sha256={res['bundle_sha256'][:12]})"
    ]
    _emit(res, args.json, lines)
    return 0


def _cmd_factory_bundle_verify(args: argparse.Namespace) -> int:
    res = verify_portable_bundle(Path(args.bundle))
    lines = [
        f"Bundle verify PASS: '{res['character_id']}' v{res['schema_version']} "
        f"({res['files_verified']} files, sha256={res['bundle_sha256'][:12]})"
    ]
    _emit(res, args.json, lines)
    return 0


def _cmd_factory_bundle_import(args: argparse.Namespace) -> int:
    res = import_portable_bundle(
        Path(args.bundle),
        Path(args.projects_root),
        character_id=args.character_id,
        allow_overwrite=args.allow_overwrite,
    )
    lines = [
        f"Imported portable bundle -> '{res['character_id']}' "
        f"({res['files_restored']} files restored, build={res['current_build_rev']})"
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

    # standalone character factory
    p_fac = sub.add_parser("factory", help="Standalone Character Generation Factory (R1-R6, R9)")
    fac_sub = p_fac.add_subparsers(dest="factory_command", required=True)

    pf_init = fac_sub.add_parser("init", help="Create a versioned factory project")
    pf_init.add_argument("character_id", help="ASCII snake_case character ID")
    pf_init.add_argument("--projects-root", default="projects")
    pf_init.add_argument("--tier", default="standard", choices=("standard", "elite", "boss"))
    pf_init.add_argument("--role", default="combatant")
    pf_init.add_argument("--facing", default="right", choices=("right", "left", "front", "back"))
    pf_init.add_argument("--profile", default="apl_legacy_9state")
    pf_init.add_argument("--key-color", default="#00FF00")
    pf_init.add_argument("--cell", help="Cell WxH override")
    pf_init.add_argument("--pivot", help="Pivot X,Y override")
    pf_init.add_argument("--display-scale", type=float, default=1.0)
    pf_init.add_argument("--states", help="Comma-separated state selection override")
    pf_init.add_argument("--reference", help="Optional reference image (PNG/JPEG/WebP)")
    pf_init.add_argument("--crop-box", help="Optional crop box x0,y0,x1,y1")
    pf_init.add_argument("--canonical", help="Optional canonical sprite image")
    pf_init.add_argument("--notes")
    pf_init.add_argument("--force", action="store_true")
    pf_init.add_argument("--json", action="store_true")
    pf_init.set_defaults(func=_cmd_factory_init)

    pf_stat = fac_sub.add_parser("status", help="Show factory project(s) and honest provider status")
    pf_stat.add_argument("character_id", nargs="?")
    pf_stat.add_argument("--projects-root", default="projects")
    pf_stat.add_argument("--json", action="store_true")
    pf_stat.set_defaults(func=_cmd_factory_status)

    pf_plan = fac_sub.add_parser("plan", help="Create/refresh animation_plan.json")
    pf_plan.add_argument("character_id")
    pf_plan.add_argument("--projects-root", default="projects")
    pf_plan.add_argument("--profile")
    pf_plan.add_argument("--states", help="Comma-separated state list override")
    pf_plan.add_argument("--json", action="store_true")
    pf_plan.set_defaults(func=_cmd_factory_plan)

    pf_gen = fac_sub.add_parser("generate", help="Emit honest agent_assisted or offline_manual job request(s)")
    pf_gen.add_argument("character_id")
    pf_gen.add_argument("--projects-root", default="projects")
    pf_gen.add_argument("--state", help="Single state to dispatch (default: all planned)")
    pf_gen.add_argument("--mode", default="agent_assisted", choices=("agent_assisted", "offline_manual"))
    pf_gen.add_argument("--raw-rev")
    pf_gen.add_argument("--max-retries", type=int, default=2)
    pf_gen.add_argument("--repair-frames", help="Comma-separated frame indices for targeted repair")
    pf_gen.add_argument("--json", action="store_true")
    pf_gen.set_defaults(func=_cmd_factory_generate)

    pf_imp = fac_sub.add_parser("import-result", help="Import generated/manual sheet with SHA-256 verification")
    pf_imp.add_argument("character_id")
    pf_imp.add_argument("--projects-root", default="projects")
    pf_imp.add_argument("--job-id", required=True)
    pf_imp.add_argument("--image", required=True)
    pf_imp.add_argument("--receipt")
    pf_imp.add_argument("--sha256")
    pf_imp.add_argument("--model", default="agent_image_generator")
    pf_imp.add_argument("--json", action="store_true")
    pf_imp.set_defaults(func=_cmd_factory_import_result)

    pf_rev = fac_sub.add_parser("review", help="Run machine QC and/or record explicit review/approval")
    pf_rev.add_argument("character_id")
    pf_rev.add_argument("--projects-root", default="projects")
    pf_rev.add_argument("--qc", action="store_true")
    pf_rev.add_argument("--approve-canonical", action="store_true")
    pf_rev.add_argument("--canonical-rev")
    pf_rev.add_argument("--record-decision", action="store_true")
    pf_rev.add_argument("--visual-pass", action="store_true")
    pf_rev.add_argument("--owner-approve", action="store_true")
    pf_rev.add_argument("--state")
    pf_rev.add_argument("--reviewer", default="owner")
    pf_rev.add_argument("--notes")
    pf_rev.add_argument("--json", action="store_true")
    pf_rev.set_defaults(func=_cmd_factory_review)

    pf_rep = fac_sub.add_parser("repair", help="Plan targeted repair, patch frame, rollback state, or reconcile job")
    pf_rep.add_argument("character_id")
    pf_rep.add_argument("--projects-root", default="projects")
    pf_rep.add_argument("--state", required=True)
    pf_rep.add_argument("--frames", help="Comma-separated frame indices for repair ticket")
    pf_rep.add_argument("--patch-frame", type=int)
    pf_rep.add_argument("--patch-image")
    pf_rep.add_argument("--rollback-rev")
    pf_rep.add_argument("--reconcile-job")
    pf_rep.add_argument("--resolution", default="failed", choices=("failed", "cancelled"))
    pf_rep.add_argument("--reason", default="targeted repair")
    pf_rep.add_argument("--json", action="store_true")
    pf_rep.set_defaults(func=_cmd_factory_repair)

    pf_bld = fac_sub.add_parser("build", help="Build factory project revision via deterministic offline pipeline")
    pf_bld.add_argument("character_id")
    pf_bld.add_argument("--projects-root", default="projects")
    pf_bld.add_argument("--build-rev")
    pf_bld.add_argument("--profile")
    pf_bld.add_argument("--schema-version", default="2.0.0")
    pf_bld.add_argument("--no-previews", action="store_true")
    pf_bld.add_argument("--skip-validate", action="store_true")
    pf_bld.add_argument("--json", action="store_true")
    pf_bld.set_defaults(func=_cmd_factory_build)

    pf_exp = fac_sub.add_parser("export", help="Export built factory project revision")
    pf_exp.add_argument("character_id")
    pf_exp.add_argument("--projects-root", default="projects")
    pf_exp.add_argument("--target", required=True, choices=("generic", "roblox"))
    pf_exp.add_argument("-o", "--output-dir", required=True)
    pf_exp.add_argument("--build-rev")
    pf_exp.add_argument("--allow-aliases", action="store_true")
    pf_exp.add_argument("--allow-overwrite", action="store_true")
    pf_exp.add_argument("--json", action="store_true")
    pf_exp.set_defaults(func=_cmd_factory_export)

    pf_bat = fac_sub.add_parser("batch", help="Create, run, inspect, pause, or cancel a batch checkpoint")
    pf_bat.add_argument("--projects-root", default="projects")
    pf_bat.add_argument("--batch-dir", required=True)
    pf_bat.add_argument("--batch-id", default="batch_default")
    pf_bat.add_argument("--characters", help="Comma-separated character IDs to initialize batch")
    pf_bat.add_argument("--mode", default="agent_assisted", choices=("agent_assisted", "offline_manual"))
    pf_bat.add_argument("--run", action="store_true")
    pf_bat.add_argument("--pause", action="store_true")
    pf_bat.add_argument("--cancel", action="store_true")
    pf_bat.add_argument("--status", action="store_true")
    pf_bat.add_argument("--force", action="store_true")
    pf_bat.add_argument("--max-retries", type=int, default=2)
    pf_bat.add_argument("--reason")
    pf_bat.add_argument("--json", action="store_true")
    pf_bat.set_defaults(func=_cmd_factory_batch)

    pf_res = fac_sub.add_parser("resume", help="Resume a paused batch without re-running accepted states")
    pf_res.add_argument("--projects-root", default="projects")
    pf_res.add_argument("--batch-dir", required=True)
    pf_res.add_argument("--max-retries", type=int, default=2)
    pf_res.add_argument("--json", action="store_true")
    pf_res.set_defaults(func=_cmd_factory_resume)

    pf_mig = fac_sub.add_parser("migrate", help="Migrate legacy configs/*.json into factory layout")
    pf_mig.add_argument("config")
    pf_mig.add_argument("--projects-root", default="projects")
    pf_mig.add_argument("--character-id")
    pf_mig.add_argument("--profile", default="apl_legacy_9state")
    pf_mig.add_argument("--role", default="combatant")
    pf_mig.add_argument("--facing", default="right", choices=("right", "left", "front", "back"))
    pf_mig.add_argument("--no-copy-assets", action="store_true")
    pf_mig.add_argument("--force", action="store_true")
    pf_mig.add_argument("--json", action="store_true")
    pf_mig.set_defaults(func=_cmd_factory_migrate)

    pf_rb = fac_sub.add_parser("rollback", help="Roll back project release pointer to a prior build revision")
    pf_rb.add_argument("character_id")
    pf_rb.add_argument("--projects-root", default="projects")
    pf_rb.add_argument("--build-rev", required=True)
    pf_rb.add_argument("--reason", default="rollback via CLI")
    pf_rb.add_argument("--json", action="store_true")
    pf_rb.set_defaults(func=_cmd_factory_rollback)

    # factory worker
    pf_wrk = fac_sub.add_parser("worker", help="Automated agent worker queue protocol (CP-04 R1)")
    wrk_sub = pf_wrk.add_subparsers(dest="worker_command", required=True)

    pw_doc = wrk_sub.add_parser("doctor", help="Check worker protocol version and honest capabilities")
    pw_doc.add_argument("--projects-root", default="projects")
    pw_doc.add_argument("--json", action="store_true")
    pw_doc.set_defaults(func=_cmd_factory_worker_doctor)

    pw_stat = wrk_sub.add_parser("status", help="Inspect worker queue status and expired leases")
    pw_stat.add_argument("--projects-root", default="projects")
    pw_stat.add_argument("--character-id")
    pw_stat.add_argument("--json", action="store_true")
    pw_stat.set_defaults(func=_cmd_factory_worker_status)

    pw_clm = wrk_sub.add_parser("claim", help="Atomically claim an eligible job with a timed lease")
    pw_clm.add_argument("--projects-root", default="projects")
    pw_clm.add_argument("--worker-id", required=True)
    pw_clm.add_argument("--character-id")
    pw_clm.add_argument("--job-id")
    pw_clm.add_argument("--lease-seconds", type=int, default=300)
    pw_clm.add_argument("--dry-run", action="store_true")
    pw_clm.add_argument("--json", action="store_true")
    pw_clm.set_defaults(func=_cmd_factory_worker_claim)

    pw_cmp = wrk_sub.add_parser("complete", help="Validate and complete a job (SHA-256, lock, symlink, QC)")
    pw_cmp.add_argument("--projects-root", default="projects")
    pw_cmp.add_argument("--job-id", required=True)
    pw_cmp.add_argument("--image", required=True)
    pw_cmp.add_argument("--worker-id", required=True)
    pw_cmp.add_argument("--lease-token")
    pw_cmp.add_argument("--sha256")
    pw_cmp.add_argument("--receipt")
    pw_cmp.add_argument("--model", default="agent_image_generator")
    pw_cmp.add_argument("--no-qc", action="store_true")
    pw_cmp.add_argument("--dry-run", action="store_true")
    pw_cmp.add_argument("--json", action="store_true")
    pw_cmp.set_defaults(func=_cmd_factory_worker_complete)

    pw_fail = wrk_sub.add_parser("fail", help="Record job failure with bounded retry backoff or BLOCKED")
    pw_fail.add_argument("--projects-root", default="projects")
    pw_fail.add_argument("--job-id", required=True)
    pw_fail.add_argument("--reason", required=True)
    pw_fail.add_argument("--worker-id", required=True)
    pw_fail.add_argument("--failure-kind", choices=("transient", "quota", "auth", "rights", "validation", "unknown"))
    pw_fail.add_argument("--lease-token")
    pw_fail.add_argument("--dry-run", action="store_true")
    pw_fail.add_argument("--json", action="store_true")
    pw_fail.set_defaults(func=_cmd_factory_worker_fail)

    pw_rec = wrk_sub.add_parser("reconcile", help="Expire stale leases or reconcile UNKNOWN_PROVIDER_RESULT")
    pw_rec.add_argument("--projects-root", default="projects")
    pw_rec.add_argument("--job-id")
    pw_rec.add_argument("--resolution", choices=("failed", "cancelled", "requeue"))
    pw_rec.add_argument("--notes", default="")
    pw_rec.add_argument("--json", action="store_true")
    pw_rec.set_defaults(func=_cmd_factory_worker_reconcile)

    pw_drn = wrk_sub.add_parser("drain", help="Inspect or drain eligible jobs (never fakes direct AI)")
    pw_drn.add_argument("--projects-root", default="projects")
    pw_drn.add_argument("--worker-id", default="drain_worker")
    pw_drn.add_argument("--max-jobs", type=int, default=10)
    pw_drn.add_argument("--dry-run", action="store_true")
    pw_drn.add_argument("--json", action="store_true")
    pw_drn.set_defaults(func=_cmd_factory_worker_drain)

    # factory bundle
    pf_bnd = fac_sub.add_parser("bundle", help="Portable project bundle (.zip) export/verify/import (CP-04 R9)")
    bnd_sub = pf_bnd.add_subparsers(dest="bundle_command", required=True)

    pb_exp = bnd_sub.add_parser("export", help="Export self-contained deterministic portable project .zip")
    pb_exp.add_argument("character_id")
    pb_exp.add_argument("-o", "--output", required=True)
    pb_exp.add_argument("--projects-root", default="projects")
    pb_exp.add_argument("--allow-overwrite", action="store_true")
    pb_exp.add_argument("--json", action="store_true")
    pb_exp.set_defaults(func=_cmd_factory_bundle_export)

    pb_ver = bnd_sub.add_parser("verify", help="Fail-closed verification of portable bundle .zip")
    pb_ver.add_argument("bundle")
    pb_ver.add_argument("--json", action="store_true")
    pb_ver.set_defaults(func=_cmd_factory_bundle_verify)

    pb_imp = bnd_sub.add_parser("import", help="Verify and atomically restore portable bundle into projects root")
    pb_imp.add_argument("bundle")
    pb_imp.add_argument("--projects-root", required=True)
    pb_imp.add_argument("--character-id")
    pb_imp.add_argument("--allow-overwrite", action="store_true")
    pb_imp.add_argument("--json", action="store_true")
    pb_imp.set_defaults(func=_cmd_factory_bundle_import)

    # factory skill (CP-05 R3+R4)
    pf_sk = fac_sub.add_parser("skill", help="Skill design engine (propose/add/list/validate)")
    sk_sub = pf_sk.add_subparsers(dest="skill_command", required=True)

    ps_prop = sk_sub.add_parser("propose", help="Propose versioned skill_set.json for tier/role/element/weapon")
    ps_prop.add_argument("character_id")
    ps_prop.add_argument("--projects-root", default="projects")
    ps_prop.add_argument("--tier", choices=("standard", "elite", "mini_boss", "boss", "raid_boss"))
    ps_prop.add_argument("--role")
    ps_prop.add_argument("--element")
    ps_prop.add_argument("--weapon")
    ps_prop.add_argument("--count", type=int)
    ps_prop.add_argument("--overwrite", action="store_true")
    ps_prop.add_argument("--json", action="store_true")
    ps_prop.set_defaults(func=_cmd_factory_skill_propose)

    ps_add = sk_sub.add_parser("add", help="Add a skill from JSON file or inline JSON")
    ps_add.add_argument("character_id")
    ps_add.add_argument("--projects-root", default="projects")
    ps_add.add_argument("--spec", required=True)
    ps_add.add_argument("--allow-existing", action="store_true")
    ps_add.add_argument("--json", action="store_true")
    ps_add.set_defaults(func=_cmd_factory_skill_add)

    ps_ls = sk_sub.add_parser("list", help="List skills in skill_set.json")
    ps_ls.add_argument("character_id")
    ps_ls.add_argument("--projects-root", default="projects")
    ps_ls.add_argument("--category")
    ps_ls.add_argument("--phase-id")
    ps_ls.add_argument("--json", action="store_true")
    ps_ls.set_defaults(func=_cmd_factory_skill_list)

    ps_val = sk_sub.add_parser("validate", help="Validate skill_set.json, event crossings, DAG & refs")
    ps_val.add_argument("character_id")
    ps_val.add_argument("--projects-root", default="projects")
    ps_val.add_argument("--strict-refs", action="store_true")
    ps_val.add_argument("--json", action="store_true")
    ps_val.set_defaults(func=_cmd_factory_skill_validate)

    ps_nrm = sk_sub.add_parser("normalize", help="Normalize a dedicated skill body sheet into a clean RGBA PNG atlas")
    ps_nrm.add_argument("character_id")
    ps_nrm.add_argument("--projects-root", default="projects")
    ps_nrm.add_argument("--skill-id", required=True)
    ps_nrm.add_argument("--source", required=True, help="Relative path inside project dir (or explicit file path)")
    ps_nrm.add_argument("--grid", required=True, help="Explicit grid ROWSxCOLS (e.g. 2x3, 1x4, 2x4)")
    ps_nrm.add_argument("--fps", type=float)
    ps_nrm.add_argument("--phase-id", help="Optional phase_id to store as phase_body_clips[phase_id]")
    ps_nrm.add_argument("--key-color")
    ps_nrm.add_argument("--tolerance", type=int, default=72)
    ps_nrm.add_argument("--chroma-margin", type=int, default=45)
    ps_nrm.add_argument("--loop", action="store_true")
    ps_nrm.add_argument("--hold", action="store_true")
    ps_nrm.add_argument("--allow-empty-frames", action="store_true")
    ps_nrm.add_argument("--no-key-conflict-check", action="store_true")
    ps_nrm.add_argument("--json", action="store_true")
    ps_nrm.set_defaults(func=_cmd_factory_skill_normalize)

    # factory vfx (CP-05 R5+R6)
    pf_vfx = fac_sub.add_parser("vfx", help="First-class VFX/projectile/telegraph/impact registry & composer")
    vfx_sub = pf_vfx.add_subparsers(dest="vfx_command", required=True)

    pv_add = vfx_sub.add_parser("add", help="Add a VFX/projectile/trail/impact/telegraph component")
    pv_add.add_argument("character_id")
    pv_add.add_argument("--projects-root", default="projects")
    pv_add.add_argument("--spec", required=True)
    pv_add.add_argument("--sheet")
    pv_add.add_argument("--allow-existing", action="store_true")
    pv_add.add_argument("--json", action="store_true")
    pv_add.set_defaults(func=_cmd_factory_vfx_add)

    pv_ls = vfx_sub.add_parser("list", help="List components in component_registry.json")
    pv_ls.add_argument("character_id")
    pv_ls.add_argument("--projects-root", default="projects")
    pv_ls.add_argument("--kind", choices=("vfx", "projectile", "trail", "impact", "telegraph"))
    pv_ls.add_argument("--json", action="store_true")
    pv_ls.set_defaults(func=_cmd_factory_vfx_list)

    pv_val = vfx_sub.add_parser("validate", help="Validate components with engine vs real-art separation")
    pv_val.add_argument("character_id")
    pv_val.add_argument("--projects-root", default="projects")
    pv_val.add_argument("--json", action="store_true")
    pv_val.set_defaults(func=_cmd_factory_vfx_validate)

    pv_nrm = vfx_sub.add_parser("normalize", help="Normalize VFX component sheet(s) into transparent RGBA PNG atlases")
    pv_nrm.add_argument("character_id")
    pv_nrm.add_argument("--projects-root", default="projects")
    pv_nrm.add_argument("--effect-id")
    pv_nrm.add_argument("--grid", help="Explicit grid ROWSxCOLS (e.g. 2x3, 1x4, 2x4, 2x5, 3x4)")
    pv_nrm.add_argument("--key-color")
    pv_nrm.add_argument("--tolerance", type=int, default=80)
    pv_nrm.add_argument("--chroma-margin", type=int, default=40)
    pv_nrm.add_argument("--allow-empty-frames", action="store_true")
    pv_nrm.add_argument("--no-key-conflict-check", action="store_true")
    pv_nrm.add_argument("--json", action="store_true")
    pv_nrm.set_defaults(func=_cmd_factory_vfx_normalize)

    pv_cmp = vfx_sub.add_parser("compose", help="Sample time-synced body + VFX composite frames")
    pv_cmp.add_argument("character_id")
    pv_cmp.add_argument("--projects-root", default="projects")
    pv_cmp.add_argument("--body-state", required=True)
    pv_cmp.add_argument("--effect-id", required=True)
    pv_cmp.add_argument("--timestamps", help="Comma-separated timestamps in ms (e.g. 0,100,250)")
    pv_cmp.add_argument("--layer-order", choices=("front", "behind"))
    pv_cmp.add_argument("--no-auto-normalize", action="store_true")
    pv_cmp.add_argument("-o", "--output-dir")
    pv_cmp.add_argument("--json", action="store_true")
    pv_cmp.set_defaults(func=_cmd_factory_vfx_compose)

    # factory phase (CP-05 R7)
    pf_ph = fac_sub.add_parser("phase", help="Multi-phase boss manager (add/list/validate)")
    ph_sub = pf_ph.add_subparsers(dest="phase_command", required=True)

    pp_add = ph_sub.add_parser("add", help="Add a boss phase from JSON file or inline JSON")
    pp_add.add_argument("character_id")
    pp_add.add_argument("--projects-root", default="projects")
    pp_add.add_argument("--spec", required=True)
    pp_add.add_argument("--allow-existing", action="store_true")
    pp_add.add_argument("--json", action="store_true")
    pp_add.set_defaults(func=_cmd_factory_phase_add)

    pp_ls = ph_sub.add_parser("list", help="List boss phases in phase_manifest.json")
    pp_ls.add_argument("character_id")
    pp_ls.add_argument("--projects-root", default="projects")
    pp_ls.add_argument("--json", action="store_true")
    pp_ls.set_defaults(func=_cmd_factory_phase_list)

    pp_val = ph_sub.add_parser("validate", help="Validate boss phase DAG, refs & staleness")
    pp_val.add_argument("character_id")
    pp_val.add_argument("--projects-root", default="projects")
    pp_val.add_argument("--strict-refs", action="store_true")
    pp_val.add_argument("--json", action="store_true")
    pp_val.set_defaults(func=_cmd_factory_phase_validate)

    pp_nrm = ph_sub.add_parser("normalize", help="Normalize boss phase appearance/transition/combat sheets into RGBA PNG atlases")
    pp_nrm.add_argument("character_id")
    pp_nrm.add_argument("--projects-root", default="projects")
    pp_nrm.add_argument("--phase-id")
    pp_nrm.add_argument("--sheet-kind", default="all", help="all | appearance | transition | combat:<state>")
    pp_nrm.add_argument("--source", help="Optional explicit source sheet path")
    pp_nrm.add_argument("--grid", help="Explicit grid ROWSxCOLS (e.g. 2x3, 1x3, 2x4, 2x5)")
    pp_nrm.add_argument("--key-color")
    pp_nrm.add_argument("--tolerance", type=int, default=72)
    pp_nrm.add_argument("--chroma-margin", type=int, default=45)
    pp_nrm.add_argument("--fps", type=float)
    pp_nrm.add_argument("--allow-empty-frames", action="store_true")
    pp_nrm.add_argument("--no-key-conflict-check", action="store_true")
    pp_nrm.add_argument("--json", action="store_true")
    pp_nrm.set_defaults(func=_cmd_factory_phase_normalize)

    # factory export-unified (CP-05 R9 / CP-05.1 R6 strict two-mode)
    pf_uni = fac_sub.add_parser("export-unified", help="Export standalone unified package (character+skills+vfx+phases)")
    pf_uni.add_argument("character_id")
    pf_uni.add_argument("-o", "--output-dir", required=True)
    pf_uni.add_argument("--projects-root", default="projects")
    pf_uni.add_argument("--build-rev")
    pf_uni.add_argument("--mode", choices=("preview", "production"), default="preview")
    pf_uni.add_argument("--allow-overwrite", action="store_true")
    pf_uni.add_argument("--json", action="store_true")
    pf_uni.set_defaults(func=_cmd_factory_export_unified)

    # factory export-runtime (CP-05.1 R9 minimal runtime package)
    pf_run = fac_sub.add_parser("export-runtime", help="Export minimal runtime-only package (PNG atlases + JSON manifests + SHA256SUMS.txt)")
    pf_run.add_argument("character_id")
    pf_run.add_argument("-o", "--output-dir", required=True)
    pf_run.add_argument("--projects-root", default="projects")
    pf_run.add_argument("--build-rev")
    pf_run.add_argument("--mode", choices=("preview", "production"), default="production")
    pf_run.add_argument("--allow-overwrite", action="store_true")
    pf_run.add_argument("--json", action="store_true")
    pf_run.set_defaults(func=_cmd_factory_export_runtime)

    # factory verify-runtime (CP-05.2.1 isolated full-timeline runtime-only playback verifier)
    pf_vrun = fac_sub.add_parser("verify-runtime", help="Verify isolated runtime-only package (.zip or dir) with zero authoring access")
    pf_vrun.add_argument("runtime_path", help="Path to minimal runtime .zip or extracted directory")
    pf_vrun.add_argument("--max-opaque-key-ratio", type=float, default=0.02)
    pf_vrun.add_argument("--json", action="store_true")
    pf_vrun.set_defaults(func=_cmd_factory_verify_runtime)

    # factory render-runtime-previews (CP-05.2.1 full-timeline GIF renderer from runtime package only)
    pf_rrp = fac_sub.add_parser("render-runtime-previews", help="Render full-timeline body/effect/composite GIFs from runtime package only")
    pf_rrp.add_argument("runtime_path", help="Path to minimal runtime .zip or extracted directory")
    pf_rrp.add_argument("-o", "--output-dir", required=True, help="Output directory for GIFs and preview_ledger.json")
    pf_rrp.add_argument("--max-opaque-key-ratio", type=float, default=0.02)
    pf_rrp.add_argument("--render-anchor-overlays", action="store_true", help="Emit anchor/landmark overlay PNGs and logical scale comparison strips")
    pf_rrp.add_argument("--json", action="store_true")
    pf_rrp.set_defaults(func=_cmd_factory_render_runtime_previews)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _configure_logging(args.verbose, args.quiet)

    try:
        return int(args.func(args))
    except FactoryError as exc:
        if getattr(args, "json", False):
            print(json.dumps(exc.to_dict(), indent=2, sort_keys=True, ensure_ascii=True))
        else:
            logger.error("%s", exc)
        return 2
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
