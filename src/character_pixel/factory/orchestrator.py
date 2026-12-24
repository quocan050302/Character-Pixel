"""R2: Honest two-mode provider orchestration with atomic journal, receipts, and bounded retries."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, Callable

from PIL import Image

from character_pixel.config import (
    atomic_write_json,
    parse_json_strict,
    sha256_file,
    to_relative_posix,
)
from character_pixel.factory.identity import load_identity, render_state_prompt
from character_pixel.factory.planner import load_animation_plan, save_animation_plan
from character_pixel.factory.project import load_project, project_dir_for, save_project
from character_pixel.factory.security import (
    FactoryError,
    next_revision_id,
    resolve_safe_path,
    validate_image_file,
    validate_revision_id,
)
from character_pixel.providers import (
    AntigravityImageProvider,
    ManualHandoffProvider,
    NON_RETRYABLE_FAILURE_KINDS,
    PROVIDER_MODES,
    classify_failure_kind,
    compute_job_id,
    list_providers,
)

JOB_SCHEMA_VERSION = "1.0.0"
DEFAULT_MAX_RETRIES = 2  # Up to 3 total attempts (attempt 1 + 2 transient retries)


def get_provider_status() -> dict[str, Any]:
    """Return strictly honest runtime availability for all registered providers."""
    return {
        "modes": list(PROVIDER_MODES),
        "providers": list_providers(),
        "direct_ai_execution_available": False,
        "note": (
            "Standalone Python CLI does not directly execute Antigravity's image-generator tool. "
            "Use mode='agent_assisted' to emit WAITING_FOR_AGENT job requests or mode='offline_manual' "
            "to verify manually supplied sprite sheets."
        ),
    }


def _journal_path(pdir: Path, state_name: str, rev: str) -> Path:
    return resolve_safe_path(pdir, f"raw/{state_name}/{rev}/journal.json")


def load_job_journal(
    projects_root: Path,
    character_id: str,
    state_name: str,
    rev: str,
) -> dict[str, Any]:
    """Load the atomic job journal for a character state revision."""
    pdir = project_dir_for(projects_root, character_id)
    jpath = _journal_path(pdir, state_name, validate_revision_id(rev))
    if not jpath.is_file():
        return {
            "schema_version": JOB_SCHEMA_VERSION,
            "character_id": character_id,
            "state": state_name,
            "raw_rev": rev,
            "jobs": {},
            "events": [],
        }
    try:
        data, dup_keys = parse_json_strict(jpath.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, ValueError) as exc:
        raise FactoryError("INVALID_JOURNAL_JSON", f"Malformed journal.json: {exc}") from exc
    if dup_keys:
        raise FactoryError("INVALID_JOURNAL_JSON", f"Duplicate keys in journal.json: {', '.join(dup_keys)}")
    return data


def _save_job_journal(
    projects_root: Path,
    character_id: str,
    state_name: str,
    rev: str,
    journal: dict[str, Any],
) -> Path:
    pdir = project_dir_for(projects_root, character_id)
    jpath = _journal_path(pdir, state_name, validate_revision_id(rev))
    jpath.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(jpath, journal, sort_keys=True)
    return jpath


def _find_job_record(
    projects_root: Path,
    character_id: str,
    job_id: str,
) -> tuple[str, str, dict[str, Any], dict[str, Any]]:
    """Locate (state_name, raw_rev, journal, job_entry) across project raw revisions.

    Fails closed with ``DUPLICATE_JOB_ID_COLLISION`` if the same job_id exists in
    more than one state/revision journal so an older revision can never be silently
    overwritten.
    """
    pdir = project_dir_for(projects_root, character_id)
    raw_root = resolve_safe_path(pdir, "raw")
    if not raw_root.is_dir():
        raise FactoryError("JOB_NOT_FOUND", f"No raw directory found for '{character_id}'")
    matches: list[tuple[str, str, dict[str, Any], dict[str, Any]]] = []
    for state_dir in sorted(raw_root.iterdir()):
        if not state_dir.is_dir() or state_dir.is_symlink():
            continue
        for rev_dir in sorted(state_dir.iterdir()):
            if not rev_dir.is_dir() or rev_dir.is_symlink():
                continue
            jpath = rev_dir / "journal.json"
            if not jpath.is_file():
                continue
            journal = load_job_journal(projects_root, character_id, state_dir.name, rev_dir.name)
            entry = journal.get("jobs", {}).get(job_id)
            if entry is not None:
                matches.append((state_dir.name, rev_dir.name, journal, entry))
    if not matches:
        raise FactoryError("JOB_NOT_FOUND", f"Job '{job_id}' not found in project '{character_id}'")
    if len(matches) > 1:
        locations = [f"{st}/{rv}" for st, rv, _, _ in matches]
        raise FactoryError(
            "DUPLICATE_JOB_ID_COLLISION",
            (
                f"Job '{job_id}' collides across multiple revisions ({', '.join(locations)}); "
                "refusing to write to avoid silently overwriting a prior revision."
            ),
            details={"job_id": job_id, "locations": locations},
        )
    return matches[0]


def list_jobs(
    projects_root: Path,
    character_id: str,
    *,
    state: str | None = None,
) -> list[dict[str, Any]]:
    """List all recorded generation jobs for a project, optionally filtered by state."""
    pdir = project_dir_for(projects_root, character_id)
    raw_root = resolve_safe_path(pdir, "raw")
    if not raw_root.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for state_dir in sorted(raw_root.iterdir()):
        if not state_dir.is_dir() or state_dir.is_symlink():
            continue
        if state is not None and state_dir.name != state:
            continue
        for rev_dir in sorted(state_dir.iterdir()):
            if not rev_dir.is_dir() or rev_dir.is_symlink():
                continue
            jpath = rev_dir / "journal.json"
            if not jpath.is_file():
                continue
            journal = load_job_journal(projects_root, character_id, state_dir.name, rev_dir.name)
            for jid in sorted(journal.get("jobs", {}).keys()):
                out.append(dict(journal["jobs"][jid]))
    return out


def _check_unresolved_inflight(journal: dict[str, Any], state_name: str) -> None:
    """Refuse double-dispatch if a previous job is stuck in DISPATCH_PENDING / UNKNOWN_PROVIDER_RESULT."""
    for jid, entry in journal.get("jobs", {}).items():
        st = entry.get("status")
        if st in ("DISPATCH_PENDING", "UNKNOWN_PROVIDER_RESULT"):
            raise FactoryError(
                "UNKNOWN_PROVIDER_RESULT",
                (
                    f"State '{state_name}' has unresolved job '{jid}' in status '{st}'. "
                    "Automatic re-dispatch is blocked to prevent duplicate provider charges. "
                    "Import its receipt or call reconcile_unknown_job() first."
                ),
                details={"job_id": jid, "status": st},
            )


def dispatch_state_job(
    projects_root: Path,
    character_id: str,
    state_name: str,
    *,
    mode: str = "agent_assisted",
    raw_rev: str | None = None,
    max_retries: int = DEFAULT_MAX_RETRIES,
    repair_frames: list[int] | None = None,
    prompt_override: str | None = None,
    entity_kind: str | None = None,
    skill_id: str | None = None,
    phase_id: str | None = None,
    component_id: str | None = None,
    provider_executor: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Create and journal a deterministic generation job request for a character state.

    Honest two-mode contract:
    - ``agent_assisted``: writes deterministic job request JSON and journal entry with
      status ``WAITING_FOR_AGENT`` plus exact Antigravity dispatch instructions. Never
      fakes direct Python AI execution!
    - ``offline_manual``: writes handoff spec/job request JSON ready for manual local
      image supply + SHA-256 verification.

    ``provider_executor`` is an optional dependency-injection hook strictly for
    deterministic automated tests with synthetic fake providers.
    """
    if mode not in PROVIDER_MODES:
        raise FactoryError("INVALID_MODE", f"Mode must be one of {PROVIDER_MODES}, got {mode!r}")
    if max_retries < 0:
        raise FactoryError("INVALID_MAX_RETRIES", "max_retries must be >= 0")

    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    plan = load_animation_plan(projects_root, character_id)
    if state_name not in plan.get("states", {}):
        raise FactoryError("STATE_NOT_IN_PLAN", f"State '{state_name}' not found in animation_plan.json")
    st_plan = plan["states"][state_name]

    identity = load_identity(projects_root, character_id)
    canonical_rev = str(identity["canonical_rev"])
    canonical_hash = str(identity["canonical_hash"])
    canonical_rel = str(identity["canonical_path"])
    canonical_full = resolve_safe_path(pdir, canonical_rel)
    if not canonical_full.is_file():
        raise FactoryError("CANONICAL_FILE_MISSING", f"Canonical image missing: {canonical_rel}")

    actual_canon_hash = sha256_file(canonical_full)
    if actual_canon_hash != canonical_hash:
        raise FactoryError(
            "CANONICAL_HASH_MISMATCH",
            f"Canonical file hash drifted ({actual_canon_hash[:12]} != {canonical_hash[:12]}); rebuild identity lock.",
        )

    # (a) Enforce identity lock matches active project canonical revision
    active_canon_rev = proj.get("current_canonical_rev")
    if active_canon_rev and canonical_rev != active_canon_rev:
        raise FactoryError(
            "STALE_IDENTITY_LOCK",
            (
                f"identity.json is locked to canonical '{canonical_rev}', but project active "
                f"canonical revision is '{active_canon_rev}'. Rebuild identity lock before generating."
            ),
        )

    existing_raw_revs = list(proj.get("revisions", {}).get("raw", {}).get(state_name, {}).keys())
    raw_root = resolve_safe_path(pdir, f"raw/{state_name}")
    if raw_root.is_dir():
        for entry in raw_root.iterdir():
            if entry.is_dir() and entry.name.startswith("rev_"):
                if entry.name not in existing_raw_revs:
                    existing_raw_revs.append(entry.name)

    if raw_rev is not None:
        resolved_rev = validate_revision_id(raw_rev)
    elif existing_raw_revs:
        latest_rev = max(existing_raw_revs)
        latest_raw_meta = proj.get("revisions", {}).get("raw", {}).get(state_name, {}).get(latest_rev)
        latest_journal = load_job_journal(projects_root, character_id, state_name, latest_rev)
        has_generated = bool(latest_raw_meta) or any(
            j.get("status") == "GENERATED" for j in latest_journal.get("jobs", {}).values()
        )
        # Preserve prior GENERATED raw revisions & rollback history by allocating a new revision
        # when re-dispatching (or when canonical_rev differs from the stored raw revision).
        if has_generated:
            resolved_rev = next_revision_id(existing_raw_revs)
        else:
            resolved_rev = latest_rev
    else:
        resolved_rev = "rev_001"

    journal = load_job_journal(projects_root, character_id, state_name, resolved_rev)
    _check_unresolved_inflight(journal, state_name)

    # Check bounded retry & permanent block state across ALL revisions of this state
    # sharing the same canonical_rev_hash so rev_002 increments attempt cleanly instead of resetting to 1.
    jobs_map = journal.setdefault("jobs", {})
    prior_attempts: list[int] = []
    for rev_name in sorted(set(existing_raw_revs) | {resolved_rev}):
        rev_journal = journal if rev_name == resolved_rev else load_job_journal(
            projects_root, character_id, state_name, rev_name
        )
        for j in rev_journal.get("jobs", {}).values():
            if j.get("canonical_rev_hash") == canonical_hash:
                prior_attempts.append(int(j.get("attempt", 0)))
    attempt = (max(prior_attempts) + 1) if prior_attempts else 1
    max_attempts = max_retries + 1

    # Refuse auto-retry if last job for this revision hit non-retryable block (quota/auth/rights)
    if jobs_map:
        last_job = sorted(jobs_map.values(), key=lambda j: int(j.get("attempt", 0)))[-1]
        if (
            last_job.get("canonical_rev_hash") == canonical_hash
            and last_job.get("status") == "BLOCKED"
            and last_job.get("failure_kind") in NON_RETRYABLE_FAILURE_KINDS
            and not repair_frames
        ):
            raise FactoryError(
                "JOB_BLOCKED",
                f"State '{state_name}' is BLOCKED ({last_job.get('failure_kind')}): {last_job.get('last_error')}",
                details={"job_id": last_job["job_id"], "failure_kind": last_job.get("failure_kind")},
            )

    grid = str(st_plan["grid"])
    rows, cols = int(st_plan["rows"]), int(st_plan["cols"])
    frames = int(st_plan["frames"])
    fps = float(st_plan["fps"])
    key_color = str(proj["key_color"])

    rendered_prompt = prompt_override or render_state_prompt(
        identity,
        state=state_name,
        grid=grid,
        frames=frames,
        key_color=key_color,
        beat_description=str(st_plan.get("beat_description", "")),
    )
    if repair_frames:
        rendered_prompt += f" TARGETED REPAIR ONLY for frame index(es): {sorted(int(i) for i in repair_frames)}."

    # Idempotency check BEFORE retry-limit check: if the latest job for the exact
    # same inputs is already WAITING_FOR_AGENT, return it without duplicating.
    if jobs_map:
        latest_same_canon = [
            j for j in jobs_map.values() if j.get("canonical_rev_hash") == canonical_hash
        ]
        if latest_same_canon:
            last_same = sorted(latest_same_canon, key=lambda j: int(j.get("attempt", 0)))[-1]
            same_id = compute_job_id(
                character_id=character_id,
                state=state_name,
                canonical_rev_hash=canonical_hash,
                rendered_prompt=rendered_prompt,
                grid=grid,
                attempt=int(last_same.get("attempt", 1)),
                mode=mode,
                repair_frames=repair_frames,
                raw_rev=resolved_rev,
                entity_kind=entity_kind,
                skill_id=skill_id,
                phase_id=phase_id,
                component_id=component_id,
            )
            if last_same.get("job_id") == same_id and last_same.get("status") == "WAITING_FOR_AGENT":
                return dict(last_same)

    if attempt > max_attempts and not repair_frames:
        raise FactoryError(
            "RETRY_LIMIT_EXCEEDED",
            f"State '{state_name}' reached retry cap ({max_attempts} attempt(s)). Create a new raw_rev or resolve manually.",
        )

    job_id = compute_job_id(
        character_id=character_id,
        state=state_name,
        canonical_rev_hash=canonical_hash,
        rendered_prompt=rendered_prompt,
        grid=grid,
        attempt=attempt,
        mode=mode,
        repair_frames=repair_frames,
        raw_rev=resolved_rev,
        entity_kind=entity_kind,
        skill_id=skill_id,
        phase_id=phase_id,
        component_id=component_id,
    )

    output_target = f"raw/{state_name}/{resolved_rev}/{state_name}.png"
    provider_name = "antigravity" if mode == "agent_assisted" else "manual"

    if mode == "agent_assisted":
        adapter = AntigravityImageProvider()
        dispatch_instructions = adapter.build_dispatch_instructions(
            job_id=job_id,
            character_id=character_id,
            state=state_name,
            grid=grid,
            output_target=output_target,
            input_path=canonical_rel,
            rendered_prompt=rendered_prompt,
            key_color=key_color,
            repair_frames=repair_frames,
        )
    else:
        dispatch_instructions = (
            f"Manually author a {grid} pixel-art sheet on solid {key_color} background "
            f"matching canonical '{canonical_rel}' (sha256={canonical_hash[:12]}), "
            f"then import via `character-pixel factory import-result --job-id {job_id} --image <path>`."
        )

    request_payload: dict[str, Any] = {
        "schema_version": JOB_SCHEMA_VERSION,
        "job_id": job_id,
        "mode": mode,
        "provider": provider_name,
        "character_id": character_id,
        "state": state_name,
        "grid": grid,
        "rows": rows,
        "cols": cols,
        "frames": frames,
        "fps": fps,
        "key_color": key_color,
        "input_path": canonical_rel,
        "input_sha256": canonical_hash,
        "canonical_rev": canonical_rev,
        "canonical_rev_hash": canonical_hash,
        "prompt_template_version": str(identity.get("prompt_template_version", "1.0.0")),
        "rendered_prompt": rendered_prompt,
        "attempt": attempt,
        "max_attempts": max_attempts,
        "status": "WAITING_FOR_AGENT",
        "output_target": output_target,
        "dispatch_instructions": dispatch_instructions,
    }
    if repair_frames:
        request_payload["repair_frames"] = sorted(int(i) for i in repair_frames)
    if entity_kind is not None:
        request_payload["entity_kind"] = str(entity_kind).strip().lower()
    if skill_id is not None:
        request_payload["skill_id"] = str(skill_id)
    if phase_id is not None:
        request_payload["phase_id"] = str(phase_id)
    if component_id is not None:
        request_payload["component_id"] = str(component_id)

    rev_dir = resolve_safe_path(pdir, f"raw/{state_name}/{resolved_rev}")
    rev_dir.mkdir(parents=True, exist_ok=True)
    req_rel = f"raw/{state_name}/{resolved_rev}/{job_id}.request.json"
    req_path = resolve_safe_path(pdir, req_rel)
    atomic_write_json(req_path, request_payload, sort_keys=True)

    # Atomic journal write BEFORE dispatch (crash-safe)
    journal_entry: dict[str, Any] = {
        "job_id": job_id,
        "mode": mode,
        "provider": provider_name,
        "character_id": character_id,
        "state": state_name,
        "raw_rev": resolved_rev,
        "grid": grid,
        "attempt": attempt,
        "max_attempts": max_attempts,
        "canonical_rev": canonical_rev,
        "canonical_rev_hash": canonical_hash,
        "request_path": req_rel,
        "receipt_path": None,
        "output_path": None,
        "output_sha256": None,
        "failure_kind": None,
        "last_error": None,
        "status": "DISPATCH_PENDING",
        "repair_frames": sorted(int(i) for i in repair_frames) if repair_frames else [],
        "dispatch_instructions": dispatch_instructions,
    }
    if entity_kind is not None:
        journal_entry["entity_kind"] = str(entity_kind).strip().lower()
    if skill_id is not None:
        journal_entry["skill_id"] = str(skill_id)
    if phase_id is not None:
        journal_entry["phase_id"] = str(phase_id)
    if component_id is not None:
        journal_entry["component_id"] = str(component_id)
    jobs_map[job_id] = journal_entry
    journal.setdefault("events", []).append(
        {"event": "DISPATCH_PENDING", "job_id": job_id, "attempt": attempt}
    )
    _save_job_journal(projects_root, character_id, state_name, resolved_rev, journal)

    # Optional test-only injected executor (never used automatically in standalone CLI)
    if provider_executor is not None:
        try:
            exec_res = provider_executor(dict(request_payload))
        except Exception as exc:
            # Ambiguous exception during dispatch -> UNKNOWN_PROVIDER_RESULT (no double dispatch!)
            journal_entry["status"] = "UNKNOWN_PROVIDER_RESULT"
            journal_entry["failure_kind"] = "unknown"
            journal_entry["last_error"] = str(exc)
            journal["events"].append(
                {"event": "UNKNOWN_PROVIDER_RESULT", "job_id": job_id, "reason": str(exc)}
            )
            _save_job_journal(projects_root, character_id, state_name, resolved_rev, journal)
            st_plan["status"] = "BLOCKED"
            save_animation_plan(projects_root, plan)
            return dict(journal_entry)

        if exec_res.get("ok") and exec_res.get("image_path"):
            return import_job_result(
                projects_root,
                character_id,
                job_id,
                Path(exec_res["image_path"]),
                expected_sha256=exec_res.get("sha256"),
                model=str(exec_res.get("model", "synthetic_fake_provider")),
                receipt_extra=exec_res.get("metadata"),
            )
        reason = str(exec_res.get("error") or exec_res.get("message") or "provider failure")
        return record_job_failure(
            projects_root,
            character_id,
            job_id,
            reason,
            failure_kind=exec_res.get("failure_kind"),
        )

    # Honest offline behavior: transition to WAITING_FOR_AGENT (never fake direct execution)
    journal_entry["status"] = "WAITING_FOR_AGENT"
    journal["events"].append({"event": "WAITING_FOR_AGENT", "job_id": job_id, "attempt": attempt})
    _save_job_journal(projects_root, character_id, state_name, resolved_rev, journal)

    st_plan["status"] = "WAITING_FOR_AGENT"
    st_plan["raw_rev"] = resolved_rev
    st_plan["attempts"] = attempt
    st_plan["canonical_rev"] = canonical_rev
    st_plan["canonical_hash"] = canonical_hash
    save_animation_plan(projects_root, plan)

    proj["status"] = "WAITING_FOR_AGENT"
    save_project(projects_root, proj)
    return dict(journal_entry)


def import_job_result(
    projects_root: Path,
    character_id: str,
    job_id: str,
    result_image: Path,
    *,
    receipt_path: Path | None = None,
    expected_sha256: str | None = None,
    model: str = "agent_image_generator",
    receipt_extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Import a generated or manually authored sprite sheet with SHA-256 & revision lock checks."""
    state_name, raw_rev, journal, entry = _find_job_record(projects_root, character_id, job_id)
    pdir = project_dir_for(projects_root, character_id)
    proj = load_project(projects_root, character_id)
    plan = load_animation_plan(projects_root, character_id)

    req_path = resolve_safe_path(pdir, entry["request_path"])
    request = json.loads(req_path.read_text(encoding="utf-8"))

    # Optional external receipt JSON verification (fail-closed: require job_id & sha256)
    ext_receipt: dict[str, Any] = {}
    if receipt_path is not None:
        rpath = Path(receipt_path)
        if not rpath.is_file():
            raise FactoryError("RECEIPT_NOT_FOUND", f"Receipt JSON not found: {rpath.name}")
        ext_receipt, dup_keys = parse_json_strict(rpath.read_text(encoding="utf-8"))
        if dup_keys:
            raise FactoryError("INVALID_RECEIPT_JSON", f"Duplicate keys in receipt: {', '.join(dup_keys)}")
        if not isinstance(ext_receipt, dict):
            raise FactoryError("INVALID_RECEIPT_JSON", "Receipt JSON root must be an object")
        rcpt_job_id = ext_receipt.get("job_id")
        if not isinstance(rcpt_job_id, str) or not rcpt_job_id.strip():
            raise FactoryError("INVALID_RECEIPT_JSON", "Receipt JSON missing required 'job_id' field")
        if rcpt_job_id != job_id:
            raise FactoryError(
                "RECEIPT_JOB_MISMATCH",
                f"Receipt job_id {rcpt_job_id!r} != expected {job_id!r}",
            )
        rcpt_sha = ext_receipt.get("output_sha256") or ext_receipt.get("sha256")
        if not isinstance(rcpt_sha, str) or not rcpt_sha.strip():
            raise FactoryError(
                "INVALID_RECEIPT_JSON",
                "Receipt JSON missing required 'output_sha256' (or 'sha256') field",
            )
        if (
            ext_receipt.get("canonical_rev_hash")
            and ext_receipt["canonical_rev_hash"] != request["canonical_rev_hash"]
        ):
            raise FactoryError(
                "STALE_CANONICAL_REVISION",
                "Receipt canonical_rev_hash does not match job request (refusing to mix revisions).",
            )
        if expected_sha256 is None:
            expected_sha256 = rcpt_sha

    # Validate actual image magic bytes & decode cleanly (preserves original format extension!)
    src = Path(result_image)
    img_info = validate_image_file(src)
    actual_sha = sha256_file(src)
    if expected_sha256 is not None and actual_sha.lower() != expected_sha256.strip().lower():
        raise FactoryError(
            "SHA256_MISMATCH",
            f"Image SHA-256 mismatch ({actual_sha[:12]} != {expected_sha256[:12]})",
        )

    rows, cols = int(request["rows"]), int(request["cols"])
    if img_info["width"] < cols * 8 or img_info["height"] < rows * 8:
        raise FactoryError(
            "INVALID_SHEET_DIMENSIONS",
            f"Sheet {img_info['width']}x{img_info['height']} too small for grid {rows}x{cols}",
        )

    # Preserve authentic original extension (e.g. .jpg stays .jpg, .png stays .png, .webp stays .webp)
    ext = img_info["format"].lower().replace("jpeg", "jpg")
    dest_rel = f"raw/{state_name}/{raw_rev}/{state_name}.{ext}"
    dest = resolve_safe_path(pdir, dest_rel)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if src.resolve() != dest.resolve():
        shutil.copy2(src, dest)
    dest_sha = sha256_file(dest)

    receipt_payload: dict[str, Any] = {
        "schema_version": JOB_SCHEMA_VERSION,
        "job_id": job_id,
        "mode": entry["mode"],
        "provider": entry["provider"],
        "model": ext_receipt.get("model", model),
        "character_id": character_id,
        "state": state_name,
        "raw_rev": raw_rev,
        "grid": request["grid"],
        "attempt": entry["attempt"],
        "canonical_rev": request["canonical_rev"],
        "canonical_rev_hash": request["canonical_rev_hash"],
        "input_sha256": request["input_sha256"],
        "output_path": dest_rel,
        "output_format": img_info["format"],
        "output_size": [img_info["width"], img_info["height"]],
        "output_sha256": dest_sha,
        "status": "GENERATED",
    }
    if receipt_extra:
        receipt_payload["metadata"] = dict(receipt_extra)

    rcpt_rel = f"raw/{state_name}/{raw_rev}/{job_id}.receipt.json"
    atomic_write_json(resolve_safe_path(pdir, rcpt_rel), receipt_payload, sort_keys=True)

    entry["status"] = "GENERATED"
    entry["receipt_path"] = rcpt_rel
    entry["output_path"] = dest_rel
    entry["output_sha256"] = dest_sha
    entry["output_format"] = img_info["format"]
    entry["last_error"] = None
    entry["failure_kind"] = None
    journal.setdefault("events", []).append(
        {"event": "GENERATED", "job_id": job_id, "output_sha256": dest_sha}
    )
    _save_job_journal(projects_root, character_id, state_name, raw_rev, journal)

    # Register revision in project.json & update animation_plan.json
    st_plan = plan["states"][state_name]
    raw_entry = {
        "revision": raw_rev,
        "path": dest_rel,
        "sha256": dest_sha,
        "format": img_info["format"],
        "size": [img_info["width"], img_info["height"]],
        "grid": request["grid"],
        "frames": int(request["frames"]),
        "fps": float(request["fps"]),
        "loop": bool(st_plan.get("loop", False)),
        "hold": bool(st_plan.get("hold", False)),
        "events": list(st_plan.get("events", [])),
        "canonical_rev": request["canonical_rev"],
        "canonical_hash": request["canonical_rev_hash"],
        "job_id": job_id,
        "receipt_path": rcpt_rel,
        "source_kind": entry["mode"],
    }
    proj.setdefault("revisions", {}).setdefault("raw", {}).setdefault(state_name, {})[raw_rev] = raw_entry
    save_project(projects_root, proj)

    st_plan["status"] = "GENERATED"
    st_plan["raw_rev"] = raw_rev
    st_plan["canonical_rev"] = request["canonical_rev"]
    st_plan["canonical_hash"] = request["canonical_rev_hash"]
    st_plan["stale_reason"] = None
    save_animation_plan(projects_root, plan)

    return dict(receipt_payload)


def record_job_failure(
    projects_root: Path,
    character_id: str,
    job_id: str,
    reason: str,
    *,
    failure_kind: str | None = None,
) -> dict[str, Any]:
    """Record a job failure with bounded retry classification (immediate BLOCKED on quota/auth/rights)."""
    state_name, raw_rev, journal, entry = _find_job_record(projects_root, character_id, job_id)
    kind = failure_kind or classify_failure_kind(reason)
    attempt = int(entry.get("attempt", 1))
    max_attempts = int(entry.get("max_attempts", DEFAULT_MAX_RETRIES + 1))

    if kind in NON_RETRYABLE_FAILURE_KINDS or attempt >= max_attempts:
        new_status = "BLOCKED"
    else:
        new_status = "FAILED"

    entry["status"] = new_status
    entry["failure_kind"] = kind
    entry["last_error"] = str(reason)
    journal.setdefault("events", []).append(
        {"event": new_status, "job_id": job_id, "failure_kind": kind, "reason": str(reason)}
    )
    _save_job_journal(projects_root, character_id, state_name, raw_rev, journal)

    plan = load_animation_plan(projects_root, character_id)
    if state_name in plan.get("states", {}):
        plan["states"][state_name]["status"] = "BLOCKED" if new_status == "BLOCKED" else "NEEDS_REPAIR"
        save_animation_plan(projects_root, plan)
    return dict(entry)


def mark_job_unknown_result(
    projects_root: Path,
    character_id: str,
    job_id: str,
    reason: str = "ambiguous crash during dispatch",
) -> dict[str, Any]:
    """Explicitly mark an in-flight job UNKNOWN_PROVIDER_RESULT to prevent double dispatch."""
    state_name, raw_rev, journal, entry = _find_job_record(projects_root, character_id, job_id)
    entry["status"] = "UNKNOWN_PROVIDER_RESULT"
    entry["failure_kind"] = "unknown"
    entry["last_error"] = str(reason)
    journal.setdefault("events", []).append(
        {"event": "UNKNOWN_PROVIDER_RESULT", "job_id": job_id, "reason": str(reason)}
    )
    _save_job_journal(projects_root, character_id, state_name, raw_rev, journal)
    return dict(entry)


def reconcile_unknown_job(
    projects_root: Path,
    character_id: str,
    job_id: str,
    *,
    resolution: str,
    notes: str = "",
) -> dict[str, Any]:
    """Resolve an UNKNOWN_PROVIDER_RESULT job after manual check ('failed' or 'cancelled')."""
    if resolution not in ("failed", "cancelled"):
        raise FactoryError("INVALID_RESOLUTION", "resolution must be 'failed' or 'cancelled'")
    state_name, raw_rev, journal, entry = _find_job_record(projects_root, character_id, job_id)
    if entry.get("status") not in ("UNKNOWN_PROVIDER_RESULT", "DISPATCH_PENDING"):
        raise FactoryError(
            "INVALID_JOB_STATE",
            f"Job '{job_id}' is in status {entry.get('status')!r}, not UNKNOWN_PROVIDER_RESULT",
        )
    new_status = "CANCELLED" if resolution == "cancelled" else "FAILED"
    entry["status"] = new_status
    entry["last_error"] = f"manually reconciled as {resolution}: {notes}".strip()
    journal.setdefault("events", []).append(
        {"event": "RECONCILED", "job_id": job_id, "resolution": resolution, "notes": notes}
    )
    _save_job_journal(projects_root, character_id, state_name, raw_rev, journal)
    return dict(entry)
