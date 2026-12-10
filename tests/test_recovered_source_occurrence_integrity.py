"""Offline recovery regressions for source occurrence ownership.

These tests require no Java parser or model and do not claim an actual game
playtest. Their purpose is preventing an unrelated UI event from being used
as proof of a physical Minecraft occurrence.
"""
from __future__ import annotations

from collections import deque

import pytest

from minecraft_mod_ai.feature_source_work_graph import (
    bind_selected_hooks, build_source_work_graph,
)
from minecraft_mod_ai.host_action_occurrence import select_original_player_action
from minecraft_mod_ai.host_fabric_callback_abi import callback_interfaces
from minecraft_mod_ai.host_native_occurrence_predicate import exact_native_occurrence_predicate
from minecraft_mod_ai.source_occurrence_integrity import (
    compatible_inspected_events, inspected_event_matches_original,
    occurrence_family, reject_ui_occurrence_substitution, ui_record_is_distinct,
)
from minecraft_mod_ai.source_ui_actions import source_ui_callback
from minecraft_mod_ai.source_ui_callback_authoring import (
    _seed_callback, _select_source_ui_parent,
)

AFTER = {"event_id":
         "net.fabricmc.fabric.api.event.player.PlayerBlockBreakEvents#AFTER",
         "event_owner": "net.fabricmc.fabric.api.event.player.PlayerBlockBreakEvents",
         "event_field": "AFTER", "parameters": ["net.minecraft.server.level.ServerPlayer"]}
UI = {"event_id": "demo.AuthoredSourceActions#EVENT_123",
      "event_field": "EVENT_123", "provenance": "host_typed_ui_action"}


@pytest.mark.parametrize("trigger,family", [
    ("When a player mines an ore block", "block_break"),
    ("Player breaks a block", "block_break"),
    ("플레이어가 광석을 채굴하면", "block_break"),
    ("Player enters a dimension", "dimension_change"),
    ("Player dies", "entity_death"),
    ("Player confirms a purchase", None),
    ("User selects a GUI menu option", None),
])
def test_original_trigger_has_independent_world_event_identity(trigger, family):
    assert occurrence_family({"trigger": trigger}) == family


def test_native_mining_is_not_rewritten_as_player_ui_action():
    physical = {"behavior_id": "mine", "trigger": "Player breaks a block",
                "effects": "Player receives a reward"}
    assert select_original_player_action(physical) is None
    assert inspected_event_matches_original(physical, AFTER)
    assert compatible_inspected_events(physical, [UI, AFTER]) == [AFTER]
    with pytest.raises(ValueError, match="UI_SUBSTITUTION"):
        reject_ui_occurrence_substitution(physical, UI)


def test_distinct_ui_subtask_can_coexist_with_physical_occurrence():
    mined = {"trigger": "Player breaks a block"}
    assert ui_record_is_distinct(mined, {"trigger": "Player confirms upgrade purchase"})
    assert not ui_record_is_distinct(mined, {"trigger": "Player mines an ore block"})
    assert not ui_record_is_distinct(mined, {"trigger": "Get a reward"})


def test_work_graph_rejects_ui_event_as_source_of_mining():
    graph = build_source_work_graph(
        [{"behavior_id": "mine", "trigger": "Player breaks a block"}],
        producer_obligations=[], inspected_hooks=[AFTER, UI])
    with pytest.raises(ValueError, match="UI_SUBSTITUTION"):
        bind_selected_hooks(graph, {"mine": UI})
    matched = bind_selected_hooks(graph, {"mine": AFTER})
    assert matched["tasks"][0]["evidence"]["event_binding"] == AFTER["event_id"]
    assert matched["completion_verified"] is False


def test_native_generic_predicate_uses_event_but_not_unverified_observers():
    assert exact_native_occurrence_predicate(
        {"trigger": "Player breaks a block"}, AFTER) == "true"
    assert exact_native_occurrence_predicate(
        {"trigger": "Player breaks a block", "runtime_state_reads": ["player.inventory"]},
        AFTER) is None
    assert exact_native_occurrence_predicate(
        {"trigger": "Player mines rare diamond ore"}, AFTER) is None
    assert exact_native_occurrence_predicate(
        {"trigger": "Player breaks a block"}, UI) is None


def test_fabric_nested_after_sam_owner_keeps_binary_index_and_source_abi():
    base = "net.fabricmc.fabric.api.event.player.PlayerBlockBreakEvents"
    event = "net.fabricmc.fabric.api.event.Event"
    after = base + "$After"
    index = {
        "register": {"kind": "METHOD", "owner": event, "name": "register",
                     "access": 1, "parameters": [after], "return_type": "void"},
        "owner": {"kind": "CLASS", "owner": base, "access": 1},
        "field": {"kind": "FIELD", "owner": base, "name": "AFTER",
                  "access": 25, "return_type": event,
                  "generic_return_type": event + "<" + after + ">"},
        "inner": {"kind": "CLASS", "owner": after, "access": 1537},
        "sam": {"kind": "METHOD", "owner": after, "name": "afterBlockBreak",
                "access": 1025, "parameters": [], "return_type": "void"},
    }
    rows = callback_interfaces(index)
    assert len(rows) == 1
    assert rows[0]["event_interface"] == base + ".After"
    assert rows[0]["event_id"] == base + "#AFTER"


class _DummyBuilder:
    def __init__(self, registrars):
        self.program = {"members": list(registrars)}
        self.pending = deque(registrars)
        self.history = {}
        self.serial = 0
        self.last_declaration = None

    def allocate(self, prefix):
        self.serial += 1
        return prefix + str(self.serial)

    def new_method(self, *, owner, metadata, purpose, behavior, reuse=False, name=None):
        member = {"id": self.allocate("m"), "owner": owner, "metadata": metadata,
                  "purpose": purpose, "behavior": behavior,
                  "name": name or "support" + str(self.serial), "body": []}
        self.program["members"].append(member)
        self.pending.append(member)
        return member


def _record():
    return {"source_requirement_id": "r", "trigger": "Player confirms upgrade purchase",
            "server_action": {"intent": "Upgrade equipment", "inputs": []}}


def test_physical_registrar_survives_unrelated_ui_listener_registration():
    physical = {"id": "m0", "owner": "Game", "name": "registerMining",
                "behavior": {"behavior_id": "mine", "requirement_id": "r",
                             "trigger": "Player breaks a block"},
                "registrar": True, "body": []}
    builder = _DummyBuilder([physical])
    record = _record()
    callback = {**source_ui_callback(record, package="demo"), "source_ui_record": record}
    listener = _seed_callback(builder, physical, callback)
    assert physical["body"] == []
    assert listener["behavior"]["trigger"] == record["trigger"]
    reg = next(row for row in builder.program["members"] if row.get("registrar") and row is not physical)
    assert reg["body"][0]["event_field"] == callback["event_field"]
    assert reg["behavior"]["behavior_id"] != physical["behavior"]["behavior_id"]


def test_ui_parent_resolves_original_requirement_not_arbitrary_first_registrar():
    def reg(i, rid):
        return {"behavior": {"behavior_id": i, "requirement_id": rid,
                             "trigger": "Player confirms upgrade purchase"}}
    left, right = reg("a", "wrong"), reg("b", "r")
    assert _select_source_ui_parent([left, right],
        {"source_requirement_id": "r", "trigger": "Player confirms upgrade purchase"}) is right
    with pytest.raises(ValueError, match="PARENT_UNBOUND"):
        _select_source_ui_parent([left, right],
            {"source_requirement_id": "unknown", "trigger": "Player confirms purchase"})


@pytest.mark.parametrize("trigger", [
    "Player confirms a selected recipe in the SeasonalCookingScreen at the targeted cooking station block while at least two harvested crops registered to current_season remain in their inventory.",
    "Player selects an upgrade in the UpgradeScreen at a station block while harvested ores remain in inventory.",
    "Player confirms a trade in the market screen while a player dies nearby",
])
def test_ui_activation_is_not_a_native_event_in_its_guard(trigger):
    behavior = {"behavior_id": "action", "trigger": trigger, "effects": "Apply the confirmed selection"}
    assert occurrence_family(behavior) is None
    assert select_original_player_action(behavior) is not None
    assert not inspected_event_matches_original(behavior, AFTER)


@pytest.mark.parametrize("trigger,family", [
    ("Player right-clicks a station block to open the UpgradeScreen", "block_use"),
    ("Player mines an ore block while the trade screen is open", "block_break"),
    ("Player enters a dimension after closing the TradeScreen", "dimension_change"),
])
def test_named_ui_surface_does_not_own_a_native_activation(trigger, family):
    assert occurrence_family(trigger) == family
