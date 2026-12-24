# Character-Pixel Repository Governance

Follow these rules on every code, asset, manifest, script, or doc change.

## Canonical Contracts
- Pipeline, CLI, 9-state animation, atlas, and manifest contract: [`docs/PROJECT_CONTRACT.md`](docs/PROJECT_CONTRACT.md)
- Versioned target profiles: [`docs/PROFILE_MATRIX.md`](docs/PROFILE_MATRIX.md) (`configs/profiles/*.json`, `schemas/profile.schema.json`)
- Downstream adapter bridge: [`docs/APL_BRIDGE.md`](docs/APL_BRIDGE.md)
- Standalone Character Generation Factory (CP-03/CP-04/CP-05/CP-05.1/CP-05.2/CP-05.2.1/CP-05.2.2): [`docs/FACTORY_CONTRACT.md`](docs/FACTORY_CONTRACT.md), [`docs/CP03_BASELINE_AUDIT.md`](docs/CP03_BASELINE_AUDIT.md), [`docs/REUSE_MATRIX.md`](docs/REUSE_MATRIX.md), [`docs/ANTIGRAVITY_FACTORY_SKILL.md`](docs/ANTIGRAVITY_FACTORY_SKILL.md), [`docs/CP04_BASELINE_AUDIT.md`](docs/CP04_BASELINE_AUDIT.md), [`docs/CP04_REUSE_MATRIX.md`](docs/CP04_REUSE_MATRIX.md), [`docs/CP04_AUTOMATION_CONTRACT.md`](docs/CP04_AUTOMATION_CONTRACT.md), [`docs/CP04_ART_QC_CONTRACT.md`](docs/CP04_ART_QC_CONTRACT.md), [`docs/CP05_BASELINE_AUDIT.md`](docs/CP05_BASELINE_AUDIT.md), [`docs/CP05_REUSE_MATRIX.md`](docs/CP05_REUSE_MATRIX.md), [`docs/CP05_WORKER_EXECUTION_CONTRACT.md`](docs/CP05_WORKER_EXECUTION_CONTRACT.md), [`docs/CP05_SKILL_CONTRACT.md`](docs/CP05_SKILL_CONTRACT.md), [`docs/CP05_VFX_COMPONENT_CONTRACT.md`](docs/CP05_VFX_COMPONENT_CONTRACT.md), [`docs/CP05_BOSS_PHASE_CONTRACT.md`](docs/CP05_BOSS_PHASE_CONTRACT.md), [`docs/CP05_UNIFIED_EXPORT_CONTRACT.md`](docs/CP05_UNIFIED_EXPORT_CONTRACT.md), [`docs/EXPORT_SCHEMA.md`](docs/EXPORT_SCHEMA.md), [`docs/RUNTIME_PLAYBACK_GATE.md`](docs/RUNTIME_PLAYBACK_GATE.md), [`docs/TIMELINE_CONTRACT.md`](docs/TIMELINE_CONTRACT.md), [`docs/VFX_ANCHOR_CONTRACT.md`](docs/VFX_ANCHOR_CONTRACT.md), [`docs/BLOCKER_CODE_REGISTRY.md`](docs/BLOCKER_CODE_REGISTRY.md), [`docs/APL_IMPORT_CONTRACT.md`](docs/APL_IMPORT_CONTRACT.md), [`docs/PROJECT_PORTABILITY.md`](docs/PROJECT_PORTABILITY.md)
- Live project status (if present): `CURRENT_STATE.json`
- Manifest validation schemas: [`schemas/manifest.schema.json`](schemas/manifest.schema.json), [`schemas/manifest.v2.schema.json`](schemas/manifest.v2.schema.json)
- Provenance & licensing records: `docs/PROVENANCE.md`, `THIRD_PARTY_NOTICES.md`, `LICENSE`

## Non-Negotiable Rules
1. **Canonical identity lock:** Never alter a character's silhouette, armor motifs, color palette, weapon design, or distinctive accessories during processing, slicing, or export.
2. **Pixel quality:** Preserve crisp nearest-neighbor pixel edges and clean alpha cutouts. Never apply lossy re-compression or blurred resampling to sprite frames or atlas pages.
3. **Offline-first:** All core CLI commands (`doctor`, `init`, `import-reference`, `import-sheet`, `build`, `validate`, `preview`, `export`, `demo`) MUST run locally on CPU with zero network calls, zero API keys, zero CUDA, zero Homebrew, and zero native compiler prerequisites.
4. **Zero game repo writes:** Never write to, commit to, push to, or modify git state in any external game repository (including Anime-Pixel-Legend). Keep outputs inside this repo's `outputs/` directory.
5. **Cross-platform gate (macOS + Windows):** Scripts, paths, and manifests must work on both macOS (`scripts/setup.sh`, `scripts/smoke.sh`) and Windows PowerShell (`scripts/setup.ps1`, `scripts/smoke.ps1`). Use relative POSIX paths in manifests and JSON configs.
6. **Determinism:** Output manifests and atlas packs must be byte-deterministic for identical inputs. Do not embed timestamps, machine hostnames, or absolute local paths in manifests.
7. **Provenance & licensing:** Every asset must have recorded provenance and license status in `docs/PROVENANCE.md` / `manifests/source_inventory.json`. Never vendor private game source code, UI lock screenshots, or unlicensed assets.
8. **No secrets or personal paths:** Never commit `.env`, API keys, tokens, `.venv/`, `__pycache__/`, `.DS_Store`, `Thumbs.db`, local file URI links, or local user home directory paths.
