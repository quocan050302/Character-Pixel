# CP-05 Baseline Audit

**Baseline commit:** `b88294e` (`docs(cp04): update CURRENT_STATE and NEXT_AGENT for CP-04 handoff`)
**Tested payload commit:** `14392d4` (`Merge swarm-ui-ci-docs-ad0594e1 (CP-04 UI/docs/CI)`)
**Baseline test status:** `128 passed, 2 skipped, 0 failed` (CP-04 final verified state)
**CP-04 CI run:** `51502050083` — **5/5 SUCCESS** (Windows & macOS Python 3.11/3.12 matrix + `compare-cross-os`)
**Repository visibility:** `PUBLIC` (`quocan050302/Character-Pixel`). External `Anime-Pixel-Legend` is `PRIVATE` and untouched.

## 1. Privacy & IP Boundary (P0)

- **Public repo (`Character-Pixel`):** Contains only generic/synthetic test fixtures, approved sample asset (`gate_warden`), deterministic pipeline/factory code, schemas, UI, and documentation.
- **Private art boundary:** Raw AI-generated art for additional characters (`shrine_guard`, `obsidian_regent`, `lantern_archer`), private game source code, UI lock screenshots, secrets, `.env` files, and local user home paths MUST NEVER be committed to `Character-Pixel`.
- **Workspace hygiene:** All CP-05 art ops, private inputs, generated sheets, and acceptance evidence live strictly under gitignored `outputs/CHARACTER-PIXEL-05/`.
- **Zero game repo writes:** `Anime-Pixel-Legend` remains strictly read-only.

## 2. CP-04 Post-Mortem & Resolved Findings

1. **5/5 HTTP 503 Image Provider Outage:** During CP-04 execution, `gemini-nano-banana-3` experienced a 5/5 HTTP 503 outage, leaving the 4 targeted R6 repairs (`shrine_guard/run`, `obsidian_regent/defeat`, `obsidian_regent/awaken`, `obsidian_regent/victory`) and 10 fresh `lantern_archer` jobs queued/incomplete. CP-04 truthfully closed as `PARTIAL_READY_WITH_BLOCKERS`.
2. **Review ZIP Manifest Coverage Fix:** CP-04 uncovered and fixed review ZIP manifest coverage so every archive member is accurately listed and verified via out-of-band SHA-256.
3. **Worker Executor Honesty:** `worker.py` must clearly distinguish `WORKER_PROTOCOL_VALIDATED=True` from `AI_EXECUTOR_CONNECTED` (False unless a live handler is attached) and return `status="WAITING_FOR_EXECUTOR"`, `processed=0` when `worker_drain(handler=None)` is invoked.
4. **Stale-Plan Self-Heal (CP-04 P2):** Migrated `animation_plan.json` files must self-heal when verified raw sheets already match `current_canonical_rev` (skipping redundant dispatches as `GENERATED`, while still marking `STALE` on canonical rev bumps). Preview cache keys must include revision + hash + profile.

## 3. Module Inventory at Baseline `b88294e`

- **CLI & core:** `__init__.py`, `__main__.py`, `cli.py`, `config.py`, `registry.py`
- **Pipeline:** `chroma_key.py`, `extract_frames.py`, `normalize.py`, `atlas_pack.py`, `preview_export.py`, `validate.py`, `profiles.py`, `diff_report.py`
- **Exporters:** `generic.py`, `roblox.py`
- **Factory (CP-04):** `project.py`, `identity.py`, `planner.py`, `orchestrator.py`, `qc_repair.py`, `vfx.py`, `builder.py`, `batch.py`, `security.py`, `worker.py`, `roles.py`, `portable.py`
- **Providers:** `base.py`, `manual_handoff.py`, `antigravity_adapter.py`
- **Factory UI:** `preview/server.py`, `preview/static/{index.html,app.js,style.css}` (7 views, pure-stdlib loopback server)
- **APL Bridge (out of CP-05 scope; do not modify):** `integrations/apl/{applier,contract,packer,patches,planner,security}.py`
- **Scripts & CI:** `scripts/{setup.ps1,setup.sh,smoke.ps1,smoke.sh,ui_smoke.py,compare_cross_os.py}`, `.github/workflows/ci.yml` (11 steps + `compare-cross-os`)

## 4. CP-05 Objectives (R0–R10)

1. **R1 Worker Executor Honesty + Stale-Plan Self-Heal:** Explicit `WORKER_PROTOCOL_VALIDATED`, `AI_EXECUTOR_CONNECTED`, `WAITING_FOR_EXECUTOR` semantics; `entity_kind` namespacing in `compute_job_id`; self-healing stale migrated plans.
2. **R3+R4 Skill Design Engine:** Data-driven `skill_set.json` + `skills/<skill_id>/<rev>/` with configurable tier counts (`standard`, `elite`, `mini_boss`, `boss`, `raid_boss`), 9 categories, event markers, telegraph/projectile hints, and DAG/ref validation without altering the legacy 9-state contract.
3. **R5+R6 Independent VFX/Projectile/Telegraph/Impact Components:** First-class `effects/<effect_id>/<rev>/` + `component_registry.json`, separating `BODY_VFX_ENGINE_VALIDATED` from `BODY_VFX_REAL_ART_VALIDATED`, time-based composite sampler, and finite non-negative telegraph geometry debug previews.
4. **R7 Multi-Phase Boss Factory:** `phase_manifest.json` + `phases/<phase_id>/<rev>/` with active/common skill rosters, transition refs, phase appearance refs, and cycle/ref/staleness validation.
5. **R8 Unified Factory UI:** Keep all 7 views and security controls; add 3 connected views (`view-skills`, `view-vfx`, `view-phases`), backend routes, and honest `AI_EXECUTOR_CONNECTED` / `WAITING_FOR_EXECUTOR` capability banner.
6. **R9 Unified Export & Portable v2:** Standalone unified export package combining character + skills + VFX + boss phases with decoupled gates (`game_integration_ready=False`), plus backward-compatible Portable v2 bundles.
7. **R10 Docs & CI:** Contract docs, updated CLI/portability/handoff guides, and CI step `[12/12]` verifying skill -> VFX -> phase -> export-unified -> bundle export/verify on Windows & macOS.
