# Export & Animation Profile Matrix

Comparison of the canonical **Character-Pixel** authoring profile and downstream Roblox
integration profiles.

| Profile | Purpose | State Coverage | Atlas / Cell Contract | Notes |
| --- | --- | --- | --- | --- |
| `authoring_highres` | Canonical offline authoring & QA in Character-Pixel | Full 9-state contract (`idle`, `run`, `attack`, `hit`, `defeat`, `cast`, `awaken`, `ultimate`, `victory`) | High-res crisp nearest-neighbor cells (default `192x192`), deterministic page packing | Source of truth for `outputs/` builds and golden fixtures |
| `apl_legacy_9state` | Compatibility mapping for legacy 9-state consumers | 9 states mapped cleanly without silent drops | Relative POSIX paths, explicit `ImageRectOffset` / `ImageRectSize` | Zero private source vendored; schema-validated only |
| `apl_a85_candidate` | Candidate compact runtime profile for future evaluation | Target subset or aliased states only when explicitly permitted (`--allow-aliases`) | Must pass decoded RGBA hash & visual acceptance before promotion | `PRODUCTION_GAME_INTEGRATION_APPROVED=false` until owner sign-off |

## Governance Notes

- All profiles MUST preserve nearest-neighbor pixel edges and clean alpha cutouts.
- Cross-OS CI compares **decoded RGBA pixel hashes** and canonical JSON metadata across Windows and
  macOS (Python 3.11 and 3.12) via `scripts/compare_cross_os.py`. Raw PNG compression byte
  differences are reported as warnings only when decoded RGBA pixels match identically.
