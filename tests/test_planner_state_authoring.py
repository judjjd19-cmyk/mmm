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
    mutations_schema,
    validate_mutation_ir,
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
    # There is no fourth distinct target; no pointless continuation call.
    coder = StateChoices(responses)
    result = author_state_field_page(
        coder, "When launching: set fuel, heat and shield to one.",
        concern="updates", field="mutation", count=1, symbols=symbols,
        existing_rows=[{"trigger": "launch", "owner": "ship"}],
    )
    assert [row["target"] for row in result["updates"][0]["mutation"]] == [
        "fuel", "heat", "shield",
    ]
    assert len(coder.calls) == 13


def test_unenumerated_string_state_uses_replacement_not_implicit_append():
    """Regression: 'current_season' with domain='season' is not an enum."""
    symbols = StateSymbolTable([{
        "name": "current_season", "owner": "player", "type": "string",
        "unit": "season", "default": "spring", "domain": "season",
    }])
    router = StateChoices([
        {"count": "one"},
        {"target": "current_season"},
        {"operator": "="},
        {"source": "string"},
        {"value": "summer"},
    ])
    page = author_state_field_page(
        router, "Change the season to summer.",
        concern="transitions", field="mutation", count=1, symbols=symbols,
        existing_rows=[{"trigger": "season_change", "from_state": "farm_plot_opened"}],
    )
    assert page["transitions"][0]["mutation"] == [{
        "target": "current_season",
        "operator": "=",
        "value": {"kind": "literal", "value": "summer"},
    }]
    assert router.calls[2]["response_schema"]["properties"]["operator"]["enum"] == ["="]
    branches = mutations_schema(symbols)["items"]["oneOf"]
    assert branches[0]["properties"]["operator"]["enum"] == ["="]
    validate_mutation_ir(page["transitions"][0]["mutation"], symbols=symbols)


def test_string_self_concatenation_stays_invalid_but_explicit_text_append_survives():
    symbols = StateSymbolTable([{
        "name": "current_season", "owner": "server", "type": "string",
        "unit": "season", "default": "spring", "domain": "season",
    }, {
        "name": "chat_log", "owner": "server", "type": "string",
        "unit": "text", "default": "", "domain": "free text",
    }])
    with pytest.raises(ValueError, match="STRUCTURED_STATE_STRING_TRANSITION_INVALID"):
        validate_mutation_ir([{
            "target": "current_season", "operator": "+=",
            "value": {"kind": "state_ref", "name": "current_season"},
        }], symbols=symbols)
    # Keep backwards-compatible explicitly authored append IR; do not let
    # the generic planner improvise it without an appendable declaration.
    validate_mutation_ir([{
        "target": "chat_log", "operator": "+=",
        "value": {"kind": "literal", "value": "event"},
    }], symbols=symbols)


def test_numeric_state_increment_operator_remains_available():
    router = StateChoices([
        {"count": "one"},
        {"target": "hull"},
        {"operator": "+="},
        {"source": "number"},
        {"value": "5"},
    ])
    page = author_state_field_page(
        router, "Add five hull points.",
        concern="updates", field="mutation", count=1,
        symbols=_symbols(),
    )
    assert page["updates"][0]["mutation"] == [{
        "target": "hull", "operator": "+=",
        "value": {"kind": "number", "value": "5"},
    }]
    assert "+=" in router.calls[2]["response_schema"]["properties"]["operator"]["enum"]

def test_independent_mutation_count_cannot_force_three_writes_to_one_target():
    symbols = _symbols()
    router = StateChoices([{"count": "three_or_more"}])
    with pytest.raises(StructuredOutputValidationError):
        author_state_field_page(router, "Read or update the available value.",
                                concern="transitions", field="mutation", count=1,
                                symbols=symbols)
    assert router.calls[0]["response_schema"]["properties"]["count"]["enum"] == ["zero", "one"]
    assert len(router.calls) == 1


def test_each_assignment_subdecision_sees_accepted_ledger_and_distinct_targets():
    class InspectRouter(StateChoices):
        def __init__(self, responses):
            super().__init__(responses)
            self.messages = []
        def generate_text(self, role, messages, **kwargs):
            self.messages.append(messages)
            return super().generate_text(role, messages, **kwargs)
    symbols = StateSymbolTable([
        {"name": n, "type": "int", "owner": "server", "unit": "unitless",
         "default": "0", "domain": "0..100"} for n in ("a", "b", "c", "d")
    ])
    responses = [{"count": "three_or_more"}]
    for i, target in enumerate(("a", "b", "c", "d")):
        if i == 3:
            responses.append({"more": True})
        responses += [{"target": target}, {"operator": "="},
                      {"source": "number"}, {"value": str(i + 1)}]
    router = InspectRouter(responses)
    page = author_state_field_page(router, "Set each of the four values once.",
                                   concern="updates", field="mutation", count=1,
                                   symbols=symbols)
    assert [item["target"] for item in page["updates"][0]["mutation"]] == ["a", "b", "c", "d"]
    target_calls = [(call, messages) for call, messages in zip(router.calls, router.messages)
                    if "target" in call["response_schema"]["properties"]]
    assert [call["response_schema"]["properties"]["target"]["enum"]
            for call, _ in target_calls] == [["a","b","c","d"],["b","c","d"],["c","d"],["d"]]
    for call, messages in zip(router.calls[5:], router.messages[5:]):
        assert "accepted_mutations" in json.dumps(messages)
    from jsonschema import Draft202012Validator
    assert Draft202012Validator(mutations_schema(symbols)).is_valid(page["updates"][0]["mutation"])
    assert "maxItems" not in mutations_schema(symbols)


@pytest.mark.parametrize("concern, field", [
    ("transitions", "mutation"), ("updates", "mutation"),
    ("initialization", "initial_state"), ("cleanup", "action"),
])
def test_canonical_worksheet_accepts_many_distinct_writes_not_transport_limit(concern, field):
    from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS
    from minecraft_mod_ai.planning_detail_template import validate_worksheet_section
    from jsonschema import Draft202012Validator
    variables = [
        {"name": "value_" + str(i), "type": "int", "owner": "server",
         "unit": "unitless", "default": "0", "domain": "0..100"} for i in range(7)
    ]
    rows = [{"target": v["name"], "operator": "=",
             "value": {"kind": "number", "value": "1"}} for v in variables]
    spec = {key: [] for key in DETAIL_RECORDS["state_model"]}
    spec["inapplicable_concerns"] = []
    spec["variables"] = variables
    data = {field: rows}
    data.update({key: "source event" for key in DETAIL_RECORDS["state_model"][concern].split()
                 if key not in data and key != "guard"})
    if "guard" in DETAIL_RECORDS["state_model"][concern].split():
        data["guard"] = {"kind": "literal", "value": True}
    spec[concern] = [data]
    section = {"specification": spec, "constraint_evidence_refs": []}
    assert validate_worksheet_section(section, set(), "state_model", accumulated=True) == section
    schema = state_concern_schema(concern, allowed_state_symbols=StateSymbolTable(variables))
    assert Draft202012Validator(schema["properties"][field]).is_valid(rows)
    bad = [*rows, {"target":"unknown", "operator":"=", "value":{"kind":"number","value":"1"}}]
    assert not Draft202012Validator(schema["properties"][field]).is_valid(bad)


def test_state_mutation_long_scalar_is_not_cut_by_canonical_storage():
    from jsonschema import Draft202012Validator
    text = "A complete user-authored scalar message " * 20
    symbols = StateSymbolTable([{"name": "message", "owner": "server", "type": "string",
                                "unit": "unitless", "default": "", "domain": "free text"}])
    router = StateChoices([{"count": "one"}, {"target": "message"}, {"operator": "="},
                           {"source": "string"}, {"value": text}])
    page = author_state_field_page(router, "Set message to exact user text.",
                                   concern="updates", field="mutation", count=1,
                                   symbols=symbols)
    rows = page["updates"][0]["mutation"]
    assert rows[0]["value"]["value"] == text
    assert Draft202012Validator(mutations_schema(symbols)).is_valid(rows)
    assert "maxLength" not in router.calls[-1]["response_schema"]["properties"]["value"]
