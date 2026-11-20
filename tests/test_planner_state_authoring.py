from __future__ import annotations

import json

import pytest

from minecraft_mod_ai.model_output_atomicity_contract import effective_model_transport_schema
from minecraft_mod_ai.structured_output import StructuredOutputValidationError

from minecraft_mod_ai.planner_state_authoring import (
    author_state_field_page,
    author_state_semantic_page,
)
from minecraft_mod_ai.structured_state_runtime import (
    StateSymbolTable,
    compile_mutation_ir,
    compile_state_expr_ir,
    state_concern_schema,
    state_variable_default_schema,
)


class StateChoices:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = []

    def generate_text(self, role, messages, **kwargs):
        self.calls.append(kwargs)
        return json.dumps(next(self.responses))


def _symbols():
    return StateSymbolTable([
        {
            "name": "hull",
            "owner": "ship",
            "type": "double",
            "unit": "points",
            "default": "100",
            "domain": "0..100",
        }
    ])


def test_mutation_page_preserves_canonical_typed_ir():
    mutation = [
        {
            "target": "hull",
            "operator": "=",
            "value": {"kind": "number", "value": "100"},
        }
    ]
    router = StateChoices([
        {"count": "one"},
        {"target": "hull"},
        {"operator": "="},
        {"source": "number"},
        {"value": "100"},
    ])

    result = author_state_field_page(
        router,
        "Repair the ship hull.",
        concern="updates",
        field="mutation",
        count=1,
        symbols=_symbols(),
        existing_rows=[{"trigger": "repair", "owner": "server"}],
    )

    assert result == {"updates": [{"mutation": mutation}]}
    assert 'setState("hull", Double.valueOf("100"), context);' == compile_mutation_ir(
        mutation,
        declared={"hull"},
    )
    assert len(router.calls) == 5


def test_expression_page_preserves_canonical_typed_ir():
    guard = {
        "kind": "compare",
        "op": ">",
        "left": {"kind": "state_ref", "name": "hull"},
        "right": {"kind": "number", "value": "0"},
    }
    router = StateChoices([
        {"layout": "single"},
        {
            "source": "state",
            "state": "hull",
            "context": "context",
            "operator": ">",
        },
        {"source": "number"},
        {"value": "0"},
    ])

    result = author_state_field_page(
        router,
        "Launch only while hull is positive.",
        concern="transitions",
        field="guard",
        count=1,
        symbols=_symbols(),
        existing_rows=[{"from_state": "docked", "trigger": "launch", "to_state": "space"}],
    )

    assert result == {"transitions": [{"guard": guard}]}
    compiled = compile_state_expr_ir(guard, declared={"hull"})
    assert '$mmmRead("hull", context)' in compiled
    assert "$mmmCompare" in compiled
    assert len(router.calls) == 4
    assert all(
        "oneOf" not in json.dumps(call["response_schema"])
        for call in router.calls
    )


def test_empty_mutation_is_explicit_empty_list():
    router = StateChoices([{"count": "zero"}])

    result = author_state_field_page(
        router,
        "No state mutation is needed on cleanup.",
        concern="cleanup",
        field="action",
        count=1,
        symbols=_symbols(),
        existing_rows=[{"event": "shutdown", "retained_state": "hull"}],
    )

    assert result == {"cleanup": [{"action": []}]}


def test_mutation_transport_constrains_targets_to_declared_symbols():
    router = StateChoices([
        {"count": "one"},
        {"target": "hull"},
        {"operator": "="},
        {"source": "number"},
        {"value": "100"},
    ])

    result = author_state_field_page(
        router,
        "Update hull.",
        concern="updates",
        field="mutation",
        count=1,
        symbols=_symbols(),
    )

    assert result["updates"][0]["mutation"][0]["value"] == {
        "kind": "number", "value": "100"
    }
    target_schema = router.calls[1]["response_schema"]
    assert target_schema["properties"]["target"]["enum"] == ["hull"]
    # 'hull = hull' cannot count as a gameplay state change.
    value_source_schema = router.calls[3]["response_schema"]
    assert "state" not in value_source_schema["properties"]["source"]["enum"]
    assert all(
        "oneOf" not in json.dumps(call["response_schema"])
        for call in router.calls
    )


def test_variable_default_schema_is_narrowed_from_fixed_type():
    item_schema = state_concern_schema("variables")
    router = StateChoices([{"default": "0"}])

    result = author_state_semantic_page(
        router,
        "Track hull.",
        concern="variables",
        fields=("default",),
        count=1,
        item_schema=item_schema,
        existing_rows=[{"name": "hull", "type": "double"}],
    )

    assert result == {"variables": [{"default": "0"}]}
    default_schema = router.calls[0]["response_schema"]["properties"]["default"]
    semantic = state_variable_default_schema("double")
    projected = effective_model_transport_schema({
        "type": "object",
        "properties": {"default": semantic},
        "required": ["default"],
        "additionalProperties": False,
    })["properties"]["default"]
    assert default_schema == projected
    assert semantic["pattern"]  # Host validation retains the strict numeric pattern.


def test_boolean_default_enum_is_enforced_at_model_boundary():
    item_schema = state_concern_schema("variables")
    router = StateChoices([{"default": "false"}])

    result = author_state_semantic_page(
        router,
        "Track whether the ship is docked.",
        concern="variables",
        fields=("default",),
        count=1,
        item_schema=item_schema,
        existing_rows=[{"name": "docked", "type": "boolean"}],
    )

    assert result == {"variables": [{"default": "false"}]}
    default_schema = router.calls[0]["response_schema"]["properties"]["default"]
    assert default_schema["enum"] == ["true", "false"]


def test_invalid_numeric_default_is_rejected_before_merge():
    item_schema = state_concern_schema("variables")
    router = StateChoices([{"default": "not-a-number"}])

    with pytest.raises((ValueError, StructuredOutputValidationError)):
        author_state_semantic_page(
            router,
            "Track hull.",
            concern="variables",
            fields=("default",),
            count=1,
            item_schema=item_schema,
            existing_rows=[{"name": "hull", "type": "double"}],
        )


def test_malformed_boolean_default_is_rejected_by_transport_schema():
    item_schema = state_concern_schema("variables")
    router = StateChoices([{"default": "'}> false"}])

    with pytest.raises((ValueError, StructuredOutputValidationError)):
        author_state_semantic_page(
            router,
            "Track whether the ship is docked.",
            concern="variables",
            fields=("default",),
            count=1,
            item_schema=item_schema,
            existing_rows=[{"name": "docked", "type": "boolean"}],
        )


def test_duplicate_variable_names_are_host_deduplicated_without_retry():
    item_schema = state_concern_schema("variables")
    router = StateChoices([
        {"name": "state_model"},
        {"name": "state_model"},
        {"name": "state_model"},
    ])

    result = author_state_semantic_page(
        router,
        "Track three independent mutable values.",
        concern="variables",
        fields=("name",),
        count=3,
        item_schema=item_schema,
        existing_rows=[
            {"type": "double", "owner": "ship", "unit": "points", "domain": "hull integrity"},
            {"type": "double", "owner": "ship", "unit": "points", "domain": "shield strength"},
            {"type": "double", "owner": "ship", "unit": "units", "domain": "fuel reserve"},
        ],
    )

    assert result == {
        "variables": [
            {"name": "hull_integrity"},
            {"name": "shield_strength"},
            {"name": "fuel_reserve"},
        ]
    }
    assert len(router.calls) == 3

def test_boolean_conjunction_is_host_lowered_from_atomic_decisions():
    symbols = StateSymbolTable([
        {
            "name": "interstellar_trade_hub",
            "owner": "server",
            "type": "boolean",
            "unit": "flag",
            "default": "false",
            "domain": "trade hub availability",
        },
        {
            "name": "spacecraft_unlocked",
            "owner": "server",
            "type": "boolean",
            "unit": "flag",
            "default": "false",
            "domain": "spacecraft progression unlock",
        },
    ])
    router = StateChoices([
        {"layout": "and"},
        {
            "source": "state",
            "state": "interstellar_trade_hub",
            "context": "context",
            "operator": "truthy",
        },
        {
            "source": "state",
            "state": "spacecraft_unlocked",
            "context": "context",
            "operator": "truthy",
        },
    ])

    result = author_state_field_page(
        router,
        "Trading requires the hub and spacecraft unlock.",
        concern="invariants",
        field="condition",
        count=1,
        symbols=symbols,
        existing_rows=[{"enforcement": "deny trading until both flags are active"}],
    )

    assert result == {
        "invariants": [
            {
                "condition": {
                    "kind": "and",
                    "terms": [
                        {"kind": "state_ref", "name": "interstellar_trade_hub"},
                        {"kind": "state_ref", "name": "spacecraft_unlocked"},
                    ],
                }
            }
        ]
    }
    assert len(router.calls) == 3
    assert all(
        "terms" not in call["response_schema"].get("properties", {})
        for call in router.calls
    )

def test_boolean_condition_is_host_lowered_from_atomic_choice():
    router = StateChoices([
        {"layout": "single"},
        {
            "source": "false",
            "state": "hull",
            "context": "context",
            "operator": "truthy",
        },
    ])

    result = author_state_field_page(
        router,
        "This condition is explicitly false.",
        concern="invariants",
        field="condition",
        count=1,
        symbols=_symbols(),
        existing_rows=[{"enforcement": "disabled"}],
    )

    assert result == {
        "invariants": [{"condition": {"kind": "literal", "value": False}}]
    }
    assert len(router.calls) == 2
    left_schema = router.calls[1]["response_schema"]
    assert left_schema["properties"]["source"]["enum"] == [
        "state",
        "context",
        "true",
        "false",
    ]
    assert "terms" not in left_schema["properties"]

def test_condition_model_schemas_never_request_guard_or_ast_wrappers():
    router = StateChoices([
        {"layout": "single"},
        {
            "source": "state",
            "state": "hull",
            "context": "context",
            "operator": "truthy",
        },
    ])

    author_state_field_page(
        router,
        "Guard on hull state.",
        concern="transitions",
        field="guard",
        count=1,
        symbols=_symbols(),
        existing_rows=[{"from_state": "a", "trigger": "tick", "to_state": "b"}],
    )

    forbidden = {"guard", "condition", "kind", "left", "right", "terms"}
    for call in router.calls:
        properties = set(call["response_schema"].get("properties", {}))
        assert not (properties & forbidden)



def test_credit_unit_corrects_text_type_before_any_state_default():
    item_schema = state_concern_schema("variables")
    router = StateChoices([
        {"type": "string", "owner": "player", "unit": "credits"},
        {"type": "int"},
    ])
    budget = []
    result = author_state_semantic_page(
        router,
        "Players pay numeric credits for upgrades.",
        concern="variables",
        fields=("type", "owner", "unit"),
        count=1,
        item_schema=item_schema,
        on_additional_call=lambda: budget.append("correction"),
    )
    assert result == {"variables": [
        {"type": "int", "owner": "player", "unit": "credits"}
    ]}
    assert router.calls[1]["response_schema"]["properties"]["type"]["enum"] == [
        "int", "long", "double"
    ]
    assert budget == ["correction"]


def test_single_state_variable_cannot_be_compared_to_itself():
    router = StateChoices([
        {"layout": "single"},
        {"source": "state", "state": "hull", "context": "context", "operator": ">="},
        {"source": "number"},
        {"value": "1"},
    ])
    result = author_state_field_page(
        router,
        "Launch with positive hull health.",
        concern="transitions", field="guard", count=1,
        symbols=_symbols(),
    )
    assert result["transitions"][0]["guard"]["right"] == {
        "kind": "number", "value": "1"
    }
    # The model never receives an option to choose hull as both operands.
    assert "state" not in router.calls[2]["response_schema"]["properties"]["source"]["enum"]


def test_string_currency_ordering_rejected_before_right_operand_authoring():
    symbols = StateSymbolTable([{
        "name": "player_credits", "type": "string",
        "owner": "player", "unit": "credits", "default": "0", "domain": "credits"
    }])
    router = StateChoices([
        {"layout": "single"},
        {"source": "state", "state": "player_credits",
         "context": "context", "operator": ">="},
    ])
    with pytest.raises(ValueError, match="STATE_GUARD_NONNUMERIC_ORDERING"):
        author_state_field_page(
            router, "Buy a spaceship", concern="transitions",
            field="guard", count=1, symbols=symbols,
        )
    assert len(router.calls) == 2


def test_comparison_rhs_allows_only_distinct_compatible_state():
    symbols = StateSymbolTable([
        {"name": "hull", "type": "double", "owner": "ship", "unit": "points", "default": "100", "domain": "0..100"},
        {"name": "fuel", "type": "double", "owner": "ship", "unit": "points", "default": "25", "domain": "0..100"},
        {"name": "ship_name", "type": "string", "owner": "ship", "unit": "text", "default": "rocket", "domain": "names"},
    ])
    router = StateChoices([
        {"layout": "single"},
        {"source": "state", "state": "hull", "context": "context", "operator": ">="},
        {"source": "state"},
        {"value": "fuel"},
    ])
    result = author_state_field_page(
        router, "Compare hull and fuel", concern="transitions",
        field="guard", count=1, symbols=symbols,
    )
    assert result["transitions"][0]["guard"]["right"] == {
        "kind": "state_ref", "name": "fuel"
    }
    value_schema = router.calls[3]["response_schema"]
    assert value_schema["properties"]["value"]["enum"] == ["fuel"]


def test_log31_string_state_nonnumeric_ordering_recovers_numeric_guard():
    """A wrong initial symbol choice must not abort a valid numeric invariant."""
    symbols = StateSymbolTable([
        {"name": "ship_section", "type": "string", "owner": "player",
         "unit": "section_id", "default": "hull", "domain": "ship section"},
        {"name": "credits", "type": "int", "owner": "player",
         "unit": "credits", "default": "100", "domain": "available credits"},
    ])
    router = StateChoices([
        {"layout": "single"},
        {"source": "state", "state": "ship_section",
         "context": "player.credits", "operator": "<"},
        {"source": "state", "state": "credits",
         "context": "player.credits", "operator": "<"},
        {"source": "number"},
        {"value": "20"},
    ])
    result = author_state_field_page(
        router, "Reject purchases if credits are less than the cost.",
        concern="invariants", field="condition", count=1,
        symbols=symbols,
        existing_rows=[{"enforcement": "Insufficient credits blocks purchase"}],
    )
    expr = result["invariants"][0]["condition"]
    assert expr == {
        "kind": "compare", "op": "<",
        "left": {"kind": "state_ref", "name": "credits"},
        "right": {"kind": "number", "value": "20"},
    }
    repair = router.calls[2]["response_schema"]
    assert repair["properties"]["source"]["enum"] == ["state", "context"]
    assert repair["properties"]["state"]["enum"] == ["credits"]
    assert repair["properties"]["operator"]["enum"] == ["<"]
    assert all("oneOf" not in json.dumps(call["response_schema"])
               for call in router.calls)


def test_log31_string_only_state_repairs_to_numeric_context_without_coercion():
    symbols = StateSymbolTable([
        {"name": "ship_section", "type": "string", "owner": "player",
         "unit": "section_id", "default": "hull", "domain": "ship section"},
    ])
    router = StateChoices([
        {"layout": "single"},
        {"source": "state", "state": "ship_section",
         "context": "player.credits", "operator": "<"},
        {"source": "context", "state": "ship_section",
         "context": "player.credits", "operator": "<"},
        {"source": "number"},
        {"value": "20"},
    ])
    result = author_state_field_page(
        router, "Reject purchases if available credits are less than the cost.",
        concern="invariants", field="condition", count=1,
        symbols=symbols,
    )
    expr = result["invariants"][0]["condition"]
    assert expr["op"] == "<"
    assert expr["left"] == {"kind": "context_ref", "name": "player.credits"}
    assert router.calls[2]["response_schema"]["properties"]["source"]["enum"] == ["context"]


def test_log31_repair_cannot_reintroduce_nonnumeric_state_as_context():
    symbols = StateSymbolTable([
        {"name": "ship_section", "type": "string", "owner": "player",
         "unit": "section_id", "default": "hull", "domain": "ship section"},
    ])
    router = StateChoices([
        {"layout": "single"},
        {"source": "state", "state": "ship_section",
         "context": "player.credits", "operator": "<"},
        {"source": "context", "state": "ship_section",
         "context": "ship_section", "operator": "<"},
    ])
    with pytest.raises(ValueError, match="STATE_GUARD_NUMERIC_LEFT_REPAIR_FAILED"):
        author_state_field_page(
            router, "Reject invalid purchase", concern="invariants",
            field="condition", count=1, symbols=symbols,
        )


def test_state_mutation_can_express_three_or_more_atomic_assignments():
    symbols = StateSymbolTable([
        {"name": "fuel", "owner": "ship", "type": "int",
         "unit": "units", "default": "0", "domain": "0..100"},
        {"name": "heat", "owner": "ship", "type": "int",
         "unit": "units", "default": "0", "domain": "0..100"},
        {"name": "shield", "owner": "ship", "type": "int",
         "unit": "units", "default": "0", "domain": "0..100"},
    ])
    responses = [{"count": "three_or_more"}]
    for name in ("fuel", "heat", "shield"):
        responses.extend([
            {"target": name},
            {"operator": "="},
            {"source": "number"},
            {"value": "1"},
        ])
    responses.append({"more": False})
    coder = StateChoices(responses)
    result = author_state_field_page(
        coder, "When launching: set fuel, heat and shield to one.",
        concern="updates", field="mutation", count=1, symbols=symbols,
        existing_rows=[{"trigger": "launch", "owner": "ship"}],
    )
    assert [row["target"] for row in result["updates"][0]["mutation"]] == [
        "fuel", "heat", "shield",
    ]
    assert len(coder.calls) == 14



def _state_field_page_schema(concern, fields):
    from minecraft_mod_ai.worksheet_atomic_chunker import (
        WorksheetConcernChunk, worksheet_chunk_schema,
    )
    chunk = WorksheetConcernChunk((concern,), {concern: tuple(fields)})
    return worksheet_chunk_schema(
        "state_model", chunk, record_counts={concern: 1},
    )["properties"][concern]["items"]


def test_state_invariant_prose_uses_canonical_model_capacity_and_closure():
    # Reproduces the actual log-23 state.invariants.enforcement text that
    # previously ended at the hard decoder maxLength of 160 with "by ".
    bad = (
        "Reject planting when crop.season != active_season; reject cooking "
        "when recipe.season != active_season; on season change recompute "
        "unlocked crops and recipes by "
    )
    assert len(bad) == 160
    valid = (
        "When a requested operation violates the current authoritative "
        "state condition, reject the operation, keep all mutable world "
        "state unchanged, and report the rejected condition to the caller."
    )
    assert len(valid) > 160
    router = StateChoices([
        {"enforcement": bad},
        {"enforcement": valid},
    ])
    calls = []
    value = author_state_semantic_page(
        router, "Implement world-state invariants for a generic mod.",
        concern="invariants", fields=("enforcement",), count=1,
        item_schema=_state_field_page_schema(
            "invariants", ("enforcement",),
        ),
        existing_rows=[{}],
        on_additional_call=lambda: calls.append("semantic_retry"),
    )
    assert value == {"invariants": [{"enforcement": valid}]}
    assert calls == ["semantic_retry"]
    assert len(router.calls) == 2
    assert all(
        call["response_schema"]["properties"]["enforcement"]["maxLength"] == 512
        for call in router.calls
    )


def test_state_invariant_second_open_draft_fails_without_partial_publication():
    bad = "The controller recomputes all derived state by "
    router = StateChoices([{"enforcement": bad}, {"enforcement": bad}])
    with pytest.raises(ValueError, match="STATE_SEMANTIC_PROSE_INCOMPLETE"):
        author_state_semantic_page(
            router, "Implement stable invariants for a generic mod.",
            concern="invariants", fields=("enforcement",), count=1,
            item_schema=_state_field_page_schema(
                "invariants", ("enforcement",),
            ),
            existing_rows=[{}],
        )
    assert len(router.calls) == 2


def test_state_concurrency_prose_widens_without_mutating_literal_owner_fields():
    long_rule = (
        "Reject reentrant execution while an authoritative state transaction "
        "is active, and release ownership only after the previous mutation "
        "has atomically committed or rolled back."
    )
    assert len(long_rule) > 160
    router = StateChoices([{
        "entry_path": "state_transaction_listener",
        "reentrancy_rule": long_rule,
    }])
    value = author_state_semantic_page(
        router, "Ensure state mutation is atomic.",
        concern="concurrency",
        fields=("entry_path", "reentrancy_rule"), count=1,
        item_schema=_state_field_page_schema(
            "concurrency", ("entry_path", "reentrancy_rule"),
        ),
    )
    schema = router.calls[0]["response_schema"]["properties"]
    assert schema["entry_path"]["maxLength"] == 160
    assert schema["reentrancy_rule"]["maxLength"] == 512
    assert value["concurrency"][0]["reentrancy_rule"] == long_rule


def test_state_model_semantic_role_registry_preserves_executable_and_literal_fields():
    from minecraft_mod_ai.worksheet_field_semantics import semantic_field_kind
    assert semantic_field_kind("state_model", "invariants", "enforcement") == "prose"
    assert semantic_field_kind("state_model", "concurrency", "reentrancy_rule") == "prose"
    for concern, field in [
        ("invariants", "condition"),
        ("transitions", "guard"),
        ("transitions", "mutation"),
        ("variables", "name"),
        ("variables", "type"),
        ("variables", "default"),
        ("updates", "mutation"),
        ("cleanup", "action"),
        ("concurrency", "ownership"),
    ]:
        assert semantic_field_kind("state_model", concern, field) == "typed"
