"""Regression for the live log: finite string states need typed cycle IR."""
import json

import pytest
from jsonschema import Draft202012Validator

from minecraft_mod_ai.authored_structured_design import normalize_structured_sections
from minecraft_mod_ai.planner_state_authoring import author_state_field_page
from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS
from minecraft_mod_ai.planning_detail_template import validate_worksheet_section
from minecraft_mod_ai.structured_state_runtime import (
    StateSymbolTable, compile_mutation_ir, finite_state_values, mutations_schema,
    validate_mutation_ir,
)


def _variable(name="phase"):
    return {"name": name, "owner": "world", "type": "string",
            "unit": "unitless", "default": "a", "domain": '["a","b","c","d"]'}


def _write(value, name="phase"):
    return {"target": name, "operator": "=", "value": value}


def _cycle(name="phase", values=None):
    return {"kind": "enum_cycle", "state": {"kind": "state_ref", "name": name},
            "values": values if values is not None else ["a", "b", "c", "d"]}


def _bad(name="phase"):
    return _write({"kind": "arithmetic", "op": "+",
                   "left": {"kind": "state_ref", "name": name},
                   "right": {"kind": "literal", "value": ".next_in_cycle"}}, name)


def _section(variable, write):
    spec = {key: [] for key in DETAIL_RECORDS["state_model"]}
    spec["variables"] = [variable]
    spec["transitions"] = [{
        "from_state": "valid phase", "trigger": "advance event",
        "guard": {"kind": "literal", "value": True},
        "mutation": [write], "to_state": "next phase in cyclic order",
    }]
    spec["inapplicable_concerns"] = []
    return {"specification": spec, "constraint_evidence_refs": []}


class Router:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = []

    def generate_text(self, role, messages, **kwargs):
        self.calls.append((messages, kwargs))
        return json.dumps(next(self.responses))


def test_logged_string_arithmetic_cannot_enter_ledger_and_is_reauthored():
    symbols = StateSymbolTable([_variable()])
    valid = _write(_cycle())
    router = Router([{"assignments": [_bad()]}, {"assignments": [valid]}])
    page = author_state_field_page(router, "Advance the phase in cyclic order.",
        concern="transitions", field="mutation", count=1, symbols=symbols)
    assert page == {"transitions": [{"mutation": [valid]}]}
    assert len(router.calls) == 2
    assert "previous transaction violated" in str(router.calls[1][0])
    assert not Draft202012Validator(mutations_schema(symbols)).is_valid([_bad()])
    with pytest.raises(ValueError, match="STRUCTURED_STATE_STRING_TRANSITION_INVALID"):
        validate_mutation_ir([_bad()], symbols=symbols)


def test_cycle_survives_authoring_storage_and_compiler_contract():
    variable = _variable()
    symbols = StateSymbolTable([variable])
    assert finite_state_values(variable) == ("a", "b", "c", "d")
    write = _write(_cycle())
    assert Draft202012Validator(mutations_schema(symbols)).is_valid([write])
    assert Draft202012Validator(mutations_schema()).is_valid([write])
    validate_mutation_ir([write], symbols=symbols)
    section = _section(variable, write)
    assert validate_worksheet_section(section, set(), "state_model", accumulated=True) == section
    assert normalize_structured_sections({"state_model": section}) == {"state_model": section}
    assert compile_mutation_ir([write], declared={"phase"}) == (
        'setState("phase", $mmmEnumCycle($mmmRead("phase", context), '
        'java.util.Arrays.asList("a", "b", "c", "d")), context);'
    )


@pytest.mark.parametrize("values", [["a", "b"], ["a", "b", "c", "c"], ["a", "b", "c", "foreign"]])
def test_invalid_cycle_never_reaches_storage(values):
    symbols = StateSymbolTable([_variable()])
    write = _write(_cycle(values=values))
    # Uniqueness is deliberately host-owned, not an unsupported sampler constraint.
    if len(set(values)) == len(values):
        assert not Draft202012Validator(mutations_schema(symbols)).is_valid([write])
    with pytest.raises(ValueError, match="STRUCTURED_STATE_ENUM_CYCLE"):
        validate_mutation_ir([write], symbols=symbols)


def test_cycle_is_not_available_to_unbounded_text_or_numeric_state():
    for variable in [dict(_variable(), domain="free text"),
                     dict(_variable(), type="int", default="0", domain="0..4")]:
        assert not Draft202012Validator(mutations_schema(StateSymbolTable([variable]))).is_valid([_write(_cycle())])


def test_checkpoint_normalization_uses_same_typed_schema_as_worksheet():
    variable = dict(_variable(), domain="free text")
    value = {"kind": "arithmetic", "op": "+",
             "left": {"kind": "state_ref", "name": "phase"},
             "right": {"kind": "literal", "value": " suffix"}}
    section = _section(variable, _write(value))
    assert validate_worksheet_section(section, set(), "state_model", accumulated=True) == section
    assert normalize_structured_sections({"state_model": section}) == {"state_model": section}


def test_logged_bare_string_guard_is_repaired_with_budget_accounting():
    symbols = StateSymbolTable([_variable()])
    router = Router([{"expression": {"kind": "state_ref", "name": "phase"}},
                     {"expression": {"kind": "literal", "value": True}}])
    repairs = []
    page = author_state_field_page(router, "Advance phase on the scheduled event.",
        concern="transitions", field="guard", count=1, symbols=symbols,
        existing_rows=[{"trigger": "advance event"}],
        on_additional_call=lambda: repairs.append("repair"))
    assert page == {"transitions": [{"guard": {"kind": "literal", "value": True}}]}
    assert repairs == ["repair"]


def test_consecutive_enum_writes_are_not_a_cycle():
    symbols = StateSymbolTable([_variable()])
    bad = [_write({"kind": "literal", "value": "a"}), _write({"kind": "literal", "value": "b"})]
    valid = [_write(_cycle())]
    router = Router([{"assignments": bad}, {"assignments": valid}])
    repairs = []
    assert author_state_field_page(router, "Advance the phase in cyclic order.",
        concern="transitions", field="mutation", count=1, symbols=symbols,
        on_additional_call=lambda: repairs.append("repair")) == {
            "transitions": [{"mutation": valid}]}
    assert repairs == ["repair"]
