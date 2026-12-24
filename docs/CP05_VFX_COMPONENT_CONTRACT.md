# CP-05 VFX Component Contract

Independent visual effects (`src/character_pixel/factory/vfx_components.py`, `schemas/vfx_component.schema.json`) treat VFX, projectiles, trails, impacts, and telegraphs as first-class versioned components.

## 1. Storage Layout

Inside each project directory (`projects/<character_id>/`):
- `component_registry.json` — registry of all VFX components for the character.
- `effects/<effect_id>/<rev>/` — versioned per-effect sprites/metadata.

## 2. Component Kinds

- `vfx` — standalone aura, slash arc, cast circle, or burst
- `projectile` — traveling sprite with speed/arc metadata
- `trail` — afterimage or path ribbon
- `impact` — hit confirmation burst
- `telegraph` — geometry hint for ground/air danger zones

## 3. Engine vs Real-Art Honesty Gates

| Gate | Meaning |
| --- | --- |
| `BODY_VFX_ENGINE_VALIDATED` | Time-based composite sampler and metadata validation pass deterministically |
| `BODY_VFX_REAL_ART_VALIDATED` | Separate AI/authored VFX pixel sheets are present and verified on disk |

The two gates MUST NEVER be conflated. A passing synthetic or debug-geometry check cannot set `BODY_VFX_REAL_ART_VALIDATED=true`.

## 4. Telegraph Debug Geometry Preview

Supported telegraph shapes: `circle | cone | rect | line | ring`.
- Dimensions must be finite and non-negative.
- Rendered UI/debug overlays MUST be explicitly labelled as **metadata debug preview only — not AI art**.

## 5. Time-Based Body + VFX Composite Sampling

The composite sampler evaluates body and VFX tracks by elapsed time, supporting differing FPS, frame counts, and frame offsets without requiring matching array lengths.
