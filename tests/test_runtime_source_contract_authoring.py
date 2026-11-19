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
    assert "source_contract" not in result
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
    class NoWorksheet(ContractRouter):
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.calls.append((data_name, parameters))
            assert data_name.startswith("runtime_source_producer_contract_")
            assert "immutable_string" in parameters["properties"][
                "producer_format"]["enum"]
            assert "live_derived" not in parameters["properties"][
                "producer_format"]["enum"]
            return {"producer_format": "immutable_map"}

    contract = choose_untyped_source_contract(
        NoWorksheet(), behavior=_behavior(),
        source_name="configured_boundaries",
        source_records=[], has_live_api=False,
    )
    assert contract["format"] == "immutable_map"
    assert contract["java_type"] == "java.util.Map"
    assert contract["source_requirement_id"] == _behavior()["requirement_id"]
    assert contract["source_records"] == []
    assert contract["source_contract_verified"] is False


def _sampled_runtime_class():
    """A real checked producer path and a clock-consuming callback body."""
    import hashlib

    from minecraft_mod_ai.source_runtime_values import (
        runtime_value_method, runtime_value_local,
    )
    b = _behavior()
    schedule = _run(ContractRouter())
    owner = b["behavior_id"]
    schedule_method = runtime_value_method(owner, "configured_boundaries")
    clock_method = runtime_value_method(owner, "__mmmSampledClock")
    schedule_local = runtime_value_local(owner, "configured_boundaries")
    clock_local = runtime_value_local(owner, "__mmmSampledClock")
    suffix = hashlib.sha256(owner.encode()).hexdigest()[:20]
    clock = {
        "name": clock_method,
        "source_name": "__mmmSampledClock",
        "java_type": "long",
        "provenance": "checked_callback_member_type_unverified",
        "source_symbol_ref": "game_time",
        "expression": "world.getGameTime()",
    }
    source = f"""
        package example;
        public class Feature {{
            private java.util.Map {schedule_method}(World world) {{
                return {schedule["expression"]};
            }}
            private long {clock_method}(World world) {{
                return world.getGameTime();
            }}
            private boolean matchesBehavior{suffix}(
                    World world, java.util.Map {schedule_local},
                    long {clock_local}) {{
                long period = ((java.lang.Number)
                    {schedule_local}.get("cycle_ticks")).longValue();
                return ((java.util.List)
                    {schedule_local}.get("start_offsets")).contains(
                    java.lang.Long.valueOf(java.lang.Math.floorMod({clock_local}, period)));
            }}
            private boolean applyBehavior{suffix}(
                    World world, java.util.Map {schedule_local},
                    long {clock_local}) {{
                world.applyData({schedule_local});
                return true;
            }}
            private void handleBehavior{suffix}(World world) {{
                final java.util.Map {schedule_local} =
                    this.{schedule_method}(world);
                final long {clock_local} = this.{clock_method}(world);
                if (!this.matchesBehavior{suffix}(
                        world, {schedule_local}, {clock_local})) return;
                this.applyBehavior{suffix}(
                    world, {schedule_local}, {clock_local});
            }}
        }}
    """
    return b, schedule, clock, source


def test_final_compiled_source_attests_both_policy_and_live_clock_dependency():
    from minecraft_mod_ai.source_runtime_values import (
        verify_materialized_runtime_values,
    )
    b, schedule, clock, source = _sampled_runtime_class()
    proof = verify_materialized_runtime_values(
        source, [b],
        required_manifest={b["behavior_id"]: ["configured_boundaries"]},
        required_plans={b["behavior_id"]: {
            "configured_boundaries": schedule}},
        derived_plans={b["behavior_id"]: {"__mmmSampledClock": clock}},
    )
    assert proof["producers"][0]["source_name"] == "configured_boundaries"
    assert len(proof["derived_clock_plan_sha256"]) == 64
    assert proof["runtime_verified"] is False


def test_final_source_rejects_deleted_or_replaced_live_clock_after_repair():
    from minecraft_mod_ai.source_runtime_values import (
        verify_materialized_runtime_values,
    )
    b, schedule, clock, source = _sampled_runtime_class()
    kwargs = {
        "required_manifest": {b["behavior_id"]: ["configured_boundaries"]},
        "required_plans": {b["behavior_id"]: {
            "configured_boundaries": schedule}},
        "derived_plans": {b["behavior_id"]: {"__mmmSampledClock": clock}},
    }
    with pytest.raises(ValueError, match="CLOCK_DEPENDENCY_RECEIPT_REQUIRED"):
        verify_materialized_runtime_values(
            source, [b], **{**kwargs, "derived_plans": {}})
    with pytest.raises(ValueError, match="CLOCK_ORIGINAL_CODE_CHANGED"):
        verify_materialized_runtime_values(
            source.replace("return world.getGameTime();", "return 0L;"),
            [b], **kwargs)
    from minecraft_mod_ai.source_runtime_values import runtime_value_local
    clock_local = runtime_value_local(b["behavior_id"], "__mmmSampledClock")
    original = "java.lang.Math.floorMod(" + clock_local + ", period)"
    disconnected = source.replace(original, "java.lang.Math.floorMod(0L, period)")
    assert disconnected != source
    with pytest.raises(ValueError, match="CLOCK_CONSUMER_DISCONNECTED"):
        verify_materialized_runtime_values(disconnected, [b], **kwargs)


def test_inferred_source_type_and_original_receipt_replay_without_new_inference():
    """Restart must not require the old caller's unspecified Java type again."""
    from minecraft_mod_ai.source_runtime_values import plan_runtime_value

    original = _run(ContractRouter("immutable_map"))
    class NeverInfer:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("A validated source receipt is reusable")
    b = _behavior()
    again = plan_runtime_value(
        NeverInfer(), behavior=b, source_name="configured_boundaries",
        callback_params=[{"name": "world", "type": "example.World"}],
        binding={"binding": "world_state",
                 "semantic_status": "host_classified_unbound_read",
                 "original_name": "configured_boundaries"},
        source_records=_source_records(), symbols=_symbols(),
        strict_source=True, allow_source_authoring=True,
        required_java_type=None, prior_plan=original,
    )
    assert again == original


def test_sampled_policy_rejects_unrelated_long_even_if_type_correct(monkeypatch):
    """A numeric counter cannot impersonate a checked in-game clock."""
    from minecraft_mod_ai import host_callback_body
    from minecraft_mod_ai import host_native_occurrence_predicate
    monkeypatch.setattr(
        host_native_occurrence_predicate,
        "predicate_from_scoped_messages", lambda *_args: None,
    )
    monkeypatch.setattr(host_callback_body, "_validate_state", lambda *_args: None)
    monkeypatch.setattr(
        host_callback_body, "validate_generated_java_source",
        lambda source, *_args: source,
    )
    class Select:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            assert "_bound_clock_pair" in data_name
            assert parameters["properties"]["time_id"]["enum"] == [
                "inspectedClock", "SOURCE_REQUIRED",
            ]
            return {"schedule_id": "policy", "time_id": "inspectedClock"}

    schedule = {
        "name": "policy", "observation": "configured_boundaries",
        "type": "java.util.Map", "source_contract": CLOCK_SCHEDULE_CONTRACT,
        "clock_dependency": "inspected_game_clock_required",
        "key_types": {"cycle_ticks": "long",
                      "start_offsets": "java.util.List"},
    }
    actual_clock = {
        "name": "inspectedClock", "observation": "__mmmSampledClock",
        "type": "long", "producer_value_ref": "inspected-clock:verified",
        "sampled_clock_for": ["configured_boundaries"],
    }
    unrelated_clock = {
        "name": "otherCounter", "observation": "inventory_total",
        "type": "long", "producer_value_ref": "some-other-source",
    }
    body = host_callback_body._author_predicate(
        Select(), [], "check",
        {
            "prefix": "private boolean check(java.util.Map policy, long inspectedClock, long otherCounter) {\n",
            "suffix": "\n}",
            "host_behavior_contract": _behavior(),
            "host_runtime_value_inputs": [
                schedule, unrelated_clock, actual_clock,
            ],
        },
        {}, [], None,
    )
    assert "floorMod(inspectedClock," in body
    assert "otherCounter" not in body.split("return ", 1)[1].split(";")[0]



def test_untyped_original_source_without_worksheet_still_gets_typed_contract():
    """All provisional source contracts are selected before data generation.

    No same-owner worksheet resource may have been authored yet; previously
    this fell through to an unconstrained model root-kind guess.
    """
    class OriginalOnlyRouter(ContractRouter):
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.calls.append((data_name, parameters))
            if data_name.startswith("runtime_source_producer_contract_"):
                assert "immutable_string" in parameters["properties"][
                    "producer_format"]["enum"]
                return {"producer_format": "immutable_map"}
            if data_name.startswith("design_data_nodes_"):
                assert parameters["properties"]["root_kind"]["const"] == "map"
                return {
                    "root_kind": "map", "root_text": "",
                    "nodes": [{"path": "/base", "kind": "integer", "text": "1"}],
                    "has_more": False,
                }
            raise AssertionError("Unexpected model root-type inference: " + data_name)

    b = _behavior()
    router = OriginalOnlyRouter()
    value = plan_runtime_value(
        router, behavior=b, source_name="configured_boundaries",
        callback_params=[{"name": "world", "type": "example.World"}],
        source_records=[], symbols=_symbols(clock=False),
        strict_source=True, allow_source_authoring=True,
    )
    assert value["java_type"] == "java.util.Map"
    assert value["key_types"] == {"base": "long"}
    assert len(router.calls) == 2
    assert not any(name.startswith("design_data_root_kind_")
                   for name, _ in router.calls)
    verify_design_source_receipt(
        value, behavior_id=b["behavior_id"],
        source_name="configured_boundaries",
        source_requirement_id=b["requirement_id"],
        original_source_quote=b["source_quote"], source_records=[],
    )


def test_untyped_original_clock_policy_without_worksheet_needs_real_time_input():
    class OriginalClockRouter(ContractRouter):
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.calls.append((data_name, parameters))
            if data_name.startswith("runtime_source_producer_contract_"):
                return {"producer_format": "cyclic_tick_schedule"}
            if data_name.startswith("design_cyclic_schedule_"):
                return {"cycle_ticks": 600, "start_offsets": [0, 300]}
            raise AssertionError(data_name)

    b = _behavior()
    router = OriginalClockRouter()
    plan = plan_runtime_value(
        router, behavior=b, source_name="configured_boundaries",
        callback_params=[{"name": "world", "type": "example.World"}],
        source_records=[], symbols=_symbols(clock=True),
        strict_source=True, allow_source_authoring=True,
    )
    assert plan["source_contract"] == CLOCK_SCHEDULE_CONTRACT
    assert plan["java_type"] == "java.util.Map"
    assert plan["design_source_receipt"]["source_records_sha256"]
    assert len(router.calls) == 2
    verify_design_source_receipt(
        plan, behavior_id=b["behavior_id"],
        source_name="configured_boundaries",
        source_requirement_id=b["requirement_id"],
        original_source_quote=b["source_quote"], source_records=[],
    )



@pytest.mark.parametrize("format_name", ["immutable_map", "cyclic_tick_schedule"])
def test_two_behaviors_sharing_original_source_reuse_one_consistent_value(format_name):
    """Independent callbacks may not infer contradictory calendars/registries."""
    router = ContractRouter(format_name)
    original = _behavior()
    another = {
        **_behavior(),
        "behavior_id": "other-consumer",
        "intent": "Use the same shared original datum in another event",
        "trigger": "An independent receiver needs the shared datum",
        "effects": "Write a different visible effect based on that datum",
    }

    def run(b):
        return plan_runtime_value(
            router, behavior=b, source_name="configured_boundaries",
            callback_params=[{"name": "world", "type": "example.World"}],
            source_records=_source_records(), symbols=_symbols(),
            strict_source=True, allow_source_authoring=True,
        )

    first, second = run(original), run(another)
    assert first["expression"] == second["expression"]
    assert first["java_type"] == second["java_type"]
    assert first["design_source_receipt"]["source_value_sha256"] == (
        second["design_source_receipt"]["source_value_sha256"]
    )
    assert first["design_source_receipt"]["behavior_id"] != (
        second["design_source_receipt"]["behavior_id"]
    )
    assert first["source_symbol_refs"] != second["source_symbol_refs"]
    # The consumer-specific source-work execution receipts are distinct.
    assert first["source_work_receipt"] != second["source_work_receipt"]
    # Both model operations happen once, not once for each behavior.
    assert len(router.calls) == 2
    for b, item in ((original, first), (another, second)):
        verify_runtime_source_execution_receipt(
            item, behavior_id=b["behavior_id"],
            source_name="configured_boundaries",
        )
        verify_design_source_receipt(
            item, behavior_id=b["behavior_id"],
            source_name="configured_boundaries",
            source_requirement_id=b["requirement_id"],
            original_source_quote=b["source_quote"],
            source_records=_source_records(),
        )



def test_rejected_source_contract_is_not_cached_or_replayed_as_valid():
    """An invalid candidate must not become a new source contract for peers."""
    from minecraft_mod_ai.runtime_source_contract_authoring import (
        choose_untyped_source_contract,
    )
    from minecraft_mod_ai.structured_output import StructuredOutputValidationError

    class RejectOnce:
        def __init__(self):
            self.count = 0
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.count += 1
            if self.count == 1:
                return {"producer_format": "unbounded_unknown_format"}
            return {"producer_format": "immutable_map"}
    producer = RejectOnce()
    args = dict(
        behavior=_behavior(), source_name="configured_boundaries",
        source_records=[], has_live_api=False,
    )
    with pytest.raises(StructuredOutputValidationError):
        choose_untyped_source_contract(producer, **args)
    accepted = choose_untyped_source_contract(producer, **args)
    assert accepted["format"] == "immutable_map"
    assert producer.count == 2
    same = choose_untyped_source_contract(
        producer, **{**args, "behavior": {
            **_behavior(), "behavior_id": "another-consumer",
            "effects": "Distinct effect, same original datum",
        }},
    )
    assert same == accepted
    assert producer.count == 2
