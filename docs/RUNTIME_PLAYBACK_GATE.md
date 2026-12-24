# Runtime Playback Gate (CP-05.2.1)

Authoritative contract for **full-timeline multi-layer runtime playback verification**, **per-phase skill clip resolution (zero Phase 1 fallback)**, **dedicated skill body normalization**, and the **expected/rendered coverage ledger**.

> **Offline-first & fail-closed:** All checks run strictly against an extracted minimal runtime package in an isolated temporary directory with zero access to authoring project folders, raw source sheets, or external game repositories.

---

## 1. Why This Gate Exists (`12/0` Fail-Open Prevention)

In earlier revisions, runtime verification could inspect `12` declared skills while rendering `0` composites and still return `ok: true` when VFX bindings or dedicated body refs were flattened away.

CP-05.2.1 closes that gap with a **strict invariant**:
- Whenever `skills_expected > 0`, returning `composites_checked == 0` MUST fail closed (`SKILL_PLAYBACK_EMPTY`, CLI exit `1`, UI HTTP **422**).
- Whenever any rendered count is less than its expected count (`skills_rendered < skills_expected`, `phase_variants_rendered < phase_variants_expected`, or `timeline_samples_rendered < timeline_samples_expected`), verification MUST fail closed (`SKILL_COVERAGE_INCOMPLETE`, CLI exit `1`, UI HTTP **422**).

---

## 2. Full-Timeline Multi-Layer Verification

`verify_runtime_only_playback` (and `factory verify-runtime`) extracts only the runtime package (`.zip` or directory) into an isolated temp directory and validates **every required skill** across **every applicable phase variant**:

1. **Package-local assets only:** Resolves all body atlases, dedicated skill body atlases (`skills/media/<skill_id>/...`), VFX atlases, and phase combat/transition atlases strictly within the runtime package. Any dangling or non-local reference triggers `RUNTIME_REF_UNRESOLVED` (or `AUTHORING_REF_IN_RUNTIME`).
2. **Zero raw JPEGs:** Every animated image asset must be a valid decoded transparent RGBA PNG (`raw_jpeg_count == 0`). Disguised or corrupted non-PNG images fail closed with `RAW_JPEG_IN_RUNTIME`.
3. **Executable VFX bindings:** A skill that declares `uses_vfx` or requires VFX must provide executable `vfx_layers` (`effect_id`, `layer_order`, `start_offset_ms`, `fps`, `loop`, `anchor`, `role`), unless explicitly marked `body_only_skill: true`, `vfx_applicable: false`, or `vfx_not_applicable: true`. Missing executable bindings fail closed with `SKILL_BINDING_MISSING`.
4. **Full-timeline sampling & compositing:** Samples timeline boundaries from start/anticipation through impact/events to recovery/hold, builds real multi-layer RGBA composites from package-local PNG atlases, and verifies:
   - Event crossings at `0.5x`, `1x`, and `2x` playback speeds (visual cues only; no duplicate triggers on one-shot events).
   - Non-loop/hold behavior (e.g., `defeat` holds on final frame) and clean replay reset.
5. **Preview rendering:** `character-pixel factory render-runtime-previews <runtime_zip_or_dir> -o <dir> [--max-opaque-key-ratio R] [--json]` renders full-timeline GIFs (body-only, effect-only, composite, plus Boss `phase_1 -> transition -> phase_2` sequence) strictly from the extracted runtime package with a SHA-256 ledger.

---

## 3. Per-Phase Skill Clip Resolution (Zero Phase 1 Fallback)

- **Dedicated skill body clips preserved:** Runtime export sanitization must never overwrite a skill's dedicated `clip_refs.body_clip_ref` (`body_clip_qa_path`, `body_clip_source_path`, `body_clip_grid`) or explicit `phase_body_clips` / `phase_clip_map` entries with `character/manifest.json#<body_state>`.
- **Non-base phases (`phase_2+`):** A skill active in `phase_2` (or any non-base phase) must resolve its body clip from either:
  1. `phase_body_clips[phase_id]` / `phase_clip_map[phase_id]`, or
  2. that phase's own normalized `combat_clips[body_state]`.
  Silently falling back to `phase_1` or the base `character/manifest.json` body clip is forbidden and fails closed with `PHASE_FALLBACK_TO_PHASE1` / `PHASE_SKILL_CLIP_MISSING`.
- **Starting base phase (`order == 0` or `phase_id == "phase_1"`):** Has no preceding phase to transition from, so it reaches `PHASE_RUNTIME_VERIFIED` with its own normalized `appearance` and all 6 normalized `combat_clips` without requiring a `transition_animation_ref`. Non-base phases (`phase_2+`) still strictly require normalized `appearance` + `transition` + all 6 combat clips (`idle`, `attack`, `cast`, `ultimate`, `hit`, `defeat`).

---

## 4. Dedicated Skill Body Sheet Normalization

Dedicated skill body sprite sheets (e.g., a custom melee slash sheet distinct from the character's default `attack` state) are normalized to transparent RGBA PNG atlases using the same strict chroma-key, de-spill, roundtrip SHA-256, and `normalization_qa.json` checks as VFX and phase sheets:

- **CLI:** `character-pixel factory skill normalize <char_id> --skill-id <sid> --source <rel> --grid ROWSxCOLS [--projects-root P] [--fps N] [--phase-id <pid>] [--key-color HEX] [--loop] [--hold] [--json]`
- **UI HTTP API:** `POST /api/projects/<id>/skills/normalize` (body: `skill_id`, optional `source_path`, `grid`, `fps`, `phase_id`, `key_color`, `loop`, `hold`; delegates to `factory.normalize_skill_body_sheet` with `ImportError`-only fallback; returns HTTP `422` when `ok: false`).

---

## 5. Expected / Rendered Coverage Ledger

Both `factory verify-runtime --json` and `POST /api/projects/<id>/export/verify-runtime` expose these coverage fields, and the local Factory UI displays them in the **Build & Export -> Runtime Playback Coverage** panel:

| Field | Type | Description |
| --- | --- | --- |
| `skills_expected` | `int` | Total canonical skills required for this package. |
| `skills_rendered` | `int` | Skills successfully resolved and rendered from runtime assets. |
| `phase_variants_expected` | `int` | Total `(skill, phase)` variants required. |
| `phase_variants_rendered` | `int` | Variants successfully resolved and rendered without Phase 1 fallback. |
| `layers_expected` | `int` | Total body and VFX layers expected across all variants. |
| `layers_rendered` | `int` | Layers successfully loaded and composited from runtime PNG atlases. |
| `timeline_samples_expected` | `int` | Total timeline sample frames expected across all variants. |
| `timeline_samples_rendered` | `int` | Sample frames actually composited and verified. |
| `composites_checked` | `int` | Real multi-layer RGBA composites checked (`> 0` required whenever `skills_expected > 0`). |
| `events_checked` | `int` | Timeline event boundary crossings verified at `0.5x`/`1x`/`2x`. |
| `missing_or_skipped` | `list[str]` | Explicit list of any missing, unresolved, or skipped skill/phase/layer entries. |
| `per_skill_results` | `list[dict]` / `dict` | Per-skill breakdown including phase resolution and sample/event check status. |

---

## 6. Strict Blocker Codes (HTTP 422 / CLI Exit 1)

| Blocker Code | Meaning |
| --- | --- |
| `SKILL_PLAYBACK_EMPTY` | Runtime verification checked zero composites (`composites_checked == 0`) for a package expecting skills (`skills_expected > 0`). |
| `SKILL_BINDING_MISSING` | Skill declares `uses_vfx` or requires VFX but lacks executable `vfx_layers` (and is not explicitly marked `body_only_skill` / `vfx_applicable: false`). |
| `SKILL_COVERAGE_INCOMPLETE` | One or more expected skills, phase variants, or timeline samples were not rendered/verified. |
| `PHASE_SKILL_CLIP_MISSING` | Non-base boss phase skill lacks both an explicit `phase_body_clips[phase_id]` entry and a normalized phase combat clip for its `body_state`. |
| `PHASE_FALLBACK_TO_PHASE1` | Non-base boss phase skill attempted to fall back to `phase_1` or the base `character/manifest.json` body clip. |
| `RUNTIME_REF_UNRESOLVED` | A skill, VFX layer, or phase entry references an asset path that cannot be resolved inside the minimal runtime package. |

See also: [`BLOCKER_CODE_REGISTRY.md`](BLOCKER_CODE_REGISTRY.md), [`EXPORT_SCHEMA.md`](EXPORT_SCHEMA.md), [`CLI.md`](CLI.md), [`CP05_SKILL_CONTRACT.md`](CP05_SKILL_CONTRACT.md), [`CP05_BOSS_PHASE_CONTRACT.md`](CP05_BOSS_PHASE_CONTRACT.md).
