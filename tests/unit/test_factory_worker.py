"""Unit tests for CP-04 R1: Automated agent worker protocol, leases, retries, and reconcile."""

from __future__ import annotations

import os
import time
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from character_pixel.config import sha256_file
from character_pixel.factory import (
    FactoryError,
    WORKER_STATES,
    build_identity_lock,
    compute_retry_backoff,
    create_animation_plan,
    dispatch_state_job,
    init_project,
    register_canonical_candidate,
    worker_claim,
    worker_complete,
    worker_doctor,
    worker_drain,
    worker_fail,
    worker_mark_generating,
    worker_reconcile,
    worker_status,
)
from character_pixel.factory.worker import _QueueLock


def _make_sheet(path: Path, rows: int = 2, cols: int = 3, cell: int = 48, shift: int = 1) -> Path:
    img = Image.new("RGB", (cols * cell, rows * cell), (0, 255, 0))
    arr = np.array(img, dtype=np.uint8)
    for r in range(rows):
        for c in range(cols):
            idx = r * cols + c
            dx = (idx * shift) % 5
            x0, y0 = c * cell + 8 + dx, r * cell + 8
            x1, y1 = c * cell + cell - 10 + dx, r * cell + cell - 4
            arr[y0:y1, x0:x1] = (70 + idx * 14, 110 + (idx * 9) % 100, 210)
    Image.fromarray(arr, mode="RGB").save(path, format="PNG")
    return path


def _setup_project_with_job(tmp_path: Path, cid: str = "worker_hero", states: list[str] | None = None) -> tuple[Path, dict]:
    root = tmp_path / "projects"
    st_list = states or ["idle"]
    init_project(root, cid, cell=(64, 64), pivot=(32, 60), state_selection=st_list)
    can = _make_sheet(tmp_path / f"{cid}_can.png", rows=1, cols=1, cell=64)
    register_canonical_candidate(root, cid, can)
    build_identity_lock(root, cid)
    create_animation_plan(root, cid)
    job = dispatch_state_job(root, cid, st_list[0], mode="agent_assisted")
    return root, job


def test_worker_doctor_honest_capabilities(tmp_path: Path) -> None:
    doc = worker_doctor(tmp_path / "projects")
    assert doc["ok"] is True
    assert doc["protocol_version"] == "1.0.0"
    assert doc["OFFLINE_BUILD_AVAILABLE"] is True
    assert doc["AGENT_AUTOMATED_AVAILABLE"] is True
    assert doc["DIRECT_AI_EXECUTION_AVAILABLE"] is False
    assert doc["environment"]["queue_status"] == "writable"


def test_queue_lock_reaps_stale_lock(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    lock_file = root / ".worker_queue" / "queue.lock"
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    lock_file.write_text('{"pid":99999,"token":"stale"}', encoding="utf-8")
    old = time.time() - 120.0
    os.utime(lock_file, (old, old))
    with _QueueLock(root, timeout_seconds=1.0, stale_lock_seconds=10.0):
        assert lock_file.is_file()
    assert not lock_file.exists()


def test_worker_full_lifecycle_claim_generate_complete_qc(tmp_path: Path) -> None:
    root, job = _setup_project_with_job(tmp_path)
    sheet = _make_sheet(tmp_path / "idle.png", rows=2, cols=3, cell=48)
    sheet_sha = sha256_file(sheet)

    st0 = worker_status(root)
    assert st0["total_jobs"] == 1
    assert st0["status_counts"]["waiting_for_worker"] == 1

    # Dry-run claim does not mutate state
    dry_claim = worker_claim(root, worker_id="w1", dry_run=True)
    assert dry_claim["claimed"] is False
    assert dry_claim["would_claim_job_id"] == job["job_id"]

    # Unclaimed complete MUST fail closed with JOB_NOT_CLAIMED
    with pytest.raises(FactoryError) as e_unclm:
        worker_complete(root, job["job_id"], sheet, worker_id="w1", now_epoch=1000.0)
    assert e_unclm.value.code == "JOB_NOT_CLAIMED"

    # Real claim
    claim = worker_claim(root, worker_id="w1", lease_seconds=60, now_epoch=1000.0)
    assert claim["claimed"] is True
    token = claim["lease_token"]
    assert claim["job"]["worker_status"] == "claimed"

    # Second worker cannot claim active lease
    claim2 = worker_claim(root, worker_id="w2", now_epoch=1005.0)
    assert claim2["claimed"] is False

    # Missing lease_token MUST fail closed on mark_generating, fail, and complete
    with pytest.raises(FactoryError) as e_req_gen:
        worker_mark_generating(root, job["job_id"], worker_id="w1", lease_token=None, now_epoch=1006.0)
    assert e_req_gen.value.code == "LEASE_TOKEN_REQUIRED"

    gen = worker_mark_generating(root, job["job_id"], worker_id="w1", lease_token=token, now_epoch=1006.0)
    assert gen["job"]["worker_status"] == "generating"

    with pytest.raises(FactoryError) as e_req_fail:
        worker_fail(root, job["job_id"], "503", worker_id="w1", lease_token=None, now_epoch=1008.0)
    assert e_req_fail.value.code == "LEASE_TOKEN_REQUIRED"

    with pytest.raises(FactoryError) as e_req_cmp:
        worker_complete(root, job["job_id"], sheet, worker_id="w1", lease_token=None, now_epoch=1010.0)
    assert e_req_cmp.value.code == "LEASE_TOKEN_REQUIRED"

    # Wrong worker/token rejected
    with pytest.raises(FactoryError) as e_own:
        worker_complete(root, job["job_id"], sheet, worker_id="w2", lease_token=token, now_epoch=1010.0)
    assert e_own.value.code == "LEASE_OWNER_MISMATCH"
    with pytest.raises(FactoryError) as e_tok:
        worker_complete(root, job["job_id"], sheet, worker_id="w1", lease_token="bad_token", now_epoch=1010.0)
    assert e_tok.value.code == "LEASE_TOKEN_MISMATCH"
    with pytest.raises(FactoryError) as e_sha:
        worker_complete(root, job["job_id"], sheet, worker_id="w1", lease_token=token, expected_sha256="0" * 64, now_epoch=1010.0)
    assert e_sha.value.code == "SHA256_MISMATCH"

    # Dry-run complete validates without importing
    dry_comp = worker_complete(
        root, job["job_id"], sheet, worker_id="w1", lease_token=token, expected_sha256=sheet_sha, dry_run=True, now_epoch=1010.0
    )
    assert dry_comp["dry_run"] is True
    assert dry_comp["validated_sha256"] == sheet_sha

    # Real complete -> imported -> qc -> review_ready
    comp = worker_complete(
        root, job["job_id"], sheet, worker_id="w1", lease_token=token, expected_sha256=sheet_sha, run_qc=True, now_epoch=1010.0
    )
    assert comp["worker_status"] in ("review_ready", "repair_needed")
    assert comp["worker_status"] in WORKER_STATES
    assert comp["receipt"]["output_sha256"] == sheet_sha


def test_worker_complete_rejects_stale_identity_and_symlink(tmp_path: Path) -> None:
    root, job = _setup_project_with_job(tmp_path, cid="stale_worker")
    sheet = _make_sheet(tmp_path / "idle.png", rows=2, cols=3, cell=48)
    claim = worker_claim(root, worker_id="w1", job_id=job["job_id"])
    token = claim["lease_token"]

    # Register canonical rev_002 -> job targeting rev_001 must fail closed!
    can2 = _make_sheet(tmp_path / "can2.png", rows=1, cols=1, cell=64, shift=3)
    register_canonical_candidate(root, "stale_worker", can2)
    with pytest.raises(FactoryError) as exc_stale:
        worker_complete(root, job["job_id"], sheet, worker_id="w1", lease_token=token)
    assert exc_stale.value.code == "STALE_IDENTITY_LOCK"

    # Symlink rejection (when OS permits symlink creation)
    link = tmp_path / "sheet_link.png"
    try:
        os.symlink(sheet, link)
    except OSError:
        pytest.skip("OS does not permit creating symlinks without elevated privilege")
    with pytest.raises(FactoryError) as exc_sym:
        worker_complete(root, job["job_id"], link, worker_id="w1", lease_token=token)
    assert exc_sym.value.code == "SYMLINK_REJECTED"


def test_worker_lease_expiration_reconcile_and_retry_policy(tmp_path: Path) -> None:
    root, job1 = _setup_project_with_job(tmp_path, cid="lease_hero", states=["idle", "hit"])

    claim = worker_claim(root, worker_id="w_crash", job_id=job1["job_id"], lease_seconds=30, now_epoch=2000.0)
    assert claim["claimed"] is True

    # Before expiration: no expired leases
    assert worker_status(root, now_epoch=2010.0)["expired_leases"] == []
    # After expiration: expired lease swept to UNKNOWN_PROVIDER_RESULT
    assert worker_status(root, now_epoch=2050.0)["expired_leases"] == [job1["job_id"]]
    rec = worker_reconcile(root, now_epoch=2050.0)
    assert rec["expired_count"] == 1
    assert rec["reconciled"] == [job1["job_id"]]

    st_after = worker_status(root, now_epoch=2050.0)
    entry = next(j for j in st_after["jobs"] if j["job_id"] == job1["job_id"])
    assert entry["cp03_status"] == "UNKNOWN_PROVIDER_RESULT"
    assert entry["worker_status"] == "blocked"

    # Explicit reconcile requeue allows claim again
    worker_reconcile(root, job_id=job1["job_id"], resolution="requeue", notes="verified safe", now_epoch=2060.0)
    reclaim = worker_claim(root, worker_id="w_ok", job_id=job1["job_id"], now_epoch=2061.0)
    assert reclaim["claimed"] is True

    # Transient failure -> backoff + retry
    b1 = compute_retry_backoff(1, seed="abc")
    b2 = compute_retry_backoff(2, seed="abc")
    assert b2 > b1 > 0
    f_tr = worker_fail(
        root, job1["job_id"], "503 timeout", worker_id="w_ok", lease_token=reclaim["lease_token"], now_epoch=2062.0
    )
    assert f_tr["worker_status"] == "failed"
    assert f_tr["backoff_seconds"] > 0

    # Immediate BLOCKED on quota failure on second state
    job_hit = dispatch_state_job(root, "lease_hero", "hit", mode="agent_assisted")
    c_hit = worker_claim(root, worker_id="w_q", job_id=job_hit["job_id"], now_epoch=2070.0)
    f_q = worker_fail(
        root, job_hit["job_id"], "429 quota exhausted", worker_id="w_q", lease_token=c_hit["lease_token"], now_epoch=2071.0
    )
    assert f_q["worker_status"] == "blocked"
    assert f_q["cp03_status"] == "BLOCKED"
    assert f_q["failure_kind"] == "quota"


def test_worker_drain_honest_without_handler_and_runs_with_handler(tmp_path: Path) -> None:
    root, job = _setup_project_with_job(tmp_path, cid="drain_hero")

    # Without handler: honestly reports DIRECT_AI_EXECUTION_AVAILABLE=False, processed=0
    dry = worker_drain(root, dry_run=True)
    assert dry["DIRECT_AI_EXECUTION_AVAILABLE"] is False
    assert dry["eligible_count"] == 1
    assert dry["processed"] == 0

    no_h = worker_drain(root, dry_run=False)
    assert no_h["DIRECT_AI_EXECUTION_AVAILABLE"] is False
    assert no_h["processed"] == 0

    # With synthetic handler: completes deterministically
    def fake_handler(j: dict) -> dict:
        out_img = _make_sheet(tmp_path / f"{j['job_id']}.png", rows=2, cols=3, cell=48)
        return {"ok": True, "image_path": str(out_img), "model": "synthetic_worker"}

    done = worker_drain(root, worker_id="w_drain", handler=fake_handler)
    assert done["processed"] == 1
    assert done["results"][0]["worker_status"] in ("review_ready", "repair_needed")
