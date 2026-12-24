"""R1: Automated Agent Worker protocol, cross-OS atomic queue lock, leases, retries, and reconcile."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import time
from pathlib import Path
from typing import Any, Callable

from character_pixel.config import atomic_write_json, parse_json_strict, sha256_file
from character_pixel.factory.identity import load_identity
from character_pixel.factory.orchestrator import (
    DEFAULT_MAX_RETRIES,
    import_job_result,
    list_jobs,
    mark_job_unknown_result,
    reconcile_unknown_job,
    record_job_failure,
)
from character_pixel.factory.planner import load_animation_plan
from character_pixel.factory.project import list_projects, load_project, project_dir_for
from character_pixel.factory.qc_repair import run_project_qc
from character_pixel.factory.security import FactoryError, resolve_safe_path, validate_image_file
from character_pixel.providers import NON_RETRYABLE_FAILURE_KINDS, classify_failure_kind

WORKER_PROTOCOL_VERSION = "1.0.0"
WORKER_QUEUE_SCHEMA_VERSION = "1.0.0"

DEFAULT_LEASE_SECONDS = 300
DEFAULT_STALE_LOCK_SECONDS = 300.0
DEFAULT_BACKOFF_BASE_SECONDS = 2.0
DEFAULT_BACKOFF_MAX_SECONDS = 60.0

WORKER_STATES: tuple[str, ...] = (
    "pending",
    "waiting_for_worker",
    "claimed",
    "generating",
    "imported",
    "qc",
    "repair_needed",
    "review_ready",
    "failed",
    "blocked",
)

CP03_TO_WORKER_STATE: dict[str, str] = {
    "PENDING": "pending",
    "WAITING_FOR_AGENT": "waiting_for_worker",
    "DISPATCH_PENDING": "generating",
    "RUNNING": "generating",
    "GENERATED": "imported",
    "TECHNICAL_PASS": "review_ready",
    "REVIEW_PENDING": "review_ready",
    "APPROVED": "review_ready",
    "NEEDS_REPAIR": "repair_needed",
    "FAILED": "failed",
    "BLOCKED": "blocked",
    "UNKNOWN_PROVIDER_RESULT": "blocked",
    "CANCELLED": "blocked",
}

WORKER_TO_CP03_STATE: dict[str, str] = {
    "pending": "PENDING",
    "waiting_for_worker": "WAITING_FOR_AGENT",
    "claimed": "RUNNING",
    "generating": "RUNNING",
    "imported": "GENERATED",
    "qc": "RUNNING",
    "repair_needed": "NEEDS_REPAIR",
    "review_ready": "REVIEW_PENDING",
    "failed": "FAILED",
    "blocked": "BLOCKED",
}


def _queue_dir(projects_root: Path) -> Path:
    return Path(projects_root).resolve() / ".worker_queue"


def _queue_path(projects_root: Path) -> Path:
    return _queue_dir(projects_root) / "queue.json"


def _lock_path(projects_root: Path) -> Path:
    return _queue_dir(projects_root) / "queue.lock"


class _QueueLock:
    """Cross-OS atomic file lock using O_CREAT | O_EXCL with owner token verification."""

    def __init__(
        self,
        projects_root: Path,
        *,
        timeout_seconds: float = 5.0,
        stale_lock_seconds: float = DEFAULT_STALE_LOCK_SECONDS,
    ) -> None:
        self._qdir = _queue_dir(projects_root)
        self._lock = _lock_path(projects_root)
        self._timeout = float(timeout_seconds)
        self._stale = float(stale_lock_seconds)
        self._acquired = False
        self._token = f"{os.getpid()}:{time.time_ns()}"

    def __enter__(self) -> "_QueueLock":
        self._qdir.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self._timeout
        while True:
            try:
                fd = os.open(str(self._lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                try:
                    payload = json.dumps({"pid": os.getpid(), "ts": time.time(), "token": self._token}).encode("utf-8")
                    os.write(fd, payload)
                finally:
                    os.close(fd)
                self._acquired = True
                return self
            except FileExistsError:
                # Reap genuinely stale crashed lock files only if unchanged
                try:
                    st_before = self._lock.stat()
                    age = time.time() - st_before.st_mtime
                    if age > self._stale:
                        raw_before = self._lock.read_bytes()
                        st_check = self._lock.stat()
                        if st_check.st_mtime == st_before.st_mtime and self._lock.read_bytes() == raw_before:
                            self._lock.unlink(missing_ok=True)
                            continue
                except OSError:
                    pass
                if time.monotonic() >= deadline:
                    raise FactoryError(
                        "QUEUE_LOCK_TIMEOUT",
                        f"Could not acquire worker queue lock within {self._timeout:.1f}s",
                    )
                time.sleep(0.02)

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._acquired:
            try:
                if self._lock.is_file():
                    data = json.loads(self._lock.read_text(encoding="utf-8"))
                    if data.get("token") == self._token:
                        self._lock.unlink(missing_ok=True)
            except (OSError, ValueError, json.JSONDecodeError):
                pass
            self._acquired = False


def compute_retry_backoff(
    attempt: int,
    *,
    base_seconds: float = DEFAULT_BACKOFF_BASE_SECONDS,
    max_seconds: float = DEFAULT_BACKOFF_MAX_SECONDS,
    seed: str = "",
) -> float:
    """Deterministic exponential backoff + SHA-256 jitter for retry scheduling."""
    exp = float(base_seconds) * (2 ** max(0, int(attempt) - 1))
    capped = min(float(max_seconds), exp)
    digest = hashlib.sha256(f"{seed}:{attempt}".encode("utf-8")).digest()
    jitter_unit = digest[0] / 255.0
    jitter = jitter_unit * (0.25 * float(base_seconds))
    return round(min(float(max_seconds), capped + jitter), 3)


def _new_lease_token(job_id: str, worker_id: str, now_epoch: float) -> str:
    raw = f"{job_id}:{worker_id}:{int(now_epoch * 1000)}:{os.getpid()}"
    return f"lease_{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]}"


def _load_queue_unlocked(projects_root: Path) -> dict[str, Any]:
    qpath = _queue_path(projects_root)
    if not qpath.is_file():
        return {
            "schema_version": WORKER_QUEUE_SCHEMA_VERSION,
            "protocol_version": WORKER_PROTOCOL_VERSION,
            "jobs": {},
            "events": [],
        }
    try:
        data, dup_keys = parse_json_strict(qpath.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, ValueError) as exc:
        raise FactoryError("INVALID_QUEUE_JSON", f"Malformed worker queue.json: {exc}") from exc
    if dup_keys:
        raise FactoryError("INVALID_QUEUE_JSON", f"Duplicate keys in queue.json: {', '.join(dup_keys)}")
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), dict):
        raise FactoryError("INVALID_QUEUE_JSON", "Worker queue.json root must contain a 'jobs' object")
    return data


def _save_queue_unlocked(projects_root: Path, queue: dict[str, Any]) -> Path:
    qpath = _queue_path(projects_root)
    qpath.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(qpath, queue, sort_keys=True)
    return qpath


def _append_event(entry: dict[str, Any], event: str, now_epoch: float, worker_id: str | None = None, detail: str = "") -> None:
    hist = entry.setdefault("history", [])
    hist.append(
        {
            "event": event,
            "ts": round(float(now_epoch), 3),
            "worker_id": worker_id,
            "detail": detail,
        }
    )
    if len(hist) > 64:
        del hist[:-64]


def worker_doctor(
    projects_root: Path | None = None,
    *,
    executor_handler: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return honest worker protocol version & runtime capability handshake."""
    writable = True
    qdir_status = "untested"
    if projects_root is not None:
        qdir = _queue_dir(projects_root)
        try:
            qdir.mkdir(parents=True, exist_ok=True)
            probe = qdir / ".worker_doctor_probe"
            probe.write_bytes(b"ok")
            probe.unlink()
            qdir_status = "writable"
        except OSError:
            writable = False
            qdir_status = "read_only"

    ai_connected = executor_handler is not None
    return {
        "ok": writable,
        "protocol_version": WORKER_PROTOCOL_VERSION,
        "queue_schema_version": WORKER_QUEUE_SCHEMA_VERSION,
        "WORKER_PROTOCOL_VALIDATED": True,
        "AI_EXECUTOR_CONNECTED": ai_connected,
        "OFFLINE_BUILD_AVAILABLE": True,
        "AGENT_AUTOMATED_AVAILABLE": True,
        "DIRECT_AI_EXECUTION_AVAILABLE": False,
        "capabilities": {
            "worker_protocol_validated": True,
            "ai_executor_connected": ai_connected,
            "offline_build": True,
            "agent_automated_queue": True,
            "direct_ai_execution": False,
            "atomic_file_lock": True,
            "lease_expiration_reconcile": True,
            "dry_run": True,
            "max_transient_retries": DEFAULT_MAX_RETRIES,
        },
        "environment": {
            "platform": platform.system().lower(),
            "python": platform.python_version(),
            "queue_status": qdir_status,
        },
        "note": (
            "WORKER_PROTOCOL_VALIDATED=True and OFFLINE_BUILD_AVAILABLE=True. "
            "AI_EXECUTOR_CONNECTED is False unless a live executor handler is attached; "
            "DIRECT_AI_EXECUTION_AVAILABLE=False because standalone Python never fakes AI image generation."
        ),
    }


def _sync_unlocked(
    projects_root: Path,
    queue: dict[str, Any],
    *,
    character_id: str | None = None,
    now_epoch: float,
) -> list[str]:
    """Sync project journals into the worker queue without clobbering active leases."""
    added_or_updated: list[str] = []
    if character_id is not None:
        cids = [character_id]
    else:
        cids = [p["character_id"] for p in list_projects(projects_root)]

    jobs_map = queue.setdefault("jobs", {})
    for cid in sorted(cids):
        try:
            proj_jobs = list_jobs(projects_root, cid)
        except FactoryError:
            continue
        for j in proj_jobs:
            jid = str(j["job_id"])
            cp03_st = str(j.get("status", "PENDING"))
            mapped_ws = CP03_TO_WORKER_STATE.get(cp03_st, "pending")
            existing = jobs_map.get(jid)
            if existing is None:
                entry: dict[str, Any] = {
                    "job_id": jid,
                    "character_id": cid,
                    "state": j["state"],
                    "entity_kind": j.get("entity_kind"),
                    "skill_id": j.get("skill_id"),
                    "phase_id": j.get("phase_id"),
                    "component_id": j.get("component_id"),
                    "raw_rev": j.get("raw_rev"),
                    "canonical_rev": j.get("canonical_rev"),
                    "canonical_rev_hash": j.get("canonical_rev_hash"),
                    "request_path": j.get("request_path"),
                    "mode": j.get("mode", "agent_assisted"),
                    "provider": j.get("provider", "antigravity"),
                    "attempt": int(j.get("attempt", 1)),
                    "max_attempts": int(j.get("max_attempts", DEFAULT_MAX_RETRIES + 1)),
                    "worker_status": mapped_ws,
                    "cp03_status": cp03_st,
                    "failure_kind": j.get("failure_kind"),
                    "last_error": j.get("last_error"),
                    "next_retry_at_epoch": None,
                    "backoff_seconds": 0.0,
                    "worker_id": None,
                    "lease_token": None,
                    "claimed_at_epoch": None,
                    "lease_expires_at_epoch": None,
                    "dry_run": False,
                    "history": [],
                }
                _append_event(entry, "SYNCED", now_epoch, detail=f"cp03={cp03_st} -> {mapped_ws}")
                jobs_map[jid] = entry
                added_or_updated.append(jid)
            else:
                # Never overwrite active in-flight lease with stale journal view
                if existing.get("worker_status") in ("claimed", "generating", "qc") and cp03_st in (
                    "WAITING_FOR_AGENT",
                    "DISPATCH_PENDING",
                    "RUNNING",
                ):
                    continue
                if existing.get("cp03_status") != cp03_st:
                    existing["cp03_status"] = cp03_st
                    if cp03_st == "UNKNOWN_PROVIDER_RESULT":
                        existing["worker_status"] = "blocked"
                        existing["failure_kind"] = "unknown"
                    elif cp03_st in ("WAITING_FOR_AGENT", "FAILED") and existing.get("worker_status") not in (
                        "repair_needed",
                        "review_ready",
                    ):
                        existing["worker_status"] = mapped_ws
                    elif cp03_st in ("GENERATED", "BLOCKED", "CANCELLED"):
                        existing["worker_status"] = mapped_ws
                    existing["last_error"] = j.get("last_error")
                    existing["failure_kind"] = j.get("failure_kind")
                    _append_event(existing, "RESYNCED", now_epoch, detail=f"cp03={cp03_st}")
                    added_or_updated.append(jid)
    return added_or_updated


def worker_sync_queue(
    projects_root: Path,
    *,
    character_id: str | None = None,
    now_epoch: float | None = None,
) -> dict[str, Any]:
    """Thread/process-safe sync of CP-03 job journals into the automated worker queue."""
    ts = time.time() if now_epoch is None else float(now_epoch)
    with _QueueLock(projects_root):
        queue = _load_queue_unlocked(projects_root)
        changed = _sync_unlocked(projects_root, queue, character_id=character_id, now_epoch=ts)
        _save_queue_unlocked(projects_root, queue)
    return {"ok": True, "synced_count": len(changed), "job_ids": changed}


def worker_status(
    projects_root: Path,
    *,
    character_id: str | None = None,
    now_epoch: float | None = None,
) -> dict[str, Any]:
    """Sync and report worker queue status, lease counts, and expired leases."""
    ts = time.time() if now_epoch is None else float(now_epoch)
    with _QueueLock(projects_root):
        queue = _load_queue_unlocked(projects_root)
        _sync_unlocked(projects_root, queue, character_id=character_id, now_epoch=ts)
        _save_queue_unlocked(projects_root, queue)

    counts: dict[str, int] = {st: 0 for st in WORKER_STATES}
    expired: list[str] = []
    entries: list[dict[str, Any]] = []
    for jid in sorted(queue.get("jobs", {}).keys()):
        item = queue["jobs"][jid]
        if character_id is not None and item.get("character_id") != character_id:
            continue
        wst = str(item.get("worker_status", "pending"))
        counts[wst] = counts.get(wst, 0) + 1
        exp = item.get("lease_expires_at_epoch")
        is_expired = bool(wst in ("claimed", "generating") and exp is not None and float(exp) <= ts)
        if is_expired:
            expired.append(jid)
        entries.append({**item, "lease_expired": is_expired})

    return {
        "ok": True,
        "protocol_version": WORKER_PROTOCOL_VERSION,
        "WORKER_PROTOCOL_VALIDATED": True,
        "AI_EXECUTOR_CONNECTED": False,
        "DIRECT_AI_EXECUTION_AVAILABLE": False,
        "AGENT_AUTOMATED_AVAILABLE": True,
        "OFFLINE_BUILD_AVAILABLE": True,
        "total_jobs": len(entries),
        "status_counts": {k: v for k, v in counts.items() if v > 0},
        "expired_leases": expired,
        "jobs": entries,
    }


def worker_claim(
    projects_root: Path,
    *,
    worker_id: str,
    character_id: str | None = None,
    job_id: str | None = None,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    dry_run: bool = False,
    now_epoch: float | None = None,
) -> dict[str, Any]:
    """Atomically claim the next eligible job (or specified job_id) with a timed lease."""
    if not isinstance(worker_id, str) or not worker_id.strip():
        raise FactoryError("INVALID_WORKER_ID", "worker_id must be a non-empty string")
    if int(lease_seconds) < 1:
        raise FactoryError("INVALID_LEASE_SECONDS", "lease_seconds must be >= 1")
    ts = time.time() if now_epoch is None else float(now_epoch)

    with _QueueLock(projects_root):
        queue = _load_queue_unlocked(projects_root)
        _sync_unlocked(projects_root, queue, character_id=character_id, now_epoch=ts)
        jobs_map = queue.get("jobs", {})

        candidates: list[dict[str, Any]] = []
        for jid in sorted(jobs_map.keys()):
            item = jobs_map[jid]
            if job_id is not None and jid != job_id:
                continue
            if character_id is not None and item.get("character_id") != character_id:
                continue
            wst = str(item.get("worker_status", "pending"))
            if wst not in ("waiting_for_worker", "pending", "failed"):
                continue
            # Respect backoff window for transient retries
            retry_at = item.get("next_retry_at_epoch")
            if wst == "failed" and retry_at is not None and float(retry_at) > ts:
                continue
            candidates.append(item)

        if not candidates:
            if not dry_run:
                _save_queue_unlocked(projects_root, queue)
            return {
                "ok": True,
                "claimed": False,
                "dry_run": dry_run,
                "job": None,
                "reason": "no_eligible_jobs",
            }

        target = candidates[0]
        if dry_run:
            return {
                "ok": True,
                "claimed": False,
                "dry_run": True,
                "would_claim_job_id": target["job_id"],
                "job": dict(target),
            }

        token = _new_lease_token(target["job_id"], worker_id.strip(), ts)
        target["worker_status"] = "claimed"
        target["cp03_status"] = "RUNNING"
        target["worker_id"] = worker_id.strip()
        target["lease_token"] = token
        target["claimed_at_epoch"] = round(ts, 3)
        target["lease_expires_at_epoch"] = round(ts + int(lease_seconds), 3)
        _append_event(target, "CLAIMED", ts, worker_id=worker_id.strip(), detail=f"lease={lease_seconds}s")
        queue.setdefault("events", []).append(
            {"event": "CLAIMED", "job_id": target["job_id"], "worker_id": worker_id.strip(), "ts": round(ts, 3)}
        )
        _save_queue_unlocked(projects_root, queue)
        return {
            "ok": True,
            "claimed": True,
            "dry_run": False,
            "lease_token": token,
            "job": dict(target),
        }


def worker_mark_generating(
    projects_root: Path,
    job_id: str,
    *,
    worker_id: str,
    lease_token: str | None = None,
    now_epoch: float | None = None,
) -> dict[str, Any]:
    """Transition a claimed job to 'generating'."""
    ts = time.time() if now_epoch is None else float(now_epoch)
    with _QueueLock(projects_root):
        queue = _load_queue_unlocked(projects_root)
        entry = queue.get("jobs", {}).get(job_id)
        if entry is None:
            raise FactoryError("JOB_NOT_FOUND", f"Job '{job_id}' not found in worker queue")
        if entry.get("worker_status") not in ("claimed", "generating"):
            raise FactoryError(
                "INVALID_WORKER_STATE",
                f"Job '{job_id}' is '{entry.get('worker_status')}', expected 'claimed'",
            )
        if entry.get("worker_id") != worker_id.strip():
            raise FactoryError("LEASE_OWNER_MISMATCH", f"Job '{job_id}' is claimed by '{entry.get('worker_id')}'")
        if not lease_token:
            raise FactoryError("LEASE_TOKEN_REQUIRED", f"lease_token is required for job '{job_id}'")
        if entry.get("lease_token") != lease_token:
            raise FactoryError("LEASE_TOKEN_MISMATCH", f"Invalid lease_token for job '{job_id}'")
        entry["worker_status"] = "generating"
        _append_event(entry, "GENERATING", ts, worker_id=worker_id.strip())
        _save_queue_unlocked(projects_root, queue)
        return {"ok": True, "job": dict(entry)}


def _validate_external_input_path(path: Path) -> Path:
    """Reject symlinks and missing files on worker complete inputs."""
    p = Path(path)
    if p.is_symlink():
        raise FactoryError("SYMLINK_REJECTED", f"Symlink input rejected: {p.name}")
    # Also reject symlinked parent components
    for parent in p.parents:
        if parent.is_symlink():
            raise FactoryError("SYMLINK_REJECTED", f"Symlink parent segment rejected: {parent.name}")
    if not p.is_file():
        raise FactoryError("FILE_NOT_FOUND", f"Input file not found: {p.name}")
    return p


def worker_complete(
    projects_root: Path,
    job_id: str,
    image_path: Path,
    *,
    worker_id: str,
    lease_token: str | None = None,
    expected_sha256: str | None = None,
    receipt_path: Path | None = None,
    model: str = "agent_image_generator",
    run_qc: bool = True,
    dry_run: bool = False,
    now_epoch: float | None = None,
) -> dict[str, Any]:
    """Validate and complete a worker job: generating -> imported -> qc -> review_ready|repair_needed."""
    ts = time.time() if now_epoch is None else float(now_epoch)

    # Strict path/symlink/magic-byte validation before touching queue
    img = _validate_external_input_path(Path(image_path))
    img_info = validate_image_file(img)
    actual_sha = sha256_file(img)
    if expected_sha256 is not None and actual_sha.lower() != expected_sha256.strip().lower():
        raise FactoryError(
            "SHA256_MISMATCH",
            f"Image SHA-256 mismatch ({actual_sha[:12]} != {expected_sha256[:12]})",
        )
    if receipt_path is not None:
        _validate_external_input_path(Path(receipt_path))

    with _QueueLock(projects_root):
        queue = _load_queue_unlocked(projects_root)
        _sync_unlocked(projects_root, queue, now_epoch=ts)
        entry = queue.get("jobs", {}).get(job_id)
        if entry is None:
            raise FactoryError("JOB_NOT_FOUND", f"Job '{job_id}' not found in worker queue")

        cid = str(entry["character_id"])
        st_name = str(entry["state"])

        if entry.get("worker_status") not in ("claimed", "generating"):
            raise FactoryError(
                "JOB_NOT_CLAIMED" if entry.get("worker_status") in ("waiting_for_worker", "pending", "failed") else "INVALID_WORKER_STATE",
                f"Cannot complete job '{job_id}' in worker_status '{entry.get('worker_status')}' (must claim with lease first)",
            )
        if entry.get("worker_id") != worker_id.strip():
            raise FactoryError("LEASE_OWNER_MISMATCH", f"Job '{job_id}' owned by '{entry.get('worker_id')}'")
        if not lease_token:
            raise FactoryError("LEASE_TOKEN_REQUIRED", f"lease_token is required to complete job '{job_id}'")
        if entry.get("lease_token") != lease_token:
            raise FactoryError("LEASE_TOKEN_MISMATCH", f"Invalid lease_token for job '{job_id}'")
        exp = entry.get("lease_expires_at_epoch")
        if exp is not None and float(exp) <= ts:
            raise FactoryError("LEASE_EXPIRED", f"Lease for job '{job_id}' has expired; reconcile first.")

        # Strict stale-identity & canonical hash lock check
        proj = load_project(projects_root, cid)
        pdir = project_dir_for(projects_root, cid)
        identity = load_identity(projects_root, cid)
        active_canon_rev = proj.get("current_canonical_rev")
        if active_canon_rev and entry.get("canonical_rev") != active_canon_rev:
            raise FactoryError(
                "STALE_IDENTITY_LOCK",
                f"Job '{job_id}' targets canonical '{entry.get('canonical_rev')}', active is '{active_canon_rev}'.",
            )
        if entry.get("canonical_rev_hash") != identity.get("canonical_hash"):
            raise FactoryError(
                "STALE_IDENTITY_LOCK",
                f"Job '{job_id}' canonical_rev_hash does not match active identity.json.",
            )
        canon_file = resolve_safe_path(pdir, str(identity["canonical_path"]))
        if not canon_file.is_file() or sha256_file(canon_file) != identity["canonical_hash"]:
            raise FactoryError(
                "CANONICAL_HASH_MISMATCH",
                "Active canonical file is missing or drifted from identity.json hash.",
            )

        # Verify request_path stays contained
        if entry.get("request_path"):
            resolve_safe_path(pdir, str(entry["request_path"]))

        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "job_id": job_id,
                "character_id": cid,
                "state": st_name,
                "validated_sha256": actual_sha,
                "image_format": img_info["format"],
                "would_transition_to": "review_ready" if run_qc else "imported",
            }

        receipt = import_job_result(
            projects_root,
            cid,
            job_id,
            img,
            receipt_path=Path(receipt_path) if receipt_path else None,
            expected_sha256=expected_sha256,
            model=model,
        )

        entry["worker_status"] = "imported"
        entry["cp03_status"] = "GENERATED"
        entry["lease_token"] = None
        entry["lease_expires_at_epoch"] = None
        entry["last_error"] = None
        entry["failure_kind"] = None
        entry["output_path"] = receipt["output_path"]
        entry["output_sha256"] = receipt["output_sha256"]
        _append_event(entry, "IMPORTED", ts, worker_id=worker_id.strip(), detail=receipt["output_sha256"][:12])
        if run_qc:
            entry["worker_status"] = "qc"
            _append_event(entry, "QC_STARTED", ts, worker_id=worker_id.strip())
        _save_queue_unlocked(projects_root, queue)

    # W2: Run potentially slow QC OUTSIDE _QueueLock so active locks are never held/reaped during QC
    qc_summary: dict[str, Any] | None = None
    final_status = "imported"
    if run_qc:
        qc_report = run_project_qc(projects_root, cid, states=[st_name])
        st_qc = qc_report.get("states", {}).get(st_name, {})
        qc_status = str(st_qc.get("status", "WARN"))
        qc_summary = {
            "status": qc_status,
            "failure_classification": st_qc.get("failure_classification"),
            "issues_count": len(st_qc.get("issues", [])),
        }
        final_status = "repair_needed" if qc_status == "FAIL" else "review_ready"
        with _QueueLock(projects_root):
            queue = _load_queue_unlocked(projects_root)
            q_entry = queue.get("jobs", {}).get(job_id)
            if q_entry is not None:
                q_entry["worker_status"] = final_status
                _append_event(
                    q_entry,
                    final_status.upper(),
                    time.time() if now_epoch is None else float(now_epoch),
                    worker_id=worker_id.strip(),
                    detail=f"qc={qc_status}",
                )
                _save_queue_unlocked(projects_root, queue)

    return {
        "ok": True,
        "dry_run": False,
        "job_id": job_id,
        "character_id": cid,
        "state": st_name,
        "worker_status": final_status,
        "receipt": receipt,
        "qc": qc_summary,
    }


def worker_fail(
    projects_root: Path,
    job_id: str,
    reason: str,
    *,
    worker_id: str,
    failure_kind: str | None = None,
    lease_token: str | None = None,
    dry_run: bool = False,
    now_epoch: float | None = None,
) -> dict[str, Any]:
    """Fail a job with bounded transient retries (max 2) + backoff/jitter, or immediate BLOCKED."""
    ts = time.time() if now_epoch is None else float(now_epoch)
    kind = failure_kind or classify_failure_kind(reason)

    with _QueueLock(projects_root):
        queue = _load_queue_unlocked(projects_root)
        _sync_unlocked(projects_root, queue, now_epoch=ts)
        entry = queue.get("jobs", {}).get(job_id)
        if entry is None:
            raise FactoryError("JOB_NOT_FOUND", f"Job '{job_id}' not found in worker queue")
        if entry.get("worker_status") in ("claimed", "generating"):
            if entry.get("worker_id") != worker_id.strip():
                raise FactoryError("LEASE_OWNER_MISMATCH", f"Job '{job_id}' owned by '{entry.get('worker_id')}'")
            if not lease_token:
                raise FactoryError("LEASE_TOKEN_REQUIRED", f"lease_token is required to fail job '{job_id}'")
            if entry.get("lease_token") != lease_token:
                raise FactoryError("LEASE_TOKEN_MISMATCH", f"Invalid lease_token for job '{job_id}'")

        attempt = int(entry.get("attempt", 1))
        max_attempts = int(entry.get("max_attempts", DEFAULT_MAX_RETRIES + 1))
        immediate_block = kind in NON_RETRYABLE_FAILURE_KINDS or attempt >= max_attempts
        backoff = 0.0 if immediate_block else compute_retry_backoff(attempt, seed=job_id)

        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "job_id": job_id,
                "failure_kind": kind,
                "would_status": "blocked" if immediate_block else "failed",
                "backoff_seconds": backoff,
            }

        cp03_res = record_job_failure(
            projects_root,
            str(entry["character_id"]),
            job_id,
            reason,
            failure_kind=kind,
        )
        cp03_status = str(cp03_res.get("status", "FAILED"))
        new_ws = "blocked" if cp03_status == "BLOCKED" else "failed"
        entry["worker_status"] = new_ws
        entry["cp03_status"] = cp03_status
        entry["failure_kind"] = kind
        entry["last_error"] = str(reason)
        entry["lease_token"] = None
        entry["lease_expires_at_epoch"] = None
        entry["backoff_seconds"] = backoff
        entry["next_retry_at_epoch"] = None if new_ws == "blocked" else round(ts + backoff, 3)
        _append_event(
            entry,
            new_ws.upper(),
            ts,
            worker_id=worker_id.strip(),
            detail=f"kind={kind} backoff={backoff}s",
        )
        _save_queue_unlocked(projects_root, queue)
        return {
            "ok": True,
            "dry_run": False,
            "job_id": job_id,
            "worker_status": new_ws,
            "cp03_status": cp03_status,
            "failure_kind": kind,
            "backoff_seconds": backoff,
            "next_retry_at_epoch": entry["next_retry_at_epoch"],
        }


def worker_reconcile(
    projects_root: Path,
    *,
    job_id: str | None = None,
    resolution: str | None = None,
    notes: str = "",
    now_epoch: float | None = None,
) -> dict[str, Any]:
    """Expire crashed worker leases into UNKNOWN_PROVIDER_RESULT, or explicitly reconcile a job."""
    ts = time.time() if now_epoch is None else float(now_epoch)
    with _QueueLock(projects_root):
        queue = _load_queue_unlocked(projects_root)
        _sync_unlocked(projects_root, queue, now_epoch=ts)
        jobs_map = queue.get("jobs", {})

        if job_id is not None:
            entry = jobs_map.get(job_id)
            if entry is None:
                raise FactoryError("JOB_NOT_FOUND", f"Job '{job_id}' not found in worker queue")
            res = resolution or "failed"
            if res not in ("failed", "cancelled", "requeue"):
                raise FactoryError("INVALID_RESOLUTION", "resolution must be 'failed', 'cancelled', or 'requeue'")

            cid = str(entry["character_id"])
            if res == "requeue":
                if entry.get("cp03_status") == "UNKNOWN_PROVIDER_RESULT":
                    reconcile_unknown_job(projects_root, cid, job_id, resolution="failed", notes=notes or "requeued")
                entry["worker_status"] = "waiting_for_worker"
                entry["cp03_status"] = "WAITING_FOR_AGENT"
                entry["lease_token"] = None
                entry["lease_expires_at_epoch"] = None
                entry["worker_id"] = None
                entry["next_retry_at_epoch"] = None
                _append_event(entry, "REQUEUED", ts, detail=notes)
            else:
                if entry.get("cp03_status") in ("UNKNOWN_PROVIDER_RESULT", "DISPATCH_PENDING"):
                    reconcile_unknown_job(projects_root, cid, job_id, resolution=res, notes=notes)
                entry["worker_status"] = "blocked" if res == "cancelled" else "failed"
                entry["cp03_status"] = "CANCELLED" if res == "cancelled" else "FAILED"
                entry["lease_token"] = None
                entry["lease_expires_at_epoch"] = None
                entry["worker_id"] = None
                _append_event(entry, "RECONCILED", ts, detail=f"resolution={res} {notes}".strip())

            _save_queue_unlocked(projects_root, queue)
            return {"ok": True, "reconciled": [job_id], "job": dict(entry)}

        # Sweep all expired leases -> UNKNOWN_PROVIDER_RESULT (never auto re-dispatch!)
        expired_ids: list[str] = []
        for jid in sorted(jobs_map.keys()):
            entry = jobs_map[jid]
            wst = str(entry.get("worker_status", "pending"))
            exp = entry.get("lease_expires_at_epoch")
            if wst in ("claimed", "generating") and exp is not None and float(exp) <= ts:
                cid = str(entry["character_id"])
                reason = notes or f"lease expired for worker '{entry.get('worker_id')}'"
                mark_job_unknown_result(projects_root, cid, jid, reason=reason)
                entry["worker_status"] = "blocked"
                entry["cp03_status"] = "UNKNOWN_PROVIDER_RESULT"
                entry["failure_kind"] = "unknown"
                entry["last_error"] = reason
                entry["lease_token"] = None
                entry["lease_expires_at_epoch"] = None
                _append_event(entry, "LEASE_EXPIRED_UNKNOWN", ts, worker_id=entry.get("worker_id"), detail=reason)
                expired_ids.append(jid)

        _save_queue_unlocked(projects_root, queue)
        return {
            "ok": True,
            "expired_count": len(expired_ids),
            "reconciled": expired_ids,
        }


def worker_drain(
    projects_root: Path,
    *,
    worker_id: str = "drain_worker",
    max_jobs: int = 10,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    dry_run: bool = False,
    handler: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    now_epoch: float | None = None,
) -> dict[str, Any]:
    """Drain eligible jobs. Without a handler/agent bridge, reports honest pending queue without faking AI."""
    ts = time.time() if now_epoch is None else float(now_epoch)
    limit = max(1, int(max_jobs))

    if dry_run or handler is None:
        st = worker_status(projects_root, now_epoch=ts)
        eligible = [
            j
            for j in st["jobs"]
            if j["worker_status"] in ("waiting_for_worker", "pending", "failed")
            and (
                j["worker_status"] != "failed"
                or j.get("next_retry_at_epoch") is None
                or float(j["next_retry_at_epoch"]) <= ts
            )
        ]
        return {
            "ok": True,
            "status": "DRY_RUN" if dry_run else "WAITING_FOR_EXECUTOR",
            "dry_run": dry_run,
            "WORKER_PROTOCOL_VALIDATED": True,
            "AI_EXECUTOR_CONNECTED": False,
            "DIRECT_AI_EXECUTION_AVAILABLE": False,
            "AGENT_AUTOMATED_AVAILABLE": True,
            "OFFLINE_BUILD_AVAILABLE": True,
            "overall_generation_success": False,
            "generation_complete": False,
            "eligible_count": len(eligible),
            "would_process": [j["job_id"] for j in eligible[:limit]],
            "processed": 0,
            "note": (
                "Dry-run preview only."
                if dry_run
                else "WAITING_FOR_EXECUTOR: no live external AI executor attached; claim jobs individually via `factory worker claim`."
            ),
        }

    results: list[dict[str, Any]] = []
    for _ in range(limit):
        claim = worker_claim(
            projects_root,
            worker_id=worker_id,
            lease_seconds=lease_seconds,
            dry_run=False,
            now_epoch=ts,
        )
        if not claim.get("claimed"):
            break
        job = claim["job"]
        jid = job["job_id"]
        token = claim["lease_token"]
        worker_mark_generating(projects_root, jid, worker_id=worker_id, lease_token=token, now_epoch=ts)
        try:
            out = handler(dict(job))
        except Exception as exc:
            fail_res = worker_fail(
                projects_root,
                jid,
                str(exc),
                worker_id=worker_id,
                lease_token=token,
                now_epoch=ts,
            )
            results.append(fail_res)
            continue
        if out.get("ok") and out.get("image_path"):
            comp = worker_complete(
                projects_root,
                jid,
                Path(out["image_path"]),
                worker_id=worker_id,
                lease_token=token,
                expected_sha256=out.get("sha256"),
                receipt_path=Path(out["receipt_path"]) if out.get("receipt_path") else None,
                model=str(out.get("model", "agent_worker")),
                now_epoch=ts,
            )
            results.append(comp)
        else:
            fail_res = worker_fail(
                projects_root,
                jid,
                str(out.get("error") or "worker handler failed"),
                worker_id=worker_id,
                failure_kind=out.get("failure_kind"),
                lease_token=token,
                now_epoch=ts,
            )
            results.append(fail_res)

    any_failed = any(
        r.get("worker_status") in ("failed", "blocked") for r in results if isinstance(r, dict)
    )
    return {
        "ok": not any_failed,
        "status": "PARTIAL" if any_failed else "EXECUTED",
        "dry_run": False,
        "WORKER_PROTOCOL_VALIDATED": True,
        "AI_EXECUTOR_CONNECTED": True,
        "DIRECT_AI_EXECUTION_AVAILABLE": False,
        "overall_generation_success": (not any_failed) and len(results) > 0,
        "processed": len(results),
        "results": results,
    }
