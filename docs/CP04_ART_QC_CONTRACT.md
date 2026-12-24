# CP-04 Art QC & Layer Contract

This document defines role presets, visual/temporal QC taxonomy, and body/VFX layer metadata introduced in CP-04.

## 1. Data-Driven Role Presets

The factory supports 6 canonical role presets (`GET /api/roles` and `character_pixel.factory.roles`), while preserving the exact `apl_legacy_9state` 63-frame layout (`6,6,6,8,10,3,6,6,12`):

| Role Preset | `anchor_mode` | Focus |
| --- | --- | --- |
| `tank_shield` | `ground` | Heavy stance, shield silhouette lock, planted recoil/defeat |
| `melee` | `ground` | Balanced lunge/strike silhouette, separable slash arcs |
| `ranged_archer` | `ground` | Bowstring draw->hold->loose clarity, lantern/arrow glow separation |
| `mage` | `ground` | Staff/focus cues, flowing robes, spell circle/beam VFX separation |
| `floating_support` | `hover_body` | Hover bob tracked from body center rather than ground feet |
| `boss` | `ground` | Oversized commanding silhouette, telegraph flares, dramatic defeat hold |

**Palette-safe chroma-key advisory:** When a character palette contains green/cyan hues (armor gems, healing auras, lanterns, spell orbs), the factory emits an advisory warning before dispatch recommending an alternative solid key (e.g., `#FF00FF`).

## 2. Explicit QC Issue Taxonomy

QC findings are categorized explicitly so repairs target the right layer instead of looping blindly:

- `deterministic_postprocess` — fixable by offline chroma-key, slicing, centering, or normalization parameters.
- `ai_art_failure` — malformed sprite, missing limb/weapon, grid drift, or empty cell requiring regeneration.
- `semantic_identity` — character drifts from locked canonical silhouette, palette, armor motifs, or accessories.
- `animation_temporal` — loop seam jump, near-duplicate/row-repeat frame, facing flip, or missing defeat final hold.
- `vfx_separation` — baked VFX overlaps body silhouette and cannot be separated automatically.
- `provider_failure` — transient HTTP 503, timeout, or ambiguous provider crash (`UNKNOWN_PROVIDER_RESULT`).
- `input_blocked` — missing/corrupt input, quota/auth block, or rights/IP gate violation.
- `manual_review_required` — ambiguous visual or subjective polish issue requiring owner judgment.

## 3. Temporal & Role-Aware Rules

- **Loop seam diff:** Measures transition discontinuity between last frame and frame `0` on looping states (`idle`, `run`, `victory`).
- **Near-duplicate / row-repeat detection:** Flags consecutive identical/near-identical frames and duplicated grid rows using 0-based frame indices.
- **Horizontal facing consistency:** Heuristic check flagging sudden silhouette flips mid-action.
- **Defeat final-hold check:** Verifies `defeat` settles into a held ending pose (`defeat` frames are exempt from standing-height drift errors).
- **Hover anchor rule:** `floating_support` uses `hover_body` anchor checks instead of penalizing vertical hover bob against ground foot baseline.

## 4. Body / VFX Layer Metadata

Each animation state records optional per-frame layer metadata for:
- `composite` — combined body + VFX frame (always present).
- `body_only` — character body without transient VFX.
- `vfx_only` — separable glow/slash/projectile/spell overlay.

If baked VFX cannot be cleanly separated from a raw sheet, the factory honestly reports `ART_REAUTHOR_REQUIRED` instead of fabricating fake layers. The Factory UI (`view-review`) provides a `Composite` / `Body Only` / `VFX Only` toggle displaying the state's honest separation status badge.

## 5. Decoupled Release Gates

Technical validation, visual acceptance, and production approval remain strictly separate:
- `technical_export_valid`
- `visual_reviewer_pass`
- `owner_approved`
- `contract_compatible`
- `production_ready` (always fail-closed `false` for raw snapshots or unapproved builds)
