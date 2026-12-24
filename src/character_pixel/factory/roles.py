"""R2: Data-driven role presets, choreography cues, anchor modes, and key-color safety checks."""

from __future__ import annotations

from typing import Any

from character_pixel.config import normalize_hex_color
from character_pixel.factory.security import FactoryError

ROLE_PRESET_SCHEMA_VERSION = "1.0.0"

DEFAULT_FALLBACK_ROLE = "combatant"

ROLE_PRESETS: dict[str, dict[str, Any]] = {
    "tank_shield": {
        "role_id": "tank_shield",
        "display_name": "Tank / Shield Bearer",
        "description": "Heavy frontliner with broad silhouette, grounded shield guard, and deliberate weight.",
        "anchor_mode": "ground",
        "recommended_tier": "elite",
        "recommended_cell": [192, 192],
        "default_key_color": "#00FF00",
        "vfx_notes": "keep shield aura/barrier rings separated on vfx_only layer; body silhouette stays opaque",
        "exempt_height_states": ["defeat"],
        "facing_sensitivity": "strict",
        "prompt_template": (
            "Heavy tank/shield-bearer pixel-art sheet for '{character_id}' "
            "(facing: {facing}, anchor: ground). Keep shield geometry, pauldrons, and boots firmly planted. "
            "STATE: {state} | GRID: {grid} ({frames}f) | BG: solid {key_color}. "
            "LOCK rev={canonical_rev} sha={canonical_hash_short}: weapon/shield={weapon_grip}, "
            "armor={armor_motifs}, palette={palette}. "
            "CHOREOGRAPHY: {beat_description}. VFX: {vfx_notes}. AVOID: {prohibited_deviations}."
        ),
        "choreography": {
            "idle": "grounded heavy stance, steady breathing, shield held forward, subtle cape sway",
            "run": "armored march cycle keeping shield steady and knees low, strong ground contact",
            "move": "deliberate forward advance with planted shield and armored weight shift",
            "telegraph": "brace feet wide and tilt shield inward before strike",
            "attack": "shield bash windup -> heavy forward slam impact -> armored recovery",
            "attack1": "heavy shield bash windup -> impact -> braced recovery",
            "attack2": "overhead weapon chop with shield counter-balance -> recovery",
            "cast": "raise shield emblem -> defensive energy pulse peak -> settle guard",
            "skill": "slam shield into ground -> shockwave guard brace -> recover",
            "shield": "locked fortress guard stance behind raised shield, looping hold",
            "ultimate": "dramatic braced charge -> colossal shield-slam peak -> anchored recovery; keep body scale",
            "hit": "absorbs blow on shield with slight foot slide -> firm re-brace",
            "phase": "armor lock shift -> barrier flare -> heavier guard idle",
            "enrage": "heavy visor gleam and grounded stomp -> aggressive guard idle",
            "defeat": "shield drops -> knee buckle -> collapse flat, final frame hold",
            "victory": "plant weapon and raise shield in triumphant salute",
            "awaken": "grounded power stance -> crest flare -> fortified ready idle",
        },
    },
    "melee": {
        "role_id": "melee",
        "display_name": "Melee Striker",
        "description": "Agile close-range fighter with crisp blade arcs, lunges, and readable silhouettes.",
        "anchor_mode": "ground",
        "recommended_tier": "standard",
        "recommended_cell": [160, 160],
        "default_key_color": "#00FF00",
        "vfx_notes": "keep slash smears and spark trails off body_only when possible or flag vfx_separation",
        "exempt_height_states": ["defeat"],
        "facing_sensitivity": "strict",
        "prompt_template": (
            "Agile melee striker pixel-art sheet for '{character_id}' "
            "(facing: {facing}, anchor: ground). Emphasize crisp strike silhouettes and weapon grip. "
            "STATE: {state} | GRID: {grid} ({frames}f) | BG: solid {key_color}. "
            "LOCK rev={canonical_rev} sha={canonical_hash_short}: weapon={weapon_grip}, "
            "armor={armor_motifs}, palette={palette}. "
            "CHOREOGRAPHY: {beat_description}. VFX: {vfx_notes}. AVOID: {prohibited_deviations}."
        ),
        "choreography": {
            "idle": "alert coiled stance, light breathing, weapon poised ready",
            "run": "forward-leaning looping sprint stride keeping weapon silhouette readable",
            "move": "quick agile step cycle with crisp leg separation",
            "telegraph": "pull blade sharply back into distinct windup silhouette",
            "attack": "tight coil windup -> fast forward lunge strike -> snappy follow-through recovery",
            "attack1": "horizontal slash windup -> crisp swing peak -> guard reset",
            "attack2": "rising uppercut slash -> follow-through arc -> settle",
            "cast": "channel blade stance -> energy focus release -> settle",
            "skill": "spinning/lunging signature strike -> peak frame -> recovery",
            "shield": "crossed-blade parry guard stance, looping hold",
            "ultimate": "dramatic dash windup -> multi-beat finisher pose -> grounded recovery; keep body scale",
            "hit": "sharp torso recoil -> stagger step -> quick snap back",
            "phase": "blade flourish stance shift -> aura burst -> ready pose",
            "enrage": "low predatory crouch -> aura pulse -> intense ready stance",
            "defeat": "stagger back -> drop to one knee -> collapse flat, final frame hold",
            "victory": "flourish weapon cleanly and hold confident stance",
            "awaken": "grounded focus stance -> aura ignition -> poised battle-ready idle",
        },
    },
    "ranged_archer": {
        "role_id": "ranged_archer",
        "display_name": "Ranged Archer",
        "description": "Precision bow/projectile attacker with distinct draw, aim, loose, and quiver motifs.",
        "anchor_mode": "ground",
        "recommended_tier": "standard",
        "recommended_cell": [160, 160],
        "default_key_color": "#00FF00",
        "vfx_notes": "keep glowing arrows, lantern flares, and volley trails clean or separated from bow hand",
        "exempt_height_states": ["defeat"],
        "facing_sensitivity": "strict",
        "prompt_template": (
            "Precision ranged archer pixel-art sheet for '{character_id}' "
            "(facing: {facing}, anchor: ground). Preserve bow curve, quiver, string draw, and accessory silhouette. "
            "STATE: {state} | GRID: {grid} ({frames}f) | BG: solid {key_color}. "
            "LOCK rev={canonical_rev} sha={canonical_hash_short}: weapon={weapon_grip}, "
            "armor={armor_motifs}, palette={palette}. "
            "CHOREOGRAPHY: {beat_description}. VFX: {vfx_notes}. AVOID: {prohibited_deviations}."
        ),
        "choreography": {
            "idle": "poised archer stance, bow lowered or angled ready, subtle cloak/crest breathing",
            "run": "light agile looping stride carrying bow cleanly without hiding face/torso",
            "move": "quick skirmish reposition stride with grounded foot baseline",
            "telegraph": "nock arrow and raise bow shoulder into clear aim line",
            "attack": "nock & draw -> full draw hold -> crisp release recoil -> return to stance",
            "attack1": "quick draw -> crisp arrow loose -> settle",
            "attack2": "angled volley draw -> high release -> recovery",
            "cast": "raise bow/focus charm -> elemental arrow charge -> release peak -> settle",
            "skill": "charged piercing draw -> bright release recoil -> recovery",
            "shield": "evasive duck-and-brace posture behind bow arm",
            "ultimate": "dramatic skyward/full-draw charge -> volley release peak -> grounded recovery; keep body scale",
            "hit": "brief shoulder recoil preserving bow grip -> steady recovery",
            "phase": "step-back flourish -> elemental quiver glow -> alert aim idle",
            "enrage": "intense focus gleam -> rapid draw stance -> crackling arrow tip",
            "defeat": "bow lowers -> stumble to knee -> collapse flat, final frame hold",
            "victory": "raise bow proudly with subtle crest/lantern gleam loop",
            "awaken": "grounded draw focus -> aura surge around bow -> settled poised idle",
        },
    },
    "mage": {
        "role_id": "mage",
        "display_name": "Mage / Caster",
        "description": "Spellcaster wielding staff/catalyst with expressive casting gestures and rune motifs.",
        "anchor_mode": "ground",
        "recommended_tier": "standard",
        "recommended_cell": [160, 160],
        "default_key_color": "#00FF00",
        "vfx_notes": "author runes, sigils, and beams on vfx_only layer whenever possible to protect body scale",
        "exempt_height_states": ["defeat"],
        "facing_sensitivity": "strict",
        "prompt_template": (
            "Pixel-art spellcaster sheet for '{character_id}' "
            "(facing: {facing}, anchor: ground). Preserve staff/catalyst, robes, hat/hood, and trim motifs. "
            "STATE: {state} | GRID: {grid} ({frames}f) | BG: solid {key_color}. "
            "LOCK rev={canonical_rev} sha={canonical_hash_short}: catalyst={weapon_grip}, "
            "armor={armor_motifs}, palette={palette}. "
            "CHOREOGRAPHY: {beat_description}. VFX: {vfx_notes}. AVOID: {prohibited_deviations}."
        ),
        "choreography": {
            "idle": "calm robed stance, subtle breathing, staff held steady, gentle robe hem sway",
            "run": "flowing hurried stride with staff angled backward/outward",
            "move": "gliding step cycle keeping hem clean above foot baseline",
            "telegraph": "lift staff tip and gather subtle arcane spark",
            "attack": "flick staff windup -> quick bolt release -> crisp robe recovery",
            "attack1": "quick arcane bolt gesture -> release -> settle",
            "attack2": "sweeping dual-hand cast -> release -> settle",
            "cast": "raise catalyst -> rhythmic chant/charge peak -> spell release -> settle",
            "skill": "dramatic rune-draw gesture -> burst release -> grounded recovery",
            "shield": "braced arcane ward gesture holding staff upright",
            "ultimate": "levitating/braced grand invocation -> peak cast pose -> controlled settle; keep body scale",
            "hit": "robed recoil stagger shielding catalyst -> steady recovery",
            "phase": "catalyst flare -> robe billow transition -> elevated focus idle",
            "enrage": "intense eyes/catalyst glow -> billowing robes -> charged ready stance",
            "defeat": "staff tips away -> kneel and fold robes -> collapse flat, final frame hold",
            "victory": "raise glowing catalyst with graceful triumphant robe sway",
            "awaken": "arcane stance -> sustained crest/sigil surge -> calm empowered idle",
        },
    },
    "floating_support": {
        "role_id": "floating_support",
        "display_name": "Floating Support",
        "description": "Hovering healer/buffer anchored by body center rather than ground feet.",
        "anchor_mode": "hover_body",
        "recommended_tier": "standard",
        "recommended_cell": [160, 160],
        "default_key_color": "#00FF00",
        "vfx_notes": "keep healing rings, wisps, and halo beams cleanly separated on vfx_only layer",
        "exempt_height_states": ["defeat"],
        "facing_sensitivity": "strict",
        "prompt_template": (
            "Hovering support pixel-art sheet for '{character_id}' "
            "(facing: {facing}, anchor: hover_body). Keep torso smoothly bobbing around a consistent body center. "
            "STATE: {state} | GRID: {grid} ({frames}f) | BG: solid {key_color}. "
            "LOCK rev={canonical_rev} sha={canonical_hash_short}: focus={weapon_grip}, "
            "attire={armor_motifs}, palette={palette}. "
            "CHOREOGRAPHY: {beat_description}. VFX: {vfx_notes}. AVOID: {prohibited_deviations}."
        ),
        "choreography": {
            "idle": "gentle sinusoidal hover bob, trailing ribbons/halo sway, steady body center",
            "run": "smooth forward leaning glide cycle preserving hover altitude",
            "move": "buoyant drifting motion aligned around hover_body anchor",
            "telegraph": "tilt upward and flare focus charm gently before buff/heal",
            "attack": "bob back -> crisp supportive orb push forward -> smooth hover settle",
            "attack1": "quick light pulse push -> gentle drift recovery",
            "attack2": "sweeping dual-orb arc -> settle back to hover center",
            "cast": "cradle catalyst -> gentle rising glow peak -> soft descent settle",
            "skill": "spread arms wide -> radiating blessing pose -> calm hover settle",
            "shield": "tuck inward behind floating barrier aura, looping hover",
            "ultimate": "soaring centered blessing gesture -> peak radiant pose -> soft settle; keep body scale",
            "hit": "knocked back mid-air wobble -> smooth hover stabilization",
            "phase": "graceful spin transition -> aura flare -> elevated hover idle",
            "enrage": "sharp vertical hover poise -> crisp halo glow -> tense ready float",
            "defeat": "lose lift -> tilt downward -> settle flat on ground, final frame hold",
            "victory": "joyful raised-arm hover flourish with soft trailing sparkle loop",
            "awaken": "centered hover surge -> calm radiant ring expansion -> serene ready float",
        },
    },
    "boss": {
        "role_id": "boss",
        "display_name": "Boss / Regent",
        "description": "Large high-presence boss with dramatic silhouettes, multi-beat attacks, and phase shifts.",
        "anchor_mode": "ground",
        "recommended_tier": "boss",
        "recommended_cell": [256, 256],
        "default_key_color": "#00FF00",
        "vfx_notes": "author large boss auras, crowns, and beam blasts separately when exceeding body bounds",
        "exempt_height_states": ["defeat"],
        "facing_sensitivity": "strict",
        "prompt_template": (
            "Large imposing boss pixel-art sheet for '{character_id}' "
            "(facing: {facing}, anchor: ground). Maintain commanding proportions, crown/crest details, and scale lock. "
            "STATE: {state} | GRID: {grid} ({frames}f) | BG: solid {key_color}. "
            "LOCK rev={canonical_rev} sha={canonical_hash_short}: weapon={weapon_grip}, "
            "armor={armor_motifs}, palette={palette}. "
            "CHOREOGRAPHY: {beat_description}. VFX: {vfx_notes}. AVOID: {prohibited_deviations}."
        ),
        "choreography": {
            "idle": "commanding slow breathing stance, heavy cloak/crown silhouette intact, grounded poise",
            "run": "heavy inexorable stride keeping crown/weapon motifs crisp and facing locked",
            "move": "deliberate looming advance aligned to ground pivot",
            "telegraph": "broad dramatic windup making next attack unmistakable",
            "attack": "towering windup -> crushing strike peak -> imposing recovery",
            "attack1": "heavy sweeping cleave -> impact hold -> authoritative reset",
            "attack2": "slam windup -> ground-shaking impact -> slow rise",
            "cast": "majestic raised-arm invocation -> energy peak -> regal settle",
            "skill": "commanding signature spell/strike -> clear peak frame -> settle",
            "shield": "impenetrable crossed-guard/aura stance, looping hold",
            "ultimate": "grand dramatic telegraph -> peak boss release -> controlled settle; preserve body scale",
            "hit": "brief armored recoil keeping commanding posture -> stoic recovery",
            "phase": "kneel/surge transition -> crown & cloak flare -> empowered phase idle",
            "enrage": "roaring power surge -> billowing cloak -> fierce battle idle",
            "defeat": "heavy stagger -> drop to knee -> collapse flat facing forward, final frame hold",
            "victory": "slow regal weapon raise and proud crest gleam loop",
            "awaken": "grounded ascension stance -> sustained aura surge keeping crown crest visible -> settled idle",
        },
    },
}


def list_role_presets() -> list[dict[str, Any]]:
    """Return all built-in role presets in deterministic sorted order."""
    return [dict(ROLE_PRESETS[k]) for k in sorted(ROLE_PRESETS.keys())]


def get_role_preset(role_id: str, *, strict: bool = False) -> dict[str, Any]:
    """Return a role preset dict. Falls back gracefully for legacy/generic roles unless strict=True."""
    key = str(role_id or "").strip().lower()
    if key in ROLE_PRESETS:
        preset = dict(ROLE_PRESETS[key])
        preset["choreography"] = dict(preset["choreography"])
        preset["exempt_height_states"] = list(preset["exempt_height_states"])
        preset["recommended_cell"] = list(preset["recommended_cell"])
        return preset
    if strict:
        raise FactoryError(
            "UNKNOWN_ROLE",
            f"Unknown role preset {role_id!r}; available: {', '.join(sorted(ROLE_PRESETS.keys()))}",
        )
    # Backward-compatible fallback for generic CP-03 projects (e.g. role="combatant")
    return {
        "role_id": key or DEFAULT_FALLBACK_ROLE,
        "display_name": (key or DEFAULT_FALLBACK_ROLE).replace("_", " ").title(),
        "description": "Generic combatant fallback role preset.",
        "anchor_mode": "ground",
        "recommended_tier": "standard",
        "recommended_cell": [160, 160],
        "default_key_color": "#00FF00",
        "vfx_notes": "separate VFX layer recommended when effects extend past character body",
        "exempt_height_states": ["defeat"],
        "facing_sensitivity": "strict",
        "prompt_template": None,
        "choreography": {},
        "is_fallback": True,
    }


def get_role_anchor_mode(role_id: str) -> str:
    """Return 'hover_body' for floating_support or 'ground' for all other roles."""
    return str(get_role_preset(role_id, strict=False).get("anchor_mode", "ground"))


def resolve_role_choreography(role_id: str, state_name: str, fallback: str = "") -> str:
    """Return role-specific choreography cue for a state name, or fallback."""
    preset = get_role_preset(role_id, strict=False)
    cue = preset.get("choreography", {}).get(state_name)
    if isinstance(cue, str) and cue.strip():
        return cue.strip()
    return fallback


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    cleaned = normalize_hex_color(hex_color).lstrip("#")
    return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))


def _is_green_or_cyan(rgb: tuple[int, int, int]) -> bool:
    r, g, b = rgb
    # Dominant green or strong green+blue cyan tones risk bleeding into #00FF00 chroma key
    if g >= 110 and g >= r + 30 and g >= b - 35:
        return True
    if g >= 120 and b >= 120 and r <= min(g, b) - 40:
        return True
    return False


def check_key_color_safety(
    key_color: str,
    palette: list[str] | None = None,
    *,
    threshold: float = 110.0,
) -> dict[str, Any]:
    """Emit deterministic palette-safe chroma-key advisory warnings (never alters user art)."""
    key_hex = normalize_hex_color(key_color)
    kr, kg, kb = _hex_to_rgb(key_hex)
    key_is_green = kg >= 180 and kr <= 80 and kb <= 80

    conflicting: list[dict[str, Any]] = []
    warnings: list[str] = []

    for raw_col in palette or []:
        try:
            col_hex = normalize_hex_color(raw_col)
        except Exception:
            continue
        rgb = _hex_to_rgb(col_hex)
        dist = ((rgb[0] - kr) ** 2 + (rgb[1] - kg) ** 2 + (rgb[2] - kb) ** 2) ** 0.5
        green_cyan_risk = key_is_green and _is_green_or_cyan(rgb)
        if dist <= threshold or green_cyan_risk:
            reason = "green/cyan hue close to #00FF00 key" if green_cyan_risk else f"RGB distance {dist:.1f} <= {threshold:.1f}"
            conflicting.append(
                {
                    "color": col_hex,
                    "distance": round(dist, 2),
                    "reason": reason,
                }
            )

    if conflicting:
        cols_preview = ", ".join(c["color"] for c in conflicting[:5])
        warnings.append(
            f"Palette contains {len(conflicting)} color(s) ({cols_preview}) at risk of chroma-key erosion "
            f"against {key_hex}; consider #FF00FF (magenta) or #0000FF (blue) if foreground art uses green/cyan."
        )

    alternatives: list[str] = []
    for cand in ("#FF00FF", "#0000FF", "#00FF00"):
        if cand != key_hex:
            alternatives.append(cand)

    return {
        "schema_version": ROLE_PRESET_SCHEMA_VERSION,
        "key_color": key_hex,
        "safe": not bool(conflicting),
        "conflicting_colors": conflicting,
        "warnings": warnings,
        "suggested_alternatives": alternatives,
        "advisory_only": True,
    }
