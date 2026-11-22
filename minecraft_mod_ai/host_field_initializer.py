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
        "initializer": {"type": "string", "maxLength": 8192},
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
    """Use one bounded data decision, not a model-authored Java source frame.

    If the decision cannot produce a syntactically valid field VALUE, fail
    without substituting a default, changing the requested requirement, or
    asking for a text-only correction.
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
    response = router.generate_structured_data(
        "coder", messages, data_name=data_name + "_field_value",
        parameters=_FIELD_VALUE,
    )
    return compile_host_field_value(response, frame)
