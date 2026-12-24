# Export & Animation Profile Matrix

Comparison of the canonical **Character-Pixel** authoring profile and downstream Roblox
integration profiles (aligned with R0 contract audit).

| Profile | Purpose | State Coverage | Atlas / Cell Contract | Status / Notes |
| --- | --- | --- | --- | --- |
| `authoring_highres` | Canonical offline authoring & QA in Character-Pixel | Full 9-state contract (63f): `idle`, `run`, `attack`, `cast`, `ultimate`, `hit`, `defeat`, `victory`, `awaken` | High-res crisp nearest-neighbor cells (default `192x192`), deterministic page packing | Source of truth for `outputs/` builds and golden fixtures |
| `apl_legacy_9state` | Compatibility mapping for legacy 9-state consumers | Exact 9-state order/counts/FPS (63f): `idle` 6f@8(loop), `run` 6f@10(loop), `attack` 6f@12, `cast` 8f@12, `ultimate` 10f@12, `hit` 3f@12, `defeat` 6f@10, `victory` 6f@8(loop), `awaken` 12f@8 | Relative POSIX paths, `id==stem`, actor anchor `(0,0)`, `ResampleMode.Pixelated` | No fake aliasing; zero private source vendored |
| `apl_a85_candidate` | Candidate future profile (A8.5) | 21/21 runtime animations `NOT_PRODUCED` | Target spec pending runtime lock (`48`/`64`/`80`/`160` px references under review) | `BLOCKED_RUNTIME_CONTRACT`; `PRODUCTION_GAME_INTEGRATION_APPROVED=false` |

## Governance Notes

- All profiles MUST preserve nearest-neighbor pixel edges and clean alpha cutouts.
- Cross-OS CI compares **decoded RGBA pixel hashes**, canonical JSON metadata (`tier`, `fps`,
  `loop`, `hold`, `events`, frame rects), and exported `SHA256SUMS.txt` across Windows and macOS
  (Python 3.11 and 3.12) via `scripts/compare_cross_os.py --min-jobs 4`. Raw PNG compression byte
  differences are reported as warnings only when decoded RGBA pixels match identically.
