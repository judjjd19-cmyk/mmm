"""Route genuine producer dependencies to host-owned member units."""
from __future__ import annotations

from minecraft_mod_ai.incremental_java_work_order import host_member_route_for_missing_producers
from minecraft_mod_ai.incremental_java_pipeline import compose_source, load_candidate


def _symbols():
    return {"net.minecraft.server.MinecraftServer": {
        "kind": "CLASS", "owner": "net.minecraft.server.MinecraftServer", "access": 1}}


def test_missing_original_occurrence_routes_to_source_site_compiler():
    graph = host_member_route_for_missing_producers(
        [{"behavior_id": "b1", "trigger": "Custom player input",
          "effects": "Move a block"}],
        {}, _symbols(), [],
    )
    assert graph and any(row["kind"] == "custom_event_source"
                         for row in graph["tasks"])


def test_missing_runtime_observation_is_a_separate_producer_job():
    graph = host_member_route_for_missing_producers(
        [{"behavior_id": "b2", "trigger": "On custom world action",
          "runtime_state_reads": ["server_time"],
          "effects": "Apply a custom condition"}],
        {"server_time": {"binding": "world_state", "observation": "server_time",
                         "semantic_status": "host_classified_unbound_read"}},
        _symbols(), [],
    )
    assert graph and any(row["kind"] == "runtime_producer"
                         for row in graph["tasks"])


def test_host_member_mode_bypasses_incremental_ast_ownership():
    called = []

    def legacy(router, spec, messages, **kwargs):
        context = kwargs["construction_context"]
        assert context["host_direct_feature_source"] is False
        called.append(context["host_source_owned"])
        return "class Generated {}"

    context = {
        "host_direct_feature_source": True, "host_source_owned": True,
        "incremental_state": {"engine": "host_members"},
    }
    result = compose_source(
        None, {}, [], source_context=[], construction_context=context,
        behaviors=[{"behavior_id": "b1"}], legacy_author=legacy,
    )
    assert result == "class Generated {}" and called == [True]
    assert load_candidate({"source": result, "diagnostic": "bad syntax"},
                          context["incremental_state"], True) == {}


def test_structural_stall_switches_authoring_strategy_not_retry_limit(monkeypatch):
    import minecraft_mod_ai.incremental_java_author as author
    from minecraft_mod_ai.incremental_java_pipeline import compose_source

    class StubApi:
        symbols = _symbols()
        bindings = {}

        def callbacks(self):
            return []

    def stalled(_router, _spec, _messages, *, construction_context, behaviors):
        construction_context["incremental_state"]["api"] = StubApi()
        raise RuntimeError(
            "INCREMENTAL_JAVA_NO_SEMANTIC_PROGRESS: model repeatedly called an empty helper"
        )

    monkeypatch.setattr(author, "compose_incremental_feature", stalled)
    visits = []

    def member_source(_router, _spec, _messages, *, construction_context, **kwargs):
        assert construction_context["host_direct_feature_source"] is False
        assert construction_context["host_source_owned"] is True
        assert construction_context["source_owned_work_graph"]["tasks"]
        visits.append("source-member")
        return "host source"

    state = {"program": {"stale": True}, "partial_program": {"stale": True}}
    context = {"host_direct_feature_source": True, "incremental_state": state}
    result = compose_source(
        None, {}, [], source_context=[], construction_context=context,
        behaviors=[{"behavior_id": "b9", "trigger": "Custom world event",
                    "effects": "Update game state"}],
        legacy_author=member_source,
    )
    assert result == "host source"
    assert visits == ["source-member"]
    assert state["engine"] == "host_members"
    assert "program" not in state and "partial_program" not in state
    assert context["host_source_owned"] is True
    assert context["source_owned_work_graph"]["tasks"]


def test_transport_failures_do_not_convert_to_unrelated_reimplementation(monkeypatch):
    import pytest
    import minecraft_mod_ai.incremental_java_author as author
    from minecraft_mod_ai.incremental_java_pipeline import compose_source

    def broken(*args, **kwargs):
        raise RuntimeError("LLAMA_SERVER_DISCONNECTED")

    monkeypatch.setattr(author, "compose_incremental_feature", broken)
    with pytest.raises(RuntimeError, match="LLAMA_SERVER_DISCONNECTED"):
        compose_source(
            None, {}, [], source_context=[],
            construction_context={"host_direct_feature_source": True,
                                  "incremental_state": {}},
            behaviors=[{"behavior_id": "b1"}],
            legacy_author=lambda *_a, **_k: "incorrect fallback",
        )


def test_native_mutation_proof_is_mandatory_for_routed_source_and_replay():
    from minecraft_mod_ai.incremental_java_work_order import native_mutation_receipts_required
    from minecraft_mod_ai.runtime_mutation_author import verify_native_runtime_mutation_coverage
    import pytest

    behaviors = [{"behavior_id": "b1", "runtime_state_writes": ["Player health"]}]
    assert native_mutation_receipts_required(True, behaviors, _symbols())
    assert native_mutation_receipts_required(False, behaviors, {})
    assert not native_mutation_receipts_required(True, behaviors, {})
    with pytest.raises(ValueError, match="NATIVE_MUTATION_PROOF_COVERAGE_MISSING"):
        verify_native_runtime_mutation_coverage(
            "class F { void onInitialize() {} }", behaviors, [],
        )


def test_stale_incremental_ast_candidate_cannot_cross_authoring_engines():
    assert load_candidate(
        {"source": "invalid prior AST source", "diagnostic": "old",
         "program_json": '{"schema":"mmm/incremental-java-v1","members":[]}'},
        {"engine": "host_members"}, True,
    ) == {}


def test_source_platform_records_force_isolated_member_tasks():
    from minecraft_mod_ai.source_platform_member_units import source_platform_units

    binding = [
        {"record_ref": "resources_and_ui.registries[0]",
         "record": {"kind": "registry", "name": "custom_crops"}},
        {"record_ref": "resources_and_ui.registries[1]",
         "record": {"kind": "registry", "name": "custom_recipes"}},
    ]
    units = source_platform_units(binding, side="COMMON")
    assert len(units) == 2
    assert len({unit["name"] for unit in units}) == 2
    assert all(unit["kind"] == "method" for unit in units)
    assert host_member_route_for_missing_producers(
        [{"behavior_id": "b1", "trigger": "Play a known event",
          "effects": "React"}], {}, _symbols(), [], source_platform_records=binding,
    ) is not None


def test_source_platform_unit_cannot_masquerade_as_a_common_server_screen():
    from minecraft_mod_ai.source_platform_member_units import source_platform_units
    import pytest

    with pytest.raises(ValueError, match="SOURCE_PLATFORM_UNIT_SIDE_MISMATCH"):
        source_platform_units([
            {"record_ref": "resources_and_ui.displayed_state[0]",
             "record": {"kind": "ui", "name": "overview"}},
        ], side="COMMON")


def test_platform_helper_sees_own_record_not_unrelated_records():
    from minecraft_mod_ai.first_pass_java_source import _scope_host_implementation_messages
    import json

    rows = [
        {"record_ref": "resources_and_ui.registries[0]",
         "record": {"kind": "registry", "name": "alpha"}},
        {"record_ref": "resources_and_ui.registries[1]",
         "record": {"kind": "registry", "name": "beta"}},
    ]
    payload = {
        "assigned_behaviors": [{"behavior_id": "unrelated"}],
        "inspected_target_api": {"class_members": []},
        "source_platform_records": rows,
        "requirement": "A large unrelated source task",
    }
    scoped = _scope_host_implementation_messages(
        [{"role": "user", "content": json.dumps(payload)}],
        behavior=None, purpose="Wire alpha only",
        platform_record=rows[0],
    )
    task = json.loads(scoped[0]["content"])
    assert task["source_platform_records"] == [rows[0]]
    assert task["assigned_behaviors"] == []
    assert task["requirement"] == "Wire alpha only"


def test_structural_java_repair_can_trigger_new_implementation_strategy():
    from minecraft_mod_ai.incremental_java_pipeline import repair_requires_different_authoring_strategy

    assert repair_requires_different_authoring_strategy(ValueError(
        "JAVA_INCREMENTAL_OPERATION_REPAIR_EXHAUSTED: m4:n7:value"))
    assert repair_requires_different_authoring_strategy(ValueError(
        "JAVA_INCREMENTAL_REPAIR_UNMAPPED_LINE: 122"))
    assert not repair_requires_different_authoring_strategy(RuntimeError(
        "LLAMA_SERVER_DISCONNECTED"))
    assert not repair_requires_different_authoring_strategy(ValueError(
        "cannot find symbol: a normal javac diagnostic"))


def test_source_owned_candidate_persists_strategy_choice_across_restart():
    from minecraft_mod_ai.incremental_java_pipeline import candidate_data, load_candidate
    from minecraft_mod_ai.incremental_java_work_order import build_host_member_source_graph

    rows = [{"behavior_id": "b1", "trigger": "Custom arrival occurs",
             "effects": "Record the arrival"}]
    stored = candidate_data("class Source {}", "javac error", {
        "engine": "host_members",
        "required_runtime_value_producers": {"b1": []},
    })
    assert stored["engine"] == "host_members"
    state = {}
    # An old routing choice is durable, but a candidate without the
    # producer-first graph and receipt is not a resumable Java implementation.
    assert load_candidate(stored, state, True) == {}
    assert state == {"engine": "host_members"}
    graph = build_host_member_source_graph(rows, {}, _symbols(), [])
    assert graph and graph["tasks"]

    # A complete candidate uses the actual host preflight, even when the
    # required producer set is empty; no mock receipt or success override.
    from minecraft_mod_ai.runtime_producer_preflight import preflight_source_runtime_producers
    amended, preflight = preflight_source_runtime_producers(
        None, behaviors=rows, selected_events={}, symbols=_symbols(),
        runtime_bindings={}, source_records=[], verified_state_access=(),
        inspected_planner=None, source_work_graph=graph, incremental_state={},
    )
    stored = candidate_data("class Source {}", "javac error", {
        "engine": "host_members",
        "required_runtime_value_producers": {"b1": []},
        "runtime_value_source_work_graph": amended,
        "runtime_value_producer_plans": preflight["plans"],
        "runtime_producer_preflight": preflight["graph"],
    }, source_owned_graph=graph)
    assert load_candidate(stored, state, True, source_owned_expected=True,
                          require_original_graph=True)["source"] == "class Source {}"
    assert state["original_source_work_graph"] == graph
    missing_graph = {key: value for key, value in stored.items()
                     if key != "original_source_work_graph_json"}
    assert load_candidate(missing_graph, {}, True, require_original_graph=True) == {}
    assert state["engine"] == "host_members"
    assert state["required_runtime_value_producers"] == {"b1": []}
    assert state["runtime_producer_preflight"] == preflight["graph"]

    import pytest
    import json
    before = dict(state)
    forged = {**stored, "runtime_value_manifest_json": json.dumps({"b1": ["missing"]})}
    with pytest.raises(ValueError, match="MANIFEST_COVERAGE_DRIFT"):
        load_candidate(forged, state, True, source_owned_expected=True)
    assert state == before


def test_source_records_do_not_disappear_when_inspected_api_inventory_is_empty():
    """A missing symbol index is not proof that a new source owner is impossible."""
    binding = [{"record_ref": "resources_and_ui.data_resources[0]",
                "record": {"kind": "arbitrary", "purpose": "Implement a source owner"}}]
    behavior = [{"behavior_id": "b1", "trigger": "A new action",
                 "effects": "Apply the source-owned behavior"}]
    route = host_member_route_for_missing_producers(
        behavior, {}, {}, [], source_platform_records=binding)
    assert route is not None and route["tasks"]
    assert host_member_route_for_missing_producers(behavior, {}, {}, []) is None
    from minecraft_mod_ai.incremental_java_work_order import build_host_member_source_graph
    replay = build_host_member_source_graph(
        behavior, {}, {}, [], source_platform_records=binding)
    assert replay == route


def test_direct_feature_source_platform_units_are_always_host_owned():
    from minecraft_mod_ai.source_platform_member_units import source_platform_units
    rows = [{"record_ref": "resources_and_ui.data_resources[0]",
             "record": {"kind": "任意の形式", "purpose": "Store real data"}}]
    # The registered source unit contract does not depend on whether the
    # request-feature implementation uses direct or host-member compilation.
    units = source_platform_units(rows, side="COMMON")
    assert len(units) == 1
    assert units[0]["source_platform_record_ref"] == rows[0]["record_ref"]


def test_empty_symbol_index_retains_world_mutation_and_observer_duties():
    """Source records must never cause missing gameplay data to be dropped."""
    binding = [{"record_ref": "resources_and_ui.registries[0]",
                "record": {"kind": "custom", "purpose": "new server data holder"}}]
    behaviors = [{"behavior_id": "b1", "trigger": "new source event",
                  "runtime_state_reads": ["world_physics"],
                  "runtime_state_writes": ["authoritative_field"],
                  "effects": "Change the world"}]
    graph = host_member_route_for_missing_producers(
        behaviors, {"world_physics": {"binding": "world_state"}},
        {}, [], source_platform_records=binding)
    kinds = {r["kind"] for r in graph["tasks"]}
    assert {"runtime_producer", "runtime_mutation", "custom_event_source"} <= kinds
    assert any(r["name"] == "world_physics"
               for r in graph["tasks"] if r["kind"] == "runtime_producer")
    assert any(r["name"] == "authoritative_field"
               for r in graph["tasks"] if r["kind"] == "runtime_mutation")
    from minecraft_mod_ai.incremental_java_work_order import build_host_member_source_graph
    replay = build_host_member_source_graph(
        behaviors, {"world_physics": {"binding": "world_state"}},
        {}, [], source_platform_records=binding)
    assert replay == graph


def test_source_platform_contract_is_engine_independent_and_not_optional():
    from minecraft_mod_ai.source_platform_member_units import required_source_platform_units
    import json
    records = [{"record_ref": "resources_and_ui.data_resources[0]",
                "record": {"kind": "任意", "purpose": "any real source hookup"}}]
    spec = {"side": "COMMON", "bindings": {
        "request_feature_entrypoint": "example.NewFeature",
        "source_platform_records_json": json.dumps(records),
    }}
    required = required_source_platform_units(spec, host_mode=True)
    assert len(required) == 1
    assert required[0]["source_platform_record_ref"] == records[0]["record_ref"]
    assert required_source_platform_units(spec, host_mode=False) == []
    assert required_source_platform_units(
        {**spec, "bindings": {"request_feature_entrypoint": "example.NewFeature"}},
        host_mode=True) == []


def test_source_data_candidate_replay_preserves_exact_host_producer_receipts():
    import json
    import pytest
    from minecraft_mod_ai.incremental_java_pipeline import candidate_data, load_candidate

    import hashlib
    from minecraft_mod_ai.source_platform_member_units import source_platform_units
    from minecraft_mod_ai.source_platform_data_compiler import (
        materialize_source_data, source_data_support_members,
    )
    ref = "resources_and_ui.data_resources[9]"
    value = ["x"]
    records = [{"record_ref": ref, "record": {
        "kind": "configuration", "purpose": "Provide approved data",
        "source_requirement_id": "r", "source_value": value,
        "source_value_origin": "accepted_design_value",
        "source_value_sha256": hashlib.sha256(json.dumps(
            value, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest(),
    }}]
    spec = {"side": "COMMON", "bindings": {"request_feature_entrypoint": True,
            "class_name": "GenericOwner", "source_platform_records_json": json.dumps(records)}}
    unit = source_platform_units(records, side="COMMON")[0]
    receipt = materialize_source_data(None, unit, original_requirement="")
    source = "class GenericOwner { " + receipt["member_source"] + "\n".join(source_data_support_members()) + "}"
    state = {"engine": "host_members", "required_runtime_value_producers": {},
             "source_platform_data_receipts": [receipt]}
    saved = candidate_data(source, "java diagnostic", state)
    restored = {}
    assert load_candidate(saved, restored, True, spec=spec)["source"] == source
    assert restored["source_platform_data_receipts"] == [receipt]
    assert load_candidate(saved, {}, True) == {}
    stale = {key: value for key, value in saved.items()
             if key != "source_platform_data_receipts_json"}
    assert load_candidate(stale, {}, True, spec=spec) == {}
    modified = {**saved, "source": source.replace('"x"', '"other"')}
    with pytest.raises(ValueError, match="SOURCE_DATA_CANDIDATE_RECEIPT_UNVERIFIED"):
        load_candidate(modified, {}, True, spec=spec)
    # Even if both Java bytes and the receipt are changed together, the
    # original approved source value remains the authority.
    forged_receipt = {k: v.replace('"x"', '"other"') if isinstance(v, str) else v
                      for k, v in receipt.items()}
    forged = {**modified, "source_platform_data_receipts_json": json.dumps([forged_receipt])}
    with pytest.raises(ValueError, match="SOURCE_DATA_CANDIDATE_RECEIPT_UNVERIFIED"):
        load_candidate(forged, {}, True, spec=spec)


def test_source_owned_candidate_never_replays_without_work_graph_and_preflight():
    from minecraft_mod_ai.incremental_java_pipeline import (
        candidate_data, load_candidate,
    )
    state = {"engine": "host_members",
             "required_runtime_value_producers": {"one": []}}
    pending = candidate_data("class JavaOwner {}", "compile diagnostic", state)
    restored = {}
    assert load_candidate(
        pending, restored, True, source_owned_expected=True,
    ) == {}
    assert restored.get("required_runtime_value_producers") is None
    assert restored.get("engine") == "host_members"
    altered = dict(pending)
    altered["runtime_producer_preflight_json"] = "{}"
    assert load_candidate(
        altered, {}, True, source_owned_expected=True,
    ) == {}


def test_rejected_candidate_never_leaks_partial_receipts_into_reauthoring():
    import pytest
    from minecraft_mod_ai.incremental_java_pipeline import candidate_data
    saved = candidate_data("class Source {}", "javac diagnostic", {
        "engine": "host_members",
        "source_runtime_reuse_bindings": {"old": {"value": "unverified"}},
        "source_storage_plans": {},
    })
    state = {"engine": "host_members", "independent": 17,
             "runtime_value_producer_plans": {"stale": {"value": {}}},
             "source_runtime_reuse_bindings": {"stale": {}}}
    assert load_candidate(saved, state, True) == {}
    assert state == {"engine": "host_members", "independent": 17}
    invalid = {**saved, "source_storage_plans_json": "[]"}
    before = dict(state)
    with pytest.raises(ValueError, match="SOURCE_STORAGE_CANDIDATE_MANIFEST_INVALID"):
        load_candidate(invalid, state, True)
    assert state == before
    assert load_candidate({"source": "class Old {}", "diagnostic": "bad"}, state, True,
                          source_owned_expected=True) == {}
    assert state == before


def test_candidate_cannot_omit_required_data_receipt_by_deleting_source_marker():
    import hashlib
    import json
    from minecraft_mod_ai.incremental_java_pipeline import candidate_data
    value = {"fixed": True}
    row = {"record_ref": "resources_and_ui.data_resources[0]",
           "record": {"kind": "data", "purpose": "Fixed data",
                      "source_requirement_id": "r", "source_value": value,
                      "source_value_origin": "accepted_design_value",
                      "source_value_sha256": hashlib.sha256(json.dumps(value,
                          ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()).hexdigest()}}
    spec = {"side": "COMMON", "bindings": {"request_feature_entrypoint": True,
            "class_name": "Owner", "source_platform_records_json": json.dumps([row])}}
    pending = candidate_data("class Owner {}", "compile error", {
        "engine": "host_members", "required_runtime_value_producers": {}})
    state = {}
    assert load_candidate(pending, state, True, spec=spec) == {}
    assert state == {"engine": "host_members"}


def test_native_candidate_resumes_only_with_its_exact_mutation_receipt():
    import hashlib
    from minecraft_mod_ai.incremental_java_pipeline import candidate_data
    behavior = [{"behavior_id": "b", "runtime_state_writes": ["value"]}]
    handler = "applyBehavior" + hashlib.sha256(b"b").hexdigest()[:20]
    source = "class Owner { void " + handler + "(Target target) { target.setValue(1); } }"
    receipt = [{"behavior_id": "b", "state_name": "value",
                "verified_signature": "Target#setValue(int)", "statement": "target.setValue(1);"}]
    pending = candidate_data(source, "compiler error elsewhere", {
        "engine": "host_members", "required_runtime_value_producers": {}},
        native_receipts=receipt)
    state = {}
    assert load_candidate(pending, state, True, native_behaviors=behavior) == pending
    assert state["native_mutation_receipts"] == receipt
    missing = {key: value for key, value in pending.items()
               if key != "native_mutation_receipts_json"}
    assert load_candidate(missing, state, True, native_behaviors=behavior) == {}
    assert "native_mutation_receipts" not in state
    invalid = dict(pending, source=source.replace("target.setValue(1);", "target.getValue();"))
    assert load_candidate(invalid, state, True, native_behaviors=behavior) == {}
    assert "native_mutation_receipts" not in state
