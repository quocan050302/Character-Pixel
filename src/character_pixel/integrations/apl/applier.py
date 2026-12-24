"""Sandbox-only atomic apply and verified rollback for the APL bridge."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from character_pixel.integrations.apl.contract import (
    APL_BRIDGE_VERSION,
    RECEIPT_SCHEMA_VERSION,
    SPRITES_DIR,
)
from character_pixel.integrations.apl.packer import (
    run_packer_isolated,
    snapshot_tree_hashes,
)
from character_pixel.integrations.apl.planner import (
    load_and_check_plan_integrity,
    verify_apl_plan,
)
from character_pixel.integrations.apl.security import (
    AplBridgeError,
    atomic_write_bytes,
    resolve_safe_child,
    sha256_file,
    validate_relative_posix,
    verify_sandbox_marker,
    write_deterministic_json,
)


def _restore_from_backups(
    *,
    sandbox_root: Path,
    receipt_dir: Path,
    applied_ops: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Restore replaced files from backup and remove newly added files (reverse order)."""
    restored: list[dict[str, Any]] = []
    for op in reversed(applied_ops):
        rel = validate_relative_posix(op["path"], "rollback.path")
        target = resolve_safe_child(sandbox_root, rel, allow_missing=True)
        action = op["action"]

        if action in ("add", "delete_added"):
            if target.exists():
                target.unlink()
            restored.append({"path": rel, "rollback_action": "removed", "restored_sha256": None})
        elif action in ("replace", "restore_backup"):
            backup_rel = op.get("backup_rel")
            if not backup_rel:
                raise AplBridgeError("MISSING_BACKUP", f"Missing backup_rel for rollback of {rel}")
            backup_file = resolve_safe_child(receipt_dir, backup_rel, allow_missing=False)
            data = backup_file.read_bytes()
            atomic_write_bytes(target, data)
            actual_sha = sha256_file(target)
            expected_old = op.get("expected_old_sha256", op.get("restore_sha256"))
            if expected_old is not None and actual_sha != expected_old:
                raise AplBridgeError(
                    "ROLLBACK_HASH_MISMATCH",
                    f"Rollback hash verification failed for {rel}",
                )
            restored.append({"path": rel, "rollback_action": "restored", "restored_sha256": actual_sha})
    restored.sort(key=lambda item: item["path"])
    return restored


def _restore_tree_from_bytes(sandbox_root: Path, snapshot: dict[str, bytes]) -> None:
    """Restore exact tree file contents after an aborted packer run."""
    current = snapshot_tree_hashes(sandbox_root)
    for rel in sorted(current.keys()):
        if rel not in snapshot:
            target = resolve_safe_child(sandbox_root, rel, allow_missing=True)
            if target.is_file():
                target.unlink()
    for rel, raw_bytes in sorted(snapshot.items()):
        target = resolve_safe_child(sandbox_root, rel, allow_missing=True)
        atomic_write_bytes(target, raw_bytes)


def apply_apl_plan(
    *,
    plan_path: Path,
    sandbox_root: Path,
    confirm_sandbox: bool = False,
    run_packer: bool = False,
    receipt_dir: Path | None = None,
    _inject_interrupt_after: int | None = None,
) -> dict[str, Any]:
    """Atomically apply a verified plan into a marked disposable sandbox.

    Guarantees:
    - Refuses without --confirm-sandbox or valid sandbox marker.
    - Never mutates if verification fails.
    - Idempotent clean no-op when all target post-hashes already match.
    - Creates backups before mutation (stored alongside receipt, never polluting sandbox).
    - Rolls back automatically if any write/hash-check/interruption/packer check fails.
    """
    sandbox_root = Path(sandbox_root)
    verify_sandbox_marker(sandbox_root, confirm_sandbox=confirm_sandbox)

    plan, plan_dir = load_and_check_plan_integrity(plan_path)
    verify_res = verify_apl_plan(plan_path, sandbox_root)
    if not verify_res["ok"]:
        first_err = verify_res["errors"][0]
        raise AplBridgeError(
            first_err["code"],
            first_err["message"],
            details={"verify_errors": verify_res["errors"]},
        )

    out_dir = Path(receipt_dir) if receipt_dir is not None else (plan_dir / "applied" / plan["plan_id"])
    try:
        out_dir.resolve().relative_to((sandbox_root / SPRITES_DIR).resolve())
        receipt_inside_sprites = True
    except ValueError:
        receipt_inside_sprites = False
    if receipt_inside_sprites:
        raise AplBridgeError(
            "FORBIDDEN_RECEIPT_DIR",
            f"receipt_dir must never be inside {SPRITES_DIR}/",
        )
    receipt_path = out_dir / "receipt.json"

    # Clean idempotent rerun (no-op) when already applied with exact target hashes.
    if verify_res["already_applied"]:
        return {
            "ok": True,
            "status": "noop",
            "idempotent": True,
            "plan_id": plan["plan_id"],
            "receipt_path": receipt_path.name if receipt_path.is_file() else None,
            "applied_count": 0,
            "packer_result": None,
        }

    # Prepare backups inside receipt_dir before mutating any sandbox file.
    out_dir.mkdir(parents=True, exist_ok=True)
    operations = list(plan["operations"])
    for op in operations:
        if op["action"] == "replace":
            target = resolve_safe_child(sandbox_root, op["path"], allow_missing=False)
            if sha256_file(target) != op["expected_old_sha256"]:
                raise AplBridgeError("STALE_PREIMAGE", f"Preimage drifted before backup: {op['path']}")
            backup_file = resolve_safe_child(out_dir, op["backup_rel"], allow_missing=True)
            atomic_write_bytes(backup_file, target.read_bytes())

    # Optional pre-packer byte snapshot if running isolated pack.py in sandbox.
    pre_packer_bytes: dict[str, bytes] | None = None
    if run_packer:
        pre_packer_hashes = snapshot_tree_hashes(sandbox_root)
        pre_packer_bytes = {
            rel: resolve_safe_child(sandbox_root, rel, allow_missing=False).read_bytes()
            for rel in pre_packer_hashes
        }

    # Execute writes atomically with automatic rollback on any failure/interruption.
    applied_ops: list[dict[str, Any]] = []
    try:
        for idx, op in enumerate(operations):
            if _inject_interrupt_after is not None and idx == _inject_interrupt_after:
                raise RuntimeError(f"Simulated interruption after {idx} operation(s)")

            rel = validate_relative_posix(op["path"], "operation.path")
            target = resolve_safe_child(sandbox_root, rel, allow_missing=True)
            staged_file = resolve_safe_child(plan_dir, op["staged_rel"], allow_missing=False)
            payload = staged_file.read_bytes()

            atomic_write_bytes(target, payload)
            applied_ops.append(op)

            actual_sha = sha256_file(target)
            if actual_sha != op["expected_new_sha256"]:
                raise AplBridgeError(
                    "POST_HASH_MISMATCH",
                    f"Post-apply SHA-256 mismatch at {rel}",
                )
    except Exception as exc:
        _restore_from_backups(
            sandbox_root=sandbox_root,
            receipt_dir=out_dir,
            applied_ops=applied_ops,
        )
        if isinstance(exc, AplBridgeError):
            raise
        raise AplBridgeError(
            "APPLY_INTERRUPTED_ROLLED_BACK",
            f"Apply interrupted and automatically rolled back cleanly: {exc}",
            details={"rolled_back_count": len(applied_ops)},
        ) from exc

    # Optional isolated pack.py check.
    packer_result: dict[str, Any] | None = None
    if run_packer:
        allowed_paths = {op["path"] for op in operations}
        packer_result = run_packer_isolated(
            sandbox_root,
            allowed_diff_paths=allowed_paths,
        )
        if not packer_result["ok"]:
            # Restore exact pre-apply sandbox bytes (zero residual drift!).
            assert pre_packer_bytes is not None
            _restore_tree_from_bytes(sandbox_root, pre_packer_bytes)
            diag_path = out_dir / "packer_diagnostic.json"
            write_deterministic_json(diag_path, packer_result)
            raise AplBridgeError(
                packer_result["status"],
                (
                    packer_result.get("asset_only_compile_option", {}).get("reason")
                    or "Isolated packer check failed"
                ),
                details={
                    "packer_result": packer_result,
                    "diagnostic_file": diag_path.name,
                },
            )

    # Write deterministic receipt (relative POSIX paths only, no timestamps/hostnames/abs paths).
    receipt: dict[str, Any] = {
        "schema_version": RECEIPT_SCHEMA_VERSION,
        "bridge_version": APL_BRIDGE_VERSION,
        "plan_id": plan["plan_id"],
        "plan_digest": plan["plan_digest"],
        "profile": plan["profile"],
        "target_head_sha": plan["target"]["head_sha"],
        "identity": plan["identity"],
        "status": "applied",
        "operations": [
            {
                "action": op["action"],
                "path": op["path"],
                "expected_old_sha256": op["expected_old_sha256"],
                "expected_new_sha256": op["expected_new_sha256"],
                "backup_rel": op["backup_rel"],
            }
            for op in operations
        ],
        "rollback_plan": plan["rollback_plan"],
        "packer_checked": bool(run_packer),
        "packer_status": packer_result["status"] if packer_result else "skipped",
    }
    write_deterministic_json(receipt_path, receipt)

    return {
        "ok": True,
        "status": "applied",
        "idempotent": False,
        "plan_id": plan["plan_id"],
        "receipt_path": str(receipt_path),
        "applied_count": len(applied_ops),
        "packer_result": packer_result,
    }


def rollback_apl_receipt(
    *,
    receipt_path: Path,
    sandbox_root: Path,
    confirm_sandbox: bool = True,
) -> dict[str, Any]:
    """Verify receipt post-hashes and restore exact original files in sandbox."""
    r_path = Path(receipt_path)
    sandbox_root = Path(sandbox_root)
    verify_sandbox_marker(sandbox_root, confirm_sandbox=confirm_sandbox)

    if not r_path.is_file():
        raise AplBridgeError("MISSING_RECEIPT", "Receipt file not found")
    try:
        receipt = json.loads(r_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AplBridgeError("MALFORMED_RECEIPT", f"Invalid JSON in receipt: {exc}") from exc

    operations = receipt.get("operations")
    if not isinstance(operations, list) or not operations:
        raise AplBridgeError("INVALID_RECEIPT", "Receipt contains no operations")

    receipt_dir = r_path.parent

    # Fail closed if sandbox diverged unexpectedly from receipt post-hashes.
    already_rolled_back = True
    for op in operations:
        rel = validate_relative_posix(op["path"], "receipt.operation.path")
        target = resolve_safe_child(sandbox_root, rel, allow_missing=True)
        current_sha = sha256_file(target) if target.is_file() else None
        if current_sha != op["expected_old_sha256"]:
            already_rolled_back = False
        if current_sha not in (op["expected_new_sha256"], op["expected_old_sha256"]):
            raise AplBridgeError(
                "ROLLBACK_DRIFT_CONFLICT",
                f"Sandbox file {rel} diverged from both applied and original hashes",
            )

    if already_rolled_back:
        return {
            "ok": True,
            "status": "noop",
            "idempotent": True,
            "plan_id": receipt.get("plan_id"),
            "restored_count": 0,
            "restored": [],
        }

    restored = _restore_from_backups(
        sandbox_root=sandbox_root,
        receipt_dir=receipt_dir,
        applied_ops=operations,
    )

    # Final verification pass confirming every file matches exact original hash (or absent).
    for op in operations:
        rel = op["path"]
        target = resolve_safe_child(sandbox_root, rel, allow_missing=True)
        current_sha = sha256_file(target) if target.is_file() else None
        if current_sha != op["expected_old_sha256"]:
            raise AplBridgeError(
                "ROLLBACK_HASH_MISMATCH",
                f"Post-rollback verification failed for {rel}",
            )

    return {
        "ok": True,
        "status": "rolled_back",
        "idempotent": False,
        "plan_id": receipt.get("plan_id"),
        "restored_count": len(restored),
        "restored": restored,
    }
