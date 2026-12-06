"""Typed provenance for model-authored sources of derived or random values.

A value's OWNER is not its SOURCE. Replaying the seed-owner field as the
"randomness.source" description silently loses the algorithm that derives
the value. Source repair therefore uses an actual origin kind, reference and
derivation rather than another untyped subject/relation/object narrative.
"""
from __future__ import annotations
from collections.abc import Mapping
from typing import Any
from jsonschema import Draft202012Validator

_KINDS = (
    "deterministic_state",
    "seeded_random",
    "user_input",
    "external_event",
    "other",
)


def value_origin_schema(anchor: str) -> dict[str, Any]:
    if not isinstance(anchor, str) or not anchor:
        raise ValueError("WORKSHEET_ORIGIN_ANCHOR_MISSING")
    schema = {
        "type": "object",
        "properties": {
            "basis": {"type": "string", "enum": [anchor]},
            "kind": {"type": "string", "enum": list(_KINDS)},
            "reference": {"type": "string", "minLength": 1, "maxLength": 96},
            "derivation": {"type": "string", "minLength": 1, "maxLength": 128},
        },
        "required": ["basis", "kind", "reference", "derivation"],
        "additionalProperties": False,
    }
    from .model_output_atomicity_contract import (
        assert_atomic_model_schema, effective_structured_output_token_ceiling,
    )
    assert_atomic_model_schema(schema, surface="worksheet value origin")
    effective_structured_output_token_ceiling(schema, absolute_ceiling=None)
    return schema


def render_value_origin(
    answer: Any, schema: Mapping[str, Any],
    canonical_field: Mapping[str, Any], *, owner_evidence: str,
) -> str | None:
    if not isinstance(answer, Mapping):
        return None
    if not Draft202012Validator(schema).is_valid(answer):
        return None
    from .authored_structured_design import (
        _is_model_protocol_contamination, _UNAUTHORED_TEXT,
    )
    from .worksheet_semantic_completion import _is_closed_reauthored_prose
    for key in ("reference", "derivation"):
        value = answer[key]
        cap = schema["properties"][key]["maxLength"]
        # Reference is an identity, so leave its exact-cap guard in place.
        # Derivation is prose and can show closure at its own transport bound.
        is_reference = key == "reference"
        if ((is_reference and len(value) == cap)
                or value.casefold() in _UNAUTHORED_TEXT
                or _is_model_protocol_contamination(value)
                or not _is_closed_reauthored_prose(value, cap + 4 if is_reference else cap)):
            return None
    reference = answer["reference"]
    derivation = answer["derivation"]
    # A verbatim owner statement is not a derivation. Source may legitimately
    # include a symbol named *inside* the owner's declaration, so compare the
    # entire normalized statement rather than banning shared identifiers.
    normalized_owner = " ".join(owner_evidence.casefold().split()).strip(".")
    for value in (reference, derivation):
        if " ".join(value.casefold().split()).strip(".") == normalized_owner:
            return None
    candidate = (
        "kind=" + answer["kind"]
        + "; origin=" + reference
        + "; derivation=" + derivation.rstrip(".!?。！？")
        + "."
    )
    if not Draft202012Validator(canonical_field).is_valid(candidate):
        return None
    return candidate


__all__ = ["value_origin_schema", "render_value_origin"]
