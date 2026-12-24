# CP-05 Worker Execution Contract

This contract formalizes honest executor state reporting and entity-namespaced job IDs for `src/character_pixel/factory/worker.py`.

## 1. Capability & Honesty Flags

`worker_doctor` / `/api/health` / `/api/worker/status` MUST expose these exact, distinct flags:

| Flag | Meaning | Default Without Live Handler |
| --- | --- | --- |
| `WORKER_PROTOCOL_VALIDATED` | Atomic claim/lease/reconcile/drain state machine is implemented and verified | `true` |
| `OFFLINE_BUILD_AVAILABLE` | Deterministic CPU slicing, atlas packing, validation, and export work offline | `true` |
| `AGENT_AUTOMATED_AVAILABLE` | Dispatch prompt / job JSON generation and receipt ingestion are supported | `true` |
| `DIRECT_AI_EXECUTION_AVAILABLE` | Python can directly invoke an external image provider without an agent/handler | `false` |
| `AI_EXECUTOR_CONNECTED` | A live image-generation handler is currently attached to the worker | `false` |
| `executor_status` | `"AI_EXECUTOR_CONNECTED"` when attached, else `"WAITING_FOR_EXECUTOR"` | `"WAITING_FOR_EXECUTOR"` |

## 2. Drain Semantics Without Live Handler

When `worker_drain(handler=None)` runs:
- MUST return `status="WAITING_FOR_EXECUTOR"` and `processed=0`.
- MUST NOT mutate queued jobs to `GENERATED` or claim overall generation success.
- Jobs remain safely persisted on disk with original status (`WAITING_FOR_AGENT` / `PENDING`).

## 3. Namespaced Job IDs

`compute_job_id` and `dispatch_state_job` accept optional backward-compatible namespacing parameters:
- `entity_kind`: `core | skill | vfx | phase` (default `core`)
- `skill_id`: optional skill identifier when `entity_kind="skill"`
- `phase_id`: optional phase identifier when `entity_kind="phase"`
- `component_id`: optional effect identifier when `entity_kind="vfx"`
- `raw_rev`: optional raw revision identifier

Legacy callers omitting these parameters produce identical IDs to CP-04.

## 4. Stale-Plan Self-Heal (CP-04 P2 Fix)

- When `batch` or `planner` evaluates a migrated `animation_plan.json`, verified raw sheets whose recorded canonical revision matches `current_canonical_rev` self-heal as `GENERATED` and are skipped without manual re-plan.
- When `current_canonical_rev` advances, prior sheets are still marked `STALE` and require re-validation or re-generation.
- Preview cache keys incorporate revision + content hash + profile ID.
