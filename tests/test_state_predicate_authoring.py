"""Replay actual failed and previously recovered responses; exercise generated Java."""
import json
import shutil
import subprocess

import pytest
from jsonschema import Draft202012Validator

from minecraft_mod_ai.model_output_atomicity_contract import (
    effective_model_transport_schema,
)
from minecraft_mod_ai.planner_state_authoring import author_state_field_page
from minecraft_mod_ai.production_state_compiler import render_production_state_java
from minecraft_mod_ai.state_predicate_authoring import predicate_schema
from minecraft_mod_ai.structured_state_runtime import (
    StateSymbolTable,
    state_expr_schema,
)


def state(name, kind, default, unit="units", owner="server", domain="0..100"):
    return {"name": name, "type": kind, "default": default, "unit": unit,
            "owner": owner, "domain": domain}


def ref(name):
    return {"kind": "state_ref", "name": name}


def num(n):
    return {"kind": "number", "value": str(n)}


def literal(value):
    return {"kind": "literal", "value": value}


def cmp(left, op, right):
    return {"kind": "compare", "left": left, "op": op, "right": right}


def conjunction(*terms):
    return {"kind": "and", "terms": list(terms)}


class Replay:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.schemas = []
        self.contexts = []

    def generate_text(self, role, messages, **kwargs):
        self.schemas.append(kwargs["response_schema"])
        self.contexts.append(messages[-1]["content"])
        return json.dumps(next(self.responses))


def author(router, rows, trigger="When the requested event occurs", charge=None):
    return author_state_field_page(
        router, "Implement the original action and its eligibility.",
        concern="transitions", field="guard", count=1,
        symbols=StateSymbolTable(rows), existing_rows=[{"trigger": trigger}],
        on_additional_call=charge)["transitions"][0]["guard"]


def test_archived_repeated_numeric_guard_becomes_typed_host_relation():
    # Exact response from planning-logs.zip 2883c51a and 0bbb4dc7.
    raw = {"expression": {"kind": "and", "terms": [
        {"kind": "state_ref", "name": "wither_timer"}, {"kind": "number", "value": "0"}]}}
    rows = [state("wither_timer", "int", "0", unit="days", domain="[0, 7]")]
    symbols = StateSymbolTable(rows)
    assert Draft202012Validator(state_expr_schema(symbols)).is_valid(raw["expression"])
    assert not Draft202012Validator(predicate_schema(symbols)).is_valid(raw["expression"])
    # Supply an explicit, controlled semantic selection. This is not
    # presented as another response from the archived model.
    router = Replay(raw, {"relation": "no_additional_guard"})
    charged = []
    trigger = ("SeasonalCropManager evaluates crop tile against current in-game season on each day tick: "
               "if planted seed's designated season matches the active season, growth stage advances "
               "by one phase and green particle burst signals healthy growth; if season does not "
               "match, growth stalls and wither_timer increments by one day.")
    result = author(router, rows, trigger, lambda: charged.append(1))
    assert result == literal(True)
    assert len(router.schemas) == 2 and charged == [1]
    assert set(router.schemas[1]["properties"]) == {"relation"}
    assert not Draft202012Validator(router.schemas[1]).is_valid(raw)
    assert "host_relation_candidates" in router.contexts[1]


def test_previously_recovered_archive_response_is_still_accepted_unchanged():
    # Exact previous model responses in mmm-result (4).zip:
    # 030eb996 and f7527cb1. Unlike the new failure, the old repair
    # actually emitted a Boolean constant.
    rows = [state("current_season", "string", "spring",
                  unit="unitless", domain='["spring","summer","autumn","winter"]')]
    raw = {"expression": conjunction(ref("current_season"), num(0))}
    prior_good = {"expression": literal(True)}
    router = Replay(raw, prior_good)
    assert author(router, rows) == prior_good["expression"]
    assert len(router.schemas) == 2


@pytest.mark.parametrize("kind,default", [
    ("int", "0"), ("long", "0"), ("double", "0"),
    ("string", "idle"), ("list", "[]"), ("map", "{}"),
])
def test_boolean_positions_exclude_nonboolean_state_values(kind, default):
    symbols = StateSymbolTable([state("value", kind, default), state("enabled", "boolean", "true")])
    schema = effective_model_transport_schema({"type": "object", "properties": {
        "expression": predicate_schema(symbols)}, "required": ["expression"],
        "additionalProperties": False})
    validator = Draft202012Validator(schema)
    for bad in (ref("value"), num(0), literal("idle"),
                conjunction(ref("enabled"), ref("value")),
                {"kind": "not", "term": ref("value")},
                {"kind": "call", "name": "count", "args": [ref("value")]},
                {"kind": "arithmetic", "op": "+", "left": num(1), "right": num(2)}):
        assert not validator.is_valid({"expression": bad}), bad
    for good in (ref("enabled"), literal(True), conjunction(ref("enabled"), cmp(ref("value"), "==", {"kind": "context_ref", "name": "event.expected"})),
                 {"kind": "not", "term": ref("enabled")},
                 {"kind": "context_ref", "name": "event.enabled"}):
        assert validator.is_valid({"expression": good}), good


def test_valid_compound_and_arithmetic_predicates_are_not_reauthored():
    rows = [state("counter", "int", "0"), state("enabled", "boolean", "true")]
    good = conjunction(ref("enabled"), cmp({"kind": "arithmetic", "op": "+",
                                           "left": ref("counter"), "right": num(1)}, ">=", num(3)))
    router = Replay({"expression": good})
    assert author(router, rows) == good
    assert len(router.schemas) == 1


def test_invalid_subtree_is_repaired_without_rewriting_valid_sibling():
    rows = [state("counter", "int", "0"), state("enabled", "boolean", "true")]
    raw = conjunction(ref("enabled"), ref("counter"), num(3))
    router = Replay({"expression": raw}, {"relation": "greater_or_equal"})
    assert author(router, rows) == conjunction(ref("enabled"), cmp(ref("counter"), ">=", num(3)))
    assert "no_additional_guard" not in router.schemas[1]["properties"]["relation"]["enum"]


def test_missing_relation_constructs_actual_mutating_java_transition(tmp_path):
    javac, java = shutil.which("javac"), shutil.which("java")
    if not javac or not java:
        pytest.skip("JDK required")
    rows = [state("counter", "int", "0"), state("enabled", "boolean", "true"),
            state("completed", "int", "0")]
    raw = conjunction(ref("enabled"), ref("counter"), num(3))
    guard = author(Replay({"expression": raw}, {"relation": "greater_or_equal"}), rows)
    section = {"specification": {"variables": rows, "transitions": [{
        "from_state": "waiting", "to_state": "done", "trigger": "activate",
        "guard": guard, "mutation": [{"target": "completed", "operator": "+=", "value": num(1)}],
    }], "invariants": [], "initialization": [], "updates": [], "cleanup": [],
        "concurrency": [], "inapplicable_concerns": []}}
    state_file = tmp_path / "AuthoredStateModel.java"
    state_file.write_text(render_production_state_java(section, package_name="proof"))
    probe = tmp_path / "PredicateProbe.java"
    probe.write_text("""package proof;
public class PredicateProbe {
 static void check(boolean value) { if (!value) throw new AssertionError(); }
 public static void main(String[] args) {
  var c = java.util.Map.<String,Object>of();
  for (int n = 0; n < 8; n++) {
   for (boolean enabled : new boolean[]{false,true}) {
    AuthoredStateModel.setState("counter", n, c);
    AuthoredStateModel.setState("enabled", enabled, c);
    AuthoredStateModel.setState("completed", 0, c);
    boolean expected = enabled && n >= 3;
    check(AuthoredStateModel.transition("waiting","activate",c)
       .equals(expected ? "done" : "waiting"));
    check(((Number)AuthoredStateModel.getState("completed",c)).intValue() == (expected ? 1 : 0));
   }
  }
 }
}""")
    compiled = subprocess.run([javac, "-d", str(tmp_path), str(state_file), str(probe)],
                              capture_output=True, text=True, timeout=30, check=False)
    assert compiled.returncode == 0, compiled.stderr
    executed = subprocess.run([java, "-cp", str(tmp_path), "proof.PredicateProbe"],
                              capture_output=True, text=True, timeout=30, check=False)
    assert executed.returncode == 0, executed.stderr

def test_repair_context_alias_cannot_repeat_nonboolean_bare_context():
    rows = [state("charge", "int", "0")]
    bad = {"kind": "context_ref", "name": "charge"}
    fixed = cmp(ref("charge"), ">", num(2))
    router = Replay({"expression": bad}, {"expression": fixed})
    assert author(router, rows) == fixed
    assert not Draft202012Validator(router.schemas[1]).is_valid({"expression": bad})


def test_invalid_negation_repairs_as_whole_predicate_without_storage_drift():
    rows = [state("charge", "int", "0")]
    bad = {"kind": "not", "term": ref("charge")}
    fixed = cmp(ref("charge"), "==", num(0))
    router = Replay({"expression": bad}, {"expression": fixed})
    result = author(router, rows)
    assert result == fixed
    assert Draft202012Validator(state_expr_schema(StateSymbolTable(rows))).is_valid(result)


def test_single_invalid_term_uses_atomic_predicate_grammar():
    rows = [state("charge", "int", "0"), state("ready", "boolean", "true")]
    bad = conjunction(ref("ready"), ref("charge"))
    fixed = cmp(ref("charge"), ">=", num(2))
    router = Replay({"expression": bad}, {"expression": fixed})
    assert author(router, rows) == conjunction(ref("ready"), fixed)
    assert not Draft202012Validator(router.schemas[1]).is_valid(
        {"expression": conjunction(ref("ready"), fixed)})
