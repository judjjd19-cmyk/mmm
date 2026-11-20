"""Bounded state-change transport for the canonical atomic_mutations field.

The host stores human-readable mutation intent in a string, but the model
must first enumerate independently checkable state edits. One 160-character
unconstrained narrative can silently lose a transaction's second write.
The original source remains immutable; model-authored targets are still
design candidates, never claimed as verified Java bindings.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from jsonschema import Draft202012Validator

_TARGET_MAX = 52
_CHANGE_MAX = 68
_MAX_EDITS = 4
_CONNECTIVES = frozenset({
    "and", "or", "because", "while", "when", "if", "is",
    "are", "the", "to", "of", "by", "with",
})


def mutation_edits_schema() -> dict[str, Any]:
    schema = {
        "type": "object",
        "properties": {
            "basis": {"type": "string", "enum": ["original_user_source"]},
            "edits": {
                "type": "array",
                "minItems": 1,
                "maxItems": _MAX_EDITS,
                "items": {
                    "type": "object",
                    "properties": {
                        "target": {
                            "type": "string", "minLength": 1,
                            "maxLength": _TARGET_MAX,
                        },
                        "change": {
                            "type": "string", "minLength": 1,
                            "maxLength": _CHANGE_MAX,
                        },
                    },
                    "required": ["target", "change"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["basis", "edits"],
        "additionalProperties": False,
    }
    from .model_output_atomicity_contract import (
        assert_atomic_model_schema, effective_structured_output_token_ceiling,
    )
    assert_atomic_model_schema(schema, surface="worksheet atomic mutation edits")
    effective_structured_output_token_ceiling(schema, absolute_ceiling=None)
    return schema


def render_mutation_edits(
    response: Any, schema: Mapping[str, Any],
    canonical_field: Mapping[str, Any],
) -> str | None:
    if not isinstance(response, Mapping):
        return None
    if not Draft202012Validator(schema).is_valid(response):
        return None
    from .authored_structured_design import (
        _is_model_protocol_contamination, _UNAUTHORED_TEXT,
    )
    rendered: list[str] = []
    seen: set[str] = set()
    for edit in response["edits"]:
        parts: list[str] = []
        for name, cap in (("target", _TARGET_MAX), ("change", _CHANGE_MAX)):
            value = edit[name]
            if (not isinstance(value, str) or value != value.strip()
                    or len(value) >= cap
                    or value.endswith((",", ":", ";", "-", "/", "(", "[", "{", "\\"))
                    or any(marker in value for marker in (";", "{", "}", "[", "]"))
                    or _is_model_protocol_contamination(value)
                    or value.casefold() in _UNAUTHORED_TEXT):
                return None
            closed = value.rstrip(".!?。！？").strip()
            if not closed or (name == "change" and
                              closed.rsplit(None, 1)[-1].casefold() in _CONNECTIVES):
                return None
            parts.append(closed)
        joined = parts[0] + ": " + parts[1]
        normalized = " ".join(joined.casefold().split())
        if normalized in seen:
            return None
        seen.add(normalized)
        rendered.append(joined)
    candidate = "; ".join(rendered) + "."
    return candidate if Draft202012Validator(canonical_field).is_valid(candidate) else None


__all__ = ["mutation_edits_schema", "render_mutation_edits"]
