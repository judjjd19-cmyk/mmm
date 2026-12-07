"""Keep local JSON decoding grammar-safe without admitting invalid literals."""

from __future__ import annotations

import json

import pytest

from minecraft_mod_ai.planner_state_authoring import author_state_field_page
from minecraft_mod_ai.structured_state_runtime import StateSymbolTable


class _Decisions:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.schemas = []

    def generate_text(self, _role, _messages, **kwargs):
        self.schemas.append(kwargs["response_schema"])
        return json.dumps(next(self.responses))


_SYMBOLS = StateSymbolTable([{
    "name": "ship_section",
    "type": "string",
    "owner": "player",
    "unit": "section_id",
    "default": "hull",
    "domain": "ship section identifiers",
}])


def _decisions(value):
    return _Decisions([{"expression": {
        "kind": "compare", "op": "==",
        "left": {"kind": "state_ref", "name": "ship_section"},
        "right": {"kind": "literal", "value": value},
    }}])


def test_literal_rhs_uses_grammar_safe_string_schema():
    router = _decisions("hull")
    result = author_state_field_page(
        router,
        "Build a modular spaceship section",
        concern="transitions",
        field="guard",
        count=1,
        symbols=_SYMBOLS,
        existing_rows=[{
            "from_state": "engineering_dock",
            "trigger": "player_selects_ship_section",
            "to_state": "ship_section_builder",
        }],
    )
    assert result["transitions"][0]["guard"]["right"] == {
        "kind": "literal", "value": "hull",
    }
    def literal_fields(shape):
        if isinstance(shape, dict):
            properties = shape.get("properties", {})
            if properties.get("kind", {}).get("const") == "literal":
                yield properties["value"]
            for item in shape.values():
                yield from literal_fields(item)
        elif isinstance(shape, list):
            for item in shape:
                yield from literal_fields(item)
    fields = list(literal_fields(router.schemas[0]))
    assert fields and all("maxLength" not in field for field in fields)
    assert any(field.get("x-mmm-token-budgeted-text") is True for field in fields)


def test_decoder_compatible_but_semantically_invalid_literal_is_rejected():
    router = _decisions("[not_a_scalar]")
    from minecraft_mod_ai.structured_output import StructuredOutputValidationError
    with pytest.raises(StructuredOutputValidationError):
        author_state_field_page(
            router,
            "Build a modular spaceship section",
            concern="transitions",
            field="guard",
            count=1,
            symbols=_SYMBOLS,
        )
    assert len(router.schemas) == 1

def test_long_scalar_comparison_retains_exact_literal():
    value = "complete scalar text " * 40
    router = _decisions(value)
    result = author_state_field_page(
        router, "Compare the source-owned text.", concern="transitions",
        field="guard", count=1, symbols=_SYMBOLS,
    )
    assert result["transitions"][0]["guard"]["right"] == {
        "kind": "literal", "value": value,
    }
