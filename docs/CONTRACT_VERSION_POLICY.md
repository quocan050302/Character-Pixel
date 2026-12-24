# Contract Version & Authority Policy (CP-05.2.2-HF1)

Authoritative policy governing **strict contract version allowlists**, **single-source-of-truth authority rules**, **legacy preview-only handling**, and **secondary mirror consistency** across Character-Pixel exporters, verifiers, and independent downstream consumers (including `character_pixel.integrations.apl.runtime_consumer`).

---

## 1. Strict Version Allowlist

| Field | Accepted Value (HF1) | Rejection Blocker Code | Notes |
| --- | --- | --- | --- |
| `runtime_manifest.schema_version` | `"1.0.0"` | `RUNTIME_SCHEMA_UNSUPPORTED` | Exact allowlist match; unknown major/minor versions fail closed. |
| `runtime_manifest.package_kind` | `"minimal_runtime"` | `RUNTIME_SCHEMA_UNSUPPORTED` | Non-runtime bundles (e.g., authoring/portable zips) are rejected by runtime consumers. |
| `runtime_manifest.playback_contract_version` | `"1.2.0"` | `PLAYBACK_CONTRACT_UNSUPPORTED` | Exact allowlist match; requires explicit `median_center_x` / `median_foot_y` calibration landmarks. Legacy `"1.1.0"` packages fail closed. |
| `runtime_manifest.timebase_unit` | `"rational_ms"` | `PLAYBACK_CONTRACT_UNSUPPORTED` | Exact `fractions.Fraction` milliseconds; float-only timebases are rejected. |

No consumer may silently coerce, upgrade, downgrade, or fall back across unsupported versions.

---

## 2. Authority Rules (Zero Silent Recomputation / Fallback)

1. **`runtime_manifest.json` is the authoritative top-level index:**
   - `runtime_manifest.executable_timings[variant_key]` is the sole authoritative timing contract for playback execution (`variant_key` is `<skill_id>` for non-phase skills, `<skill_id>@<phase_id>` for phase-scoped variants).
   - `runtime_manifest.body_transforms[scope_key]` is the sole authoritative non-destructive scale/pivot/baseline contract (`character:idle`, `phase:<phase_id>:<state>`, `skill:<variant_key>`).
   - `runtime_manifest.phase_ownership[phase_id]` records explicit `order`, `is_base_phase`, `owner_phase_id`, and `ok`.
2. **Independent consumers MUST execute declared contracts verbatim:**
   - Consumers read **only** serialized JSON + RGBA PNG files (`src/character_pixel/integrations/apl/runtime_consumer.py` has **zero** imports from `character_pixel.factory`).
   - Consumers NEVER recompute `body_transform` from image pixels and NEVER substitute `design_intent_timing` for missing/empty `executable_timings`.
   - Missing or empty `executable_timings` fails closed with `RUNTIME_CONTRACT_MISSING`; missing or empty `body_transforms` (or missing `skill:<variant_key>`) fails closed with `BODY_TRANSFORM_MISSING`.
3. **Strict JSON parsing rules:**
   - Duplicate JSON keys (`object_pairs_hook`), `NaN`/`Infinity`/`-Infinity`, booleans supplied as integers, zero/negative rational denominators, and non-matching numeric-vs-rational mirrors fail closed.
4. **Numeric-vs-rational mirror rule:**
   - Float fields (`body_fps`, `body_duration_ms`, `composite_duration_ms`, layer `fps`/`duration_ms`/`start_offset_ms`/`end_ms`, event `time_ms`) are convenience mirrors only.
   - Exact rational strings (`*_rational`) are authoritative; any numeric mirror deviating beyond rounding tolerance fails closed with `TIMING_CONTRACT_CONFLICT` (or `INVALID_EVENT_TIMESTAMP` for events).
5. **Visual-only events:**
   - Event markers MUST carry `category: "visual_only"` and `authoritative_damage: false`. Combat hit/damage authority always remains on the downstream game server.

---

## 3. Non-Phase vs Phase-Scoped Mirror Rules

| Scope | Authoritative Entry | Permitted Secondary Mirrors | Conflict Code |
| --- | --- | --- | --- |
| Non-phase skill (`<skill_id>`) | `runtime_manifest.executable_timings["<skill_id>"]` & `body_transforms["skill:<skill_id>"]` | `skills/skill_set.json` -> `skills["<skill_id>"].executable_timing` & `.body_transform` | `TIMING_CONTRACT_CONFLICT` / `BODY_TRANSFORM_CONFLICT` |
| Phase-scoped variant (`<skill_id>@<phase_id>`) | `runtime_manifest.executable_timings["<skill_id>@<phase_id>"]` & `body_transforms["skill:<skill_id>@<phase_id>"]` | **No** cross-phase fallback to `phase_1` or base `character/manifest.json` for non-base phases (`order > 0`); `phases["<phase_id>"].body_transform` mirrors `body_transforms["phase:<phase_id>:idle"]` | `PHASE_FALLBACK_TO_PHASE1` / `PHASE_VARIANT_CONTRACT_CONFLICT` / `BODY_TRANSFORM_CONFLICT` |
| VFX anchor definitions | `vfx_layer.anchor_point` / `skill.anchors.points[name]` / `body_transform.named_anchors[name]` | Must agree within tolerance when multiple definitions exist for the same canonical anchor; `hand_weapon`, `weapon_tip`, and `projectile_origin` require explicit coordinates + valid `coordinate_space` (`native`, `logical`, or `normalized`) | `ANCHOR_CONTRACT_CONFLICT` / `VFX_ANCHOR_UNRESOLVED` |

---

## 4. Legacy Preview-Only Policy

- Packages exported before playback contract `"1.2.0"` (including legacy `"1.1.0"` packages missing explicit `median_center_x` / `median_foot_y` calibration landmarks, or earlier packages missing `timebase_unit: "rational_ms"`, `executable_timings`, or `body_transforms`) are **legacy preview-only** artifacts.
- They may be inspected visually in preview tooling, but fail closed (`production_ok: false`) in strict production exporters, `verify-runtime`, and `consume_runtime_package`.
- Portable authoring bundles use schema `"2.0.0"` (backward-compatible read of `"1.0.0"` in `factory bundle`), distinct from minimal runtime packages (`"1.0.0"` + playback contract `"1.2.0"`).

---

- **`logical_pivot` calibration invariant (v1.2.0):** `body_transform` explicitly serializes native-space `median_center_x` (`round(median((L_i + R_i) / 2), 3)`) and `median_foot_y` (`round(median(B_i), 3)`), alongside canonical `uniform_scale = round(u_scale, 6)`. Producer, verifier (re-measured from physical PNG alpha frames), and independent consumer enforce exact integer rounding equality `logical_pivot == [int(round(median_center_x * uniform_scale)), int(round(median_foot_y * uniform_scale))]` (never approximated from `landmark_bbox` midpoints, which diverge mathematically on asymmetric silhouettes).

## 5. Related Contracts

- [`APL_IMPORT_CONTRACT.md`](APL_IMPORT_CONTRACT.md) — Downstream Luau/Roblox import mapping, 1-based indexing, and handoff checklist
- [`BLOCKER_CODE_REGISTRY.md`](BLOCKER_CODE_REGISTRY.md) — Canonical blocker code registry including HF1 contract codes
- [`RUNTIME_PLAYBACK_GATE.md`](RUNTIME_PLAYBACK_GATE.md) — Isolated verifier & independent serialized consumer gate
- [`TIMELINE_CONTRACT.md`](TIMELINE_CONTRACT.md) — Exact rational `rational_ms` timebase & mirror rules
- [`EXPORT_SCHEMA.md`](EXPORT_SCHEMA.md) — Export modes, safe atomic writes, and package formats
