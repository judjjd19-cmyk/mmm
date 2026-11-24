"""Compile host-owned Java fields from a single typed value.

The field signature, initializer placement, and member boundary are compiler
responsibilities. Free-form Java declarations and prompt-based repair are not
part of this path. The source writer may supply a VALUE only; syntax and
declaration ownership are checked before any result is returned.
"""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from .first_pass_java_declarations import validate_source_frame
from .fixed_template_generation import _validate_native_arguments
from .host_callback_body import parse_expression


_FIELD_VALUE = {
    "type": "object",
    "properties": {
        "initializer": {"type": "string", "maxLength": 1024},
    },
    "required": ["initializer"],
    "additionalProperties": False,
}


def compile_host_field_value(response: Mapping[str, Any],
                             frame: Mapping[str, Any]) -> str:
    """Lower one validated value; never accept a package or second member."""
    if not isinstance(response, Mapping) or set(response) != {"initializer"}:
        raise ValueError("HOST_FIELD_VALUE_ENVELOPE_INVALID")
    value = _validate_native_arguments(response, _FIELD_VALUE)["initializer"]
    if not value.strip():
        source = frame.get("empty_value")
        if not isinstance(source, str) or not source:
            raise ValueError("HOST_FIELD_REQUIRED_INITIALIZER_MISSING")
    else:
        expression = parse_expression(value)
        source = str(frame["prefix"]) + expression + str(frame["suffix"])
    validate_source_frame(source, frame)
    return source


def author_host_field_initializer(
    router: Any, *, data_name: str, frame: Mapping[str, Any],
    field_name: str, field_type: str, obligation: str, owner: str,
    declared_members: Sequence[Mapping[str, Any]] = (),
) -> str:
    """Author one immutable-frame field using the native Java grammar.

    A JSON string schema can constrain length but not Java syntax: production
    repeatedly emitted import declarations inside an initializer. The actual
    Java grammar constrains the model's token choices, and the existing parser,
    type/compiler gates and journal still verify the complete host-owned field.
    No fallback value or unrelated declaration is synthesized.
    """
    task = {
        "target": {
            "kind": "field", "name": field_name, "type": field_type,
            "owner": owner, "initializer_optional": "empty_value" in frame,
        },
        "responsibility": str(obligation),
        "declared_members": list(declared_members)[:32],
    }
    messages = [{"role": "user", "content": json.dumps(
        task, ensure_ascii=False, default=str, sort_keys=True)}]
    fixed_frame = {
        **frame,
        "host_native_field_grammar": True,
        "host_native_field_max_initializer_chars":
            _FIELD_VALUE["properties"]["initializer"]["maxLength"],
    }
    # The existing construction journal stores only a parser-validated full
    # declaration. Reuse that transactional path rather than committing a raw
    # JSON value that might be an 'import', extra field, or other Java statement.
    source = router.generate_java_source(
        "coder", messages, data_name=data_name + "_field_source",
        source_frame=fixed_frame,
    )
    from .construction_source_repair import validate_generated_java_source
    return validate_generated_java_source(
        source, fixed_frame, fixed_frame["prefix"], fixed_frame["suffix"])
