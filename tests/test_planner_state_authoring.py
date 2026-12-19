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


def _ref(name):
    return {"kind": "state_ref", "name": name}


def _number(value):
    return {"kind": "number", "value": str(value)}


def _literal(value):
    return {"kind": "literal", "value": value}


def _compare(left, op, right):
    return {"kind": "compare", "op": op, "left": left, "right": right}


def _assignment(target, value, operator="="):
    return {"target": target, "operator": operator, "value": value}


def _guard(router, symbols, concern="transitions", field="guard"):
    return author_state_field_page(router, "Author the complete requested condition.",
                                  concern=concern, field=field, count=1, symbols=symbols)[concern][0][field]


def _writes(router, symbols, concern="updates", field="mutation"):
    return author_state_field_page(router, "Author the complete requested transaction.",
                                  concern=concern, field=field, count=1, symbols=symbols)[concern][0][field]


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
    mutation = [_assignment("hull", _number(100))]
    router = StateChoices([{"assignments": mutation}])
    assert _writes(router, _symbols()) == mutation
    assert 'setState("hull", Double.valueOf("100"), context);' == compile_mutation_ir(mutation, declared={"hull"})
    assert len(router.calls) == 1


def test_expression_page_preserves_canonical_typed_ir():
    guard = _compare(_ref("hull"), ">", _number(0))
    router = StateChoices([{"expression": guard}])
    assert _guard(router, _symbols()) == guard
    compiled = compile_state_expr_ir(guard, declared={"hull"})
    assert '$mmmRead("hull", context)' in compiled
    assert "$mmmCompare" in compiled
    assert len(router.calls) == 1


def test_empty_mutation_is_explicit_empty_list():
    router = StateChoices([{"assignments": []}])
    assert _writes(router, _symbols(), "cleanup", "action") == []


def test_mutation_transport_constrains_targets_to_declared_symbols():
    from jsonschema import Draft202012Validator
    assignment = _assignment("hull", _number(100))
    router = StateChoices([{"assignments": [assignment]}])
    assert _writes(router, _symbols()) == [assignment]
    schema = Draft202012Validator(router.calls[0]["response_schema"])
    assert schema.is_valid({"assignments": [assignment]})
    assert not schema.is_valid({"assignments": [_assignment("missing", _number(1))]})
    assert not schema.is_valid({"assignments": [_assignment("hull", _ref("hull"))]})
    assert schema.is_valid({"assignments": [_assignment("hull", _ref("hull"), "+=")]})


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
        {"name": n, "owner": "server", "type": "boolean", "unit": "flag",
         "default": "false", "domain": "flag"} for n in ("hub", "unlocked")])
    guard = {"kind": "and", "terms": [_ref("hub"), _ref("unlocked")]}
    router = StateChoices([{"expression": guard}])
    assert _guard(router, symbols, "invariants", "condition") == guard
    assert len(router.calls) == 1


def test_boolean_condition_is_host_lowered_from_atomic_choice():
    router = StateChoices([{"expression": _literal(False)}])
    assert _guard(router, _symbols(), "invariants", "condition") == _literal(False)
    assert len(router.calls) == 1


def test_condition_model_schemas_never_request_guard_or_ast_wrappers():
    router = StateChoices([{"expression": _compare(_ref("hull"), ">", _number(0))}])
    _guard(router, _symbols())
    assert set(router.calls[0]["response_schema"]["properties"]) == {"expression"}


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
    guard = _compare(_ref("hull"), ">=", _number(1))
    router = StateChoices([{"expression": guard}])
    assert _guard(router, _symbols()) == guard
    bad = StateChoices([{"expression": _compare(_ref("hull"), ">=", _ref("hull"))}])
    with pytest.raises(ValueError, match="STATE_GUARD_TAUTOLOGY"):
        _guard(bad, _symbols())


def test_string_currency_ordering_rejected_before_right_operand_authoring():
    symbols = StateSymbolTable([{"name": "credits", "type": "string", "owner": "player",
                                "unit": "credits", "default": "0", "domain": "credits"}])
    router = StateChoices([{"expression": _compare(_ref("credits"), ">=", _number(10))}])
    with pytest.raises(ValueError, match="STATE_GUARD_NONNUMERIC_ORDERING"):
        _guard(router, symbols)
    assert len(router.calls) == 1


def test_comparison_rhs_allows_only_distinct_compatible_state():
    symbols = StateSymbolTable([
        {"name": n, "type": kind, "owner": "ship", "unit": "unitless",
         "default": default, "domain": "value"}
        for n, kind, default in [("hull", "double", "100"), ("fuel", "double", "25"),
                                  ("ship_name", "string", "rocket")]])
    guard = _compare(_ref("hull"), ">=", _ref("fuel"))
    router = StateChoices([{"expression": guard}])
    assert _guard(router, symbols) == guard
    bad = StateChoices([{"expression": _compare(_ref("hull"), ">=", _ref("ship_name"))},
                        {"operand": _ref("fuel")}])
    assert _guard(bad, symbols) == guard
    from jsonschema import Draft202012Validator
    schema = Draft202012Validator(bad.calls[1]["response_schema"])
    assert not schema.is_valid({"operand": _ref("ship_name")})
    assert schema.is_valid({"operand": _ref("fuel")})


def test_log31_string_state_nonnumeric_ordering_recovers_numeric_guard():
    symbols = StateSymbolTable([
        {"name": "section", "type": "string", "owner": "player", "unit": "section_id",
         "default": "hull", "domain": "ship section"},
        {"name": "credits", "type": "int", "owner": "player", "unit": "credits",
         "default": "100", "domain": "available credits"}])
    router = StateChoices([{"expression": _compare(_ref("section"), "<", _number(20))},
                           {"expression": _compare(_ref("credits"), "<", _number(20))}])
    assert _guard(router, symbols, "invariants", "condition") == _compare(_ref("credits"), "<", _number(20))
    assert len(router.calls) == 2


def test_log31_string_only_state_repairs_to_numeric_context_without_coercion():
    symbols = StateSymbolTable([{"name": "section", "type": "string", "owner": "player",
                                "unit": "section_id", "default": "hull", "domain": "ship section"}])
    value = {"kind": "context_ref", "name": "player.credits"}
    router = StateChoices([{"expression": _compare(_ref("section"), "<", _number(20))},
                           {"expression": _compare(value, "<", _number(20))}])
    assert _guard(router, symbols, "invariants", "condition") == _compare(value, "<", _number(20))


def test_log31_repair_cannot_reintroduce_nonnumeric_state_as_context():
    symbols = StateSymbolTable([{"name": "section", "type": "string", "owner": "player",
                                "unit": "section_id", "default": "hull", "domain": "ship section"}])
    router = StateChoices([{"expression": _compare(_ref("section"), "<", _number(20))},
                           {"expression": _compare({"kind": "context_ref", "name": "section"}, "<", _number(20))}])
    with pytest.raises(ValueError, match="STATE_GUARD_NONNUMERIC_ORDERING"):
        _guard(router, symbols, "invariants", "condition")


def test_state_mutation_can_express_three_or_more_atomic_assignments():
    symbols = StateSymbolTable([{"name": n, "type": "int", "owner": "ship",
                                "unit": "units", "default": "0", "domain": "0..100"}
                                for n in ("fuel", "heat", "shield")])
    rows = [_assignment(n, _number(1)) for n in ("fuel", "heat", "shield")]
    router = StateChoices([{"assignments": rows}])
    assert _writes(router, symbols) == rows
    assert len(router.calls) == 1


def test_unenumerated_string_state_uses_replacement_not_implicit_append():
    symbols = StateSymbolTable([{"name": "label", "owner": "player", "type": "string",
                                 "unit": "text", "default": "initial", "domain": "label"}])
    rows = [_assignment("label", _literal("updated"))]
    router = StateChoices([{"assignments": rows}])
    assert _writes(router, symbols, "transitions", "mutation") == rows
    validate_mutation_ir(rows, symbols=symbols)
    from jsonschema import Draft202012Validator
    assert Draft202012Validator(router.calls[0]["response_schema"]).is_valid({"assignments": rows})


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
    rows = [_assignment("hull", _number(5), "+=")]
    router = StateChoices([{"assignments": rows}])
    assert _writes(router, _symbols()) == rows
    from jsonschema import Draft202012Validator
    assert Draft202012Validator(router.calls[0]["response_schema"]).is_valid({"assignments": rows})


def test_independent_mutation_count_cannot_force_three_writes_to_one_target():
    router = StateChoices([{"count": "three_or_more"}])
    with pytest.raises(StructuredOutputValidationError):
        _writes(router, _symbols(), "transitions", "mutation")
    assert set(router.calls[0]["response_schema"]["properties"]) == {"assignments"}
    assert len(router.calls) == 1


def test_each_assignment_subdecision_sees_accepted_ledger_and_distinct_targets():
    from jsonschema import Draft202012Validator
    symbols = StateSymbolTable([{"name": n, "type": "int", "owner": "server", "unit": "unitless",
                                 "default": "0", "domain": "0..100"} for n in ("a", "b", "c", "d")])
    rows = [_assignment(n, _number(i+1)) for i, n in enumerate(("a", "b", "c", "d"))]
    router = StateChoices([{"assignments": rows}])
    assert _writes(router, symbols) == rows
    assert len(router.calls) == 1
    assert Draft202012Validator(mutations_schema(symbols)).is_valid(rows)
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
    value = "A complete user-authored scalar message " * 20
    symbols = StateSymbolTable([{"name": "message", "owner": "server", "type": "string",
                                "unit": "unitless", "default": "", "domain": "free text"}])
    rows = [_assignment("message", _literal(value))]
    router = StateChoices([{"assignments": rows}])
    assert _writes(router, symbols) == rows
    assert Draft202012Validator(mutations_schema(symbols)).is_valid(rows)
    assert Draft202012Validator(router.calls[0]["response_schema"]).is_valid({"assignments": rows})



def test_complete_mutation_schema_enforces_finite_domain_without_forbidding_context():
    from jsonschema import Draft202012Validator
    symbols = StateSymbolTable([{"name": "mode", "owner": "world", "type": "string",
                                "unit": "unitless", "default": "active", "domain": "active | idle"}])
    rows = [_assignment("mode", _literal("idle"))]
    router = StateChoices([{"assignments": rows}])
    assert _writes(router, symbols) == rows
    validator = Draft202012Validator(router.calls[0]["response_schema"])
    assert not validator.is_valid({"assignments": [_assignment("mode", _literal("unrelated"))]})
    assert not validator.is_valid({"assignments": [_assignment("mode", _ref("mode"))]})
    assert validator.is_valid({"assignments": [_assignment("mode", {"kind": "context_ref", "name": "event.mode"})]})


def test_variable_owner_guidance_distinguishes_storage_scope_from_trigger_actor():
    from minecraft_mod_ai._state_authoring_guidance import state_row_field_guidance
    from minecraft_mod_ai.structured_state_runtime import model_callback_state_owner_schema

    guidance = state_row_field_guidance(
        "variables", ("type", "owner", "unit"), (), ("state",),
        model_callback_state_owner_schema({})["description"],
    )
    assert "entry_conditions.owner" in guidance
    assert "Persistent owner ID scope" in guidance
    assert "independently per-player" in guidance


def test_mutation_instruction_scopes_enum_cycle_and_enforces_readonly_empty():
    from minecraft_mod_ai._state_authoring_guidance import state_mutation_instruction
    from minecraft_mod_ai.structured_state_runtime import finite_state_values

    numeric_only = state_mutation_instruction(_symbols().variables.values(), finite_state_values)
    assert "enum_cycle" not in numeric_only
    assert "MUST return an empty assignments list []" in numeric_only

    finite_symbols = StateSymbolTable([
        {
            "name": "mode",
            "owner": "world",
            "type": "string",
            "unit": "unitless",
            "default": "alpha",
            "domain": "alpha | beta",
        }
    ])
    finite_text = state_mutation_instruction(finite_symbols.variables.values(), finite_state_values)
    assert "enum_cycle" in finite_text
    assert "Never invent writes or cycle a variable on a read-only consumer action." in finite_text
