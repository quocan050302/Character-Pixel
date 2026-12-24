# CP-04 Baseline Audit

**Baseline commit:** `d9f8bb1dd91c0065bb7b4820bcb29939476c0599` (`docs(cp03): update CURRENT_STATE and NEXT_AGENT for R10 handoff`)
**Tested payload commit:** `a7eca84` (`fix(factory): include raw_rev in job_id, count attempts across revisions, block collisions`)
**Baseline test status:** `112 passed, 1 skipped, 0 failed` (clean-clone verified at `d9f8bb1`)
**CP-03 CI run:** `51493180072` — 3/4 matrix jobs green (`windows-latest / Python 3.12`, `windows-latest / Python 3.11`, `macos-latest / Python 3.11`); `macos-latest / Python 3.12` cancelled/queued on GitHub runner capacity, so `compare-cross-os` did not run and tag `v0.2.0-rc.1` was held.
**Repository visibility:** `PUBLIC` (`quocan050302/Character-Pixel`). External `Anime-Pixel-Legend` is `PRIVATE` and untouched.

## 1. Privacy & IP Boundary (P0)

- **Public repo (`Character-Pixel`):** Contains only generic/synthetic test fixtures, approved sample asset (`gate_warden`), deterministic pipeline/factory code, schemas, UI, and documentation.
- **Private art boundary:** Raw AI-generated art for additional characters (`shrine_guard`, `obsidian_regent`, `lantern_archer`), private game source code, UI lock screenshots, secrets, `.env` files, and local user home paths MUST NEVER be committed to `Character-Pixel`.
- **Workspace hygiene:** All CP-04 art repair ops, private inputs, generated sheets, and acceptance evidence live strictly under gitignored `outputs/CHARACTER-PIXEL-04/`.
- **Zero game repo writes:** `Anime-Pixel-Legend` remains strictly read-only.

## 2. Module Inventory at Baseline `d9f8bb1`

- **CLI & core:** `__init__.py`, `__main__.py`, `cli.py`, `config.py`, `registry.py`
- **Pipeline:** `chroma_key.py`, `extract_frames.py`, `normalize.py`, `atlas_pack.py`, `preview_export.py`, `validate.py`, `profiles.py`, `diff_report.py`
- **Exporters:** `generic.py`, `roblox.py`
- **Factory (CP-03):** `project.py`, `identity.py`, `planner.py`, `orchestrator.py`, `qc_repair.py`, `vfx.py`, `builder.py`, `batch.py`, `security.py`
- **Providers:** `base.py`, `manual_handoff.py`, `antigravity_adapter.py`
- **Factory UI:** `preview/server.py`, `preview/static/{index.html,app.js,style.css}` (7 views, pure-stdlib loopback server)
- **APL Bridge (out of CP-04 scope; do not modify):** `integrations/apl/{applier,contract,packer,patches,planner,security}.py`
- **Scripts & CI:** `scripts/{setup.ps1,setup.sh,smoke.ps1,smoke.sh,ui_smoke.py,compare_cross_os.py}`, `.github/workflows/ci.yml` (10 steps + `compare-cross-os`)

## 3. Known CP-03 Gaps & Bugs Addressed in CP-04

1. **No automated worker lease/queue protocol (R1):** CP-03 emits `WAITING_FOR_AGENT` job JSONs, but lacks a cross-OS atomic claim/lease/reconcile/drain worker state machine (`OFFLINE_BUILD_AVAILABLE=True`, `AGENT_AUTOMATED_AVAILABLE=True`, `DIRECT_AI_EXECUTION_AVAILABLE=False`).
2. **No data-driven role presets (R2):** Choreography cues, anchor modes (`ground` vs `hover_body`), VFX guidance, and palette-safe key-color warnings are not formalized per role (`tank_shield`, `melee`, `ranged_archer`, `mage`, `floating_support`, `boss`).
3. **Limited temporal/role-aware QC (R3):** Lacks explicit issue taxonomy, loop seam diff, near-duplicate/row-repeat detection, horizontal facing consistency heuristic, defeat final-hold check, and role-aware height/anchor exemptions.
4. **`migrate_legacy_config -> create_animation_plan` P2 bug (R4):** When `create_animation_plan` runs after `migrate_legacy_config` (or when `revisions.raw` already contains verified sheets matching `current_canonical_rev`), those states are not marked `GENERATED`, causing `batch` to dispatch redundant `WAITING_FOR_AGENT` jobs instead of skipping them (while still needing `STALE` on canonical rev bumps).
5. **Body/VFX layer metadata & atlas roundtrip verification (R5):** Per-frame `body_only` / `vfx_only` / `composite` metadata, composite sync checks, honest `ART_REAUTHOR_REQUIRED` reporting, and decoded-RGBA atlas roundtrip tests need completion.
6. **Known CP-03 art defects (R6):** Targeted repairs required for `shrine_guard/run` rev_002, `obsidian_regent/defeat` rev_002, `obsidian_regent/awaken` rev_002, and `obsidian_regent/victory` rev_002 (executed under gitignored `outputs/CHARACTER-PIXEL-04/`).
7. **Fresh 4th character validation (R7):** Prepare and ingest `lantern_archer` (`ranged_archer`, 160x160, full `apl_legacy_9state` 63 frames) under gitignored `outputs/CHARACTER-PIXEL-04/`.
8. **Factory UI completion (R7):** Add honest capability banner, worker queue/lease & reconcile controls, role preset selector, body-only/VFX-only/composite preview mode toggle, and portable bundle export/import routes while preserving all 7 views and security controls.
9. **Portable project bundles & CI portability step (R9/R10):** Need self-contained, fail-closed `.zip` project bundles (`SHA256SUMS.txt`, relative POSIX paths, traversal/symlink/ADS/case-collision rejection) tested end-to-end with spaces in target paths on Windows and macOS CI (`[11/11]`).
