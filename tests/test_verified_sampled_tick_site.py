"""Inspected native timing is a source option, not a fabricated event."""
import json

import pytest

from minecraft_mod_ai.source_owned_site_choice import choose_verified_sampled_tick_site


LEVEL = "net.minecraft.server.level.ServerLevel"
SERVER = "net.minecraft.server.MinecraftServer"


def inspected_symbols():
    return {
        LEVEL: {"kind": "CLASS", "owner": LEVEL, "access": 1,
                "source_path": "/libraries/minecraft-server.jar"},
        SERVER: {"kind": "CLASS", "owner": SERVER, "access": 1,
                 "source_path": "/libraries/minecraft-server.jar"},
        "level.tick": {"kind": "METHOD", "owner": LEVEL, "name": "tick",
                       "parameters": ["java.util.function.BooleanSupplier"],
                       "return_type": "void", "access": 1,
                       "source_path": "/libraries/minecraft-server.jar"},
        "server.tick": {"kind": "METHOD", "owner": SERVER, "name": "tickServer",
                        "parameters": ["java.util.function.BooleanSupplier"],
                        "return_type": "void", "access": 4,
                        "source_path": "/libraries/minecraft-server.jar"},
    }


class Router:
    def __init__(self, mode):
        self.mode = mode
        self.calls = []

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        self.calls.append((role, data_name, json.loads(messages[-1]["content"]), parameters))
        return {"observation": self.mode}


def test_season_state_can_select_real_per_world_tick_when_fabric_tick_is_absent():
    behavior = {"behavior_id": "season", "trigger": "Game time reaches the start of a season",
                "effects": "Season changes", "runtime_state_reads": ["game_time"]}
    router = Router("world_state")
    assert choose_verified_sampled_tick_site(router, behavior, inspected_symbols()) == "level.tick"
    role, name, request, schema = router.calls[0]
    assert (role, name) == ("planner", "select_inspected_sampled_tick_producer")
    assert schema["properties"]["observation"]["enum"] == [
        "world_state", "server_state", "SOURCE_REQUIRED"]
    assert request["inspected_tick_source_sites"]["world_state"]["ref"] == "level.tick"


def test_server_observation_and_explicit_refusal():
    behavior = {"behavior_id": "clock", "trigger": "Configured world state changes"}
    assert choose_verified_sampled_tick_site(
        Router("server_state"), behavior, inspected_symbols()) == "server.tick"
    assert choose_verified_sampled_tick_site(
        Router("SOURCE_REQUIRED"), behavior, inspected_symbols()) is None


@pytest.mark.parametrize("trigger", [
    "Player breaks a block to harvest ore",
    "Player changes dimension",
    "Player takes damage",
    "Player purchases a station module",
])
def test_tick_cannot_replace_actual_native_or_player_occurrence(trigger):
    router = Router("world_state")
    assert choose_verified_sampled_tick_site(
        router, {"behavior_id": "action", "trigger": trigger},
        inspected_symbols()) is None
    assert not router.calls


def test_no_uninspected_tick_class_or_method_can_be_fabricated():
    behavior = {"behavior_id": "season", "trigger": "Game time changes"}
    symbols = inspected_symbols()
    symbols.pop(LEVEL)
    symbols.pop(SERVER)
    assert choose_verified_sampled_tick_site(Router("world_state"), behavior, symbols) is None
    assert choose_verified_sampled_tick_site(Router("world_state"), behavior, {}) is None


def test_rejects_ambiguous_overloads_and_uninjectable_static_or_client_methods():
    behavior = {"behavior_id": "season", "trigger": "Game time changes"}
    symbols = inspected_symbols()
    symbols["server.tick"]["static"] = True
    symbols["level.duplicate"] = {**symbols["level.tick"], "parameters": []}
    assert choose_verified_sampled_tick_site(Router("SOURCE_REQUIRED"), behavior, symbols) is None
    assert choose_verified_sampled_tick_site(
        Router("world_state"), behavior, inspected_symbols(), side="CLIENT") is None


def test_inspected_tick_site_requires_model_choice_within_checked_enum():
    from minecraft_mod_ai.structured_output import StructuredOutputValidationError
    with pytest.raises(StructuredOutputValidationError):
        choose_verified_sampled_tick_site(
            Router("invented"), {"behavior_id": "season", "trigger": "Game time changes"},
            inspected_symbols())
