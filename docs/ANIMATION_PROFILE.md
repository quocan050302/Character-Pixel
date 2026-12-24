# Animation Profile & Planner

The CP-03 animation planner (`animation_plan.json`) is data-driven and maps a versioned target profile to per-state frame counts, grids, FPS, loop/hold flags, event markers, beat descriptions, and VFX layer flags.

## Supported Profiles
- **`apl_legacy_9state`:** 9 states, 63 frames total (`idle:6`, `run:6`, `attack:6`, `cast:8`, `ultimate:10`, `hit:3`, `defeat:6`, `victory:6`, `awaken:12`). Exact row order preserved; no fake aliasing.
- **`authoring_highres`:** High-resolution authoring cells (160 / 192 / 256 px) kept immutable.
- **`apl_a85_candidate`:** Candidate role-based sizes (standard 48, elite 64/80, boss 160); marked `BLOCKED_RUNTIME_CONTRACT` where downstream runtime lacks native role states.
- **Custom role profiles:** Supports additional role states such as `shield`, `telegraph`, `skill`, and `phase`.

## Grid Layouts
Standard sprite sheet grids supported by the planner:
- `1x3` (3 frames)
- `2x3` (6 frames)
- `2x4` (8 frames)
- `2x5` (10 frames)
- `3x4` (12 frames)

## VFX Ownership Flag
Each state carries a VFX layer flag. When VFX are baked into a character sheet in a way that shrinks or obscures the body silhouette, the factory flags `ART_REAUTHOR_VFX_REQUIRED` instead of destructively overwriting approved artwork.
