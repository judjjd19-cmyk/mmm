"""Source-only semantic authorization for transfer of canonical runtime state.

A worksheet record is a proposal, not evidence that the user requested its
operation. State-copy semantics are defined by the source/target contexts and
the transported payload, never by game-specific vocabulary.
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
    """Authorize a canonical-state handoff using only the source requirement.

    A state transfer requires the *same logical state* to be copied or handed
    off from one runtime ownership/lifetime context into a distinct context.
    Mutating one context or persisting it in-place does not create a transfer.
    This operation definition is independent of game genre and target APIs.

    Positive assertions must cite an exact user-source span and identify
    both contexts and the state payload; otherwise fail closed. Backends are
    selected separately, so a valid but unsupported transfer remains required.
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
                "Classify the REQUIRED operation from the original user feature "
                "requirement alone. A canonical-state transfer copies or hands off "
                "an existing logical state value from one runtime ownership or "
                "lifetime context into a DIFFERENT destination context, preserving "
                "that value's identity across the boundary. A modification to "
                "values within a single context, persistence input/output for the "
                "same context, and an action producing a new result are NOT "
                "automatically state transfers. Do not infer a state transfer "
                "from the presence of a variable, event, storage, or a worksheet "
                "field. Only classify player_respawn_transfer for a required "
                "state handoff from the original player to its replacement "
                "during Minecraft player respawn. Classify all other required "
                "cross-context state handoffs as other_state_transfer, regardless "
                "of current backend support. If no transfer is required, choose "
                "not_a_state_transfer and leave all other fields empty. For a "
                "positive claim, cite one EXACT contiguous quote from the "
                "original user source excerpt when supplied (otherwise from "
                "the original request). Identify the source context, destination "
                "context, and the state payload using old_runtime_owner, "
                "new_runtime_owner, and copied_state. The two contexts must "
                "represent different owners or lifetimes. Never fabricate a "
                "transfer or decide based on an authored design record."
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
        # A negative decision cannot simultaneously assert an encoded copy.
        # Treat an internally contradictory model completion as unresolved
        # rather than silently erasing an actual source-owned obligation.
        if any(str(result[field]).strip() for field in (
            "source_quote", "old_runtime_owner",
            "new_runtime_owner", "copied_state",
        )):
            raise ValueError(
                "PERSISTENCE_TRANSFER_SOURCE_CONTRADICTORY_DECISION: "
                "negative transfer classification includes positive copy evidence"
            )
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
            "claim requires an exact original source span, distinct runtime "
            "contexts and the copied state payload"
        )
    return classification
