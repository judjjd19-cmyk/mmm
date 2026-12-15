"""Replay the actual 2026-12-15 guard failure without claiming model inference."""
from copy import deepcopy

import pytest
from jsonschema import Draft202012Validator

from minecraft_mod_ai.model_output_atomicity_contract import effective_model_transport_schema
from minecraft_mod_ai.state_predicate_authoring import predicate_schema
from minecraft_mod_ai.structured_state_runtime import (
    StateSymbolTable, state_expr_schema, _validate_state_comparisons,
)
from tests.test_state_predicate_authoring import Replay, author, state, ref, num, literal, cmp, conjunction


# Original first response in planning-logs (5).zip, request 1d341411.
BAD = {"kind": "and", "terms": [{"kind": "compare", "op": ">",
       "left": {"kind": "state_ref", "name": "current_season"},
       "right": {"kind": "literal", "value": "spring"}}]}
ROWS = [state("current_season", "string", "spring", unit="unitless",
              owner="player", domain="spring|summer|autumn|winter")]
TRIGGER = ("Player interacts with a cooking station while possessing at least one "
           "harvested crop whose harvest_season matches current_season and selects "
           "'Prepare Seasonal Dish'")
# A controlled semantic replay, NOT a new actual model response.
FIXED = cmp({"kind": "context_ref", "name": "harvest_season"},
            "==", ref("current_season"))


def test_actual_log_both_invalid_operands_get_one_relation_repair():
    original = deepcopy(BAD)
    router = Replay({"expression": original}, {"expression": FIXED})
    charges = []
    assert author(router, ROWS, TRIGGER, lambda: charges.append(1)) == FIXED
    assert original == BAD
    assert len(router.schemas) == 2 and charges == [1]
    assert "rejected_comparison" in router.contexts[1]
    assert TRIGGER in router.contexts[1]
    assert not Draft202012Validator(router.schemas[0]).is_valid({"expression": BAD})
    repair = Draft202012Validator(router.schemas[1])
    assert repair.is_valid({"expression": FIXED})
    assert not repair.is_valid({"operand": num(0)})
    assert not repair.is_valid({"expression": literal(True)})
    assert not repair.is_valid({"expression": BAD})
    assert Draft202012Validator(state_expr_schema(StateSymbolTable(ROWS))).is_valid(FIXED)


@pytest.mark.parametrize("bad", [cmp(num(0), ">", num(0)),
                                 cmp(num(1), ">", num(0)),
                                 cmp(ref("current_season"), "==", ref("current_season"))])
def test_repair_cannot_accept_constant_or_self_comparison(bad):
    with pytest.raises(ValueError):
        author(Replay({"expression": BAD}, {"expression": bad}), ROWS, TRIGGER)


def test_valid_siblings_stay_in_original_order():
    rows = ROWS + [state("ready", "boolean", "true"), state("counter", "int", "0")]
    last = cmp(ref("counter"), ">=", num(2))
    raw = conjunction(ref("ready"), BAD["terms"][0], last)
    router = Replay({"expression": raw}, {"expression": FIXED})
    assert author(router, rows, TRIGGER) == conjunction(ref("ready"), FIXED, last)


def test_complete_relation_repair_can_restore_multiple_required_comparisons():
    quantity = cmp({"kind": "context_ref", "name": "matching_crop_count"}, ">=", num(1))
    fixed = conjunction(FIXED, quantity)
    assert author(Replay({"expression": BAD}, {"expression": fixed}), ROWS, TRIGGER) == fixed


@pytest.mark.parametrize("kind,default", [("string", "idle"), ("boolean", "false"),
                                         ("list", "[]"), ("map", "{}")])
def test_decoder_excludes_nonnumeric_ordering_even_inside_arithmetic(kind, default):
    symbols = StateSymbolTable([state("value", kind, default), state("counter", "int", "0")])
    schema = effective_model_transport_schema({"type": "object", "properties": {
        "expression": predicate_schema(symbols)}, "required": ["expression"],
        "additionalProperties": False})
    validator = Draft202012Validator(schema)
    invalid = [cmp(ref("value"), ">", num(0)), cmp(num(0), "<", literal("bad")),
               cmp({"kind": "arithmetic", "op": "-", "left": ref("value"),
                    "right": num(1)}, ">", num(0))]
    for node in invalid:
        assert not validator.is_valid({"expression": node})
        assert not validator.is_valid({"expression": conjunction(node)})
        with pytest.raises(ValueError, match="STATE_GUARD_NONNUMERIC_ORDERING"):
            _validate_state_comparisons(node, symbols)
    assert validator.is_valid({"expression": cmp(ref("value"), "==",
                                       {"kind": "context_ref", "name": "expected"})})
    assert validator.is_valid({"expression": cmp(ref("counter"), ">", num(0))})
    assert validator.is_valid({"expression": cmp({"kind": "call", "name": "size",
                           "args": [ref("value")]}, ">=", num(0))})
