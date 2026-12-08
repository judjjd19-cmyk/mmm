"""Behavior-independent runtime data source and compiler-repair regressions."""
import hashlib

import pytest

from minecraft_mod_ai.host_source_callback_values import callback_repair_inputs
from minecraft_mod_ai.source_runtime_values import (
    _java_literal,
    plan_runtime_value,
    requires_live_observer_binding,
    render_runtime_value_dispatch,
    runtime_value_local,
    runtime_value_method,
    validate_live_runtime_value,
    verify_materialized_runtime_values,
)


def _runtime_test_wire(payload, *, page_index):
    """Test-only JSON input fixture -> actual paged typed-model wire contract."""
    import json

    def reject_duplicates(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate fixture key")
            result[key] = value
        return result

    try:
        value = json.loads(payload, object_pairs_hook=reject_duplicates)
    except ValueError:
        # Broken legacy JSON is represented as an invalid typed tree, rather
        # than silently repairing model-authored text.
        value = {}

    def kind(item):
        if isinstance(item, dict):
            return "map"
        if isinstance(item, list):
            return "list"
        if type(item) is bool:
            return "boolean"
        if type(item) is int:
            return "integer"
        if type(item) is float:
            return "number"
        if item is None:
            return "null"  # intentionally invalid wire value
        return "string"

    def text(item):
        if isinstance(item, (dict, list)) or item is None:
            return ""
        if type(item) is bool:
            return "true" if item else "false"
        return str(item)

    from collections import deque
    pending = deque([value])
    pages = []
    while pending:
        item = pending.popleft()
        pairs = list(item.items()) if isinstance(item, dict) else (
            [("", child) for child in item] if isinstance(item, list) else [])
        rows = [{"key": key, "kind": kind(child), "text": text(child)}
                for key, child in pairs]
        pending.extend(child for _, child in pairs if isinstance(child, (dict, list)) or child is None)
        width = 1 if isinstance(item, dict) else 3
        for offset in range(0, max(1, len(rows)), width):
            pages.append({
                "root_kind": kind(item), "root_text": text(item),
                "nodes": rows[offset:offset+width], "has_more": offset+width < len(rows),
            })
    return pages[page_index]



class DataRouter:
    def __init__(self, *, source_kind="authored_configuration",
                 payload='{"alpha": [1, 2], "beta": {"flag": true}}',
                 expression="world.getWorldTime()"):
        self.source_kind = source_kind
        self.payload = payload
        self.expression = expression
        self.calls = []

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        self.calls.append((data_name, messages, parameters))
        if data_name.startswith("runtime_value_kind_"):
            return {"source_kind": self.source_kind}
        if data_name.startswith("runtime_value_format_"):
            return {"format": "json_data"}
        if data_name.startswith("runtime_value_config_"):
            index = int(data_name.rsplit("_page_", 1)[1])
            return _runtime_test_wire(self.payload, page_index=index)
        if data_name.startswith("runtime_value_live_"):
            return {"expression": self.expression}
        raise AssertionError(data_name)


def behavior(*, writes=(), reads=("assigned_table",), behavior_id="b1"):
    return {
        "behavior_id": behavior_id,
        "intent": "Use authored data as part of a real game effect",
        "trigger": "When an inspected game event occurs",
        "effects": "Update the game using the assigned table",
        "source_quote": "Use the authored game data",
        "runtime_state_reads": list(reads),
        "runtime_state_writes": list(writes),
    }


def test_author_owned_map_list_nested_values_remain_java_data():
    router = DataRouter()
    b = behavior()
    result = plan_runtime_value(
        router, behavior=b, source_name="assigned_table",
        callback_params=[{"name": "world", "type": "example.World"}],
    )
    assert result["java_type"] == "java.util.Map"
    assert result["name"] == runtime_value_method("b1", "assigned_table")
    assert result["expression"].startswith("java.util.Map.ofEntries(")
    assert "java.util.List.of(1L, 2L)" in result["expression"]
    assert "java.lang.Boolean.TRUE" in result["expression"]
    assert result["runtime_verified"] is False
    local = runtime_value_local("b1", "assigned_table")
    statements, args = render_runtime_value_dispatch([
        {"behavior_id": "b1", "source_name": "assigned_table",
         "plan": result, "local_name": local}
    ], "world")
    assert args == [local]
    assert statements == [
        "final java.util.Map " + local + " = this." + result["name"] + "(world);"
    ]


@pytest.mark.parametrize("payload", [
    "{}", "[]", '{"a": 1, "a": 2}', '{"item": null}',
    '{"item": [null]}', '{"item": NaN}', '{"item": 1e999}',
])
def test_invalid_or_empty_authored_data_is_rejected(payload):
    with pytest.raises(ValueError, match="SOURCE_DATA_"):
        plan_runtime_value(
            DataRouter(payload=payload), behavior=behavior(),
            source_name="assigned_table",
            callback_params=[{"name": "world", "type": "example.World"}],
        )


def test_rejected_configuration_is_reauthored_without_repeating_accepted_decisions(tmp_path):
    from minecraft_mod_ai.construction_journal import JournaledConstructionRouter

    spec = {"language": "java", "target_path": "src/main/java/example/World.java"}
    context = {"target": {"minecraft": "26.2"}, "prerequisite_hashes": {}}
    args = {"behavior": behavior(), "source_name": "assigned_table",
            "callback_params": [{"name": "world", "type": "example.World"}]}
    first = DataRouter(payload='{"duplicate": 1, "duplicate": 2}')
    with pytest.raises(ValueError, match="SOURCE_DATA_"):
        plan_runtime_value(JournaledConstructionRouter(first, tmp_path, spec, context), **args)

    second = DataRouter(payload='{"accepted": 12}')
    result = plan_runtime_value(JournaledConstructionRouter(second, tmp_path, spec, context), **args)
    assert result["key_types"] == {"accepted": "long"}
    assert [name.split("_")[2] for name, *_ in second.calls] == ["config"]

    replay = DataRouter(payload="should not be used")
    assert plan_runtime_value(JournaledConstructionRouter(replay, tmp_path, spec, context), **args) == result
    assert replay.calls == []


def test_live_source_requires_real_named_receiver_read():
    assert validate_live_runtime_value(
        "world.getWorldTime()", "world_time", [{"name": "world"}]) == (
        "world.getWorldTime()")
    for bad in ("true", "world != null", "world.getUnrelatedData()", "5"):
        with pytest.raises(ValueError, match="SOURCE_RUNTIME_VALUE_"):
            validate_live_runtime_value(
                bad, "world_time", [{"name": "world"}])


def test_unrelated_getter_cannot_steal_provenance_from_callback_receiver():
    with pytest.raises(ValueError, match="SOURCE_RUNTIME_VALUE_NO_LIVE_RECEIVER"):
        validate_live_runtime_value(
            "world != null ? unrelated.getWorldTime() : 0",
            "world_time", [{"name": "world"}],
        )


def test_native_or_writable_world_state_must_not_be_author_config():
    for b, name in (
        (behavior(writes=["assigned_table"]), "assigned_table"),
        (behavior(reads=["player health"]), "player health"),
    ):
        router = DataRouter()
        with pytest.raises(ValueError, match="SOURCE_RUNTIME_VALUE_SEMANTIC_UNVERIFIED"):
            plan_runtime_value(
                router, behavior=b, source_name=name,
                callback_params=[{"name": "world", "type": "example.World"}],
            )
        assert router.calls == []


def test_live_expression_uses_actual_receiver_and_preserves_nonboolean_data():
    result = plan_runtime_value(
        DataRouter(source_kind="live_runtime_read",
                   expression="world.getWorldTime()"),
        behavior=behavior(reads=["world_time"]),
        source_name="world_time",
        callback_params=[{"name": "world", "type": "example.World"}],
        symbols={
            "example.World": {"kind": "CLASS", "owner": "example.World"},
            "worldTime": {"kind": "METHOD", "owner": "example.World",
                          "name": "getWorldTime", "parameters": [],
                          "return_type": "long", "access": 1},
        },
    )
    assert result["java_type"] == "long"
    assert result["expression"] == "world.getWorldTime()"
    assert result["provenance"] == "checked_callback_member_type_unverified"


def test_live_value_fails_closed_without_matching_inspected_signature():
    import minecraft_mod_ai.source_runtime_values as runtime
    params = [{"name": "world", "type": "example.World"}]
    with pytest.raises(ValueError, match="LIVE_SYMBOLS_REQUIRED"):
        runtime.inspected_live_value_type("world.getWorldTime()", params, {})
    with pytest.raises(ValueError, match="LIVE_TYPE_NOT_INSPECTED"):
        runtime.inspected_live_value_type(
            "world.getWorldTime()", params,
            {"example.World": {"kind": "CLASS", "owner": "example.World"}})
    wrong = {"example.World": {"kind": "CLASS", "owner": "example.World"},
             "unrelated": {"kind": "METHOD", "owner": "example.Unrelated",
                           "name": "getWorldTime", "parameters": [],
                           "return_type": "long", "access": 1}}
    with pytest.raises(ValueError, match="LIVE_TYPE_NOT_INSPECTED"):
        runtime.inspected_live_value_type("world.getWorldTime()", params, wrong)
    correct = {**wrong,
        "time": {"kind": "METHOD", "owner": "example.World",
                 "name": "getWorldTime", "parameters": [],
                 "return_type": "long", "access": 1}}
    assert runtime.inspected_live_value_type(
        "world.getWorldTime()", params, correct) == "long"
    with pytest.raises(ValueError, match="LIVE_TYPE_NOT_INSPECTED"):
        runtime.inspected_live_value_type(
            "world.getWorldTime() + 1", params, correct)


def _java_with_data_producer():
    b = behavior()
    name = runtime_value_method("b1", "assigned_table")
    local = runtime_value_local("b1", "assigned_table")
    suffix = hashlib.sha256(b"b1").hexdigest()[:20]
    class_text = f"""
        package example;
        public class Feature {{
          private java.util.Map {name}(World world) {{
            return java.util.Map.ofEntries(
              java.util.Map.entry("alpha", 1L));
          }}
          private boolean matchesBehavior{suffix}(World world, java.util.Map {local}) {{
            return {local}.containsKey("alpha");
          }}
          private boolean applyBehavior{suffix}(World world, java.util.Map {local}) {{
            world.applyData({local});
            return true;
          }}
          private void handleBehavior{suffix}(World world) {{
            final java.util.Map {local} = this.{name}(world);
            if (!this.matchesBehavior{suffix}(world, {local})) return;
            this.applyBehavior{suffix}(world, {local});
          }}
        }}
    """
    return b, class_text, name, local


def test_source_receipt_requires_producer_called_and_consumed_by_both_methods():
    b, source, method, local = _java_with_data_producer()
    receipt = verify_materialized_runtime_values(source, [b])
    assert receipt["runtime_verified"] is False
    assert receipt["compilation_verified"] is False
    assert receipt["producers"][0]["method"] == method
    params = [
        ("example.World", "world"),
        ("java.util.Map", local),
    ]
    restored = callback_repair_inputs(b, params, source)
    assert [(row["name"], row["observation"]) for row in restored] == [
        (local, "assigned_table")]


@pytest.mark.parametrize("changed", [
    lambda src, name, local: src.replace(
        f"this.{name}(world)", "java.util.Map.of()"),
    lambda src, name, local: src.replace(
        "this.matchesBehavior", "this.missingCondition"),
    lambda src, name, local: src.replace(
        "this.applyBehavior", "this.missingEffect"),
    lambda src, name, local: src.replace(
        "world.applyData(" + local + ")", "world.hashCode()"),
])
def test_any_dropped_producer_or_consumer_fails_source_attestation(changed):
    b, source, name, local = _java_with_data_producer()
    with pytest.raises(ValueError):
        verify_materialized_runtime_values(changed(source, name, local), [b])


@pytest.mark.parametrize("replacement", [
    "if (false) { world.applyData(VALUE); }",
    "return true; world.applyData(VALUE);",
    "if (true) { return true; } world.applyData(VALUE);",
])
def test_source_receipt_rejects_effect_on_unreachable_path(replacement):
    b, source, _name, local = _java_with_data_producer()
    invalid = source.replace(
        "world.applyData(" + local + ");",
        replacement.replace("VALUE", local),
    )
    with pytest.raises(ValueError, match="NO_GAMEPLAY_EFFECT"):
        verify_materialized_runtime_values(invalid, [b])




@pytest.mark.parametrize("guard", ["if (false)", "while (false)"])
def test_unreachable_handler_wiring_cannot_pass_producer_source_proof(guard):
    b, source, producer, local = _java_with_data_producer()
    suffix = hashlib.sha256(b"b1").hexdigest()[:20]
    original = (
        "final java.util.Map " + local + " = this." + producer + "(world);"
        + "\n            if (!this.matchesBehavior" + suffix
        + "(world, " + local + ")) return;"
        + "\n            this.applyBehavior" + suffix + "(world, " + local + ");"
    )
    assert original in source
    hidden = source.replace(original, guard + " { " + original + " }")
    with pytest.raises(ValueError, match="LOCAL_MISSING|CONSUMER_CALL_MISSING"):
        verify_materialized_runtime_values(
            hidden, [b],
            required_manifest={"b1": ["assigned_table"]},
            required_plans=_fixture_producer_plans(source),
        )




def test_legacy_boolean_observer_cannot_complete_typed_source_obligation():
    b, source, name, _local = _java_with_data_producer()
    with pytest.raises(ValueError, match="LEGACY_BOOLEAN_OBSERVER_FORBIDDEN"):
        verify_materialized_runtime_values(
            source.replace(name, name.replace("produceRuntime", "observeRuntime")),
            [b])


def _fixture_producer_plans(source, source_name="assigned_table"):
    from minecraft_mod_ai.java_region_parser import _parse, _text

    raw, tree = _parse(source)
    expected = runtime_value_method("b1", source_name)
    nodes = [tree]
    while nodes:
        node = nodes.pop()
        if node.type == "method_declaration":
            name = node.child_by_field_name("name")
            if name is not None and _text(raw, name) == expected:
                ret = next(item for item in node.child_by_field_name(
                    "body").named_children if item.type == "return_statement")
                return {"b1": {source_name: {
                    "name": expected, "source_name": source_name,
                    "java_type": "java.util.Map",
                    "expression": _text(raw, ret.named_children[0]),
                    "provenance": "model_authored_configuration_unverified",
                }}}
        nodes.extend(node.named_children)
    raise AssertionError("Fixture must contain required producer")


def test_original_author_manifest_rejects_deleting_producer_and_call():
    from minecraft_mod_ai.source_runtime_values import (
        normalize_runtime_value_manifest,
    )
    b, source, method, local = _java_with_data_producer()
    manifest = normalize_runtime_value_manifest(
        {"b1": ["assigned_table"]}, [b])
    assert manifest == {"b1": ["assigned_table"]}
    plans = _fixture_producer_plans(source)
    assert verify_materialized_runtime_values(
        source, [b], required_manifest=manifest,
        required_plans=plans)["required_manifest"] == manifest
    removed_method_start = source.index("private java.util.Map " + method)
    removed_method_end = source.index("private boolean matchesBehavior", removed_method_start)
    deleted = source[:removed_method_start] + source[removed_method_end:]
    deleted = deleted.replace(
        "final java.util.Map " + local + " = this." + method + "(world);",
        "final java.util.Map " + local + " = java.util.Map.of();",
    )
    assert method not in deleted
    with pytest.raises(ValueError, match="REQUIRED_PRODUCER_MISSING"):
        verify_materialized_runtime_values(
            deleted, [b], required_manifest=manifest,
            required_plans=plans)
    with pytest.raises(ValueError, match="MANIFEST_PRODUCER_UNEXPECTED"):
        verify_materialized_runtime_values(
            source, [b], required_manifest={"b1": []},
            required_plans={"b1": {}})


def test_manifest_refuses_cross_behavior_or_unowned_duties():
    from minecraft_mod_ai.source_runtime_values import (
        normalize_runtime_value_manifest,
    )
    b = behavior()
    with pytest.raises(ValueError, match="BEHAVIOR_DRIFT"):
        normalize_runtime_value_manifest({}, [b])
    with pytest.raises(ValueError, match="UNOWNED"):
        normalize_runtime_value_manifest({"b1": ["unrelated"]}, [b])
    with pytest.raises(ValueError, match="INVALID"):
        normalize_runtime_value_manifest(
            {"b1": ["assigned_table", "assigned_table"]}, [b])


def test_jdk_map_and_list_literals_dont_coerce_values_into_strings():
    assert _java_literal({"x": [False, 2]}) == (
        'java.util.Map.ofEntries(java.util.Map.entry("x", '
        'java.util.List.of(java.lang.Boolean.FALSE, 2L)))'
    )


def test_source_proof_checkpoint_uses_existing_string_only_integrity_schema(tmp_path):
    import json

    from minecraft_mod_ai.construction_direct_writer import (
        _read_checkpoint,
        _save_checkpoint,
    )
    b, source, _, _ = _java_with_data_producer()
    plans = _fixture_producer_plans(source)
    proof = verify_materialized_runtime_values(
        source, [b], required_manifest={"b1": ["assigned_table"]},
        required_plans=plans)
    proof["compilation_verified"] = True
    path = tmp_path / "source-receipt.json"
    _save_checkpoint(path, "source-job", {
        "proof_json": json.dumps(proof, sort_keys=True),
        "plans_json": json.dumps(plans, sort_keys=True),
    })
    restored = _read_checkpoint(path, "source-job")
    assert json.loads(restored["proof_json"]) == proof
    assert json.loads(restored["plans_json"]) == plans
    assert restored.keys() == {"proof_json", "plans_json"}


def test_compile_failure_resume_restores_original_value_obligations_and_graph():
    from minecraft_mod_ai.incremental_java_pipeline import (
        candidate_data,
        load_candidate,
    )
    previous_graph = {
        "schema": "mmm/source-feature-work-v1",
        "tasks": [{"kind": "runtime_producer", "name": "assigned_table",
                   "task_id": "producer-b1", "behavior_id": "b1"}],
    }
    original = {
        "engine": "host_members",
        "required_runtime_value_producers": {"b1": ["assigned_table"]},
        "runtime_value_source_work_graph": previous_graph,
        "runtime_value_producer_plans": {
            "b1": {"assigned_table": {
                "name": runtime_value_method("b1", "assigned_table"),
                "java_type": "java.util.Map",
                "key_types": {"alpha": "long"},
            }},
        },
    }
    candidate = candidate_data("public class A {}", "javac-error", original)
    restored_state = {}
    # Legacy source candidates have no producer-first executable receipt.
    # Reauthor rather than silently replay an orphaned Java consumer.
    loaded = load_candidate(candidate, restored_state, True)
    assert loaded == {}
    assert restored_state["engine"] == "host_members"
    assert "required_runtime_value_producers" not in restored_state
    assert "runtime_value_source_work_graph" not in restored_state
    assert "runtime_value_producer_plans" not in restored_state
    stale = dict(candidate)
    del stale["runtime_value_manifest_json"]
    assert load_candidate(stale, {}, True) == {}


def test_authored_collection_predicates_use_real_keys_and_checked_numeric_inputs():
    from minecraft_mod_ai.source_runtime_values import (
        collection_predicate_options,
        lower_collection_predicate,
    )
    inputs = [{
        "name": "__mmmRuntimeValueData", "type": "java.util.Map",
        "key_types": {"boundary": "long", "enabled": "boolean"},
    }]
    numbers = {"world_time": ("long", "__mmmRuntime0")}
    schemas = collection_predicate_options(inputs, numbers)
    assert len(schemas) == 3
    assert all("map_id" in schema["properties"] for schema in schemas)
    present = lower_collection_predicate(
        {"map_id": "__mmmRuntimeValueData",
         "key": "boundary", "present": True}, inputs, numbers)
    assert present == '__mmmRuntimeValueData.containsKey("boundary")'
    predicate = lower_collection_predicate(
        {"map_id": "__mmmRuntimeValueData", "key": "boundary",
         "operator": "<=", "right_id": "world_time"}, inputs, numbers)
    assert "instanceof java.lang.Number" in predicate
    assert ".longValue()" in predicate
    assert "__mmmRuntime0" in predicate
    assert "get(\"boundary\")" in predicate
    flag = lower_collection_predicate(
        {"map_id": "__mmmRuntimeValueData", "key": "enabled",
         "boolean_value": True}, inputs, numbers)
    assert "java.lang.Boolean.TRUE.equals" in flag
    with pytest.raises(ValueError, match="MAP_KEY_UNBOUND"):
        lower_collection_predicate(
            {"map_id": "__mmmRuntimeValueData", "key": "invented",
             "present": True}, inputs, numbers)


def test_compiler_diagnostic_cannot_rewrite_original_authored_configuration():
    original = plan_runtime_value(
        DataRouter(payload='{"allowed": [1, 2]}'),
        behavior=behavior(), source_name="assigned_table",
        callback_params=[{"name": "world", "type": "example.World"}],
    )
    router = DataRouter(
        source_kind="authored_configuration",
        payload='{"allowed": [9000]}')
    replay = plan_runtime_value(
        router, behavior=behavior(), source_name="assigned_table",
        callback_params=[{"name": "world", "type": "example.World"}],
        required_java_type="java.util.Map",
        prior_plan=original,
        compiler_diagnostic="javac: cannot find symbol",
    )
    assert replay == original
    assert router.calls == []
    with pytest.raises(ValueError, match="REPAIR_PLAN_IDENTITY_DRIFT"):
        plan_runtime_value(
            router, behavior=behavior(), source_name="assigned_table",
            callback_params=[{"name": "world", "type": "example.World"}],
            required_java_type="long", prior_plan=original,
        )


def test_compiler_valid_map_mutation_cannot_be_used_as_a_gameplay_effect():
    b, source, _method, local = _java_with_data_producer()
    invalid = source.replace(
        "world.applyData(" + local + ");",
        local + '.put("unplanned", 5L);')
    # The put() call is Java-valid and looks like a mutation, but the map came
    # from Map.ofEntries() and cannot be written to at runtime.
    with pytest.raises(ValueError, match="IMMUTABLE_CONFIGURATION_MUTATED"):
        verify_materialized_runtime_values(
            invalid, [b],
            required_manifest={"b1": ["assigned_table"]},
            required_plans=_fixture_producer_plans(source),
        )


@pytest.mark.parametrize("which", ["alias", "nested", "predicate"])
def test_immutable_authored_data_cannot_be_mutated_through_alias_or_predicate(which):
    b, source, _method, local = _java_with_data_producer()
    if which == "alias":
        invalid = source.replace(
            "world.applyData(" + local + ");",
            "java.util.Map alias = " + local + "; alias.put(\"bad\", 3L);",
        )
    elif which == "nested":
        source = source.replace(
            'java.util.Map.entry("alpha", 1L)',
            'java.util.Map.entry("alpha", java.util.List.of(1L))',
        )
        invalid = source.replace(
            "world.applyData(" + local + ");",
            '((java.util.List)' + local + '.get("alpha")).add(3L);',
        )
    else:
        invalid = source.replace(
            "return " + local + '.containsKey("alpha");',
            "return " + local + '.put("alpha", 3L) != null;',
        )
    with pytest.raises(ValueError, match="IMMUTABLE_CONFIGURATION_MUTATED"):
        verify_materialized_runtime_values(
            invalid, [b],
            required_manifest={"b1": ["assigned_table"]},
            required_plans=_fixture_producer_plans(source),
        )


def test_explicit_mutable_copy_does_not_inherit_immutable_source_ownership():
    b, source, _method, local = _java_with_data_producer()
    copied = source.replace(
        "world.applyData(" + local + ");",
        "java.util.Map copy = new java.util.HashMap(" + local + ");"
        'copy.put("new", 5L); world.applyData(copy);',
    )
    verify_materialized_runtime_values(
        copied, [b],
        required_manifest={"b1": ["assigned_table"]},
        required_plans=_fixture_producer_plans(source),
    )


def test_detached_local_collection_mutation_is_not_a_gameplay_effect():
    b, source, _method, local = _java_with_data_producer()
    invalid = source.replace(
        "world.applyData(" + local + ");",
        "java.util.Map detached = new java.util.HashMap(" + local + ");"
        'detached.put("x", 3L);',
    )
    with pytest.raises(ValueError, match="NO_GAMEPLAY_EFFECT"):
        verify_materialized_runtime_values(
            invalid, [b], required_manifest={"b1": ["assigned_table"]},
            required_plans=_fixture_producer_plans(source),
        )




def test_host_member_feature_without_missing_runtime_reads_has_no_fake_plans():
    b = behavior(reads=())
    source = (
        'package example; public class Feature { '
        'private boolean matchesBehavior' + hashlib.sha256(b"b1").hexdigest()[:20]
        + '() { return true; } '
        'private boolean applyBehavior' + hashlib.sha256(b"b1").hexdigest()[:20]
        + '() { System.out.println("noop"); return true; } '
        '}'
    )
    # The obligation validator must accept an empty planned source set without
    # requiring a synthetic {"b1": {}} record. These are neither runtime
    # source obligations nor proof of actual gameplay behavior.
    receipt = verify_materialized_runtime_values(
        source, [b], required_manifest={"b1": []}, required_plans={})
    assert receipt["producers"] == []
    assert receipt["runtime_verified"] is False


def test_unrelated_observe_runtime_helper_is_not_a_missing_data_producer():
    b, source, _name, _local = _java_with_data_producer()
    unrelated = "private boolean observeRuntimeForDiagnostics() { return true; }"
    with_helper = source.replace(
        "private java.util.Map", unrelated + "\nprivate java.util.Map", 1)
    receipt = verify_materialized_runtime_values(
        with_helper, [b],
        required_manifest={"b1": ["assigned_table"]},
        required_plans=_fixture_producer_plans(source),
    )
    assert len(receipt["producers"]) == 1
    assert not receipt["runtime_verified"]


def test_compiler_repair_may_not_change_authored_data_while_keeping_method_name():
    b, source, _method, _local = _java_with_data_producer()
    changed = source.replace('Map.entry("alpha", 1L)',
                             'Map.entry("alpha", 999L)')
    assert changed != source
    # Both classes compile and would have identical producer/consumer call
    # structure. Only the preserved original plan detects the data rewrite.
    with pytest.raises(ValueError, match="ORIGINAL_CONTENT_CHANGED"):
        verify_materialized_runtime_values(
            changed, [b], required_manifest={"b1": ["assigned_table"]},
            required_plans=_fixture_producer_plans(source),
        )


def test_runtime_configuration_rejects_copied_planner_envelope():
    from minecraft_mod_ai.source_runtime_values import _configuration_value
    import json

    worksheet_echo = {
        "behavior_id": "b1",
        "intent": "Use authored data as part of a real game effect",
        "trigger": "When an inspected game event occurs",
        "source_quote": "Use the authored game data",
        "runtime_state_reads": ["assigned_table"],
        "runtime_state_writes": None,
        "missing_value": "assigned_table",
        "saved_semantic_binding": {"binding": "world_state"},
        "available_source_records": [],
    }
    with pytest.raises(ValueError, match="SOURCE_RUNTIME_DATA_PROMPT_ECHO"):
        _configuration_value(json.dumps(worksheet_echo), "assigned_table", None)


def test_runtime_configuration_retries_rejected_data_then_journals_only_valid_value(tmp_path):
    from minecraft_mod_ai.construction_journal import JournaledConstructionRouter

    class SequenceRouter(DataRouter):
        def __init__(self):
            super().__init__()
            self.config_attempts = 0

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            if data_name.startswith("runtime_value_config_"):
                self.calls.append((data_name, messages, parameters))
                if data_name.endswith("_page_0"):
                    self.config_attempts += 1
                if "_attempt_0_" in data_name:
                    return _runtime_test_wire('{}', page_index=0)
                index = int(data_name.rsplit("_page_", 1)[1])
                return _runtime_test_wire('{"real_data": [1, 2, 3]}', page_index=index)
            return super().generate_structured_data(
                role, messages, data_name=data_name, parameters=parameters)

    spec = {"language": "java", "target_path": "src/main/java/example/World.java"}
    context = {"target": {"minecraft": "26.2"}, "prerequisite_hashes": {}}
    args = {"behavior": behavior(), "source_name": "assigned_table",
            "callback_params": [{"name": "world", "type": "example.World"}]}
    router = SequenceRouter()
    accepted = plan_runtime_value(
        JournaledConstructionRouter(router, tmp_path, spec, context), **args)
    assert accepted["java_type"] == "java.util.Map"
    assert '"real_data"' in accepted["expression"]
    assert router.config_attempts == 2
    # The failed draft never occupies a journal position. Replay takes the
    # accepted source without invoking the underlying model.
    replay = DataRouter(payload="should never be used")
    restored = plan_runtime_value(
        JournaledConstructionRouter(replay, tmp_path, spec, context), **args)
    assert restored == accepted
    assert replay.calls == []


def test_runtime_configuration_recovery_is_bounded_and_does_not_save_invalid_data(tmp_path):
    from minecraft_mod_ai.construction_journal import JournaledConstructionRouter
    spec = {"language": "java", "target_path": "src/main/java/example/World.java"}
    context = {"target": {"minecraft": "26.2"}, "prerequisite_hashes": {}}
    router = DataRouter(payload='{"x": [null]}')
    with pytest.raises(ValueError, match="SOURCE_DATA_"):
        plan_runtime_value(
            JournaledConstructionRouter(router, tmp_path, spec, context),
            behavior=behavior(), source_name="assigned_table",
            callback_params=[{"name": "world", "type": "example.World"}])
    # One valid root page, one rejected child page, and one child repair.
    assert sum(name.startswith("runtime_value_config_") for name, *_ in router.calls) == 3


def test_runtime_configuration_accepts_legitimate_event_data_but_not_copied_record_batch():
    from minecraft_mod_ai.source_runtime_values import _configuration_value
    import json

    authored = {"intent": "on tick", "trigger": "tick",
                "effects": "increase count", "source_quote": "mod design"}
    assert _configuration_value(
        json.dumps(authored), "event_rules", "java.util.Map",
        task={"requested_value_name": "event_rules"})["java_type"] == "java.util.Map"
    copied_records = [{"record_ref": "behavior_contract.inputs[0]",
                       "record": {"name": "calendar", "default": None}}]
    with pytest.raises(ValueError, match="SOURCE_RUNTIME_DATA_PROMPT_ECHO"):
        _configuration_value(
            json.dumps(copied_records), "calendar", "java.util.List")



def test_replay_34_copied_evidence_with_nested_null_is_rejected_as_prompt_echo():
    """Production (34) returned the evidence envelope, not season/calendar data.

    The shape matters, not the actual user's prompt or module identifiers.
    A nested null is a secondary defect: a copied planner transport is NEVER
    eligible to be interpreted as an authored Java Map.
    """
    from minecraft_mod_ai.source_runtime_values import _configuration_value
    import json

    source_name = "unbound_configuration"
    planner_transport = {
        "behavior_id": "feature-1",
        "intent": "Do the requested gameplay effect",
        "trigger": "When an actual event occurs",
        "effects": "A verified state transition must happen",
        "source_quote": "Generate an interactive mod with data",
        "runtime_state_reads": ["world_time", source_name],
        "runtime_state_writes": None,
        "missing_value": source_name,
        "saved_semantic_binding": {"binding": "world_state"},
        "verified_callback_parameters": [
            {"type": "net.minecraft.server.level.ServerLevel", "name": "world"}
        ],
        "available_source_records": [
            {"record_ref": "assets[%d]" % index,
             "record": {"kind": "registry", "purpose": "record " + "x" * 450}}
            for index in range(14)
        ],
    }
    copied = json.dumps(planner_transport, ensure_ascii=False)
    assert 7000 <= len(copied) <= 8192
    with pytest.raises(ValueError, match="SOURCE_RUNTIME_DATA_PROMPT_ECHO"):
        _configuration_value(copied, source_name, "java.util.Map")


def test_replay_34_host_rejects_echo_even_if_nested_null_is_removed():
    """A benign-looking echo must not be accepted as gameplay configuration."""
    from minecraft_mod_ai.source_runtime_values import _configuration_value
    import json

    fake_model_response = {
        "behavior_id": "feature-1",
        "missing_value": "value_1",
        "saved_semantic_binding": {"binding": "world_state"},
        "verified_callback_parameters": [{"type": "example.Level", "name": "world"}],
        "available_source_records": [
            {"record_ref": "asset[0]", "record": {"kind": "registry"}}
        ],
        "runtime_state_reads": ["value_1"],
        "runtime_state_writes": [],
    }
    with pytest.raises(ValueError, match="SOURCE_RUNTIME_DATA_PROMPT_ECHO"):
        _configuration_value(json.dumps(fake_model_response), "value_1", None)


def test_runtime_symbolic_scalar_is_rejected_by_host_required_map_contract_and_replays(tmp_path):
    from minecraft_mod_ai.construction_journal import JournaledConstructionRouter

    class SymbolicThenRows(DataRouter):
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.calls.append((data_name, messages, parameters))
            if data_name.startswith("runtime_value_kind_"):
                return {"source_kind": "authored_configuration"}
            if data_name.startswith("runtime_value_format_"):
                return {"format": "json_data"}
            if "_attempt_0_" in data_name:
                return {
                    "root_kind": "string", "root_text": "registry_identifier",
                    "nodes": [], "has_more": False,
                }
            index = int(data_name.rsplit("_page_", 1)[1])
            return _runtime_test_wire(
                '{"spring":["crop_a","crop_b"],"winter":["crop_c"]}',
                page_index=index)

    spec = {"language": "java", "target_path": "src/main/java/example/Foo.java"}
    context = {"target": {"minecraft": "26.2"}, "prerequisite_hashes": {}}
    args = {
        "behavior": behavior(), "source_name": "season_data",
        "callback_params": [{"name": "world", "type": "example.World"}],
        "required_java_type": "java.util.Map",
    }
    router = SymbolicThenRows()
    result = plan_runtime_value(
        JournaledConstructionRouter(router, tmp_path, spec, context), **args)
    assert result["java_type"] == "java.util.Map"
    assert 'java.util.Map.entry("spring", java.util.List.of(' in result["expression"]
    assert result["runtime_verified"] is False
    assert sum(n.startswith("runtime_value_config_") for n, *_ in router.calls) > 2
    replay = DataRouter(payload="unused")
    assert plan_runtime_value(
        JournaledConstructionRouter(replay, tmp_path, spec, context), **args) == result
    assert replay.calls == []


@pytest.mark.parametrize("malformed", [
    {"root_kind": "map", "root_text": "", "nodes": [
        {"key": "k", "kind": "string", "text": "a"},
        {"key": "k", "kind": "string", "text": "b"},
    ], "has_more": False},
    {"root_kind": "map", "root_text": "", "nodes": [
        {"key": "", "kind": "string", "text": "invalid map key"},
    ], "has_more": False},
    {"root_kind": "map", "root_text": "", "nodes": [
        {"key": "a", "kind": "map", "text": "invalid container text"},
    ], "has_more": False},
    {"root_kind": "map", "root_text": "", "nodes": [
        {"key": "a", "kind": "null", "text": ""},
    ], "has_more": False},
    {"root_kind": "number", "root_text": "NaN", "nodes": [],
     "has_more": False},
])
def test_runtime_model_rejects_invalid_typed_tree_before_journaling(malformed):
    from minecraft_mod_ai.structured_output import StructuredOutputValidationError

    class MalformedRouter(DataRouter):
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            if data_name.startswith("runtime_value_config_"):
                return malformed
            return super().generate_structured_data(
                role, messages, data_name=data_name, parameters=parameters)

    with pytest.raises((ValueError, StructuredOutputValidationError)):
        plan_runtime_value(
            MalformedRouter(), behavior=behavior(), source_name="assigned_table",
            callback_params=[{"name": "world", "type": "example.World"}])


def test_runtime_page_schema_is_closed_and_within_decoder_budget():
    from minecraft_mod_ai.source_platform_data_compiler import _SOURCE_DATA_PAGE_SCHEMA
    from minecraft_mod_ai.model_output_atomicity_contract import (
        assert_atomic_model_schema, effective_structured_output_token_ceiling)
    assert_atomic_model_schema(_SOURCE_DATA_PAGE_SCHEMA, surface="runtime-page")
    assert effective_structured_output_token_ceiling(_SOURCE_DATA_PAGE_SCHEMA) <= 4096



def test_repeated_rejected_runtime_data_cannot_consume_long_retry_sequence():
    class AlwaysBadData(DataRouter):
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.calls.append((data_name, messages, parameters))
            if data_name.startswith("runtime_value_kind_"):
                return {"source_kind": "authored_configuration"}
            if data_name.startswith("runtime_value_format_"):
                return {"format": "json_data"}
            return {
                "root_kind":"map", "root_text":"",
                "nodes":[],
                "has_more":False,
            }

    router = AlwaysBadData()
    with pytest.raises(ValueError, match="SOURCE_DATA_PAGE_NO_SEMANTIC_PROGRESS"):
        plan_runtime_value(
            router, behavior=behavior(), source_name="some_data",
            callback_params=[{"name": "world", "type": "example.World"}])
    assert sum(name.startswith("runtime_value_config_") for name, *_ in router.calls) == 2


def test_production_36_recursive_tree_echo_is_not_a_valid_typed_model_page():
    from minecraft_mod_ai.source_platform_data_compiler import _SOURCE_DATA_PAGE_SCHEMA
    from minecraft_mod_ai.fixed_template_generation import _validate_native_arguments
    from minecraft_mod_ai.structured_output import StructuredOutputValidationError
    repeated = [{"path": "", "kind": "object", "text": ""}]
    repeated.extend({"path": f"/nodes/{i}", "kind": "object", "text": ""}
                    for i in range(511))
    with pytest.raises((StructuredOutputValidationError, ValueError)):
        _validate_native_arguments({
            "root_kind":"map", "root_text":"", "nodes": repeated, "has_more":False,
        }, _SOURCE_DATA_PAGE_SCHEMA)


def test_explicit_world_state_read_cannot_be_recast_as_author_configuration():
    """An existing runtime owner wins over the model's guessed data kind."""
    router = DataRouter(source_kind="authored_configuration")
    with pytest.raises(ValueError, match="SOURCE_RUNTIME_VALUE_SEMANTIC_UNVERIFIED"):
        plan_runtime_value(
            router, behavior=behavior(reads=("assigned_table",)),
            source_name="assigned_table", binding={"binding": "world_state"},
            callback_params=[{"name": "world", "type": "example.World"}],
            symbols={})
    assert router.calls == []


def test_saved_static_data_cannot_replace_explicit_world_state_owner():
    source = plan_runtime_value(
        DataRouter(), behavior=behavior(), source_name="assigned_table",
        callback_params=[{"name": "world", "type": "example.World"}])
    with pytest.raises(ValueError, match="REPAIR_RUNTIME_OWNER_AS_CONFIGURATION"):
        plan_runtime_value(
            DataRouter(), behavior=behavior(), source_name="assigned_table",
            callback_params=[{"name": "world", "type": "example.World"}],
            binding={"binding": "world_state"},
            required_java_type=source["java_type"], prior_plan=source)


def test_provisional_unbound_read_can_materialize_typed_authored_data():
    binding = {
        "original_name": "season_boundaries",
        "binding": "world_state",
        "observation": "season_boundaries",
        "semantic_status": "host_classified_unbound_read",
    }
    assert requires_live_observer_binding(binding) is False
    router = DataRouter(payload='{"first": 0, "second": 24000}')
    authored = plan_runtime_value(
        router, behavior=behavior(reads=("season_boundaries",)),
        source_name="season_boundaries", binding=binding,
        callback_params=[{"name": "server", "type": "example.Server"}],
    )
    assert authored["provenance"] == "model_authored_configuration_unverified"
    assert authored["java_type"] == "java.util.Map"
    assert any(name.startswith("runtime_value_kind_") for name, *_ in router.calls)
    replay = plan_runtime_value(
        DataRouter(), behavior=behavior(reads=("season_boundaries",)),
        source_name="season_boundaries", binding=binding,
        callback_params=[{"name": "server", "type": "example.Server"}],
        prior_plan=authored, required_java_type="java.util.Map",
    )
    assert replay == authored


@pytest.mark.parametrize("binding", [
    {"binding": "world_state", "semantic_status": "host_native_runtime_owner"},
    {"binding": "world_state", "semantic_status": "model_authored_unverified"},
    {"binding": "world_state"},
    {"verified_symbol_ref": "example.World#getWorldTime"},
])
def test_actual_runtime_owner_does_not_fall_back_to_authored_data(binding):
    assert requires_live_observer_binding(binding) is True
    router = DataRouter(source_kind="authored_configuration")
    with pytest.raises(ValueError, match="SOURCE_RUNTIME_VALUE_"):
        plan_runtime_value(
            router, behavior=behavior(reads=("assigned_table",)),
            source_name="assigned_table", binding=binding,
            callback_params=[{"name": "world", "type": "example.World"}],
        )
    assert [name for name, *_ in router.calls if name.startswith(
        "runtime_value_kind_") or name.startswith("runtime_value_config_")] == []


def test_native_clock_with_legacy_provisional_binding_cannot_be_authored_constant():
    binding = {
        "original_name": "game_time", "binding": "world_state",
        "observation": "game_time",
        "semantic_status": "host_classified_unbound_read",
    }
    assert requires_live_observer_binding(binding)
    router = DataRouter(source_kind="authored_configuration",
                        expression="server.overworld().getGameTime()")
    symbols = {
        "example.Server": {"kind": "CLASS", "owner": "example.Server"},
        "example.World": {"kind": "CLASS", "owner": "example.World"},
        "world": {"kind": "METHOD", "owner": "example.Server",
                  "name": "overworld", "access": 1,
                  "parameters": [], "return_type": "example.World"},
        "clock": {"kind": "METHOD", "owner": "example.World",
                  "name": "getGameTime", "access": 1,
                  "parameters": [], "return_type": "long"},
    }
    result = plan_runtime_value(
        router, behavior=behavior(reads=("game_time",)),
        source_name="game_time", binding=binding,
        callback_params=[{"name": "server", "type": "example.Server"}],
        symbols=symbols,
    )
    assert result["provenance"] == "host_composed_inspected_source_unverified"
    assert result["java_type"] == "long"
    assert result["expression"] == "server.overworld().getGameTime()"
    assert not any(name.startswith("runtime_value_kind_")
                   or name.startswith("runtime_value_config_")
                   for name, *_ in router.calls)


@pytest.mark.parametrize(("source_name", "writes"), [
    ("game_time", ()),
    ("assigned_table", ("assigned_table",)),
])
def test_repair_cannot_replay_authored_data_as_native_or_writable_state(source_name, writes):
    original = {
        "name": runtime_value_method("b1", source_name),
        "source_name": source_name,
        "java_type": "java.util.Map",
        "provenance": "model_authored_configuration_unverified",
    }
    with pytest.raises(ValueError, match="REPAIR_RUNTIME_OWNER_AS_CONFIGURATION"):
        plan_runtime_value(
            DataRouter(), behavior=behavior(reads=(source_name,), writes=writes),
            source_name=source_name,
            callback_params=[{"name": "world", "type": "example.World"}],
            prior_plan=original, required_java_type="java.util.Map",
        )


def test_runtime_live_classification_does_not_reject_authored_configuration():
    from minecraft_mod_ai.source_runtime_values import required_live_runtime_reads
    scope = behavior(reads=("authored_table", "verified_source", "world_game_time"))
    bindings = {
        "authored_table": {
            "binding": "world_state",
            "original_name": "authored_table",
            "semantic_status": "host_classified_unbound_read",
        },
        "verified_source": {
            "binding": "world_state",
            "original_name": "verified_source",
            "semantic_status": "host_native_runtime_owner",
        },
        "world_game_time": {
            "binding": "world_state",
            "original_name": "world_game_time",
            "semantic_status": "host_classified_unbound_read",
        },
    }
    # The first item remains a design/configuration candidate; both real
    # runtime observations must have inspected producers on the callback.
    assert required_live_runtime_reads(scope, bindings) == (
        "verified_source", "world_game_time")
    # Without an observed live source, a generic configuration label is not
    # silently promoted to a native world read.
    assert required_live_runtime_reads(behavior(reads=("authored_table",)), {}) == ()

@pytest.mark.parametrize("replacement", [
    {"expression": None},
    {"expression": 3},
    {"provenance": None},
    {"name": []},
])
def test_source_receipt_rejects_invalid_recorded_producer_plan_before_java_traversal(replacement):
    b, source, _, _ = _java_with_data_producer()
    plans = _fixture_producer_plans(source)
    plans["b1"]["assigned_table"].update(replacement)
    with pytest.raises(ValueError, match="SOURCE_RUNTIME_VALUE_ORIGINAL_PLAN_INVALID"):
        verify_materialized_runtime_values(
            source, [b], required_manifest={"b1": ["assigned_table"]},
            required_plans=plans,
        )



def test_canonical_source_value_needs_no_second_model_inference():
    """Source-owned typed data is compiled directly, not re-invented by 9B."""
    from minecraft_mod_ai.source_runtime_values import plan_runtime_value

    class NeverGenerate:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("already-authored source data must not be regenerated")

    original = {
        "behavior_id": "rule-1", "requirement_id": "req-1",
        "source_quote": "Use a prepared collection",
        "intent": "Consume the source", "effects": "Apply data",
        "runtime_state_reads": ["collection"], "runtime_state_writes": [],
    }
    materialized = [{
        "record_ref": "resources_and_ui.data_resources[2]",
        "record": {
            "source_requirement_id": "req-1",
            "source_value_name": "collection",
            "source_value": {"items": ["source-one", "source-two"]},
        },
    }]
    result = plan_runtime_value(
        NeverGenerate(), behavior=original, source_name="collection",
        callback_params=[{"name": "world", "type": "example.World"}],
        source_records=materialized, required_java_type="java.util.Map",
    )
    assert result["java_type"] == "java.util.Map"
    assert result["provenance"] == "bound_canonical_source_value_unverified"
    assert result["source_record_ref"] == "resources_and_ui.data_resources[2]"
    assert '"source-one"' in result["expression"]
    assert result["runtime_verified"] is False


def test_canonical_value_binding_rejects_ambiguous_and_wrong_source_owners():
    from minecraft_mod_ai.source_runtime_values import plan_runtime_value

    class NeverGenerate:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("bad source evidence must not become a model guess")

    b = {
        "behavior_id": "rule-1", "requirement_id": "req-1",
        "source_quote": "Use configured rate",
        "intent": "Apply", "effects": "Apply",
        "runtime_state_reads": ["rate"], "runtime_state_writes": [],
    }
    entry = {
        "record_ref": "resources_and_ui.data_resources[0]",
        "record": {
            "source_requirement_id": "req-1",
            "source_value_name": "rate", "source_value": 42,
        },
    }
    with pytest.raises(ValueError, match="MULTIPLE_OWNERS"):
        plan_runtime_value(
            NeverGenerate(), behavior=b, source_name="rate",
            callback_params=[], source_records=[
                entry, {**entry, "record_ref": "resources_and_ui.data_resources[1]"}],
        )
    with pytest.raises(ValueError, match="OWNER_MISMATCH"):
        plan_runtime_value(
            NeverGenerate(), behavior=b, source_name="rate",
            callback_params=[], source_records=[{
                **entry, "record": {**entry["record"], "source_requirement_id": "req-2"},
            }],
        )
