# CP-05 Skill Contract

The Skill Design Engine (`src/character_pixel/factory/skills.py`, `schemas/skill_set.schema.json`) manages data-driven combat/utility skills independently of the legacy 9-state animation contract (`idle`, `run`, `attack`, `cast`, `ultimate`, `hit`, `defeat`, `victory`, `awaken`).

## 1. Storage Layout

Inside each project directory (`projects/<character_id>/`):
- `skill_set.json` — canonical ordered list of skills for the character.
- `skills/<skill_id>/<rev>/` — versioned per-skill assets and metadata snapshots.

All paths are relative POSIX paths; no absolute local paths or timestamps are embedded.

## 2. Configurable Tier Proposal & Categories

`propose_skill_set(root, id, *, tier, role, element, weapon)` supports:
- **Tiers:** `standard`, `elite`, `mini_boss`, `boss`, `raid_boss`
- **9 Categories:** `melee`, `ranged`, `magic`, `buff`, `support`, `area_burst`, `summon`, `dash`, `transformation`

## 3. Required Skill Fields

- `skill_id` (ASCII `snake_case`, validated safe ID)
- `revision` (`rev_NNN`)
- `canonical_rev_hash` (linked canonical identity revision/hash)
- `category` (one of the 9 categories)
- `phase_ids` (optional list of linked boss phase IDs)
- `timing` (`windup_frames`, `active_frames`, `recovery_frames`, `fps`)
- `clip_refs` (animation clip references)
- `event_markers` (0-based frame indices, multi-hit distinct markers, validated for 0.25x / 1x / 2x playback crossing)
- `anchors`, `telegraph` (debug preview hint), `projectile` (speed/arc hint), `vfx_layers`
- `gameplay_hints` (optional, strictly non-authoritative metadata)

## 4. Validation & Safety

- Full DAG/reference validation rejects unknown `skill_id` references, duplicate IDs, and invalid safe IDs.
- Existing 9-state generic and Roblox exports remain 100% unchanged.
