"""Separate actual source activations and verify the sampled callback boundary."""
from copy import deepcopy
from dataclasses import dataclass

import pytest

from minecraft_mod_ai.compound_runtime_interactions import (
    compatible_runtime_behavior, explicit_compound_trigger, project_runtime_interaction,
    runtime_interaction_event_matches, runtime_occurrence_family,
)
from minecraft_mod_ai.construction_planner import bind_worksheet_occurrence_contracts
from minecraft_mod_ai.source_occurrence_integrity import occurrence_family
from minecraft_mod_ai.source_owned_hook import _event_candidates_for_occurrence
from minecraft_mod_ai.source_ui_actions import (
    action_record_identity, deferred_ui_interactions, native_interaction_records,
    native_interactions, source_ui_preflight_sections,
)
from minecraft_mod_ai.source_ui_state_planning import (
    PLAN_KEY, bind_source_ui_behavior_scope, finalize_source_ui_behavior_scope,
    planned_ui_events, validate_native_interaction_owners,
)


@dataclass
class Plan:
    request_scope: dict
    structured_sections: dict
    content_design: dict


def _fixture():
    source = "Create a periodically updated processing device."
    record = {
        "source_requirement_id": "device",
        "trigger": "Player right-clicks a placed device block, or an in-game day transition fires the update cycle.",
        "server_action": {"intent": "Initialize device storage; reserve input.\nOn day transition, advance stored work.", "inputs": []},
        "client_feedback": "Display remaining work. Right-clicking a completed device block triggers collection: server transfers output and clears storage. Show the remaining capacity.",
    }
    sections = {"resources_and_ui": {"specification": {"interactions": [record]}}}
    scope = {"requested_prompt": source, "requirements": [{"requirement_id": "device",
             "statement": source, "source_span": {"text": source, "start": 0, "end": len(source)}}],
             "behavior_requirements": []}
    return Plan(scope, sections, {}), record


def _world_tick():
    owner = "net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents"
    return {"event_owner": owner, "event_field": "END_WORLD_TICK",
            "event_id": owner + "#END_WORLD_TICK", "return_type": "void",
            "parameters": ["net.minecraft.server.level.ServerLevel"]}


class Router:
    def generate_structured_data(self, role, messages, *, data_name, parameters):
        if data_name == "source_ui_clause_dependencies":
            return {"dependencies": []}
        if data_name == "native_interaction_occurrence_owner":
            return {"choice": "separate_action"}
        raise AssertionError(data_name)


def test_project_native_and_sampled_owners_without_changing_worksheet():
    plan, original = _fixture()
    before = deepcopy(plan)
    physical, collection, sampled = native_interactions(plan.structured_sections)
    assert native_interaction_records(plan.structured_sections) == [original]
    assert [runtime_occurrence_family(row) for row in (physical, collection, sampled)] == [
        "block_use", "block_use", "sampled_world_clock"]
    assert physical["server_action"]["intent"] == "Initialize device storage; reserve input."
    assert sampled["server_action"]["intent"] == "On day transition, advance stored work."
    assert collection["server_action"]["intent"] == "server transfers output and clears storage."
    assert "transfers output" not in physical["client_feedback"]
    assert "Display remaining work." in physical["client_feedback"]
    assert "Show the remaining capacity." in physical["client_feedback"]
    assert len({action_record_identity(row) for row in (physical, collection, sampled)}) == 3
    assert deferred_ui_interactions(plan.structured_sections) == []
    checking = source_ui_preflight_sections(plan.structured_sections)
    assert checking["resources_and_ui"]["specification"]["interactions"] == []
    assert plan == before
    projected = bind_worksheet_occurrence_contracts(plan)
    records = projected.request_scope["approved_worksheet_occurrences"]["device"]
    assert [row["record"]["trigger"] for row in records] == [
        physical["trigger"], collection["trigger"], sampled["trigger"]]


def test_three_exact_source_records_have_distinct_behavior_owners():
    plan, original = _fixture()
    bound = bind_source_ui_behavior_scope(Router(), plan, package="demo")
    assert len(bound.request_scope[PLAN_KEY]) == 3
    assert len(bound.request_scope["behavior_requirements"]) == 3
    assert planned_ui_events(bound.request_scope) == {}
    rows = bound.request_scope["behavior_requirements"]
    sampled, = [row for row in rows if runtime_occurrence_family(row) == "sampled_world_clock"]
    sampled["event_binding"] = _world_tick()["event_id"]
    bound = finalize_source_ui_behavior_scope(bound, package="demo")
    validate_native_interaction_owners(bound, package="demo")
    assert bind_source_ui_behavior_scope(Router(), bound, package="demo") is bound
    sampled["event_binding"] = "net.fabricmc.fabric.api.event.player.UseBlockCallback#EVENT"
    stale = deepcopy(bound)
    for row in stale.request_scope["behavior_requirements"]:
        if row["behavior_id"] == sampled["behavior_id"]:
            row["event_binding"] = sampled["event_binding"]
    with pytest.raises(ValueError, match="NATIVE_INTERACTION_OWNER_DRIFT"):
        validate_native_interaction_owners(stale, package="demo")


def test_world_clock_filter_uses_exact_event_owner_and_world_abi():
    tick = _world_tick()
    use = {"event_id": "net.fabricmc.fabric.api.event.player.UseBlockCallback#EVENT"}
    wrong = {**tick, "parameters": ["net.minecraft.server.MinecraftServer"]}
    fake = {**tick, "event_id": "uninspected#END_WORLD_TICK"}
    behavior = {"behavior_id": "b", "trigger": "On each in-game day transition"}
    assert _event_candidates_for_occurrence(behavior, [use, wrong, fake, tick]) == [tick]
    assert not runtime_interaction_event_matches(behavior, wrong)
    assert not compatible_runtime_behavior(behavior, "block_use")
    _, original = _fixture()
    assert explicit_compound_trigger(original["trigger"])
    assert _event_candidates_for_occurrence(original, [use, tick]) == []
    assert not compatible_runtime_behavior(original, "block_use")


@pytest.mark.parametrize("intent,inputs", [
    ("Reserve and process material.", []),
    ("Reserve input. On hour transition, advance stored work.", []),
    ("Reserve input. On day transition, advance stored work.", [{"name": "clientId"}]),
])
def test_unproven_effect_or_operand_partition_does_not_invent_an_event(intent, inputs):
    _, original = _fixture()
    row = {**original, "server_action": {"intent": intent, "inputs": inputs}, "client_feedback": "Display output."}
    assert project_runtime_interaction(row) == [row]
    assert _event_candidates_for_occurrence(row, [_world_tick()]) == []


@pytest.mark.parametrize("trigger,family", [
    ("Player right-clicks a placed ProcessingBlockEntity while holding a harvested resource tag", "block_use"),
    ("Player mines a placed OreBlock", "block_break"),
    ("Player confirms a choice in a ProcessingScreen while holding harvested ores", None),
])
def test_class_identifier_segmentation_preserves_primary_activation(trigger, family):
    assert occurrence_family(trigger) == family


def test_saved_sampled_trigger_preserves_approved_activation_not_its_guard():
    from minecraft_mod_ai.construction_planner import author_behavior_requirements

    plan, _ = _fixture()
    record = plan.structured_sections["resources_and_ui"]["specification"]["interactions"][0]
    record["trigger"] = "On each in-game day transition, if the stored button state is active"
    record["server_action"] = {"intent": "Advance stored work.", "inputs": []}
    record["client_feedback"] = "Display remaining work."
    bound = bind_source_ui_behavior_scope(Router(), plan, package="demo")
    sampled, = [row for row in bound.request_scope["behavior_requirements"]
                if runtime_occurrence_family(row) == "sampled_world_clock"]
    restored = author_behavior_requirements(bound.request_scope, None)
    assert next(row.trigger for row in restored if row.behavior_id == sampled["behavior_id"]) == sampled["trigger"]
    # A receipt belonging to a different family cannot authorize that trigger.
    invalid = deepcopy(bound.request_scope)
    receipt = next(row for row in invalid[PLAN_KEY].values() if row["behavior_id"] == sampled["behavior_id"])
    receipt["occurrence"]["family"] = "block_use"
    restored = author_behavior_requirements(invalid, None)
    assert next(row.trigger for row in restored if row.behavior_id == sampled["behavior_id"]) == ""



def _multi_stage_record():
    return {
        "source_requirement_id": "device",
        "trigger": "Player right-clicks an empty docking block while holding a battery; "
                   "player right-clicks a charged delivery block to collect output; "
                   "player opens the Status Manual (craftable item) to view available entries.",
        "server_action": {"intent": "On docking interaction: server validates the battery and "
                                    "places it in the docking block. "
                                    "On delivery interaction: server checks the charged delivery block, "
                                    "transfers output, and clears its slot. "
                                    "On phase-change detection during daily tick: server refreshes availability.",
                          "inputs": []},
        "client_feedback": "Status Manual screen: display current entries."}


def test_labelled_transactions_with_same_native_family_have_distinct_owners():
    row = _multi_stage_record()
    before = deepcopy(row)
    projected = project_runtime_interaction(row)
    assert row == before
    assert len(projected) == 4
    assert [runtime_occurrence_family(item) for item in projected] == [
        "block_use", "block_use", "sampled_world_clock", None]
    assert "battery" in projected[0]["server_action"]["intent"]
    assert "transfers output" not in projected[0]["server_action"]["intent"]
    assert "transfers output" in projected[1]["server_action"]["intent"]
    assert "refreshes availability" in projected[2]["server_action"]["intent"]
    assert " ".join(item["server_action"]["intent"] for item in projected[:3]) == row["server_action"]["intent"]
    assert projected[3]["server_action"]["intent"] == projected[3]["trigger"]
    sections = {"resources_and_ui": {"specification": {"interactions": [row]}}}
    assert native_interactions(sections) == projected[:3]
    assert not compatible_runtime_behavior(row, "block_use")
    assert _event_candidates_for_occurrence(row, [_world_tick()]) == []
    assert _event_candidates_for_occurrence(projected[2], [_world_tick()]) == [_world_tick()]


@pytest.mark.parametrize("change", ["ambiguous", "missing", "mutating_view", "reordered", "client_inputs"])
def test_labelled_stage_projection_refuses_unproven_alignment(change):
    row = _multi_stage_record()
    if change == "ambiguous":
        row["server_action"]["intent"] = "On first interaction: server changes a block. On second interaction: server changes a block."
    elif change == "missing":
        row["server_action"]["intent"] = "On docking interaction: server places the battery in the docking block."
    elif change == "mutating_view":
        row["trigger"] = row["trigger"].replace("to view", "and consumes an item to view")
    elif change == "reordered":
        text = row["server_action"]["intent"]
        boundary = text.index("On delivery")
        end = text.index("On phase-change")
        row["server_action"]["intent"] = text[boundary:end] + text[:boundary] + text[end:]
    else:
        row["server_action"]["inputs"] = [{"name": "clientId"}]
    assert project_runtime_interaction(row) == [row]
    assert _event_candidates_for_occurrence(row, [_world_tick()]) == []


def test_sampled_detection_is_not_a_later_player_operation():
    from minecraft_mod_ai.compound_runtime_interactions import clock_unit
    atomic = "Phase-change event is dispatched during daily phase detection"
    compound = atomic + ", and a subsequent device interaction or choose_entry command selects an entry."
    assert clock_unit(atomic) == "day"
    assert clock_unit(compound) is None
    assert _event_candidates_for_occurrence({"trigger": atomic}, [_world_tick()]) == [_world_tick()]
    assert _event_candidates_for_occurrence({"trigger": compound}, [_world_tick()]) == []


def test_labelled_stage_projection_aligns_readonly_view_heading_and_rejects_mutating_view_heading():
    row = {
        "source_requirement_id": "device",
        "trigger": "Player right-clicks a tilled tile while holding a tagged seed; "
                   "player harvests a mature crop block; "
                   "player opens the Seed Catalog (keybind GUI) to view available entries.",
        "server_action": {
            "intent": (
                "On plant: validate held seed tag, consume one seed, and update tile state. "
                "On harvest: resolve mature crop yield and reset tile state. "
                "On seed catalog open: query registry for matching entries and serialize the list to the client."
            ),
            "inputs": [],
        },
        "client_feedback": "On seed catalog open: render Seed Catalog entries.",
    }
    projected = project_runtime_interaction(row)
    assert len(projected) == 3
    assert [runtime_occurrence_family(item) for item in projected] == ["block_use", "block_break", None]
    assert "On plant:" in projected[0]["server_action"]["intent"]
    assert "On harvest:" in projected[1]["server_action"]["intent"]
    assert "On seed catalog open:" in projected[2]["server_action"]["intent"]
    sections = {"resources_and_ui": {"specification": {"interactions": [row]}}}
    assert native_interactions(sections) == projected[:2]

    mutating = deepcopy(row)
    mutating["server_action"]["intent"] = mutating["server_action"]["intent"].replace(
        "serialize the list to the client.", "consume one item and grant reward."
    )
    assert project_runtime_interaction(mutating) == [mutating]


def test_independent_transactions_keep_their_authored_owner_through_dispatch():
    from minecraft_mod_ai.construction_planner import author_behavior_requirements

    plan, record = _fixture()
    record.update(trigger="Player right-clicks a terminal block with a crystal, or right-clicks a relay block.",
                  server_action={"intent": "Consume a crystal at the terminal; grant the relay output.",
                                 "inputs": []}, client_feedback="")
    plan = bind_worksheet_occurrence_contracts(plan)

    class Planner:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            if data_name == "worksheet_action_access":
                return {"state_reads": [], "state_writes": []}
            assert data_name == "construction_behavior_next"
            return {"status": "complete"}

    behaviors = author_behavior_requirements(plan.request_scope, Planner())
    assert [b.effects for b in behaviors] == ["Consume a crystal at the terminal", "grant the relay output."]
    scope = plan.request_scope
    scope["behavior_requirements"] = [b.to_dict() for b in behaviors]
    bound = bind_source_ui_behavior_scope(None, plan, package="demo")
    assert bound.request_scope["behavior_requirements"] == scope["behavior_requirements"]
    result = finalize_source_ui_behavior_scope(bound, package="demo")
    validate_native_interaction_owners(result, package="demo")
    assert [r["behavior_id"] for r in result.request_scope[PLAN_KEY].values()] == [
        b.behavior_id for b in behaviors]
    assert bind_source_ui_behavior_scope(None, result, package="demo") == result

    record["server_action"]["intent"] = "Check the balance; grant the result."
    assert project_runtime_interaction(record) == [record]


def test_transaction_slices_preserve_multistep_work_and_internal_conditionals():
    _, row = _fixture()
    row.update(trigger="Player interacts with a charging block with a battery; player interacts with a relay block to discharge",
               client_feedback="")
    first = "Check battery charge. If unavailable, stop. Remove the battery and update the indicator."
    second = "Relay.discharge() checks stored energy; on success, transfer the output. Reset the indicator."
    row["server_action"]["intent"] = first + " " + second
    parts = project_runtime_interaction(row)
    assert [part["server_action"]["intent"] for part in parts] == [first, second]
    assert [occurrence_family(part) for part in parts] == ["block_use", "block_use"]
