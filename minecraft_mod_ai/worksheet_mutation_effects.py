"""Typed atomic-mutation authoring; never ask the decoder to fill prose caps.

Only executable-shape write operations are eligible for a mutation field.
The planner's original user source and sibling designs are candidate evidence,
not proof that the generated operation has the requested meaning. Successful
schema/format checks are necessary, but NOT equivalent to verified gameplay.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from jsonschema import Draft202012Validator

_MAX_EDITS = 6
_TARGET_MAX = 64
_OPERAND_MAX = 64
_TARGET_PATTERN = r"^[A-Za-z_][A-Za-z0-9_.:-]*$"
_OPERAND_PATTERN = r"^(?:[A-Za-z0-9_][A-Za-z0-9_.:-]*|)$"
# Closed host-owned operator language, not one more free-form 'change' string.
_OPS = (
    "assign", "increase", "decrease", "insert", "delete",
    "enable", "disable", "recompute", "clear", "spawn",
    "despawn", "emit", "transfer",
)
# Without these operands the operation cannot describe a source/value flow.
_REQUIRES_OPERAND = frozenset({
    "assign", "increase", "decrease", "insert", "recompute", "transfer",
})
_NO_OPERAND = frozenset({"enable", "disable", "clear", "despawn"})


def mutation_edits_schema() -> dict[str, Any]:
    """Fully bounded typed writes, no free-form 'change' field.

    A model cannot turn a sentence that hits a maxLength into a 'valid'
    transaction simply because the constrained JSON envelope is complete.
    """
    schema = {
        "type": "object",
        "properties": {
            "basis": {"type": "string", "enum": ["original_user_source"]},
            "edits": {
                "type": "array", "minItems": 1, "maxItems": _MAX_EDITS,
                "items": {
                    "type": "object",
                    "properties": {
                        "target": {
                            "type": "string", "minLength": 1,
                            "maxLength": _TARGET_MAX,
                            "pattern": _TARGET_PATTERN,
                        },
                        "operation": {"type": "string", "enum": list(_OPS)},
                        "operand": {
                            "type": "string", "minLength": 0,
                            "maxLength": _OPERAND_MAX,
                            "pattern": _OPERAND_PATTERN,
                        },
                    },
                    "required": ["target", "operation", "operand"],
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
    assert_atomic_model_schema(schema, surface="worksheet typed atomic mutation")
    effective_structured_output_token_ceiling(schema, absolute_ceiling=None)
    return schema


def render_mutation_edits(
    response: Any, schema: Mapping[str, Any],
    canonical_field: Mapping[str, Any],
) -> str | None:
    """Render all typed write effects or none, without silent clipping."""
    if not isinstance(response, Mapping):
        return None
    if not Draft202012Validator(schema).is_valid(response):
        return None
    from .authored_structured_design import _UNAUTHORED_TEXT

    rendered: list[str] = []
    seen: set[tuple[str, str, str]] = set()
    for edit in response["edits"]:
        target, operation, operand = (
            edit["target"], edit["operation"], edit["operand"]
        )
        if (len(target) == _TARGET_MAX
                or len(operand) == _OPERAND_MAX
                or re.search(r"(.)\\1{23,}", target + operand)
                or target.casefold() in _UNAUTHORED_TEXT
                or operand.casefold() in {"todo", "unknown", "tbd", "none", "null"}):
            return None
        if operation in _REQUIRES_OPERAND and not operand:
            return None
        if operation in _NO_OPERAND and operand:
            return None
        signature = (target, operation, operand)
        if signature in seen:
            return None
        seen.add(signature)
        rendered.append(
            f"{target}: {operation}" + (f" {operand}" if operand else "")
        )
    candidate = "; ".join(rendered) + "."
    return (candidate if Draft202012Validator(canonical_field).is_valid(candidate)
            else None)


__all__ = ["mutation_edits_schema", "render_mutation_edits"]
