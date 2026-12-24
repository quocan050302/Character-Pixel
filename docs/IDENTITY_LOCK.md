# Identity Lock

`projects/<character_id>/identity.json` is the single source of truth for a character's visual identity across canonical review, prompt rendering, and downstream animation generation.

## Tracked Fields
- `canonical_hash`: SHA-256 of the locked canonical image
- `revision`: version identifier of the canonical revision
- `tier` / `role` / `facing`
- `proportions` / `landmarks` (including body/foot anchor)
- `weapon` / `grip`
- `armor_motifs`
- `palette`
- `vfx_notes`
- `prohibited_deviations`
- `prompt_template_version` and `rendered_prompt`

## Revision Staleness Rule
- Changing the canonical revision automatically marks all downstream animation states built against the previous `canonical_hash` as **`STALE`**.
- The factory **never** silently mixes frames generated from different canonical revisions in one approved build.

## Objective Diagnostics vs Owner Approval
- Machine diagnostics report silhouette, palette, and landmark deltas separately from human review.
- A canonical revision remains `PROVISIONAL` until an explicit owner approval action sets `owner_approved=true`.
