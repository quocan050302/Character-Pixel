"""R9: Multi-character batch scheduler, atomic checkpointing, pause/cancel/resume, and rollback."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from character_pixel.config import atomic_write_json, is_valid_snake_case, parse_json_strict
from character_pixel.factory.orchestrator import dispatch_state_job
from character_pixel.factory.planner import load_animation_plan, refresh_stale_plan_from_raw
from character_pixel.factory.project import load_project, project_dir_for, save_project
from character_pixel.factory.security import FactoryError, validate_revision_id

BATCH_SCHEMA_VERSION = "1.0.0"

BATCH_STATES: tuple[str, ...] = (
    "PENDING",
    "WAITING_FOR_AGENT",
    "RUNNING",
    "GENERATED",
    "TECHNICAL_PASS",
    "REVIEW_PENDING",
    "NEEDS_REPAIR",
    "BLOCKED",
    "CANCELLED",
    "APPROVED",
)

ACCEPTED_SKIP_STATES: frozenset[str] = frozenset(
    {"GENERATED", "TECHNICAL_PASS", "REVIEW_PENDING", "APPROVED"}
)


def _batch_file(batch_dir: Path) -> Path:
    return Path(batch_dir).resolve() / "batch_state.json"


def _summarize_batch(batch: dict[str, Any]) -> dict[str, Any]:
    counts: dict[str, int] = {st: 0 for st in BATCH_STATES}
    state_counts: dict[str, int] = {}
    for cdata in batch.get("characters", {}).values():
        cst = str(cdata.get("status", "PENDING"))
        counts[cst] = counts.get(cst, 0) + 1
        for sst in cdata.get("states", {}).values():
            st_val = str(sst.get("status", "PENDING"))
            state_counts[st_val] = state_counts.get(st_val, 0) + 1
    total_chars = len(batch.get("characters", {}))
    return {
        "total_characters": total_chars,
        "character_status_counts": {k: v for k, v in counts.items() if v > 0},
        "state_status_counts": state_counts,
        "completed_characters": counts.get("APPROVED", 0) + counts.get("TECHNICAL_PASS", 0),
        "waiting_characters": counts.get("WAITING_FOR_AGENT", 0),
        "blocked_characters": counts.get("BLOCKED", 0),
    }


def _derive_character_status(char_entry: dict[str, Any]) -> str:
    st_statuses = [str(s.get("status", "PENDING")) for s in char_entry.get("states", {}).values()]
    if not st_statuses:
        return "PENDING"
    if all(s == "APPROVED" for s in st_statuses):
        return "APPROVED"
    if any(s == "CANCELLED" for s in st_statuses):
        return "CANCELLED"
    if any(s == "BLOCKED" for s in st_statuses):
        return "BLOCKED"
    if any(s == "NEEDS_REPAIR" for s in st_statuses):
        return "NEEDS_REPAIR"
    if any(s == "RUNNING" for s in st_statuses):
        return "RUNNING"
    if any(s == "WAITING_FOR_AGENT" for s in st_statuses):
        return "WAITING_FOR_AGENT"
    if all(s in ("TECHNICAL_PASS", "APPROVED") for s in st_statuses):
        return "TECHNICAL_PASS"
    if any(s == "REVIEW_PENDING" for s in st_statuses):
        return "REVIEW_PENDING"
    if all(s in ACCEPTED_SKIP_STATES for s in st_statuses):
        return "GENERATED"
    return "PENDING"


def _derive_batch_status(batch: dict[str, Any]) -> str:
    if batch.get("cancelled"):
        return "CANCELLED"
    c_statuses = [str(c.get("status", "PENDING")) for c in batch.get("characters", {}).values()]
    if not c_statuses:
        return "PENDING"
    if all(s == "APPROVED" for s in c_statuses):
        return "APPROVED"
    if any(s == "RUNNING" for s in c_statuses):
        return "RUNNING"
    if any(s == "BLOCKED" for s in c_statuses):
        return "BLOCKED"
    if any(s == "NEEDS_REPAIR" for s in c_statuses):
        return "NEEDS_REPAIR"
    if any(s == "WAITING_FOR_AGENT" for s in c_statuses):
        return "WAITING_FOR_AGENT"
    if all(s in ("TECHNICAL_PASS", "APPROVED") for s in c_statuses):
        return "TECHNICAL_PASS"
    if any(s == "REVIEW_PENDING" for s in c_statuses):
        return "REVIEW_PENDING"
    if all(s in ACCEPTED_SKIP_STATES for s in c_statuses):
        return "GENERATED"
    return "PENDING"


def save_batch(batch_dir: Path, batch: dict[str, Any]) -> Path:
    """Atomically persist batch_state.json checkpoint."""
    bdir = Path(batch_dir).resolve()
    bdir.mkdir(parents=True, exist_ok=True)
    batch["summary"] = _summarize_batch(batch)
    target = _batch_file(bdir)
    atomic_write_json(target, batch, sort_keys=True)
    return target


def load_batch(batch_dir: Path) -> dict[str, Any]:
    target = _batch_file(batch_dir)
    if not target.is_file():
        raise FactoryError("BATCH_NOT_FOUND", f"batch_state.json not found in {Path(batch_dir).name}")
    try:
        data, dup_keys = parse_json_strict(target.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, ValueError) as exc:
        raise FactoryError("INVALID_BATCH_JSON", f"Malformed batch_state.json: {exc}") from exc
    if dup_keys:
        raise FactoryError("INVALID_BATCH_JSON", f"Duplicate keys in batch_state.json: {', '.join(dup_keys)}")
    return data


def create_batch(
    projects_root: Path,
    batch_dir: Path,
    character_ids: list[str],
    *,
    batch_id: str = "batch_default",
    mode: str = "agent_assisted",
) -> dict[str, Any]:
    """Initialize a multi-character batch checkpoint from project animation plans."""
    if not is_valid_snake_case(batch_id):
        raise FactoryError("INVALID_BATCH_ID", f"batch_id must be ASCII snake_case: {batch_id!r}")
    if not character_ids:
        raise FactoryError("EMPTY_BATCH", "character_ids cannot be empty")
    if mode not in ("agent_assisted", "offline_manual"):
        raise FactoryError("INVALID_MODE", f"Unsupported batch mode: {mode!r}")

    characters: dict[str, dict[str, Any]] = {}
    healed_events: list[dict[str, Any]] = []
    for cid in character_ids:
        proj = load_project(projects_root, cid)
        heal_res = refresh_stale_plan_from_raw(projects_root, cid)
        plan = heal_res["plan"]
        if heal_res["healed_states"]:
            healed_events.append(
                {"event": "PLAN_SELF_HEALED", "character_id": cid, "states": heal_res["healed_states"]}
            )
        st_map: dict[str, dict[str, Any]] = {}
        state_order = list(plan.get("state_order", sorted(plan.get("states", {}).keys())))
        for st_name in state_order:
            st_entry = plan["states"][st_name]
            raw_st = str(st_entry.get("status", "PENDING"))
            if raw_st == "STALE":
                norm_st = "NEEDS_REPAIR"
                last_err: str | None = st_entry.get("stale_reason") or "stale canonical revision"
            else:
                norm_st = raw_st if raw_st in BATCH_STATES else "PENDING"
                last_err = None
            st_map[st_name] = {
                "status": norm_st,
                "job_id": None,
                "attempt": int(st_entry.get("attempts", 0)),
                "last_error": last_err,
            }
        c_entry: dict[str, Any] = {
            "character_id": cid,
            "profile": proj["profile"],
            "canonical_rev": proj.get("current_canonical_rev"),
            "status": "PENDING",
            "last_error": None,
            "state_order": state_order,
            "states": st_map,
        }
        c_entry["status"] = _derive_character_status(c_entry)
        characters[cid] = c_entry

    batch: dict[str, Any] = {
        "schema_version": BATCH_SCHEMA_VERSION,
        "batch_id": batch_id,
        "mode": mode,
        "status": "PENDING",
        "paused": False,
        "cancelled": False,
        "characters": characters,
        "summary": {},
        "events": [{"event": "CREATED", "batch_id": batch_id}, *healed_events],
    }
    batch["status"] = _derive_batch_status(batch)
    save_batch(batch_dir, batch)
    return batch


def run_batch(
    projects_root: Path,
    batch_dir: Path,
    *,
    force_states: bool = False,
    max_retries: int = 2,
    stop_after_jobs: int | None = None,
    provider_executor: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute pending/repairable states in a batch, checkpointing atomically after every step.

    Never re-runs accepted states (GENERATED, TECHNICAL_PASS, REVIEW_PENDING, APPROVED)
    unless ``force_states=True``.
    """
    batch = load_batch(batch_dir)
    if batch.get("cancelled"):
        batch["status"] = "CANCELLED"
        save_batch(batch_dir, batch)
        return batch
    if batch.get("paused"):
        batch.setdefault("events", []).append({"event": "SKIPPED_PAUSED"})
        save_batch(batch_dir, batch)
        return batch

    batch["status"] = "RUNNING"
    save_batch(batch_dir, batch)

    dispatched_count = 0
    stop = False

    for cid in sorted(batch["characters"].keys()):
        if stop:
            break
        c_entry = batch["characters"][cid]
        # Reload latest state from disk to honor external cancel/pause between characters
        disk_batch = load_batch(batch_dir)
        if disk_batch.get("cancelled"):
            batch["cancelled"] = True
            batch["status"] = "CANCELLED"
            save_batch(batch_dir, batch)
            return batch
        if disk_batch.get("paused"):
            batch["paused"] = True
            batch["status"] = _derive_batch_status(batch)
            save_batch(batch_dir, batch)
            return batch

        # CP-04 P2 self-heal: re-sync stale migrated plans against verified raw sheets
        try:
            heal_res = refresh_stale_plan_from_raw(projects_root, cid)
            healed_plan = heal_res["plan"]
            if heal_res["healed_states"]:
                batch.setdefault("events", []).append(
                    {"event": "PLAN_SELF_HEALED", "character_id": cid, "states": heal_res["healed_states"]}
                )
            for st_name, st_rec in c_entry.get("states", {}).items():
                p_st = healed_plan.get("states", {}).get(st_name)
                if not p_st:
                    continue
                disk_st = str(p_st.get("status", "PENDING"))
                if disk_st == "STALE":
                    st_rec["status"] = "NEEDS_REPAIR"
                    st_rec["last_error"] = p_st.get("stale_reason") or "stale canonical revision"
                elif st_name in heal_res["healed_states"] and not force_states:
                    st_rec["status"] = "GENERATED"
                    st_rec["last_error"] = None
            c_entry["status"] = _derive_character_status(c_entry)
        except FactoryError:
            pass

        ordered_state_names = [
            s for s in c_entry.get("state_order", []) if s in c_entry["states"]
        ]
        for s in sorted(c_entry["states"].keys()):
            if s not in ordered_state_names:
                ordered_state_names.append(s)

        for st_name in ordered_state_names:
            st_rec = c_entry["states"][st_name]
            if stop_after_jobs is not None and dispatched_count >= stop_after_jobs:
                stop = True
                break
            curr_status = str(st_rec.get("status", "PENDING"))
            if not force_states and curr_status in ACCEPTED_SKIP_STATES:
                continue
            if not force_states and curr_status == "WAITING_FOR_AGENT":
                continue

            st_rec["status"] = "RUNNING"
            c_entry["status"] = _derive_character_status(c_entry)
            save_batch(batch_dir, batch)

            try:
                job_res = dispatch_state_job(
                    projects_root,
                    cid,
                    st_name,
                    mode=batch["mode"],
                    max_retries=max_retries,
                    provider_executor=provider_executor,
                )
                j_status = str(job_res.get("status", "WAITING_FOR_AGENT"))
                mapped = j_status if j_status in BATCH_STATES else "BLOCKED"
                st_rec["status"] = mapped
                st_rec["job_id"] = job_res.get("job_id")
                st_rec["attempt"] = int(job_res.get("attempt", st_rec.get("attempt", 0)))
                st_rec["last_error"] = job_res.get("last_error")
                batch.setdefault("events", []).append(
                    {"event": "JOB_STEP", "character_id": cid, "state": st_name, "status": mapped}
                )
            except FactoryError as exc:
                st_rec["status"] = "BLOCKED"
                st_rec["last_error"] = exc.message
                c_entry["last_error"] = exc.message
                batch.setdefault("events", []).append(
                    {"event": "JOB_ERROR", "character_id": cid, "state": st_name, "code": exc.code}
                )

            c_entry["status"] = _derive_character_status(c_entry)
            save_batch(batch_dir, batch)
            dispatched_count += 1

    batch["status"] = _derive_batch_status(batch)
    save_batch(batch_dir, batch)
    return batch


def pause_batch(batch_dir: Path, *, reason: str = "paused by user") -> dict[str, Any]:
    batch = load_batch(batch_dir)
    batch["paused"] = True
    batch.setdefault("events", []).append({"event": "PAUSED", "reason": reason})
    save_batch(batch_dir, batch)
    return batch


def cancel_batch(batch_dir: Path, *, reason: str = "cancelled by user") -> dict[str, Any]:
    batch = load_batch(batch_dir)
    batch["cancelled"] = True
    batch["paused"] = False
    for c_entry in batch.get("characters", {}).values():
        for st_rec in c_entry.get("states", {}).values():
            if st_rec.get("status") not in ACCEPTED_SKIP_STATES:
                st_rec["status"] = "CANCELLED"
        c_entry["status"] = _derive_character_status(c_entry)
    batch["status"] = "CANCELLED"
    batch.setdefault("events", []).append({"event": "CANCELLED", "reason": reason})
    save_batch(batch_dir, batch)
    return batch


def resume_batch(
    projects_root: Path,
    batch_dir: Path,
    *,
    max_retries: int = 2,
    provider_executor: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Resume a paused batch cleanly, syncing state statuses from disk without re-running accepted states."""
    batch = load_batch(batch_dir)
    if batch.get("cancelled"):
        raise FactoryError("BATCH_CANCELLED", "Cannot resume a CANCELLED batch; create a new batch.")
    batch["paused"] = False

    # Re-sync each state status from the project's animation_plan.json so completed agent imports are recognized
    for cid, c_entry in batch.get("characters", {}).items():
        try:
            heal_res = refresh_stale_plan_from_raw(projects_root, cid)
            plan = heal_res["plan"]
            if heal_res["healed_states"]:
                batch.setdefault("events", []).append(
                    {"event": "PLAN_SELF_HEALED", "character_id": cid, "states": heal_res["healed_states"]}
                )
        except FactoryError:
            try:
                plan = load_animation_plan(projects_root, cid)
            except FactoryError:
                continue
        for st_name, st_rec in c_entry.get("states", {}).items():
            p_st = plan.get("states", {}).get(st_name)
            if p_st:
                disk_st = str(p_st.get("status", "PENDING"))
                if disk_st == "STALE":
                    st_rec["status"] = "NEEDS_REPAIR"
                    st_rec["last_error"] = p_st.get("stale_reason") or "stale canonical revision"
                elif disk_st in ACCEPTED_SKIP_STATES:
                    st_rec["status"] = disk_st
        c_entry["status"] = _derive_character_status(c_entry)

    batch.setdefault("events", []).append({"event": "RESUMED"})
    save_batch(batch_dir, batch)
    return run_batch(
        projects_root,
        batch_dir,
        force_states=False,
        max_retries=max_retries,
        provider_executor=provider_executor,
    )


def rollback_project_release(
    projects_root: Path,
    character_id: str,
    target_build_rev: str,
    *,
    reason: str = "rollback to prior release",
) -> dict[str, Any]:
    """Roll back project's current_build_rev pointer to a prior recorded release version."""
    rev = validate_revision_id(target_build_rev)
    proj = load_project(projects_root, character_id)
    builds = proj.get("revisions", {}).get("builds", {})
    if rev not in builds:
        raise FactoryError("BUILD_REV_NOT_FOUND", f"Build revision '{rev}' not found for '{character_id}'")

    pdir = project_dir_for(projects_root, character_id)
    build_manifest = pdir / "builds" / rev / "manifest.json"
    if not build_manifest.is_file():
        raise FactoryError("BUILD_MANIFEST_MISSING", f"Build manifest missing for '{rev}'")

    prev_rev = proj.get("current_build_rev")
    proj["current_build_rev"] = rev
    proj.setdefault("releases", []).append(
        {
            "action": "rollback",
            "from_rev": prev_rev,
            "to_rev": rev,
            "reason": reason,
        }
    )
    save_project(projects_root, proj)
    return {
        "ok": True,
        "character_id": character_id,
        "from_rev": prev_rev,
        "current_build_rev": rev,
        "reason": reason,
    }
