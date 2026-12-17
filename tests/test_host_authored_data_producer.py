"""No prompt-specific source tables: execute missing read-only design data jobs."""
from copy import deepcopy
import shutil
import subprocess

import pytest

from minecraft_mod_ai.runtime_source_graph import RuntimeSourceWorkRequired
from minecraft_mod_ai.runtime_source_scheduler import (
    verify_runtime_source_execution_receipt,
)
from minecraft_mod_ai.source_runtime_values import plan_runtime_value
from minecraft_mod_ai.host_authored_data_producer import (
    verify_design_source_receipt,
)


def _behavior():
    return {
        "behavior_id": "b-design",
        "requirement_id": "r-design",
        "source_quote": "Implement an original game design with timed phases and player actions",
        "intent": "Read one design-owned table when the event fires",
        "effects": "Update the visible gameplay mode",
        "runtime_state_reads": ["phase_table"],
        "runtime_state_writes": [],
    }


def _design_records():
    # A named source-owned configuration is the positive authorization to
    # author NEW immutable design data. The original source quote alone is
    # not proof that an arbitrary runtime value may become a constant.
    return [{
        "record_ref": "resources_and_ui.data_resources[0]",
        "record": {
            "source_requirement_id": "r-design",
            "source_value_name": "phase_table",
            "kind": "configuration",
            "purpose": "Original read-only phase table owned by this source",
        },
    }]


def _params():
    return [{"name": "world", "type": "example.World"}]


class DesignRouter:
    def __init__(self, *, root_kind="map", root_text="", nodes=None):
        self.calls = []
        self.root_kind = root_kind
        self.root_text = root_text
        self.nodes = nodes if nodes is not None else [
            {"key": "alpha", "kind": "integer", "text": "2"},
            {"key": "beta", "kind": "integer", "text": "17"},
        ]

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        self.calls.append(data_name)
        assert role == "coder"
        if data_name.startswith("runtime_producer_source_class_"):
            assert "new_readonly_design_data" in parameters[
                "properties"]["producer"]["enum"]
            return {"producer": "new_readonly_design_data"}
        if data_name.startswith("design_data_root_kind_"):
            return {"root_kind": self.root_kind}
        if data_name.startswith("design_data_nodes_"):
            assert parameters["properties"]["root_kind"]["const"] == self.root_kind
            if self.root_kind in {"map", "list"}:
                assert parameters["properties"]["root_text"]["const"] == ""
            width = 1 if self.root_kind == "map" else 3
            page = int(data_name.rsplit("_page_",1)[1])
            return {
                "root_kind": self.root_kind,
                "root_text": self.root_text,
                "nodes": self.nodes[page*width:(page+1)*width],
                "has_more": (page+1)*width < len(self.nodes),
            }
        raise AssertionError("unexpected model work: " + data_name)


def test_shared_design_data_binds_the_original_value_to_another_reader():
    router = DesignRouter()
    args = dict(source_name="phase_table", source_records=_design_records(),
                callback_params=_params(), symbols={}, strict_source=True,
                allow_source_authoring=True, required_java_type="java.util.Map")
    source = plan_runtime_value(router, behavior=_behavior(), **args)
    reader = {**_behavior(), "behavior_id": "display", "source_quote": "Open the information panel."}
    rebound = plan_runtime_value(router, behavior=reader, shared_plan=source, **args)
    assert len(router.calls) == 2
    assert rebound["name"] != source["name"]
    assert rebound["expression"] == source["expression"]
    assert rebound["design_source_receipt"]["behavior_id"] == "display"
    verify_runtime_source_execution_receipt(rebound, behavior_id="display", source_name="phase_table")
    assert plan_runtime_value(router, behavior=reader, prior_plan=rebound, **args) == rebound


def test_original_source_owned_unbound_data_is_actually_authored_and_compiled():
    router = DesignRouter()
    behavior = _behavior()
    plan = plan_runtime_value(
        router, behavior=behavior, source_name="phase_table",
        callback_params=_params(), symbols={},
        binding={
            "binding": "world_state", "observation": "phase_table",
            "semantic_status": "host_classified_unbound_read",
            "original_name": "phase_table",
        }, source_records=_design_records(), strict_source=True,
        allow_source_authoring=True, required_java_type="java.util.Map")
    assert plan["expression"].startswith("java.util.Map")
    assert '"alpha"' in plan["expression"]
    assert "17L" in plan["expression"]
    assert plan["provenance"] == "host_authored_design_data_unverified"
    assert plan["java_type"] == "java.util.Map"
    assert plan["key_types"] == {"alpha": "long", "beta": "long"}
    assert plan["runtime_verified"] is False
    # The source owner and required Map type are deterministic. There is no
    # model-only producer classification or root-type choice to persist.
    assert len(router.calls) == 2
    assert router.calls[0].startswith("design_data_nodes_")
    receipt = plan["design_source_receipt"]
    assert receipt["source_requirement_id"] == behavior["requirement_id"]
    assert receipt["source_value_origin"] == "new_unverified_game_design"
    assert receipt["source_value"] == {"alpha": 2, "beta": 17}
    verify_runtime_source_execution_receipt(
        plan, behavior_id="b-design", source_name="phase_table")
    verify_design_source_receipt(
        plan, behavior_id="b-design", source_name="phase_table",
        source_requirement_id="r-design",
        original_source_quote=behavior["source_quote"])

    # An interrupted writer may resume from the exact same source receipt.
    replay = plan_runtime_value(
        router, behavior=behavior, source_name="phase_table",
        callback_params=_params(), symbols={},
        binding={"binding": "world_state",
                 "semantic_status": "host_classified_unbound_read",
                 "original_name": "phase_table"},
        source_records=_design_records(), strict_source=True, allow_source_authoring=True,
        required_java_type="java.util.Map", prior_plan=plan)
    assert replay == plan
    assert len(router.calls) == 2


def test_new_design_data_producer_runs_in_actual_jvm(tmp_path):
    if not shutil.which("javac") or not shutil.which("java"):
        pytest.skip("JDK not installed")
    behavior = _behavior()
    plan = plan_runtime_value(
        DesignRouter(), behavior=behavior, source_name="phase_table",
        callback_params=_params(), symbols={}, source_records=_design_records(), strict_source=True,
        allow_source_authoring=True, required_java_type="java.util.Map")
    java = {
        "example/World.java": "package example; public class World {}",
        "example/DataOwner.java": (
            "package example; public class DataOwner {"
            "public java.util.Map value(World world){return "
            + plan["expression"] + ";}}"),
        "example/Probe.java": (
            "package example; public class Probe {"
            "public static void main(String[] args){"
            "java.util.Map x=new DataOwner().value(new World());"
            'if(!x.get("alpha").equals(2L)) throw new AssertionError();'
            'if(!x.get("beta").equals(17L)) throw new AssertionError();'
            "}}"),
    }
    sources = []
    for name, body in java.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        sources.append(str(path))
    compiled = subprocess.run(
        ["javac", "-proc:none", "-d", str(tmp_path), *sources],
        capture_output=True, text=True, timeout=45)
    assert compiled.returncode == 0, compiled.stderr
    ran = subprocess.run(
        ["java", "-cp", str(tmp_path), "example.Probe"],
        capture_output=True, text=True, timeout=20)
    assert ran.returncode == 0, ran.stderr


@pytest.mark.parametrize("runtime_binding,mutating", [
    ({"binding": "world_state", "semantic_status": "host_native_runtime_owner",
      "original_name": "phase_table"}, False),
    ({"binding": "world_state", "semantic_status": "model_authored_unverified",
      "original_name": "phase_table"}, False),
    ({"binding": "world_state", "semantic_status": "host_classified_unbound_read",
      "original_name": "phase_table"}, True),
])
def test_explicit_live_owner_or_writable_source_never_becomes_static_data(
        runtime_binding, mutating):
    behavior = _behavior()
    if mutating:
        behavior["runtime_state_writes"] = ["phase_table"]
    router = DesignRouter()
    with pytest.raises(RuntimeSourceWorkRequired):
        plan_runtime_value(
            router, behavior=behavior, source_name="phase_table",
            callback_params=_params(), symbols={},
            binding=runtime_binding, strict_source=True,
            allow_source_authoring=True, required_java_type="java.util.Map")
    assert not any(name.startswith("design_data_nodes_")
                   for name in router.calls)


def test_forged_design_data_bytes_and_owner_cannot_survive_replay():
    behavior = _behavior()
    plan = plan_runtime_value(
        DesignRouter(), behavior=behavior, source_name="phase_table",
        callback_params=_params(), symbols={}, source_records=_design_records(), strict_source=True,
        allow_source_authoring=True, required_java_type="java.util.Map")
    tampered = deepcopy(plan)
    tampered["design_source_receipt"]["source_value"]["alpha"] = 25
    with pytest.raises(ValueError):
        verify_runtime_source_execution_receipt(
            tampered, behavior_id="b-design", source_name="phase_table")
    with pytest.raises(ValueError):
        verify_design_source_receipt(
            plan, behavior_id="b-design", source_name="phase_table",
            source_requirement_id="r-other",
            original_source_quote=behavior["source_quote"])


def test_unsupported_container_text_cannot_be_published_as_source_data():
    router = DesignRouter(root_text='{"fake":"metadata"}')
    with pytest.raises(RuntimeSourceWorkRequired):
        plan_runtime_value(
            router, behavior=_behavior(), source_name="phase_table",
            callback_params=_params(), symbols={}, source_records=_design_records(), strict_source=True,
            allow_source_authoring=True, required_java_type="java.util.Map")



def test_replay_rejects_changed_materialized_source_evidence():
    """A stale source receipt cannot survive changes to a same-owner resource."""
    behavior = _behavior()
    current = [{
        "record_ref": "resources_and_ui.data_resources[0]",
        "record": {
            "source_requirement_id": "r-design",
            "kind": "configuration",
            "source_value_name": "phase_table",
            "purpose": "Original author-controlled phase rules",
        },
    }]
    router = DesignRouter()
    plan = plan_runtime_value(
        router, behavior=behavior, source_name="phase_table",
        callback_params=_params(), symbols={},
        source_records=current, strict_source=True,
        allow_source_authoring=True, required_java_type="java.util.Map")
    assert plan_runtime_value(
        router, behavior=behavior, source_name="phase_table",
        callback_params=_params(), symbols={},
        source_records=deepcopy(current), strict_source=True,
        allow_source_authoring=True, required_java_type="java.util.Map",
        prior_plan=plan) == plan
    changed = deepcopy(current)
    changed[0]["record"]["purpose"] = "Updated phase rules and timing"
    with pytest.raises(ValueError, match="DESIGN_DATA_SOURCE_EVIDENCE_DRIFT"):
        plan_runtime_value(
            router, behavior=behavior, source_name="phase_table",
            callback_params=_params(), symbols={},
            source_records=changed, strict_source=True,
            allow_source_authoring=True, required_java_type="java.util.Map",
            prior_plan=plan)



def _wired_design_java(behavior, plan, *, mutate=False):
    import hashlib
    from minecraft_mod_ai.source_runtime_values import runtime_value_local
    bid = behavior["behavior_id"]
    suffix = hashlib.sha256(bid.encode()).hexdigest()[:20]
    local = runtime_value_local(bid, "phase_table")
    effect = (
        local + '.put("unauthorized", 8L);'
        if mutate else
        "java.util.Map copy = new java.util.HashMap(" + local +
        "); copy.put(\"authored\", 8L); world.applyData(copy);"
    )
    java = (
        "package example; public class Feature {"
        "private " + plan["java_type"] + " " + plan["name"] +
        "(World world) {return " + plan["expression"] + ";}"
        "private boolean matchesBehavior" + suffix +
        "(World world, java.util.Map " + local + "){return " +
        local + '.containsKey("alpha");}'
        "private boolean applyBehavior" + suffix +
        "(World world, java.util.Map " + local + "){" +
        effect + "return true;}"
        "private void handleBehavior" + suffix + "(World world){"
        "final java.util.Map " + local + " = this." + plan["name"] +
        "(world); if (!this.matchesBehavior" + suffix + "(world," +
        local + ")) return; this.applyBehavior" + suffix +
        "(world," + local + ");}}"
    )
    return java


def test_new_design_producer_cannot_be_mutated_through_callback_codegen():
    """Check source-to-consumer verifier, not merely the Java literal maker."""
    from minecraft_mod_ai.source_runtime_values import (
        verify_materialized_runtime_values,
    )
    behavior = _behavior()
    plan = plan_runtime_value(
        DesignRouter(), behavior=behavior, source_name="phase_table",
        callback_params=_params(), symbols={}, source_records=_design_records(), strict_source=True,
        allow_source_authoring=True, required_java_type="java.util.Map")
    manifest = {behavior["behavior_id"]: ["phase_table"]}
    planned = {behavior["behavior_id"]: {"phase_table": plan}}
    with pytest.raises(ValueError, match="IMMUTABLE_CONFIGURATION_MUTATED"):
        verify_materialized_runtime_values(
            _wired_design_java(behavior, plan, mutate=True), [behavior],
            required_manifest=manifest, required_plans=planned)
    valid = verify_materialized_runtime_values(
        _wired_design_java(behavior, plan), [behavior],
        required_manifest=manifest, required_plans=planned)
    assert valid["runtime_verified"] is False
    assert len(valid["producers"]) == 1



def test_invalid_multiplied_data_pages_never_poison_durable_source_journal(tmp_path):
    """Only whole checked source values are checkpointed, never partial pages."""
    from minecraft_mod_ai.construction_journal import JournaledConstructionRouter
    spec = {"language": "java",
            "target_path": "src/main/java/example/Feature.java"}
    context = {"target": {"minecraft": "26.2"},
               "prerequisite_hashes": {}}
    behavior = _behavior()
    args = dict(
        behavior=behavior, source_name="phase_table",
        callback_params=_params(), symbols={}, source_records=_design_records(), strict_source=True,
        allow_source_authoring=True, required_java_type="java.util.Map",
    )
    broken = JournaledConstructionRouter(
        DesignRouter(root_text='{"not":"a valid root"}'),
        tmp_path, spec, context)
    with pytest.raises(RuntimeSourceWorkRequired):
        plan_runtime_value(broken, **args)
    # With a source-owned read-only type, the producer route is selected by
    # the host. Neither a classification receipt nor the invalid data tree
    # can enter the journal.
    assert broken.rows == []

    valid_transport = DesignRouter()
    fresh = JournaledConstructionRouter(
        valid_transport, tmp_path, spec, context)
    plan = plan_runtime_value(fresh, **args)
    assert plan["design_source_receipt"]["source_value"] == {
        "alpha": 2, "beta": 17}
    assert len(fresh.rows) == 1
    # Only the complete validated source tree is an atomic journal entry.
    saved = __import__("json").loads(fresh.rows[0]["response_json"])
    assert saved["root_kind"] == "map"
    assert not any(name.startswith("runtime_producer_source_class_")
                   for name in valid_transport.calls)

    class NoInference:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("Canonical source tree must be replayed")
    replay = JournaledConstructionRouter(
        NoInference(), tmp_path, spec, context)
    assert plan_runtime_value(replay, **args) == plan
    assert replay.position == 1



def test_exact_owned_data_resource_wins_over_unrelated_inspected_getter():
    """A live world clock is not an implementation of authored source data."""
    router = DesignRouter()
    behavior = _behavior()
    source_records = [{
        "record_ref": "resources_and_ui.data_resources[0]",
        "record": {
            "source_requirement_id": behavior["requirement_id"],
            "kind": "configuration",
            "source_value_name": "phase_table",
            "purpose": "Provide an original phase data table",
        },
    }]
    symbols = {
        "example.World": {"kind": "CLASS", "owner": "example.World"},
        "example.World#getGameTime": {
            "kind": "METHOD", "owner": "example.World",
            "name": "getGameTime", "return_type": "long",
            "parameters": [], "access": 1,
        },
    }
    plan = plan_runtime_value(
        router, behavior=behavior, source_name="phase_table",
        callback_params=_params(), symbols=symbols,
        source_records=source_records,
        strict_source=True, allow_source_authoring=True,
        required_java_type="java.util.Map")
    assert plan["provenance"] == "host_authored_design_data_unverified"
    assert plan["key_types"]["alpha"] == "long"
    assert all(not name.startswith(("runtime_producer_atom_",
                                    "runtime_producer_source_class_"))
               for name in router.calls)


def test_independent_set_design_data_is_compiled_replayed_and_cannot_duplicate():
    """The host can materialize read-only Set data without unrelated getters."""
    from minecraft_mod_ai.host_authored_data_producer import (
        _compile_typed_design_value,
    )
    behavior = _behavior()
    router = DesignRouter(root_kind="list", nodes=[
        {"key": "", "kind": "integer", "text": "1200"},
        {"key": "", "kind": "integer", "text": "2400"},
    ])
    plan = plan_runtime_value(
        router, behavior=behavior, source_name="phase_table",
        callback_params=_params(), symbols={}, source_records=_design_records(), strict_source=True,
        allow_source_authoring=True, required_java_type="java.util.Set",
    )
    assert plan["java_type"] == "java.util.Set"
    assert plan["expression"] == "java.util.Set.of(1200L, 2400L)"
    assert plan["item_types"] == ["long", "long"]
    assert plan["runtime_verified"] is False
    verify_runtime_source_execution_receipt(
        plan, behavior_id="b-design", source_name="phase_table",
    )
    verify_design_source_receipt(
        plan, behavior_id="b-design", source_name="phase_table",
        source_requirement_id="r-design",
        original_source_quote=behavior["source_quote"],
    )
    with pytest.raises(ValueError, match="DESIGN_DATA_SET_DUPLICATE_ELEMENTS"):
        _compile_typed_design_value([1200, 1200], "phase_table", "java.util.Set")
    with pytest.raises(ValueError, match="DESIGN_DATA_SET_SCALAR_REQUIRED"):
        _compile_typed_design_value([{"invalid": 12}], "phase_table", "java.util.Set")


def test_set_design_data_expression_executes_in_real_jvm(tmp_path):
    if not shutil.which("javac") or not shutil.which("java"):
        pytest.skip("JDK not installed")
    from minecraft_mod_ai.host_authored_data_producer import (
        _compile_typed_design_value,
    )
    plan = _compile_typed_design_value([100, 200], "schedule", "java.util.Set")
    source = (
        "public class SourceSetProbe {"
        "public static void main(String[] a) {"
        "java.util.Set values = " + plan["expression"] + ";"
        "if (!values.contains(100L) || !values.contains(200L)"
        " || values.size()!=2) throw new AssertionError();"
        "}}"
    )
    path = tmp_path / "SourceSetProbe.java"
    path.write_text(source, encoding="utf-8")
    compiled = subprocess.run(
        ["javac", "-proc:none", "-d", str(tmp_path), str(path)],
        capture_output=True, text=True, timeout=45,
    )
    assert compiled.returncode == 0, compiled.stderr
    ran = subprocess.run(
        ["java", "-cp", str(tmp_path), "SourceSetProbe"],
        capture_output=True, text=True, timeout=20,
    )
    assert ran.returncode == 0, ran.stderr



def test_same_original_data_reuses_one_atomic_journal_row_across_behavior_consumers(tmp_path):
    """An interrupted replay must never produce a second, divergent policy."""
    from minecraft_mod_ai.construction_journal import JournaledConstructionRouter

    spec = {"language": "java",
            "target_path": "src/main/java/example/SharedData.java"}
    context = {"target": {"minecraft": "26.2"},
               "prerequisite_hashes": {}}
    original = _behavior()
    second = {
        **original, "behavior_id": "b-another-consumer",
        "intent": "Consume the exact same original design table later",
        "effects": "Update another mechanic without rewriting the shared datum",
    }

    def read(router, b):
        return plan_runtime_value(
            router, behavior=b, source_name="phase_table",
            callback_params=_params(), symbols={}, source_records=_design_records(), strict_source=True,
            allow_source_authoring=True, required_java_type="java.util.Map",
        )

    delegate = DesignRouter()
    fresh = JournaledConstructionRouter(delegate, tmp_path, spec, context)
    first, next_use = read(fresh, original), read(fresh, second)
    assert len(fresh.rows) == 1
    assert len(delegate.calls) == 2
    assert first["expression"] == next_use["expression"]
    assert first["source_symbol_refs"] != next_use["source_symbol_refs"]

    class NoInference:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("Canonical source already exists in journal")

    restored = JournaledConstructionRouter(
        NoInference(), tmp_path, spec, context,
    )
    assert read(restored, original) == first
    assert read(restored, second) == next_use
    assert restored.position == 1
    assert len(restored.rows) == 1


def test_stalled_data_never_publishes_a_partial_tree_and_can_resume(tmp_path, monkeypatch):
    from minecraft_mod_ai.construction_journal import JournaledConstructionRouter
    from minecraft_mod_ai.source_data_progress import SourceDataProgress

    monkeypatch.setattr(SourceDataProgress, "max_calls", 2)
    spec = {"target_path": "src/main/java/example/Probe.java", "language": "java"}
    context = {"target": {}, "prerequisite_hashes": {}, "authoring_contract": {}}
    model = DesignRouter(nodes=[{"key": "item" + str(i), "kind": "integer", "text": str(i)}
                                for i in range(4)])
    router = JournaledConstructionRouter(model, tmp_path, spec, context)
    args = dict(behavior=_behavior(), source_name="phase_table", source_records=_design_records(),
                callback_params=_params(), symbols={}, strict_source=True,
                allow_source_authoring=True, required_java_type="java.util.Map")
    with pytest.raises(RuntimeSourceWorkRequired) as blocked:
        plan_runtime_value(router, **args)
    assert "SOURCE_DATA_GENERATION_STOPPED: request_budget" in blocked.value.graph["blocking_reason"]
    assert len(model.calls) == 2
    assert not router.rows

    fresh = JournaledConstructionRouter(DesignRouter(), tmp_path, spec, context)
    valid = plan_runtime_value(fresh, **args)
    assert len(fresh.rows) == 1
    replay = JournaledConstructionRouter(DesignRouter(), tmp_path, spec, context)
    assert plan_runtime_value(replay, **args) == valid
    assert not replay.router.calls
