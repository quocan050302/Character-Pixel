"""R7: Multi-phase boss factory (phase_manifest.json + phases/<phase_id>/<rev>/)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from character_pixel.config import atomic_write_json, is_valid_snake_case, parse_json_strict
from character_pixel.factory.project import load_project, project_dir_for
from character_pixel.factory.security import (
    FactoryError,
    next_revision_id,
    resolve_safe_path,
    validate_character_id,
    validate_image_file,
    validate_revision_id,
    validate_safe_relpath,
)
from character_pixel.factory.skills import load_skill_set
from character_pixel.factory.vfx_components import load_component_registry

BOSS_PHASE_SCHEMA_VERSION = "1.0.0"
_RASTER_EXTS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".webp"})


def resolve_phase_art_status(
    pdir: Path,
    phase_rec: dict[str, Any],
    *,
    build_manifest: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Derive truthful phase art_status from actual verified appearance/transition files."""
    appearance = phase_rec.get("phase_appearance_ref")
    trans_anim = phase_rec.get("transition_animation_ref")
    refs: list[tuple[str, str]] = []
    if isinstance(appearance, str) and appearance.strip():
        refs.append(("phase_appearance_ref", appearance.strip()))
    if isinstance(trans_anim, str) and trans_anim.strip():
        refs.append(("transition_animation_ref", trans_anim.strip()))

    verified: list[str] = []
    missing: list[str] = []
    invalid: list[str] = []
    placeholder_flagged = bool(
        phase_rec.get("debug_preview_only")
        or phase_rec.get("is_placeholder")
        or phase_rec.get("is_fixture")
        or str(phase_rec.get("source_kind", "")).lower()
        in ("debug_metadata", "placeholder", "synthetic_debug", "fixture", "synthetic", "mock", "fake")
    )

    known_build_states: set[str] = set()
    if isinstance(build_manifest, dict):
        known_build_states = set((build_manifest.get("states") or {}).keys())

    for ref_key, ref_val in refs:
        if "/" in ref_val or "." in Path(ref_val).name:
            try:
                resolved = resolve_safe_path(pdir, ref_val)
            except FactoryError as exc:
                invalid.append(f"{ref_key}:{exc.code}:{ref_val}")
                continue
            if not resolved.is_file():
                missing.append(f"{ref_key}:{ref_val}")
                continue
            if resolved.suffix.lower() in _RASTER_EXTS:
                try:
                    validate_image_file(resolved)
                except FactoryError as exc:
                    invalid.append(f"{ref_key}:{exc.code}:{ref_val}")
                    continue
            else:
                try:
                    if resolved.stat().st_size == 0:
                        invalid.append(f"{ref_key}:EMPTY_FILE:{ref_val}")
                        continue
                    resolved.read_bytes()
                except OSError:
                    invalid.append(f"{ref_key}:UNREADABLE_FILE:{ref_val}")
                    continue
            verified.append(f"{ref_key}:{ref_val}")
        else:
            # Non-path reference: check build state manifest
            if ref_val in known_build_states:
                verified.append(f"{ref_key}:state:{ref_val}")
            else:
                missing.append(f"{ref_key}:{ref_val}")

    if refs:
        if missing or invalid or placeholder_flagged:
            art_status = "MISSING_ART"
        else:
            art_status = "VERIFIED"
    else:
        explicit = str(phase_rec.get("art_status", "DESIGNED"))
        art_status = "MISSING_ART" if explicit == "MISSING_ART" else explicit

    return {
        "art_status": art_status,
        "has_refs": bool(refs),
        "verified_refs": verified,
        "missing_refs": missing,
        "invalid_refs": invalid,
        "placeholder_flagged": placeholder_flagged,
    }


def _manifest_path(pdir: Path) -> Path:
    return resolve_safe_path(pdir, "phase_manifest.json")


def _active_canonical(proj: dict[str, Any]) -> tuple[str | None, str | None]:
    canon_rev = proj.get("current_canonical_rev")
    canon_hash = None
    if canon_rev:
        meta = proj.get("revisions", {}).get("canonical", {}).get(canon_rev)
        if isinstance(meta, dict):
            canon_hash = meta.get("sha256")
    return canon_rev, canon_hash


def _list_phase_revs(pdir: Path, phase_id: str) -> list[str]:
    phdir = resolve_safe_path(pdir, f"phases/{phase_id}")
    if not phdir.is_dir():
        return []
    return sorted(p.name for p in phdir.iterdir() if p.is_dir() and p.name.startswith("rev_"))


def load_phase_manifest(projects_root: Path, character_id: str) -> dict[str, Any]:
    """Load phase_manifest.json (returns an empty valid manifest if not yet created)."""
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    mpath = _manifest_path(pdir)
    if not mpath.is_file():
        canon_rev, canon_hash = _active_canonical(proj)
        return {
            "schema_version": BOSS_PHASE_SCHEMA_VERSION,
            "character_id": proj["character_id"],
            "canonical_rev": canon_rev,
            "canonical_rev_hash": canon_hash,
            "phase_order": [],
            "phases": {},
        }
    try:
        data, dup_keys = parse_json_strict(mpath.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, ValueError) as exc:
        raise FactoryError("INVALID_PHASE_MANIFEST", f"Malformed phase_manifest.json: {exc}") from exc
    if dup_keys:
        raise FactoryError("INVALID_PHASE_MANIFEST", f"Duplicate keys in phase_manifest.json: {dup_keys}")
    if not isinstance(data, dict) or not isinstance(data.get("phases"), dict):
        raise FactoryError("INVALID_PHASE_MANIFEST", "phase_manifest.json must contain a 'phases' object")
    return data


def save_phase_manifest(projects_root: Path, character_id: str, data: dict[str, Any]) -> Path:
    """Persist phase_manifest.json atomically."""
    cid = validate_character_id(character_id)
    pdir = project_dir_for(projects_root, cid)
    payload = dict(data)
    payload["schema_version"] = BOSS_PHASE_SCHEMA_VERSION
    payload["character_id"] = cid
    mpath = _manifest_path(pdir)
    atomic_write_json(mpath, payload, sort_keys=True)
    return mpath


def _normalize_phase_spec(
    raw: dict[str, Any],
    *,
    phase_id: str,
    version: str,
    default_order: int,
    canonical_rev: str | None,
    canonical_hash: str | None,
    pdir: Path | None = None,
) -> dict[str, Any]:
    pid = validate_character_id(phase_id)
    ver = validate_revision_id(version)
    display_name = str(raw.get("display_name") or pid.replace("_", " ").title()).strip()
    if not display_name:
        raise FactoryError("INVALID_PHASE_SPEC", "display_name cannot be empty")

    active_skills = [validate_character_id(str(s)) for s in (raw.get("active_skill_ids") or [])]
    common_skills = [validate_character_id(str(s)) for s in (raw.get("common_skill_ids") or [])]
    next_pid = raw.get("next_phase_id")
    if next_pid is not None:
        next_pid = validate_character_id(str(next_pid))
        if next_pid == pid:
            raise FactoryError("PHASE_CYCLE", f"Phase '{pid}' cannot transition to itself")

    trans_anim = raw.get("transition_animation_ref")
    trans_vfx = raw.get("transition_vfx_ref")
    appearance = raw.get("phase_appearance_ref")
    if trans_vfx is not None:
        trans_vfx = validate_character_id(str(trans_vfx))
    if trans_anim is not None and "/" in str(trans_anim):
        validate_safe_relpath(str(trans_anim))
    if appearance is not None and "/" in str(appearance):
        validate_safe_relpath(str(appearance))

    th_in = raw.get("trigger_hint") or {}
    if not isinstance(th_in, dict):
        raise FactoryError("INVALID_PHASE_SPEC", "trigger_hint must be an object")
    trigger_hint = {
        "authoritative": False,
        "kind": str(th_in.get("kind", "hp_threshold")),
        "description": str(th_in.get("description", "Descriptive non-authoritative transition hint.")),
        "value": th_in.get("value"),
    }

    base_spec: dict[str, Any] = {
        "schema_version": BOSS_PHASE_SCHEMA_VERSION,
        "phase_id": pid,
        "version": ver,
        "order": int(raw.get("order", default_order)),
        "display_name": display_name,
        "canonical_rev": raw.get("canonical_rev", canonical_rev),
        "canonical_rev_hash": raw.get("canonical_rev_hash", canonical_hash),
        "active_skill_ids": active_skills,
        "common_skill_ids": common_skills,
        "transition_animation_ref": str(trans_anim) if trans_anim is not None else None,
        "transition_vfx_ref": str(trans_vfx) if trans_vfx is not None else None,
        "phase_appearance_ref": str(appearance) if appearance is not None else None,
        "next_phase_id": next_pid,
        "trigger_hint": trigger_hint,
        "art_status": str(raw.get("art_status", "MISSING_ART" if (appearance or trans_anim) else "DESIGNED")),
        "status": str(raw.get("status", "DESIGNED")),
        "spec_path": f"phases/{pid}/{ver}/phase.json",
    }
    if pdir is not None and (appearance or trans_anim):
        derived = resolve_phase_art_status(pdir, base_spec)
        base_spec["art_status"] = derived["art_status"]
    return base_spec


def add_phase(
    projects_root: Path,
    character_id: str,
    spec: dict[str, Any],
    *,
    allow_existing: bool = False,
) -> dict[str, Any]:
    """Add a versioned boss phase to phase_manifest.json and phases/<phase_id>/<rev>/phase.json."""
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    canon_rev, canon_hash = _active_canonical(proj)

    pid = validate_character_id(str(spec.get("phase_id", "")))
    manifest = load_phase_manifest(projects_root, character_id)
    phases = manifest.setdefault("phases", {})
    if pid in phases and not allow_existing:
        raise FactoryError("PHASE_EXISTS", f"Phase '{pid}' already exists (pass allow_existing=True to update)")

    ver = "rev_001"
    if pid in phases:
        ver = next_revision_id(_list_phase_revs(pdir, pid) or [phases[pid]["version"]])

    norm = _normalize_phase_spec(
        spec,
        phase_id=pid,
        version=ver,
        default_order=len(phases),
        canonical_rev=canon_rev,
        canonical_hash=canon_hash,
        pdir=pdir,
    )
    sp = resolve_safe_path(pdir, norm["spec_path"])
    sp.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(sp, norm, sort_keys=True)

    phases[pid] = norm
    order = list(manifest.get("phase_order", []))
    if pid not in order:
        order.append(pid)
    manifest["phase_order"] = order
    save_phase_manifest(projects_root, character_id, manifest)
    return norm


def update_phase(
    projects_root: Path,
    character_id: str,
    phase_id: str,
    updates: dict[str, Any],
    *,
    bump_revision: bool = True,
) -> dict[str, Any]:
    """Update a boss phase, bumping its version to preserve history."""
    pid = validate_character_id(phase_id)
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    canon_rev, canon_hash = _active_canonical(proj)

    manifest = load_phase_manifest(projects_root, character_id)
    phases = manifest.get("phases", {})
    if pid not in phases:
        raise FactoryError("PHASE_NOT_FOUND", f"Phase '{pid}' not found")

    prev = dict(phases[pid])
    ver = next_revision_id(_list_phase_revs(pdir, pid) or [prev["version"]]) if bump_revision else prev["version"]
    merged = {**prev, **updates, "phase_id": pid}
    if "trigger_hint" in updates and isinstance(updates["trigger_hint"], dict):
        merged["trigger_hint"] = {**prev.get("trigger_hint", {}), **updates["trigger_hint"]}

    norm = _normalize_phase_spec(
        merged,
        phase_id=pid,
        version=ver,
        default_order=int(prev.get("order", 0)),
        canonical_rev=canon_rev,
        canonical_hash=canon_hash,
        pdir=pdir,
    )
    sp = resolve_safe_path(pdir, norm["spec_path"])
    sp.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(sp, norm, sort_keys=True)

    phases[pid] = norm
    save_phase_manifest(projects_root, character_id, manifest)
    return norm


def remove_phase(
    projects_root: Path,
    character_id: str,
    phase_id: str,
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Remove a phase from phase_manifest.json (checks incoming next_phase_id refs unless force=True)."""
    pid = validate_character_id(phase_id)
    manifest = load_phase_manifest(projects_root, character_id)
    phases = manifest.get("phases", {})
    if pid not in phases:
        raise FactoryError("PHASE_NOT_FOUND", f"Phase '{pid}' not found")

    if not force:
        incoming = sorted(other for other, rec in phases.items() if rec.get("next_phase_id") == pid)
        if incoming:
            raise FactoryError(
                "PHASE_REFERENCED",
                f"Cannot remove phase '{pid}'; referenced as next_phase_id by: {incoming}",
            )

    removed = phases.pop(pid)
    manifest["phase_order"] = [x for x in manifest.get("phase_order", []) if x != pid]
    save_phase_manifest(projects_root, character_id, manifest)
    return {"ok": True, "removed": removed}


def list_phases(projects_root: Path, character_id: str) -> list[dict[str, Any]]:
    """List phases ordered by phase_order (then order field)."""
    manifest = load_phase_manifest(projects_root, character_id)
    phases = manifest.get("phases", {})
    ordered = [pid for pid in manifest.get("phase_order", []) if pid in phases]
    for pid in sorted(phases.keys()):
        if pid not in ordered:
            ordered.append(pid)
    return [dict(phases[pid]) for pid in ordered]


def validate_phase_manifest(
    projects_root: Path,
    character_id: str,
    *,
    strict_refs: bool = False,
) -> dict[str, Any]:
    """Validate boss phase DAG: cycles, next_phase_id, skill/VFX/appearance refs, and staleness."""
    proj = load_project(projects_root, character_id)
    pdir = project_dir_for(projects_root, character_id)
    manifest = load_phase_manifest(projects_root, character_id)
    phases = manifest.get("phases", {})
    _, active_canon_hash = _active_canonical(proj)

    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    stale_phases: list[str] = []
    phase_art_status: dict[str, str] = {}

    build_manifest: dict[str, Any] | None = None
    cur_build = proj.get("current_build_rev")
    if cur_build:
        bm_path = pdir / "builds" / str(cur_build) / "manifest.json"
        if bm_path.is_file():
            try:
                build_manifest = json.loads(bm_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError, ValueError):
                build_manifest = None

    skill_exists = (pdir / "skill_set.json").is_file()
    known_skills: set[str] = set()
    if skill_exists:
        known_skills = set(load_skill_set(projects_root, character_id).get("skills", {}).keys())

    reg_exists = (pdir / "component_registry.json").is_file()
    known_effects: set[str] = set()
    if reg_exists:
        known_effects = set(load_component_registry(projects_root, character_id).get("components", {}).keys())

    for pid in sorted(phases.keys()):
        rec = phases[pid]
        if not is_valid_snake_case(pid):
            errors.append({"phase_id": pid, "code": "INVALID_PHASE_ID", "message": f"Invalid phase_id {pid!r}"})

        if isinstance(rec.get("trigger_hint"), dict) and rec["trigger_hint"].get("authoritative") is True:
            errors.append(
                {"phase_id": pid, "code": "AUTHORITATIVE_HINT_FORBIDDEN", "message": "trigger_hint.authoritative must be False"}
            )

        # Next phase ref
        nxt = rec.get("next_phase_id")
        if nxt is not None and nxt not in phases:
            errors.append(
                {"phase_id": pid, "code": "MISSING_NEXT_PHASE", "message": f"next_phase_id '{nxt}' does not exist"}
            )

        # Skill refs
        for sid in [*(rec.get("active_skill_ids") or []), *(rec.get("common_skill_ids") or [])]:
            if (skill_exists or strict_refs) and sid not in known_skills:
                errors.append(
                    {"phase_id": pid, "code": "MISSING_SKILL_REF", "message": f"Skill '{sid}' not found in skill_set.json"}
                )

        # Transition VFX ref
        tvfx = rec.get("transition_vfx_ref")
        if tvfx is not None and (reg_exists or strict_refs) and tvfx not in known_effects:
            errors.append(
                {"phase_id": pid, "code": "MISSING_VFX_REF", "message": f"transition_vfx_ref '{tvfx}' not found in component_registry.json"}
            )

        # Path-like refs must stay safe & derive truthful art_status
        art_info = resolve_phase_art_status(pdir, rec, build_manifest=build_manifest)
        phase_art_status[pid] = art_info["art_status"]
        for inv in art_info["invalid_refs"]:
            parts = inv.split(":", 2)
            errors.append({"phase_id": pid, "code": parts[1] if len(parts) > 1 else "INVALID_REF_FILE", "message": f"Invalid {inv}"})
        for miss in art_info["missing_refs"]:
            ref_key, ref_val = miss.split(":", 1)
            (errors if strict_refs else warnings).append(
                {"phase_id": pid, "code": "MISSING_REF_FILE", "message": f"{ref_key} file missing: {ref_val}"}
            )

        # Staleness check
        ph_hash = rec.get("canonical_rev_hash")
        if active_canon_hash and ph_hash and ph_hash != active_canon_hash:
            stale_phases.append(pid)
            warnings.append(
                {"phase_id": pid, "code": "STALE_CANONICAL_HASH", "message": f"Phase '{pid}' locked to stale canonical hash"}
            )

    # Cycle detection & topological order on next_phase_id edges
    color: dict[str, int] = {}
    dag_order: list[str] = []

    def dfs(node: str, trail: list[str]) -> None:
        color[node] = 1
        nxt = phases.get(node, {}).get("next_phase_id")
        if nxt and nxt in phases:
            c = color.get(nxt, 0)
            if c == 1:
                errors.append(
                    {
                        "phase_id": node,
                        "code": "PHASE_CYCLE",
                        "message": f"Cycle detected in boss phase DAG: {' -> '.join([*trail, node, nxt])}",
                    }
                )
            elif c == 0:
                dfs(nxt, [*trail, node])
        color[node] = 2
        dag_order.append(node)

    for pid in sorted(phases.keys()):
        if color.get(pid, 0) == 0:
            dfs(pid, [])
    dag_order.reverse()

    return {
        "ok": not errors,
        "character_id": character_id,
        "phase_count": len(phases),
        "dag_order": dag_order,
        "stale_phases": stale_phases,
        "phase_art_status": phase_art_status,
        "errors": errors,
        "warnings": warnings,
    }
