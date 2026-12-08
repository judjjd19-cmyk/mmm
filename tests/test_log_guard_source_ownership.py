"""Replay regressions from the 2026-12-09 source and condition traces."""
import json
from minecraft_mod_ai import authored_structured_design as design
from minecraft_mod_ai import fixed_template_generation, request_scope
from minecraft_mod_ai import planner_state_authoring as author
from minecraft_mod_ai.structured_state_runtime import StateSymbolTable
from jsonschema import Draft202012Validator

SOURCE = "계절마다 다른 작물을 재배하고 요리하는 모드를 만들어줘."
FEATURE = {"requirement_id": "growth", "statement": "Plant and harvest season-specific crops",
           "source_span": {"text": SOURCE}}

def test_logged_boolean_threshold_can_repair_to_number(monkeypatch):
    symbols = StateSymbolTable([{"name": "current_season", "type": "string"}])
    count = {"kind": "context_ref", "name": "held_harvested_crop_item_count"}
    expression = {"kind": "compare", "op": ">=", "left": count,
                  "right": {"kind": "literal", "value": True}}
    budget = []
    def answer(*args, **kwargs):
        result = {"operand": {"kind": "number", "value": "1"}}
        Draft202012Validator(kwargs["schema"]).validate(result)
        return result
    monkeypatch.setattr(author, "_author_condition_object", answer)
    repaired = author._validate_and_repair_complete_guard(
        expression, router=object(), prompt=SOURCE, concern="transitions",
        field="guard", index=0, current={}, symbols=symbols,
        on_additional_call=lambda: budget.append(1))
    assert repaired["right"] == {"kind": "number", "value": "1"}
    assert repaired["left"] == count
    assert budget == [1]

def test_cross_feature_gap_needs_independent_approval(monkeypatch):
    calls = []
    def generate(*args, **kwargs):
        calls.append(args[2])
        if "ownership" in kwargs["response_schema"]["properties"]:
            return {"ownership": "outside_or_already_covered"}
        return {"gap_status": "missing_current_concern", "source_quote": "요리하는 모드를 만들어줘",
                "missing_action": "Add a cooking station transition"}
    monkeypatch.setattr(fixed_template_generation, "generate_fixed_template_value", generate)
    budget = []
    result = design._reconcile_duplicate_concern_continuation(
        object(), SOURCE, section="state_model", concern="transitions",
        accepted=[], rejected=[], remaining=2, original_source_text=SOURCE,
        feature=FEATURE, on_additional_call=lambda: budget.append(1))
    assert result is None and len(calls) == 2 and budget == [1]
    evidence = json.loads(calls[1][-1]["content"])
    assert evidence["active_feature"] == FEATURE["statement"]

def test_overlapping_unsupported_feature_does_not_enter_ledger(monkeypatch):
    monkeypatch.setattr(request_scope, "_template_rag", lambda: None)
    def row(statement, quote=SOURCE):
        return {"status": "feature", "statement": statement, "search_query": "crop",
                "source_quote": quote, "implementation_role": "gameplay"}
    rows = iter([row(FEATURE["statement"]), row("Cook seasonal crops"),
                 row("Create custom seasonal recipes and combine crops"),
                 row("Explore and forage wild ingredients"),
                 {"status": "complete", "statement": "", "search_query": "",
                  "source_quote": "", "implementation_role": "gameplay"}])
    def generate(*args, **kwargs):
        if "feature_ownership" in kwargs["response_schema"]["properties"]:
            return {"feature_ownership": "duplicate_or_unsupported"}
        return next(rows, {"status": "complete", "statement": "", "search_query": "",
                           "source_quote": "", "implementation_role": "gameplay"})
    monkeypatch.setattr(request_scope, "generate_fixed_template_value", generate)
    scope = request_scope.author_request_scope(object(), SOURCE)
    assert not any("forage" in r["statement"] or "custom seasonal recipes" in r["statement"]
                   for r in scope["requirements"])
    assert [r["statement"] for r in scope["requirements"]] == [
        FEATURE["statement"], "Cook seasonal crops"]


def test_canonical_ledger_rejects_invalid_ordered_guard():
    import pytest
    from minecraft_mod_ai.structured_state_runtime import validate_state_concern
    symbols = StateSymbolTable([{"name": "phase", "type": "string"}])
    left = {"kind": "context_ref", "name": "item_count"}
    for invalid in ({"kind": "literal", "value": True},
                    {"kind": "state_ref", "name": "phase"},
                    {"kind": "context_ref", "name": "phase"}):
        expression = {"kind": "compare", "op": ">=", "left": left, "right": invalid}
        with pytest.raises(ValueError, match="STATE_GUARD_NONNUMERIC_ORDERING"):
            validate_state_concern("transitions", [{"guard": expression}], symbols=symbols)
    validate_state_concern("transitions", [{"guard": {"kind": "compare", "op": ">=",
        "left": left, "right": {"kind": "number", "value": "1"}}}], symbols=symbols)


def test_positive_owned_gap_is_not_silently_discarded(monkeypatch):
    answer = {"gap_status": "missing_current_concern", "source_quote": "재배하고",
              "missing_action": "Harvest the mature planted crop"}
    def generate(*args, **kwargs):
        if "ownership" in kwargs["response_schema"]["properties"]:
            return {"ownership": "active_feature_missing_record"}
        return answer
    monkeypatch.setattr(fixed_template_generation, "generate_fixed_template_value", generate)
    result = design._reconcile_duplicate_concern_continuation(
        object(), SOURCE, section="state_model", concern="transitions",
        accepted=[], rejected=[], remaining=1, original_source_text=SOURCE,
        feature=FEATURE)
    assert result == {"source_quote": answer["source_quote"], "missing_action": answer["missing_action"]}
