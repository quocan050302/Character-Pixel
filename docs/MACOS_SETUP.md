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
