# macOS Setup Guide

## 1. Prerequisites

- macOS with `git` and Python `>=3.11,<3.14` (`python3.11`, `python3.12`, or `python3.13`)
- No network access is needed after dependencies are installed

## 2. Clone and Install

```bash
git clone https://github.com/quocan050302/Character-Pixel.git
cd Character-Pixel
./scripts/setup.sh
```

`scripts/setup.sh` locates a supported Python binary, creates `.venv`, installs pinned packages
from `requirements.lock`, and installs `character_pixel` in editable mode with dev dependencies.

## 3. Verify With Smoke Script

```bash
./scripts/smoke.sh
```

This runs:
1. `doctor`
2. `demo --output-dir outputs/smoke`
3. `validate outputs/smoke/manifest.json`
4. `export outputs/smoke/manifest.json --target roblox --output-dir outputs/smoke/roblox --allow-overwrite`

## 4. Run Tests and Local Preview

```bash
.venv/bin/pytest
.venv/bin/python -m character_pixel preview outputs/smoke --host 127.0.0.1 --port 8765 --open
```

## 5. Optional AI Skill Location

Offline CLI commands do **not** require an AI skill. If you author new sheets with the optional
`generate2dsprite` skill, place it at:

```text
~/.gemini/config/skills/generate2dsprite
```


## CP-03 Factory Verification (macOS bash)

```bash
.venv/bin/python -m character_pixel factory init ci_smoke_hero --projects-root outputs/factory_smoke/projects --tier standard --profile apl_legacy_9state --json
.venv/bin/python -m character_pixel factory plan ci_smoke_hero --projects-root outputs/factory_smoke/projects --profile apl_legacy_9state --json
.venv/bin/python -m character_pixel factory status ci_smoke_hero --projects-root outputs/factory_smoke/projects --json
```

See [`FACTORY_WORKFLOW.md`](FACTORY_WORKFLOW.md) and [`BATCH_RESUME.md`](BATCH_RESUME.md).

## CP-04 Worker & Portable Bundle Verification (macOS bash)

```bash
.venv/bin/python -m character_pixel factory worker doctor --projects-root outputs/factory_smoke/projects --json
.venv/bin/python -m character_pixel factory worker status --projects-root outputs/factory_smoke/projects --json
.venv/bin/python -m character_pixel factory bundle export ci_smoke_hero --projects-root outputs/factory_smoke/projects --output "outputs/portable test/ci_smoke_hero.zip" --json
.venv/bin/python -m character_pixel factory bundle verify "outputs/portable test/ci_smoke_hero.zip" --json
.venv/bin/python -m character_pixel factory bundle import "outputs/portable test/ci_smoke_hero.zip" --projects-root "outputs/imported projects" --json
```

See [`CP04_AUTOMATION_CONTRACT.md`](CP04_AUTOMATION_CONTRACT.md) and [`PROJECT_PORTABILITY.md`](PROJECT_PORTABILITY.md).

## CP-05 / CP-05.2 / CP-05.2.1 / CP-05.2.2 Unified Skill, VFX, Boss Phase & Export Verification (macOS bash)

```bash
.venv/bin/python -m character_pixel factory skill propose ci_smoke_hero --projects-root outputs/factory_smoke/projects --tier boss --role boss --element shadow --weapon greatsword --overwrite --json
# Optional dedicated skill body sheet normalization (e.g. custom melee sheet):
# .venv/bin/python -m character_pixel factory skill normalize <char_id> --skill-id <sid> --source <rel> --grid 2x3 --projects-root outputs/factory_smoke/projects --json
.venv/bin/python -m character_pixel factory skill validate ci_smoke_hero --projects-root outputs/factory_smoke/projects --json
.venv/bin/python -m character_pixel factory vfx normalize ci_smoke_hero --projects-root outputs/factory_smoke/projects --json
.venv/bin/python -m character_pixel factory vfx validate ci_smoke_hero --projects-root outputs/factory_smoke/projects --json
.venv/bin/python -m character_pixel factory phase normalize ci_smoke_hero --projects-root outputs/factory_smoke/projects --json
.venv/bin/python -m character_pixel factory phase validate ci_smoke_hero --projects-root outputs/factory_smoke/projects --json
.venv/bin/python -m character_pixel factory export-unified ci_smoke_hero --projects-root outputs/factory_smoke/projects -o outputs/factory_smoke/unified --mode preview --allow-overwrite --json
.venv/bin/python -m character_pixel factory export-runtime ci_smoke_hero --projects-root outputs/factory_smoke/projects -o outputs/factory_smoke/runtime --mode preview --allow-overwrite --json
.venv/bin/python -m character_pixel factory verify-runtime outputs/factory_smoke/runtime --json
.venv/bin/python -m character_pixel factory render-runtime-previews outputs/factory_smoke/runtime -o outputs/factory_smoke/runtime_previews --render-anchor-overlays --json
# Strict production mode fails closed (non-zero exit) on incomplete fixtures:
# .venv/bin/python -m character_pixel factory export-unified ci_smoke_hero --projects-root outputs/factory_smoke/projects -o outputs/factory_smoke/unified_prod --mode production --json
```

See [`TIMELINE_CONTRACT.md`](TIMELINE_CONTRACT.md), [`VFX_ANCHOR_CONTRACT.md`](VFX_ANCHOR_CONTRACT.md), [`RUNTIME_PLAYBACK_GATE.md`](RUNTIME_PLAYBACK_GATE.md), [`CP05_WORKER_EXECUTION_CONTRACT.md`](CP05_WORKER_EXECUTION_CONTRACT.md), [`CP05_UNIFIED_EXPORT_CONTRACT.md`](CP05_UNIFIED_EXPORT_CONTRACT.md), [`EXPORT_SCHEMA.md`](EXPORT_SCHEMA.md), and [`BLOCKER_CODE_REGISTRY.md`](BLOCKER_CODE_REGISTRY.md).
