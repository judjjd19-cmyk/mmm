"""Source UI state planning uses original actions, not unrelated variable IDs."""
from dataclasses import dataclass
from copy import deepcopy
import json

import pytest

from minecraft_mod_ai.source_ui_actions import source_ui_callback, action_record_identity
from minecraft_mod_ai.source_ui_state_planning import (
    PLAN_KEY, BINDING_KEY, bind_source_ui_behavior_scope, finalize_source_ui_behavior_scope,
    feature_ui_plan_bindings, validated_ui_plan_rows,
)
from minecraft_mod_ai.source_ui_callback_authoring import source_owned_ui_work


@dataclass
class Plan:
    request_scope: dict
    structured_sections: dict


def fixture():
    record = {"source_requirement_id": "feature", "trigger": "Player confirms delivery",
              "server_action": {"intent": "Read the delivery quota and current position", "inputs": []}}
    behavior = {"behavior_id": "world", "requirement_id": "feature", "intent": "Update delivery quota",
                "source_quote": "Update delivery quota", "trigger": "World tick",
                "effects": "Update delivery quota", "state_reads": [], "state_writes": ["quota"]}
    other = {"behavior_id": "other", "requirement_id": "other", "intent": "Update unrelated flag",
             "source_quote": "Update unrelated flag", "trigger": "Other tick",
             "effects": "Update unrelated flag", "state_reads": [], "state_writes": ["state_0123456789abcdef0123"]}
    vars_ = [{"name": "quota", "owner": "world", "type": "int", "default": "0",
              "unit": "count", "domain": "delivery"},
             {"name": "state_0123456789abcdef0123", "owner": "player", "type": "boolean", "default": "false",
              "unit": "flag", "domain": "unrelated"}]
    plan = Plan({"requirements": [{"requirement_id": "feature", "statement": record["trigger"]},
                                    {"requirement_id": "other", "statement": other["intent"]}],
                 "behavior_requirements": [behavior, other]},
                {"resources_and_ui": {"specification": {"interactions": [record]}},
                 "state_model": {"specification": {"variables": vars_}}})
    return plan, record


class Router:
    def __init__(self):
        self.chosen = False
        self.new = False

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        payload = json.loads(messages[-1]["content"])
        if data_name == "source_ui_state_dependency":
            assert all(row["name"] != "state_0123456789abcdef0123" for row in payload["candidates"].values())
            if not self.chosen:
                key = next(k for k, row in payload["candidates"].items() if row["name"] == "quota")
                self.chosen = True
                return {"choice": key + ":read", "source_quote": "delivery quota"}
        if data_name == "source_ui_missing_state_dependency" and not self.new:
            self.new = True
            return {"choice": "read", "source_quote": "current position"}
        return {"choice": "done", "source_quote": ""}


def test_independent_action_gets_state_before_reconciliation_and_exact_downstream_owner():
    original, record = fixture()
    before = deepcopy(original)
    plan = bind_source_ui_behavior_scope(Router(), original, package="demo")
    assert original == before
    key = action_record_identity(record)
    receipt = plan.request_scope[PLAN_KEY][key]
    behavior = next(row for row in plan.request_scope["behavior_requirements"]
                    if row["behavior_id"] == receipt["behavior_id"])
    assert behavior["state_reads"] == ["quota", "current position"]
    assert behavior["state_writes"] == []
    assert behavior["behavior_id"] == "source_ui." + key
    assert plan.request_scope["behavior_requirements"][:2] == before.request_scope["behavior_requirements"]
    # Emulate the canonical resolver's explicit world observation result;
    # this test does not pretend to have materialized that runtime producer.
    behavior["state_reads"] = ["quota"]
    behavior["runtime_state_reads"] = ["current position"]
    plan.request_scope["behavior_state_bindings"] = {"current position": {"binding": "world_state"}}
    plan = finalize_source_ui_behavior_scope(plan, package="demo")
    assert bind_source_ui_behavior_scope(Router(), plan, package="demo") is plan
    callback = {**source_ui_callback(record, package="demo"), "source_ui_record": record}
    bindings = {"parent_requirement_id": "feature", "source_ui_callbacks_json": json.dumps([callback]),
                "shared_state_contract_json": json.dumps(plan.structured_sections["state_model"]),
                BINDING_KEY: json.dumps(feature_ui_plan_bindings(plan, [callback]))}
    events, additional = source_owned_ui_work(bindings, plan.request_scope["behavior_requirements"],
                                               default_package="demo")
    assert not additional
    assert list(events) == [behavior["behavior_id"]]
    assert events[behavior["behavior_id"]]["event_id"] == callback["event_id"]
    changed = deepcopy(plan.request_scope["behavior_requirements"])
    changed[-1]["state_reads"] = ["state_0123456789abcdef0123"]
    with pytest.raises(ValueError, match="SOURCE_UI_STATE_PLAN_BEHAVIOR_DRIFT"):
        validated_ui_plan_rows(bindings, [callback], changed)
    altered = deepcopy(bindings)
    state = json.loads(altered["shared_state_contract_json"])
    state["specification"]["variables"][0]["type"] = "boolean"
    altered["shared_state_contract_json"] = json.dumps(state)
    with pytest.raises(ValueError, match="SOURCE_UI_STATE_PLAN_DECLARATION_DRIFT"):
        validated_ui_plan_rows(altered, [callback], plan.request_scope["behavior_requirements"])


def test_missing_logical_state_requires_exact_original_quote():
    plan, _ = fixture()
    class Bad(Router):
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            if data_name == "source_ui_missing_state_dependency":
                return {"choice": "read", "source_quote": "imaginary value"}
            return super().generate_structured_data(role, messages, data_name=data_name, parameters=parameters)
    with pytest.raises(ValueError, match="SOURCE_UI_STATE_DEPENDENCY_QUOTE_UNGROUNDED"):
        bind_source_ui_behavior_scope(Bad(), plan, package="demo")


def test_finalization_rejects_lost_dependency():
    original, _ = fixture()
    plan = bind_source_ui_behavior_scope(Router(), original, package="demo")
    plan.request_scope["behavior_requirements"][-1]["state_reads"] = []
    with pytest.raises(ValueError, match="SOURCE_UI_STATE_PLAN_DEPENDENCY_LOST"):
        finalize_source_ui_behavior_scope(plan, package="demo")
