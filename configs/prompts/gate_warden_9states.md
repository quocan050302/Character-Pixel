# Gate Warden — 9-State Sprite Sheet Prompts

Canonical identity reference: `assets/canonical/gate_warden.png` (copied from read-only POC-01 `gate-warden.png`, `1024x1024` RGB, SHA-256 `f8d24719ab962933b8918407378e24144992e55698fe72205af355a125fd71a6`).

All sheets target crisp high-detail anime fantasy pixel art on a **100% solid flat `#00FF00` lime green chroma-key background** (safe for neon-magenta/violet VFX and dark-purple armor with zero color bleed).

## Shared Identity Lock (prepend to every prompt)

> Use the attached canonical reference image of **Gate Warden** (`ELITE`) as the strict visual identity lock. Keep the exact same character design, proportions, palette, and crisp high-detail anime fantasy pixel art style in every frame: golden crescent-horn kabuto helmet with central gold diamond crest, dark purple face mask, glowing magenta eyes, purple helmet plumes, heavy dark-purple/obsidian armor with thick gold trim, massive layered gold-trimmed shoulder pauldron on viewer-right, white/gold chest collar, thick magenta braided waist rope with gold center ring, **both** white ofuda paper talismans with red calligraphy runes (center waist AND viewer-right wrist), and massive glowing neon-magenta/violet crescent halberd with ornate golden dragon-hook collar and bottom spear finial. Facing viewer-left.

## Shared Negative & Containment Rules (append to every prompt)

> Background: 100% solid flat `#00FF00` lime green ONLY. NO grid lines, NO borders, NO frames, NO text, NO numbers, NO labels, NO drop shadows, NO ground plane, NO checkerboard, NO gradients. Leave generous flat `#00FF00` margin around every character pose inside its grid cell so zero pixels, weapons, talismans, or VFX cross cell boundaries or touch the sheet edges. Consistent body scale and armor mass across every frame.

---

## Existing POC-02/03 States (4 states, 21 frames — generated via `gemini-nano-banana-3`)

> Note: Exact historical prompt strings from POC-02 were not committed inside POC-02's `reports/QUALITY_REPORT.md`; the prompts below are clean reusable reconstructions grounded in the inspected POC-02 raw sheets and `QUALITY_REPORT.md`.

### 1. `idle` — 6 frames, 2×3 (`1248x832`), 8 fps, `loop: true`, `events: {}`
- Raw file: `assets/raw/gate_warden_idle.png`
- Sheet layout: 2 rows × 3 columns, landscape (3:2).
- Action prompt:
  > Generate a 2×3 sprite sheet (6 frames, left-to-right, top-to-bottom) of Gate Warden in a heavy armored combat idle breathing loop. Frame 1 neutral ready stance gripping the crescent halberd; Frame 2 slight inhale, shoulders and pauldron rise, plumes drift; Frame 3 peak breath, magenta blade glow brightens, dual ofuda talismans sway gently; Frame 4 exhale begins, subtle knee settle; Frame 5 deeper guard settle, halberd pulses softly; Frame 6 smooth return matching Frame 1 for a seamless loop. Feet planted at a consistent baseline in every frame.

### 2. `attack` — 6 frames, 2×3 (`1248x832`), 12 fps, `loop: false`, `events: {"3": "hit"}`
- Raw file: `assets/raw/gate_warden_attack.png`
- Sheet layout: 2 rows × 3 columns, landscape (3:2).
- Action prompt:
  > Generate a 2×3 sprite sheet (6 frames, left-to-right, top-to-bottom) of Gate Warden performing a heavy two-handed crescent halberd cleave toward viewer-left. Frame 1 two-handed coil anticipation; Frame 2 high overhead wind-up raising the glowing halberd; Frame 3 explosive diagonal downward cleave with sharp neon-magenta/white slash smear; Frame 4 (**hit event @ index 3**) ground-slam crescent impact burst with magenta-white shock flare; Frame 5 low follow-through with dissipating violet sparks; Frame 6 upright recovery back to combat guard. Keep all slash VFX inside each cell with generous `#00FF00` margins.

### 3. `hit` — 3 frames, 1×3 (`1344x756`), 12 fps, `loop: false`, `events: {}`
- Raw file: `assets/raw/gate_warden_hit.png`
- Sheet layout: 1 row × 3 columns, wide landscape (16:9).
- Action prompt:
  > Generate a 1×3 sprite sheet (3 frames, left-to-right) of Gate Warden taking a heavy frontal hit from viewer-left. Frame 1 frontal impact jolt with brief white-magenta chest hit-flash and armor recoil; Frame 2 peak backward stagger leaning right with front foot lifted slightly off the ground, talismans and plumes whipping back; Frame 3 firm recovery bracing feet back into guard stance.

### 4. `defeat` — 6 frames, 2×3 (`1248x832`), 10 fps, `loop: false`, `events: {}` (hold last frame)
- Raw file: `assets/raw/gate_warden_defeat.png`
- Sheet layout: 2 rows × 3 columns, landscape (3:2).
- Action prompt:
  > Generate a 2×3 sprite sheet (6 frames, left-to-right, top-to-bottom) of Gate Warden being defeated and collapsing. Frame 1 fatal recoil stagger clutching armor; Frame 2 dropping to one knee as halberd lowers; Frame 3 pitching forward in heavy armor collapse; Frame 4 ground crash impact with fading magenta sparks; Frame 5 settling flat on the ground with dimmed eyes and unlit halberd; Frame 6 motionless defeated hold pose with extinguished eyes, unlit crescent blade, both ofuda talismans lying flat, and faint rising violet wisps.

---

## Missing R3 States (5 states, 42 frames — ready for `image-generator`)

### 5. `run` — 6 frames, 2×3 (3:2), 10 fps, `loop: true`, `events: {}`
- Target file: `assets/raw/gate_warden_run.png`
- Sheet layout: 2 rows × 3 columns, landscape (3:2).
- Action prompt:
  > Generate a 2×3 sprite sheet (6 frames, left-to-right, top-to-bottom) of Gate Warden in a heavy armored running/charging stride toward viewer-left. Use a classic 6-frame run cycle: Frame 1 left-foot contact forward leaning torso low, halberd angled forward-low ready to charge; Frame 2 down/weight-compression pose, heavy pauldron drops; Frame 3 passing stride with back knee driving forward and halberd angled back for balance; Frame 4 high-point push-off/airborne surge, plumes and both white ofuda talismans streaming horizontally backward; Frame 5 opposite-leg contact forward; Frame 6 opposite passing/recovery stride looping smoothly into Frame 1. Maintain consistent body mass and foot baseline across all 6 frames.

### 6. `cast` — 8 frames, 2×4 (2:1 or 16:9), 12 fps, `loop: false`, `events: {"2": "charge"}`
- Target file: `assets/raw/gate_warden_cast.png`
- Sheet layout: 2 rows × 4 columns, wide landscape (2:1 or 16:9).
- Action prompt:
  > Generate a 2×4 sprite sheet (8 frames, left-to-right, top-to-bottom) of Gate Warden casting an arcane moon energy spell toward viewer-left. Frame 1 braces stance and begins raising halberd and open gauntlet palm; Frame 2 draws neon-magenta arcane runes inward around palm and crescent blade; Frame 3 (**charge event @ index 2**) peak charge — glowing magenta-violet arcane orb/sigil flares tightly in front of chest and halberd head; Frame 4 unleashes arcane moon wave forward toward viewer-left; Frame 5 full spell projection with crisp magenta-violet energy arc extending inside the cell; Frame 6 casting recoil as runes shatter into sparks; Frame 7 energy dissipates, halberd lowers; Frame 8 smooth settle back into neutral combat guard.

### 7. `ultimate` — 10 frames, 2×5 wide landscape (or split into two 1×5 sheets stitched cleanly with Pillow), 12 fps, `loop: false`, `events: {"3": "hit"}`
- Target file: `assets/raw/gate_warden_ultimate.png`
- Sheet layout: 2 rows × 5 columns, wide landscape (5:2). Fallback if spacing distorts: generate `ultimate_part1` (1×5, frames 1–5) and `ultimate_part2` (1×5, frames 6–10) separately with the same canonical reference and stitch with uniform scale onto a solid `#00FF00` 2×5 canvas using Pillow (never draw artwork in Python).
- Action prompt:
  > Generate a 2×5 sprite sheet (10 frames, left-to-right, top-to-bottom) of Gate Warden performing a massive elite execution slam toward viewer-left. Frame 1 deep crouch coil gathering violet-gold pressure; Frame 2 explosive leap upward lifting the crescent halberd overhead; Frame 3 apex coil with radiant magenta-gold crescent moon energy wreathing the blade; Frame 4 (**hit event @ index 3**) colossal downward execution cleave impact burst with blazing magenta-gold flash; Frame 5 heavy ground shockwave fanning out from the embedded halberd; Frame 6 sustained impact compression with crackling violet arcs; Frame 7 shockwave dissipates into floating sparks; Frame 8 pulls halberd free from the ground; Frame 9 heavy breathing follow-through; Frame 10 recovers upright into elite combat stance. Keep every blast and spark well inside its cell margin.

### 8. `victory` — 6 frames, 2×3 (3:2), 8 fps, `loop: true`, `events: {}`
- Target file: `assets/raw/gate_warden_victory.png`
- Sheet layout: 2 rows × 3 columns, landscape (3:2).
- Action prompt:
  > Generate a 2×3 sprite sheet (6 frames, left-to-right, top-to-bottom) of Gate Warden in a triumphant idle victory loop. Frame 1 stands tall with the massive crescent halberd planted upright beside body, free gauntlet on waist/hip, chest puffed proudly; Frame 2 subtle proud chest lift, golden horns and halberd crest emit a soft triumphant magenta-gold pulse; Frame 3 peak glow pulse with helmet plumes and both white ofuda talismans swaying smoothly; Frame 4 gentle exhale and glow softening; Frame 5 plumes and talismans drift back; Frame 6 seamless return matching Frame 1. Halberd butt stays firmly planted at the same baseline in every frame.

### 9. `awaken` — 12 frames, 3×4 (4:3), 8 fps, `loop: false`, `events: {"2": "charge"}`
- Target file: `assets/raw/gate_warden_awaken.png`
- Sheet layout: 3 rows × 4 columns, landscape (4:3).
- Action prompt:
  > Generate a 3×4 sprite sheet (12 frames, left-to-right, top-to-bottom) of Gate Warden awakening into an empowered elite phase. Frame 1 knees brace hard, gripping halberd horizontally across chest; Frame 2 dark-purple and neon-magenta aura erupts violently around the armor; Frame 3 (**charge event @ index 2**) peak charge — levitating power surge lifting Gate Warden slightly off the ground inside a blazing magenta-violet flare; Frame 4 golden kabuto horns and crescent halberd flare bright violet-white; Frame 5 billowing spirit flames surge upward past the shoulders; Frame 6 armor trim gleams gold while eyes burn blinding magenta-white; Frame 7 flames flare outward in a crown ring; Frame 8 triumphant elevated elite stance hovering with arms wide; Frame 9 controlled descent toward baseline; Frame 10 boots touch down with subtle shock puff; Frame 11 aura condenses tightly around the halberd blade and pauldron; Frame 12 settles into an empowered combat pose with lingering violet flame wisps. Keep all flames strictly contained inside each cell with generous `#00FF00` margins.
