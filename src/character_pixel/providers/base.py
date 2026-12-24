"""Abstract base interface and deterministic job contracts for sprite providers."""

from __future__ import annotations

import hashlib
import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PROVIDER_MODES: tuple[str, ...] = ("agent_assisted", "offline_manual")
FAILURE_KINDS: tuple[str, ...] = ("transient", "quota", "auth", "rights", "validation", "unknown")
NON_RETRYABLE_FAILURE_KINDS: frozenset[str] = frozenset({"quota", "auth", "rights"})


ENTITY_KINDS: tuple[str, ...] = ("core", "skill", "vfx", "phase")


def compute_job_id(
    *,
    character_id: str,
    state: str,
    canonical_rev_hash: str,
    rendered_prompt: str,
    grid: str,
    attempt: int,
    mode: str,
    repair_frames: list[int] | None = None,
    raw_rev: str | None = None,
    entity_kind: str | None = None,
    skill_id: str | None = None,
    phase_id: str | None = None,
    component_id: str | None = None,
) -> str:
    """Compute a deterministic job identifier from canonical inputs.

    Optional CP-05 namespace fields (``entity_kind``, ``skill_id``, ``phase_id``,
    ``component_id``) are included only when provided so legacy job IDs remain
    byte-identical and backward-compatible.
    """
    payload: dict[str, Any] = {
        "attempt": int(attempt),
        "canonical_rev_hash": canonical_rev_hash,
        "character_id": character_id,
        "grid": grid,
        "mode": mode,
        "rendered_prompt": rendered_prompt,
        "repair_frames": sorted(int(i) for i in (repair_frames or [])),
        "state": state,
    }
    if raw_rev is not None:
        payload["raw_rev"] = str(raw_rev)
    if entity_kind is not None:
        kind = str(entity_kind).strip().lower()
        if kind not in ENTITY_KINDS:
            raise ValueError(f"entity_kind must be one of {ENTITY_KINDS}, got {entity_kind!r}")
        # Normalize "core" to the legacy (omitted) representation so existing CP-04
        # job IDs remain identical whether entity_kind is None or "core".
        if kind != "core":
            payload["entity_kind"] = kind
    if skill_id is not None:
        payload["skill_id"] = str(skill_id)
    if phase_id is not None:
        payload["phase_id"] = str(phase_id)
    if component_id is not None:
        payload["component_id"] = str(component_id)
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return f"job_{hashlib.sha256(encoded).hexdigest()[:16]}"


def classify_failure_kind(reason: str) -> str:
    """Classify a provider failure message into retryable vs immediately blocked categories."""
    low = (reason or "").lower()
    if any(tok in low for tok in ("quota", "rate limit", "rate_limit", "429", "credit", "billing", "exhausted")):
        return "quota"
    if any(tok in low for tok in ("auth", "unauthorized", "forbidden", "401", "403", "api key", "token", "login")):
        return "auth"
    if any(tok in low for tok in ("rights", "license", "copyright", "policy", "safety", "blocked content", "ip_")):
        return "rights"
    if any(tok in low for tok in ("timeout", "timed out", "connection", "502", "503", "504", "transient", "temporary", "network")):
        return "transient"
    if any(tok in low for tok in ("invalid", "hash mismatch", "sha256", "dimension", "schema", "corrupt")):
        return "validation"
    return "unknown"


@dataclass
class ProviderResult:
    ok: bool
    status: str
    output_path: Path | None = None
    message: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


class SpriteProvider(ABC):
    """Base contract for optional sprite sheet authoring providers."""

    name: str = "base"
    mode: str = "offline_manual"

    @abstractmethod
    def is_available(self) -> bool:
        """Return True if this provider can execute directly in the current local environment."""

    @abstractmethod
    def describe(self) -> dict[str, Any]:
        """Return non-secret metadata describing provider readiness."""

    @abstractmethod
    def request_sheet(
        self,
        *,
        character_id: str,
        state: str,
        grid: str,
        prompt: str,
        reference_path: Path | None,
        output_path: Path,
        key_color: str = "#00FF00",
    ) -> ProviderResult:
        """Produce a raw sprite sheet or emit a structured offline handoff artifact."""
