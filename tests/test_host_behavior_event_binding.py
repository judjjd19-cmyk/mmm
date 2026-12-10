"""A failed event-owner group must not erase a valid inspected hook."""

import json

import pytest

from minecraft_mod_ai.host_behavior_event_binding import (
    HostEventBindingError, select_behavior_callback,
)


class EventSelector:
    def __init__(self):
        self.calls = []

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        task = json.loads(messages[-1]["content"])
        self.calls.append((data_name, task, parameters))
        assert data_name == "select_verified_fabric_event_index"
        offered = parameters["properties"]["event_binding"]["enum"]
        assert set(offered) == {
            "UNBOUND", "test.LifecycleEvents#AFTER_SAVE", "test.TickEvents#END_LEVEL_TICK",
            "test.ItemEvents#USE",
        }
        assert task["trigger"] == "A repeating world-time condition"
        assert all(row["inputs"] and row["result"] == "void" for row in task["verified_hook_index"])
        return {"event_binding": "test.TickEvents#END_LEVEL_TICK"}


def _event(owner, name):
    return {"event_id": owner + "#" + name, "event_owner": owner,
            "event_field": name, "event_interface": owner + ".Listener",
            "parameters": ["net.minecraft.server.MinecraftServer"],
            "return_type": "void"}


def test_complete_hook_index_can_select_tick_after_unrelated_owner():
    router = EventSelector()
    behavior = {"behavior_id": "season-calendar", "trigger": "A repeating world-time condition",
                "intent": "Check a periodic world-state transition"}
    candidate = _event("test.TickEvents", "END_LEVEL_TICK")
    result = select_behavior_callback(router, behavior, [
        _event("test.LifecycleEvents", "AFTER_SAVE"), candidate,
        _event("test.ItemEvents", "USE"),
    ])
    assert result is candidate
    assert [name for name, _, _ in router.calls] == [
        "select_verified_fabric_event_index",
    ]


def test_event_binding_refuses_to_invent_any_hook_after_exhaustion():
    class NoVerifiedHook:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            options = parameters["properties"]
            key = next(iter(options))
            if key == "event_binding":
                return {"event_binding": "UNBOUND"}
            return {"event_owner": "test.LifecycleEvents"}

    with pytest.raises(HostEventBindingError, match="UNBOUND"):
        select_behavior_callback(NoVerifiedHook(),
            {"behavior_id": "unresolvable", "trigger": "No observable callback"},
            [_event("test.LifecycleEvents", "AFTER_SAVE")])



def test_global_index_recovers_time_tick_without_wrong_owner_selection():
    class GlobalSelector:
        def __init__(self):
            self.calls = []

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            assert data_name == "select_verified_fabric_event_index"
            payload = json.loads(messages[-1]["content"])
            self.calls.append(payload)
            offered = {row["event_id"] for row in payload["verified_hook_index"]}
            assert "test.TickEvents#END_LEVEL_TICK" in offered
            assert "test.LifecycleEvents#AFTER_SAVE" in offered
            return {"event_binding": "test.TickEvents#END_LEVEL_TICK"}

    router = GlobalSelector()
    tick = _event("test.TickEvents", "END_LEVEL_TICK")
    result = select_behavior_callback(router, {
        "behavior_id": "world-period", "trigger": "Game time reaches an interval boundary",
    }, [_event("test.LifecycleEvents", "AFTER_SAVE"), tick])
    assert result is tick
    assert len(router.calls) == 1


@pytest.mark.parametrize("decision", ["UNBOUND", "Invented#NOT_INSPECTED"])
def test_global_index_failure_does_not_invent_or_fall_back_to_an_arbitrary_hook(decision):
    class DecliningIndex:
        def __init__(self):
            self.calls = []

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.calls.append(data_name)
            assert data_name == "select_verified_fabric_event_index"
            assert "test.TickEvents#END_LEVEL_TICK" in parameters["properties"]["event_binding"]["enum"]
            return {"event_binding": decision}

    router = DecliningIndex()
    with pytest.raises(HostEventBindingError, match="World condition reaches threshold") as failed:
        select_behavior_callback(
            router, {"behavior_id": "arbitrary-world-trigger", "trigger": "World condition reaches threshold"},
            [_event("test.LifecycleEvents", "AFTER_SAVE"), _event("test.TickEvents", "END_LEVEL_TICK")],
        )
    report = json.loads(failed.value.failed_response)
    assert report["event_binding"] == decision
    if decision == "UNBOUND":
        assert report["inspected_callback_count"] == 2
        assert report["source_occurrence_required"] is True
    assert router.calls == ["select_verified_fabric_event_index"]
