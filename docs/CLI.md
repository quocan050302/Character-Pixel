# CLI Reference

Invoke via `python -m character_pixel` (or `.venv/bin/python -m character_pixel` on macOS,
`.\.venv\Scripts\python.exe -m character_pixel` on Windows).

## Global Flags

- `--version` — show version and exit
- `-v`, `--verbose` — enable debug logging
- `-q`, `--quiet` — only print warnings and errors

## Subcommands

### `doctor`
Inspect Python version (`>=3.11,<3.14`), Pillow, NumPy, pytest, schema presence, output
writability, and demo config readiness.
- `--output-dir DIR` (default: `outputs`)
- `--json`

### `init CHARACTER_ID`
Scaffold a new character workspace and 9-state config.
- `--tier {standard,elite,boss}` (default: `standard`)
- `--output-dir DIR` (default: `.`)
- `--cell WxH` (default: `192x192`)
- `--pivot X,Y` (default: `96,184`)
- `--key-color HEX` (default: `#00FF00`)
- `--force` — overwrite existing config
- `--json`

### `import-reference CONFIG IMAGE`
Import and SHA-256 register a character reference PNG.
- `--canonical` — register as canonical pixel sprite
- `--json`

### `import-sheet CONFIG --state STATE IMAGE`
Import a raw sprite sheet PNG for a character state.
- `--state STATE` (required, ASCII snake_case)
- `--grid ROWSxCOLS` (e.g. `2x3`, `1x3`, `2x4`, `2x5`, `3x4`)
- `--frames N`
- `--fps FLOAT`
- `--loop` / `--no-loop`
- `--hold` / `--no-hold`
- `--json`

### `build CONFIG`
Run full offline sprite pipeline and pack atlas pages.
- `-o`, `--output-dir DIR` (default: `outputs/<config-stem>`)
- `--poc03-golden` — build only the 4 POC-03 golden states (`idle`, `attack`, `hit`, `defeat`)
- `--cell WxH`
- `--pivot X,Y`
- `--key-color HEX`
- `--target-body-width INT`
- `--no-previews`
- `--skip-validate`
- `--json`

### `validate TARGET`
Validate manifest schema, checksums, geometry, and pixel QC (`manifest.json` or bundle directory).
- `--schema PATH`
- `--key-color HEX` (default: `#00FF00`)
- `--no-strict-pixel` — allow semi-transparent alpha pixels
- `--json`

### `preview [BUNDLE]`
Launch local preview server or export static preview artifacts.
- `--host HOST` (default: `127.0.0.1`)
- `--port PORT` (default: `8765`)
- `--open` — open browser automatically
- `--artifacts-only` — only write GIFs and contact sheets (requires `BUNDLE`)
- `--json`

### `export SOURCE --target {generic,roblox} -o OUTPUT_DIR`
Export a built bundle to a target engine layout.
- `--target {generic,roblox}` (required)
- `-o`, `--output-dir DIR` (required)
- `--allow-aliases` — allow explicit aliased missing states
- `--allow-overwrite` — permit overwriting an existing non-empty export directory (defaults to fail-closed)
- `--json`

### `apl {inspect,plan,verify,apply,rollback}`
Safe, fail-closed downstream adapter bridge (see [`docs/APL_BRIDGE.md`](APL_BRIDGE.md)).
- `apl inspect --game-root <COPY> [--ref <sha>] [--json]` (read-only)
- `apl plan --bundle <manifest> --game-root <COPY> --profile <profile> --mapping <mapping.json> --output-dir <dir> [--ref <sha>] [--allow-overwrite] [--allow-delete] [--allow-aliases] [--production-ready] [--json]` (read-only on target)
- `apl verify --plan <plan.json> --game-root <COPY> [--json]` (read-only)
- `apl apply --plan <plan.json> --sandbox-root <COPY> --confirm-sandbox [--run-packer] [--receipt-dir <dir>] [--json]` (sandbox only; requires `.character_pixel_sandbox.json`)
- `apl rollback --receipt <receipt.json> --sandbox-root <COPY> [--json]` (restores exact pre-apply hashes)

### `demo`
Run offline end-to-end Gate Warden sample build (9 states, 63 frames, 3 atlas pages).
- `-o`, `--output-dir DIR` (default: `outputs/demo`)
- `--poc03-golden` — build only the 4 POC-03 golden states
- `--no-previews`
- `--json`

## Exit Codes

- `0` — success
- `1` — build/runtime/validation failure
- `2` — config, extraction, normalization, or packing error
- `130` — interrupted (`Ctrl+C`)


## `character-pixel factory` (CP-03)

Standalone Character Generation Factory subcommands (keeping all legacy and `apl` commands backward compatible):

`character-pixel factory {init,status,plan,generate,import-result,review,repair,build,export,batch,resume,migrate,rollback}`

- `init <character_id> --projects-root <dir> --tier <tier> --profile <profile>`
- `plan <character_id> --projects-root <dir> --profile <profile>`
- `status <character_id> --projects-root <dir>`
- `batch --projects-root <dir> --batch-dir <dir> --characters <id...> --mode agent_assisted|offline_manual`
- `resume --projects-root <dir> --batch-dir <dir>`

See [`FACTORY_WORKFLOW.md`](FACTORY_WORKFLOW.md), [`GENERATION_PROVIDER.md`](GENERATION_PROVIDER.md), and [`BATCH_RESUME.md`](BATCH_RESUME.md).

## `character-pixel factory worker` (CP-04)

Automated agent worker protocol with atomic claim/lease, exponential backoff retries, and crash recovery reconciliation:

`character-pixel factory worker {doctor,status,claim,complete,fail,reconcile,drain}`

- `factory worker doctor [--projects-root <dir>] [--json]` — reports `OFFLINE_BUILD_AVAILABLE=true`, `AGENT_AUTOMATED_AVAILABLE=true`, `DIRECT_AI_EXECUTION_AVAILABLE=false`.
- `factory worker status --projects-root <dir> [--character-id <id>] [--json]`
- `factory worker claim --projects-root <dir> ... [--json]`
- `factory worker complete --projects-root <dir> ... [--json]` (validates `job_id`, canonical revision, SHA-256, path confinement, symlink)
- `factory worker fail --projects-root <dir> ... [--json]` (max 2 transient retries; immediate `BLOCKED` on quota/auth/rights)
- `factory worker reconcile --projects-root <dir> [--job-id <id>] [--resolution failed|cancelled|requeue] [--notes <str>] [--json]`
- `factory worker drain --projects-root <dir> ... [--json]`

See [`CP04_AUTOMATION_CONTRACT.md`](CP04_AUTOMATION_CONTRACT.md).

## `character-pixel factory bundle` (CP-04)

Self-contained, deterministic `.zip` portable project bundles (relative POSIX paths, `SHA256SUMS.txt`, fail-closed import/verify):

`character-pixel factory bundle {export,verify,import}`

- `factory bundle export <character_id> --projects-root <dir> --output <bundle.zip> [--allow-overwrite] [--json]`
- `factory bundle verify <bundle.zip> [--json]`
- `factory bundle import <bundle.zip> --projects-root <dir> [--character-id <id>] [--allow-overwrite] [--json]`

See [`PROJECT_PORTABILITY.md`](PROJECT_PORTABILITY.md).

## CP-05 Unified Skill, VFX, Boss Phase & Export Commands

All CP-05 factory commands accept `--projects-root <dir>` and `--json`.

### `character-pixel factory skill`
- `factory skill propose <id> [--tier standard|elite|mini_boss|boss|raid_boss] [--role <role>] [--element <elem>] [--weapon <weapon>] [--count N] [--overwrite] [--projects-root <dir>] [--json]`
- `factory skill add <id> --spec <file|json> [--allow-existing] [--projects-root <dir>] [--json]`
- `factory skill list <id> [--category <cat>] [--phase-id <pid>] [--projects-root <dir>] [--json]`
- `factory skill normalize <char_id> --skill-id <sid> --source <rel> --grid ROWSxCOLS [--projects-root P] [--fps N] [--phase-id <pid>] [--key-color HEX] [--loop] [--hold] [--json]`
- `factory skill validate <id> [--strict-refs] [--projects-root <dir>] [--json]`

### `character-pixel factory vfx`
- `factory vfx add <id> --spec <file|json> [--sheet <path>] [--allow-existing] [--projects-root <dir>] [--json]`
- `factory vfx list <id> [--kind vfx|projectile|trail|impact|telegraph] [--projects-root <dir>] [--json]`
- `factory vfx normalize <id> [--effect-id <eid>] [--grid ROWSxCOLS] [--key-color HEX] [--tolerance 80] [--chroma-margin 40] [--allow-empty-frames] [--no-key-conflict-check] [--projects-root <dir>] [--json]`
- `factory vfx validate <id> [--projects-root <dir>] [--json]`
- `factory vfx compose <id> --body-state <s> --effect-id <e> [--timestamps ms,ms] [-o <dir>] [--projects-root <dir>] [--json]`

### `character-pixel factory phase`
- `factory phase add <id> --spec <file|json> [--allow-existing] [--projects-root <dir>] [--json]`
- `factory phase list <id> [--projects-root <dir>] [--json]`
- `factory phase normalize <id> [--phase-id <pid>] [--sheet-kind all|appearance|transition|combat:<state>] [--source PATH] [--grid ROWSxCOLS] [--key-color HEX] [--fps N] [--projects-root <dir>] [--json]`
- `factory phase validate <id> [--strict-refs] [--projects-root <dir>] [--json]`

### `character-pixel factory export-unified`
- `factory export-unified <id> -o <dir> [--mode preview|production] [--build-rev <rev>] [--allow-overwrite] [--projects-root <dir>] [--json]`
  - `--mode preview` (default): writes a draft snapshot for inspection and CI smoke tests.
  - `--mode production`: strict fail-closed validation; exits non-zero with `production_ok: false` and `blocker_codes` if any required artifact or check is incomplete.
  - Safe overwrite: refuses non-empty unmanaged directories (`UNMANAGED_OUTPUT_DIR`) unless `.character_pixel_managed_export.json` matches `character_id`, and blocks protected project/input descendants (`PROTECTED_DESCENDANT_DIR`).

### `character-pixel factory export-runtime`
- `factory export-runtime <id> -o <dir> [--mode preview|production] [--build-rev <rev>] [--allow-overwrite] [--projects-root <dir>] [--json]`
  - Defaults to `--mode production` (strict fail-closed, nonzero exit 1 when `ok: false`).
  - Produces the lean minimal runtime package (`runtime_manifest.json`, `RUNTIME_README.md`, **normalized transparent RGBA PNG atlases only** with zero raw JPEGs in production, `asset_graph.json`, `SHA256SUMS.txt`). See [`EXPORT_SCHEMA.md`](EXPORT_SCHEMA.md).

### `character-pixel factory verify-runtime`
- `factory verify-runtime <runtime_zip_or_dir> [--max-opaque-key-ratio 0.02] [--json]`
  - Standalone offline runtime-only playback verifier (zero authoring project access). Checks `raw_jpeg_count`, `opaque_key_ratio_max`, exact rational timebase (`timebase_unit: "rational_ms"`), full expected/rendered coverage ledger (`skills_expected`/`skills_rendered`, `phase_variants_expected`/`phase_variants_rendered`, `layers_expected`/`layers_rendered`, `timeline_samples_expected`/`timeline_samples_rendered`, `source_frame_coverage`, `logical_samples_total`, `encoded_gif_frames_total`, `preview_timing_note`, `composites_checked`, `events_checked`, `missing_or_skipped`, `per_skill_results` with `body_transform`, `viewport`, `executable_timing`, `design_intent_timing`, and `resolved_anchors`), VFX clips, and strict boss phase ownership (zero Phase 1 fallback); exits `0` when `production_ok: true`, `1` otherwise with exact `blocker_codes` (incl. `BODY_FRAME_COVERAGE_INCOMPLETE`, `VFX_FRAME_COVERAGE_INCOMPLETE`, `INVALID_PLAYBACK_TIMING`, `PHASE_OWNERSHIP_VIOLATION`, `TIMING_CONTRACT_CONFLICT`, `INVALID_EVENT_TIMESTAMP`, `VFX_ANCHOR_UNRESOLVED`, `INVALID_TRANSFORM_CONTRACT`).

### `character-pixel factory render-runtime-previews`
- `factory render-runtime-previews <runtime_zip_or_dir> -o <dir> [--max-opaque-key-ratio 0.02] [--render-anchor-overlays] [--json]`
  - Extracts ONLY the runtime ZIP/dir into an isolated temp directory and renders full-timeline GIFs (reporting `logical_sample_count` vs `encoded_gif_frame_count` separately), optional anchor diagnostic overlay PNGs (`--render-anchor-overlays` -> `anchor_overlays`), and logical scale comparison strips (`scale_comparison_strips`) with an exact SHA-256 `preview_ledger.json`.

See [`TIMELINE_CONTRACT.md`](TIMELINE_CONTRACT.md), [`VFX_ANCHOR_CONTRACT.md`](VFX_ANCHOR_CONTRACT.md), [`RUNTIME_PLAYBACK_GATE.md`](RUNTIME_PLAYBACK_GATE.md), [`CP05_WORKER_EXECUTION_CONTRACT.md`](CP05_WORKER_EXECUTION_CONTRACT.md), [`CP05_SKILL_CONTRACT.md`](CP05_SKILL_CONTRACT.md), [`CP05_VFX_COMPONENT_CONTRACT.md`](CP05_VFX_COMPONENT_CONTRACT.md), [`CP05_BOSS_PHASE_CONTRACT.md`](CP05_BOSS_PHASE_CONTRACT.md), [`CP05_UNIFIED_EXPORT_CONTRACT.md`](CP05_UNIFIED_EXPORT_CONTRACT.md), [`EXPORT_SCHEMA.md`](EXPORT_SCHEMA.md), [`BLOCKER_CODE_REGISTRY.md`](BLOCKER_CODE_REGISTRY.md), and [`APL_IMPORT_CONTRACT.md`](APL_IMPORT_CONTRACT.md).
