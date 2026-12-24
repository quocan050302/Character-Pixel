# CP-03 Factory Workflow

End-to-end guide for turning a reference image into a validated, exported sprite bundle inside `projects/<character_id>/`.

## Modes
- **`agent_assisted` (default for AI generation):** The factory writes deterministic job request JSON files and transitions states to `WAITING_FOR_AGENT` with exact Antigravity dispatch instructions. Once an external Antigravity agent generates the sheet, import it with its receipt JSON and SHA-256 hash.
- **`offline_manual` (zero AI / zero network):** Supply pre-generated chroma-keyed sheets (`#00FF00` or configured `key_color`), verify hashes, and run build, validate, review, and export entirely offline on CPU.

## End-to-End Steps
1. **Initialize project:** Create `projects/<character_id>/` from a reference image (PNG/JPEG/WebP). The original is stored immutably at `inputs/reference.png`; optional crop boxes write derived previews without touching the original.
2. **Lock canonical identity:** Review the canonical candidate against the reference (1x/2x/4x scale, checker/dark background), verify editable foot/body anchor, and record explicit owner approval. Until approved, status remains `PROVISIONAL`.
3. **Plan animations:** Generate `animation_plan.json` for a versioned profile (`apl_legacy_9state`, `authoring_highres`, `apl_a85_candidate`, or custom role profile).
4. **Generate or import raw sheets:**
   - *Agent-assisted:* Run generate to emit job request JSON (`WAITING_FOR_AGENT`). Dispatch the exact prompt and canonical reference via Antigravity (see [`ANTIGRAVITY_FACTORY_SKILL.md`](ANTIGRAVITY_FACTORY_SKILL.md)). Import the result via receipt JSON.
   - *Offline manual:* Place or upload the raw sheet and verify it with SHA-256 hashing.
5. **QC & targeted repair:** Run machine QC (grid, chroma, gutter, edge-touch, alpha, duplicates, body-scale, foot-drift). Classify deterministic post-processing fixes vs AI art failures. Retry only the failing frame or action, preserving approved frames and rollback history.
6. **Build & export:** Run validate, build, and export (`generic` or `roblox`) into `builds/<rev>/` or `outputs/`. Decoupled gates remain explicit (`game_integration_ready` is always `false`).

## Exact Antigravity Dispatch Prompt Pattern
When a job is in `WAITING_FOR_AGENT`:
1. Copy the rendered prompt and job metadata (`job_id`, `state`, `grid`, `key_color`, `canonical_rev_hash`) from the job request JSON (or the Factory UI's copyable dispatch panel).
2. Attach the immutable canonical reference from `canonical/<rev>/`.
3. Instruct the agent to return a crisp pixel-art sprite sheet on solid `key_color` matching the exact grid layout, preserving silhouette, armor motifs, weapon grip, and palette.
4. Save the output PNG and record its SHA-256 in the receipt JSON, then run `import-result`.

> Exact CLI flags and UI routes are synced in [`CLI.md`](CLI.md) once the core engine and UI branches finalize.
