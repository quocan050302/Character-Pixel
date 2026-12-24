# CP-04 Automation Contract

This document defines the honest, versioned worker protocol for automated character-factory job execution in `Character-Pixel`.

## 1. Capability Handshake

Every worker doctor check, UI `/api/health`, and `/api/worker/status` response reports three explicit capability flags:

| Flag | Value | Meaning |
| --- | --- | --- |
| `OFFLINE_BUILD_AVAILABLE` | `true` | Deterministic CPU slicing, chroma-key, normalization, atlas packing, validation, preview, and generic/Roblox export work offline with zero network calls or API keys. |
| `AGENT_AUTOMATED_AVAILABLE` | `true` | The repo-local agent queue bridge supports atomic job claiming, leasing, heartbeats/reconciliation, and strict receipt verification. |
| `DIRECT_AI_EXECUTION_AVAILABLE` | `false` | Standalone Python NEVER executes or fakes direct AI sprite generation. External AI image generation is performed by an authorized agent (e.g., Antigravity) or supplied manually. |

## 2. State Machine & Backward Compatibility

CP-04 worker states extend CP-03 statuses without breaking existing projects:

```text
pending -> waiting_for_worker / WAITING_FOR_AGENT -> claimed -> generating
        -> imported -> qc -> review_ready / TECHNICAL_PASS
                          -> repair_needed / NEEDS_REPAIR
                          -> failed / FAILED
                          -> blocked / BLOCKED
```

Crash recovery transitions expired leases (`claimed` / `generating` past `lease_expires_at`) fail-closed to `UNKNOWN_PROVIDER_RESULT` during `reconcile` so ambiguous provider calls are never silently retried or duplicated.

## 3. Retry & Fail-Closed Policy

- **Transient failures** (e.g., HTTP 503 capacity unavailable, temporary network hiccup): exponential backoff + jitter, **max 2 transient retries** per job attempt before escalating to review/blocked.
- **Non-retryable failures** (quota exhausted, auth error, rights/IP block, policy rejection): immediate `BLOCKED` status with explicit reason recorded in the receipt/journal.
- **Dry-run mode:** Worker `reconcile` and `drain` support `--dry-run` (and UI `dry_run: true`) to preview state transitions without mutating disk state.

## 4. Strict `complete` Validation

Before accepting a completed sheet into a project, the worker protocol verifies:
1. `job_id` format (`SAFE_JOB_ID_RE`, no traversal or separators).
2. Matching `canonical_rev` / identity lock hash (rejects stale identity outputs).
3. Recorded `SHA-256` matches the actual file bytes on disk.
4. Relative POSIX path confinement within the project root; rejects symlinks and path escapes.

## 5. CLI & UI Entry Points

- CLI (implemented in `character_pixel.factory.worker` + `cli.py`):
  - `factory worker doctor`
  - `factory worker status`
  - `factory worker claim`
  - `factory worker complete`
  - `factory worker fail`
  - `factory worker reconcile`
  - `factory worker drain`
- Factory UI REST API (`src/character_pixel/preview/server.py`):
  - `GET /api/health` (includes `capabilities`)
  - `GET /api/worker/status[?project=<character_id>]`
  - `POST /api/worker/reconcile` (`{"project": "<id>", "dry_run": bool}`)
