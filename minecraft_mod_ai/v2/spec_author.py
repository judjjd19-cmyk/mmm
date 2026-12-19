"""Stage 1: Author a complete ModSpecV2 in 1 call (+ at most 1 bounded repair)."""
from __future__ import annotations

import json
import re
from typing import Any

from .spec import (
    MOD_SPEC_V2_SCHEMA,
    SUPPORTED_CODECS,
    SUPPORTED_EVENTS,
    ModSpecV2Error,
    validate_mod_spec_v2,
)

_NON_ID_RE = re.compile(r"[^a-z0-9_]+")

_SYSTEM_PROMPT = (
    "Design a complete, concrete, playable Minecraft 26.2 Fabric mod specification as a SINGLE JSON object.\n"
    "Rules:\n"
    "- schema_version must be 'mmm/mod-spec-v2'.\n"
    "- Keep IDs concise lowercase snake_case (e.g. strawberry_seeds, cooking_station).\n"
    "- Every block automatically registers its own BlockItem, so NEVER repeat a block id in items[].\n"
    "- Every cross-reference (plants_block, drop_item, effect, recipe ingredients/result, "
    "hook target_block/target_item, hook reads_state/writes_state) MUST exist in the corresponding list "
    "or use 'minecraft:<vanilla_id>'.\n"
    "- For world_state, default_literal must be valid Java syntax matching java_type "
    '(e.g. String -> "\\"SPRING\\"", int -> "0", boolean -> "false").\n'
    f"- Allowed data_components codecs: {', '.join(SUPPORTED_CODECS)}.\n"
    f"- Allowed hook events: {', '.join(SUPPORTED_EVENTS)}.\n"
    "- Keep hooks atomic: one distinct trigger/behavior per hook entry. Do NOT combine multiple triggers in one hook.\n"
    "- Return ONLY the JSON object."
)


def normalize_mod_id(raw: str | None, fallback: str = "authored_mod") -> str:
    if not raw:
        return fallback
    cleaned = _NON_ID_RE.sub("_", raw.strip().casefold()).strip("_")
    if len(cleaned) < 3 or not cleaned[0].isalpha():
        return fallback
    return cleaned[:32]


def _request_spec(router: Any, role: str, user_payload: dict[str, Any], data_name: str) -> Any:
    return router.generate_structured_data(
        role,
        [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
        ],
        data_name=data_name,
        parameters=MOD_SPEC_V2_SCHEMA,
    )


def _apply_pinned_mod_id(raw: Any, mod_id: str | None) -> Any:
    if mod_id and isinstance(raw, dict):
        return {**raw, "mod_id": normalize_mod_id(mod_id)}
    return raw


def author_mod_spec_v2(
    router: Any,
    prompt: str,
    *,
    mod_id: str | None = None,
    role: str = "planner",
) -> dict[str, Any]:
    """Generate and validate ModSpecV2 in 1 call, with at most 1 repair pass."""
    pinned = normalize_mod_id(mod_id) if mod_id else None
    payload: dict[str, Any] = {
        "user_request": prompt.strip(),
        "minecraft_version": "26.2",
        "loader": "fabric",
    }
    if pinned:
        payload["required_mod_id"] = pinned

    first = _apply_pinned_mod_id(_request_spec(router, role, payload, "v2_mod_spec"), pinned)
    try:
        return validate_mod_spec_v2(first)
    except ModSpecV2Error as exc:
        repair_payload = {
            **payload,
            "previous_spec": first,
            "validation_errors": list(exc.errors),
            "instruction": "Fix every listed validation error while preserving the user's gameplay design.",
        }
        repaired = _apply_pinned_mod_id(
            _request_spec(router, role, repair_payload, "v2_mod_spec_repair"),
            pinned,
        )
        return validate_mod_spec_v2(repaired)
