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
from .token_budgeted_text import token_budgeted_text


_FIELD_VALUE = {
    "type": "object",
    "properties": {
        "initializer": token_budgeted_text({"type": "string"}),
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


def author_host_field_initializer(router, *, data_name, frame, field_name, field_type,
                                  obligation, owner, declared_members=(),
                                  typed_compiler=None, class_headers=None):
    """Field initializers use exactly the same typed graph as other members."""
    if typed_compiler is None:
        raise ValueError("CONSTRUCTION_TYPED_MEMBER_CONTEXT_REQUIRED")
    return typed_compiler.author(router, [], data_name=data_name,
        frame=frame, owner=owner, purpose=obligation,
        declarations=declared_members, class_headers=class_headers)
