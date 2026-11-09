"""Scope authored persistence transfers to executable host event contracts.

The worksheet's 'transfers' column is free-form prose, and small planning
models sometimes fill it with normal game events such as cooking_session_started.
Such rows are NOT evidence that a player is being respawned or that state is
copied across owners. Do not turn them into a Minecraft COPY_FROM listener.

The only native transfer implemented by the state_store backend is copying
player-owned state during a player respawn. Other genuine transfer requirements
remain in the canonical plan so they cannot be claimed as implemented.
"""
from __future__ import annotations

from copy import deepcopy
import json
import re
from collections.abc import Mapping
from typing import Any


# These are *transport* event identifiers, not a keyword list used to invent
# features from the original request.
_RESPAWN_EVENT = re.compile(
    r"(?:^|[^a-z0-9])(?:player[_ -]?respawn|respawn|player[_ -]?clone|"
    r"clone[_ -]?player|death[_ -]?clone)(?:$|[^a-z0-9])",
    re.IGNORECASE,
)
_OTHER_TRANSFER_EVENT = re.compile(
    r"(?:^|[^a-z0-9])(?:dimension[_ -]?(?:change|transfer|travel)|"
    r"cross[_ -]?dimension|teleport(?:ation)?|entity[_ -]?clone|"
    r"transfer|handoff|state[_ -]?copy|inventory[_ -]?copy|"
    r"player[_ -]?death|world[_ -]?change)(?:$|[^a-z0-9])",
    re.IGNORECASE,
)
_TRANSFER_OPERATION = re.compile(
    r"(?:^|[^a-z0-9])(?:copy|clone|transfer|move[_ -]?to|"
    r"copy[_ -]?to|handoff|carry[_ -]?over|inherit|migration)(?:$|[^a-z0-9])",
    re.IGNORECASE,
)
_EXPLICIT_REQUEST = re.compile(
    # Preserve unclear rows when the source explicitly requests STATE or
    # INVENTORY transfer. Generic travel, moving, death or teleport gameplay
    # is not a persistence cloning instruction by itself.
    r"(?i)(?:respawn|리스폰|"
    r"\\b(?:state|data|inventory|items|ingredients|currency|resources)\\b"
    r"[^.\\n]{0,50}\\b(?:copy|clone|transfer|inherit|carry.?over)\\b|"
    r"\\b(?:copy|clone|transfer|inherit|carry.?over)\\b"
    r"[^.\\n]{0,50}\\b(?:state|data|inventory|items|ingredients|currency|resources|player)\\b|"
    r"(?:상태|데이터|인벤토리|아이템|재화|자원|금액|플레이어)"
    r".{0,30}(?:복사|복제|전송|옮기|이관|승계|인계|계승|유지)|"
    r"(?:복사|복제|전송|옮기|이관|승계|인계|계승)"
    r".{0,30}(?:상태|데이터|인벤토리|아이템|재화|자원|금액))",
)


def transfer_event_scope(row: Mapping[str, Any]) -> str:
    """Classify an authored row, without deriving an event or a state value."""
    event = str(row.get("event") or "").strip()
    rule = str(row.get("copy_rule") or "").strip()
    if _RESPAWN_EVENT.search(event):
        return "respawn"
    if _OTHER_TRANSFER_EVENT.search(event) or _TRANSFER_OPERATION.search(rule):
        return "other_transfer"
    return "not_a_transfer"


def normalize_transfer_obligations(
    sections: Mapping[str, Any],
    *,
    original_request: str,
) -> dict[str, Any]:
    """Remove only non-transfer worksheet artifacts unsupported by source text.

    Never drop an actual requested transfer or a transfer described by the
    authored rule. A non-transfer row has no executable copying semantics.
    """
    updated = deepcopy(dict(sections))
    persistence = updated.get("persistence")
    if not isinstance(persistence, Mapping):
        return updated
    spec = persistence.get("specification")
    if not isinstance(spec, dict):
        return updated
    rows = spec.get("transfers")
    if not isinstance(rows, list) or not rows:
        return updated
    # When the original request asks for a transfer, no heuristic removal is
    # permitted: a missing copy contract is a semantic error to repair, not
    # permission to omit requested gameplay.
    if _EXPLICIT_REQUEST.search(str(original_request)):
        return updated
    skipped: list[dict[str, Any]] = []
    kept: list[dict[str, Any]] = []
    for row in rows:
        if isinstance(row, dict) and transfer_event_scope(row) == "not_a_transfer":
            skipped.append(row)
        else:
            kept.append(row)
    if skipped:
        spec["transfers"] = kept
        import hashlib
        receipt = hashlib.sha256(json.dumps(
            skipped, ensure_ascii=False, sort_keys=True, default=str,
        ).encode("utf-8")).hexdigest()[:16]
        print(
            "PERSISTENCE_NONTRANSFER_ROWS_REJECTED: "
            f"count={len(skipped)} sha256_prefix={receipt} "
            "reason=no_copy_event_or_transfer_in_original_request",
            flush=True,
        )
    return updated


def assert_supported_transfer_coverage(
    sections: Mapping[str, Any] | None,
) -> None:
    """A state store cannot impersonate an unsupported arbitrary event hook."""
    if not isinstance(sections, Mapping):
        return
    persistence = sections.get("persistence")
    if not isinstance(persistence, Mapping):
        return
    spec = persistence.get("specification")
    if not isinstance(spec, Mapping):
        return
    rows = spec.get("transfers", ())
    if not isinstance(rows, (list, tuple)):
        raise ValueError("TYPED_STATE_TRANSFER_ROWS_INVALID")
    for index, row in enumerate(rows):
        if not isinstance(row, Mapping):
            raise ValueError(f"TYPED_STATE_TRANSFER_ROW_INVALID: {index}")
        scope = transfer_event_scope(row)
        if scope != "respawn":
            raise ValueError(
                "TYPED_STATE_TRANSFER_HOOK_UNSUPPORTED: "
                f"persistence.transfers[{index}] event={row.get('event')!r} "
                f"scope={scope}; only player respawn is implemented by "
                "the native typed state_store; this obligation cannot be "
                "counted as completed by that backend"
            )
