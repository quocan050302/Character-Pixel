# Batch Processing & Resume

The CP-03 batch scheduler manages multi-character factory runs with atomic checkpoint persistence so work can be paused, cancelled, or resumed without re-running already accepted states.

## State Machine
Each project/state tracks an explicit status:
- `PENDING` — queued, not yet started
- `WAITING_FOR_AGENT` — deterministic job request JSON emitted; awaiting external Antigravity generation
- `RUNNING` — currently executing local processing or verification
- `GENERATED` — raw sheet imported and SHA-256 verified
- `TECHNICAL_PASS` — machine QC checks passed
- `REVIEW_PENDING` — awaiting human/visual review
- `NEEDS_REPAIR` — targeted frame or action retry required
- `BLOCKED` — stopped by quota, auth, rights/IP, or unresolvable contract error
- `CANCELLED` — stopped by user request
- `APPROVED` — explicitly approved by owner (note: `game_integration_ready` remains `false`)

## Checkpoint & Resume Guarantees
- **Atomic checkpoints:** State transitions are written atomically to disk before moving to the next step.
- **Idempotent resume:** Resuming skips states already in `TECHNICAL_PASS` or `APPROVED` and does not double-dispatch `WAITING_FOR_AGENT` or `UNKNOWN_PROVIDER_RESULT` jobs.
- **Rollback:** Previous release versions remain preserved under `builds/<rev>/` so a character can roll back cleanly.
- **Honest UI reporting:** Batch views report real completed/missing actions and current job/attempt directly from disk (no fake ETAs or synthetic percentages).
