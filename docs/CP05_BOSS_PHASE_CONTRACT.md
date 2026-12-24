# CP-05 Boss Phase Contract

The Multi-Phase Boss Factory (`src/character_pixel/factory/phases.py`, `schemas/boss_phase.schema.json`) models boss state transitions, skill rosters, and appearance shifts without modifying downstream game repositories.

## 1. Storage Layout

Inside each project directory (`projects/<character_id>/`):
- `phase_manifest.json` — ordered boss phase graph and references.
- `phases/<phase_id>/<rev>/` — versioned per-phase metadata and optional appearance references.

## 2. Phase Schema Fields

- `phase_id` (ASCII `snake_case`, safe ID)
- `version` (`rev_NNN`)
- `display_name`
- `canonical_rev_hash` (linked canonical identity revision/hash)
- `active_skill_ids` (skills unlocked/active in this phase)
- `common_skill_ids` (shared baseline skills across phases)
- `transition_animation_ref` (e.g., `awaken`)
- `transition_vfx_ref` (component registry reference)
- `phase_appearance_ref` (canonical revision/appearance reference)
- `next_phase_id` (optional directed edge to next phase)
- `trigger_hint` (descriptive, strictly non-authoritative metadata such as HP threshold note)

## 3. Validation Rules

- **DAG / Cycle check:** Rejects cycles along `next_phase_id` transitions.
- **Reference check:** Validates `active_skill_ids` / `common_skill_ids` against `skill_set.json` and `transition_vfx_ref` against `component_registry.json`.
- **Staleness check:** Flags phases whose `canonical_rev_hash` lags the project's current canonical revision.
