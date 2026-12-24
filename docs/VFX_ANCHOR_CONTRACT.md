# Canonical Body Transform & VFX Anchor Contract (CP-05.2.2)

Authoritative specification for **non-destructive logical body scaling**, **landmark-based foot-root alignment**, **stable logical viewports**, **named VFX anchor resolution**, **coordinate spaces**, **layer z-order**, and **independent VFX scale**.

> **Pixel integrity & identity lock:** Native PNG atlas pages and decoded RGBA crop hashes are **never** resampled or mutated destructively. All scale calibration and anchor placement operate purely through explicit `body_transform` and anchor metadata using nearest-neighbor integer alignment.

---

## 1. Non-Destructive `body_transform` Contract

Dedicated skill sheets or boss phase sheets may have different native canvas dimensions than a character's core spritesheet (for example, a `420x433` skill sheet paired with a `160x160` core sheet, or a `423x418` boss phase sheet paired with a `256x256` core sheet).

Each clip carries non-destructive `body_transform` metadata computed from actual opaque alpha physical body landmarks:

| Field | Description |
| --- | --- |
| `native_size` | `[width, height]` of the untouched native PNG frame |
| `logical_size` | `[width, height]` in logical viewport pixels after uniform scaling |
| `landmark_bbox` | `[x, y, w, h]` measured from physical alpha body pixels (excluding disconnected VFX/padding) |
| `reference_landmark_height` | Target canonical body landmark height for the character/tier |
| `measured_landmark_height` | Actual median opaque body landmark height measured from native alpha frames |
| `uniform_scale` | Finite strictly positive (`> 0`) scalar preserving aspect ratio (zero stretching) |
| `intentional_scale_factor` | Explicit documented multiplier for intentional phase scaling (e.g., Phase 2 boss size shift; `1.0` default) |
| `source_pivot` | `[x, y]` pivot in native frame pixel coordinates |
| `logical_pivot` | `[x, y]` pivot transformed into logical space (body scale applied **once**) |
| `foot_baseline_y` | Grounded foot-root Y coordinate in logical viewport space |
| `facing` | `"right"` or `"left"` (applied consistently across body and attached anchors) |
| `scale_policy` | Explicit calibration policy (e.g., uniform landmark match or documented intentional phase scale) |
| `calibration_status` | Calibration verification status |

### Calibration Invariants

- **Aspect preservation:** `uniform_scale` applies equally to X and Y with nearest-neighbor integer placement.
- **Landmark parity:** Dedicated skill clips are calibrated to core canonical landmark height (within `+/-5%`) and planted foot root (`<= 1` logical px drift) on the same logical viewport.
- **Intentional phase scaling:** Multi-phase boss clips that intentionally grow larger in a later phase record an explicit documented phase scale factor rather than uncalibrated cell-size drift.
- **Validation (fail-closed `INVALID_TRANSFORM_CONTRACT`):** Non-finite (`NaN`/`Inf`), zero, or negative scale values, malformed pivots, or invalid dimensions fail closed with `INVALID_TRANSFORM_CONTRACT` (HTTP **422** / CLI exit `1`).

---

## 2. Stable Logical Viewport

Before compositing any frame in a skill or phase timeline, the compositor precomputes **one stable logical viewport** bounding:

1. All transformed body frames across the clip.
2. All transformed VFX layer instances at their resolved anchor positions and offsets across their full active lifespans.

Because the viewport is computed once up front, the body's foot root **never jumps or shifts** when a VFX layer spawns, expands, or expires.

Per-variant `per_skill_results[].viewport` exposes `{canvas_size, body_root_xy, stable_across_timeline}`.

---

## 3. Named VFX Anchor Coordinate Spaces & Resolution

The shared anchor resolver (`src/character_pixel/factory/playback_contract.py`) resolves `SUPPORTED_VFX_ANCHORS` deterministically (supporting legacy aliases `root -> ground` and `center -> body_center`):

| Anchor Name | Semantic Position |
| --- | --- |
| `ground` | Planted foot-root baseline directly beneath the character (`logical_pivot` / `foot_baseline_y`) |
| `body_center` | Center of the character's transformed physical body landmark box |
| `hand_weapon` | Explicit weapon-hand attachment point derived from native/logical/normalized landmark coordinates |
| `weapon_tip` | Optional tip of the weapon for slash arcs and spell beams |
| `projectile_origin` | Optional spawn origin for projectiles and ranged bursts |

### Coordinate Spaces

Every anchor coordinate declares an explicit coordinate space:

- `native` — Pixels in the original untouched source frame (`[0..native_w, 0..native_h]`).
- `logical` — Pixels after applying `body_transform.uniform_scale` **once** (body scale is never double-applied).
- `normalized` — Unit coordinates relative to the body frame/landmark box (`[0.0..1.0]`).

### Transform Order

1. Resolve the named anchor point in `body` coordinate space.
2. Apply `body_transform.uniform_scale` **once** (when converting from `native` or `normalized` to `logical`).
3. Apply horizontal `facing` mirror (`right` / `left`) consistently to anchor X and local offsets.
4. Apply independent VFX layer scale (`> 0`, finite) and VFX pivot (separate from body scale!).
5. Add explicit local/world pixel offset.
6. Snap to deterministic nearest-neighbor integer placement inside the precomputed stable logical viewport.

### Fail-Closed Anchor Policy (Zero Silent Center Fallback)

Silently falling back to canvas center for missing or unknown named anchors is **forbidden**.

Fail-closed with `VFX_ANCHOR_UNRESOLVED` (HTTP **422** / CLI exit `1`) whenever:
- A layer specifies an unknown anchor name.
- Required anchor coordinates for a named anchor (such as `hand_weapon`, `weapon_tip`, or `projectile_origin`) are missing.
- The declared coordinate space is invalid or unresolvable.

---

## 4. Layer Z-Order & Independent VFX Instances

- **Deterministic z-order:** Layers render strictly in deterministic `behind` -> `body` -> `front` order (with deterministic tie-breaking by layer/instance order).
- **Independent instances:** Two VFX layers referencing the same `effect_id` are evaluated independently with their own instance index, `start_offset_ms`, anchor, offset, scale, z-order, and source-frame coverage sets.

- `per_skill_results[].resolved_anchors[]` records `{instance_index, instance_id, effect_id, requested_anchor, resolved_anchor, coordinate_space, anchor_source, anchor_xy_logical, vfx_origin_xy_logical, vfx_scale, layer_order, facing, flipped_x, body_scale_applied_once}`.

---

## 5. Anchor Overlay & Scale Comparison Previews

`character-pixel factory render-runtime-previews` supports optional `--render-anchor-overlays` to emit (`anchor_overlays` and `scale_comparison_strips` in `preview_ledger.json`):

- Anchor diagnostic overlay PNGs visualizing resolved `ground`, `body_center`, and `hand_weapon` markers alongside the transformed body landmark box and foot baseline.
- Logical scale comparison strips comparing core idle/attack clips against dedicated skill and boss phase clips on the same logical viewport.

These PNGs and `preview_ledger.json` are visual inspection aids only; authoritative pass/fail remains governed by offline rational timeline verification and strict `verify-runtime` gates.

See also: [`TIMELINE_CONTRACT.md`](TIMELINE_CONTRACT.md), [`RUNTIME_PLAYBACK_GATE.md`](RUNTIME_PLAYBACK_GATE.md), [`BLOCKER_CODE_REGISTRY.md`](BLOCKER_CODE_REGISTRY.md), and [`CP05_VFX_COMPONENT_CONTRACT.md`](CP05_VFX_COMPONENT_CONTRACT.md).
