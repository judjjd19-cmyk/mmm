"""Host-owned event and dependency routing: model never guesses a known ABI."""
from __future__ import annotations

from types import SimpleNamespace

from minecraft_mod_ai.incremental_java_model import method_metadata, initial_program
from minecraft_mod_ai.incremental_java_work_order import (
    _unique_grounded_native_event, member_work_summary,
    seed_unambiguous_native_registrations,
)


def _event(event_id):
    owner, name = event_id.split("#")
    return {
        "event_id": event_id,
        "event_owner": owner,
        "event_field": name,
        "parameters": ["java.lang.String"],
        "return_type": "void",
        "throws": [],
        "type_parameters": [],
    }


def _behavior(trigger="Player breaks a block"):
    return {
        "behavior_id": "b1",
        "intent": "Record the physical break event",
        "trigger": trigger,
        "source_quote": trigger,
        "effects": "Update the block-break record",
    }


def test_only_real_unambiguous_event_can_be_automatically_registered():
    after = _event("net.fabricmc.fabric.api.event.player.PlayerBlockBreakEvents#AFTER")
    damage = _event("net.fabricmc.fabric.api.entity.event.v1.ServerLivingEntityEvents#AFTER_DAMAGE")
    selected = _unique_grounded_native_event(_behavior(), [damage, after])
    assert selected == after
    assert _unique_grounded_native_event(_behavior("Perform a custom command"), [after]) is None


def test_two_compatible_hooks_are_not_guessed_by_host():
    first = _event("net.fabricmc.fabric.api.event.player.PlayerBlockBreakEvents#BEFORE")
    second = _event("net.fabricmc.fabric.api.event.player.PlayerBlockBreakEvents#AFTER")
    assert _unique_grounded_native_event(_behavior(), [first, second]) is None


def test_auto_registered_listener_still_requires_real_implementation():
    callback = _event("net.fabricmc.fabric.api.event.player.PlayerBlockBreakEvents#AFTER")
    program = initial_program(
        {"target_path": "src/main/java/demo/Feature.java",
         "side": "COMMON",
         "bindings": {"class_name": "Feature", "package_name": "demo"}},
        [_behavior()],
    )
    registrar = program["members"][0]
    from collections import deque
    next_index = 1

    def allocate(prefix):
        nonlocal next_index
        next_index += 1
        return prefix + str(next_index)

    def new_method(**kwargs):
        member = {
            "id": allocate("m"), "kind": "method", "name": "listener",
            "owner": kwargs["owner"], "metadata": kwargs["metadata"],
            "behavior": kwargs["behavior"], "body": [],
            "implementation_status": "pending",
        }
        program["members"].append(member)
        pending.append(member)
        return member

    pending = deque([registrar])
    builder = SimpleNamespace(
        program=program, pending=pending, history={},
        allocate=allocate, new_method=new_method,
        api=SimpleNamespace(source_platform_records=[], callbacks=lambda: [callback]),
    )
    assert seed_unambiguous_native_registrations(builder)
    assert registrar["implementation_status"] == "complete"
    assert [node["op"] for node in registrar["body"]] == ["register"]
    assert len(pending) == 1
    assert pending[0]["event"] == callback
    assert pending[0]["implementation_status"] == "pending"


def test_source_work_summary_keeps_runtime_producer_before_effect():
    from minecraft_mod_ai.feature_source_work_graph import build_source_work_graph

    graph = build_source_work_graph(
        [_behavior()],
        producer_obligations=[
            {"behavior_id": "b1", "name": "world_time",
             "reason": "planning_only_world_state",
             "required_action": "Read the actual server game time"},
        ],
        inspected_hooks=[],
    )
    member = {"registrar": False, "behavior": _behavior()}
    tasks = member_work_summary(graph, member)
    kinds = [task["kind"] for task in tasks]
    assert kinds.index("runtime_producer") < kinds.index("gameplay_effect")
    assert "Read the actual server game time" in [
        task["required_action"] for task in tasks]
