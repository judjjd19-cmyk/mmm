"""Selected callback/source preflight runs *all* producers before Java bodies.

The tests model unrelated, source-neutral requirements; producer execution
is mocked at the exact existing planner boundary (not by an error-message
whitelist or a fake successful Java build).
"""
from types import SimpleNamespace
import pytest

from minecraft_mod_ai.runtime_producer_preflight import (
    preflight_source_runtime_producers, require_preflight_source,
)
from minecraft_mod_ai.feature_source_work_graph import build_source_work_graph
from minecraft_mod_ai.runtime_source_graph import RuntimeSourceWorkRequired, pending_runtime_source_work


def _behavior(owner="one", source="weather_policy"):
    return {
        "behavior_id": owner, "requirement_id": "req-shared",
        "source_quote": "Provide weather policy and another source-owned resource.",
        "intent": "Read original value", "effects": "Display a value",
        "trigger": "On a verified event",
        "runtime_state_reads": [source], "runtime_state_writes": [],
    }


def _event(owner="one"):
    return {
        "event_id": "inspected:" + owner,
        "parameters": [], "return_type": "void",
    }


def _graph(behaviors, events):
    return build_source_work_graph(
        behaviors, producer_obligations=[], inspected_hooks=list(events.values()),
    )


def _call(monkeypatch, behaviors, *, records=(), router=None,
          producer=None, events=None, state=None):
    from minecraft_mod_ai import host_source_callback_values
    from minecraft_mod_ai import source_runtime_values
    from minecraft_mod_ai import first_pass_java_declarations

    if events is None:
        events = {b["behavior_id"]: _event(b["behavior_id"])
                  for b in behaviors}
    monkeypatch.setattr(
        first_pass_java_declarations, "callback_parameter_metadata",
        lambda event: [{"name": "world", "type": "example.World"}],
    )
    monkeypatch.setattr(
        host_source_callback_values, "partition_callback_runtime_reads",
        lambda planner, callback, behavior, params, bindings:
            ([], list(behavior["runtime_state_reads"])),
    )
    if producer is not None:
        monkeypatch.setattr(source_runtime_values, "plan_runtime_value", producer)
    state = {} if state is None else state
    return preflight_source_runtime_producers(
        router or object(), behaviors=behaviors, selected_events=events,
        symbols={}, runtime_bindings={}, source_records=list(records),
        verified_state_access=(), inspected_planner=object(),
        source_work_graph=_graph(behaviors, events), incremental_state=state,
    )


def test_two_sources_produced_before_any_consumer_and_all_edges_preserved(monkeypatch):
    inputs = [_behavior("a", "configured_policy"), _behavior("b", "local_weather")]
    calls = []
    def author(router, *, behavior, source_name, **kwargs):
        calls.append((behavior["behavior_id"], source_name))
        return {
            "java_type": "java.util.Map", "expression": "java.util.Map.of()",
            "provenance": "host_authored_design_data_unverified",
            "runtime_verified": False,
        }
    state = {}
    graph, result = _call(monkeypatch, inputs, producer=author, state=state)
    assert calls == [("a", "configured_policy"), ("b", "local_weather")]
    assert len(result["graph"]["jobs"]) == 2
    assert len(result["graph"]["consumer_edges"]) == 2
    assert all(row["status"] == "expression_authored_unverified"
               for row in state["runtime_producer_preflight"]["jobs"])
    assert all(row["runtime_verified"] is False for row in result["graph"]["jobs"])
    for owner, value in calls:
        assert require_preflight_source(result, owner, value)["java_type"] == "java.util.Map"
    assert len([x for x in graph["tasks"] if x["kind"] == "runtime_producer"]) == 2


def test_unresolved_source_preserves_complete_graph_without_fake_receipt(monkeypatch):
    inputs = [_behavior("a", "unavailable"), _behavior("b", "next")]
    def author(router, *, behavior, source_name, **kwargs):
        raise RuntimeSourceWorkRequired(pending_runtime_source_work(
            behavior, source_name, required_java_type=None,
            binding=None, inspected_callback=[], source_record_refs=[],
        ))
    state = {}
    with pytest.raises(RuntimeSourceWorkRequired) as caught:
        _call(monkeypatch, inputs, producer=author, state=state)
    pending = state["runtime_producer_preflight"]
    assert len(pending["jobs"]) == 2
    assert pending["jobs"][0]["status"] == "blocked"
    assert pending["jobs"][1]["status"] == "blocked"
    assert caught.value.graph["producer_preflight"] == pending
    assert len(state["pending_runtime_source_work"]) == 2
    assert len(caught.value.graph["blocked_producer_work"]) == 2


def test_shared_source_type_conflict_rejected_with_full_pending_plan(monkeypatch):
    inputs = [_behavior("a", "configured_policy"), _behavior("b", "configured_policy")]
    def author(router, *, behavior, source_name, **kwargs):
        return {
            "java_type": "java.util.Map" if behavior["behavior_id"] == "a"
                          else "java.lang.String",
            "expression": "example.source()", "provenance": "checked",
        }
    state = {}
    with pytest.raises(ValueError, match="SHARED_SOURCE_ABI_CONFLICT"):
        _call(monkeypatch, inputs, producer=author, state=state)
    assert state["runtime_producer_preflight"]["jobs"][1]["status"] == "blocked"


def test_missing_consumer_producer_never_succeeds():
    with pytest.raises(ValueError, match="CONSUMER_WITHOUT_PRODUCER"):
        require_preflight_source({"plans": {"abc": {}}}, "abc", "unbound")


def test_unbound_selected_callback_fails_before_any_model_work(monkeypatch):
    seen = []
    def author(*args, **kwargs):
        seen.append(True)
        raise AssertionError("model must not be called")
    with pytest.raises(ValueError, match="CALLBACK_MISSING"):
        _call(monkeypatch, [_behavior("x")], events={}, producer=author)
    assert seen == []


def test_preflight_input_digest_changes_when_original_requirement_changes(monkeypatch):
    def author(router, *, behavior, source_name, **kwargs):
        return {"expression": "1L", "java_type": "long",
                "provenance": "checked_callback_member_type_unverified"}
    initial = [_behavior()]
    _, a = _call(monkeypatch, initial, producer=author)
    altered = [{**initial[0], "source_quote": "Different original request."}]
    _, b = _call(monkeypatch, altered, producer=author)
    assert a["graph"]["original_source_sha256"] != b["graph"]["original_source_sha256"]
    assert a["graph"]["input_sha256"] != b["graph"]["input_sha256"]


def test_sources_declared_as_resource_aliases_cannot_be_silently_duplicated(monkeypatch):
    from minecraft_mod_ai import runtime_source_authority
    monkeypatch.setattr(
        runtime_source_authority, "resolve_owned_design_data_resource",
        lambda _behavior, _name, _binding, source_records:
            source_records[0],
    )
    inputs = [_behavior("one", "phase_registry"),
              _behavior("two", "phase_calendar_registry")]
    source = [{
        "record_ref": "resources_and_ui.data_resources[4]",
        "record": {
            "source_requirement_id": "req-shared",
            "kind": "registry", "purpose": "Phase calendar registry",
        },
    }]
    with pytest.raises(ValueError, match="CANONICAL_NAME_CONFLICT"):
        _call(monkeypatch, inputs, records=source)


def test_shared_producer_abi_is_reused_before_model_authors_second_value(monkeypatch):
    required = []
    def author(router, *, behavior, required_java_type=None, **kwargs):
        required.append(required_java_type)
        return {"expression": "example.source()", "java_type": "java.util.Map",
                "provenance": "host_composed_inspected_source_unverified"}
    _call(monkeypatch, [_behavior("x", "common"), _behavior("y", "common")],
          producer=author)
    assert required == [None, "java.util.Map"]


def test_preflight_replay_detects_source_and_consumer_drift(monkeypatch):
    from copy import deepcopy
    from minecraft_mod_ai.runtime_producer_preflight import verify_producer_preflight
    def author(router, *, behavior, source_name, **kwargs):
        return {"expression": "world.readValue()", "java_type": "long",
                "provenance": "host_composed_inspected_source_unverified"}
    _, result = _call(monkeypatch, [_behavior("alpha", "value")],
                      producer=author)
    graph, plans = result["graph"], result["plans"]
    verify_producer_preflight(graph, plans)
    forged = deepcopy(graph)
    forged["jobs"][0]["java_type"] = "boolean"
    with pytest.raises(ValueError, match="PRODUCER_PLAN_DRIFT"):
        verify_producer_preflight(forged, plans)
    forged = deepcopy(graph)
    forged["consumer_edges"] = []
    with pytest.raises(ValueError, match="CONSUMER_EDGE_DRIFT"):
        verify_producer_preflight(forged, plans)
    forged = deepcopy(graph)
    forged["source_records_sha256"] = "not-original"
    with pytest.raises(ValueError, match="SOURCE_IDENTITY_DRIFT"):
        verify_producer_preflight(forged, plans)


def test_compiler_candidate_replay_requires_complete_preflight_and_matching_plans(monkeypatch):
    from minecraft_mod_ai.incremental_java_pipeline import (
        candidate_data, load_candidate,
    )
    def author(router, *, behavior, source_name, **kwargs):
        return {"expression": "world.read()", "java_type": "long",
                "provenance": "host_composed_inspected_source_unverified"}
    _, produced = _call(monkeypatch, [_behavior("one", "value")],
                        producer=author)
    work = build_source_work_graph(
        [_behavior("one", "value")], producer_obligations=[],
        inspected_hooks=[_event("one")],
    )
    state = {
        "engine": "host_members",
        "required_runtime_value_producers": {"one": ["value"]},
        "runtime_value_source_work_graph": work,
        "runtime_value_producer_plans": produced["plans"],
        "runtime_producer_preflight": produced["graph"],
    }
    candidate = candidate_data("class F {}", "javac diagnostic", state)
    resumed = {}
    assert load_candidate(candidate, resumed, True)["source"] == "class F {}"
    assert resumed["runtime_producer_preflight"] == produced["graph"]
    assert resumed["runtime_value_producer_plans"] == produced["plans"]
    legacy = {k: v for k, v in candidate.items()
              if k != "runtime_producer_preflight_json"}
    stale = {}
    assert load_candidate(legacy, stale, True) == {}
    assert "runtime_value_producer_plans" not in stale
    assert "required_runtime_value_producers" not in stale
    assert stale["engine"] == "host_members"


def test_javac_candidate_cannot_drop_producer_after_preflight(monkeypatch):
    import json
    from minecraft_mod_ai.incremental_java_pipeline import (
        candidate_data, load_candidate,
    )
    def author(router, *, behavior, source_name, **kwargs):
        return {"expression": "world.read()", "java_type": "long",
                "provenance": "host_composed_inspected_source_unverified"}
    _, produced = _call(monkeypatch, [_behavior("one", "value")],
                        producer=author)
    state = {
        "engine": "host_members",
        "required_runtime_value_producers": {"one": ["value"]},
        "runtime_value_source_work_graph": build_source_work_graph(
            [_behavior("one", "value")], producer_obligations=[],
            inspected_hooks=[_event("one")],
        ),
        "runtime_value_producer_plans": produced["plans"],
        "runtime_producer_preflight": produced["graph"],
    }
    candidate = candidate_data("class F {}", "javac diagnostic", state)
    altered = {**candidate, "runtime_value_producer_plans_json": json.dumps(
        {"one": {}}
    )}
    with pytest.raises(ValueError, match="PRODUCER_PLAN_DRIFT"):
        load_candidate(altered, {}, True)


def test_original_owner_precedence_between_explicit_and_inferred_records():
    from minecraft_mod_ai.runtime_source_authority import (
        explicitly_owned_design_data, resolve_owned_design_data_resource,
    )
    behavior = _behavior("alpha", "season_registry")
    behavior["source_quote"] = "Configure a static seasonal registry"
    explicit = {
        "record_ref": "resources_and_ui.data_resources[1]",
        "record": {
            "kind": "registry", "source_requirement_id": "req-shared",
            "source_value_name": "season_registry",
            "purpose": "Exact seasonal source",
        },
    }
    inferred = {
        "record_ref": "resources_and_ui.data_resources[2]",
        "record": {
            "kind": "registry", "source_requirement_id": "req-shared",
            "purpose": "season registry",
        },
    }
    records = [explicit, inferred]
    assert explicitly_owned_design_data(
        behavior, "season_registry", None, records,
    )
    assert resolve_owned_design_data_resource(
        behavior, "season_registry", None, records,
    )["record_ref"] == explicit["record_ref"]
    assert resolve_owned_design_data_resource(
        behavior, "season_registry", None, [inferred, inferred],
    ) is None


def test_producer_progress_checkpoint_persists_failure_and_resumes_receipted_work(
        monkeypatch, tmp_path):
    from minecraft_mod_ai.runtime_producer_preflight import (
        preflight_source_runtime_producers,
    )
    from minecraft_mod_ai.construction_direct_writer import _read_checkpoint
    from minecraft_mod_ai import first_pass_java_declarations
    from minecraft_mod_ai import host_source_callback_values
    from minecraft_mod_ai import source_runtime_values
    monkeypatch.setattr(first_pass_java_declarations,
                        "callback_parameter_metadata",
                        lambda event: [{"name": "world", "type": "example.World"}])
    monkeypatch.setattr(
        host_source_callback_values, "partition_callback_runtime_reads",
        lambda *_: ([], ["first", "second"]),
    )
    behaviors = [{
        **_behavior("one", "first"),
        "runtime_state_reads": ["first", "second"],
    }]
    callbacks = {"one": _event("one")}
    graph = _graph(behaviors, callbacks)
    path = str(tmp_path / "source-preflight.json")
    attempts = []
    def author(router, *, behavior, source_name, prior_plan=None, **kwargs):
        attempts.append((source_name, prior_plan is not None))
        if source_name == "second" and len([
                x for x in attempts if x[0] == "second"]) == 1:
            raise RuntimeSourceWorkRequired(pending_runtime_source_work(
                behavior, source_name, required_java_type=None,
                binding=None, inspected_callback=[], source_record_refs=[],
            ))
        if prior_plan is not None:
            return prior_plan
        return {
            "name": source_runtime_values.runtime_value_method(
                behavior["behavior_id"], source_name,
            ),
            "source_name": source_name,
            "java_type": "java.util.Map",
            "expression": "java.util.Map.of()",
            "source_work_receipt": {"schema": "tested-external-receipt"},
            "provenance": "host_composed_inspected_source_unverified",
        }
    monkeypatch.setattr(source_runtime_values, "plan_runtime_value", author)
    kwargs = dict(
        router=object(), behaviors=behaviors, selected_events=callbacks,
        symbols={}, runtime_bindings={}, source_records=[],
        verified_state_access=[], inspected_planner=object(),
        source_work_graph=graph, checkpoint_path=path,
        checkpoint_identity="source-work-identity",
    )
    with pytest.raises(RuntimeSourceWorkRequired):
        preflight_source_runtime_producers(
            **kwargs, incremental_state={},
        )
    saved = _read_checkpoint(
        tmp_path / "source-preflight.json", "source-work-identity")
    assert "snapshot_json" in saved
    snapshot = __import__("json").loads(saved["snapshot_json"])
    assert snapshot["graph"]["jobs"][0]["status"] == "expression_authored_unverified"
    assert snapshot["graph"]["jobs"][1]["status"] == "blocked"
    _, done = preflight_source_runtime_producers(
        **kwargs, incremental_state={},
    )
    assert attempts == [
        ("first", False), ("second", False),
        ("first", True), ("second", False),
    ]
    assert len(done["plans"]["one"]) == 2


def test_cyclic_schedule_clock_is_a_preflight_producer_dependency(monkeypatch):
    from minecraft_mod_ai import first_pass_java_declarations
    from minecraft_mod_ai import host_source_callback_values
    from minecraft_mod_ai import source_runtime_values
    from minecraft_mod_ai import runtime_source_graph
    from minecraft_mod_ai.host_clock_schedule import CLOCK_SCHEDULE_CONTRACT
    monkeypatch.setattr(
        first_pass_java_declarations, "callback_parameter_metadata",
        lambda event: [{"name": "world", "type": "example.World"}],
    )
    monkeypatch.setattr(
        host_source_callback_values, "partition_callback_runtime_reads",
        lambda *_: ([], ["cycle_policy"]),
    )
    monkeypatch.setattr(
        source_runtime_values, "plan_runtime_value",
        lambda *args, **kwargs: {
            "java_type": "java.util.Map", "expression": "java.util.Map.of()",
            "source_contract": CLOCK_SCHEDULE_CONTRACT,
            "provenance": "host_authored_design_data_unverified",
        },
    )
    monkeypatch.setattr(
        runtime_source_graph, "unique_inspected_runtime_read",
        lambda *args, **kwargs: {
            "java_type": "long", "expression": "world.getGameTime()",
            "source_symbol_ref": "inspected:game-time",
            "source_symbol_refs": ["inspected:game-time"],
        },
    )
    _, done = _call(monkeypatch, [_behavior("one", "cycle_policy")])
    assert done["graph"]["derived_clock_jobs"]
    assert done["derived_clock_plans"]["one"]["java_type"] == "long"
    from minecraft_mod_ai.runtime_producer_preflight import verify_producer_preflight
    verify_producer_preflight(
        done["graph"], done["plans"],
        derived_plans={"one": {
            "__mmmSampledClock": done["derived_clock_plans"]["one"],
        }},
    )


def test_shared_readonly_value_receipts_cannot_differ_across_behaviors(monkeypatch):
    from minecraft_mod_ai import runtime_source_authority
    monkeypatch.setattr(
        runtime_source_authority, "resolve_owned_design_data_resource",
        lambda _behavior, _name, _binding, records: records[0],
    )
    records = [{
        "record_ref": "resources_and_ui.data_resources[0]",
        "record": {"source_requirement_id": "req-shared",
                   "kind": "registry", "purpose": "shared policy"},
    }]
    def author(_router, *, behavior, source_name, **kwargs):
        data = ("first-record" if behavior["behavior_id"] == "one"
                else "conflicting-record")
        return {
            "java_type": "java.util.Map", "expression": "java.util.Map.of()",
            "provenance": "host_authored_design_data_unverified",
            "design_source_receipt": {"source_value_sha256": data},
        }
    state = {}
    with pytest.raises(ValueError, match="SHARED_SOURCE_VALUE_CONFLICT"):
        _call(
            monkeypatch,
            [_behavior("one", "shared_policy"),
             _behavior("two", "shared_policy")],
            records=records, producer=author, state=state,
        )
    assert state["runtime_producer_preflight"]["jobs"][1]["status"] == "blocked"


def test_clock_dependency_cannot_be_removed_from_accepted_graph(monkeypatch):
    from copy import deepcopy
    from minecraft_mod_ai import source_runtime_values
    from minecraft_mod_ai import runtime_source_graph
    from minecraft_mod_ai.host_clock_schedule import CLOCK_SCHEDULE_CONTRACT
    from minecraft_mod_ai.runtime_producer_preflight import verify_producer_preflight
    monkeypatch.setattr(
        source_runtime_values, "plan_runtime_value",
        lambda *args, **kwargs: {
            "java_type": "java.util.Map",
            "expression": "java.util.Map.of()",
            "provenance": "host_authored_design_data_unverified",
            "source_contract": CLOCK_SCHEDULE_CONTRACT,
        },
    )
    monkeypatch.setattr(
        runtime_source_graph, "unique_inspected_runtime_read",
        lambda *args, **kwargs: {
            "java_type": "long", "expression": "world.getGameTime()",
            "source_symbol_ref": "game-time",
        },
    )
    _, result = _call(monkeypatch, [_behavior("one", "cycle_policy")])
    derived = {"one": {"__mmmSampledClock": result[
        "derived_clock_plans"]["one"]}}
    graph = deepcopy(result["graph"])
    graph["derived_clock_jobs"] = []
    with pytest.raises(ValueError, match="DERIVED_CLOCK_COVERAGE_MISSING"):
        verify_producer_preflight(graph, result["plans"],
                                  derived_plans=derived)
    graph = deepcopy(result["graph"])
    graph["derived_clock_jobs"][0]["expression_sha256"] = "bad"
    with pytest.raises(ValueError, match="DERIVED_CLOCK_PLAN_DRIFT"):
        verify_producer_preflight(graph, result["plans"],
                                  derived_plans=derived)


def test_restarted_preflight_reuses_receipted_clock_but_not_unfinished_work(
        monkeypatch, tmp_path):
    """A later missing producer must not repeat the earlier inspected clock."""
    from minecraft_mod_ai import (
        first_pass_java_declarations, host_source_callback_values,
        runtime_source_graph, source_runtime_values,
    )
    from minecraft_mod_ai.host_clock_schedule import CLOCK_SCHEDULE_CONTRACT
    from minecraft_mod_ai.runtime_producer_preflight import (
        preflight_source_runtime_producers, verify_producer_preflight,
    )

    monkeypatch.setattr(
        first_pass_java_declarations, "callback_parameter_metadata",
        lambda event: [{"name": "world", "type": "example.World"}],
    )
    monkeypatch.setattr(
        host_source_callback_values, "partition_callback_runtime_reads",
        lambda _planner, _callback, behavior, _params, _bindings:
            ([], list(behavior["runtime_state_reads"])),
    )
    authors = []
    def author(router, *, behavior, source_name, prior_plan=None, **kwargs):
        authors.append((behavior["behavior_id"], prior_plan is not None))
        if prior_plan is not None:
            return dict(prior_plan)
        if behavior["behavior_id"] == "beta" and sum(
                owner == "beta" for owner, _ in authors) == 1:
            raise RuntimeSourceWorkRequired(pending_runtime_source_work(
                behavior, source_name, required_java_type=None,
                binding=None, inspected_callback=[], source_record_refs=[],
            ))
        return {
            "java_type": "java.util.Map",
            "expression": "java.util.Map.of()",
            "source_contract": (
                CLOCK_SCHEDULE_CONTRACT if behavior["behavior_id"] == "alpha"
                else "ordinary"),
            "source_work_receipt": {"schema": "test-receipt"},
            "provenance": "host_authored_design_data_unverified",
        }
    monkeypatch.setattr(source_runtime_values, "plan_runtime_value", author)
    clock_inspections = []
    def inspect_clock(name, params, symbols, java_type):
        clock_inspections.append((name, java_type))
        return {
            "java_type": "long", "expression": "world.getGameTime()",
            "source_symbol_ref": "inspected:clock",
        }
    monkeypatch.setattr(
        runtime_source_graph, "unique_inspected_runtime_read", inspect_clock,
    )
    behaviors = [_behavior("alpha", "cycle_policy"), _behavior("beta", "later_value")]
    events = {row["behavior_id"]: _event(row["behavior_id"]) for row in behaviors}
    path = str(tmp_path / "producer-clock.json")
    kwargs = dict(
        router=object(), behaviors=behaviors, selected_events=events,
        symbols={"example.World#getGameTime": {"kind": "METHOD"}},
        runtime_bindings={}, source_records=[], verified_state_access=[],
        inspected_planner=object(), source_work_graph=_graph(behaviors, events),
        checkpoint_path=path, checkpoint_identity="stable-producer-restart",
    )
    with pytest.raises(RuntimeSourceWorkRequired):
        preflight_source_runtime_producers(**kwargs, incremental_state={})
    assert clock_inspections == [("game_time", "long")]
    _, completed = preflight_source_runtime_producers(
        **kwargs, incremental_state={},
    )
    assert clock_inspections == [("game_time", "long")]
    assert authors == [
        ("alpha", False), ("beta", False),
        ("alpha", True), ("beta", False),
    ]
    verify_producer_preflight(
        completed["graph"], completed["plans"],
        derived_plans={"alpha": {
            "__mmmSampledClock": completed["derived_clock_plans"]["alpha"],
        }},
    )

    # Same checkpoint name is not authority after the inspected symbol
    # catalogue changes: the clock must be inspected again.
    altered = {**kwargs, "symbols": {
        "example.World#getGameTime": {"kind": "METHOD", "signature": "()J"},
    }}
    preflight_source_runtime_producers(**altered, incremental_state={})
    assert clock_inspections == [("game_time", "long"), ("game_time", "long")]



def test_host_member_candidate_with_manifest_but_no_graph_is_discarded():
    """A missing caller hint cannot admit orphaned source-owned Java."""
    import json
    from minecraft_mod_ai.incremental_java_pipeline import load_candidate

    candidate = {
        "source": "class F {}",
        "diagnostic": "previous compiler error",
        "engine": "host_members",
        "runtime_value_manifest_json": json.dumps({"unowned": ["missing_value"]}),
    }
    state = {}
    assert load_candidate(
        candidate, state, direct=True, source_owned_expected=False,
    ) == {}
    assert "required_runtime_value_producers" not in state
    assert "runtime_producer_preflight" not in state


def test_materialized_source_ref_cannot_claim_another_owned_resource(monkeypatch):
    """A valid value/ABI cannot be replayed under an unrelated data owner."""
    from minecraft_mod_ai import runtime_source_authority
    from minecraft_mod_ai.runtime_producer_preflight import verify_producer_preflight
    from copy import deepcopy

    expected = "resources_and_ui.data_resources[2]"
    wrong = "resources_and_ui.data_resources[3]"
    record = {
        "record_ref": expected,
        "record": {"source_requirement_id": "req-shared",
                   "kind": "registry", "purpose": "season policy"},
    }
    monkeypatch.setattr(
        runtime_source_authority, "resolve_owned_design_data_resource",
        lambda *_: record,
    )
    def author(_router, *, behavior, source_name, **kwargs):
        return {
            "name": __import__(
                "minecraft_mod_ai.source_runtime_values", fromlist=["runtime_value_method"]
            ).runtime_value_method(behavior["behavior_id"], source_name),
            "source_name": source_name,
            "java_type": "java.util.Map",
            "expression": "java.util.Map.of()",
            "provenance": "bound_canonical_source_value_unverified",
            "source_record_ref": expected,
        }
    behavior = _behavior("one", "season_policy")
    behavior["requirement_id"] = "req-shared"
    _, result = _call(monkeypatch, [behavior], records=[record], producer=author)
    verify_producer_preflight(result["graph"], result["plans"])
    forged_plans = deepcopy(result["plans"])
    forged_plans["one"]["season_policy"]["source_record_ref"] = wrong
    with pytest.raises(ValueError, match="SOURCE_PREFLIGHT_PRODUCER_OWNER_DRIFT"):
        verify_producer_preflight(result["graph"], forged_plans)


def test_exact_accepted_data_owner_is_bound_without_original_quote():
    """Regression for the real Colab batch-4 failure on two accepted values."""
    import hashlib
    import json
    from minecraft_mod_ai.runtime_producer_preflight import _preflight_record_owner
    from minecraft_mod_ai.source_runtime_values import _preexisting_source_value

    behavior = {
        "behavior_id": "b1", "requirement_id": "source-req",
        "runtime_state_reads": ["threshold_table", "label_catalog"],
        "runtime_state_writes": [], "effects": "Use both accepted values",
        # A canonical record need not be re-authored from an absent quote.
    }

    def record(name, value, index):
        payload = json.dumps(value, ensure_ascii=False, allow_nan=False,
                             separators=(",", ":"))
        return {
            "record_ref": f"resources_and_ui.data_resources[{index}]",
            "record": {
                "source_requirement_id": "source-req",
                "source_value_name": name,
                "source_value": value,
                "source_value_origin": "accepted_design_value",
                "source_value_sha256": hashlib.sha256(
                    payload.encode("utf-8")).hexdigest(),
            },
        }

    rows = [record("threshold_table", {"limit": 7}, 0),
            record("label_catalog", ["selected"], 1)]
    for name, ref in [
        ("threshold_table", "resources_and_ui.data_resources[0]"),
        ("label_catalog", "resources_and_ui.data_resources[1]"),
    ]:
        owner = _preflight_record_owner(behavior, name, None, rows)
        assert owner["record_ref"] == ref
        materialized = _preexisting_source_value(
            behavior, name, rows, None, strict_provenance=True)
        assert materialized["source_record_ref"] == ref

    # A mismatched owner or changed bytes cannot be silently remapped.
    with pytest.raises(ValueError, match="SOURCE_RUNTIME_DATA_OWNER_MISMATCH"):
        _preflight_record_owner(
            behavior, "threshold_table", None,
            [{**rows[0], "record": {
                **rows[0]["record"], "source_requirement_id": "another-req",
            }}],
        )
    with pytest.raises(ValueError, match="DIGEST_MISMATCH"):
        _preflight_record_owner(
            behavior, "threshold_table", None,
            [{**rows[0], "record": {
                **rows[0]["record"], "source_value": {"limit": 8},
            }}],
        )


def test_canonical_preflight_cannot_freeze_live_or_writable_state():
    from minecraft_mod_ai.runtime_producer_preflight import _preflight_record_owner
    from minecraft_mod_ai.source_runtime_values import requires_live_observer_binding

    record = {
        "record_ref": "resources_and_ui.data_resources[0]",
        "record": {
            "source_requirement_id": "req-shared",
            "source_value_name": "energy",
            "source_value": 30,
            "source_value_origin": "accepted_design_value",
        },
    }
    binding = {
        "binding": "world_state", "semantic_status": "inspected_runtime_source",
        "original_name": "energy", "verified_symbol_ref": "world#getEnergy",
    }
    assert requires_live_observer_binding(binding)
    behavior = {
        "requirement_id": "req-shared", "source_quote": "",
        "runtime_state_reads": ["energy"], "runtime_state_writes": [],
    }
    assert _preflight_record_owner(behavior, "energy", binding, [record]) is None
    assert _preflight_record_owner(
        {**behavior, "runtime_state_writes": ["energy"]},
        "energy", None, [record],
    ) is None


def test_preflight_source_identity_includes_materialized_prerequisite_abi(monkeypatch):
    from minecraft_mod_ai import source_runtime_values
    observed = []
    def author(router, *, behavior, source_name,
               materialized_prerequisite_api=(), **kwargs):
        observed.append(materialized_prerequisite_api)
        return {
            "java_type": "long", "expression": "world.getGameTime()",
            "provenance": "host_composed_inspected_source_unverified",
            "runtime_verified": False,
        }
    monkeypatch.setattr(source_runtime_values, "plan_runtime_value", author)
    from minecraft_mod_ai.runtime_producer_preflight import (
        preflight_source_runtime_producers,
    )
    from minecraft_mod_ai import first_pass_java_declarations, host_source_callback_values
    monkeypatch.setattr(first_pass_java_declarations,
                        "callback_parameter_metadata",
                        lambda event: [{"name": "world", "type": "example.World"}])
    monkeypatch.setattr(host_source_callback_values,
                        "partition_callback_runtime_reads",
                        lambda *args: ([], ["weather_policy"]))
    b = _behavior("test-prereq")
    event = _event(b["behavior_id"])
    base = dict(
        router=object(), behaviors=[b],
        selected_events={b["behavior_id"]: event},
        symbols={}, runtime_bindings={}, source_records=[],
        verified_state_access=(), inspected_planner=object(),
        source_work_graph=_graph([b], {b["behavior_id"]: event}),
    )
    _, first = preflight_source_runtime_producers(
        **base, materialized_prerequisite_api=[{"source_sha256": "a" * 64}],
        incremental_state={})
    _, second = preflight_source_runtime_producers(
        **base, materialized_prerequisite_api=[{"source_sha256": "b" * 64}],
        incremental_state={})
    assert observed == [
        [{"source_sha256": "a" * 64}], [{"source_sha256": "b" * 64}],
    ]
    assert first["graph"]["input_sha256"] != second["graph"]["input_sha256"]


def test_all_clock_policy_parents_and_full_producer_contract_survive_replay(monkeypatch):
    from copy import deepcopy
    from minecraft_mod_ai import runtime_source_graph
    from minecraft_mod_ai.host_clock_schedule import CLOCK_SCHEDULE_CONTRACT
    from minecraft_mod_ai.runtime_producer_preflight import verify_producer_preflight
    calls = []
    def inspect(*args, **kwargs):
        calls.append(True)
        return {"java_type": "long", "expression": "world.getGameTime()",
                "source_symbol_ref": "clock"}
    monkeypatch.setattr(runtime_source_graph, "unique_inspected_runtime_read", inspect)
    behavior = {**_behavior("one", "first"), "runtime_state_reads": ["first", "second", "ordinary"]}
    def author(router, *, source_name, **kwargs):
        return {"java_type": "java.util.Map", "expression": "java.util.Map.of()",
                "item_types": ["java.lang.Long"],
                "provenance": "host_composed_inspected_source_unverified",
                "source_contract": "ordinary" if source_name == "ordinary" else CLOCK_SCHEDULE_CONTRACT}
    _, done = _call(monkeypatch, [behavior], producer=author)
    graph, plans = done["graph"], done["plans"]
    derived = {"one": {"__mmmSampledClock": done["derived_clock_plans"]["one"]}}
    assert calls == [True]
    assert len(graph["derived_clock_jobs"]) == 1
    assert set(graph["derived_clock_jobs"][0]["depends_on"]) == {
        row["producer_task_id"] for row in graph["jobs"] if row["source_name"] != "ordinary"}
    verify_producer_preflight(graph, plans, derived_plans=derived)
    missing = deepcopy(graph)
    missing["derived_clock_jobs"][0]["depends_on"].pop()
    with pytest.raises(ValueError, match="DERIVED_DEPENDENCY_INVALID"):
        verify_producer_preflight(missing, plans, derived_plans=derived)
    wrong = deepcopy(graph)
    wrong["derived_clock_jobs"][0]["depends_on"][0] = graph["jobs"][2]["producer_task_id"]
    with pytest.raises(ValueError, match="DERIVED_DEPENDENCY_INVALID"):
        verify_producer_preflight(wrong, plans, derived_plans=derived)
    changed = deepcopy(plans)
    changed["one"]["first"]["item_types"] = ["java.lang.String"]
    with pytest.raises(ValueError, match="PRODUCER_PLAN_DRIFT"):
        verify_producer_preflight(graph, changed, derived_plans=derived)
    extra = deepcopy(plans)
    extra["one"]["unplanned"] = extra["one"]["first"]
    with pytest.raises(ValueError, match="PRODUCER_PLAN_COVERAGE_DRIFT"):
        verify_producer_preflight(graph, extra, derived_plans=derived)


def test_blocked_first_producer_does_not_discard_independent_success(monkeypatch):
    calls = []
    inputs = [_behavior("a", "unavailable"), _behavior("b", "available")]
    def author(router, *, behavior, source_name, **kwargs):
        calls.append(source_name)
        if source_name == "unavailable":
            raise RuntimeSourceWorkRequired(pending_runtime_source_work(
                behavior, source_name, required_java_type=None,
                binding=None, inspected_callback=[], source_record_refs=[]))
        return {"java_type": "int", "expression": "world.getValue()",
                "provenance": "checked", "runtime_verified": False}
    state = {}
    with pytest.raises(RuntimeSourceWorkRequired) as caught:
        _call(monkeypatch, inputs, producer=author, state=state)
    assert calls == ["unavailable", "available"]
    graph = caught.value.graph["producer_preflight"]
    assert graph["jobs"][0]["status"] == "blocked"
    assert graph["jobs"][1]["status"] == "expression_authored_unverified"
    assert graph["jobs"][1]["runtime_verified"] is False
    assert len(caught.value.graph["blocked_producer_work"]) == 1


def test_selected_callback_satisfies_provisional_read_without_duplicate_producer(monkeypatch):
    from minecraft_mod_ai import host_source_callback_values, first_pass_java_declarations, source_runtime_values
    behavior = _behavior("one", "observed_value")
    event = _event("one")
    graph = build_source_work_graph([behavior], inspected_hooks=[event],
        producer_obligations=[{"behavior_id": "one", "name": "observed_value",
                               "reason": "no_inspected_semantic_source"}])
    monkeypatch.setattr(first_pass_java_declarations, "callback_parameter_metadata", lambda _: [])
    monkeypatch.setattr(host_source_callback_values, "partition_callback_runtime_reads",
                        lambda *_: (["observed_value"], []))
    monkeypatch.setattr(source_runtime_values, "plan_runtime_value",
                        lambda *a, **k: pytest.fail("selected callback already supplies the value"))
    amended, result = preflight_source_runtime_producers(
        object(), behaviors=[behavior], selected_events={"one": event},
        symbols={}, runtime_bindings={}, source_records=[], verified_state_access=(),
        inspected_planner=object(), source_work_graph=graph, incremental_state={})
    assert result["graph"]["jobs"] == []
    assert result["available_reads"] == {"one": ["observed_value"]}
    assert next(row for row in amended["tasks"] if row["kind"] == "runtime_producer")["status"] == "inspected_input_bound"


def test_changed_independent_requirement_keeps_exact_producer_checkpoint(monkeypatch, tmp_path):
    from minecraft_mod_ai import first_pass_java_declarations, host_source_callback_values, source_runtime_values
    monkeypatch.setattr(first_pass_java_declarations, "callback_parameter_metadata",
                        lambda event: [{"name": "world", "type": "example.World"}])
    monkeypatch.setattr(host_source_callback_values, "partition_callback_runtime_reads",
        lambda planner, callback, behavior, params, bindings: ([], list(behavior["runtime_state_reads"])))
    calls = []
    def author(router, *, behavior, source_name, prior_plan=None, **kw):
        calls.append((behavior["behavior_id"], prior_plan is not None))
        if prior_plan is not None:
            return prior_plan
        return {"java_type": "long", "expression": "world.getValue()",
                "provenance": "host_authored_checked_source_unverified",
                "source_work_receipt": {"schema": "mock-external-producer"}}
    monkeypatch.setattr(source_runtime_values, "plan_runtime_value", author)
    rows = [{**_behavior("alpha", "first"), "requirement_id": "r1"},
            {**_behavior("beta", "second"), "requirement_id": "r2"}]
    events = {row["behavior_id"]: _event(row["behavior_id"]) for row in rows}
    def run(behaviors):
        return preflight_source_runtime_producers(object(), behaviors=behaviors,
            selected_events=events, symbols={}, runtime_bindings={}, source_records=[],
            verified_state_access=[], inspected_planner=object(),
            source_work_graph=_graph(behaviors, events), incremental_state={},
            checkpoint_path=str(tmp_path/"producer.json"), checkpoint_identity="same-run")
    run(rows)
    run([rows[0], {**rows[1], "trigger": "Another callback condition"}])
    assert calls == [("alpha", False), ("beta", False), ("alpha", True), ("beta", False)]
