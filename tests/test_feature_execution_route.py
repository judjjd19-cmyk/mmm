"""Capability routing must never confuse planned state names with live producers."""
from __future__ import annotations

import pytest

from minecraft_mod_ai.feature_execution_route import select_feature_execution_route


def _callbacks():
    return [{"event_id": "test:event", "parameters": ["example.World"],
             "event_owner": "example.Events", "event_field": "ON_TICK",
             "return_type": "void"}]


def test_missing_live_producer_is_source_implementation_obligation():
    result = select_feature_execution_route(
        [{"behavior_id": "feature-a", "runtime_state_reads": ["custom_selection"]}],
        {"custom_selection": {"binding": "world_state",
                              "semantic_status": "host_classified_unbound_read"}},
        {"example.World": {"kind": "CLASS", "owner": "example.World", "access": 1}},
        _callbacks(),
    )
    assert result["route"] == "source_owned_java"
    assert result["producer_obligations"][0]["name"] == "custom_selection"
    assert result["verified_behavior_ids"] == []


def test_proven_getter_with_explicit_real_hook_retains_typed_rule():
    symbols = {
        "example.World": {"kind": "CLASS", "owner": "example.World", "access": 1},
        "readyGetter": {
            "kind": "METHOD", "owner": "example.World", "access": 1,
            "name": "isReady", "parameters": [], "return_type": "boolean",
        },
    }
    result = select_feature_execution_route(
        [{"behavior_id": "feature-b", "event_binding": "test:event",
          "runtime_state_reads": ["ready"]}],
        {"ready": {"binding": "world_state", "verified_symbol_ref": "readyGetter"}},
        symbols, _callbacks(),
    )
    assert result["route"] == "typed_rule"
    assert result["producer_obligations"] == []
    assert result["verified_behavior_ids"] == ["feature-b"]


def test_unknown_explicit_hook_not_rewritten_as_tick():
    with pytest.raises(ValueError, match="FEATURE_EXECUTION_EXPLICIT_HOOK_NOT_INSPECTED"):
        select_feature_execution_route(
            [{"behavior_id": "feature-c", "event_binding": "missing:event"}],
            {}, {}, _callbacks(),
        )


def test_unnamed_occurrence_requires_source_ownership():
    result = select_feature_execution_route(
        [{"behavior_id": "feature-d"}], {},
        {"example.World": {"kind": "CLASS", "owner": "example.World", "access": 1}},
        _callbacks(),
    )
    assert result["route"] == "source_owned_java"
    assert result["producer_obligations"][0]["reason"] == "occurrence_hook_not_owned"



def test_native_observable_trigger_uses_checked_rule_authoring_not_unbounded_java():
    symbols = {"example.World": {"kind": "CLASS", "owner": "example.World",
                                  "access": 1}}
    result = select_feature_execution_route(
        [{"behavior_id": "time-threshold", "trigger": "World time reaches boundary",
          "intent": "Run a time-bound effect", "effects": "Update world state",
          "runtime_state_reads": []}],
        {}, symbols, _callbacks())
    assert result["route"] == "typed_rule"
    assert result["producer_obligations"] == []
    # The real rule author must still prove occurrence and effects.
    assert result["verified_behavior_ids"] == ["time-threshold"]


def test_unknown_runtime_source_cannot_use_rule_even_if_trigger_is_present():
    symbols = {"example.World": {"kind": "CLASS", "owner": "example.World",
                                  "access": 1}}
    result = select_feature_execution_route(
        [{"behavior_id": "missing-observer", "trigger": "When user selects a section",
          "runtime_state_reads": ["selected_section"]}],
        {"selected_section": {"binding": "world_state",
                               "semantic_status": "host_classified_unbound_read"}},
        symbols, _callbacks())
    assert result["route"] == "source_owned_java"
    assert any(row.get("name") == "selected_section"
               for row in result["producer_obligations"])


def test_planet_colonization_not_routed_through_damage_event_even_with_world_data():
    """The source itself must produce the occurrence, not merely a world handle."""
    from minecraft_mod_ai.feature_execution_route import select_feature_execution_route
    player = "net.minecraft.server.level.ServerPlayer"
    world = "net.minecraft.server.level.ServerLevel"
    damage = {
        "event_id": "net.fabricmc.fabric.api.entity.event.v1.ServerLivingEntityEvents#AFTER_DAMAGE",
        "parameters": [player, world],
    }
    symbols = {
        player: {"kind": "CLASS", "owner": player, "access": 1},
        world: {"kind": "CLASS", "owner": world, "access": 1},
        "read": {"kind": "METHOD", "owner": world, "name": "getAvailablePlanets",
                 "access": 1, "parameters": [], "return_type": "int"},
    }
    behavior = {
        "behavior_id": "colonization",
        "trigger": "Player reaches a planet and initiates colonization",
        "runtime_state_reads": ["available_planets"],
    }
    choice = select_feature_execution_route(
        [behavior], {}, symbols, [damage])
    assert choice["route"] == "source_owned_java"
    assert any(row["reason"] == "occurrence_hook_not_owned"
               for row in choice["producer_obligations"])
    assert not choice["verified_behavior_ids"]


def test_no_callback_keeps_all_runtime_read_producer_dependencies():
    result = select_feature_execution_route(
        [{"behavior_id": "calendar", "trigger": "Custom calendar advances",
          "runtime_state_reads": ["game_time", "crop_registry"],
          "effects": "Update the available crops"}],
        {
            "game_time": {"binding": "world_state",
                          "semantic_status": "host_classified_unbound_read"},
            "crop_registry": {"binding": "world_state",
                              "semantic_status": "host_classified_unbound_read"},
        },
        {"net.minecraft.server.MinecraftServer": {
            "kind": "CLASS", "owner": "net.minecraft.server.MinecraftServer", "access": 1}},
        [],
    )
    assert result["route"] == "source_owned_java"
    assert {row.get("name") for row in result["producer_obligations"]} >= {
        "game_time", "crop_registry",
    }
    from minecraft_mod_ai.feature_source_work_graph import build_source_work_graph
    graph = build_source_work_graph(
        [{"behavior_id": "calendar",
          "runtime_state_reads": ["game_time", "crop_registry"]}],
        producer_obligations=result["producer_obligations"],
        inspected_hooks=[],
    )
    assert {row["name"] for row in graph["tasks"]
            if row["kind"] == "runtime_producer"} == {
        "game_time", "crop_registry",
    }


def test_mixed_inspected_runtime_and_authored_table_keep_real_tick_callback():
    from minecraft_mod_ai.feature_source_work_graph import build_source_work_graph

    level = "example.World"
    symbols = {
        level: {"kind": "CLASS", "owner": level, "access": 1},
        "worldGameTimeGetter": {
            "kind": "METHOD", "owner": level, "name": "getGameTime",
            "access": 1, "parameters": [], "return_type": "long",
        },
    }
    behavior = {
        "behavior_id": "mixed-data", "trigger": "On a real recurring world event",
        "runtime_state_reads": ["world_game_time", "authored_table"],
    }
    bindings = {
        "authored_table": {
            "binding": "world_state", "original_name": "authored_table",
            "semantic_status": "host_classified_unbound_read",
        },
        "world_game_time": {
            "binding": "world_state", "original_name": "world_game_time",
            "semantic_status": "host_classified_unbound_read",
        },
    }
    routed = select_feature_execution_route(
        [behavior], bindings, symbols, _callbacks())
    assert routed["route"] == "source_owned_java"
    assert routed["verified_behavior_ids"] == []
    assert [row["name"] for row in routed["producer_obligations"]] == [
        "authored_table"]
    graph = build_source_work_graph(
        [behavior], producer_obligations=routed["producer_obligations"],
        inspected_hooks=_callbacks())
    assert [row["name"] for row in graph["tasks"]
            if row["kind"] == "runtime_producer"] == ["authored_table"]


def test_runtime_read_that_is_also_mutated_cannot_become_immutable_authored_data():
    behavior = {
        "behavior_id": "writable-data",
        "trigger": "Original observable action",
        "runtime_state_reads": ["modifiable_resource"],
        "runtime_state_writes": ["modifiable_resource"],
    }
    result = select_feature_execution_route([behavior], {}, {
        "example.World": {"kind": "CLASS", "owner": "example.World", "access": 1},
    }, _callbacks())
    assert result["route"] == "source_owned_java"
    names = {row["name"] for row in result["producer_obligations"]}
    assert names == {"modifiable_resource"}
    assert all("read-only configuration" not in str(row.get("required_action"))
               for row in result["producer_obligations"])


@pytest.mark.parametrize(("field", "invalid"), [
    ("runtime_state_reads", "a-string-is-not-a-list"),
    ("runtime_state_reads", [["nested-unhashable"]]),
    ("runtime_state_reads", {"wrong": "mapping"}),
    ("runtime_state_writes", "a-string-is-not-a-list"),
    ("runtime_state_writes", [{"wrong": "mapping"}]),
])
def test_malformed_small_model_runtime_ref_lists_fail_before_source_planning(field, invalid):
    behavior = {"behavior_id": "untrusted-input", "trigger": "Observed event",
                field: invalid}
    with pytest.raises(ValueError, match="FEATURE_EXECUTION_RUNTIME_"):
        select_feature_execution_route(
            [behavior], {}, {"example.World": {
                "kind": "CLASS", "owner": "example.World", "access": 1,
            }}, _callbacks())


def test_repeated_runtime_reads_and_writes_create_single_owned_source_task():
    from minecraft_mod_ai.feature_source_work_graph import build_source_work_graph

    behavior = {
        "behavior_id": "b1", "trigger": "Original observable action",
        "runtime_state_reads": ["mod_table", "mod_table"],
        "runtime_state_writes": ["changed_resource", "changed_resource"],
    }
    result = select_feature_execution_route(
        [behavior], {}, {"example.World": {
            "kind": "CLASS", "owner": "example.World", "access": 1,
        }}, _callbacks())
    assert sorted(row["name"] for row in result["producer_obligations"]) == [
        "changed_resource", "mod_table",
    ]
    graph = build_source_work_graph(
        [behavior], producer_obligations=result["producer_obligations"],
        inspected_hooks=_callbacks(),
    )
    assert len([row for row in graph["tasks"]
                if row["kind"] == "runtime_producer" and row["name"] == "mod_table"]) == 1
    assert len([row for row in graph["tasks"]
                if row["kind"] == "runtime_mutation" and row["name"] == "changed_resource"]) == 1


def test_provisional_read_with_real_getter_does_not_create_false_source_task():
    """A producer already on the inspected ABI must never remain pending."""
    symbols = {
        "example.World": {
            "kind": "CLASS", "owner": "example.World", "access": 1,
        },
        "worldReadyGetter": {
            "kind": "METHOD", "owner": "example.World", "name": "isReady",
            "access": 1, "parameters": [], "return_type": "boolean",
        },
    }
    result = select_feature_execution_route(
        [{
            "behavior_id": "real-getter", "trigger": "When a verified event fires",
            "runtime_state_reads": ["ready"],
        }],
        {"ready": {
            "binding": "world_state", "original_name": "ready",
            "semantic_status": "host_classified_unbound_read",
        }},
        symbols, _callbacks(),
    )
    assert result["route"] == "typed_rule"
    assert result["verified_behavior_ids"] == ["real-getter"]
    assert result["producer_obligations"] == []


def test_different_callback_receivers_do_not_create_speculative_producer_tasks():
    """The selected ABI, not another candidate's getter, owns missing work."""
    from minecraft_mod_ai.incremental_java_work_order import (
        host_member_route_for_missing_producers,
    )
    from minecraft_mod_ai.feature_source_work_graph import (
        require_selected_callback_runtime_producers,
    )

    level = "net.minecraft.server.level.ServerLevel"
    player = "net.minecraft.server.level.ServerPlayer"
    first = {"event_id": "fixture#LEVEL", "parameters": [level]}
    second = {"event_id": "fixture#PLAYER", "parameters": [player]}
    symbols = {
        level: {"kind": "CLASS", "owner": level, "access": 1},
        player: {"kind": "CLASS", "owner": player, "access": 1},
        "time": {"kind": "METHOD", "owner": level, "name": "getGameTime",
                 "access": 1, "parameters": [], "return_type": "long"},
        "health": {"kind": "METHOD", "owner": player, "name": "getHealth",
                   "access": 1, "parameters": [], "return_type": "float"},
    }
    behavior = {
        "behavior_id": "receiver-join", "trigger": "An original observable condition",
        "runtime_state_reads": ["game_time", "health"],
    }
    routed = select_feature_execution_route(
        [behavior], {}, symbols, [first, second])
    assert routed["route"] == "source_owned_java"
    assert routed["producer_obligations"] == []
    assert routed["verified_behavior_ids"] == []

    graph = host_member_route_for_missing_producers(
        [behavior], {}, symbols, [first, second])
    assert graph is not None
    assert not [r for r in graph["tasks"] if r["kind"] == "runtime_producer"]

    selected = require_selected_callback_runtime_producers(
        graph, "receiver-join", ["health"])
    producers = [r for r in selected["tasks"] if r["kind"] == "runtime_producer"]
    assert [r["name"] for r in producers] == ["health"]
    effect = next(r for r in selected["tasks"] if r["kind"] == "gameplay_effect")
    assert producers[0]["task_id"] in effect["depends_on"]


def test_explicit_event_kept_when_only_another_event_covers_all_reads():
    level = "net.minecraft.server.level.ServerLevel"
    player = "net.minecraft.server.level.ServerPlayer"
    symbols = {
        level: {"kind": "CLASS", "owner": level, "access": 1},
        player: {"kind": "CLASS", "owner": player, "access": 1},
        "levelTime": {"kind": "METHOD", "owner": level, "name": "getGameTime",
                      "access": 1, "parameters": [], "return_type": "long"},
        "playerTime": {"kind": "METHOD", "owner": player, "name": "getGameTime",
                       "access": 1, "parameters": [], "return_type": "long"},
        "playerHealth": {"kind": "METHOD", "owner": player, "name": "getHealth",
                         "access": 1, "parameters": [], "return_type": "float"},
    }
    result = select_feature_execution_route(
        [{
            "behavior_id": "pinned", "event_binding": "fixture#LEVEL",
            "trigger": "An original event",
            "runtime_state_reads": ["game_time", "health"],
        }], {}, symbols, [
            {"event_id": "fixture#LEVEL", "parameters": [level]},
            {"event_id": "fixture#PLAYER", "parameters": [player]},
        ])
    assert result["route"] == "source_owned_java"
    assert [(row["behavior_id"], row["name"], row["reason"])
            for row in result["producer_obligations"]] == [
        ("pinned", "health", "no_inspected_semantic_source"),
    ]
    assert result["verified_behavior_ids"] == []


def test_namespace_conflict_does_not_create_another_runtime_producer():
    from minecraft_mod_ai.host_rule_provenance import RuleMissingRuntimeProducer
    with pytest.raises(RuleMissingRuntimeProducer, match="runtime_binding_namespace_conflict"):
        select_feature_execution_route(
            [{"behavior_id": "b", "event_binding": "test:event",
              "runtime_state_reads": ["value"]}],
            {"value": {"binding": "canonical_state", "state_name": "value"}},
            {"example.World": {"kind": "CLASS", "owner": "example.World", "access": 1}},
            _callbacks())


def test_callback_selection_diagnostic_never_becomes_a_data_producer():
    from minecraft_mod_ai.feature_source_work_graph import build_source_work_graph
    with pytest.raises(ValueError, match="FEATURE_WORK_PRODUCER_OBLIGATION_UNNAMED"):
        build_source_work_graph([{"behavior_id": "b"}], inspected_hooks=_callbacks(),
                                producer_obligations=[{"behavior_id": "b",
                                    "reason": "no_compatible_runtime_occurrence"}])
