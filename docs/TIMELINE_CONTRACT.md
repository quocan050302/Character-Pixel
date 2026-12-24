# Exact Rational Timeline Contract (CP-05.2.2 / CP-05.2.2-HF1)

Authoritative specification for **exact rational timeline sampling**, **half-open frame intervals**, **per-source and per-instance frame coverage**, **`executable_timing` vs `design_intent_timing`**, and **logical samples vs encoded GIF frames**.

> **Single source of truth:** Implemented in `src/character_pixel/factory/playback_contract.py` and consumed identically by authoring validation, runtime export, isolated `verify-runtime`, `render-runtime-previews`, and the local Factory UI coverage panel.

---

## 1. Exact Rational Timebase

Floating-point millisecond rounding (`round(..., 3)`) and epsilon-nudged indexing (`floor(t * fps + 1e-9)`) suffer from boundary drift at repeating decimals (e.g., `12 fps` = `83.3333... ms/frame`, `6 fps` = `166.6667... ms/frame`, `3/10` boundaries).

CP-05.2.2 replaces floating-point sampling with Python `fractions.Fraction` exact arithmetic:

- **Schema version & constants:** `PLAYBACK_CONTRACT_SCHEMA_VERSION = "1.1.0"`, `TIMEBASE_UNIT = "rational_ms"`, `MAX_TIMELINE_SAMPLES = 4096`.
- **Time representation:** Exact rational milliseconds (`Fraction(numerator, denominator)`), derived from integer/rational `fps`, `start_offset_ms`, `frame_count`, and event timestamps without binary float drift.
- **Half-open frame intervals:** Source frame `k` (`0 <= k < frame_count`) at rate `fps > 0` is active strictly on the half-open interval:

  ```text
  [k / fps, (k + 1) / fps)
  ```

- **Hold-last-frame rule:** Non-looping clips with `hold_last_frame = true` (e.g., `defeat`) remain on frame `frame_count - 1` for all `t >= frame_count / fps`. Non-looping clips without hold expire cleanly at `t = frame_count / fps`.
- **Looping rule:** Looping clips wrap cleanly modulo `frame_count / fps` across the finite composite horizon without dropping the final source frame (`k = frame_count - 1`).
- **Validation guardrails (fail-closed `INVALID_PLAYBACK_TIMING` / `TIMING_CONTRACT_CONFLICT`):**
  - Reject `fps <= 0`, `NaN`, or `Inf`, bool-as-int, duplicate JSON keys, and zero-denominator rational strings (`"N/0"`).
  - Reject negative durations, negative `start_offset_ms`, or negative sample times.
  - Reject numeric-vs-rational conflicts (`body_fps` vs `body_fps_rational`, `duration_ms` vs `duration_ms_rational`, `composite_duration_ms` vs `composite_duration_ms_rational`, event `time_ms` vs `time_ms_rational`).
  - Reject unbounded sample explosions exceeding `MAX_TIMELINE_SAMPLES = 4096`.

---

## 2. Exact Boundary Union Sampling

For each `(skill, phase)` variant, the logical sample timeline is the sorted unique union of exact rational boundaries across:

1. Body clip frame boundaries `[k / body_fps, (k + 1) / body_fps)` (including loop repeats over the composite horizon).
2. Every active VFX layer **instance** boundary `[start_offset + k / vfx_fps, start_offset + (k + 1) / vfx_fps)`, activation time, and expiry time.
3. Every declared visual event marker timestamp.
4. Composite start (`0`) and final hold/end boundary.

---

## 3. Source-Frame Index Coverage (Anti-Duplicate-Count Guarantee)

Matching a total sample count is **never** sufficient to prove full animation coverage: a buggy sampler returning `[0, 0, 2, 3, 3, 5]` has count `6` while silently omitting frames `1` and `4`.

CP-05.2.2 tracks four independent index sets for every body clip AND for every distinct VFX layer **instance** (two layers reusing the same `effect_id` are tracked independently by instance index, never collapsed by name):

| Set | Meaning |
| --- | --- |
| `expected` | All required source frame indices `[0, 1, ..., frame_count - 1]` |
| `visited` | Distinct source frame indices actually selected and rendered during timeline sampling |
| `missing` | `expected - visited` (must be empty for `production_ok: true`) |
| `unexpected` | `visited - expected` (must be empty; catches out-of-bounds indices) |
| `visit_counts` | Per-index visit count map (diagnostic; cannot mask a non-empty `missing` set) |

Top-level `source_frame_coverage` summary exposes `{ok, body_variants_full, body_variants_total, vfx_instances_full, vfx_instances_total, body_missing_total, vfx_missing_total}`.

Per-variant `per_skill_results[].source_frame_coverage` exposes `{body: {expected, visited, missing, unexpected, visit_counts, ok}, vfx_instances: [{instance_index, instance_id, effect_id, expected, visited, missing, unexpected, visit_counts, ok}]}`.

Fail-closed blocker codes (HTTP **422** / CLI exit `1`):
- `BODY_FRAME_COVERAGE_INCOMPLETE` — Any required body source frame index is missing or unexpected.
- `VFX_FRAME_COVERAGE_INCOMPLETE` — Any distinct VFX layer instance is missing a required source frame index (or reports an unexpected index).

---

## 4. `executable_timing` vs `design_intent_timing`

Early authoring definitions could carry a generic placeholder (e.g., `6f / 500ms`) that disagreed with the actually normalized clip (`8f / 666.667ms` or `10f / 833.333ms`).

CP-05.2.2 separates the two explicitly:

- **`executable_timing` (authoritative):** Derived from and validated against the actual normalized clips. Carries:
  - `body_clip_ref`, `body_frame_count`, `body_fps`, `body_duration_ms`, `body_loop`, `body_hold_last_frame`
  - `layer_timings` (per VFX layer instance: `effect_id`, instance index, `start_offset_ms`, `frame_count`, `fps`, `duration_ms`, `loop`, `hold_last_frame`)
  - `composite_duration_ms`, `timebase_unit`, `events`
- **`design_intent_timing` (`authoritative: false`, legacy metadata):** Preserves original authoring hints (such as generic `6f / 500ms`) strictly for reference. Runtime players, exporters, and verifiers **never** execute or fall back to `design_intent_timing`.

Contradictions between declared executable timing fields fail closed with `TIMING_CONTRACT_CONFLICT` (no silent `max()` patching). Out-of-range or invalid event timestamps fail closed with `INVALID_EVENT_TIMESTAMP`.

---

## 5. Visual Event Crossings & Playback Speeds

Event markers explicitly carry `category: "visual_only"` and `authoritative_damage: false` (never authoritative server combat damage):

- Verified at `0.5x`, `1x`, `2x`, and `4x` playback speeds (in the HF1 independent consumer), plus irregular/long `dt` jumps and clean replay resets.
- Each one-shot event fires exactly once per playback cycle when playback crosses its exact rational timestamp.
- Replay reset clears fired-event tracking cleanly so subsequent runs fire deterministically again.

---

## 6. Logical Samples vs Encoded GIF Frames

Pre-rendered preview GIFs (`render-runtime-previews`) are constrained by integer centisecond GIF frame delays (`10 ms` granularity), which can merge, round, or quantize sub-10ms rational boundaries.

Therefore, `preview_ledger.json` and the local UI **always report and label these separately**:

- **Offline exact rational timeline verification (`verify-runtime`):** Authoritative proof over exact `Fraction` logical samples (`logical_samples_total`) and source-frame index coverage (`source_frame_coverage`).
- **Pre-rendered GIF preview playback (`render-runtime-previews`):** Visual inspection aid reporting `logical_sample_count` and `encoded_gif_frame_count` per GIF (plus `logical_samples_total` and `encoded_gif_frames_total` at top level, with `frame_count` equal to encoded count) — never equated to exact rational timing proof.

See also: [`CONTRACT_VERSION_POLICY.md`](CONTRACT_VERSION_POLICY.md), [`VFX_ANCHOR_CONTRACT.md`](VFX_ANCHOR_CONTRACT.md), [`RUNTIME_PLAYBACK_GATE.md`](RUNTIME_PLAYBACK_GATE.md), [`BLOCKER_CODE_REGISTRY.md`](BLOCKER_CODE_REGISTRY.md), and [`EXPORT_SCHEMA.md`](EXPORT_SCHEMA.md).
