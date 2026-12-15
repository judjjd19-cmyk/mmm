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
    def generate_structured_data(self, role, messages, *, data_name, parameters):
        payload = json.loads(messages[-1]["content"])
        if data_name == "source_ui_clause_dependencies":
            available = payload["existing_data"]
            assert all(row["name"] != "state_0123456789abcdef0123"
                       for row in available.values())
            quota = next(k for k, row in available.items() if row["name"] == "quota")
            clause = payload["source_clause"]
            return {"dependencies": [
                {"name": name, "access": "read", "binding": binding}
                for name, binding in (("delivery quota", quota), ("current position", "new_data"))
                if name in clause
            ]}
        raise AssertionError(data_name)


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


@pytest.mark.parametrize("resume", [False, True])
def test_paraphrased_action_reuses_planned_ui_inputs_and_original_behavior_id(resume):
    original, record = fixture()
    record["trigger"] = "When the player opens the delivery station with an order"
    behavior = original.request_scope["behavior_requirements"][0]
    behavior.update(behavior_id="open_delivery", trigger="Player opens a delivery interface with an order",
                    intent="Open the delivery station for the order",
                    effects=record["server_action"]["intent"],
                    state_reads=["Delivery interface contents"], state_writes=[])

    class Match(Router):
        selected = "open_delivery"

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            if data_name == "source_ui_occurrence_owner":
                assert set(parameters["properties"]["choice"]["enum"]) == {
                    "separate_action", "open_delivery",
                }
                return {"choice": self.selected}
            return super().generate_structured_data(role, messages, data_name=data_name, parameters=parameters)

    key = action_record_identity(record)
    router = Match()
    prior = original
    if resume:
        router.selected = "separate_action"
        prior = bind_source_ui_behavior_scope(router, original, package="demo")
        prior.request_scope[PLAN_KEY][key].pop("distinct_occurrences_sha256", None)
        router.selected = "open_delivery"
    plan = bind_source_ui_behavior_scope(router, prior, package="demo")
    rows = plan.request_scope["behavior_requirements"]
    assert [row["behavior_id"] for row in rows] == ["open_delivery", "other"]
    assert rows[0]["trigger"] == record["trigger"]
    assert rows[0]["state_reads"] == ["quota", "current position"]
    assert plan.request_scope[PLAN_KEY][key]["baseline_behavior"] == behavior
    assert plan.request_scope[PLAN_KEY][key]["behavior_id"] == "open_delivery"


def test_existing_dependency_must_select_a_real_binding_id():
    from minecraft_mod_ai.structured_output import StructuredOutputValidationError

    plan, _ = fixture()
    class Bad(Router):
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            if data_name == "source_ui_clause_dependencies":
                return {"dependencies": [
                    {"name": "imaginary value", "access": "read", "binding": "invented_id"}
                ]}
            return super().generate_structured_data(role, messages, data_name=data_name, parameters=parameters)
    with pytest.raises(StructuredOutputValidationError, match="invented_id"):
        bind_source_ui_behavior_scope(Bad(), plan, package="demo")


@pytest.mark.parametrize("local_access", ["read", "write", "read_write"])
def test_action_result_is_not_an_external_dependency_for_exact_trigger_match(local_access):
    plan, record = fixture()
    record["server_action"]["intent"] = "Assemble the trip summary from the delivery quota"
    base = plan.request_scope["behavior_requirements"][0]
    base.update(trigger=record["trigger"], state_reads=["trip summary", "quota"])

    class ActionRouter(Router):
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            answer = super().generate_structured_data(
                role, messages, data_name=data_name, parameters=parameters)
            if json.loads(messages[-1]["content"])["source_clause_index"] == 1:
                answer["dependencies"].append({
                    "name": "trip summary", "access": local_access, "binding": "action_local",
                })
            return answer

    bound = bind_source_ui_behavior_scope(ActionRouter(), plan, package="demo")
    key = action_record_identity(record)
    receipt = bound.request_scope[PLAN_KEY][key]
    assert receipt["behavior_id"] == base["behavior_id"]
    assert bound.request_scope["behavior_requirements"][0]["state_reads"] == ["quota"]
    # The pre-existing source behavior really writes quota. A temporary
    # result must not introduce another external write or erase that one.
    assert bound.request_scope["behavior_requirements"][0]["state_writes"] == base["state_writes"]
    assert not bound.request_scope["behavior_requirements"][0].get("runtime_state_writes")
    assert all(d["name"] != "trip summary" for d in receipt["decisions"])
    assert receipt["baseline_behavior"] == base


def test_existing_bindings_use_actual_clause_and_declared_output_stays_local():
    from minecraft_mod_ai.source_ui_state_planning import _plan_action

    plan, record = fixture()
    record["trigger"] = "Player opens the station while holding a charged crystal"
    record["server_action"]["intent"] = "Assemble the trip summary"
    plan.structured_sections["behavior_contract"] = {"specification": {
        "inputs": [{"source_requirement_id": "feature", "identity": {"name": "charged crystal type"}}],
        "outputs": [{"source_requirement_id": "feature", "name": "trip summary"}],
    }}
    base = plan.request_scope["behavior_requirements"][0]
    base["runtime_state_reads"] = ["charged crystal type", "trip summary"]
    row = {}

    class EchoingRouter(Router):
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            payload = json.loads(messages[-1]["content"])
            clause = payload["source_clause_index"]
            name = "charged crystal type" if clause == 0 else "trip summary"
            binding = next(key for key, entry in payload["existing_data"].items()
                           if entry["name"] == name)
            return {"dependencies": [{
                "name": "crystal variant" if clause == 0 else "trip summary",
                "access": "read", "binding": binding,
            }]}

    decisions = _plan_action(
        EchoingRouter(), plan, record, plan.request_scope["behavior_requirements"], row)
    assert row["runtime_state_reads"] == ["charged crystal type"]
    assert decisions == [{
        "kind": "runtime", "name": "charged crystal type", "access": "read",
        "source_quote": record["trigger"],
    }]


def test_saved_action_recovers_declared_trigger_read_without_model_call():
    plan, record = fixture()
    record["trigger"] = "Player submits using current quota"
    plan.structured_sections["state_model"]["specification"]["variables"][0]["name"] = "current_quota"

    class EmptyPlanner:
        def generate_structured_data(self, *args, **kwargs):
            return {"dependencies": []}

    planned = bind_source_ui_behavior_scope(EmptyPlanner(), plan, package="demo")
    key = action_record_identity(record)
    event = planned.request_scope[PLAN_KEY][key]["event"]
    action = planned.request_scope["behavior_requirements"][-1]
    assert action["state_reads"] == ["current_quota"]
    action["state_reads"] = []
    saved = finalize_source_ui_behavior_scope(planned, package="demo")
    recovered = bind_source_ui_behavior_scope(None, saved, package="demo")
    updated = finalize_source_ui_behavior_scope(recovered, package="demo")
    receipt = updated.request_scope[PLAN_KEY][key]
    assert receipt["event"] == event
    assert receipt["resolved"]["state_reads"] == ["current_quota"]
    assert not receipt["resolved"]["state_writes"]


def test_compound_source_is_never_a_state_identity():
    from minecraft_mod_ai.source_ui_state_planning import _atomic_source_pages
    clause = "Service returns current_stage, unlocked item set, and per-item progress timers"
    pages = list(_atomic_source_pages([clause]))
    quotes = {span["quote"] for page in pages for span in page.values()}
    assert clause not in quotes
    assert "current_stage" in quotes
    assert "unlocked item set" in quotes
    assert "per-item progress timers" in quotes
    assert all("," not in quote for quote in quotes)
    for page in pages:
        for span in page.values():
            assert clause[span["start"]:span["end"]] == span["quote"]


def test_alias_access_merge_and_compound_plan_progress():
    from minecraft_mod_ai.source_ui_state_planning import _plan_action
    plan, record = fixture()
    record["server_action"]["intent"] = "Read quota, delivery quota, and current position; update quota"
    row = {"state_reads": [], "state_writes": []}
    class Multi(Router):
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            payload = json.loads(messages[-1]["content"])
            if data_name == "source_ui_clause_dependencies" and payload["source_clause_index"] == 1:
                quota = next(k for k, row in payload["existing_data"].items() if row["name"] == "quota")
                return {"dependencies": [
                    {"name": "quota", "access": "read_write", "binding": quota},
                    {"name": "delivery quota", "access": "read", "binding": quota},
                    {"name": "current position", "access": "read", "binding": "new_data"},
                ]}
            return super().generate_structured_data(role, messages, data_name=data_name, parameters=parameters)
    decisions = _plan_action(Multi(), plan, record, plan.request_scope["behavior_requirements"], row)
    assert row["state_reads"] == ["quota", "current position"]
    assert row["state_writes"] == ["quota"]
    assert len(decisions) == 2
    assert decisions[0]["access"] == "read_write"
    assert decisions[0]["source_quotes"] == [record["server_action"]["intent"]]


def test_finalization_rejects_lost_dependency():
    original, _ = fixture()
    plan = bind_source_ui_behavior_scope(Router(), original, package="demo")
    plan.request_scope["behavior_requirements"][-1]["state_reads"] = []
    with pytest.raises(ValueError, match="SOURCE_UI_STATE_PLAN_DEPENDENCY_LOST"):
        finalize_source_ui_behavior_scope(plan, package="demo")


def test_legacy_ui_receipt_rebuilds_only_stale_overlay():
    from minecraft_mod_ai.source_ui_state_planning import recover_source_ui_behavior_scope
    original, record = fixture()
    old = bind_source_ui_behavior_scope(Router(), original, package="demo")
    key = action_record_identity(record)
    old.request_scope[PLAN_KEY][key].pop("dependency_schema")
    before = deepcopy(old)
    recovered = recover_source_ui_behavior_scope(None, old, package="demo")
    assert old == before
    assert recovered.request_scope[PLAN_KEY] == {}
    assert recovered.request_scope["behavior_requirements"] == original.request_scope["behavior_requirements"]
    rebuilt = bind_source_ui_behavior_scope(Router(), recovered, package="demo", prepared=True)
    assert rebuilt.request_scope[PLAN_KEY][key]["dependency_schema"] == "mmm/ui-state-source-clause-v5"
    assert rebuilt.request_scope["behavior_requirements"] == bind_source_ui_behavior_scope(
        Router(), original, package="demo").request_scope["behavior_requirements"]


def test_changed_action_identity_and_removed_action_do_not_reuse_old_graph():
    from minecraft_mod_ai.source_ui_state_planning import recover_source_ui_behavior_scope
    original, record = fixture()
    plan = bind_source_ui_behavior_scope(Router(), original, package="demo")
    key = action_record_identity(record)
    changed = deepcopy(plan)
    new_record = changed.structured_sections["resources_and_ui"]["specification"]["interactions"][0]
    new_record["server_action"]["label"] = "Delivery"
    new_key = action_record_identity(new_record)
    assert key != new_key
    rebuilt = bind_source_ui_behavior_scope(Router(), changed, package="demo")
    assert set(rebuilt.request_scope[PLAN_KEY]) == {new_key}
    assert "source_ui." + key not in {row["behavior_id"] for row in rebuilt.request_scope["behavior_requirements"]}
    removed = deepcopy(plan)
    removed.structured_sections["resources_and_ui"]["specification"]["interactions"] = []
    restored = recover_source_ui_behavior_scope(None, removed, package="demo")
    assert restored.request_scope["behavior_requirements"] == original.request_scope["behavior_requirements"]
    assert restored.request_scope[PLAN_KEY] == {}


def test_stale_attached_owner_restores_exact_original_from_checkpoint(monkeypatch):
    from minecraft_mod_ai.source_ui_state_planning import recover_source_ui_behavior_scope
    from minecraft_mod_ai.construction_task import BehaviorRequirement
    original, record = fixture()
    base = original.request_scope["behavior_requirements"][0]
    base["trigger"] = record["trigger"]
    base["source_quote"] = record["trigger"]
    original.request_scope["requirements"][0]["statement"] = record["trigger"]
    # A historical receipt may attach to an existing behavior and have no
    # baseline snapshot. Recover the exact checkpoint, not a subtraction.
    plan = deepcopy(original)
    owner = base["behavior_id"]
    key = action_record_identity(record)
    plan.request_scope["behavior_requirements"][0]["state_reads"] = ["wrong old state"]
    plan.request_scope[PLAN_KEY] = {key: {
        "behavior_id": owner, "event": source_ui_callback(record, package="demo"),
        "record_sha256": "old", "decisions": []}}
    class Checkpoint:
        def claim(self):
            from contextlib import nullcontext
            return nullcontext()
        def load(self, requirement):
            assert requirement["requirement_id"] == "feature"
            return (BehaviorRequirement(**{**base, "state_reads": tuple(base["state_reads"]),
                                            "state_writes": tuple(base["state_writes"])}),)
    monkeypatch.setattr("minecraft_mod_ai.construction_behavior_checkpoint.BehaviorPlanningCheckpoint",
                        lambda *args: Checkpoint())
    restored = recover_source_ui_behavior_scope(None, plan, package="demo")
    assert restored.request_scope["behavior_requirements"] == [
        BehaviorRequirement(**base).to_dict(), *original.request_scope["behavior_requirements"][1:],
    ]
    assert restored.request_scope[PLAN_KEY] == {}


def test_atomic_offsets_do_not_match_inside_a_conjunction():
    from minecraft_mod_ai.source_ui_state_planning import _atomic_source_pages
    text = "cargo and a"
    spans = [span for page in _atomic_source_pages([text]) for span in page.values()]
    assert [span["start"] for span in spans if span["quote"] == "a"] == [10]


def test_stale_action_does_not_replan_unchanged_sibling():
    from minecraft_mod_ai.source_ui_state_planning import recover_source_ui_behavior_scope
    original, record = fixture()
    sibling = deepcopy(record)
    sibling["trigger"] = "Player reviews delivery"
    original.structured_sections["resources_and_ui"]["specification"]["interactions"].append(sibling)
    plan = bind_source_ui_behavior_scope(Router(), original, package="demo")
    old_key = action_record_identity(record)
    sibling_key = action_record_identity(sibling)
    saved = deepcopy(plan.request_scope[PLAN_KEY][sibling_key])
    changed = deepcopy(plan)
    changed.structured_sections["resources_and_ui"]["specification"]["interactions"][0]["server_action"]["label"] = "Changed"
    prepared = recover_source_ui_behavior_scope(None, changed, package="demo")
    assert prepared.request_scope[PLAN_KEY] == {sibling_key: saved}
    rebuilt = bind_source_ui_behavior_scope(Router(), prepared, package="demo", prepared=True)
    assert rebuilt.request_scope[PLAN_KEY][sibling_key] == saved
    assert old_key not in rebuilt.request_scope[PLAN_KEY]
    assert len(rebuilt.request_scope[PLAN_KEY]) == 2


def test_replayed_receipt_cannot_invent_source_clause():
    from minecraft_mod_ai.source_ui_state_planning import recover_source_ui_behavior_scope
    original, record = fixture()
    plan = bind_source_ui_behavior_scope(Router(), original, package="demo")
    key = action_record_identity(record)
    plan.request_scope[PLAN_KEY][key]["decisions"][0]["source_quote"] = "not an original clause"
    restored = recover_source_ui_behavior_scope(None, plan, package="demo")
    assert not restored.request_scope[PLAN_KEY]
    assert restored.request_scope["behavior_requirements"] == original.request_scope["behavior_requirements"]

def test_inherited_presentation_output_is_not_reintroduced_as_runtime_input():
    from minecraft_mod_ai.source_ui_state_planning import _retain_original_action_dependencies
    from minecraft_mod_ai.construction_behavior_state import _identifier_parts

    baseline = {"state_reads": ["result text", "limit"], "state_writes": [],
                "runtime_state_reads": ["result text", "actual clock"], "runtime_state_writes": []}
    row = {"trigger": "Player confirms operation"}
    variables = {"result text": {}, "limit": {}}
    bindings = {"result text": {"binding": "world_state"},
                "actual clock": {"binding": "world_state"}}
    _retain_original_action_dependencies(row, baseline, variables, bindings,
        output_names={_identifier_parts("result text")})
    assert row["state_reads"] == ["limit"]
    assert "result text" not in row["runtime_state_reads"]
    assert "actual clock" in row["runtime_state_reads"]


def test_semantic_dependency_list_uses_token_budget_not_span_caps():
    from jsonschema import Draft202012Validator
    from minecraft_mod_ai.model_output_atomicity_contract import (
        effective_model_transport_schema, effective_structured_output_token_ceiling,
    )
    from minecraft_mod_ai.source_ui_state_planning import _plan_action
    plan, record = fixture()
    record["server_action"]["intent"] = "Inspect all required delivery data."
    row = {}
    names = ["field " + str(i) for i in range(80)]
    names.append("a detailed compound data identity that must not be cut after six words " + "x" * 150)
    class SemanticRouter:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            context = json.loads(messages[-1]["content"])
            if context["source_clause_index"] == 0:
                return {"dependencies": []}
            response = {"dependencies": [{"name": name, "access": "read", "binding": "new_data"}
                                         for name in names]}
            wire = effective_model_transport_schema(effective_model_transport_schema(parameters))
            assert "maxItems" not in wire["properties"]["dependencies"]
            assert "maxLength" not in wire["properties"]["dependencies"]["items"]["properties"]["name"]
            assert Draft202012Validator(wire).is_valid(response)
            assert effective_structured_output_token_ceiling(parameters) > 0
            return response
    decisions = _plan_action(SemanticRouter(), plan, record, plan.request_scope["behavior_requirements"], row)
    assert row["state_reads"] == names
    assert all(d["source_quote"] == record["server_action"]["intent"] for d in decisions)


def test_finalized_ui_action_is_real_owner_of_shared_source_envelope():
    """Exercise the actual action receipt ABI, not a mocked owner catalogue."""
    from minecraft_mod_ai.construction_owned_source_remainders import (
        KEY, reconcile_owned_source_remainders, validate_owned_source_remainders,
    )
    from minecraft_mod_ai.construction_task import BehaviorRequirement
    from minecraft_mod_ai.construction_planner import plan_construction_tasks

    plan, record = fixture()
    source = "Maintain a flag and let players check the delivery quota and position."
    span = {"text": source, "start": 0, "end": len(source)}
    scope = plan.request_scope
    scope["requested_prompt"] = source
    for requirement in scope["requirements"]:
        requirement["source_span"] = deepcopy(span)
    scope["requirements"][0]["statement"] = "Read the delivery quota and current position"
    scope["requirements"][1]["statement"] = "Update unrelated flag"
    scope["behavior_requirements"][0] = BehaviorRequirement(
        "raw", "feature", source, source, "", source,
        source_status="source_preserved_unresolved").to_dict()
    scope["behavior_requirements"][1]["source_quote"] = source
    bound = bind_source_ui_behavior_scope(Router(), plan, package="demo")
    key = action_record_identity(record)
    receipt = bound.request_scope[PLAN_KEY][key]
    action = next(row for row in bound.request_scope["behavior_requirements"]
                  if row["behavior_id"] == receipt["behavior_id"])
    assert action["behavior_id"] == "source_ui." + key
    action["state_reads"] = ["quota"]
    action["runtime_state_reads"] = ["current position"]
    bound.request_scope["behavior_state_bindings"] = {
        "current position": {"binding": "world_state"}}
    bound = finalize_source_ui_behavior_scope(bound, package="demo")

    class Review:
        calls = 0
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            assert data_name == "construction_owned_source_remainder"
            evidence = json.loads(messages[-1]["content"])
            assert evidence["approved_requirement"]["requirement_id"] == "feature"
            owners = evidence["finalized_requirement_owners"]
            assert len(owners) == 1
            assert owners[0]["record_sha256"] == receipt["record_sha256"]
            assert owners[0]["event"] == receipt["event"]
            self.calls += 1
            return {"decision": "OWNED"}

    router = Review()
    reconciled = reconcile_owned_source_remainders(router, bound, package="demo")
    assert router.calls == 1
    assert set(reconciled.request_scope[KEY]) == {"raw"}
    assert reconciled.request_scope[KEY]["raw"]["owner_behavior_ids"] == [action["behavior_id"]]
    validate_owned_source_remainders(reconciled, package="demo")
    assert {task.behavior_id for task in plan_construction_tasks(
        reconciled.request_scope, (), {}, None)} == {"other", action["behavior_id"]}
    again = reconcile_owned_source_remainders(router, reconciled, package="demo")
    assert again == reconciled
    assert router.calls == 1
    stale = deepcopy(reconciled)
    action_row = next(row for row in stale.request_scope["behavior_requirements"]
                      if row["behavior_id"] == action["behavior_id"])
    action_row["state_reads"] = []
    with pytest.raises(ValueError, match="FINALIZED_OWNER_DRIFT"):
        validate_owned_source_remainders(stale, package="demo")



def test_stale_attached_owner_without_checkpoint_keeps_worksheet_authority(monkeypatch):
    from contextlib import nullcontext
    from minecraft_mod_ai.source_ui_state_planning import recover_source_ui_behavior_scope
    from minecraft_mod_ai.construction_planner import WORKSHEET_OCCURRENCES, WORKSHEET_STATE_AUTHORITY
    from minecraft_mod_ai.construction_task import BehaviorRequirement

    original, record = fixture()
    base = deepcopy(original.request_scope["behavior_requirements"][0])
    owner = base["behavior_id"]
    key = action_record_identity(record)
    original.request_scope[WORKSHEET_OCCURRENCES] = {"feature": [{"concern": "resources_and_ui.interactions", "record": {"trigger": record["trigger"]}}]}
    original.request_scope[WORKSHEET_STATE_AUTHORITY] = {"variables": [{"name": "known"}]}
    original.request_scope["requested_prompt"] = base["source_quote"]
    plan = deepcopy(original)
    plan.request_scope["behavior_requirements"][0]["state_reads"] = ["wrong old state"]
    plan.request_scope[PLAN_KEY] = {key: {
        "behavior_id": owner, "event": source_ui_callback(record, package="demo"),
        "record_sha256": "old", "decisions": []}}
    class Checkpoint:
        def claim(self):
            return nullcontext()
        def load(self, requirement):
            return None
    monkeypatch.setattr("minecraft_mod_ai.construction_behavior_checkpoint.BehaviorPlanningCheckpoint",
                        lambda *args: Checkpoint())
    def author(local, router, *, checkpoint):
        assert local["requirements"] == [original.request_scope["requirements"][0]]
        for name in ("requested_prompt", WORKSHEET_OCCURRENCES, WORKSHEET_STATE_AUTHORITY):
            assert local[name] == original.request_scope[name]
        return (BehaviorRequirement(**base),)
    monkeypatch.setattr("minecraft_mod_ai.construction_planner.author_behavior_requirements", author)
    restored = recover_source_ui_behavior_scope(None, plan, package="demo")
    assert restored.request_scope["behavior_requirements"][0] == BehaviorRequirement(**base).to_dict()
    assert restored.request_scope[PLAN_KEY] == {}


@pytest.mark.parametrize("selected", ["separate_action", "submit_owner"])
def test_explicit_partition_recovers_only_matching_triggerless_behavior(selected):
    from minecraft_mod_ai.source_interaction_partition import partition_interactions
    from minecraft_mod_ai.source_ui_state_planning import _reuse_planned_ui_occurrences

    original, _ = fixture()
    record = {
        "source_requirement_id": "feature",
        "trigger": "Player right-clicks a placed ProcessingBlock. "
                   "The interaction opens ProcessingScreen, a two-panel interface.",
        "server_action": {"intent": "On Process button confirmation, the server validates and grants output.",
                          "inputs": []},
        "client_feedback": "Show output."}
    sections = deepcopy(original.structured_sections)
    sections["resources_and_ui"]["specification"]["interactions"] = [record]
    migrated = partition_interactions(None, sections, {"feature"}, exact_only=True)
    submitted = migrated["resources_and_ui"]["specification"]["interactions"][1]
    key = action_record_identity(submitted)
    synthetic = "source_ui." + key
    baseline = {
        "behavior_id": "submit_owner", "requirement_id": "feature",
        "source_quote": "Process materials", "intent": "Validate and grant output",
        "trigger": "", "effects": submitted["server_action"]["intent"],
        "state_reads": [], "state_writes": []}
    scope = deepcopy(original.request_scope)
    scope["behavior_requirements"].extend([
        deepcopy(baseline),
        {**baseline, "behavior_id": "pinned", "event_binding": "pinned_event"},
        {**baseline, "behavior_id": "site", "source_site_ref": "java/site"},
        {**baseline, "behavior_id": "other_feature", "requirement_id": "other"},
        {**baseline, "behavior_id": "unresolved", "source_status": "source_preserved_unresolved"},
        {**baseline, "behavior_id": synthetic, "trigger": submitted["trigger"]},
    ])
    receipts = {key: {"behavior_id": synthetic}}

    class Match(Router):
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            assert data_name == "source_ui_occurrence_owner"
            assert set(parameters["properties"]["choice"]["enum"]) == {
                "separate_action", "submit_owner"}
            return {"choice": selected}

    plan = Plan(scope, migrated)
    assert _reuse_planned_ui_occurrences(Match(), scope, {key: submitted}, receipts, {}, plan=plan)
    rows = {row["behavior_id"]: row for row in scope["behavior_requirements"]}
    assert rows["world"]["trigger"] == "World tick"
    assert rows["pinned"]["event_binding"] == "pinned_event"
    assert rows["site"]["source_site_ref"] == "java/site"
    assert rows["unresolved"]["source_status"] == "source_preserved_unresolved"
    if selected == "submit_owner":
        assert synthetic not in rows
        assert rows["submit_owner"]["trigger"] == submitted["trigger"]
        assert receipts[key]["behavior_id"] == "submit_owner"
        assert receipts[key]["baseline_behavior"] == baseline
    else:
        assert synthetic in rows
        assert rows["submit_owner"] == baseline
        assert receipts[key]["behavior_id"] == synthetic
        assert receipts[key]["distinct_occurrences_sha256"]



def test_approved_ui_receipt_survives_trigger_provenance_replay():
    from minecraft_mod_ai.construction_planner import author_behavior_requirements, WORKSHEET_OCCURRENCES
    plan, record = fixture()
    record["trigger"] = "On Deliver button confirmation"
    plan.request_scope["requirements"][0]["statement"] = "Deliver materials."
    plan.request_scope[WORKSHEET_OCCURRENCES] = {"feature": [
        {"concern": "resources_and_ui.interactions",
         "record": {"trigger": record["trigger"], "server_action": record["server_action"]["intent"]}}]}
    bound = bind_source_ui_behavior_scope(Router(), plan, package="demo")
    owner = bound.request_scope[PLAN_KEY][action_record_identity(record)]["behavior_id"]
    for row in bound.request_scope["behavior_requirements"]:
        if row["behavior_id"] == owner:
            row["source_quote"] = "Deliver materials."
            row["trigger"] = ""
    replay = author_behavior_requirements(bound.request_scope, None)
    assert next(row.trigger for row in replay if row.behavior_id == owner) == record["trigger"]
    # The exact validated source receipt is required, not a matching label
    # borrowed from another requirement or an unapproved input.
    missing = deepcopy(bound.request_scope)
    missing.pop(WORKSHEET_OCCURRENCES)
    replay = author_behavior_requirements(missing, None)
    assert next(row.trigger for row in replay if row.behavior_id == owner) == ""
    restored = bind_source_ui_behavior_scope(Router(), bound, package="demo")
    assert next(row["trigger"] for row in restored.request_scope["behavior_requirements"]
                if row["behavior_id"] == owner) == record["trigger"]
