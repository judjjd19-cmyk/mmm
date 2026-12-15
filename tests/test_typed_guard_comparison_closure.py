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


def test_numeric_function_arguments_are_type_constrained():
    symbols = StateSymbolTable(ROWS + [state("inventory", "map", "{}"),
                                       state("counter", "int", "0")])
    validator = Draft202012Validator(predicate_schema(symbols))
    def call(name, arg):
        return {"kind": "call", "name": name, "args": [arg]}
    for name in ("min", "max", "abs", "sum"):
        bad = cmp(call(name, ref("current_season")), ">", num(0))
        assert not validator.is_valid(bad)
        with pytest.raises(ValueError, match="STATE_GUARD_NONNUMERIC_ORDERING"):
            _validate_state_comparisons(bad, symbols)
    for good in [cmp(call("sum", ref("inventory")), ">", num(0)),
                 cmp(call("count", ref("inventory")), ">", num(0)),
                 cmp(call("abs", ref("counter")), ">", num(0))]:
        assert validator.is_valid(good)
        _validate_state_comparisons(good, symbols)


def test_repair_cannot_claim_boolean_keyword_is_runtime_input():
    bad = cmp({"kind": "context_ref", "name": "true"}, ">", num(0))
    with pytest.raises(ValueError, match="STATE_GUARD_REPAIR_SOURCE_REQUIRED"):
        author(Replay({"expression": BAD}, {"expression": bad}), ROWS, TRIGGER)


def test_repaired_guard_executes_all_season_pairs_and_quantity_limits_in_java(tmp_path):
    import shutil
    import subprocess
    from minecraft_mod_ai.production_state_compiler import render_production_state_java

    javac, java = shutil.which("javac"), shutil.which("java")
    if not javac or not java:
        pytest.skip("JDK required")
    rows = ROWS + [state("completed", "int", "0", owner="player")]
    quantity = cmp({"kind": "context_ref", "name": "matching_crop_count"}, ">=", num(1))
    guard = author(Replay({"expression": BAD},
                         {"expression": conjunction(FIXED, quantity)}), rows, TRIGGER)
    section = {"specification": {"variables": rows, "transitions": [{
        "from_state": "idle", "to_state": "cooking", "trigger": "activate",
        "guard": guard, "mutation": [{"target": "completed", "operator": "+=", "value": num(1)}],
    }], "invariants": [], "initialization": [], "updates": [], "cleanup": [],
        "concurrency": [], "inapplicable_concerns": []}}
    state_file = tmp_path / "AuthoredStateModel.java"
    state_file.write_text(render_production_state_java(section, package_name="proof"))
    probe = tmp_path / "GuardProbe.java"
    probe.write_text("""package proof;
public class GuardProbe {
 static void check(boolean value) { if (!value) throw new AssertionError(); }
 public static void main(String[] args) {
  var player = java.util.Map.<String,Object>of("player", "alice");
  var other = java.util.Map.<String,Object>of("player", "bob");
  String[] seasons = {"spring", "summer", "autumn", "winter"};
  AuthoredStateModel.setState("current_season", "winter", other);
  AuthoredStateModel.setState("completed", 7, other);
  int checks = 0;
  for (String active : seasons) for (String harvested : seasons) for (int count = 0; count < 3; count++) {
    var c = java.util.Map.<String,Object>of("player", "alice", "harvest_season", harvested,
      "matching_crop_count", count);
    AuthoredStateModel.setState("current_season", active, player);
    AuthoredStateModel.setState("completed", 0, player);
    boolean expected = active.equals(harvested) && count >= 1;
    check(AuthoredStateModel.transition("idle", "activate", c).equals(expected ? "cooking" : "idle"));
    check(((Number)AuthoredStateModel.getState("completed", player)).intValue() == (expected ? 1 : 0));
    check(((Number)AuthoredStateModel.getState("completed", other)).intValue() == 7);
    checks++;
  }
  AuthoredStateModel.setState("current_season", "spring", player);
  AuthoredStateModel.setState("completed", 0, player);
  for (Object bad : new Object[]{"2", true, "spring"}) {
    var c = java.util.Map.<String,Object>of("player", "alice", "harvest_season", "spring",
      "matching_crop_count", bad);
    try {
      AuthoredStateModel.transition("idle", "activate", c);
      throw new AssertionError("nonnumeric context was accepted");
    } catch (IllegalArgumentException expected) {
      check(expected.getMessage().contains("STRUCTURED_STATE_ORDERED_OPERAND_TYPE"));
    }
    check(((Number)AuthoredStateModel.getState("completed", player)).intValue() == 0);
    checks++;
  }
  check(checks == 51);
 }
}""")
    compiled = subprocess.run([javac, "-d", str(tmp_path), str(state_file), str(probe)],
                              capture_output=True, text=True, timeout=30, check=False)
    assert compiled.returncode == 0, compiled.stderr
    executed = subprocess.run([java, "-cp", str(tmp_path), "proof.GuardProbe"],
                              capture_output=True, text=True, timeout=30, check=False)
    assert executed.returncode == 0, executed.stderr
