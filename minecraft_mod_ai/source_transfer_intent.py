"""Independent source-only authority for runtime owner-identity transfers.

A worksheet row containing a copy_rule is not evidence that the user
requested a state transfer. Positive proof must come from the original
feature requirement alone, never from the model-authored transfer record.
"""
from __future__ import annotations

import json
import re
from typing import Any

from jsonschema import Draft202012Validator


TRANSFER_INTENT_CLASSES = (
    "not_a_state_transfer",
    "player_respawn_transfer",
    "other_state_transfer",
)

_SOURCE_INTENT_SCHEMA = {
    "type": "object",
    "properties": {
        "classification": {
            "type": "string", "enum": list(TRANSFER_INTENT_CLASSES),
        },
        "source_quote": {"type": "string", "maxLength": 300},
        "old_runtime_owner": {"type": "string", "maxLength": 160},
        "new_runtime_owner": {"type": "string", "maxLength": 160},
        "copied_state": {"type": "string", "maxLength": 160},
    },
    "required": [
        "classification", "source_quote", "old_runtime_owner",
        "new_runtime_owner", "copied_state",
    ],
    "additionalProperties": False,
}


def _source_quote_is_verbatim(source: str, quote: str) -> bool:
    tokens = quote.split()
    if not tokens:
        return False
    pattern = r"\s+".join(re.escape(token) for token in tokens)
    return re.search(pattern, source) is not None


def classify_source_transfer_intent(
    router: Any,
    source_requirement: str,
    *,
    original_source_excerpt: str | None = None,
) -> str:
    """Authorize an owner-identity copy using ONLY the original requirement.

    Updating a value of the same world/player, writing a save file, changing
    a calendar phase, transferring an item, or executing a recipe is not a
    transfer across distinct runtime-owner identities. Classification never
    uses the worksheet's event or copy_rule as source evidence.

    For genuine positive obligations require a grounded verbatim source quote
    and a described old owner, new owner and payload. If a model cannot
    ground a positive claim, fail closed instead of assigning a runtime hook.
    """
    source = str(source_requirement or "").strip()
    if not source:
        raise ValueError("PERSISTENCE_TRANSFER_SOURCE_UNRESOLVED")
    # A model-authored feature summary is useful for relevance but it is
    # not itself original user evidence. Where available, require an
    # exact citation to the actual source span from the user request.
    original_excerpt = str(original_source_excerpt or "").strip()
    evidence_source = original_excerpt or source
    request_input = (
        json.dumps({
            "active_feature_statement": source,
            "original_user_source_excerpt": original_excerpt,
        }, ensure_ascii=False, sort_keys=True)
        if original_excerpt else source
    )
    from .fixed_template_generation import generate_fixed_template_value
    from .model_output_atomicity_contract import structured_output_token_ceiling

    result = generate_fixed_template_value(
        router, "planner",
        (
            {"role": "system", "content": (
                "Decide from ONLY the supplied original user feature requirement "
                "whether it explicitly requires state values to be COPIED from "
                "one runtime owner identity to a DIFFERENT replacement owner "
                "identity across an owner lifecycle. Do not infer a transfer "
                "from ordinary variable updates, saving/loading, modifying "
                "world state, changing seasons, changing inventory contents, "
                "crafting, or event handling. An ordinary event affecting the "
                "SAME owner does not create a new owner identity. "
                "Classify player_respawn_transfer only for state carried from "
                "the old player to the replacement player on Minecraft respawn; "
                "other_state_transfer only for a different genuinely required "
                "owner-identity copy. Otherwise classify not_a_state_transfer. "
                "For NOT a transfer, put empty strings in all other fields. "
                "For a genuine transfer, quote one contiguous exact span of the "
                "ORIGINAL USER SOURCE EXCERPT, when provided, establishing "
                "this active feature's copy obligation (not another feature), "
                "and identify the old owner, replacement owner and exact state "
                "copied. Do not invent an obligation or derive one from a "
                "worksheet record (none is provided)."
            )},
            {"role": "user", "content": request_input},
        ),
        response_schema=_SOURCE_INTENT_SCHEMA,
        enable_tools=False,
        description="Independent source-only state owner transfer intent.",
        output_token_ceiling=structured_output_token_ceiling(_SOURCE_INTENT_SCHEMA),
    )
    Draft202012Validator(_SOURCE_INTENT_SCHEMA).validate(result)
    classification = result["classification"]
    if classification == "not_a_state_transfer":
        return classification
    quote = result["source_quote"].strip()
    old = result["old_runtime_owner"].strip()
    new = result["new_runtime_owner"].strip()
    state = result["copied_state"].strip()
    if (
        not _source_quote_is_verbatim(evidence_source, quote)
        or not old or not new or not state
        or old.casefold() == new.casefold()
    ):
        raise ValueError(
            "PERSISTENCE_TRANSFER_SOURCE_PROOF_INVALID: positive transfer "
            "claim requires an exact original source span, distinct owner "
            "identities and the copied state payload"
        )
    return classification
