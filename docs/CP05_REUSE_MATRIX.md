# CP-05 Reuse Matrix

Classification of every module and component relative to the `b88294e` (payload `14392d4`) baseline:
- **KEEP**: preserve intact; no behavior change needed.
- **EXTEND**: add backward-compatible subcommands, routes, UI views, schemas, or helpers.
- **FIX**: correct a known CP-04 defect or harden executor honesty.
- **ADD**: introduce a new CP-05 module, contract doc, or CI verification step.

| Path / Component | Status | CP-05 Responsibility |
| --- | --- | --- |
| `src/character_pixel/config.py` | KEEP | Hashing, path helpers, config loading |
| `src/character_pixel/registry.py` | KEEP | Character/profile lookup |
| `src/character_pixel/pipeline/*` | KEEP | Deterministic chroma-key, slicing, normalization, atlas packing, preview export, validate, profiles, diff_report |
| `src/character_pixel/exporters/*` | KEEP | Legacy 9-state generic and Roblox bundle exporters |
| `src/character_pixel/integrations/apl/*` | KEEP | Out of CP-05 scope; do not modify |
| `src/character_pixel/providers/*` | KEEP | Provider/receipt contracts and honest status codes |
| `src/character_pixel/factory/security.py` | KEEP | Safe IDs, path confinement, symlink/ADS/reserved-name guards |
| `src/character_pixel/factory/identity.py` | KEEP | Canonical identity locking and revision hashing |
| `src/character_pixel/factory/roles.py` | KEEP | Role presets and chroma-key advisories |
| `src/character_pixel/factory/qc_repair.py` | KEEP | Temporal/role-aware QC issue taxonomy |
| `src/character_pixel/factory/project.py` | KEEP | Project manifest and revision tracking |
| `src/character_pixel/factory/orchestrator.py` | KEEP / EXTEND | Job journal compatibility with namespaced entity jobs |
| `src/character_pixel/factory/worker.py` | FIX / EXTEND | Honest `WORKER_PROTOCOL_VALIDATED`, `AI_EXECUTOR_CONNECTED`, `WAITING_FOR_EXECUTOR` drain semantics, `entity_kind` job ID namespacing |
| `src/character_pixel/factory/planner.py` | FIX | Self-heal stale migrated `animation_plan.json` when verified raw sheets match `current_canonical_rev` |
| `src/character_pixel/factory/batch.py` | FIX | Skip self-healed `GENERATED` states without manual re-plan; still mark `STALE` on canonical rev bump |
| `src/character_pixel/factory/builder.py` | FIX / EXTEND | Include revision + hash + profile in preview cache key |
| `src/character_pixel/factory/skills.py` | ADD | Data-driven Skill Design Engine (`skill_set.json`, CRUD, tier counts, 9 categories, event markers, DAG validation) |
| `src/character_pixel/factory/vfx.py` | EXTEND | Integrate with first-class VFX components and `BODY_VFX_ENGINE_VALIDATED` vs `BODY_VFX_REAL_ART_VALIDATED` |
| `src/character_pixel/factory/vfx_components.py` | ADD | Independent VFX/projectile/trail/impact/telegraph registry, time-based composite sampler, debug geometry preview |
| `src/character_pixel/factory/phases.py` | ADD | Multi-phase Boss Factory (`phase_manifest.json`, active/common rosters, transition/appearance refs, DAG validation) |
| `src/character_pixel/factory/unified_export.py` | ADD | Standalone unified export package combining character + skills + VFX + phases with decoupled gates |
| `src/character_pixel/factory/portable.py` | EXTEND | Portable v2 bundles including `skills/`, `effects/`, `phases/`, backward-compatible with CP-04 |
| `src/character_pixel/cli.py` | EXTEND | Add `factory skill`, `factory vfx`, `factory phase`, `factory export-unified` subcommands |
| `schemas/skill_set.schema.json` | ADD | Skill set contract schema |
| `schemas/vfx_component.schema.json` | ADD | Independent VFX component contract schema |
| `schemas/boss_phase.schema.json` | ADD | Multi-phase boss manifest schema |
| `schemas/unified_export.schema.json` | ADD | Unified export package schema |
| `src/character_pixel/preview/server.py` | EXTEND | Add routes for skills, skill propose, vfx, phases, unified export; update capability banner flags (`AI_EXECUTOR_CONNECTED`, `WAITING_FOR_EXECUTOR`) |
| `src/character_pixel/preview/static/*` | EXTEND | Add 3 connected views (`view-skills`, `view-vfx`, `view-phases`), preserve all 7 existing views & security controls |
| `tests/integration/test_ui_server.py` | EXTEND | Verify new views, routes, capability flags, and preserved security controls |
| `scripts/ui_smoke.py` | EXTEND | Smoke-check 10 views, CP-05 routes, and honest capability flags |
| `scripts/compare_cross_os.py` | KEEP | Cross-OS decoded RGBA and canonical manifest parity |
| `.github/workflows/ci.yml` | EXTEND | Keep steps 1–11 + `compare-cross-os`; add step `[12/12]` CP-05 unified skill/VFX/phase/export/bundle verification |
| `docs/CP05_BASELINE_AUDIT.md`, `CP05_REUSE_MATRIX.md` | ADD | R0 audit and module classification |
| `docs/CP05_WORKER_EXECUTION_CONTRACT.md`, `CP05_SKILL_CONTRACT.md`, `CP05_VFX_COMPONENT_CONTRACT.md`, `CP05_BOSS_PHASE_CONTRACT.md`, `CP05_UNIFIED_EXPORT_CONTRACT.md` | ADD | R10 contracts |
| `docs/PROJECT_PORTABILITY.md`, `CLI.md`, `WINDOWS_HANDOFF.md`, `MACOS_SETUP.md`, `README.md`, `AGENTS.md` | EXTEND | Sync with exact CP-05 CLI/UI/CI commands |
