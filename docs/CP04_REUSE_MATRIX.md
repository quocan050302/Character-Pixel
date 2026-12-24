# CP-04 Reuse Matrix

Classification of every module and component relative to the `d9f8bb1` (payload `a7eca84`) baseline:
- **KEEP**: preserve intact; no behavior change needed.
- **EXTEND**: add backward-compatible subcommands, routes, UI controls, schemas, or helpers.
- **FIX**: correct a known CP-03 defect or harden fail-closed behavior.
- **ADD**: introduce a new CP-04 module, contract doc, or CI verification step.

| Path / Component | Status | CP-04 Responsibility |
| --- | --- | --- |
| `src/character_pixel/config.py` | KEEP | Hashing, path helpers, config loading |
| `src/character_pixel/registry.py` | KEEP | Character/profile lookup |
| `src/character_pixel/pipeline/*` | KEEP | Deterministic chroma-key, slicing, normalization, atlas packing, preview export, validate, profiles, diff_report |
| `src/character_pixel/exporters/*` | KEEP | Generic and Roblox bundle exporters |
| `src/character_pixel/integrations/apl/*` | KEEP | Out of CP-04 scope; do not modify |
| `src/character_pixel/providers/base.py` | KEEP / EXTEND | Shared provider/receipt types and honest status codes |
| `src/character_pixel/providers/manual_handoff.py` | KEEP | Offline manual receipt/hash verification |
| `src/character_pixel/providers/antigravity_adapter.py` | EXTEND | Align dispatch/receipt checks with automated worker queue bridge |
| `src/character_pixel/factory/security.py` | KEEP / EXTEND | Safe IDs, path confinement, symlink/ADS/reserved-name guards |
| `src/character_pixel/factory/identity.py` | KEEP | Canonical identity locking and revision hashing |
| `src/character_pixel/factory/orchestrator.py` | KEEP / EXTEND | Job journal & state coordination with worker protocol |
| `src/character_pixel/factory/worker.py` | ADD | Automated agent worker protocol, atomic claim/lease, reconcile, retry backoff, dry-run (R1) |
| `src/character_pixel/factory/roles.py` | ADD | Data-driven role presets (`tank_shield`, `melee`, `ranged_archer`, `mage`, `floating_support`, `boss`) & key-color advisory (R2) |
| `src/character_pixel/factory/qc_repair.py` | EXTEND | Explicit issue taxonomy, temporal analysis, role-aware rules, versioned QC schema (R3) |
| `src/character_pixel/factory/project.py` | FIX | Fix `migrate_legacy_config` canonical/raw revision state tracking (R4) |
| `src/character_pixel/factory/planner.py` | FIX / EXTEND | Mark verified sheets `GENERATED` matching `current_canonical_rev` (`STALE` on bump) & integrate role presets (R2/R4) |
| `src/character_pixel/factory/batch.py` | FIX | Skip already-`GENERATED` states during batch dispatch (R4) |
| `src/character_pixel/factory/vfx.py` | EXTEND | Per-frame `body_only` / `vfx_only` / `composite` metadata, composite sync, honest `ART_REAUTHOR_REQUIRED` (R5) |
| `src/character_pixel/factory/builder.py` | EXTEND | Layer metadata emission and atlas decoded-RGBA roundtrip verification (R5) |
| `src/character_pixel/factory/portable.py` | ADD | Self-contained versioned `.zip` portable project bundle export/import/verify (R9) |
| `src/character_pixel/cli.py` | EXTEND | Add `factory worker *` and `factory bundle *` subcommands while preserving all existing commands |
| `schemas/*.schema.json` | EXTEND | Worker protocol, QC report, and portable bundle schemas |
| `src/character_pixel/preview/server.py` | EXTEND | Capability banner metadata, worker queue/lease/reconcile endpoints, role preset exposure, preview layer mode support, portable bundle export/import endpoints (R7) |
| `src/character_pixel/preview/static/*` | EXTEND | Capability banner, worker queue & reconcile panel, role preset selector, body-only/VFX-only/composite toggle, bundle export/import UI (R7) |
| `scripts/ui_smoke.py` | EXTEND | Verify capability banner, worker/role/bundle routes, security controls (403 traversal/origin) |
| `scripts/compare_cross_os.py` | KEEP | Cross-OS decoded RGBA and canonical manifest parity |
| `.github/workflows/ci.yml` | EXTEND | Keep steps `[1/10]..[10/10]` + `compare-cross-os`; add `[11/11]` portable bundle export -> clean-dir import (with spaces in path) -> offline verify/rebuild |
| `docs/CP04_BASELINE_AUDIT.md`, `CP04_REUSE_MATRIX.md` | ADD | R0 audit and module classification |
| `docs/CP04_AUTOMATION_CONTRACT.md`, `CP04_ART_QC_CONTRACT.md`, `PROJECT_PORTABILITY.md` | ADD | R10 contracts for automation worker, art QC taxonomy/layers, and portable bundles |
| `docs/WINDOWS_HANDOFF.md`, `MACOS_SETUP.md`, `CLI.md`, `ANTIGRAVITY_FACTORY_SKILL.md`, `README.md`, `AGENTS.md` | EXTEND | Sync with exact CP-04 CLI/UI/CI commands |
