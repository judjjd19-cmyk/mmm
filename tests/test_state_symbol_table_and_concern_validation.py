from __future__ import annotations

import json

import pytest

from minecraft_mod_ai.structured_output import StructuredOutputValidationError
from minecraft_mod_ai.structured_state_runtime import (
    StateSymbolTable,
    validate_state_concern,
)


def test_state_symbol_table_basics():
    table = StateSymbolTable([
        {"name": "player_currency", "type": "int"},
        {"name": "ship_blueprint", "type": "string"},
    ])

    assert table.contains("player_currency")
    assert "ship_blueprint" in table
    assert "current_phase" not in table
    assert len(table) == 2
    assert list(table) == ["player_currency", "ship_blueprint"]

    prompt = table.prompt_text()
    assert "Canonical state symbols:" in prompt
    assert "variables:" in prompt
    assert "- player_currency" in prompt
    assert "- ship_blueprint" in prompt


def test_validate_state_concern_variables():
    # Valid variables pass
    validate_state_concern("variables", [
        {"name": "player_currency"},
        {"name": "ship_blueprint"},
    ])

    # Invalid identifier fails
    with pytest.raises(ValueError, match="STRUCTURED_STATE_VARIABLE_NAME"):
        validate_state_concern("variables", [{"name": "not an id!"}])

    # Duplicate identifier fails
    with pytest.raises(ValueError, match="STRUCTURED_STATE_VARIABLE_DUPLICATE"):
        validate_state_concern("variables", [
            {"name": "player_currency"},
            {"name": "player_currency"},
        ])


def test_validate_state_concern_transitions_with_symbols():
    symbols = StateSymbolTable([{"name": "player_currency"}, {"name": "trade_cost"}])

    # Valid guard and mutation pass
    validate_state_concern(
        "transitions",
        [{
            "from_state": "dock",
            "trigger": "buy",
            "guard": {
                "kind": "compare", "op": ">=",
                "left": {"kind": "state_ref", "name": "player_currency"},
                "right": {"kind": "state_ref", "name": "trade_cost"},
            },
            "mutation": [{
                "target": "player_currency", "operator": "-=",
                "value": {"kind": "state_ref", "name": "trade_cost"},
            }],
            "to_state": "dock",
        }],
        symbols=symbols,
    )

    # Undeclared mutation target current_phase fails immediately!
    with pytest.raises(
        ValueError,
        match="STRUCTURED_STATE_MUTATION: undeclared state variable 'current_phase'",
    ):
        validate_state_concern(
            "transitions",
            [{
                "from_state": "dock",
                "trigger": "trade",
                "guard": {"kind": "literal", "value": True},
                "mutation": [{
                    "target": "current_phase", "operator": "=",
                    "value": {"kind": "number", "value": "1"},
                }],
                "to_state": "dock",
            }],
            symbols=symbols,
        )


def test_validate_state_concern_other_mutations():
    symbols = StateSymbolTable([{"name": "score"}])

    # Valid initialization
    validate_state_concern("initialization", [{
        "initial_state": [{
            "target": "score", "operator": "=",
            "value": {"kind": "number", "value": "0"},
        }]
    }], symbols=symbols)

    # Undeclared in updates fails immediately
    with pytest.raises(ValueError, match="undeclared state variable 'ghost_var'"):
        validate_state_concern("updates", [{
            "mutation": [{
                "target": "ghost_var", "operator": "+=",
                "value": {"kind": "number", "value": "1"},
            }]
        }], symbols=symbols)

    # Undeclared in cleanup fails immediately
    with pytest.raises(ValueError, match="undeclared state variable 'ghost_var'"):
        validate_state_concern("cleanup", [{
            "action": [{
                "target": "ghost_var", "operator": "=",
                "value": {"kind": "number", "value": "0"},
            }]
        }], symbols=symbols)


def test_structured_ir_validation_and_compilation():
    from minecraft_mod_ai.structured_state_runtime import (
        compile_mutation_ir,
        compile_state_expr_ir,
        mutations_schema,
        state_expr_schema,
        validate_mutation_ir,
        validate_state_expr_ir,
    )

    symbols = StateSymbolTable([{"name": "player_currency"}, {"name": "ship_phase"}])

    # 1. Structured guard IR
    guard_ir = {
        "kind": "and",
        "terms": [
            {
                "kind": "compare",
                "op": ">=",
                "left": {"kind": "state_ref", "name": "player_currency"},
                "right": {"kind": "context_ref", "name": "cost"},
            }
        ],
    }
    validate_state_expr_ir(guard_ir, symbols=symbols)
    java_guard = compile_state_expr_ir(guard_ir, declared=set(symbols))
    assert "$mmmCompare($mmmRead(\"player_currency\", context), $mmmContext(\"cost\", context)) >= 0" in java_guard

    # 2. Structured guard with undeclared variable fails
    invalid_guard = {
        "kind": "compare",
        "op": "==",
        "left": {"kind": "state_ref", "name": "undeclared_var"},
        "right": {"kind": "literal", "value": 1},
    }
    with pytest.raises(ValueError, match="undeclared state variable 'undeclared_var'"):
        validate_state_expr_ir(invalid_guard, symbols=symbols)

    # 3. Structured mutation IR
    mutations = [
        {
            "target": "ship_phase",
            "operator": "=",
            "value": {"kind": "literal", "value": 1},
        },
        {
            "target": "player_currency",
            "operator": "-=",
            "value": {"kind": "context_ref", "name": "cost"},
        },
    ]
    validate_mutation_ir(mutations, symbols=symbols)
    java_mut = compile_mutation_ir(mutations, declared=set(symbols))
    assert 'setState("ship_phase", Double.valueOf(1), context);' in java_mut
    assert 'setState("player_currency", $mmmArithmetic("-", $mmmRead("player_currency", context), $mmmContext("cost", context)), context);' in java_mut

    # 4. Structured mutation with undeclared target fails
    invalid_mut = [
        {
            "target": "unknown_phase",
            "operator": "=",
            "value": {"kind": "literal", "value": 1},
        }
    ]
    with pytest.raises(ValueError, match="undeclared state variable 'unknown_phase'"):
        validate_mutation_ir(invalid_mut, symbols=symbols)

    # 5. Schema generates enum from symbol table
    schema_mut = mutations_schema(symbols)
    target_values = [
        branch["properties"]["target"]["const"]
        for branch in schema_mut["items"]["oneOf"]
    ]
    assert target_values == ["player_currency", "ship_phase"]

    schema_expr = state_expr_schema(symbols)
    state_ref_branch = next(
        b for b in schema_expr["oneOf"]
        if b["properties"]["kind"].get("const") == "state_ref"
    )
    assert state_ref_branch["properties"]["name"]["enum"] == ["player_currency", "ship_phase"]


def test_author_structured_sections_passes_symbols_and_fails_undeclared_early():
    from minecraft_mod_ai import authored_structured_design as design
    from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS
    from minecraft_mod_ai.worksheet_atomic_chunker import pack_section_concerns
    from jsonschema import Draft202012Validator

    prompts, schemas = [], []
    declared = {"name": "player_currency", "owner": "player", "type": "int",
                "unit": "credits", "default": "0", "domain": "nonnegative"}
    bad = {"target": "current_phase", "operator": "=", "value": {"kind": "number", "value": "1"}}

    class Router:
        def generate_text(self, role, messages, *, response_schema, **kwargs):
            assert role == "planner"
            props = response_schema["properties"]
            if "assignments" in props:
                prompts.append("\n".join(message["content"] for message in messages))
                schemas.append(response_schema)
                return json.dumps({"assignments": [bad]})
            if "additional_records" in props:
                return json.dumps({"additional_records": "0"})
            if "expression" in props:
                return json.dumps({"expression": {"kind": "literal", "value": True}})
            values = {**declared, "trigger": "trade", "owner": "player",
                      "from_state": "ready", "to_state": "ready"}
            return json.dumps({key: values[key] for key in props})

    counts = dict.fromkeys(DETAIL_RECORDS["state_model"], 0)
    counts.update(variables=1, updates=1)
    request = design._PlannerSectionRequest(
        router=Router(), prompt="Track player currency during a trade.", section="state_model",
        completed={}, media_paths=(), chunks=pack_section_concerns("state_model", record_counts=counts),
        slots=1, record_counts=counts)
    with pytest.raises(StructuredOutputValidationError, match="current_phase"):
        design._author_section(request, allow_parallel=False)
    assert len(schemas) == 2
    for schema, prompt in zip(schemas, prompts):
        assert not Draft202012Validator(schema).is_valid({"assignments": [bad]})
        assert Draft202012Validator(schema).is_valid({"assignments": [{**bad, "target": "player_currency"}]})
        assert "Canonical state symbols:" in prompt and "- player_currency" in prompt


def test_mutation_schema_resolves_symbols_before_building_value_branches():
    from minecraft_mod_ai.structured_state_runtime import (
        StateSymbolTable,
        mutations_schema,
    )

    symbols = StateSymbolTable(
        [
            {
                "name": "hull",
                "owner": "ship",
                "type": "double",
                "unit": "points",
                "default": "100",
                "domain": "0..100",
            },
            {
                "name": "status",
                "owner": "ship",
                "type": "string",
                "unit": "state",
                "default": "docked",
                "domain": "text",
            },
        ]
    )

    schema = mutations_schema(symbols)
    branches = schema["items"]["oneOf"]

    hull = next(
        branch
        for branch in branches
        if branch["properties"]["target"].get("const") == "hull"
    )
    value_branches = hull["properties"]["value"]["oneOf"]
    state_ref = next(
        branch
        for branch in value_branches
        if branch.get("properties", {}).get("kind", {}).get("const") == "state_ref"
    )

    assert state_ref["properties"]["name"]["enum"] == ["hull"]
