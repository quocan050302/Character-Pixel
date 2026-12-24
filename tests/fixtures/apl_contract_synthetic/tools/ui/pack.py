"""Synthetic public-safe packer mimicking target contract hazards.

Behaviors modeled:
1. Globs ALL ``assets/original/sprites/*.json`` and verifies ``id == filename_stem``.
2. Enforces unique case-insensitive stems across ALL ``.png`` and ``.wav`` under ``assets/original/``.
3. When ``SYNTH_PACKER_MUTATE_KEY_SHEET=1`` is set, simulates regenerating an unrelated
   UI key sheet under ``assets/original/key/`` so isolation guards can be tested.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def main() -> int:
    root = Path.cwd()
    sprites_dir = root / "assets" / "original" / "sprites"
    original_dir = root / "assets" / "original"

    if not sprites_dir.is_dir():
        print("Missing sprites directory", file=sys.stderr)
        return 1

    # 1. Glob ALL *.json in sprites dir (mirrors real packer glob hazard).
    for json_path in sorted(sprites_dir.glob("*.json")):
        data = json.loads(json_path.read_text(encoding="utf-8"))
        if data.get("id") != json_path.stem:
            print(
                f"ERROR: sprite JSON id {data.get('id')!r} != stem {json_path.stem!r} ({json_path.name})",
                file=sys.stderr,
            )
            return 2

    # 2. Check unique case-insensitive stems across ALL .png and .wav under assets/original/.
    seen_stems: dict[str, Path] = {}
    for asset in sorted(original_dir.rglob("*")):
        if not asset.is_file():
            continue
        if asset.suffix.lower() not in {".png", ".wav"}:
            continue
        key = asset.stem.lower()
        if key in seen_stems:
            print(f"ERROR: duplicate asset stem {key!r}: {seen_stems[key]} vs {asset}", file=sys.stderr)
            return 3
        seen_stems[key] = asset

    # 3. Optional simulated UI key sheet side-effect.
    if os.environ.get("SYNTH_PACKER_MUTATE_KEY_SHEET") == "1":
        key_sheet = root / "assets" / "original" / "key" / "ui_sheet.png"
        key_sheet.parent.mkdir(parents=True, exist_ok=True)
        current = key_sheet.read_bytes() if key_sheet.is_file() else b""
        key_sheet.write_bytes(current + b"MUTATED")

    print("synthetic pack ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
