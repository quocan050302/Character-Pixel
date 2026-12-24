"""Unit tests for Factory R2 (provider orchestration) and R9 (batch & resume)."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from character_pixel.config import sha256_file
from character_pixel.factory import (
    BATCH_STATES,
    FactoryError,
    build_identity_lock,
    cancel_batch,
    create_animation_plan,
    create_batch,
    dispatch_state_job,
    get_provider_status,
    import_job_result,
    init_project,
    load_animation_plan,
    load_batch,
    load_job_journal,
    mark_job_unknown_result,
    pause_batch,
    reconcile_unknown_job,
    record_job_failure,
    register_canonical_candidate,
    resume_batch,
    rollback_state_revision,
    run_batch,
)
from character_pixel.providers import AntigravityImageProvider, get_provider


def _make_sheet(path: Path, rows: int = 2, cols: int = 3, cell: int = 32, fmt: str = "PNG") -> Path:
    w, h = cols * cell, rows * cell
    img = Image.new("RGB", (w, h), (0, 255, 0))
    arr = np.array(img, dtype=np.uint8)
    for r in range(rows):
        for c in range(cols):
            x0, y0 = c * cell + 8, r * cell + 6
            x1, y1 = c * cell + cell - 8, r * cell + cell - 4
            arr[y0:y1, x0:x1] = (60 + r * 30, 120 + c * 25, 220)
    Image.fromarray(arr, mode="RGB").save(path, format=fmt)
    return path


def _setup_ready_project(root: Path, cid: str, tmp_path: Path, states: list[str] | None = None) -> Path:
    init_project(
        root,
        cid,
        profile="apl_legacy_9state",
        cell=(64, 64),
        pivot=(32, 60),
        state_selection=states or ["idle", "hit"],
    )
    can = _make_sheet(tmp_path / f"{cid}_can.png", rows=1, cols=1, cell=64)
    register_canonical_candidate(root, cid, can)
    build_identity_lock(root, cid)
    create_animation_plan(root, cid)
    return can


def test_antigravity_provider_honestly_unavailable() -> None:
    provider = AntigravityImageProvider()
    assert provider.is_available() is False
    assert get_provider("agent_assisted").is_available() is False
    assert get_provider("manual").is_available() is True
    status = get_provider_status()
    assert status["direct_ai_execution_available"] is False


def test_agent_assisted_dispatch_idempotent_and_jpeg_receipt_import(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    _setup_ready_project(root, "alpha_bot", tmp_path, states=["idle"])

    job1 = dispatch_state_job(root, "alpha_bot", "idle", mode="agent_assisted")
    assert job1["status"] == "WAITING_FOR_AGENT"
    assert job1["job_id"].startswith("job_")
    assert "invoke_subagent" in job1["dispatch_instructions"]

    # Idempotent re-dispatch returns same job without duplication
    job2 = dispatch_state_job(root, "alpha_bot", "idle", mode="agent_assisted")
    assert job2["job_id"] == job1["job_id"]

    # Verify request file contents
    req = json.loads((root / "alpha_bot" / job1["request_path"]).read_text(encoding="utf-8"))
    assert req["canonical_rev"] == "rev_001"
    assert len(req["canonical_rev_hash"]) == 64

    # Simulate Nano Banana JPEG output preserved as .jpg (never fake-renamed to .png)
    jpg_sheet = _make_sheet(tmp_path / "gen_idle.jpg", rows=2, cols=3, cell=48, fmt="JPEG")
    jpg_sha = sha256_file(jpg_sheet)
    ext_receipt = tmp_path / "ext_receipt.json"
    ext_receipt.write_text(
        json.dumps(
            {
                "job_id": job1["job_id"],
                "canonical_rev_hash": req["canonical_rev_hash"],
                "output_sha256": jpg_sha,
                "model": "synthetic_test_model",
            }
        ),
        encoding="utf-8",
    )
    rcpt = import_job_result(root, "alpha_bot", job1["job_id"], jpg_sheet, receipt_path=ext_receipt)
    assert rcpt["status"] == "GENERATED"
    assert rcpt["output_format"] == "JPEG"
    assert rcpt["output_path"].endswith(".jpg")
    assert rcpt["output_sha256"] == jpg_sha

    # Reject SHA mismatch
    with pytest.raises(FactoryError) as exc_info:
        import_job_result(root, "alpha_bot", job1["job_id"], jpg_sheet, expected_sha256="0" * 64)
    assert exc_info.value.code == "SHA256_MISMATCH"

    # Reject receipt JSON omitting job_id or output_sha256 (fail-closed)
    bad_rcpt_no_job = tmp_path / "bad_no_job.json"
    bad_rcpt_no_job.write_text(json.dumps({"output_sha256": jpg_sha}), encoding="utf-8")
    with pytest.raises(FactoryError) as exc_rj:
        import_job_result(root, "alpha_bot", job1["job_id"], jpg_sheet, receipt_path=bad_rcpt_no_job)
    assert exc_rj.value.code == "INVALID_RECEIPT_JSON"

    bad_rcpt_no_sha = tmp_path / "bad_no_sha.json"
    bad_rcpt_no_sha.write_text(json.dumps({"job_id": job1["job_id"]}), encoding="utf-8")
    with pytest.raises(FactoryError) as exc_rs:
        import_job_result(root, "alpha_bot", job1["job_id"], jpg_sheet, receipt_path=bad_rcpt_no_sha)
    assert exc_rs.value.code == "INVALID_RECEIPT_JSON"

    # Re-dispatching after GENERATED allocates rev_002 (preserves rev_001 rollback history!)
    job_next = dispatch_state_job(root, "alpha_bot", "idle", mode="agent_assisted")
    assert job_next["raw_rev"] == "rev_002"
    assert (root / "alpha_bot" / rcpt["output_path"]).is_file()

    # Registering canonical rev_002 without rebuilding identity lock blocks dispatch (STALE_IDENTITY_LOCK)
    can2 = _make_sheet(tmp_path / "alpha_can2.png", rows=1, cols=1, cell=64)
    register_canonical_candidate(root, "alpha_bot", can2)
    with pytest.raises(FactoryError) as exc_stale:
        dispatch_state_job(root, "alpha_bot", "idle", mode="agent_assisted")
    assert exc_stale.value.code == "STALE_IDENTITY_LOCK"


def test_crash_unknown_result_prevents_double_dispatch_until_reconciled(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    _setup_ready_project(root, "crash_bot", tmp_path, states=["idle"])

    def exploding_provider(_req: dict) -> dict:
        raise RuntimeError("socket dropped mid-flight")

    res = dispatch_state_job(root, "crash_bot", "idle", provider_executor=exploding_provider)
    assert res["status"] == "UNKNOWN_PROVIDER_RESULT"

    # Subsequent dispatch MUST be refused (no double dispatch!)
    with pytest.raises(FactoryError) as exc_info:
        dispatch_state_job(root, "crash_bot", "idle")
    assert exc_info.value.code == "UNKNOWN_PROVIDER_RESULT"

    # Reconcile explicitly -> retry allowed
    rec = reconcile_unknown_job(root, "crash_bot", res["job_id"], resolution="failed", notes="verified no charge")
    assert rec["status"] == "FAILED"
    res2 = dispatch_state_job(root, "crash_bot", "idle")
    assert res2["attempt"] == 2
    assert res2["status"] == "WAITING_FOR_AGENT"


def test_bounded_retries_and_immediate_block_on_quota_auth_rights(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    _setup_ready_project(root, "retry_bot", tmp_path, states=["idle", "hit"])

    # Transient failure retries up to max_retries=2 (3 attempts total), then BLOCKED
    for expected_attempt, expected_status in [(1, "FAILED"), (2, "FAILED"), (3, "BLOCKED")]:
        j = dispatch_state_job(root, "retry_bot", "idle", max_retries=2)
        assert j["attempt"] == expected_attempt
        out = record_job_failure(root, "retry_bot", j["job_id"], "HTTP 503 timeout")
        assert out["status"] == expected_status

    with pytest.raises(FactoryError) as exc_info:
        dispatch_state_job(root, "retry_bot", "idle", max_retries=2)
    assert exc_info.value.code == "RETRY_LIMIT_EXCEEDED"

    # Quota failure blocks immediately on attempt 1
    jh = dispatch_state_job(root, "retry_bot", "hit", max_retries=2)
    blocked = record_job_failure(root, "retry_bot", jh["job_id"], "429 quota exhausted")
    assert blocked["status"] == "BLOCKED"
    assert blocked["failure_kind"] == "quota"
    with pytest.raises(FactoryError) as exc_info2:
        dispatch_state_job(root, "retry_bot", "hit", max_retries=2)
    assert exc_info2.value.code == "JOB_BLOCKED"


def test_batch_pause_resume_skips_accepted_and_cancel(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    batch_dir = tmp_path / "batch_run"
    _setup_ready_project(root, "char_a", tmp_path, states=["idle", "hit"])
    _setup_ready_project(root, "char_b", tmp_path, states=["idle"])

    calls: list[tuple[str, str]] = []

    def fake_provider(req: dict) -> dict:
        cid, st = req["character_id"], req["state"]
        calls.append((cid, st))
        img = _make_sheet(tmp_path / f"{cid}_{st}.png", rows=req["rows"], cols=req["cols"], cell=32)
        return {"ok": True, "image_path": str(img), "model": "fake_unit_model"}

    b = create_batch(root, batch_dir, ["char_a", "char_b"], batch_id="b_test", mode="agent_assisted")
    assert b["status"] in BATCH_STATES

    # Run only 1 job, then pause, then resume -> must NOT re-run char_a/idle
    run_batch(root, batch_dir, stop_after_jobs=1, provider_executor=fake_provider)
    assert calls == [("char_a", "idle")]
    pause_batch(batch_dir, reason="simulated interruption")
    assert load_batch(batch_dir)["paused"] is True

    resumed = resume_batch(root, batch_dir, provider_executor=fake_provider)
    assert resumed["status"] == "GENERATED"
    assert calls.count(("char_a", "idle")) == 1
    assert set(calls) == {("char_a", "idle"), ("char_a", "hit"), ("char_b", "idle")}

    # Cancel batch forbids resume
    batch_dir2 = tmp_path / "batch_cancel"
    create_batch(root, batch_dir2, ["char_a"], batch_id="b_cancel")
    cancelled = cancel_batch(batch_dir2, reason="stop now")
    assert cancelled["status"] == "CANCELLED"
    with pytest.raises(FactoryError) as exc_info:
        resume_batch(root, batch_dir2)
    assert exc_info.value.code == "BATCH_CANCELLED"


def test_repair_revision_distinct_job_id_preserves_prior_and_rolls_back(tmp_path: Path) -> None:
    """Regression test for #93: rev_002 repair must get attempt=2, distinct job_id, and preserve rev_001."""
    root = tmp_path / "projects"
    _setup_ready_project(root, "repair_rev_bot", tmp_path, states=["attack"])

    # Attempt 1 -> rev_001
    job1 = dispatch_state_job(root, "repair_rev_bot", "attack", mode="agent_assisted")
    assert job1["raw_rev"] == "rev_001"
    assert job1["attempt"] == 1
    sheet1 = _make_sheet(tmp_path / "attack_a1.png", rows=2, cols=3, cell=32, fmt="PNG")
    sha1 = sha256_file(sheet1)
    rcpt1 = import_job_result(root, "repair_rev_bot", job1["job_id"], sheet1, expected_sha256=sha1)
    rev1_path = root / "repair_rev_bot" / rcpt1["output_path"]
    assert rev1_path.is_file()
    assert sha256_file(rev1_path) == sha1

    # Attempt 2 -> rev_002 (same canonical_rev_hash & same prompt)
    job2 = dispatch_state_job(root, "repair_rev_bot", "attack", mode="agent_assisted")
    assert job2["raw_rev"] == "rev_002"
    assert job2["attempt"] == 2
    assert job2["job_id"] != job1["job_id"]

    # Create visually distinct sheet for attempt 2
    sheet2_img = Image.new("RGB", (96, 64), (0, 255, 0))
    arr2 = np.array(sheet2_img, dtype=np.uint8)
    for r in range(2):
        for c in range(3):
            arr2[r * 32 + 4 : r * 32 + 28, c * 32 + 6 : c * 32 + 26] = (230, 80 + r * 40, 60 + c * 30)
    sheet2 = tmp_path / "attack_a2.png"
    Image.fromarray(arr2, mode="RGB").save(sheet2, format="PNG")
    sha2 = sha256_file(sheet2)
    assert sha2 != sha1

    rcpt2 = import_job_result(root, "repair_rev_bot", job2["job_id"], sheet2, expected_sha256=sha2)
    rev2_path = root / "repair_rev_bot" / rcpt2["output_path"]
    assert rev2_path.is_file()
    assert sha256_file(rev2_path) == sha2
    # rev_001 MUST remain untouched byte-for-byte
    assert sha256_file(rev1_path) == sha1

    # Rollback rev_002 -> rev_001 -> rev_002
    rb1 = rollback_state_revision(root, "repair_rev_bot", "attack", "rev_001")
    assert rb1["current_rev"] == "rev_001"
    assert load_animation_plan(root, "repair_rev_bot")["states"]["attack"]["raw_rev"] == "rev_001"
    rb2 = rollback_state_revision(root, "repair_rev_bot", "attack", "rev_002")
    assert rb2["current_rev"] == "rev_002"
    assert load_animation_plan(root, "repair_rev_bot")["states"]["attack"]["raw_rev"] == "rev_002"

    # Defense-in-depth: duplicate job_id planted across revisions must fail closed
    j1 = load_job_journal(root, "repair_rev_bot", "attack", "rev_001")
    j2 = load_job_journal(root, "repair_rev_bot", "attack", "rev_002")
    j2["jobs"][job1["job_id"]] = dict(j1["jobs"][job1["job_id"]])
    j2_path = root / "repair_rev_bot" / "raw" / "attack" / "rev_002" / "journal.json"
    j2_path.write_text(json.dumps(j2, indent=2), encoding="utf-8")
    with pytest.raises(FactoryError) as exc_dup:
        import_job_result(root, "repair_rev_bot", job1["job_id"], sheet1, expected_sha256=sha1)
    assert exc_dup.value.code == "DUPLICATE_JOB_ID_COLLISION"
