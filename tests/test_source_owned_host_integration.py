"""End-to-end Python host lowering of inspected Fabric hook to typed Java source.

This fixture is intentionally not a Minecraft playtest. It verifies the real
Python call chain rather than testing the graph and registrar in isolation.
"""
import json
import pytest

from minecraft_mod_ai.feature_source_work_graph import build_source_work_graph
from minecraft_mod_ai.feature_registration_proof import validate_registered_event_sources
from minecraft_mod_ai.first_pass_java_source import compose_first_pass_java


@pytest.mark.parametrize(("materialized", "compound"), [(False, False), (True, False), (True, True)])
def test_source_owned_runtime_producer_work_reaches_typed_handler(monkeypatch, materialized, compound):
    event = {
        "event_id": "net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents#END_SERVER_TICK",
        "event_owner": "net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents",
        "event_field": "END_SERVER_TICK",
        "event_interface": "net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents$EndTick",
        "method": "onEndTick",
        "parameters": ["net.minecraft.server.MinecraftServer"],
        "return_type": "void",
        "type_parameters": [],
        "throws": [],
    }
    monkeypatch.setattr(
        "minecraft_mod_ai.host_fabric_callback_abi.callback_interfaces",
        lambda symbols, side: [event],
    )
    monkeypatch.setattr(
        "minecraft_mod_ai.host_java_imports.host_add_verified_imports",
        lambda source, **kwargs: source,
    )
    behavior = {
        "behavior_id": "generic_ship_work", "intent": "Operate a world vehicle",
        "trigger": "Vehicle construction condition is satisfied",
        "effects": "Change the vehicle's state",
        "source_quote": (
            "Build a vehicle only when selected_section >= required_limit"
            + (" and selected_section <= maximum_section" if compound else "")
            + ", then use it to travel"
        ),
        "runtime_state_reads": ["selected_section", "required_limit", *(["maximum_section"] if compound else [])],
        "state_writes": ["section"],
    }
    graph = build_source_work_graph(
        [behavior],
        producer_obligations=[{
            "behavior_id": behavior["behavior_id"],
            "name": "selected_section", "reason": "planning_only_world_state",
        }],
        inspected_hooks=[event],
    )
    server, catalog = event["parameters"][0], "example.VehicleRules"
    symbols = {name: {"kind": "CLASS", "owner": name, "access": 1} for name in (server, catalog)}
    symbols[catalog].update(provenance="materialized_source",
                            source_path="src/main/java/example/VehicleRules.java", source_hash="a" * 64)
    sources = [(server, "getSelectedSection", 1), (catalog, "getRequiredLimit", 9)]
    if compound:
        sources.append((catalog, "getMaximumSection", 9))
    for owner, name, access in sources:
        if owner == catalog and not materialized:
            continue
        symbols[owner + "#" + name] = {"kind": "METHOD", "owner": owner, "name": name,
                                        "access": access, "static": access == 9,
                                        "parameters": [server] if name == "getRequiredLimit" else [],
                                        "return_type": "int", "provenance": "materialized_source"}
    symbols[server + "#canSleepThroughNights"] = {
        "kind": "METHOD", "owner": server, "name": "canSleepThroughNights", "access": 1,
        "parameters": [], "return_type": "boolean",
    }

    class Router:
        operations = iter(["binary", "binary", "binary", "use"])
        operators = iter([">=", "<=", "&&"])
        operands = iter(["v1", "v2", "v1", "v3", "v4", "v5", "v6"])

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            if data_name == "source_observation_kind":
                # A sampled runtime predicate with a real server tick no
                # longer asks the generic source-site picker to select a
                # source method that does not exist in a fresh mod project.
                assert role == "coder"
                assert parameters["properties"]["observation"]["enum"][0] == "server_state"
                return {"observation": "server_state"}
            if data_name == "select_source_owned_observation_hook":
                raise AssertionError(
                    "verified sampled tick must not fall back to unrelated source hook")
            if not materialized and data_name.startswith("runtime_value_live_"):
                # An explicit runtime owner still has to supply a checked
                # symbol. Never substitute an authored constant or Boolean.
                return {"expression": "minecraftServer.getRequiredLimit()"}
            if not materialized and data_name.startswith("runtime_producer_atom_"):
                # The new source-work executor may ask for one checked leaf.
                # An invented getter is still NOT a production result, even
                # if a small coder returns syntactically valid Java.
                return {"expression": "minecraftServer.getRequiredLimit()",
                        "java_type": "int"}
            assert materialized
            if data_name.startswith("source_sampled_activation_"):
                return {"activation": "while_true"}
            if data_name == "rule_value_operation":
                return {"operation": next(self.operations)}
            if data_name == "rule_binary_operator":
                return {"operator": next(self.operators)}
            if data_name == "rule_operand":
                return {"value_ref": next(self.operands)}
            task = json.loads(messages[-1]["content"])
            if "_predicate" in data_name:
                keys = {value[1]: key for key, value in task["numeric_sources"].items()}
                return {"left_id": keys["__mmmRuntime0"], "operator": ">=",
                        "right_id": keys["__mmmRuntime1"]}
            if "_required_state_section" in data_name:
                return {"source_id": next(key for key, value in task["verified_value_sources"].items()
                                          if value == "__mmmRuntime0")}
            raise AssertionError(data_name)

        def generate_java_source(self, *args, **kwargs):
            raise AssertionError("host must own callbacks, not freeform Java")

    spec = {
        "language": "java",
        "target_path": "src/main/java/example/Feature.java",
        "requirement": behavior["source_quote"],
        "bindings": {"package_name": "example", "class_name": "Feature",
                     "request_feature_entrypoint": True,
                     "runtime_state_bindings_json": json.dumps({
                         "required_limit": {"binding": "world_state"}})},
    }
    context = {
        "symbols": symbols, "host_source_owned": True,
        "source_owned_work_graph": graph, "authoring_contract": {},
        "incremental_state": {},
        "host_state_access": [{"owner": "example.AuthoredStateModel", "methods": [
            {"name": "writeState_section", "signature": "public static void writeState_section(int value);"},
        ]}],
    }
    if not materialized:
        # A required live producer absent from the inspected ABI is rejected
        # before the small coder can invent a non-existent receiver method.
        # This is the SAME source obligation, now detected in planning instead
        # of after a fabricated expression has been model-authored.
        # The occurrence callback is legitimate even when a separate runtime
        # producer has not been materialized. It must reach the producer
        # authoring boundary, where a fabricated accessor is rejected by
        # inspected symbol/type checks (not replaced with random source sites).
        from minecraft_mod_ai.runtime_source_graph import RuntimeSourceWorkRequired
        with pytest.raises(RuntimeSourceWorkRequired) as pending:
            compose_first_pass_java(
                Router(), spec, [], construction_context=context,
                behaviors=[behavior])
        assert pending.value.graph["source_name"] == "required_limit"
        obligations = context["incremental_state"]["pending_runtime_source_work"]
        assert len(obligations) == 1
        assert next(iter(obligations.values()))["tasks"][2]["status"] == "blocked"
        return
    source = compose_first_pass_java(Router(), spec, [], construction_context=context, behaviors=[behavior])
    validate_registered_event_sources(source, [behavior], [event])
    assert "implements net.fabricmc.api.ModInitializer" in source
    assert event["event_owner"] + "." + event["event_field"] + ".register(" in source
    assert "matchesBehavior" in source
    assert "applyBehavior" in source
    assert source.count(".getSelectedSection()") == 1
    assert source.count("example.VehicleRules.getRequiredLimit(((net.minecraft.server.MinecraftServer) minecraftServer))") == 1
    if compound:
        assert "example.VehicleRules.getMaximumSection()" in source
        assert "__mmmRuntime0 >= __mmmRuntime1" in source
        assert "__mmmRuntime0 <= __mmmRuntime2" in source
        assert "__mmmValuev4.get() && __mmmValuev5.get()" in source
    else:
        assert "return __mmmRuntime0 >= __mmmRuntime1;" in source
    assert "example.AuthoredStateModel.writeState_section(__mmmRuntime0);" in source
    assert graph["completion_verified"] is False


def test_missing_external_source_work_manifest_fails_before_any_model_call():
    """Source-owned obligations must never be stored in an ephemeral fallback."""
    behavior = {"behavior_id": "opaque", "intent": "Read a verified value",
                "trigger": "An observable condition becomes true",
                "effects": "Perform a state update", "runtime_state_reads": ["value"]}
    graph = build_source_work_graph(
        [behavior], producer_obligations=[], inspected_hooks=[])
    spec = {"language": "java", "side": "COMMON",
            "target_path": "src/main/java/example/Proof.java",
            "bindings": {"package_name": "example", "class_name": "Proof",
                         "request_feature_entrypoint": True}}

    class NoModelCalls:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("owner validation must precede model inference")

    with pytest.raises(ValueError, match="SOURCE_RUNTIME_VALUE_WORK_MANIFEST_OWNER_REQUIRED"):
        compose_first_pass_java(
            NoModelCalls(), spec, [],
            construction_context={"host_source_owned": True,
                                  "source_owned_work_graph": graph, "symbols": {}},
            behaviors=[behavior])


def test_scoped_writer_with_no_callback_identity_never_enters_java_authoring(monkeypatch):
    """Impossible state ownership is source planning work, not a late Java retry."""
    from minecraft_mod_ai.source_occurrence_error import SourceHookUnavailable

    server = "net.minecraft.server.MinecraftServer"
    event = {
        "event_id": "test.hooks#TICK", "event_owner": "test.hooks",
        "event_field": "TICK", "event_interface": "test.Listener",
        "method": "tick", "parameters": [server],
        "return_type": "void", "throws": [], "type_parameters": [],
    }
    monkeypatch.setattr(
        "minecraft_mod_ai.host_fabric_callback_abi.callback_interfaces",
        lambda symbols, side: [event],
    )
    behavior = {
        "behavior_id": "scoped_work",
        "intent": "Perform one state transition",
        "trigger": "When the observed state changes",
        "effects": "Update the scoped state",
        "source_quote": "Update a scoped value using the original gameplay event",
        "state_reads": ["owned_value"],
        "state_writes": ["owned_value"],
    }
    from minecraft_mod_ai.feature_source_work_graph import build_source_work_graph
    graph = build_source_work_graph(
        [behavior], producer_obligations=[], inspected_hooks=[event])
    spec = {
        "language": "java", "side": "COMMON",
        "target_path": "src/main/java/example/Feature.java",
        "bindings": {
            "package_name": "example", "class_name": "Feature",
            "request_feature_entrypoint": True,
            "shared_state_contract_json": json.dumps({
                "specification": {"variables": [
                    {"name": "owned_value", "owner": "player",
                     "type": "long", "unit": "count",
                     "default": "0", "domain": "nonnegative"},
                ]},
            }),
        },
    }

    class NeverGenerate:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("unbound state receiver must not reach the small model")
        def generate_java_source(self, *args, **kwargs):
            raise AssertionError("unbound state receiver must not reach Java source generation")

    with pytest.raises(SourceHookUnavailable):
        compose_first_pass_java(
            NeverGenerate(), spec, [],
            construction_context={
                "host_source_owned": True,
                "source_owned_work_graph": graph,
                "incremental_state": {},
                "symbols": {server: {
                    "kind": "CLASS", "owner": server, "access": 1,
                }},
            },
            behaviors=[behavior],
        )


def test_source_owned_event_choice_retains_hooks_with_pending_runtime_producers(monkeypatch):
    """Callback identity and source-value availability are separate proof stages."""
    from minecraft_mod_ai.source_occurrence_error import SourceHookUnavailable

    server = "example.Server"
    event = {
        "event_id": "example.Events#TICK",
        "event_owner": "example.Events",
        "event_field": "TICK",
        "event_interface": "example.Events.Listener",
        "method": "onTick",
        "parameters": [server],
        "return_type": "void",
        "throws": [],
        "type_parameters": [],
    }
    monkeypatch.setattr(
        "minecraft_mod_ai.host_fabric_callback_abi.callback_interfaces",
        lambda symbols, side: [event],
    )
    behavior = {
        "behavior_id": "generic_source_pending",
        "trigger": "When an original runtime occurrence is observed",
        "intent": "Evaluate a world predicate",
        "effects": "Write the modeled result",
        "source_quote": "Observe a world state transition",
        "runtime_state_reads": ["unimplemented_runtime_source"],
    }
    graph = build_source_work_graph(
        [behavior],
        producer_obligations=[{
            "behavior_id": behavior["behavior_id"],
            "name": "unimplemented_runtime_source",
            "reason": "no_inspected_semantic_source",
        }],
        inspected_hooks=[event],
    )

    class ReachedEventPicker(Exception):
        pass

    class CapturePicker:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            assert data_name == "select_source_owned_observation_hook"
            assert parameters["properties"]["event_id"]["enum"] == [
                event["event_id"], "SOURCE_REQUIRED",
            ]
            payload = json.loads(messages[1]["content"])
            assert payload["inspected_fabric_callbacks"][0]["event_id"] == event["event_id"]
            raise ReachedEventPicker
        def generate_java_source(self, *args, **kwargs):
            raise AssertionError("not allowed before a checked event and producer")

    spec = {
        "language": "java",
        "target_path": "src/main/java/example/Feature.java",
        "bindings": {
            "package_name": "example", "class_name": "Feature",
            "request_feature_entrypoint": True,
            "runtime_state_bindings_json": json.dumps({
                "unimplemented_runtime_source": {
                    "binding": "world_state",
                    "original_name": "unimplemented_runtime_source",
                    "semantic_status": "model_authored_unverified",
                },
            }),
        },
    }
    with pytest.raises(ReachedEventPicker):
        compose_first_pass_java(
            CapturePicker(), spec, [], behaviors=[behavior],
            construction_context={
                "symbols": {server: {"kind": "CLASS", "owner": server, "access": 1}},
                "incremental_state": {},
                "host_source_owned": True,
                "source_owned_work_graph": graph,
            },
        )
