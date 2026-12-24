# CP-03 Reuse Matrix

Classification of every module and component relative to the `24c73e9` baseline:
- **REUSE**: keep intact as-is; no behavior change needed.
- **EXTEND**: add backward-compatible subcommands, routes, schemas, or helpers.
- **FIX**: harden existing behavior (e.g., honest two-mode handoff, CI step wiring).
- **NEW**: introduce new standalone factory module or documentation.

| Path / Component | Status | CP-03 Responsibility |
| --- | --- | --- |
| `src/character_pixel/config.py` | REUSE | Hashing, path helpers, config loading |
| `src/character_pixel/registry.py` | REUSE | Character/profile lookup |
| `src/character_pixel/pipeline/chroma_key.py` | REUSE | Solid chroma-key extraction |
| `src/character_pixel/pipeline/extract_frames.py` | REUSE | Grid slicing and frame extraction |
| `src/character_pixel/pipeline/normalize.py` | REUSE | Foot-anchor normalization and body-scale checks |
| `src/character_pixel/pipeline/atlas_pack.py` | REUSE | Deterministic atlas packing (1px gutter, <=1024x1024) |
| `src/character_pixel/pipeline/preview_export.py` | REUSE | GIF/contact-sheet/comparison exports |
| `src/character_pixel/pipeline/validate.py` | REUSE | Manifest/atlas/event validation |
| `src/character_pixel/pipeline/profiles.py` | REUSE | Versioned profile resolution |
| `src/character_pixel/pipeline/diff_report.py` | REUSE | Versioned pixel diff reporting |
| `src/character_pixel/exporters/generic.py` | REUSE | Generic bundle export |
| `src/character_pixel/exporters/roblox.py` | REUSE | Roblox bundle export |
| `src/character_pixel/integrations/apl/*` | REUSE | Out of CP-03 scope; keep untouched |
| `src/character_pixel/providers/base.py` | EXTEND | Add job/receipt types and honest status codes |
| `src/character_pixel/providers/manual_handoff.py` | EXTEND | Align with `offline_manual` receipt/hash verification |
| `src/character_pixel/providers/antigravity_adapter.py` | FIX | Upgrade from bare `ART_GENERATION_BLOCKED` to durable `agent_assisted` job request/receipt contract (`WAITING_FOR_AGENT`, `UNKNOWN_PROVIDER_RESULT`, bounded retry) |
| `src/character_pixel/cli.py` | EXTEND | Add `factory` subcommand group; keep existing CLI & `apl` 100% backward compatible |
| `src/character_pixel/preview/server.py` | EXTEND | Add factory project/job/review/batch API routes alongside existing `/api/*` |
| `src/character_pixel/preview/static/*` | EXTEND | 7-view dark-studio Character Factory UI |
| `src/character_pixel/factory/*` | NEW | `project.py`, `identity.py`, `planner.py`, `orchestrator.py`, `qc_repair.py`, `vfx.py`, `batch.py` |
| `schemas/*.schema.json` | EXTEND | Factory job/receipt/project/identity schemas as needed |
| `scripts/ui_smoke.py` | EXTEND | Cover factory UI routes and state persistence |
| `scripts/compare_cross_os.py` | REUSE | Cross-OS decoded RGBA and canonical manifest parity |
| `.github/workflows/ci.yml` | EXTEND | Keep 9 existing steps + `compare-cross-os`; add step `[10/10]` factory E2E & batch/resume smoke |
| `docs/CP03_BASELINE_AUDIT.md`, `REUSE_MATRIX.md`, `FACTORY_CONTRACT.md` | NEW | R0 audit and standalone factory contract |
| `docs/FACTORY_WORKFLOW.md`, `GENERATION_PROVIDER.md`, `IDENTITY_LOCK.md`, `ANIMATION_PROFILE.md`, `BATCH_RESUME.md`, `ANTIGRAVITY_FACTORY_SKILL.md` | NEW | R10 guides and repo-local Antigravity orchestration guide |
| `docs/PROJECT_CONTRACT.md`, `QUALITY_GATES.md`, `CLI.md`, `WINDOWS_HANDOFF.md`, `MACOS_SETUP.md`, `README.md`, `AGENTS.md` | EXTEND | Sync with final CP-03 CLI/UI/CI commands |
