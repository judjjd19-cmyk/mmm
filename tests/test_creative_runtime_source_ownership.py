"""New source-owned content is executable data work, not an invented live getter.

These tests use unrelated features and adversarial mutable inputs. No
single seasonal-crops exception is permitted in production code.
"""
import pytest

from minecraft_mod_ai.runtime_source_authority import (
    explicitly_owned_design_data,
)
from minecraft_mod_ai.runtime_source_graph import RuntimeSourceWorkRequired
from minecraft_mod_ai.source_runtime_values import plan_runtime_value


def _row(name="Seasonal crop registry maps the seasons to available crops",
         kind="registry", owner="request-crop"):
    return [{
        "record_ref": "resources_and_ui.data_resources[2]",
        "record": {
            "source_requirement_id": owner,
            "kind": kind,
            "purpose": name,
            "owner": "content-manager",
        },
    }]


def _behavior(source="계절마다 다른 작물을 재배하고 요리하는 모드를 만들어줘.",
              name="season_registry"):
    return {
        "behavior_id": "observes-provisional-content",
        "requirement_id": "request-crop",
        "source_quote": source,
        "intent": "Use source-owned content for gameplay",
        "effects": "Season changes and the player can farm different crops",
        "runtime_state_reads": [name],
        "runtime_state_writes": [],
    }


def _binding(name="season_registry"):
    return {
        "binding": "world_state", "original_name": name,
        "observation": name,
        "semantic_status": "host_classified_unbound_read",
    }


def test_original_non_english_creative_source_can_own_new_typed_registry():
    assert explicitly_owned_design_data(
        _behavior(), "season_registry", _binding(), _row(),
    )


def test_same_request_is_not_ownership_without_named_purpose():
    assert not explicitly_owned_design_data(
        _behavior(), "season_registry", _binding(),
        _row("Store an unrelated player inventory counter"),
    )
    assert not explicitly_owned_design_data(
        _behavior(), "season_registry", _binding(),
        _row(owner="another-requirement"),
    )


def test_ambiguous_creative_resources_do_not_silently_choose_one():
    duplicate = _row() + [{
        **_row()[0],
        "record_ref": "resources_and_ui.data_resources[3]",
    }]
    assert not explicitly_owned_design_data(
        _behavior(), "season_registry", _binding(), duplicate,
    )


@pytest.mark.parametrize("modified", [
    {"runtime_state_writes": ["season_registry"]},
    {"effects": "Change season_registry each tick"},
])
def test_dynamic_owner_never_becomes_immutable_design_data(modified):
    assert not explicitly_owned_design_data(
        {**_behavior(), **modified}, "season_registry",
        _binding(), _row(),
    )


def test_model_created_design_data_is_really_materialized_not_marked_live():
    class Router:
        def __init__(self):
            self.calls = []
        def generate_structured_data(self, _role, _messages, *, data_name, parameters):
            self.calls.append(data_name)
            if data_name.startswith("runtime_source_producer_contract_"):
                return {"producer_format": "immutable_map"}
            if data_name.startswith("design_data_nodes_"):
                return {
                    "root_kind": "map",
                    "root_text": "",
                    "nodes": [
                        {"path": "/spring", "kind": "string", "text": "carrot"},
                        {"path": "/summer", "kind": "string", "text": "melon"},
                    ],
                    "has_more": False,
                }
            raise AssertionError("unexpected model work " + data_name)

    router = Router()
    result = plan_runtime_value(
        router, behavior=_behavior(), source_name="season_registry",
        callback_params=[{"name": "world", "type": "example.World"}],
        binding=_binding(), source_records=_row(),
        symbols={}, strict_source=True, allow_source_authoring=True,
    )
    assert result["provenance"] == "host_authored_design_data_unverified"
    assert result["java_type"] == "java.util.Map"
    assert "carrot" in result["expression"]
    assert "melon" in result["expression"]
    assert result["runtime_verified"] is False
    assert len(router.calls) == 2


def test_dynamic_original_without_creative_owner_remains_unresolved():
    class Router:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("No arbitrary data creation permitted")
    behavior = {
        **_behavior("Player stamina decreases every game tick", "stamina"),
        "effects": "Show current stamina",
    }
    with pytest.raises(RuntimeSourceWorkRequired):
        plan_runtime_value(
            Router(), behavior=behavior, source_name="stamina",
            callback_params=[{"name": "world", "type": "example.World"}],
            binding=_binding("stamina"), source_records=[],
            symbols={}, strict_source=True, allow_source_authoring=True,
        )


def test_model_authored_registry_does_not_freeze_originally_changing_domain():
    behavior = {
        **_behavior("Stamina decreases each tick as the player runs",
                    "stamina_registry"),
        "effects": "Display remaining stamina to the player",
    }
    row = _row("Stamina registry for the player", owner="request-crop")
    assert not explicitly_owned_design_data(
        behavior, "stamina_registry", _binding("stamina_registry"), row,
    )


def test_model_authored_registry_does_not_replace_current_world_observation():
    behavior = {
        **_behavior("Show the current weather to the player",
                    "weather_registry"),
        "effects": "Render the weather status",
    }
    row = _row("Weather registry for the display", owner="request-crop")
    assert not explicitly_owned_design_data(
        behavior, "weather_registry", _binding("weather_registry"), row,
    )
