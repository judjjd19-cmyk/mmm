"""General producer ABI regression tests; no gameplay-specific labels."""
import json
import shutil
import subprocess

import pytest

from minecraft_mod_ai.source_producer_abi import (
    compile_storage, plan_source_producer, project_owned_members, reader_expression,
    storage_field, storage_reader, storage_types, verify_storage_write,
)
from minecraft_mod_ai.source_owned_producers import build_source_producer_units
from minecraft_mod_ai.source_platform_member_units import source_platform_units, verify_source_platform_source
from minecraft_mod_ai.construction_java_context import scoped_java_member_messages

ATOM = {"method": "produceSourcePart0123456789abcdef0123", "atomic_ref": "records[0]"}


def test_type_ids_never_admit_json_object_or_guessed_java_types():
    types = storage_types([{"type": "object"}, {"type": "java.lang.Object"},
                           {"type": "example.Item"}])
    assert "object" not in types and "java.lang.Object" not in types
    assert "example.Item" in types
    with pytest.raises(ValueError, match="UNBOUND_TYPE"):
        compile_storage(ATOM, "list", ("object",), [0])
    with pytest.raises(ValueError, match="TYPE_SELECTION"):
        compile_storage(ATOM, "map", types, [0])
    with pytest.raises(ValueError, match="TYPE_SELECTION"):
        compile_storage(ATOM, "list", types, [len(types)])
    with pytest.raises(ValueError, match="TYPE_SELECTION"):
        compile_storage(ATOM, "list", types, [False])


@pytest.mark.parametrize("mode,indices,expected", [
    ("list", [0], "java.util.List<java.lang.String>"),
    ("set", [2], "java.util.Set<java.lang.Integer>"),
    ("map", [0, 2], "java.util.Map<java.lang.String, java.lang.Integer>"),
])
def test_storage_declaration_and_read_abi_compile_in_jvm(tmp_path, mode, indices, expected):
    plan = compile_storage(ATOM, mode, storage_types([]), indices)
    assert plan["java_type"] == expected
    assert storage_field(plan)["static"] and storage_field(plan)["final"]
    assert storage_reader(plan)["return_type"] == expected
    if not shutil.which("javac") or not shutil.which("java"):
        pytest.skip("requires JDK")
    field, reader = plan["field"], plan["reader"]
    first, second = {
        "list": ('add("a")', 'add("b")'),
        "set": ("add(1)", "add(2)"),
        "map": ('put("a", 1)', 'put("b", 2)'),
    }[mode]
    source = f"""
    public class StorageTest {{
        private static final {expected} {field} = {plan["initializer"]};
        public static {expected} {reader}() {{ return {reader_expression(plan)}; }}
        public static void main(String[] args) {{
            {field}.{first};
            var first = {reader}();
            {field}.{second};
            if (first.size() != 1 || {reader}().size() != 2)
                throw new AssertionError();
            try {{ first.clear(); throw new AssertionError(); }}
            catch (UnsupportedOperationException expected) {{}}
        }}
    }}
    """
    path = tmp_path / "StorageTest.java"
    path.write_text(source, encoding="utf-8")
    subprocess.run(["javac", str(path)], check=True, capture_output=True, text=True)
    subprocess.run(["java", "-cp", str(tmp_path), "StorageTest"],
                   check=True, capture_output=True, text=True)


def test_producer_scope_keeps_real_owner_storage_not_lifecycle_methods():
    members = [
        {"owner": "Producer", "kind": "method", "name": "run", "signature": "void run()"},
        {"owner": "Producer", "kind": "field", "name": "values", "signature": "static java.util.List values"},
        {"owner": "Producer", "kind": "method", "name": "readSourcePartX", "signature": "List readSourcePartX()"},
        {"owner": "Producer", "kind": "method", "name": "other", "signature": "void other()"},
        {"owner": "Another", "kind": "field", "name": "values", "signature": "int values"},
    ]
    frame = {"kind": "method", "prefix": "void run() {", "suffix": "}",
             "host_single_source_record": "records[0]", "host_source_producer_owner": "Producer"}
    task = {"host_signature": "void run()", "declared_member_api": members,
            "response_source_frame": frame}
    projected = scoped_java_member_messages(
        [{"role": "user", "content": json.dumps(task)}], frame)
    out = json.loads(projected[-1]["content"])
    assert out["declared_member_api"] == members[:3]
    assert project_owned_members(members, owner=None, signature="void run()") == members[:1]


@pytest.mark.parametrize("body", [
    "Other.initialize();", "return;",
    "if (false) { FIELD.add(1); }",
    "java.util.List FIELD = new java.util.ArrayList(); FIELD.add(1);",
    "Other.FIELD.add(1);",
])
def test_detached_or_unreachable_mutations_cannot_discharge_typed_output(body):
    plan = compile_storage(ATOM, "list", storage_types([]), [2])
    field = plan["field"]
    with pytest.raises(ValueError, match="SOURCE_STORAGE_"):
        verify_storage_write(body.replace("FIELD", field), plan, "Producer")
    verify_storage_write(field + ".add(1);", plan, "Producer")


def test_storage_planner_has_closed_choices_and_host_owned_names(monkeypatch):
    import minecraft_mod_ai.runtime_registry_projection as projection
    monkeypatch.setattr(projection, "_fields", lambda _: [{
        "type": "example.Token", "ref": "example.Tokens#A",
        "owner": "example.Tokens", "name": "A", "source_hash": "a" * 64,
    }])
    units = source_platform_units([{"record_ref": "resources_and_ui.assets[0]",
        "record": {"kind": "data", "purpose": "Produce values; publish the result",
                   "source_requirement_id": "r"}}], side="COMMON")
    unit = build_source_producer_units(units)[0]
    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            payload = json.loads(messages[-1]["content"])
            if "mode" in parameters["properties"]:
                assert payload["registered_operands"] == [{
                    "type": "example.Token", "ref": "example.Tokens#A",
                    "owner": "example.Tokens", "name": "A", "source_hash": "a" * 64,
                }]
                assert payload["inspected_native_operations"] == []
                return {"mode": "list" if payload["source_atom"]["atomic_ref"].endswith("#part0")
                        else "native_operation"}
            if "population" in parameters["properties"]:
                return {"population": "registered_values"}
            if "count" in parameters["properties"]:
                return {"count": 1}
            if "index" in parameters["properties"]:
                return {"index": 0}
            types = dict(payload["available_types"])
            return {"type_index": next(i for i, t in types.items() if t == "example.Token")}
    parts = plan_source_producer(Router(), unit, [])
    assert len(parts["fields"]) == 1
    assert parts["fields"][0]["type"] == "java.util.List<example.Token>"
    assert len(parts["methods"]) == 3
    assert parts["methods"][0]["host_storage_write"]["field"] == parts["fields"][0]["name"]
    assert all(p["static"] for p in parts["methods"])
    plan = parts["methods"][0]["host_storage_write"]
    assert plan["registered_writes"] == [plan["field"] + ".add(example.Tokens.A);"]


@pytest.mark.parametrize("mode,indices,write", [
    ("list", [2], ".add(1);"),
    ("set", [2], ".add(1);"),
    ("map", [0, 2], '.put("key", 1);'),
    ("map_list", [0, 2], '.computeIfAbsent("key", key -> new java.util.ArrayList<>()).add(1);'),
    ("map_set", [0, 2], '.computeIfAbsent("key", key -> new java.util.LinkedHashSet<>()).add(1);'),
])
def test_storage_proof_rejects_detached_read_and_accepts_connected_later_effect(mode, indices, write):
    from minecraft_mod_ai.source_owned_producers import source_producer_owner
    records = [{"record_ref": "resources_and_ui.assets[0]",
        "record": {"kind": "data", "purpose": "Produce values; publish the result",
                   "source_requirement_id": "r"}}]
    units = source_platform_units(records, side="COMMON")
    support = build_source_producer_units(units)[0]
    owner = source_producer_owner(records[0]["record_ref"], records[0]["record"])
    first, second = support["host_source_producer"]["atoms"]
    plan = compile_storage(first, mode, storage_types([]), indices)
    field, reader = plan["field"], plan["reader"]
    links = "\n".join(
        "private void " + u["name"] + "() { " + owner + "." +
        u["host_source_producer_link"]["method"] + "(); }" for u in units)
    calls = ["this." + u["name"] + "();" for u in units]
    spec = {"side": "COMMON", "bindings": {"request_feature_entrypoint": True,
        "class_name": "Generic", "source_platform_records_json": json.dumps(records)}}
    def source(effect, *, reversed_order=False, populate=True):
        init = " ".join(reversed(calls) if reversed_order else calls)
        producer_write = field + write if populate else ""
        return f"""
        public class Generic {{
            public void onInitialize() {{ {init} }}
            {links}
            private static class {owner} {{
                private static final {plan["java_type"]} {field} = {plan["initializer"]};
                private static void {first["method"]}() {{ {producer_write} }}
                public static {plan["java_type"]} {reader}() {{ return {reader_expression(plan)}; }}
                private static void {second["method"]}() {{ {effect} }}
            }}
        }}
        """
    with pytest.raises(ValueError, match="SOURCE_STORAGE_CONSUMER_UNCONNECTED"):
        verify_source_platform_source(source('ExternalSource.put("ignored", 1);'), spec)
    effect = 'ExternalSource.put("values", ' + owner + "." + reader + "());"
    proof = verify_source_platform_source(source(effect), spec)
    assert len(proof["records"]) == 2 and proof["runtime_verified"] is False
    with pytest.raises(ValueError, match="SOURCE_STORAGE_CONSUMER_UNCONNECTED"):
        verify_source_platform_source(source(effect, reversed_order=True), spec)
    with pytest.raises(ValueError, match="SOURCE_STORAGE_OUTPUT_NOT_WRITTEN"):
        verify_source_platform_source(source(effect, populate=False), spec)


def test_registered_population_uses_only_bound_refs_and_types():
    from minecraft_mod_ai.source_producer_abi import (
        registered_population_candidates, compile_registered_population,
    )
    fields = [{"type": "example.Token", "ref": "example.Tokens#" + name,
               "owner": "example.Tokens", "name": name, "source_hash": "a" * 64}
              for name in ("A", "B")]
    types = storage_types(fields)
    plan = compile_storage(ATOM, "list", types, [types.index("example.Token")])
    candidates = registered_population_candidates(plan, fields)
    assert compile_registered_population(plan, candidates, [[1], [0]]) == [
        plan["field"] + ".add(example.Tokens.B);", plan["field"] + ".add(example.Tokens.A);"]
    with pytest.raises(ValueError, match="KEY_DUPLICATE"):
        compile_registered_population(plan, candidates, [[0], [0]])
    with pytest.raises(ValueError, match="SELECTION_INVALID"):
        compile_registered_population(plan, candidates, [[2]])


def test_producer_operation_catalog_uses_exact_record_and_verified_native_abi():
    from minecraft_mod_ai.source_producer_abi import producer_operation_catalog
    atom = {"record_ref": "resources_and_ui.registries[0]",
            "record": {"kind": "registry", "purpose": "Register values"}}
    symbols = {"actual": {"kind": "METHOD", "owner": "net.minecraft.core.Registry",
               "name": "register", "static": True, "access": 1,
               "return_type": "java.lang.Object", "parameters": ["java.lang.Object"]},
               "unrelated": {"kind": "METHOD", "owner": "example.Other",
               "name": "register", "static": True, "access": 1}}
    catalogue = producer_operation_catalog(atom, [], symbols)
    assert [x["symbol_id"] for x in catalogue["inspected_native_operations"]] == ["actual"]
    assert producer_operation_catalog(
        {**atom, "record_ref": "resources_and_ui.assets[0]"}, [], symbols
    )["inspected_native_operations"] == []
    with pytest.raises(ValueError, match="OPERAND_CATALOGUE_INVALID"):
        producer_operation_catalog(atom, [{"ref": "fabricated", "type": "example.Token"}], symbols)


def test_unresolved_operation_is_not_replaced_with_an_unproven_producer():
    units = source_platform_units([{"record_ref": "resources_and_ui.assets[0]",
        "record": {"kind": "data", "purpose": "Produce a value",
                   "source_requirement_id": "r"}}], side="COMMON")
    unit = build_source_producer_units(units)[0]
    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            payload = json.loads(messages[-1]["content"])
            assert payload["registered_operands"] == []
            assert payload["inspected_native_operations"] == []
            return {"mode": "source_required"}
    with pytest.raises(ValueError, match="SOURCE_PRODUCER_ABI_UNRESOLVED"):
        plan_source_producer(Router(), unit, [], symbols={})


@pytest.mark.parametrize("mode,inner,operation", [
    ("map_list", "List", "ArrayList"), ("map_set", "Set", "LinkedHashSet"),
])
def test_nested_storage_preserves_types_and_deep_snapshot(tmp_path, mode, inner, operation):
    plan = compile_storage(ATOM, mode, storage_types([]), [0, 2])
    assert plan["java_type"] == "java.util.Map<java.lang.String, java.util." + inner + "<java.lang.Integer>>"
    field, reader = plan["field"], plan["reader"]
    write = field + '.computeIfAbsent("key", key -> new java.util.' + operation + '<>()).add(1);'
    verify_storage_write(write, plan, "Nested")
    with pytest.raises(ValueError, match="OUTPUT_NOT_WRITTEN"):
        verify_storage_write(field + '.computeIfAbsent("key", key -> new java.util.' + operation + '<>());', plan, "Nested")
    if not shutil.which("javac") or not shutil.which("java"):
        pytest.skip("requires JDK")
    source = f"""
    public class Nested {{
        private static final {plan["java_type"]} {field} = {plan["initializer"]};
        public static {plan["java_type"]} {reader}() {{ return {reader_expression(plan)}; }}
        public static void main(String[] args) {{
            {write}
            var snapshot = {reader}();
            {field}.get("key").add(2);
            if (snapshot.get("key").size() != 1 || {reader}().get("key").size() != 2)
                throw new AssertionError();
            try {{ snapshot.get("key").clear(); throw new AssertionError(); }}
            catch (UnsupportedOperationException expected) {{}}
        }}
    }}
    """
    path = tmp_path / "Nested.java"
    path.write_text(source, encoding="utf-8")
    subprocess.run(["javac", str(path)], check=True, capture_output=True, text=True)
    subprocess.run(["java", "-cp", str(tmp_path), "Nested"], check=True, capture_output=True, text=True)


def test_only_explicit_preceding_cross_owner_reader_is_visible():
    members = [
        {"owner": "Earlier", "kind": "method", "name": "readSourcePartA", "signature": "List readSourcePartA()"},
        {"owner": "Later", "kind": "method", "name": "readSourcePartB", "signature": "List readSourcePartB()"},
        {"owner": "Current", "kind": "method", "name": "run", "signature": "void run()"},
    ]
    assert project_owned_members(members, owner="Current", signature="void run()",
                                 readers=[members[0]]) == [members[0], members[2]]


def test_unresolved_primary_route_materializes_new_operand_first_producer(monkeypatch):
    import minecraft_mod_ai.runtime_registry_projection as projection
    rows = [
        {"type": "example.Token", "ref": "materialized:example.Tokens#" + name,
         "owner": "example.Tokens", "name": name, "source_hash": "a" * 64}
        for name in ("A", "B")
    ]
    monkeypatch.setattr(projection, "_fields", lambda _: rows)
    units = source_platform_units([{"record_ref": "resources_and_ui.assets[0]",
        "record": {"kind": "data", "purpose": "Create a collection of registered tokens",
                   "source_requirement_id": "r"}}], side="COMMON")
    unit = build_source_producer_units(units)[0]
    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            props = parameters["properties"]
            if "mode" in props:
                return {"mode": "source_required"}
            if "shape" in props:
                return {"shape": "list"}
            if "operand" in props:
                return {"operand": 0}
            if "count" in props:
                return {"count": 2}
            if "index" in props:
                return {"index": props["index"]["enum"][0]}
            raise AssertionError(data_name)
    parts = plan_source_producer(Router(), unit, [])
    plan = parts["methods"][0]["host_storage_write"]
    assert plan["recovery"]["runtime_verified"] is False
    assert plan["java_type"] == "java.util.List<example.Token>"
    assert plan["registered_writes"] == [
        plan["field"] + ".add(example.Tokens.A);",
        plan["field"] + ".add(example.Tokens.B);",
    ]


@pytest.mark.parametrize("effect,expected", [
    ("External.publish(Producer.READER());", True),
    ("var values = Producer.READER(); External.publish(values);", True),
    ("Other.READER(); External.publish(Other.READER());", False),
    ("if (false) { External.publish(Producer.READER()); } External.publish(Other.READER());", False),
    ("var values = Producer.READER(); values = Other.READER(); External.publish(values);", False),
    ("var values = Producer.READER(); values.clear();", False),
    ("return; External.publish(Producer.READER());", False),
])
def test_consumer_dataflow_is_exact_and_reachable(effect, expected):
    from minecraft_mod_ai.java_region_parser import _parse
    from minecraft_mod_ai.source_producer_abi import _consumes_source_output
    plan = compile_storage(ATOM, "list", storage_types([]), [2])
    effect = effect.replace("READER", plan["reader"])
    raw, root = _parse("class Consumer { void run() { " + effect + " } }")
    method = root.named_children[0].child_by_field_name("body").named_children[0]
    assert _consumes_source_output(raw, method.child_by_field_name("body"),
        owner="Producer", plan=plan, consumer_owner="Consumer") is expected


def test_mixed_population_compiles_typed_keys_and_actual_objects():
    from minecraft_mod_ai.source_producer_values import compile_mixed_population, scalar_expression
    from minecraft_mod_ai.source_producer_abi import registered_population_candidates
    rows = [{"type": "example.Token", "ref": "materialized:example.Tokens#A",
             "owner": "example.Tokens", "name": "A", "source_hash": "a" * 64}]
    types = storage_types(rows)
    plan = compile_storage(ATOM, "map_list", types, [0, types.index("example.Token")])
    inputs = registered_population_candidates(plan, rows)
    entries = [[{"origin": "new_unverified_game_design", "value": "group"},
                {"origin": "registered", "index": 0, "ref": rows[0]["ref"]}]]
    writes = compile_mixed_population(plan, inputs, entries)
    assert writes == [plan["field"] +
        '.computeIfAbsent("group", key -> new java.util.ArrayList<>()).add(example.Tokens.A);']
    verify_storage_write(writes[0], plan, "Producer")
    with pytest.raises(ValueError, match="IDENTITY_INVALID"):
        compile_mixed_population(plan, inputs, [[entries[0][0],
            {**entries[0][1], "ref": "invented"}]])
    with pytest.raises(ValueError, match="INTEGER_INVALID"):
        scalar_expression("java.lang.Integer", "System.exit(0)")
    assert scalar_expression("java.lang.String", 'a"b') == '"a\\"b"'


@pytest.mark.parametrize("requested_count", [3, 256])
def test_large_recovery_uses_declared_cardinality_and_small_next_atom_context(monkeypatch, requested_count):
    """A 20-by-20 domain must not become a model-authored Cartesian sweep."""
    import minecraft_mod_ai.runtime_registry_projection as projection
    rows = [
        {"type": "example.Token", "ref": "materialized:example.registry.RegisteredTokens#TOKEN_" + str(i),
         "owner": "example.registry.RegisteredTokens", "name": "TOKEN_" + str(i),
         "source_hash": "a" * 64}
        for i in range(20)
    ]
    monkeypatch.setattr(projection, "_fields", lambda _: rows)
    units = source_platform_units([{"record_ref": "resources_and_ui.assets[0]",
        "record": {"kind": "data", "purpose": "Produce related values; publish the result",
                   "source_requirement_id": "r"}}], side="COMMON")
    unit = build_source_producer_units(units)[0]
    sizes = []
    actions = []
    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            props = parameters["properties"]
            content = messages[-1]["content"]
            payload = json.loads(content)
            sizes.append(len(content.encode("utf-8")))
            actions.append(data_name)
            assert "candidate_entries" not in payload
            if "mode" in props:
                if payload["source_atom"]["atomic_ref"].endswith("#part0"):
                    return {"mode": "source_required"}
                previous = payload["existing_output_contracts"]
                assert len(previous) == 1
                assert previous[0]["entry_count"] == requested_count
                assert previous[0]["java_type"] == "java.util.Map<example.Token, java.util.List<example.Token>>"
                assert "registered_inputs" not in previous[0]
                assert "registered_writes" not in previous[0]
                assert "registered_population" not in previous[0]
                return {"mode": "native_operation"}
            if "shape" in props:
                return {"shape": "map_list"}
            if "operand" in props:
                return {"operand": 0}
            if "count" in props:
                return {"count": requested_count}
            if "rows" in props:
                used = {tuple(row) for row in payload["accepted_entries"]}
                available = [(k, v) for k in range(20) for v in range(20)
                             if (k, v) not in used]
                return {"rows": [{"key": k, "value": v}
                                 for k, v in available[:payload["page_size"]]]}
            if "index" in props:
                return {"index": props["index"]["enum"][0]}
            raise AssertionError(data_name)
    parts = plan_source_producer(Router(), unit, [])
    plan = parts["methods"][0]["host_storage_write"]
    assert len(plan["registered_writes"]) == requested_count
    assert len({tuple(row) for row in plan["registered_population"]}) == requested_count
    remaining = requested_count - 1
    pages, remainder = divmod(remaining, 4)
    assert len(actions) == 6 + pages + (2 if remainder == 1 else bool(remainder))
    assert max(sizes) < 20000


def test_recovery_zero_cardinality_cannot_publish_seed(monkeypatch):
    import minecraft_mod_ai.runtime_registry_projection as projection
    rows = [{"type": "example.Token", "ref": "materialized:example.Tokens#A",
             "owner": "example.Tokens", "name": "A", "source_hash": "a" * 64}]
    monkeypatch.setattr(projection, "_fields", lambda _: rows)
    units = source_platform_units([{"record_ref": "resources_and_ui.assets[0]",
        "record": {"kind": "data", "purpose": "Produce linked values",
                   "source_requirement_id": "r"}}], side="COMMON")
    unit = build_source_producer_units(units)[0]
    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            props = parameters["properties"]
            if "mode" in props:
                return {"mode": "source_required"}
            if "shape" in props:
                return {"shape": "list"}
            if "operand" in props:
                return {"operand": 0}
            if "count" in props:
                return {"count": 0}
            raise AssertionError("Unresolved mapping must not select entries")
    with pytest.raises(ValueError, match="SOURCE_PRODUCER_ABI_UNRESOLVED"):
        plan_source_producer(Router(), unit, [])


def test_registered_page_duplicate_is_rejected_before_advancing():
    from minecraft_mod_ai.source_producer_abi import _select_registered_entries
    rows = [{"type": "example.Token", "ref": f"example.Tokens#{name}",
             "owner": "example.Tokens", "name": name, "source_hash": "a" * 64}
            for name in ("A", "B", "C", "D")]
    plan = compile_storage(ATOM, "list", ["example.Token"], [0])
    calls = []
    def choose(atom, action, schema, payload):
        calls.append(payload)
        assert payload["accepted_entries"] == []
        if len(calls) == 1:
            return {"rows": [{"key": 0}, {"key": 0}, {"key": 1}, {"key": 2}]}
        assert payload["rejected_page"]["reason"] == "invalid_or_duplicate_operand_indices"
        return {"rows": [{"key": i} for i in range(4)]}
    assert _select_registered_entries(ATOM, plan, [rows], choose, 4) == [[0], [1], [2], [3]]
    assert len(calls) == 2


def test_registered_page_never_publishes_invalid_rows():
    from minecraft_mod_ai.source_producer_abi import _select_registered_entries
    rows = [{"type": "example.Token", "ref": f"example.Tokens#{name}",
             "owner": "example.Tokens", "name": name, "source_hash": "a" * 64}
            for name in ("A", "B")]
    plan = compile_storage(ATOM, "list", ["example.Token"], [0])
    calls = []
    def choose(atom, action, schema, payload):
        calls.append(payload)
        assert payload["accepted_entries"] == []
        if "rows" in schema:
            return {"rows": [{"key": 0}, {"key": 2}]}
        assert payload["page_recovery"]["reason"] == "page_selection_failed"
        assert schema["index"]["enum"] == [0, 1, -1]
        return {"index": -1}
    with pytest.raises(ValueError, match="SOURCE_STORAGE_POPULATION_UNRESOLVED"):
        _select_registered_entries(ATOM, plan, [rows], choose, 2)
    assert len(calls) == 3


def test_mixed_pages_validate_duplicate_keys_and_keep_scalar_provenance():
    from minecraft_mod_ai.source_producer_values import plan_mixed_population
    from minecraft_mod_ai.source_producer_abi import registered_population_candidates
    rows = [{"type": "example.Token", "ref": f"example.Tokens#{name}",
             "owner": "example.Tokens", "name": name, "source_hash": "a" * 64}
            for name in ("B", "A")]
    atom = {**ATOM, "source_text": "Associate values",
            "record": {"source_requirement_id": "r"}}
    types = storage_types(rows)
    plan = compile_storage(atom, "map", types, [types.index("example.Token"), 2])
    candidates = registered_population_candidates(plan, rows)
    assert [row["name"] for row in candidates[0]] == ["A", "B"]
    calls = []
    def choose(atom, action, schema, payload):
        if "count" in schema:
            assert schema["count"]["maximum"] == 2
            return {"count": 2}
        assert payload["accepted_entries"] == []
        calls.append(payload)
        if len(calls) == 1:
            return {"rows": [{"key": 0, "value": 7}, {"key": 0, "value": 8}]}
        assert payload["rejected_page"]["reason"] == "SOURCE_MIXED_DUPLICATE_ENTRY"
        return {"rows": [{"key": 0, "value": 7}, {"key": 1, "value": 8}]}
    result = plan_mixed_population(atom, plan, candidates, choose)
    assert result["mixed_writes"] == [
        plan["field"] + ".put(example.Tokens.A, 7);",
        plan["field"] + ".put(example.Tokens.B, 8);",
    ]
    assert result["mixed_entries"][0][1]["origin"] == "new_unverified_game_design"
    assert len(calls) == 2


def test_catalogue_compaction_preserves_every_exact_index_and_owner():
    from minecraft_mod_ai.source_producer_abi import _compact_registered_context
    rows = [
        {"index": i * 2, "type": "example.Token", "owner": "example.Tokens",
         "name": f"VALUE_{i}", "ref": f"example.Tokens#VALUE_{i}", "source_hash": "a" * 64}
        for i in range(256)
    ]
    context = {"registered_operands": rows, "other": "original obligation"}
    projected = _compact_registered_context(context)
    members = projected["registered_operands"]["groups"][0]["members"]
    assert members == [{"index": row["index"], "name": row["name"]} for row in rows]
    assert projected["registered_operands"]["groups"][0]["owner"] == "example.Tokens"
    assert projected["other"] == context["other"]
    assert context["registered_operands"] == rows
    assert len(json.dumps(projected)) < len(json.dumps(context)) / 3


def test_populated_storage_cannot_be_certified_after_destructive_mutation():
    plan = compile_storage(ATOM, "list", storage_types([]), [2])
    field = plan["field"]
    with pytest.raises(ValueError, match="SOURCE_STORAGE_DESTRUCTIVE_WRITE_UNPROVEN"):
        verify_storage_write(field + ".add(1); " + field + ".clear();", plan, "Owner")
    with pytest.raises(ValueError, match="SOURCE_STORAGE_DESTRUCTIVE_WRITE_UNPROVEN"):
        verify_storage_write(field + ".add(1); Owner." + field + ".remove(0);", plan, "Owner")


@pytest.mark.parametrize("mode", ["list", "set", "map", "map_list", "map_set"])
def test_repeated_invalid_page_switches_to_decoder_constrained_operands(mode):
    from minecraft_mod_ai.source_producer_abi import _select_registered_entries
    rows = [{"type": "example.Token", "ref": f"example.Tokens#T{i}",
             "owner": "example.Tokens", "name": f"T{i}", "source_hash": "a" * 64}
            for i in range(20)]
    nested = mode in {"map_list", "map_set"}
    arity = 2 if mode.startswith("map") else 1
    plan = compile_storage(ATOM, mode, ["example.Token"], [0] * arity)
    initial = (0, 10) if arity == 2 else (0,)
    page_calls = []
    scalar_calls = []
    def choose(atom, action, schema, payload):
        if "rows" in schema:
            page_calls.append(payload)
            assert payload["accepted_entries"] == [list(initial)]
            # Both broad-grammar answers repeat the already accepted entry.
            return {"rows": [{"key": 0, **({"value": 10} if arity == 2 else {})}]
                            * payload["page_size"]}
        scalar_calls.append(payload)
        allowed = schema["index"]["enum"]
        assert allowed[-1] == -1
        assert payload["page_recovery"]["reason"] == "page_selection_failed"
        pos = payload["operand_index"]
        used = payload["accepted_entries"]
        if pos == 0 and not nested:
            assert not {row[0] for row in used}.intersection(allowed)
        if pos == 1 and nested:
            key = payload["selected_operands"][0]
            assert not {row[1] for row in used if row[0] == key}.intersection(allowed)
        return {"index": allowed[0]}
    entries = _select_registered_entries(ATOM, plan, [rows] * arity, choose, 20,
                                         initial=(initial,))
    assert entries[0] == list(initial)
    assert len(entries) == 20
    assert len({tuple(row) if nested else row[0] for row in entries}) == 20
    assert len(page_calls) == 2
    assert len(scalar_calls) == 19 * arity


def test_approved_recovery_changes_only_failed_atom_inference(monkeypatch):
    import minecraft_mod_ai.runtime_registry_projection as projection
    rows = [{"type": "example.Token", "ref": f"example.Tokens#T{i}",
             "owner": "example.Tokens", "name": f"T{i}", "source_hash": "a" * 64}
            for i in range(4)]
    monkeypatch.setattr(projection, "_fields", lambda _: rows)
    units = source_platform_units([{"record_ref": "resources_and_ui.assets[0]",
        "record": {"kind": "data", "purpose": "Produce values; publish the result",
                   "source_requirement_id": "r"}}], side="COMMON")
    unit = build_source_producer_units(units)[0]
    atom = unit["host_source_producer"]["atoms"][0]
    failed = atom["atomic_ref"]
    intent = {"code": "SOURCE_STORAGE_POPULATION_UNRESOLVED", "atomic_ref": failed}
    scalar_calls = []
    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            payload = json.loads(messages[-1]["content"])
            props = parameters["properties"]
            if payload["source_atom"]["atomic_ref"] != failed:
                assert "previous_source_failure" not in payload
                return {"mode": "native_operation"}
            assert payload["previous_source_failure"]["code"] == intent["code"]
            if "mode" in props:
                return {"mode": "source_required"}
            if "shape" in props:
                return {"shape": "list"}
            if "operand" in props:
                return {"operand": 0}
            if "count" in props:
                return {"count": 4}
            assert "rows" not in props
            scalar_calls.append(payload)
            assert payload["page_recovery"]["reason"] == "approved_source_recovery"
            return {"index": props["index"]["enum"][0]}
    parts = plan_source_producer(Router(), unit, [], recovery=intent)
    assert len(parts["methods"][0]["host_storage_write"]["registered_writes"]) == 4
    assert len(scalar_calls) == 3


def test_same_owner_storage_is_not_a_shared_mutable_field():
    own = compile_storage(ATOM, "list", storage_types([]), [2])
    other = compile_storage({**ATOM, "method": "produceSourcePartfedcba9876543210fedc",
                             "atomic_ref": "records[1]"}, "list", storage_types([]), [2])
    members = [
        {"owner": "Owner", "kind": "field", "name": p["field"], "signature": p["field"]}
        for p in (own, other)
    ] + [
        {"owner": "Owner", "kind": "method", "name": p["reader"], "signature": p["reader"] + "()"}
        for p in (own, other)
    ]
    assert project_owned_members(members, owner="Owner", signature="void work()",
                                 readers=[members[2]], storage=other) == [members[1], members[2]]
    assert project_owned_members(members, owner="Owner", signature="void work()") == []


def test_storage_access_graph_rejects_foreign_writes_and_early_reads():
    from minecraft_mod_ai.java_region_parser import _parse
    from minecraft_mod_ai.source_producer_abi import verify_storage_access_graph
    plan = compile_storage(ATOM, "list", storage_types([]), [2])
    field, reader, writer = plan["field"], plan["reader"], plan["method"]
    def verify(extra, *, early=""):
        raw, root = _parse(f"""
        class Outer {{
            static class Producer {{
                private static final {plan["java_type"]} {field} = {plan["initializer"]};
                static void {writer}() {{ {early} {field}.add(1); }}
                static {plan["java_type"]} {reader}() {{ return {reader_expression(plan)}; }}
                static void later() {{ {extra} }}
            }}
        }}
        """)
        outer = root.named_children[0]
        nested = outer.child_by_field_name("body").named_children[0]
        methods = [m for m in nested.child_by_field_name("body").named_children
                   if m.type == "method_declaration"]
        outputs = [{"owner": "Producer", "plan": plan, "index": 0}]
        consumers = [{"owner": "Producer", "method": methods[0], "index": 0},
                     {"owner": "Producer", "method": methods[2], "index": 1}]
        verify_storage_access_graph(raw, root, outputs, consumers)
    verify(f"External.publish(Producer.{reader}());")
    with pytest.raises(ValueError, match="SOURCE_STORAGE_FOREIGN_FIELD_ACCESS"):
        verify(f"{field}.clear();")
    with pytest.raises(ValueError, match="SOURCE_STORAGE_READ_BEFORE_PRODUCTION"):
        verify("", early=f"External.publish(Producer.{reader}());")


def test_storage_evidence_reproves_exact_generated_population(tmp_path):
    from minecraft_mod_ai.source_storage_evidence import (
        storage_plan_writes, verify_storage_plan, save_source_storage_evidence,
        read_source_storage_evidence,
    )
    from minecraft_mod_ai.source_producer_abi import registered_population_candidates, compile_registered_population
    from minecraft_mod_ai.java_region_parser import _parse

    rows = [{"type": "example.Token", "owner": "example.Tokens", "name": name,
             "ref": "example.Tokens#" + name, "source_hash": "a" * 64}
            for name in ("A", "B")]
    actual = compile_storage(ATOM, "list", ["example.Token"], [0])
    candidates = registered_population_candidates(actual, rows)
    plan = {**actual, "registered_inputs": candidates, "registered_population": [[0]],
            "registered_writes": compile_registered_population(actual, candidates, [[0]])}
    entry = {"owner": "Producer", "plan": plan}
    assert storage_plan_writes(plan) == plan["registered_writes"]
    def check(body):
        raw, root = _parse("class Producer { void work() {" + body + "} }")
        method = root.named_children[0].child_by_field_name("body").named_children[0]
        return verify_storage_plan(raw, method, actual, entry, owner="Producer")
    assert len(check(plan["registered_writes"][0])) == 64
    with pytest.raises(ValueError, match="MATERIALIZED_WRITE_DRIFT"):
        check(plan["registered_writes"][0].replace("Tokens.A", "Tokens.B"))
    with pytest.raises(ValueError, match="WRITE_DRIFT"):
        storage_plan_writes({**plan, "registered_writes": ["forged"]})
    plans = {ATOM["atomic_ref"]: entry}
    path = "src/main/java/example/Producer.java"
    save_source_storage_evidence(tmp_path, path, "original source", plans)
    assert read_source_storage_evidence(tmp_path, path, "original source") == plans
    with pytest.raises(ValueError, match="BINDING_MISMATCH"):
        read_source_storage_evidence(tmp_path, path, "different source")


def test_effect_endpoints_are_planned_before_any_storage_population():
    from minecraft_mod_ai.source_producer_abi import plan_source_dependency_graph
    rows = [
        {"atomic_ref": "x", "record_ref": "r", "source_text": "Define values",
         "record": {"source_requirement_id": "r"}},
        {"atomic_ref": "y", "record_ref": "r", "source_text": "Install values",
         "record": {"source_requirement_id": "r"}},
    ]
    calls = []
    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            payload = json.loads(messages[-1]["content"])
            atom = payload["source_atom"]["atomic_ref"]
            props = parameters["properties"]
            calls.append((atom, list(props)))
            if "mode" in props:
                assert "map" in props["mode"]["enum"]
                return {"mode": "native_operation" if atom == "y" else "map"}
            assert props["consumer_index"]["enum"] == [-1, 1]
            return {"consumer_index": 1}
    graph = plan_source_dependency_graph(Router(), rows, [])
    assert graph == {"y": {"mode": "native_operation"},
                     "x": {"mode": "map", "consumer_atomic_ref": "y"}}
    assert calls == [("x", ["mode"]), ("y", ["mode"]), ("x", ["consumer_index"])]


def test_unresolved_terminal_never_enters_collection_population():
    from minecraft_mod_ai.source_producer_abi import plan_source_dependency_graph
    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            assert list(parameters["properties"]) == ["mode"]
            return {"mode": "unresolved"}
    rows = [{"atomic_ref": "x", "record_ref": "r", "source_text": "Unknown effect",
             "record": {"source_requirement_id": "r"}}]
    with pytest.raises(ValueError, match="SOURCE_PRODUCER_ROUTE_UNRESOLVED"):
        plan_source_dependency_graph(Router(), rows, [])


def test_required_read_is_verified_in_consumer_body_before_publication():
    from minecraft_mod_ai.source_producer_abi import verify_required_source_reads
    plan = compile_storage(ATOM, "list", storage_types([]), [2])
    frame = {"host_source_producer_owner": "Consumer",
             "host_required_source_readers": [{"owner": "Producer",
                 "name": plan["reader"], "field": plan["field"], "atomic_ref": ATOM["atomic_ref"]}]}
    call = "Producer." + plan["reader"] + "()"
    verify_required_source_reads("External.publish(" + call + ");", frame)
    with pytest.raises(ValueError, match="SOURCE_STORAGE_CONSUMER_UNCONNECTED"):
        verify_required_source_reads("var detached = " + call + "; External.publish(1);", frame)


@pytest.mark.parametrize("body", [
    "FIELD.addAll(java.util.List.of());",
    "FIELD.addAll(new java.util.ArrayList<>());",
    "FIELD.set(0, 1);",
    "FIELD.add(1); var alias = FIELD; alias.clear();",
    "FIELD.add(1); External.store(FIELD);",
])
def test_storage_cannot_claim_empty_or_escaped_population(body):
    plan = compile_storage(ATOM, "list", storage_types([]), [2])
    with pytest.raises(ValueError, match="SOURCE_STORAGE_"):
        verify_storage_write(body.replace("FIELD", plan["field"]), plan, "Owner")


@pytest.mark.parametrize("body,expected", [
    ("for (var value : Producer.READER()) { External.publish(value); }", True),
    ("var values = Producer.READER(); for (int i = 0; i < values.size(); i++) { External.publish(values.get(i)); }", True),
    ("var values = Producer.READER(); while (!values.isEmpty()) { External.publish(values); break; }", True),
    ("while (false) { External.publish(Producer.READER()); }", False),
    ("for (; false;) { External.publish(Producer.READER()); }", False),
    ("do { External.publish(1); } while (Producer.READER().isEmpty());", False),
    ("do { External.publish(Producer.READER()); } while (false);", True),
    ("var values = Producer.READER(); while (flag) { values = Other.read(); } External.publish(values);", False),
    ("var values = Producer.READER(); if (flag) { External.check(); } External.publish(values);", True),
    ("var values = Producer.READER(); if (flag) { values = Other.read(); } External.publish(values);", False),
    ("var local = new Container(); local.field.add(Producer.READER());", False),
    ("var local = new Container(); local.getField().add(Producer.READER());", False),
    ("new Container().field.add(Producer.READER());", False),
    ("var target = External.REGISTRY; target.add(Producer.READER());", True),
    ("var target = External.REGISTRY; var alias = target; alias.add(Producer.READER());", True),
    ("var target = External.REGISTRY; if (flag) { target = new Container(); } target.add(Producer.READER());", False),
    ("var target = java.util.List.of(); target.add(Producer.READER());", False),
    ("External.VALUES[0] = Producer.READER();", True),
    ("External.publish(false ? Producer.READER() : Other.read());", False),
    ("External.publish(true ? Other.read() : Producer.READER());", False),
    ("External.publish(true ? Producer.READER() : Other.read());", True),
    ("External.publish(false && Producer.READER().isEmpty());", False),
    ("External.publish(Producer.READER().isEmpty() || true);", False),
    ("if (false && Producer.READER().isEmpty()) { External.publish(1); }", False),
    ("if (true || Producer.READER().isEmpty()) { External.publish(1); }", False),
    ("if (!false && Producer.READER().isEmpty()) { External.publish(1); }", True),
    ("for (var value : Producer.READER()) { var local = new Container(); local.field.add(value); }", False),
])
def test_connected_source_flow_supports_real_iteration_not_detached_mutation(body, expected):
    from minecraft_mod_ai.java_region_parser import _parse
    from minecraft_mod_ai.source_producer_abi import _consumes_source_output
    plan = compile_storage(ATOM, "list", storage_types([]), [2])
    raw, root = _parse("class Consumer { void run() {"
                       + body.replace("READER", plan["reader"]) + "} }")
    method = root.named_children[0].child_by_field_name("body").named_children[0]
    assert _consumes_source_output(raw, method.child_by_field_name("body"),
        owner="Producer", plan=plan, consumer_owner="Consumer") is expected


def test_effect_proof_rejects_detached_fluent_receiver_chains():
    from minecraft_mod_ai.host_java_statement_author import _executable_effect
    for body in ("var local = new Container(); local.field.add(1);",
                 "var local = new Container(); local.getField().add(1);",
                 "new Container().field.add(1);",
                 "var local = new Container(); local.field.count++;"):
        assert not _executable_effect(body, source_connection=True)
    assert _executable_effect("External.publish(1);", source_connection=True)


def test_source_graph_reorders_producers_not_native_effects():
    from minecraft_mod_ai.source_producer_abi import source_dependency_order, plan_source_dependency_graph
    rows = [
        {"atomic_ref": name, "record_ref": "record", "source_text": purpose,
         "record": {"source_requirement_id": "r"}}
        for name, purpose in (("effect", "Publish data"), ("next", "Install another hook"),
                              ("data", "Define data"))
    ]
    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            atom = json.loads(messages[-1]["content"])["source_atom"]["atomic_ref"]
            props = parameters["properties"]
            if "mode" in props:
                return {"mode": "list" if atom == "data" else "native_operation"}
            assert atom == "data"
            assert props["consumer_index"]["enum"] == [-1, 0, 1]
            return {"consumer_index": 0}
    graph = plan_source_dependency_graph(Router(), rows, [])
    ordered = source_dependency_order(rows, graph)
    assert [row["atomic_ref"] for row in ordered] == ["data", "effect", "next"]
    assert rows[0]["atomic_ref"] == "effect"
    with pytest.raises(ValueError, match="CONSUMER_ROUTE_INVALID"):
        source_dependency_order(rows, {**graph, "data": {"mode": "list", "consumer_atomic_ref": "data"}})
    with pytest.raises(ValueError, match="CONSUMER_ROUTE_INVALID"):
        source_dependency_order(rows, {**graph, "data": {"mode": "list", "consumer_atomic_ref": "absent"}})


def test_persisted_registered_population_rebinds_to_live_prerequisite():
    from minecraft_mod_ai.host_prerequisite_api import java_api_declarations
    from minecraft_mod_ai.runtime_registry_projection import _fields
    from minecraft_mod_ai.source_storage_evidence import verify_storage_prerequisite_inputs
    from minecraft_mod_ai.source_producer_abi import registered_population_candidates, compile_registered_population
    source = """package example;
import net.minecraft.core.Registry;
import net.minecraft.world.item.Item;
public class Tokens {
    public static final Item A = Registry.register(BuiltinRegistries.ITEM, ID, ITEM);
}"""
    path = "src/main/java/example/Tokens.java"
    pages = [java_api_declarations(source, path=path)]
    rows = _fields(pages)
    assert len(rows) == 1
    plan = compile_storage(ATOM, "list", [rows[0]["type"]], [0])
    candidates = registered_population_candidates(plan, rows)
    plan.update(registered_inputs=candidates, registered_population=[[0]],
                registered_writes=compile_registered_population(plan, candidates, [[0]]))
    plans = {ATOM["atomic_ref"]: {"owner": "Producer", "plan": plan}}
    verify_storage_prerequisite_inputs(plans, pages)
    with pytest.raises(ValueError, match="SOURCE_STORAGE_PREREQUISITE_DRIFT"):
        verify_storage_prerequisite_inputs(plans, [])
    changed = [java_api_declarations(source.replace("ID, ITEM", "OTHER_ID, ITEM"), path=path)]
    with pytest.raises(ValueError, match="SOURCE_STORAGE_PREREQUISITE_DRIFT"):
        verify_storage_prerequisite_inputs(plans, changed)


@pytest.mark.parametrize("body", [
    "var values = new int[3]; values[0] = 1;",
    "var local = new Container(); local.field = 1;",
    "var value = External.get(); if (condition) { value = new Container(); } value.add(1);",
    "var value = External.get(); if (true) { value = new Container(); } value.field = 1;",
    "for (; false;) { External.publish(1); }",
])
def test_effect_proof_keeps_receiver_origins_across_arrays_branches_and_loops(body):
    from minecraft_mod_ai.host_java_statement_author import _executable_effect
    assert not _executable_effect(body, source_connection=True)


def test_reachable_external_mutation_after_branch_remains_visible():
    from minecraft_mod_ai.host_java_statement_author import _executable_effect
    assert _executable_effect(
        "var value = new Container(); if (true) { value = External.get(); } value.add(1);",
        source_connection=True)
    assert _executable_effect(
        "for (var value : External.values()) { External.publish(value); }",
        source_connection=True)


def test_grouped_source_declarations_follow_global_atom_order(monkeypatch):
    from minecraft_mod_ai import source_producer_abi as abi
    from minecraft_mod_ai.source_owned_producers import build_source_producer_units
    from minecraft_mod_ai.source_platform_member_units import source_platform_units

    units = source_platform_units([
        {"record_ref": "resources_and_ui.assets[0]",
         "record": {"purpose": "Prepare first; Publish both", "source_requirement_id": "r"}},
        {"record_ref": "resources_and_ui.assets[1]",
         "record": {"purpose": "Prepare second", "source_requirement_id": "r"}},
    ], side="COMMON")
    owners = build_source_producer_units(units)
    a, b = owners[0]["host_source_producer"]["atoms"]
    c, = owners[1]["host_source_producer"]["atoms"]
    graph = {a["atomic_ref"]: {"mode": "list", "consumer_atomic_ref": b["atomic_ref"]},
             c["atomic_ref"]: {"mode": "list", "consumer_atomic_ref": b["atomic_ref"]},
             b["atomic_ref"]: {"mode": "native_operation"}}
    ordered = abi.source_dependency_order([a, b, c], graph)
    assert [row["atomic_ref"] for row in ordered] == [
        a["atomic_ref"], c["atomic_ref"], b["atomic_ref"]]
    seen = []
    def planner(router, unit, prerequisites, *, prior_outputs, **kwargs):
        atom, = unit["host_source_producer"]["atoms"]
        seen.append((atom["atomic_ref"], [plan["atomic_ref"] for _, plan in prior_outputs]))
        if atom["atomic_ref"] == b["atomic_ref"]:
            return {"methods": []}
        plan = abi.compile_storage(atom, "list", abi.storage_types([]), [0])
        plan["consumer_atomic_ref"] = b["atomic_ref"]
        return {"methods": [abi.storage_reader(plan)]}
    monkeypatch.setattr(abi, "plan_source_producer", planner)
    declarations = abi.plan_source_producers(None, owners, [], ordered_atoms=ordered,
                                             dependency_graph=graph)
    assert seen == [(a["atomic_ref"], []), (c["atomic_ref"], [a["atomic_ref"]]),
                    (b["atomic_ref"], [a["atomic_ref"], c["atomic_ref"]])]
    assert len(declarations[owners[0]["name"]]["fields"]) == 1
    assert len(declarations[owners[1]["name"]]["fields"]) == 1


def test_mixed_population_does_not_replace_registered_slot_with_authored_value():
    from minecraft_mod_ai.source_producer_values import compile_mixed_population
    from minecraft_mod_ai.source_producer_abi import registered_population_candidates
    rows = [{"type": "example.Token", "ref": "materialized:example.Tokens#A",
             "owner": "example.Tokens", "name": "A", "source_hash": "a" * 64}]
    types = storage_types(rows)
    plan = compile_storage(ATOM, "map", types, [types.index("java.lang.String"), types.index("example.Token")])
    inputs = registered_population_candidates(plan, rows)
    with pytest.raises(ValueError, match="SOURCE_MIXED_REGISTERED_SLOT_ORIGIN_DRIFT"):
        compile_mixed_population(plan, inputs, [[
            {"origin": "new_unverified_game_design", "value": "key"},
            {"origin": "new_unverified_game_design", "value": "invented"}]])


def test_mixed_nested_scalar_recovery_excludes_exhausted_keys():
    from minecraft_mod_ai.source_producer_values import plan_mixed_population
    from minecraft_mod_ai.source_producer_abi import registered_population_candidates
    rows = [{"type": "example.Token", "ref": f"example.Tokens#{name}",
             "owner": "example.Tokens", "name": name, "source_hash": "a" * 64}
            for name in ("A", "B")]
    atom = {**ATOM, "source_text": "Associate distinct flags",
            "record": {"source_requirement_id": "r"}}
    types = storage_types(rows)
    plan = compile_storage(atom, "map_set", types,
                           [types.index("example.Token"), types.index("java.lang.Boolean")])
    candidates = registered_population_candidates(plan, rows)
    def choose(atom, action, schema, payload):
        if "count" in schema:
            return {"count": 3}
        assert "value" in schema
        index, slot = payload["entry_index"], payload["operand_index"]
        if slot == 0:
            allowed = schema["value"]["enum"]
            if index == 2:
                assert allowed == [-1, 1]
                assert payload["forbidden_operand_identities"] == [0]
                return {"value": 1}
            assert 0 in allowed
            return {"value": 0}
        allowed = schema["value"]["enum"]
        value = index == 1
        assert value in allowed
        return {"value": value}
    result = plan_mixed_population(atom, plan, candidates, choose,
                                   recovery={"reason": "scalar recovery"})
    assert [(entry[0]["index"], entry[1]["value"])
            for entry in result["mixed_entries"]] == [(0, False), (0, True), (1, False)]


def test_real_graph_routes_operand_first_recovery_to_exact_consumer(monkeypatch):
    from minecraft_mod_ai import source_producer_abi as abi
    import minecraft_mod_ai.runtime_registry_projection as projection
    fields = [{"type": "example.Token", "ref": "example.Tokens#A",
               "owner": "example.Tokens", "name": "A", "source_hash": "a" * 64}]
    monkeypatch.setattr(projection, "_fields", lambda _: fields)
    units = source_platform_units([{"record_ref": "resources_and_ui.assets[0]",
        "record": {"purpose": "Produce values; publish the result",
                   "source_requirement_id": "r"}}], side="COMMON")
    owners = build_source_producer_units(units)
    producer, consumer = owners[0]["host_source_producer"]["atoms"]

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            payload = json.loads(messages[-1]["content"])
            props = parameters["properties"]
            ref = payload["source_atom"]["atomic_ref"]
            if "mode" in props:
                return {"mode": "source_required" if ref == producer["atomic_ref"] else "native_operation"}
            if "consumer_index" in props:
                return {"consumer_index": 1}
            assert payload["selected_consumer_contract"]["atomic_ref"] == consumer["atomic_ref"]
            if "shape" in props:
                return {"shape": "list"}
            if "operand" in props:
                return {"operand": 0}
            if "count" in props:
                return {"count": 1}
            raise AssertionError(data_name)

    router = Router()
    graph = abi.plan_source_dependency_graph(router, [producer, consumer], [])
    ordered = abi.source_dependency_order([producer, consumer], graph)
    declarations = abi.plan_source_producers(router, owners, [], ordered_atoms=ordered,
                                              dependency_graph=graph)
    methods = declarations[owners[0]["name"]]["methods"]
    plan, = [m["host_storage_write"] for m in methods if "host_storage_write" in m]
    assert plan["consumer_atomic_ref"] == consumer["atomic_ref"]
    assert plan["registered_writes"] == [plan["field"] + ".add(example.Tokens.A);"]
    assert plan["recovery"]["runtime_verified"] is False


def test_missing_effect_frontier_opens_checked_authoring_and_preserves_value_edge():
    from minecraft_mod_ai.source_producer_abi import (
        plan_source_dependency_graph, source_dependency_order,
    )
    rows = [
        {"atomic_ref": "data", "record_ref": "record", "source_text": "Define values",
         "record": {"source_requirement_id": "r"}},
        {"atomic_ref": "effect", "record_ref": "record", "source_text": "Publish values",
         "record": {"source_requirement_id": "r"}},
    ]
    # A real inspected callable is a candidate for new authoring, not a proof.
    evidence = {row["atomic_ref"]: {"target_api": [
        {"kind": "METHOD", "owner": "example.Publisher", "name": "publish",
         "static": True, "parameters": ["java.util.List"], "return_type": "void"},
    ]} for row in rows}

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            payload = json.loads(messages[-1]["content"])
            atom = payload["source_atom"]["atomic_ref"]
            props = parameters["properties"]
            if "mode" in props:
                return {"mode": "source_required" if atom == "data" else "authored_operation"}
            assert atom == "data"
            assert props["consumer_index"]["enum"] == [-1, 1]
            return {"consumer_index": 1}

    graph = plan_source_dependency_graph(Router(), rows, [], atom_api_catalogue=evidence)
    assert graph == {
        "data": {"mode": "source_required", "consumer_atomic_ref": "effect"},
        "effect": {"mode": "authored_operation"},
    }
    assert [row["atomic_ref"] for row in source_dependency_order(rows, graph)] == [
        "data", "effect"]


def test_missing_work_cannot_force_an_effect_without_callable_evidence():
    from minecraft_mod_ai.source_producer_abi import plan_source_dependency_graph
    rows = [
        {"atomic_ref": name, "record_ref": "record", "source_text": name,
         "record": {"source_requirement_id": "r"}}
        for name in ("data", "effect")
    ]
    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            assert list(parameters["properties"]) == ["mode"]
            return {"mode": "source_required"}
    with pytest.raises(ValueError, match="SOURCE_PRODUCER_ROUTE_UNRESOLVED"):
        plan_source_dependency_graph(Router(), rows, [])



def test_structured_operation_is_real_authoring_work_not_a_collection_classification():
    from minecraft_mod_ai.source_platform_member_units import structured_source_sync
    from minecraft_mod_ai.source_producer_abi import plan_source_dependency_graph
    ref = "authority_and_network.synchronization[3]"
    record = {"state": "score", "recipients": ["ScorePanel"], "trigger": "score_changed",
              "source_requirement_id": "r"}
    atom = {"atomic_ref": ref, "record_ref": ref, "record": record, "source_text": "",
            "responsibility": "synchronize score"}
    class Router:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("A canonical operation must not be reclassified as storage")
    graph = plan_source_dependency_graph(Router(), [atom], [],
        atom_api_catalogue={ref: {"source_operation_work": structured_source_sync(record, ref)}})
    assert graph == {ref: {"mode": "authored_operation"}}


def test_source_owner_new_declarations_preserve_fixed_members():
    from minecraft_mod_ai.source_owned_producers import merge_source_owner_auxiliaries
    unit = {"name": "ExampleOwner"}
    base = {"visibility": "private", "static": True, "superclass": "",
            "interfaces": [], "constructors": [], "fields": [],
            "methods": [{"name": "produceSourcePart" + "a"*20, "visibility": "private",
                         "static": True, "return_type": "void", "type_parameters": "",
                         "parameters": [], "throws": [], "annotations": []}]}
    field = {"name": "current", "visibility": "private", "static": True,
             "final": False, "type": "java.lang.String"}
    result = merge_source_owner_auxiliaries(unit, base, {"fields": [field], "methods": []})
    assert result["methods"] == base["methods"]
    assert result["fields"][0]["host_source_auxiliary"] is True
    assert base["fields"] == []
    with pytest.raises(ValueError, match="SOURCE_OWNER_DECLARATION_COLLISION"):
        merge_source_owner_auxiliaries(unit, base,
            {"fields": [{**field, "name": base["methods"][0]["name"]}], "methods": []})


@pytest.mark.parametrize("order", [("data", "effect", "extra"), ("effect", "extra", "data")])
def test_unresolved_role_waits_for_completed_effect_frontier(order):
    from minecraft_mod_ai.source_producer_abi import plan_source_dependency_graph, source_dependency_order
    rows = [{"atomic_ref": ref, "record_ref": ref, "source_text": ref,
             "record": {"source_requirement_id": "r"}} for ref in order]
    evidence = {ref: {"target_api": [{"kind": "METHOD", "owner": "example.Sink",
                                     "name": "publish"}]} for ref in order}
    calls = []
    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            payload = json.loads(messages[-1]["content"])
            ref = payload["source_atom"]["atomic_ref"]
            props = parameters["properties"]
            if "mode" in props:
                calls.append(ref)
                return {"mode": "authored_operation" if ref == "effect" else "source_required"}
            assert set(calls) == set(order)
            candidate, = payload["candidate_effect_consumers"]
            assert candidate["atomic_ref"] == "effect"
            assert candidate["mode"] == "authored_operation"
            return {"consumer_index": candidate["index"]}
    graph = plan_source_dependency_graph(Router(), rows, [], atom_api_catalogue=evidence)
    assert graph["data"] == {"mode": "source_required", "consumer_atomic_ref": "effect"}
    assert graph["extra"] == {"mode": "source_required", "consumer_atomic_ref": "effect"}
    assert source_dependency_order(rows, graph)[-1]["atomic_ref"] == "effect"


def test_unresolved_role_cannot_publish_without_semantic_consumer_selection():
    from minecraft_mod_ai.source_producer_abi import plan_source_dependency_graph
    rows = [{"atomic_ref": ref, "record_ref": ref, "source_text": ref,
             "record": {"source_requirement_id": "r"}} for ref in ("data", "effect")]
    evidence = {ref: {"target_api": [{"kind": "METHOD", "owner": "example.Sink",
                                     "name": "publish"}]} for ref in ("data", "effect")}
    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            props = parameters["properties"]
            ref = json.loads(messages[-1]["content"])["source_atom"]["atomic_ref"]
            if "mode" in props:
                return {"mode": "authored_operation" if ref == "effect" else "source_required"}
            return {"consumer_index": -1}
    with pytest.raises(ValueError, match="SOURCE_PRODUCER_ROUTE_UNRESOLVED"):
        plan_source_dependency_graph(Router(), rows, [], atom_api_catalogue=evidence)


def test_existing_native_effect_does_not_force_independent_source_to_storage():
    from minecraft_mod_ai.source_producer_abi import plan_source_dependency_graph
    rows = [{"atomic_ref": ref, "record_ref": ref, "source_text": ref,
             "record": {"source_requirement_id": "r"}} for ref in ("first", "second")]
    evidence = {ref: {"target_api": [{"kind": "METHOD", "owner": "example.Sink",
                                     "name": "publish"}]} for ref in ("first", "second")}
    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            props = parameters["properties"]
            ref = json.loads(messages[-1]["content"])["source_atom"]["atomic_ref"]
            if "mode" in props:
                return {"mode": "native_operation" if ref == "first" else "authored_operation"}
            raise AssertionError(data_name)
    assert plan_source_dependency_graph(Router(), rows, [], atom_api_catalogue=evidence) == {
        "first": {"mode": "native_operation"}, "second": {"mode": "authored_operation"}}


def test_missing_source_authoring_is_not_forced_to_be_a_collection():
    from minecraft_mod_ai.source_producer_abi import plan_source_dependency_graph
    rows = [
        {"atomic_ref": "a", "record_ref": "r", "source_text": "Maintain authoritative data",
         "record": {"source_requirement_id": "r"}},
        {"atomic_ref": "b", "record_ref": "r", "source_text": "Connect the presentation to that data",
         "record": {"source_requirement_id": "r"}, "route": "COMMON_CLIENT", "execution_side": "COMMON"},
    ]
    symbols = {"example.Host": {"kind": "CLASS", "owner": "example.Host", "access": 1}}
    calls = []
    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            payload = json.loads(messages[-1]["content"])
            ref = payload["source_atom"]["atomic_ref"]
            props = parameters["properties"]
            calls.append((ref, list(props)))
            if "mode" in props:
                assert "authored_operation" in props["mode"]["enum"]
                assert "native_operation" not in props["mode"]["enum"]
                return {"mode": "authored_operation"}
            raise AssertionError(data_name)
    graph = plan_source_dependency_graph(Router(), rows, [], symbols=symbols)
    assert graph["a"] == {"mode": "authored_operation"}
    assert graph["b"]["mode"] == "authored_operation"
    assert "consumer_atomic_ref" not in graph["b"]
    assert not any("consumer_index" in fields for _, fields in calls)


def test_rejected_output_edge_never_changes_the_declared_role():
    from minecraft_mod_ai.source_producer_abi import plan_source_dependency_graph
    rows = [{"atomic_ref": ref, "record_ref": "r", "source_text": ref,
             "record": {"source_requirement_id": "r"}} for ref in ("read", "write")]
    symbols = {"example.Host": {"kind": "CLASS", "owner": "example.Host", "access": 1}}
    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            props = parameters["properties"]
            ref = json.loads(messages[-1]["content"])["source_atom"]["atomic_ref"]
            if "mode" in props:
                return {"mode": "source_required" if ref == "read" else "authored_operation"}
            return {"consumer_index": -1}
    with pytest.raises(ValueError, match="SOURCE_PRODUCER_ROUTE_UNRESOLVED"):
        plan_source_dependency_graph(Router(), rows, [], symbols=symbols)


@pytest.mark.parametrize("shape", ["list", "set", "map", "map_list", "map_set"])
@pytest.mark.parametrize("reject_edge", [False, True])
def test_rejected_storage_classification_cannot_create_an_unrelated_effect(shape, reject_edge):
    from minecraft_mod_ai.source_producer_abi import plan_source_dependency_graph
    atoms = [{"atomic_ref": ref, "record_ref": ref, "source_text": ref,
              "record": {"source_requirement_id": "r"}} for ref in ("first", "second")]
    symbols = {"example.Host": {"kind": "CLASS", "owner": "example.Host", "access": 1}}
    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            props = parameters["properties"]
            ref = json.loads(messages[-1]["content"])["source_atom"]["atomic_ref"]
            if "mode" in props:
                assert "native_operation" not in props["mode"]["enum"]
                return {"mode": "authored_operation" if reject_edge and ref == "second" else shape}
            assert "consumer_index" in props
            return {"consumer_index": -1}
    with pytest.raises(ValueError, match="SOURCE_PRODUCER_ROUTE_UNRESOLVED"):
        plan_source_dependency_graph(Router(), atoms, [], symbols=symbols)


@pytest.mark.parametrize("case", ["unresolved_shape", "zero_entries", "approved_recovery"])
def test_population_failure_preserves_exact_reader_for_checked_typed_body(monkeypatch, case):
    from minecraft_mod_ai import source_producer_abi as abi
    import minecraft_mod_ai.runtime_registry_projection as projection
    fields = [{"type": "example.Token", "ref": "example.Tokens#A",
               "owner": "example.Tokens", "name": "A", "source_hash": "a" * 64}]
    monkeypatch.setattr(projection, "_fields", lambda _: fields)
    units = source_platform_units([{"record_ref": "resources_and_ui.assets[0]",
        "record": {"kind": "data", "purpose": "Produce values; publish the result",
                   "source_requirement_id": "r"}}], side="COMMON")
    owners = build_source_producer_units(units)
    producer, consumer = owners[0]["host_source_producer"]["atoms"]
    graph = {producer["atomic_ref"]: {"mode": "list", "consumer_atomic_ref": consumer["atomic_ref"]},
             consumer["atomic_ref"]: {"mode": "authored_operation"}}
    symbols = {"example.Token": {"kind": "CLASS", "owner": "example.Token", "access": 1}}
    calls = []
    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            props = parameters["properties"]
            payload = json.loads(messages[-1]["content"])
            calls.append(tuple(props))
            if "type_index" in props:
                return {"type_index": next(i for i, t in payload["available_types"] if t == "example.Token")}
            if "population" in props:
                return {"population": "registered_values" if case == "zero_entries" else "source_required"}
            if "count" in props:
                return {"count": 0}
            if "shape" in props:
                return {"shape": "unresolved"}
            raise AssertionError(data_name)
    recovery = ({"code": "SOURCE_STORAGE_POPULATION_UNRESOLVED", "atomic_ref": producer["atomic_ref"]}
                if case == "approved_recovery" else None)
    parts = abi.plan_source_producers(Router(), owners, [], ordered_atoms=[producer, consumer],
        dependency_graph=graph, symbols=symbols, recovery=recovery)
    methods = parts[owners[0]["name"]]["methods"]
    plan, = [method["host_storage_write"] for method in methods if "host_storage_write" in method]
    assert plan["java_type"] == "java.util.List<example.Token>"
    assert plan["consumer_atomic_ref"] == consumer["atomic_ref"]
    assert plan["population_authoring_work"]["runtime_verified"] is False
    assert not {"registered_writes", "mixed_writes", "registered_population"} & set(plan)
    with pytest.raises(ValueError, match="SOURCE_STORAGE_"):
        verify_storage_write("return;", plan, owners[0]["name"])
    verify_storage_write(plan["field"] + ".add(example.Tokens.A);", plan, owners[0]["name"])
    if case == "approved_recovery":
        assert calls == [("type_index",)]
    elif case != "zero_entries":
        assert calls == [("type_index",), ("population",)]


@pytest.mark.parametrize("shape", ["list", "map", "map_list", "scalar", "unresolved"])
def test_missing_registry_values_can_open_checked_runtime_collection_producer(monkeypatch, shape):
    from minecraft_mod_ai import source_producer_abi as abi
    import minecraft_mod_ai.runtime_registry_projection as projection
    monkeypatch.setattr(projection, "_fields", lambda _: [])
    units = source_platform_units([{"record_ref": "resources_and_ui.assets[0]",
        "record": {"kind": "data", "purpose": "Collect live values; publish the result",
                   "source_requirement_id": "r"}}], side="COMMON")
    owners = build_source_producer_units(units)
    producer, consumer = owners[0]["host_source_producer"]["atoms"]
    graph = {producer["atomic_ref"]: {"mode": "source_required", "consumer_atomic_ref": consumer["atomic_ref"]},
             consumer["atomic_ref"]: {"mode": "authored_operation"}}
    symbols = {"example.Host": {"kind": "CLASS", "owner": "example.Host", "access": 1}}
    calls = []
    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            payload = json.loads(messages[-1]["content"])
            props = parameters["properties"]
            calls.append(data_name)
            if "shape" in props:
                assert payload["source_work"] == "author_real_typed_producer_body"
                assert payload["selected_consumer_contract"]["atomic_ref"] == consumer["atomic_ref"]
                return {"shape": shape}
            if "type_index" in props:
                return {"type_index": 0}
            raise AssertionError(data_name)
    if shape == "unresolved":
        with pytest.raises(ValueError, match="SOURCE_PRODUCER_ABI_UNRESOLVED"):
            abi.plan_source_producers(Router(), owners, [], ordered_atoms=[producer, consumer],
                dependency_graph=graph, symbols=symbols)
        return
    parts = abi.plan_source_producers(Router(), owners, [], ordered_atoms=[producer, consumer],
        dependency_graph=graph, symbols=symbols)
    plan, = [m["host_storage_write"] for m in parts[owners[0]["name"]]["methods"]
             if "host_storage_write" in m]
    assert plan["kind"] == shape
    assert plan["consumer_atomic_ref"] == consumer["atomic_ref"]
    assert plan["population_authoring_work"]["runtime_verified"] is False
    assert not {"registered_population", "registered_writes", "mixed_entries", "mixed_writes"} & plan.keys()
    assert len(calls) == (2 if shape in {"list", "scalar"} else 3)


def test_immutable_scalar_output_requires_a_real_single_writer():
    from minecraft_mod_ai.source_producer_abi import verify_materialized_storage
    from minecraft_mod_ai.java_region_parser import _parse, _name
    plan = compile_storage(ATOM, "scalar", storage_types([]), [2])
    field, reader = plan["field"], plan["reader"]
    assert plan["java_type"] == "java.lang.Integer"
    assert storage_field(plan)["final"] is False
    assert reader_expression(plan) == "java.util.Objects.requireNonNull(" + field + ")"
    verify_storage_write(field + " = 7;", plan, "Owner")
    for invalid in [
        "int " + field + " = 7;",
        "if (false) " + field + " = 7;",
        field + " = null;",
        field + " = 1; " + field + " = 2;",
        field + " = " + field + ";",
        field + " = 2; int other = " + field + ";",
    ]:
        with pytest.raises(ValueError):
            verify_storage_write(invalid, plan, "Owner")
    source = ("class Owner { private static java.lang.Integer " + field + " = null;"
        + "private static void " + plan["method"] + "() { " + field + " = 7; }"
        + "public static java.lang.Integer " + reader + "() { return "
        + reader_expression(plan) + "; } }")
    raw, root = _parse(source)
    nested = root.named_children[0]
    producer = next(row for row in nested.child_by_field_name("body").named_children
                    if row.type == "method_declaration" and _name(row, raw) == plan["method"])
    assert verify_materialized_storage(raw, nested, ATOM, producer) == plan
    with pytest.raises(ValueError, match="SCALAR_TYPE_UNSUPPORTED"):
        compile_storage(ATOM, "scalar", ("example.Mutable",), [0])


def test_source_graph_allows_typed_intermediate_producer_but_rejects_cycles():
    from minecraft_mod_ai.source_producer_abi import source_dependency_order
    atoms = [{"atomic_ref": name, "record": {"source_requirement_id": "r"}}
             for name in ("publish", "intermediate", "source")]
    graph = {"publish": {"mode": "authored_operation"},
             "source": {"mode": "list", "consumer_atomic_ref": "intermediate"},
             "intermediate": {"mode": "scalar", "consumer_atomic_ref": "publish"}}
    assert [row["atomic_ref"] for row in source_dependency_order(atoms, graph)] == [
        "source", "intermediate", "publish"]
    with pytest.raises(ValueError, match="SOURCE_PRODUCER_DEPENDENCY_CYCLE"):
        source_dependency_order(atoms, {**graph, "intermediate": {
            "mode": "scalar", "consumer_atomic_ref": "source"}})


@pytest.mark.parametrize("kind,indices,mutation", [
    ("scalar", [2], "SLOT = value.size();"),
    ("list", [2], "SLOT.add(value.size());"),
    ("map", [0, 2], 'SLOT.put("key", value.size());'),
    ("map_list", [0, 2], 'SLOT.computeIfAbsent("key", k -> new java.util.ArrayList<>()).add(value.size());'),
])
def test_intermediate_producer_must_transfer_actual_upstream_value_into_own_output(kind, indices, mutation):
    from minecraft_mod_ai.java_region_parser import _parse
    from minecraft_mod_ai.source_producer_abi import _consumes_source_output
    first = compile_storage(ATOM, "list", storage_types([]), [2])
    other = {"method": "produceSourcePartabcdef0123456789abcd", "atomic_ref": "records[1]"}
    second = compile_storage(other, kind, storage_types([]), indices)
    def connected(body):
        raw, root = _parse("class Consumer { void run() { final var value = Producer."
            + first["reader"] + "(); " + body.replace("SLOT", second["field"]) + "} }")
        method = root.named_children[0].child_by_field_name("body").named_children[0]
        return _consumes_source_output(raw, method.child_by_field_name("body"),
            owner="Producer", plan=first, consumer_owner="Consumer", consumer_storage=second)
    assert connected(mutation)
    assert not connected("External.publish(value);")
    assert not connected(mutation.replace("value.size()", "7"))


@pytest.mark.parametrize("body", [
    "for (var value : Source.values()) { FIELD.add(value); }",
    "for (int i = 0; i < Source.size(); i++) { FIELD.add(Source.get(i)); }",
    "if (Source.ready()) { FIELD.add(Source.value()); }",
    "while (Source.hasNext()) { FIELD.add(Source.next()); }",
])
def test_collection_producer_can_materialize_live_values_in_reachable_control_flow(body):
    plan = compile_storage(ATOM, "list", storage_types([]), [2])
    verify_storage_write(body.replace("FIELD", plan["field"]), plan, "Owner")


@pytest.mark.parametrize("body", [
    "for (var value : java.util.List.of()) { FIELD.add(value); }",
    "while (false) { FIELD.add(1); }",
    "if (!true) { FIELD.add(1); }",
    "if (false && Source.ready()) { FIELD.add(1); }",
    "while (true && false) { FIELD.add(1); }",
    "for (; !true;) { FIELD.add(1); }",
    "for (var value : Source.values()) { continue; FIELD.add(value); }",
    "if (Source.ready()) { return; } else { throw new RuntimeException(); } FIELD.add(1);",
    "Runnable ignored = () -> FIELD.add(1);",
])
def test_storage_control_flow_does_not_accept_dead_or_deferred_writes(body):
    plan = compile_storage(ATOM, "list", storage_types([]), [2])
    with pytest.raises(ValueError, match="SOURCE_STORAGE_"):
        verify_storage_write(body.replace("FIELD", plan["field"]), plan, "Owner")


def test_effect_route_does_not_enter_storage_catalogue_or_type_budget(monkeypatch):
    from minecraft_mod_ai import source_producer_abi as abi
    import minecraft_mod_ai.runtime_registry_projection as projection
    units = source_platform_units([{"record_ref": "assets[0]",
        "record": {"purpose": "Perform an effect", "source_requirement_id": "r"}}],
        side="COMMON")
    owners = build_source_producer_units(units)
    atom = owners[0]["host_source_producer"]["atoms"][0]
    fields = [{"type": "example.Type" + str(i)} for i in range(300)]
    monkeypatch.setattr(projection, "_fields", lambda _: fields)
    def forbidden(*args, **kwargs):
        raise AssertionError("Effect must not use storage operand planning")
    monkeypatch.setattr(abi, "producer_operation_catalog", forbidden)
    graph = {atom["atomic_ref"]: {"mode": "authored_operation"}}
    declarations = abi.plan_source_producers(None, owners, [], ordered_atoms=[atom],
                                            dependency_graph=graph)
    parts = declarations[owners[0]["name"]]
    assert not parts["fields"]
    assert [m["name"] for m in parts["methods"]] == [atom["method"]]


def test_storage_access_requires_the_approved_consumer_not_a_later_method():
    from minecraft_mod_ai.java_region_parser import _parse, _name
    from minecraft_mod_ai.source_producer_abi import verify_storage_access_graph
    plan = compile_storage(ATOM, "list", storage_types([]), [2])
    field, reader, writer = plan["field"], plan["reader"], plan["method"]
    def verify(extra):
        raw, root = _parse(f"""
        class Producer {{
            private static final {plan["java_type"]} {field} = {plan["initializer"]};
            static void {writer}() {{ {field}.add(1); }}
            static {plan["java_type"]} {reader}() {{ return {reader_expression(plan)}; }}
            static void approved() {{ External.publish({reader}()); }}
            static void unrelated() {{ {extra} }}
        }}
        """)
        body = root.named_children[0].child_by_field_name("body")
        methods = {_name(m, raw): m for m in body.named_children if m.type == "method_declaration"}
        outputs = [{"owner": "Producer", "plan": plan, "index": 0,
                    "consumer_atomic_ref": "approved", "requirement_id": "r"}]
        consumers = [{"owner": "Producer", "method": methods[name], "index": index,
                      "atomic_ref": name, "requirement_id": "r"}
                     for index, name in enumerate((writer, "approved", "unrelated"))]
        verify_storage_access_graph(raw, root, outputs, consumers)
    verify("")
    with pytest.raises(ValueError, match="SOURCE_STORAGE_READER_CONSUMER_MISMATCH"):
        verify(f"External.publish({reader}());")


def test_source_abi_lowering_rejects_drift_before_model_calls(monkeypatch):
    from minecraft_mod_ai import source_producer_abi as abi
    units = source_platform_units([{"record_ref": "resources_and_ui.assets[0]",
        "record": {"kind": "data", "purpose": "Produce values; publish values",
                   "source_requirement_id": "r"}}], side="COMMON")
    owners = build_source_producer_units(units)
    producer, consumer = owners[0]["host_source_producer"]["atoms"]
    graph = {producer["atomic_ref"]: {"mode": "list", "consumer_atomic_ref": consumer["atomic_ref"]},
             consumer["atomic_ref"]: {"mode": "authored_operation"}}
    def forbidden(*args, **kwargs):
        raise AssertionError("No authoring before exact graph identity is established")
    monkeypatch.setattr(abi, "plan_source_producer", forbidden)
    with pytest.raises(ValueError, match="SOURCE_PRODUCER_WORK_GRAPH_ATOM_DRIFT"):
        abi.plan_source_producers(None, owners, [], ordered_atoms=[
            {**producer, "source_text": "different work"}, consumer], dependency_graph=graph)
    with pytest.raises(ValueError, match="SOURCE_PRODUCER_WORK_GRAPH_ORDER_DRIFT"):
        abi.plan_source_producers(None, owners, [], ordered_atoms=[consumer, producer], dependency_graph=graph)

    def wrong_output(router, unit, prerequisites, **kwargs):
        atom, = unit["host_source_producer"]["atoms"]
        plan = abi.compile_storage(atom, "list", abi.storage_types([]), [0])
        return {"methods": [abi.storage_reader(plan)]}
    monkeypatch.setattr(abi, "plan_source_producer", wrong_output)
    with pytest.raises(ValueError, match="SOURCE_PRODUCER_OUTPUT_ABI_DRIFT"):
        abi.plan_source_producers(None, owners, [], ordered_atoms=[producer, consumer], dependency_graph=graph)


def test_only_selected_storage_operands_are_live_dependencies(monkeypatch):
    from minecraft_mod_ai import runtime_registry_projection as projection
    from minecraft_mod_ai.source_storage_evidence import verify_storage_prerequisite_inputs
    from minecraft_mod_ai.source_producer_abi import registered_population_candidates, compile_registered_population
    rows = [{"type": "example.Token", "ref": "example." + label + "#ITEM",
             "owner": "example." + label, "name": "ITEM", "source_hash": "a" * 64}
            for label in ("A", "B")]
    plan = compile_storage(ATOM, "list", ["example.Token"], [0])
    candidates = registered_population_candidates(plan, rows)
    plan.update(registered_inputs=candidates, registered_population=[[0]],
                registered_writes=compile_registered_population(plan, candidates, [[0]]))
    plans = {plan["atomic_ref"]: {"owner": "Producer", "plan": plan}}
    monkeypatch.setattr(projection, "_fields", lambda _: [rows[0]])
    verify_storage_prerequisite_inputs(plans, [])
    monkeypatch.setattr(projection, "_fields", lambda _: [rows[1]])
    with pytest.raises(ValueError, match="SOURCE_STORAGE_PREREQUISITE_DRIFT"):
        verify_storage_prerequisite_inputs(plans, [])


def test_storage_manifest_checks_declared_reader_and_duplicate_owner():
    from minecraft_mod_ai.source_consumer_inputs import storage_manifest
    from minecraft_mod_ai.source_producer_abi import storage_reader
    plan = compile_storage(ATOM, "list", ["java.lang.String"], [0])
    method = storage_reader(plan)
    parts = {"methods": [method]}
    assert storage_manifest([("Producer", parts)]) == {
        plan["atomic_ref"]: {"owner": "Producer", "plan": plan}}
    with pytest.raises(ValueError, match="SOURCE_STORAGE_DECLARED_READER_DRIFT"):
        storage_manifest([("Producer", {"methods": [{**method, "static": False}]})])
    with pytest.raises(ValueError, match="SOURCE_STORAGE_MANIFEST_DUPLICATE_ATOM"):
        storage_manifest([("Producer", parts), ("Other", parts)])


def test_live_role_resolution_uses_classified_peer_before_choosing_output_shape():
    from minecraft_mod_ai.source_producer_abi import plan_source_dependency_graph
    rows = [{"atomic_ref": ref, "record_ref": "r", "source_text": purpose,
             "record": {"source_requirement_id": "r"}}
            for ref, purpose in (("data", "Build required lookup data"),
                                 ("use", "Consume the lookup data"))]
    symbols = {"example.Host": {"kind": "CLASS", "owner": "example.Host", "access": 1}}
    calls = []

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            payload = json.loads(messages[-1]["content"])
            ref = payload["source_atom"]["atomic_ref"]
            props = parameters["properties"]
            calls.append((ref, list(props)))
            if "mode" in props:
                return {"mode": "unresolved" if ref == "data" else "authored_operation"}
            if "role" in props:
                assert payload["classified_same_requirement_obligations"][0]["selected_mode"] == "authored_operation"
                assert "shape" not in props
                return {"role": "produce_output"}
            assert props["consumer_index"]["enum"] == [-1, 1]
            return {"consumer_index": 1}

    assert plan_source_dependency_graph(Router(), rows, [], symbols=symbols) == {
        "data": {"mode": "source_required", "consumer_atomic_ref": "use"},
        "use": {"mode": "authored_operation"},
    }
    assert calls == [("data", ["mode"]), ("use", ["mode"]),
                     ("data", ["role"]), ("data", ["consumer_index"])]


@pytest.mark.parametrize("role", ["author_operation", "unresolved"])
def test_live_role_resolution_never_invents_a_consumer(role):
    from minecraft_mod_ai.source_producer_abi import plan_source_dependency_graph
    rows = [{"atomic_ref": "a", "record_ref": "r", "source_text": "Owned work",
             "record": {"source_requirement_id": "r"}}]
    symbols = {"example.Host": {"kind": "CLASS", "owner": "example.Host", "access": 1}}

    class Router:
        def generate_structured_data(self, role_name, messages, *, data_name, parameters):
            props = parameters["properties"]
            if "mode" in props:
                return {"mode": "unresolved"}
            assert props["role"]["enum"] == ["author_operation", "unresolved"]
            return {"role": role}

    if role == "unresolved":
        with pytest.raises(ValueError, match="SOURCE_PRODUCER_ROUTE_UNRESOLVED"):
            plan_source_dependency_graph(Router(), rows, [], symbols=symbols)
    else:
        assert plan_source_dependency_graph(Router(), rows, [], symbols=symbols) == {
            "a": {"mode": "authored_operation"}}


def test_live_resolved_output_still_requires_an_accepted_consumer():
    from minecraft_mod_ai.source_producer_abi import plan_source_dependency_graph
    rows = [{"atomic_ref": ref, "record_ref": "r", "source_text": ref,
             "record": {"source_requirement_id": "r"}} for ref in ("data", "effect")]
    symbols = {"example.Host": {"kind": "CLASS", "owner": "example.Host", "access": 1}}

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            props = parameters["properties"]
            ref = json.loads(messages[-1]["content"])["source_atom"]["atomic_ref"]
            if "mode" in props:
                return {"mode": "unresolved" if ref == "data" else "authored_operation"}
            if "role" in props:
                return {"role": "produce_output"}
            return {"consumer_index": -1}

    with pytest.raises(ValueError, match="SOURCE_PRODUCER_ROUTE_UNRESOLVED"):
        plan_source_dependency_graph(Router(), rows, [], symbols=symbols)


def test_map_map_storage_abi_compiles_verifies_and_supports_keyed_record_tables():
    from minecraft_mod_ai._source_storage_shapes import (
        parse_materialized_storage_type, storage_shape_descriptions,
    )
    from minecraft_mod_ai.source_producer_abi import _VALUE_TYPES

    assert storage_shape_descriptions()["map_map"] == "java.util.Map<K,java.util.Map<F,V>>"
    types = storage_types([])
    plan = compile_storage(ATOM, "map_map", types, [0, 0, 0])
    assert plan["java_type"] == "java.util.Map<java.lang.String, java.util.Map<java.lang.String, java.lang.String>>"
    assert parse_materialized_storage_type(plan["java_type"].replace(" ", ""), _VALUE_TYPES) == (
        "map_map", ("java.lang.String", "java.lang.String", "java.lang.String"),
    )
    assert "unmodifiableMap(new java.util.LinkedHashMap<>(entry.getValue()))" in reader_expression(plan)
    field = plan["field"]
    valid_body = field + '.computeIfAbsent("entry_a", key -> new java.util.LinkedHashMap<>()).put("tag", "alpha");'
    verify_storage_write(valid_body, plan, "Producer")
    with pytest.raises(ValueError, match="SOURCE_STORAGE_"):
        verify_storage_write(
            field + '.computeIfAbsent("entry_a", key -> new java.util.LinkedHashMap<>()).add("alpha");',
            plan, "Producer",
        )


def test_registry_record_batch_repairs_duplicate_keys_once_and_fails_closed():
    from minecraft_mod_ai.registry_record_batch import collect_registry_entries

    duplicate_reply = {
        "entries": [
            {"key": "group_a", "value": {"fields": [{"key": "id", "value": "x"}]}},
            {"key": "group_a", "value": {"fields": [{"key": "id", "value": "y"}]}},
        ]
    }
    fixed_reply = {
        "entries": [
            {"key": "group_a", "value": [
                {"fields": [{"key": "id", "value": "x"}]},
                {"fields": [{"key": "id", "value": "y"}]},
            ]},
        ]
    }

    class RepairRouter:
        def __init__(self, replies):
            self.replies = iter(replies)
            self.calls = []

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.calls.append((data_name, messages))
            return next(self.replies)

    messages = [{"role": "user", "content": json.dumps({"source_records": [{"record": {"kind": "data"}}]})}]
    def pointer(path):
        return "/" + "/".join(path)

    def validate(reply, _schema):
        return reply

    router = RepairRouter([duplicate_reply, fixed_reply])
    result = collect_registry_entries(router, messages, "abc123", pointer, validate)
    assert result["root_kind"] == "map"
    assert len(router.calls) == 2
    assert router.calls[1][0] == "design_registry_entries_abc123_repair"
    assert "group_a" in router.calls[1][1][0]["content"]

    failing = RepairRouter([duplicate_reply, duplicate_reply])
    with pytest.raises(ValueError, match="REGISTRY_RECORD_INVALID_OR_DUPLICATE_KEY"):
        collect_registry_entries(failing, messages, "abc123", pointer, validate)
    assert len(failing.calls) == 2


def test_registry_record_batch_rejects_repeated_nested_rows_before_repair():
    from minecraft_mod_ai.registry_record_batch import collect_registry_entries

    payload = {
        "entries": [{"key": "season", "value": [{"fields": [
            {"key": "crop", "value": "apple"},
            {"key": "crop", "value": "berry"},
            {"key": "crop", "value": "apple"},
        ]}]}]
    }

    class Router:
        calls = []

        def generate_structured_data(self, _role, _messages, *, data_name, parameters):
            self.calls.append(data_name)
            return payload

    router = Router()
    with pytest.raises(ValueError, match="REGISTRY_RECORD_INVALID_OR_DUPLICATE_KEY"):
        collect_registry_entries(
            router, [{"content": json.dumps({"source_records": []})}], "nested",
            lambda path: "/" + "/".join(path), lambda reply, _schema: reply,
        )
    assert router.calls == ["design_registry_entries_nested"]
