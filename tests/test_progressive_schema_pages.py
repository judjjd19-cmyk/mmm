"""Schema pagination should combine bounded scalar fields in progressive mode."""
from __future__ import annotations

import os
from unittest.mock import patch

from minecraft_mod_ai.first_pass_java_source import _one_structured_action


class ScalarRouter:
    def __init__(self):
        self.calls = []

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        self.calls.append((data_name, list(parameters["properties"])))
        result = {}
        for key, schema in parameters["properties"].items():
            if schema.get("type") == "boolean":
                result[key] = False
            elif schema.get("type") == "integer":
                result[key] = 1
            elif schema.get("type") == "string":
                result[key] = schema["enum"][0] if schema.get("enum") else key + "_value"
            elif "const" in schema:
                result[key] = schema["const"]
            else:
                raise AssertionError((key, schema))
        return result


def test_grouped_schema_produces_exact_fields_in_two_calls():
    router = ScalarRouter()
    fields = {
        "visibility": {"type": "string", "enum": ["public", "private"]},
        "static": {"type": "boolean"},
        "final": {"type": "boolean"},
        "return_type": {"type": "string"},
        "type_parameters": {"type": "string"},
        "name": {"type": "string"},
    }
    schema = {
        "type": "object", "properties": fields,
        "required": list(fields), "additionalProperties": False,
    }
    with patch.dict(os.environ, {"MMM_PROGRESSIVE_BUILDS": "1"}):
        result = _one_structured_action(
            router, [{"role": "user", "content": "test"}],
            name="submit_java_declaration_1", schema=schema, page_structure=True,
        )
    assert list(result) == list(fields)
    assert result["visibility"] == "public"
    assert result["static"] is False
    assert len(router.calls) == 2
    assert len(router.calls[0][1]) == 4
    assert len(router.calls[1][1]) == 2


def test_legacy_scalar_pages_remain_unchanged_when_disabled():
    router = ScalarRouter()
    fields = {"a": {"type": "string"}, "b": {"type": "boolean"},
              "c": {"type": "integer"}}
    schema = {"type": "object", "properties": fields, "required": list(fields),
              "additionalProperties": False}
    with patch.dict(os.environ, {"MMM_PROGRESSIVE_BUILDS": "off"}):
        result = _one_structured_action(
            router, [{"role": "user", "content": "test"}],
            name="legacy", schema=schema, page_structure=True,
        )
    assert set(result) == set(fields)
    assert len(router.calls) == 3
