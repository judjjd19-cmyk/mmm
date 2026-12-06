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
    return _Decisions([
        {"layout": "single"},
        {
            "source": "state",
            "state": "ship_section",
            "context": "context",
            "operator": "==",
        },
        {"source": "string"},
        {"value": value},
    ])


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
    field_schema = router.schemas[-1]["properties"]["value"]
    assert field_schema["type"] == "string"
    assert "maxLength" not in field_schema
    assert field_schema["x-mmm-token-budgeted-text"] is True
    assert "pattern" not in field_schema


def test_decoder_compatible_but_semantically_invalid_literal_is_rejected():
    router = _decisions("[not_a_scalar]")
    with pytest.raises(ValueError, match="STATE_CONDITION_DECISION_INVALID"):
        author_state_field_page(
            router,
            "Build a modular spaceship section",
            concern="transitions",
            field="guard",
            count=1,
            symbols=_SYMBOLS,
        )
    assert "pattern" not in router.schemas[-1]["properties"]["value"]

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
