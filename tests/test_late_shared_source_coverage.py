"""Late shared-source coverage must retain actual requirement owners."""
from copy import deepcopy
from dataclasses import replace
import json

import pytest

from minecraft_mod_ai.authored_plan import AuthoredPlan
from minecraft_mod_ai.construction_task import BehaviorRequirement
from minecraft_mod_ai.construction_planner import plan_construction_tasks
from minecraft_mod_ai import construction_owned_source_remainders as late


def fixture(monkeypatch):
    source = "Operate the crane and schedule deliveries."
    span = {"text": source, "start": 0, "end": len(source)}
    partial = " and schedule deliveries."
    current = BehaviorRequirement("crane", "lift", "Operate crane",
                                  "Operate the crane", "Crane control",
                                  "Move the load with the crane").to_dict()
    raw = BehaviorRequirement("partial", "lift", partial, partial, "", partial,
                              source_status="source_preserved_unresolved").to_dict()
    sibling = BehaviorRequirement("source_ui.schedule", "deliver", "Schedule delivery",
                                  "Schedule through the approved interface",
                                  "Submit schedule", "Persist a delivery appointment").to_dict()
    scope = {"requested_prompt": source, "requirements": [
        {"requirement_id": "lift", "statement": "Operate the crane",
         "source_span": deepcopy(span), "implementation_role": "gameplay"},
        {"requirement_id": "deliver", "statement": "Schedule deliveries",
         "source_span": deepcopy(span), "implementation_role": "gameplay"}],
        "behavior_requirements": [current, raw, sibling]}
    def owners(plan, package):
        return {
            row["requirement_id"]: [{"behavior_id": row["behavior_id"],
                                     "behavior": deepcopy(row),
                                     "action_id": row["requirement_id"],
                                     "source_action_record": {"trigger": row["trigger"],
                                                              "intent": row["effects"]},
                                     "record_sha256": "fixture",
                                     "event": {"event_id": row["behavior_id"]},
                                     "resolved": {}, "state_declarations": {}}]
            for row in plan.request_scope["behavior_requirements"]
            if row["behavior_id"] == "source_ui.schedule"}
    monkeypatch.setattr(late, "_validated_action_owners", owners)
    return AuthoredPlan(source, "Approved", request_scope=scope)


class Router:
    def __init__(self, decision="OWNED"):
        self.decision = decision
        self.calls = []

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        assert data_name == "construction_late_source_remainder_coverage"
        evidence = json.loads(messages[-1]["content"])
        assert evidence["coverage_kind"] == "partial_shared_source_v1"
        assert evidence["grounded_current_behaviors"][0]["behavior"]["behavior_id"] == "crane"
        assert evidence["finalized_sibling_owners"][0]["finalized_owners"][0]["behavior_id"] == "source_ui.schedule"
        self.calls.append(evidence)
        return {"decision": self.decision}


def test_partial_remainder_is_rechecked_after_sibling_action_finalization(monkeypatch):
    plan = fixture(monkeypatch)
    router = Router()
    resolved = late.reconcile_owned_source_remainders(router, plan, package="demo")
    assert len(router.calls) == 1
    assert len(plan.request_scope["behavior_requirements"]) == 3
    assert {r["behavior_id"] for r in resolved.request_scope["behavior_requirements"]} == {
        "crane", "source_ui.schedule"}
    receipt = resolved.request_scope[late.KEY]["partial"]
    assert receipt["source_behavior"]["source_quote"] == " and schedule deliveries."
    assert receipt["grounded_current_behavior_ids"] == ["crane"]
    assert receipt["sibling_owner_behavior_ids"] == ["source_ui.schedule"]
    assert receipt["semantic_status"] == "model_adjudicated_runtime_unverified"
    late.validate_owned_source_remainders(resolved, package="demo")
    assert {t.behavior_id for t in plan_construction_tasks(resolved.request_scope, (), {}, None)} == {
        "crane", "source_ui.schedule"}
    replay = Router()
    assert late.reconcile_owned_source_remainders(replay, resolved, package="demo") == resolved
    assert replay.calls == []


def test_declined_coverage_does_not_waive_raw_source(monkeypatch):
    plan = fixture(monkeypatch)
    resolved = late.reconcile_owned_source_remainders(Router("SOURCE_REQUIRED"), plan, package="demo")
    assert late.KEY not in resolved.request_scope
    with pytest.raises(ValueError, match="CONSTRUCTION_SOURCE_REVIEW_REQUIRED: partial"):
        plan_construction_tasks(resolved.request_scope, (), {}, None)


@pytest.mark.parametrize("removed", ["crane", "source_ui.schedule"])
def test_missing_owner_invalidates_partial_coverage(monkeypatch, removed):
    plan = fixture(monkeypatch)
    resolved = late.reconcile_owned_source_remainders(Router(), plan, package="demo")
    scope = deepcopy(resolved.request_scope)
    scope["behavior_requirements"] = [r for r in scope["behavior_requirements"]
                                     if r["behavior_id"] != removed]
    stale = replace(resolved, request_scope=scope)
    with pytest.raises(ValueError, match="CONSTRUCTION_OWNED_REMAINDER_OWNER_DRIFT"):
        late.validate_owned_source_remainders(stale, package="demo")
    replay = Router()
    restored = late.reconcile_owned_source_remainders(replay, stale, package="demo")
    assert replay.calls == []
    assert any(r["behavior_id"] == "partial" for r in restored.request_scope["behavior_requirements"])
    assert late.KEY not in restored.request_scope


def test_changed_sibling_requires_new_semantic_decision(monkeypatch):
    plan = fixture(monkeypatch)
    resolved = late.reconcile_owned_source_remainders(Router(), plan, package="demo")
    scope = deepcopy(resolved.request_scope)
    for row in scope["behavior_requirements"]:
        if row["behavior_id"] == "source_ui.schedule":
            row["effects"] = "Display a schedule, but do not create a delivery appointment"
    stale = replace(resolved, request_scope=scope)
    with pytest.raises(ValueError, match="CONSTRUCTION_OWNED_REMAINDER_OWNER_DRIFT"):
        late.validate_owned_source_remainders(stale, package="demo")
    router = Router("SOURCE_REQUIRED")
    updated = late.reconcile_owned_source_remainders(router, stale, package="demo")
    assert len(router.calls) == 1
    assert any(r["behavior_id"] == "partial" for r in updated.request_scope["behavior_requirements"])


def test_unrelated_source_span_cannot_discharge_partial_remainder(monkeypatch):
    plan = fixture(monkeypatch)
    scope = deepcopy(plan.request_scope)
    source = scope["requested_prompt"]
    start = source.index("schedule")
    scope["requirements"][1]["source_span"] = {"text": source[start:], "start": start, "end": len(source)}
    # Different spans are not the shared-envelope case. The existing
    # explicit source-review path must decide any genuinely missing text.
    router = Router()
    result = late.reconcile_owned_source_remainders(router, replace(plan, request_scope=scope), package="demo")
    assert router.calls == []
    assert late.KEY not in result.request_scope
