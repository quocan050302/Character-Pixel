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
