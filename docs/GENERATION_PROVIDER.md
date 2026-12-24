# Generation Provider Contract

The Character-Pixel factory enforces an **honest, fail-closed two-mode provider contract** with no hidden network calls and no fake AI availability.

## Provider Modes
| Mode | Standalone Python `is_available()` | Behavior |
| --- | --- | --- |
| `agent_assisted` | `False` | Emits deterministic job request JSON (`WAITING_FOR_AGENT`) with dispatch instructions; imports verified outputs via receipt JSON. |
| `offline_manual` | `True` (file verification only) | Verifies manually supplied raw sheets and SHA-256 hashes; builds offline. |

Standalone Python **never** fakes `is_available()=True` for an AI image generator.

## Job Request JSON (Conceptual Schema)
Emitted before dispatch and persisted in the atomic job journal:
- `job_id`: deterministic identifier for `(character_id, state, canonical_rev_hash, attempt)`
- `character_id`: ASCII `snake_case` project ID
- `state`: target animation state
- `grid`: grid layout (e.g. `2x3`, `2x4`, `2x5`, `1x3`, `3x4`)
- `input_sha256`: SHA-256 of the input reference / prompt payload
- `canonical_rev_hash`: SHA-256 of the locked canonical revision
- `rendered_prompt`: deterministic prompt string rendered from `identity.json`
- `attempt`: 1-based attempt number
- `status`: `WAITING_FOR_AGENT`

## Job Receipt JSON (Conceptual Schema)
Supplied on `import-result` to close a dispatched job:
- `job_id`: must match the pending journal entry
- `output_path`: relative POSIX path inside the project
- `output_sha256`: verified SHA-256 digest of the generated PNG
- `provider`: provider/mode identifier
- `status`: `GENERATED` or explicit failure status

## Failure Handling & Bounded Retry
- **Atomic journal before dispatch:** Every job state transition is persisted atomically before external handoff, preventing double dispatch.
- **Ambiguous crash:** If a dispatch completes without a verified receipt, status becomes `UNKNOWN_PROVIDER_RESULT` (never auto-re-dispatched silently).
- **Bounded retries:** Transient failures allow at most 2–3 bounded attempts.
- **Immediate block:** Quota, authentication, or rights/IP errors transition immediately to `BLOCKED`.
