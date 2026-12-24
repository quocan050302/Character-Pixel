# CP-03 Baseline Audit

**Baseline commit:** `24c73e9eaadbe649d4470b97af63eb1dffba8416` (`chore(closeout): add CI APL dry-run, smoke --allow-overwrite, R7 docs sync, and hygiene fix`, 150 tracked files on `master`)
**Baseline test status:** `71 passed, 0 failed` (`pytest -q --tb=short`, verified by `@critic-cp03`).
**Repository visibility:** `PUBLIC` (`quocan050302/Character-Pixel`, unauth HTTP 200). External `Anime-Pixel-Legend` is `PRIVATE` (unauth HTTP 404).
**Baseline asset check:** 49/49 asset files match prior CP-02 hashes byte-for-byte; hygiene scan found 0 secrets and 0 local home paths.
**Governance gate:** `HOLD_OWNER_IP=true` on external private game IP (`Anime-Pixel-Legend`). Zero private game code, private UI lock screenshots, secrets, or local user home paths may enter this repository.

## 1. Existing Inventory (Baseline `24c73e9`)

### Core Python Modules (`src/character_pixel/`)
- Entry/CLI: `__init__.py`, `__main__.py`, `cli.py`, `config.py`, `registry.py`
- Pipeline: `chroma_key.py`, `extract_frames.py`, `normalize.py`, `atlas_pack.py`, `preview_export.py`, `validate.py`, `profiles.py`, `diff_report.py`
- Exporters: `generic.py`, `roblox.py`
- Providers: `base.py`, `manual_handoff.py`, `antigravity_adapter.py`
- Preview UI: `preview/server.py`, `preview/static/index.html`, `preview/static/app.js`, `preview/static/style.css`
- APL Bridge (out of CP-03 scope; do not modify): `integrations/apl/{applier,contract,packer,patches,planner,security}.py`

### Configs & Schemas
- `configs/gate_warden.json`
- `configs/profiles/{authoring_highres,apl_legacy_9state,apl_a85_candidate}.json`
- `configs/prompts/gate_warden_9states.md`
- `schemas/{manifest.schema.json,manifest.v2.schema.json,profile.schema.json}`

### Scripts & CI
- `scripts/{setup.ps1,setup.sh,smoke.ps1,smoke.sh,ui_smoke.py,compare_cross_os.py}`
- `.github/workflows/ci.yml` (9 steps + `compare-cross-os` across Windows/macOS x Python 3.11/3.12)

### Assets & Test Suite
- `assets/` holds the committed `gate_warden` sample (9 states / 63 real frames / 3 atlas pages), plus canonical/raw/reference fixtures for `obsidian_regent` and `shrine_guard`.
- `tests/` contains:
  - Unit: `test_chroma_key.py`, `test_extract_and_normalize.py`, `test_atlas_and_validate.py`, `test_event_timeline_and_security.py`
  - Golden: `test_poc03_golden.py`
  - Integration: `test_pipeline_and_exporters.py`, `test_ui_server.py`, `test_cross_platform_ops.py`, `test_apl_bridge.py`
  - Synthetic fixture: `tests/fixtures/apl_contract_synthetic/`

## 2. Upstream Skill Provenance & Rights Check (Read-Only)

- **Referenced upstream concepts:** `jay6697117/agent-sprite-forge-codex-skill` and the external `generate2dsprite` workflow.
- **Policy:** Do **not** vendor unauthorized upstream source code or overwrite the owner's global Antigravity skills.
- **CP-03 approach:** Document a repo-local, standalone Antigravity orchestration guide at `docs/ANTIGRAVITY_FACTORY_SKILL.md` that uses only this repository's deterministic job request/receipt JSON contract. The offline CLI and test suite work completely without installing any external AI skill.

## 3. Root Gap Identified

In baseline `24c73e9`, `src/character_pixel/providers/antigravity_adapter.py` is strictly a manual fail-closed handoff:
- `is_available()` returns `False` (accurate for standalone Python).
- `request_sheet()` either verifies an existing file or returns `ART_GENERATION_BLOCKED` with no durable job journal, no receipt schema, no retry state machine, no canonical revision staleness tracking, and no batch/resume orchestration.

**CP-03 Goal:** Upgrade this into an **honest two-mode standalone Character Generation Factory**:
- `agent_assisted`: writes deterministic job request JSON (`WAITING_FOR_AGENT`) with exact Antigravity dispatch instructions, records an atomic journal before dispatch, verifies generated outputs via SHA-256 receipt JSON, handles ambiguous crashes as `UNKNOWN_PROVIDER_RESULT`, and never fakes `is_available()=True`.
- `offline_manual`: verifies manually supplied sheets and hashes, then runs deterministic build/validate/export offline.
