"""Source-neutral value producer/consumer contracts: no model-invented values."""
import hashlib
import json

import pytest

from minecraft_mod_ai.runtime_source_graph import (
    RuntimeSourceWorkRequired, exact_inspected_runtime_read,
    pending_runtime_source_work,
)
from minecraft_mod_ai.source_runtime_values import plan_runtime_value
from minecraft_mod_ai.source_platform_data_compiler import (
    source_data_candidate, select_source_producer, materialize_source_data,
)
from minecraft_mod_ai.java_region_parser import _parse


class NoInference:
    def generate_structured_data(self, *args, **kwargs):
        raise AssertionError("host-resolved producer must never call the model")


def behavior(**updates):
    data = {
        "behavior_id": "action-A", "requirement_id": "request-A",
        "source_quote": "A user-authored operation requiring one real value",
        "intent": "Perform a checked operation",
        "runtime_state_reads": ["world_time"], "runtime_state_writes": [],
    }
    data.update(updates)
    return data


def inspected_world():
    return {
        "demo.World": {"kind": "CLASS", "owner": "demo.World"},
        "method-world-time": {
            "kind": "METHOD", "owner": "demo.World", "name": "getWorldTime",
            "parameters": [], "return_type": "long", "access": 1,
        },
    }


def source_record(value, *, ref="resources_and_ui.data_resources[0]",
                  owner="request-A"):
    payload = json.dumps(value, ensure_ascii=False, allow_nan=False,
                         separators=(",", ":"))
    return {
        "record_ref": ref,
        "record": {
            "source_requirement_id": owner, "source_value_name": "table",
            "source_value": value, "source_value_origin": "accepted_design_value",
            "source_value_sha256": hashlib.sha256(payload.encode("utf-8")).hexdigest(),
        },
    }


def source_unit(entry):
    return {
        "kind": "method", "name": "linkSourceRecordA",
        "source_platform_record_ref": entry["record_ref"],
        "source_platform_record": entry["record"],
    }


def test_verified_callback_getter_is_derived_without_model_or_static_fallback():
    params = [{"name": "world", "type": "demo.World"}]
    plan = plan_runtime_value(
        NoInference(), behavior=behavior(), source_name="world_time",
        callback_params=params, symbols=inspected_world(), strict_source=True)
    assert plan["expression"] == "world.getWorldTime()"
    assert plan["java_type"] == "long"
    assert plan["source_symbol_ref"] == "method-world-time"
    assert plan["provenance"] == "checked_callback_member_type_unverified"
    assert not plan["runtime_verified"]


def test_missing_producer_emits_generic_dependency_graph_not_invented_data():
    with pytest.raises(RuntimeSourceWorkRequired) as err:
        plan_runtime_value(
            NoInference(), behavior=behavior(runtime_state_reads=["table"]),
            source_name="table", callback_params=[],
            symbols={}, source_records=[],
            strict_source=True, required_java_type="java.util.Map")
    graph = err.value.graph
    assert graph["required_java_type"] == "java.util.Map"
    assert [node["kind"] for node in graph["tasks"]] == [
        "occurrence_hook", "runtime_producer", "runtime_consumer"]
    assert graph["tasks"][2]["depends_on"] == [graph["tasks"][1]["id"]]
    assert graph["tasks"][1]["status"] == "source_work_required"
    assert graph["runtime_verified"] is False


def test_unique_checksum_owned_data_is_materialized_and_reused_without_inference():
    value = {"ordered": ["alpha", "beta"], "enabled": True}
    entry = source_record(value)
    unit = source_unit(entry)
    assert source_data_candidate(unit)
    assert select_source_producer(
        NoInference(), unit, original_requirement="anything") == "immutable_data"
    output = materialize_source_data(
        NoInference(), unit, original_requirement="anything")
    assert output["java_type"] == "java.util.Map"
    assert "alpha" in output["member_source"]
    assert output["data_source_sha256"] == entry["record"]["source_value_sha256"]
    declarations = (
        "class Frame { private final java.util.Map<String,Object> "
        "__mmmSourceData = new java.util.LinkedHashMap<>();\n"
        + output["member_source"] + " }"
    )
    assert not _parse(declarations)[1].has_error
    plan = plan_runtime_value(
        NoInference(),
        behavior=behavior(runtime_state_reads=["table"]), source_name="table",
        source_records=[entry], callback_params=[],
        required_java_type="java.util.Map", strict_source=True)
    assert plan["source_record_ref"] == entry["record_ref"]
    assert plan["provenance"] == "bound_canonical_source_value_unverified"
    assert "beta" in plan["expression"]


def test_pure_worksheet_prose_never_qualifies_as_immutable_data():
    entry = {
        "record_ref": "resources_and_ui.data_resources[0]",
        "record": {
            "source_requirement_id": "request-A",
            "kind": "configuration", "purpose": "calendar table",
            "owner": "world",
        },
    }
    unit = source_unit(entry)
    assert not source_data_candidate(unit)
    assert select_source_producer(NoInference(), unit,
                                  original_requirement="any") == "native_or_live"
    with pytest.raises(ValueError, match="WORK_NOT_MATERIALIZED"):
        materialize_source_data(NoInference(), unit, original_requirement="any")


def test_registry_and_asset_ownership_are_not_replaced_by_static_java_map():
    record = source_record({"alpha": 1})
    for ref in ("resources_and_ui.registries[0]", "resources_and_ui.assets[0]"):
        unit = source_unit({**record, "record_ref": ref})
        assert not source_data_candidate(unit)
        assert select_source_producer(NoInference(), unit,
                                      original_requirement="any") == "native_or_live"


def test_modified_digest_and_other_source_owner_never_fall_back_to_model():
    entry = source_record({"alpha": 1})
    damaged = source_unit({
        **entry, "record": {**entry["record"], "source_value_sha256": "0" * 64},
    })
    with pytest.raises(ValueError, match="DIGEST_MISMATCH"):
        source_data_candidate(damaged)
    with pytest.raises(ValueError, match="OWNER_MISMATCH"):
        plan_runtime_value(
            NoInference(),
            behavior=behavior(runtime_state_reads=["table"]),
            source_name="table", callback_params=[],
            source_records=[source_record({"alpha": 1}, owner="unrelated")],
            strict_source=True)


def test_ambiguous_inspected_owners_cannot_be_chosen_arbitrarily():
    symbols = inspected_world()
    symbols.update({
        "demo.Other": {"kind": "CLASS", "owner": "demo.Other"},
        "method-other-time": {
            "kind": "METHOD", "owner": "demo.Other", "name": "getWorldTime",
            "parameters": [], "return_type": "long", "access": 1,
        },
    })
    assert exact_inspected_runtime_read(
        "world_time", [{"name": "world", "type": "demo.World"},
                       {"name": "other", "type": "demo.Other"}],
        symbols) is None



def test_compiler_repair_cannot_replace_an_original_source_value():
    from minecraft_mod_ai.source_runtime_values import runtime_value_method
    b = behavior(runtime_state_reads=["table"])
    originally = source_record({"limit": 17})
    initial = plan_runtime_value(
        NoInference(), behavior=b, source_name="table", callback_params=[],
        source_records=[originally], required_java_type="java.util.Map",
        strict_source=True)
    assert plan_runtime_value(
        NoInference(), behavior=b, source_name="table", callback_params=[],
        source_records=[originally], required_java_type="java.util.Map",
        prior_plan=initial, strict_source=True) == initial

    changed = source_record({"limit": 42})
    with pytest.raises(ValueError, match="MATERIALIZED_SOURCE_DRIFT"):
        plan_runtime_value(
            NoInference(), behavior=b, source_name="table", callback_params=[],
            source_records=[changed], required_java_type="java.util.Map",
            prior_plan=initial, strict_source=True)

    forged = {
        "name": runtime_value_method(b["behavior_id"], "table"),
        "source_name": "table", "java_type": "java.util.Map",
        "provenance": "model_authored_configuration_unverified",
        "expression": "java.util.Map.of()",
    }
    with pytest.raises(ValueError, match="LEGACY_GUESSED_DATA_REJECTED"):
        plan_runtime_value(
            NoInference(), behavior=b, source_name="table", callback_params=[],
            source_records=[originally], required_java_type="java.util.Map",
            prior_plan=forged, strict_source=True)


def test_compiler_repair_reuses_exact_inspected_member_without_reauthoring():
    b = behavior()
    params = [{"name": "world", "type": "demo.World"}]
    initial = plan_runtime_value(
        NoInference(), behavior=b, source_name="world_time",
        callback_params=params, symbols=inspected_world(),
        strict_source=True)
    repaired = plan_runtime_value(
        NoInference(), behavior=b, source_name="world_time",
        callback_params=params, symbols=inspected_world(),
        prior_plan=initial, required_java_type="long", strict_source=True)
    assert repaired["expression"] == "world.getWorldTime()"
    assert repaired["source_symbol_ref"] == "method-world-time"
    with pytest.raises(RuntimeSourceWorkRequired):
        plan_runtime_value(
            NoInference(), behavior=b, source_name="world_time",
            callback_params=params,
            symbols={"demo.World": {"kind": "CLASS", "owner": "demo.World"}},
            prior_plan=initial, required_java_type="long", strict_source=True)



def test_materialized_static_source_with_exact_callback_signature_is_host_bound():
    from minecraft_mod_ai.runtime_source_graph import unique_inspected_runtime_read
    symbols = {
        "demo.World": {"kind": "CLASS", "owner": "demo.World"},
        "demo.OwnedData": {
            "kind": "CLASS", "owner": "demo.OwnedData",
            "provenance": "materialized_source",
            "source_path": "src/main/java/demo/OwnedData.java",
            "source_hash": "a" * 64,
        },
        "ownedRate": {
            "kind": "METHOD", "owner": "demo.OwnedData",
            "name": "getRequiredRate", "access": 9, "static": True,
            "return_type": "long", "parameters": ["demo.World"],
        },
    }
    result = plan_runtime_value(
        NoInference(), behavior=behavior(runtime_state_reads=["required_rate"]),
        source_name="required_rate",
        callback_params=[{"name": "world", "type": "demo.World"}],
        symbols=symbols, strict_source=True, required_java_type="long")
    assert result["expression"] == "demo.OwnedData.getRequiredRate(world)"
    assert result["java_type"] == "long"
    assert result["provenance"] == "checked_materialized_static_member_unverified"

    # A source path or a guessed class name is not itself a verified owner.
    unverified = dict(symbols)
    unverified["demo.OwnedData"] = {
        "kind": "CLASS", "owner": "demo.OwnedData"}
    with pytest.raises(RuntimeSourceWorkRequired):
        plan_runtime_value(
            NoInference(),
            behavior=behavior(runtime_state_reads=["required_rate"]),
            source_name="required_rate",
            callback_params=[{"name": "world", "type": "demo.World"}],
            symbols=unverified, strict_source=True, required_java_type="long")


def test_ambiguous_cross_module_getters_become_pending_source_work():
    from minecraft_mod_ai.runtime_source_graph import unique_inspected_runtime_read
    symbols = {
        "demo.World": {"kind": "CLASS", "owner": "demo.World"},
    }
    for owner in ("demo.First", "demo.Second"):
        symbols[owner] = {
            "kind": "CLASS", "owner": owner,
            "provenance": "materialized_source",
            "source_path": "src/main/java/" + owner.replace(".", "/") + ".java",
            "source_hash": "b" * 64,
        }
        symbols[owner + "#getConfiguredValue"] = {
            "kind": "METHOD", "owner": owner,
            "name": "getConfiguredValue", "access": 9, "static": True,
            "parameters": [], "return_type": "long",
        }
    assert unique_inspected_runtime_read(
        "configured_value", [], symbols, required_java_type="long") is None
    with pytest.raises(RuntimeSourceWorkRequired):
        plan_runtime_value(
            NoInference(), behavior=behavior(runtime_state_reads=["configured_value"]),
            source_name="configured_value", callback_params=[],
            symbols=symbols, strict_source=True, required_java_type="long")



def test_repair_cannot_exchange_one_verified_static_owner_for_another():
    from minecraft_mod_ai.source_runtime_values import plan_runtime_value
    b = behavior(runtime_state_reads=["required_rate"])
    params = [{"name": "world", "type": "demo.World"}]

    def symbols(owner):
        return {
            "demo.World": {"kind": "CLASS", "owner": "demo.World"},
            owner: {
                "kind": "CLASS", "owner": owner,
                "provenance": "materialized_source",
                "source_path": "src/main/java/" + owner.replace(".", "/") + ".java",
                "source_hash": "a" * 64,
            },
            "rate": {
                "kind": "METHOD", "owner": owner,
                "name": "getRequiredRate", "access": 9, "static": True,
                "return_type": "long", "parameters": ["demo.World"],
            },
        }

    initial = plan_runtime_value(
        NoInference(), behavior=b, source_name="required_rate",
        callback_params=params, symbols=symbols("demo.OldOwner"),
        required_java_type="long", strict_source=True)
    with pytest.raises(ValueError, match="PRODUCER_IDENTITY_DRIFT"):
        plan_runtime_value(
            NoInference(), behavior=b, source_name="required_rate",
            callback_params=params, symbols=symbols("demo.NewOwner"),
            required_java_type="long", strict_source=True, prior_plan=initial)



def test_inspected_materialized_static_getter_compiles_and_runs_in_jvm(tmp_path):
    """Execute the host-lowered producer through a real compiled callback receiver."""
    from test_host_rule_feature import compile_run
    world_type = "net.minecraft.server.level.ServerLevel"
    symbols = {
        world_type: {"kind": "CLASS", "owner": world_type},
        "example.OwnedData": {
            "kind": "CLASS", "owner": "example.OwnedData",
            "provenance": "materialized_source",
            "source_path": "src/main/java/example/OwnedData.java",
            "source_hash": "c" * 64,
        },
        "precompiled": {
            "kind": "METHOD", "owner": "example.OwnedData",
            "name": "getWorldTime", "access": 9, "static": True,
            "return_type": "long", "parameters": [world_type],
        },
    }
    result = plan_runtime_value(
        NoInference(), behavior=behavior(),
        source_name="world_time",
        callback_params=[{"name": "world", "type": world_type}],
        symbols=symbols, required_java_type="long", strict_source=True)
    assert result["expression"] == "example.OwnedData.getWorldTime(world)"
    source = (
        "package example;"
        "public final class Bridge implements net.fabricmc.api.ModInitializer {"
        "public void onInitialize() {}"
        "public long sampled(" + world_type + " world) { return "
        + result["expression"] + "; }"
        "}"
    )
    compile_run(
        tmp_path, source,
        "var world = new ServerLevel(); "
        "world.time = 12L; "
        "check(new Bridge().sampled(world) == 24L); "
        "world.time = 25L; "
        "check(new Bridge().sampled(world) == 50L);",
        extra_sources={
            "example/OwnedData.java": (
                "package example;"
                "public final class OwnedData {"
                "public static long getWorldTime(" + world_type
                + " world) { return world.getGameTime() * 2L; }"
                "}"
            ),
        },
    )
