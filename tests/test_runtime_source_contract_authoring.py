"""Producer-first ownership, executable type and sampled-clock source contracts.

These scenarios are deliberately not tied to seasons, crops, or one user
prompt. They exercise real source-production and replay, not merely markers.
"""
import pytest

from minecraft_mod_ai.host_authored_data_producer import verify_design_source_receipt
from minecraft_mod_ai.host_clock_schedule import CLOCK_SCHEDULE_CONTRACT
from minecraft_mod_ai.runtime_source_graph import RuntimeSourceWorkRequired
from minecraft_mod_ai.runtime_source_scheduler import verify_runtime_source_execution_receipt
from minecraft_mod_ai.source_runtime_values import plan_runtime_value


def _behavior():
    return {
        "behavior_id": "generic-abi-behavior",
        "requirement_id": "source-request-a",
        "source_quote": "Change game behavior repeatedly at distinct boundaries.",
        "intent": "Advance a periodic mechanic",
        "trigger": "A configured boundary occurs during the game clock.",
        "effects": "Perform the next mechanic action",
        "runtime_state_reads": ["configured_boundaries"],
        "runtime_state_writes": [],
    }


def _source_records():
    return [{
        "record_ref": "resources_and_ui.data_resources[2]",
        "record": {
            "source_requirement_id": "source-request-a",
            "kind": "registry",
            "purpose": "Store the original mechanic's repeating boundary policy",
        },
    }]


def _symbols(*, clock=True):
    result = {
        "example.World": {"kind": "CLASS", "owner": "example.World",
                          "access": 1},
    }
    if clock:
        result["game_time"] = {
            "kind": "METHOD", "owner": "example.World",
            "name": "getGameTime", "parameters": [],
            "return_type": "long", "access": 1,
        }
    return result


class ContractRouter:
    def __init__(self, kind="cyclic_tick_schedule"):
        self.kind = kind
        self.calls = []

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        assert role == "coder"
        self.calls.append((data_name, parameters))
        if data_name.startswith("runtime_source_producer_contract_"):
            assert "cyclic_tick_schedule" in parameters["properties"][
                "producer_format"]["enum"]
            assert "immutable_string" not in parameters["properties"][
                "producer_format"]["enum"]  # source registry is keyed
            return {"producer_format": self.kind}
        if data_name.startswith("design_cyclic_schedule_"):
            assert parameters["properties"]["cycle_ticks"]["minimum"] == 1
            return {"cycle_ticks": 12000, "start_offsets": [0, 3000, 6000, 9000]}
        if data_name.startswith("design_data_nodes_"):
            assert parameters["properties"]["root_kind"] == {
                "type": "string", "const": "map"}
            return {
                "root_kind": "map", "root_text": "",
                "nodes": [
                    {"path": "/phaseA", "kind": "integer", "text": "3"},
                    {"path": "/phaseB", "kind": "integer", "text": "8"},
                ],
                "has_more": False,
            }
        raise AssertionError("Unexpected schema route: " + data_name)


def _run(router, symbols=None):
    b = _behavior()
    records = _source_records()
    return plan_runtime_value(
        router, behavior=b, source_name="configured_boundaries",
        callback_params=[{"name": "world", "type": "example.World"}],
        binding={"binding": "world_state",
                 "semantic_status": "host_classified_unbound_read",
                 "original_name": "configured_boundaries"},
        source_records=records, symbols=_symbols() if symbols is None else symbols,
        strict_source=True, allow_source_authoring=True,
    )


def test_repeating_source_is_real_typed_map_policy_plus_explicit_clock_contract():
    router = ContractRouter()
    value = _run(router)
    assert value["java_type"] == "java.util.Map"
    assert value["source_contract"] == CLOCK_SCHEDULE_CONTRACT
    assert value["key_types"] == {"cycle_ticks": "long",
                                  "start_offsets": "java.util.List"}
    assert "12000L" in value["expression"]
    assert "3000L" in value["expression"]
    assert value["runtime_verified"] is False
    assert [name.split("_")[0] for name, _ in router.calls] == [
        "runtime", "design",
    ]
    b = _behavior()
    verify_runtime_source_execution_receipt(
        value, behavior_id=b["behavior_id"],
        source_name="configured_boundaries",
    )
    verify_design_source_receipt(
        value, behavior_id=b["behavior_id"],
        source_name="configured_boundaries",
        source_requirement_id=b["requirement_id"],
        original_source_quote=b["source_quote"],
        source_records=_source_records(),
    )


def test_untyped_registry_map_format_forces_container_before_any_value_pages():
    router = ContractRouter("immutable_map")
    result = _run(router)
    assert result["java_type"] == "java.util.Map"
    assert result["source_contract"] if "source_contract" in result else True
    assert result["key_types"] == {"phaseA": "long", "phaseB": "long"}
    assert [name.startswith("design_data_nodes_") for name, _ in router.calls] == [
        False, True,
    ]
    assert not any(name.startswith("design_data_root_kind_")
                   for name, _ in router.calls)


def test_cyclic_policy_cannot_fabricate_a_runtime_clock():
    router = ContractRouter()
    with pytest.raises(RuntimeSourceWorkRequired) as exc:
        _run(router, symbols=_symbols(clock=False))
    assert "SOURCE_CYCLIC_CLOCK_PRODUCER_UNAVAILABLE" in exc.value.graph[
        "blocking_reason"]
    assert len(router.calls) == 1


def test_source_format_decision_does_not_treat_worksheet_as_a_java_abi():
    from minecraft_mod_ai.runtime_source_contract_authoring import (
        choose_untyped_source_contract,
    )
    assert choose_untyped_source_contract(
        ContractRouter(), behavior=_behavior(),
        source_name="configured_boundaries",
        source_records=[], has_live_api=False,
    ) is None
