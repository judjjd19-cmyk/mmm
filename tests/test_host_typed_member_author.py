"""Typed member bridge regression tests (no raw Java model output)."""
import json
from collections import deque
from types import SimpleNamespace
import pytest

from minecraft_mod_ai.host_typed_member_author import HostTypedMemberCompiler, parsed_member_inventory
from minecraft_mod_ai.typed_generic_flow import iterable_element_type, validate_receiver_arguments
from minecraft_mod_ai.construction_operation_contracts import result_fits
from minecraft_mod_ai.model_router import ModelRouter


def cls(name, **kw):
    return {"kind": "CLASS", "owner": name, "name": name.rsplit(".", 1)[-1],
            "access": 1, "superclass": "java.lang.Object" if name != "java.lang.Object" else "",
            "interfaces": [], **kw}


def node(key, op, type_, refs=(), **attrs):
    return {"node_id": key, "op": op, "typed_result": type_, "input_refs": list(refs),
            "attributes": attrs}


def test_member_compiler_renders_typed_graph_without_raw_java(monkeypatch):
    from minecraft_mod_ai import construction_author
    calls = []
    def choose_graph(router, task, context):
        calls.append(task.owner_symbol)
        nodes = [node("value", "literal", "int", value=7)]
        context["completion_validator"](nodes)
        return nodes
    monkeypatch.setattr(construction_author, "author_task_operations", choose_graph)
    class Router:
        def generate_java_source(self, *args, **kwargs):
            pytest.fail("raw Java must not be requested")
    compiler = HostTypedMemberCompiler({"java.lang.Object": cls("java.lang.Object")},
        outer_owner="example.Host", target_path="src/main/java/example/Host.java")
    source = compiler.author(Router(), [], data_name="field",
        frame={"kind": "field", "prefix": "private static final int COUNT = ", "suffix": ";"},
        owner="Host", purpose="Supply the checked integer value")
    assert source == "private static final int COUNT = 7;"
    assert len(calls) == 1


@pytest.mark.parametrize(("selector_type", "label", "java_label"), [
    ("int", 7, "7"),
    ("java.lang.String", "ready", '"ready"'),
])
def test_member_compiler_authors_switch_after_reading_declarations(monkeypatch, selector_type, label, java_label):
    frame = {"kind": "method", "prefix": (
        f"public static int select({selector_type} code, int matched, int fallback) {{\n"
    ), "suffix": "\n}"}
    decisions = deque([
        ("construction_operation_next", {"action": "switch", "node_id": "operation_0",
                                         "purpose": "Select the matching result"}),
        ("construction_operation_bind", {"action": "write"}),
        ("construction_switch_selector_type", {"action": "declarations", "query": "", "offset": 0}),
        ("construction_switch_selector_type", {"action": "select_type", "selector_type": selector_type}),
        ("construction_switch_label_next", {"action": "value_label", "value": label}),
        ("construction_switch_label_next", {"action": "default_label"}),
        ("construction_switch_label_next", {"action": "finish_labels"}),
        ("construction_operation_switch", {"node_id": "operation_0", "typed_result": "void",
            "input_refs": ["code", "match_result", "fallback_result"],
            "attributes": {"selector_type": selector_type, "cases": [
                {"kind": "value", "value": label}, {"kind": "default"}]}}),
    ])
    for node_id, op, type_, refs, attrs in (
        ("code", "parameter", selector_type, [], {"name": "code"}),
        ("match_result", "return", "void", ["matched"], {}),
        ("fallback_result", "return", "void", ["fallback"], {}),
        ("matched", "parameter", "int", [], {"name": "matched"}),
        ("fallback", "parameter", "int", [], {"name": "fallback"}),
    ):
        decisions.extend([
            ("construction_operation_next", {"action": op, "node_id": node_id, "purpose": node_id}),
            ("construction_operation_bind", {"action": "write"}),
            ("construction_operation_" + op, {"node_id": node_id, "typed_result": type_,
                                              "input_refs": refs, "attributes": attrs}),
        ])
    decisions.append(("construction_operation_next", {"action": "complete", "purpose": "All cases return"}))

    class RecordedDecisions:
        def generate(self, request):
            expected, choice = decisions.popleft()
            assert request.metadata["mmm_data_page"] == expected
            return json.dumps(choice)

    router = ModelRouter(profile="t4_local")
    monkeypatch.setattr(router, "_new_text_adapter", lambda *args, **kwargs: RecordedDecisions())
    compiler = HostTypedMemberCompiler({name: cls(name) for name in ("java.lang.Object", "java.lang.String")},
        outer_owner="example.Host", target_path="src/main/java/example/Host.java")
    source = compiler.author(router, [], data_name="switch_member", frame=frame,
        owner="Host", purpose="Return matched for the matching case, or fallback otherwise")
    assert source == (frame["prefix"] + f"switch (code) {{\ncase {java_label} -> {{\nreturn matched;\n}}\n"
                      "default -> {\nreturn fallback;\n}\n}" + frame["suffix"])
    assert not decisions


def test_repair_inventory_comes_from_parsed_source():
    rows, headers = parsed_member_inventory(
        "package example; public class Host { private static class Storage { "
        "private static int value = 1; public static int read() { return value; } } }")
    assert set(headers) == {"Host", "Storage"}
    assert {(r["owner"], r["name"]) for r in rows} == {("Storage", "read"), ("Storage", "value")}


def graph_fixture():
    symbols = {
        "java.lang.Object": cls("java.lang.Object"),
        "java.lang.String": cls("java.lang.String"),
        "java.lang.Integer": cls("java.lang.Integer"),
        "java.lang.Iterable": cls("java.lang.Iterable", type_parameters=["T"]),
        "java.util.Collection": cls("java.util.Collection", interfaces=["java.lang.Iterable"],
            generic_interfaces=["java.lang.Iterable<E>"], type_parameters=["E"]),
        "java.util.List": cls("java.util.List", interfaces=["java.util.Collection"],
            generic_interfaces=["java.util.Collection<E>"], type_parameters=["E"]),
        "java.util.Map": cls("java.util.Map", type_parameters=["K", "V"]),
    }
    nodes = [
        node("items", "parameter", "java.util.List", name="items"),
        node("mapping", "parameter", "java.util.Map", name="mapping"),
        node("key", "literal", "java.lang.String", value="key"),
        node("wrong", "literal", "java.lang.String", value="wrong"),
        node("right", "parameter", "java.lang.Integer", name="right"),
    ]
    declaration = {"parameters": [
        {"name": "items", "type": "java.util.List", "generic_type": "java.util.List<java.lang.String>"},
        {"name": "mapping", "type": "java.util.Map", "generic_type": "java.util.Map<java.lang.String, java.lang.Integer>"},
        {"name": "right", "type": "java.lang.Integer"},
    ]}
    return SimpleNamespace(symbols=symbols, known_types=set(symbols),
        nodes={v["node_id"]: v for v in nodes}, types={v["node_id"]: v["typed_result"] for v in nodes},
        declaration=declaration, assignable=lambda a, b: a == b or b == "java.lang.Object")


def test_iterable_type_follows_inspected_generic_inheritance():
    g = graph_fixture()
    assert iterable_element_type(g, "items") == "java.lang.String"
    g.declaration["parameters"][0].pop("generic_type")
    assert iterable_element_type(g, "items") == "java.lang.Object"


def test_map_receiver_rejects_mismatched_generic_value():
    g = graph_fixture()
    method = {"owner": "java.util.Map", "static": False, "generic_parameters": ["K", "V"]}
    validate_receiver_arguments(g, {"input_refs": ["mapping", "key", "right"]}, method)
    with pytest.raises(ValueError, match="CONSTRUCTION_GENERIC_ARGUMENT_TYPE"):
        validate_receiver_arguments(g, {"input_refs": ["mapping", "key", "wrong"]}, method)


def test_iterable_retrieval_still_checks_array_element_type():
    index = SimpleNamespace(assignable=lambda a,b: a == b or (a,b) == ("java.util.List", "java.lang.Iterable"))
    contract = [{"mode": "expression", "required_shape": "iterable", "expected_element_type": "java.lang.String"}]
    assert result_fits("java.util.List", contract, index)
    assert result_fits("java.lang.String[]", contract, index)
    assert not result_fits("java.lang.Integer[]", contract, index)
    assert not result_fits("java.lang.String", contract, index)


@pytest.mark.parametrize(("op", "symbol", "inputs", "result_type", "expected"), [
    ("call", "static", ["x"], "long", "return sample.Probe.twice(((long) x));"),
    ("call", "instance", ["outer", "x"], "long", "return outer.add(((long) x));"),
    ("new", "inner", ["outer", "x"], "sample.Probe.Inner",
     "return ((sample.Probe) outer).new Inner(((long) x));"),
    ("new", "plain", ["x"], "sample.Probe.Plain",
     "return new sample.Probe.Plain(((long) x));"),
])
def test_renderer_aligns_formals_after_receiver_and_enclosing_instance(
        op, symbol, inputs, result_type, expected):
    from minecraft_mod_ai.construction_java import render_task_member
    from minecraft_mod_ai.construction_task import ConstructionTask

    owner = "sample.Probe"
    key = owner + "#test(sample.Probe,int)"
    symbols = {
        "java.lang.Object": cls("java.lang.Object"),
        owner: cls(owner),
        owner + ".Inner": cls(owner + ".Inner", enclosing_owner=owner),
        owner + ".Plain": cls(owner + ".Plain", enclosing_owner=owner),
        key: {"kind": "METHOD", "owner": owner, "name": "test", "access": 9,
              "static": True, "return_type": result_type,
              "parameters": [{"name": "outer", "type": owner}, {"name": "x", "type": "int"}]},
        "static": {"kind": "METHOD", "owner": owner, "name": "twice", "access": 9,
                   "static": True, "parameters": ["long"], "return_type": "long"},
        "instance": {"kind": "METHOD", "owner": owner, "name": "add", "access": 1,
                     "static": False, "parameters": ["long"], "return_type": "long"},
        "inner": {"kind": "CONSTRUCTOR", "owner": owner + ".Inner", "name": "<init>",
                  "access": 1, "parameters": ["long"], "return_type": "void",
                  "enclosing_instance_type": owner},
        "plain": {"kind": "CONSTRUCTOR", "owner": owner + ".Plain", "name": "<init>",
                  "access": 1, "parameters": ["long"], "return_type": "void"},
    }
    task = ConstructionTask("test_renderer", ("renderer",), "logic", "Return a typed call",
                            target_path="src/main/java/sample/Probe.java", owner_symbol=key)
    nodes = [node("outer", "parameter", owner, name="outer"), node("x", "parameter", "int", name="x")]
    nodes = [n for n in nodes if n["node_id"] in inputs]
    nodes.extend([node("call", op, result_type, inputs, symbol_ref=symbol),
                  node("result", "return", "void", ["call"])])
    assert render_task_member(task, nodes, symbols, body_only=True, host_source=True) == expected


@pytest.mark.parametrize("ending", ["", " {", " { ... }"])
def test_class_header_forms_preserve_exact_owner_in_typed_scope(ending):
    symbols = {
        "java.lang.Object": cls("java.lang.Object"),
        "example.Base": cls("example.Base"),
        "example.Listener": cls("example.Listener"),
    }
    compiler = HostTypedMemberCompiler(symbols, outer_owner="example.Host",
        target_path="src/main/java/example/Host.java")
    frame = {"kind": "method", "prefix": "public int read() {\n", "suffix": "\n}"}
    result, key, _ = compiler.scope([], frame, owner="Host", class_headers={
        "Host": {"declaration": "public final class Host extends example.Base implements example.Listener" + ending},
        "Nested": {"declaration": "private static class Nested"},
    })
    assert key == "example.Host#read()"
    assert result["example.Host"]["superclass"] == "example.Base"
    assert result["example.Host"]["interfaces"] == ["example.Listener"]
    assert result["example.Host.Nested"]["access"] == 2


@pytest.mark.parametrize("header", [
    "public class Wrong",
    "public class Host {} class Other",
    "public class Host { int injected; }",
    "public class Host implements",
])
def test_invalid_class_header_cannot_enter_typed_scope(header):
    from minecraft_mod_ai.host_typed_member_author import _parse_class_header
    with pytest.raises(ValueError):
        _parse_class_header(header, "Host")


def test_materialized_prerequisite_and_state_abi_reach_real_retrieval_index():
    from minecraft_mod_ai.host_prerequisite_api import java_api_declarations, inspected_prerequisite_symbols
    from minecraft_mod_ai.host_typed_state_access import state_access_contract, verified_state_accessor_symbols
    from minecraft_mod_ai.construction_retrieval import ConstructionEvidenceIndex

    page = java_api_declarations(
        "package sample; public class AuthoredStateModel {"
        "private static int value; public static int getState() { return value; }"
        "public static int readState_count() { return value; }"
        "public static void writeState_count(int next) { value = next; } }",
        path="src/main/java/sample/AuthoredStateModel.java")
    contracts = state_access_contract([page], state_owners={"count": "global"})
    owner = "sample.AuthoredStateModel"
    assert inspected_prerequisite_symbols([page])[owner]["name"] == "AuthoredStateModel"
    state_symbols = verified_state_accessor_symbols(contracts)
    assert state_symbols[owner]["name"] == "AuthoredStateModel"
    assert any(row.get("name") == "writeState_count" for row in state_symbols.values())
    compiler = HostTypedMemberCompiler({"java.lang.Object": cls("java.lang.Object")},
        outer_owner="sample.Host", target_path="src/main/java/sample/Host.java",
        prerequisites=[page], state_contracts=contracts)
    frame = {"kind": "method", "prefix": "public int value() {\n", "suffix": "\n}",
             "host_state_access": contracts}
    symbols, key, _ = compiler.scope([], frame, owner="Host")
    assert symbols[key]["owner"] == "sample.Host"
    index = ConstructionEvidenceIndex(symbols, {}, SimpleNamespace(),
        target_path="src/main/java/sample/Host.java", owner="sample.Host", authoring_contract={})
    assert owner in index.aliases["authoredstatemodel"]
    assert any(symbols[ref].get("name") == "readState_count" for ref in index.by_owner[owner])


def test_legacy_class_lookup_uses_real_owner_without_inventing_symbols():
    from minecraft_mod_ai.construction_retrieval import ConstructionEvidenceIndex

    owners = ("sample.one.Shared", "sample.two.Shared", "sample.Outer$Nested")
    symbols = {owner: {"kind": "CLASS", "owner": owner, "access": 1} for owner in owners}
    original = {key: dict(value) for key, value in symbols.items()}
    index = ConstructionEvidenceIndex(symbols, {}, SimpleNamespace(),
        target_path="src/main/java/sample/Host.java", owner="sample.Host", authoring_contract={})
    assert index.aliases["shared"] == set(owners[:2])
    assert index.aliases["nested"] == {owners[2]}
    assert index.aliases["sample.outer.nested"] == {owners[2]}
    assert symbols == original
