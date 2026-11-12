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


# The classification and proof fields are separately decoded. When a
# source does not require a transfer, no proof fields are generated at all.
# The positive-proof object is host-paged under the same global atomic bound.
_CLASSIFICATION_SCHEMA = {
    "type": "object",
    "properties": {
        "classification": _SOURCE_INTENT_SCHEMA["properties"]["classification"],
    },
    "required": ["classification"],
    "additionalProperties": False,
}
_SOURCE_PROOF_SCHEMA = {
    "type": "object",
    "properties": {
        key: value
        for key, value in _SOURCE_INTENT_SCHEMA["properties"].items()
        if key != "classification"
    },
    "required": [
        key for key in _SOURCE_INTENT_SCHEMA["required"]
        if key != "classification"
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
    from .model_output_atomicity_contract import effective_structured_output_token_ceiling

    messages = (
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
            "not_a_state_transfer. Return ONLY the classification field "
            "required by the schema, without speculating about proof fields. "
            "Never fabricate a transfer or decide based on a draft design record."
        )},
        {"role": "user", "content": request_input},
    )
    decision = generate_fixed_template_value(
        router, "planner", messages,
        response_schema=_CLASSIFICATION_SCHEMA,
        enable_tools=False,
        description="Classify source-owned state transfer intent.",
        output_token_ceiling=effective_structured_output_token_ceiling(_CLASSIFICATION_SCHEMA),
    )
    if not isinstance(decision, dict):
        raise ValueError("PERSISTENCE_TRANSFER_CLASSIFICATION_OBJECT_REQUIRED")
    classification = decision.get("classification")
    Draft202012Validator(_CLASSIFICATION_SCHEMA).validate({
        "classification": classification,
    })
    if classification == "not_a_state_transfer":
        # The real schema-constrained model cannot return proof fields on a
        # negative classification. Reject contradictory fake/legacy replies.
        if any(str(decision.get(field) or "").strip() for field in (
            "source_quote", "old_runtime_owner",
            "new_runtime_owner", "copied_state",
        )):
            raise ValueError(
                "PERSISTENCE_TRANSFER_SOURCE_CONTRADICTORY_DECISION: "
                "negative transfer classification includes positive copy evidence"
            )
        return classification

    from .bounded_structured_object import generate_bounded_fixed_object
    # Proof is a separate, source-only generation phase. In particular, it
    # must not infer old/new context identities from a model-authored transfer
    # worksheet row. The host verifies the cited span after reassembly.
    proof_messages = (
        {"role": "system", "content": (
            "The original source requirement was classified as requiring a "
            "state handoff between distinct runtime ownership/lifetime contexts "
            f"(class={classification}). Extract ONLY the remaining evidence "
            "fields requested by the active output schema. Quote one exact "
            "contiguous source passage establishing the state handoff, and "
            "give the actual old context, new context and copied state. "
            "Use the ORIGINAL user source excerpt when available, not the "
            "model-generated feature summary. Do not introduce a new operation, "
            "invent target platform APIs, or change the prior classification."
        )},
        {"role": "user", "content": request_input},
    )
    proof = generate_bounded_fixed_object(
        router, "planner", proof_messages,
        response_schema=_SOURCE_PROOF_SCHEMA,
        description="Ground positive source-owned state transfer.",
    )
    result = {"classification": classification, **proof}
    Draft202012Validator(_SOURCE_INTENT_SCHEMA).validate(result)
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
