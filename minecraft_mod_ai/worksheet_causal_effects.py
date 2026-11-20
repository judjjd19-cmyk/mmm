"""Source-bounded consequence transport for condition/result worksheet columns.

The existing condition/predicate is already a host-owned field. Reproducing
its long text as the "subject" of an unrelated 72-character proposition is a
category error: the model may fill that slot and hit its decoder cap without
authoring even one RESULT. Model only the consequences as separate complete
effect units and publish them together under the canonical target field.

This is a reusable relation between declared worksheet columns, not a
feature-specific prompt or a fixed Minecraft mechanic template.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from jsonschema import Draft202012Validator

_EFFECT_MAX_CHARS = 112
_EFFECT_MAX_ITEMS = 4
_END_CONNECTIVES = frozenset({
    "and", "or", "not", "because", "while", "when", "if",
    "is", "are", "was", "were", "a", "an", "the", "to", "of", "by",
})


def causal_effects_schema(anchor: str) -> dict[str, Any]:
    """A small bounded array; the model cannot restate the guard as a subject."""
    if not isinstance(anchor, str) or not anchor:
        raise ValueError("WORKSHEET_CAUSAL_ANCHOR_MISSING")
    schema = {
        "type": "object",
        "properties": {
            "basis": {"type": "string", "enum": [anchor]},
            "effects": {
                "type": "array",
                "items": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": _EFFECT_MAX_CHARS,
                },
                "minItems": 1,
                "maxItems": _EFFECT_MAX_ITEMS,
            },
        },
        "required": ["basis", "effects"],
        "additionalProperties": False,
    }
    from .model_output_atomicity_contract import (
        assert_atomic_model_schema, effective_structured_output_token_ceiling,
    )
    assert_atomic_model_schema(schema, surface="worksheet causal effects")
    effective_structured_output_token_ceiling(schema, absolute_ceiling=None)
    return schema


def render_causal_effects(
    response: Any, schema: Mapping[str, Any],
    canonical_field: Mapping[str, Any],
    *, antecedent: str,
) -> str | None:
    """Assemble independent observable effects, never restating the guard.

    No source quote or draft is automatically treated as a trusted answer.
    Reject a clipped effect, a duplicate, an orphan connector, or an exact
    paraphrase of the guard rather than silently inventing its consequence.
    """
    if not isinstance(response, Mapping):
        return None
    if not Draft202012Validator(schema).is_valid(response):
        return None
    from .authored_structured_design import (
        _is_model_protocol_contamination, _UNAUTHORED_TEXT,
    )
    normalized_antecedent = " ".join(antecedent.casefold().split()).rstrip(".!?。！？")
    effects: list[str] = []
    known: set[str] = set()
    for effect in response["effects"]:
        if not isinstance(effect, str) or not effect or effect != effect.strip():
            return None
        if len(effect) == _EFFECT_MAX_CHARS:
            return None
        if effect.endswith((",", ":", ";", "-", "/", "(", "[", "{", "\\")):
            return None
        clean = effect.rstrip(".!?。！？").strip()
        if not clean:
            return None
        last = clean.rsplit(None, 1)[-1].casefold()
        if (last in _END_CONNECTIVES
                or clean.casefold() in _UNAUTHORED_TEXT
                or _is_model_protocol_contamination(clean)):
            return None
        normalized = " ".join(clean.casefold().split())
        if (normalized in known
                or normalized == normalized_antecedent
                or (len(normalized) >= 16
                    and normalized in normalized_antecedent)):
            return None
        known.add(normalized)
        effects.append(clean)
    candidate = "; ".join(effects) + "."
    # The canonical field is the actual storage contract. Never clip or
    # discard effects to make an oversized result appear valid.
    if not Draft202012Validator(canonical_field).is_valid(candidate):
        return None
    return candidate


__all__ = ["causal_effects_schema", "render_causal_effects"]
