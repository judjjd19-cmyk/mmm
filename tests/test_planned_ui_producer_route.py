from minecraft_mod_ai.feature_execution_route import select_feature_execution_route
from minecraft_mod_ai.incremental_java_work_order import (
    host_member_route_for_missing_producers, build_host_member_source_graph,
)


def test_ui_route_cannot_be_replaced_by_native_tick():
    behavior = {"behavior_id": "ui", "requirement_id": "feature", "trigger": "Player confirms",
                "runtime_state_writes": ["world effect"], "runtime_state_reads": []}
    event = {"event_id": "example.AuthoredSourceActions#EVENT_a", "event_owner": "example.AuthoredSourceActions",
             "event_field": "EVENT_a", "event_interface": "example.Listener", "method": "onAction",
             "parameters": ["net.minecraft.commands.CommandSourceStack"], "return_type": "int",
             "source_requirement_id": "feature", "provenance": "host_source_ui_action"}
    events = {"ui": event}
    route = select_feature_execution_route([behavior], {}, {}, [], source_ui_events=events)
    assert route["route"] == "source_owned_java"
    assert route["verified_behavior_ids"] == []
    assert [o["reason"] for o in route["producer_obligations"]] == ["runtime_mutation_requires_verified_effect"]
    graph = host_member_route_for_missing_producers([behavior], {}, {}, [], source_ui_events=events)
    assert graph == build_host_member_source_graph([behavior], {}, {}, [], source_ui_events=events)
    assert any(task["kind"] == "runtime_mutation" for task in graph["tasks"])
