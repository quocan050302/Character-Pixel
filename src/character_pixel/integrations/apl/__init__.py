"""APL downstream integration bridge (plan/verify/sandbox-apply/rollback).

All inspection, planning, and verification functions are strictly read-only.
Mutation requires an explicit sandbox confirmation flag and sandbox marker.
"""

from character_pixel.integrations.apl.applier import (
    apply_apl_plan,
    rollback_apl_receipt,
)
from character_pixel.integrations.apl.contract import (
    APL_BRIDGE_VERSION,
    APL_CONTRACT_VERSION,
    PLAN_SCHEMA_VERSION,
    RECEIPT_SCHEMA_VERSION,
    SANDBOX_MARKER_FILENAME,
    SUPPORTED_PROFILES,
)
from character_pixel.integrations.apl.planner import (
    inspect_game_repo,
    plan_apl_integration,
    verify_apl_plan,
)
from character_pixel.integrations.apl.runtime_consumer import (
    consume_runtime_package,
)

__all__ = [
    "APL_BRIDGE_VERSION",
    "APL_CONTRACT_VERSION",
    "PLAN_SCHEMA_VERSION",
    "RECEIPT_SCHEMA_VERSION",
    "SANDBOX_MARKER_FILENAME",
    "SUPPORTED_PROFILES",
    "inspect_game_repo",
    "plan_apl_integration",
    "verify_apl_plan",
    "apply_apl_plan",
    "rollback_apl_receipt",
    "consume_runtime_package",
]
