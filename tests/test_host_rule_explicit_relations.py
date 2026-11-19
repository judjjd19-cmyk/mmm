"""Typed, source-written predicate arithmetic without ungrounded 9B calls."""
import pytest

from minecraft_mod_ai.host_rule_explicit_relations import (
    compile_explicit_original_source_relations,
)
from minecraft_mod_ai.host_rule_program import RuleProgram


def _program():
    p = RuleProgram(
        {}, [
            {"name": "current", "type": "int"},
            {"name": "minimum", "type": "int"},
            {"name": "maximum", "type": "int"},
        ], {"behavior_id": "bounded-datum", "state_reads": [],
            "state_writes": []},
        owner="example.Bridge", target_path="src/main/java/example/Bridge.java",
    )
    p.behavior["runtime_source_values"] = {
        "current": p.inputs[0],
        "minimum": p.inputs[1],
        "maximum": p.inputs[2],
    }
    return p


def test_two_source_written_comparisons_compile_with_checked_boolean_and():
    p = _program()
    ref = compile_explicit_original_source_relations(
        p, "Only act if current >= minimum and current <= maximum.")
    assert ref is not None
    assert p.kind(ref) == "boolean"
    body = p.declarations()
    assert ">=" in body and "<=" in body and "&&" in body


def test_unowned_comparison_or_missing_connective_is_not_accepted():
    p = _program()
    assert compile_explicit_original_source_relations(
        p, "Do something if current >= unsafe_world_counter") is None
    assert compile_explicit_original_source_relations(
        p, "Use current >= minimum except current <= maximum") is None
    assert len(p.values) == 3


def test_source_math_does_not_invent_missing_operator():
    p = _program()
    assert compile_explicit_original_source_relations(
        p, "Current must be between minimum and maximum.") is None
    assert len(p.values) == 3


def test_original_boolean_or_is_preserved():
    p = _program()
    ref = compile_explicit_original_source_relations(
        p, "Act when current < minimum or current > maximum")
    assert ref is not None and p.kind(ref) == "boolean"
    assert "||" in p.declarations()


def test_unparsed_original_precondition_is_not_dropped_from_typed_predicate():
    p = _program()
    assert compile_explicit_original_source_relations(
        p, "Only when the player is sprinting and current >= minimum "
           "should the action run") is None
    assert len(p.values) == 3


def test_unparsed_additional_conjunct_is_not_dropped_after_exact_comparison():
    p = _program()
    assert compile_explicit_original_source_relations(
        p, "Apply when current >= minimum and player is alive") is None
    assert compile_explicit_original_source_relations(
        p, "Apply when current >= minimum or world is raining") is None
    assert len(p.values) == 3



def test_unparenthesized_original_boolean_precedence_is_preserved():
    p = _program()
    value = compile_explicit_original_source_relations(
        p, "Act if current >= minimum or current <= maximum "
           "and current != minimum.")
    assert value is not None
    top = p.checker.nodes[value]
    assert top["attributes"]["operator"] == "||"
    assert p.checker.nodes[top["input_refs"][1]]["attributes"]["operator"] == "&&"


def test_parentheses_override_default_boolean_precedence():
    p = _program()
    value = compile_explicit_original_source_relations(
        p, "Act if (current >= minimum or current <= maximum) "
           "and current != minimum.")
    assert value is not None
    top = p.checker.nodes[value]
    assert top["attributes"]["operator"] == "&&"
    assert p.checker.nodes[top["input_refs"][0]]["attributes"]["operator"] == "||"


def test_unparsed_prefix_never_becomes_silent_success():
    p = _program()
    before = len(p.values)
    assert compile_explicit_original_source_relations(
        p, "Player must be sprinting and current >= minimum.") is None
    assert compile_explicit_original_source_relations(
        p, "Never act when current >= minimum.") is None
    assert len(p.values) == before


def test_extra_condition_after_punctuation_is_not_discarded():
    p = _program()
    assert compile_explicit_original_source_relations(
        p, "Act when current >= minimum; if player is alive") is None
    assert compile_explicit_original_source_relations(
        p, "Act when current >= minimum, when stamina falls") is None


def test_expression_parse_failures_leave_program_unmodified():
    p = _program()
    before = len(p.values)
    for malformed in (
        "Act if (current >= minimum or current <= maximum",
        "Act if current >= minimum and ",
        "Act if current >= minimum or or current <= maximum",
        "Act if current >= minimum and player_exists",
        "Act if current >= minimum, if other rule holds",
        "Act if current >= minimum otherwise current <= maximum",
    ):
        assert compile_explicit_original_source_relations(p, malformed) is None
        assert len(p.values) == before


def test_single_original_condition_before_consequence_is_accepted():
    p = _program()
    value = compile_explicit_original_source_relations(
        p, "Build vehicle only when current >= minimum, then start moving.")
    assert value is not None
    assert p.kind(value) == "boolean"



def test_sentence_boundary_cannot_hide_undeclared_additional_condition():
    p = _program()
    before = len(p.values)
    for original in (
        "Act when current >= minimum, and player moves",
        "Act when current >= minimum; or another value is true",
        "Act when current >= minimum. If user is logged in",
        "Act when current >= minimum, while the world is running",
    ):
        assert compile_explicit_original_source_relations(p, original) is None
    assert len(p.values) == before
