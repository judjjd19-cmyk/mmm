"""Feature-independent generated-call safety regression tests."""
from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace
import pytest

from minecraft_mod_ai.incremental_java_dependency_guard import _reaches, selectable_generated_call


def method(id, name, *, status="complete", parameters=(), body=None, **kw):
    return {"id": id, "name": name, "owner": "Feature", "kind": "method",
            "implementation_status": status,
            "metadata": {"parameters": [{"type": p} for p in parameters]},
            "body": body or [], **kw}


def row(method):
    return {**method["metadata"], "id": method["id"], "name": method["name"],
            "owner": method["owner"], "kind": "METHOD"}


def builder(current, *other):
    return SimpleNamespace(member=current, program={"members": [current, *other]})


def _live_function(function, *, parent=None, namespace=None):
    module = ast.parse((Path(__file__).parents[1] / "minecraft_mod_ai" /
                        ("incremental_java_author.py" if parent else "incremental_java_values_members.py")).read_text())
    nodes = module.body if parent is None else next(
        n for n in module.body if isinstance(n, ast.ClassDef) and n.name == parent).body
    func = next(n for n in nodes if isinstance(n, ast.FunctionDef) and n.name == function)
    ctx = dict(namespace or {})
    exec(compile(ast.Module(body=[func], type_ignores=[]), function, "exec"), ctx)
    return ctx[function]


def test_self_and_active_ancestor_unselectable():
    current = method("m3", "current", status="authoring")
    parent = method("m1", "parent", status="authoring")
    assert not selectable_generated_call(builder(current, parent), row(current))
    assert not selectable_generated_call(builder(current, parent), row(parent))


def test_same_method_name_distinct_overload_remains_allowed():
    current = method("m3", "name", status="authoring", parameters=("int",))
    active = builder(current)
    assert not selectable_generated_call(active, {"kind": "METHOD", "owner": "Feature",
                                                  "name": "name", "parameters": ["int"]})
    assert selectable_generated_call(active, {"kind": "METHOD", "owner": "Feature",
                                              "name": "name", "parameters": ["long"]})


def test_generated_call_graph_cycle_rejected_before_call_is_model_selected():
    current = method("m3", "current", status="authoring")
    a = method("m1", "a", body=[{"id": "n1", "op": "call", "target_member_id": "m2"}])
    b = method("m2", "b", body=[{"id": "n2", "op": "call", "target_member_id": "m3"}])
    assert _reaches([current, a, b], "m1", "m3")
    assert not selectable_generated_call(builder(current, a, b), row(a))


def test_legacy_nested_call_graph_is_detected_without_new_id_field():
    current = method("m3", "current", status="authoring")
    a = method("m1", "a", body=[{"id": "n1", "op": "if", "body": [
        {"id": "n2", "op": "call", "receiver": "this", "method": "current",
         "call_contract": {"owner": "Feature", "parameters": []}}], "otherwise": []}])
    assert not selectable_generated_call(builder(current, a), row(a))


def test_completed_independent_helper_and_field_are_still_selectable():
    current = method("m3", "current", status="authoring")
    other = method("m2", "other")
    assert selectable_generated_call(builder(current, other), row(other))
    assert selectable_generated_call(builder(current), {"kind": "FIELD", "name": "counter"})


def test_actual_generated_catalog_never_exposes_current_method():
    function = _live_function("_generated_page", namespace={
        "_PAGE": 10, "_generated": lambda builder, owner, kind: builder.catalog,
        "_eligible": lambda row, receiver, kind, **kw: row.get("kind") == kind,
        "selectable_generated_call": selectable_generated_call,
        "_default_constructor": lambda builder, owner: []})
    current = method("m3", "current", status="authoring")
    other = method("m4", "other")
    b = builder(current, other)
    b.catalog = [row(current), row(other)]
    selected, total = function(b, SimpleNamespace(java_type="Feature"), "METHOD", "", 0, {})
    assert list(selected) == ["m4"] and total == 1


def test_generated_page_pagination_still_supports_many_helpers():
    function = _live_function("_generated_page", namespace={
        "_PAGE": 10, "_generated": lambda builder, owner, kind: builder.catalog,
        "_eligible": lambda row, receiver, kind, **kw: row.get("kind") == kind,
        "selectable_generated_call": selectable_generated_call,
        "_default_constructor": lambda builder, owner: []})
    current = method("m3", "current", status="authoring")
    others = [method(f"m{i+4}", f"helper{i}") for i in range(30)]
    b = builder(current, *others); b.catalog = [row(x) for x in others]
    receiver = SimpleNamespace(java_type="Feature")
    left, total = function(b, receiver, "METHOD", "", 0, {})
    right, _ = function(b, receiver, "METHOD", "", 10, {})
    assert len(left) == len(right) == 10 and total == 30


def test_call_graph_helper_noop_never_certifies_observable_callback():
    import minecraft_mod_ai.incremental_java_history as history
    from minecraft_mod_ai.incremental_java_dependency_guard import _resolved_target
    module = ast.parse((Path(__file__).parents[1] / "minecraft_mod_ai/incremental_java_author.py").read_text())
    names = {"_reachable_nodes", "_member_local_names", "_node_has_potential_effect",
             "_member_has_potential_effect", "_assert_live_behavior_entrypoints"}
    selected = [n for n in module.body if isinstance(n, ast.FunctionDef) and n.name in names]
    ctx = {"__package__": "minecraft_mod_ai", "__name__": "minecraft_mod_ai.incremental_java_author",
           "walk_nodes": history.walk_nodes}
    exec(compile(ast.Module(body=selected, type_ignores=[]), "effect", "exec"), ctx)
    callback = method("m1", "callback", registrar=True,
                      body=[{"id": "n1", "op": "call", "target_member_id": "m2"}])
    noop = method("m2", "noop", body=[{"id": "n2", "op": "local",
                                     "name": "temporary", "value": "1"}])
    with pytest.raises(RuntimeError, match="NO_OBSERVABLE_ACTION"):
        ctx["_assert_live_behavior_entrypoints"]({"members": [callback, noop]})
    noop["body"] = [{"id": "n2", "op": "assign", "target": "this.counter", "value": "1"}]
    ctx["_assert_live_behavior_entrypoints"]({"members": [callback, noop]})


def test_lookup_duplicate_is_memoized_and_stops_no_progress_search():
    from copy import deepcopy
    current = method("m3", "current", status="authoring")
    class FakeAPI:
        calls = 0
        def lookup(self, query, offset):
            self.calls += 1
            return {"methods": ["setEnergy"]}
    class Builder:
        member = current
        api = FakeAPI()
        current_operation = "lookup"
        _progress_epoch = {}
        _lookup_pages = {}
        _exhausted_lookup_epochs = set()
        def ask(self, *args):
            return {"query": "World#setEnergy", "offset": 0}
    b = Builder()
    lookup = _live_function("lookup", parent="IncrementalJavaBuilder",
        namespace={"SCHEMAS": {"lookup": {}}, "lookup_work": lambda *args: None,
                   "deepcopy": deepcopy})
    lookup(b); lookup(b)
    assert b.api.calls == 1 and ("m3", 0) in b._exhausted_lookup_epochs


def test_generated_method_calls_inside_value_expressions_are_graph_edges():
    from minecraft_mod_ai.incremental_java_dependency_guard import _record_generated_call, _targets
    current = method("m3", "current", status="authoring")
    child = method("m2", "child", body=[{"id": "n1", "op": "call", "target_member_id": "m3"}])
    parent = method("m1", "parent", body=[{
        "id": "n2", "op": "return", "value": "child()", "invoked_generated_member_ids": ["m2"]
    }])
    b = builder(current, child, parent)
    b.drafts = [{"id": "n3", "op": "assign"}]
    _record_generated_call(b, "m2")
    _record_generated_call(b, "m2")
    assert b.drafts[0]["invoked_generated_member_ids"] == ["m2"]
    assert _targets(b.drafts[0], b.program["members"]) == ["m2"]
    assert not selectable_generated_call(b, row(parent))


def test_helper_value_selector_must_validate_active_and_cyclic_declarations():
    source = (Path(__file__).parents[1] /
              "minecraft_mod_ai/incremental_java_values.py").read_text()
    module = ast.parse(source)
    cls = next(n for n in module.body if isinstance(n, ast.ClassDef) and n.name == "ValueAuthor")
    finish = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "_finish_helper")
    namespace = {"__name__": "minecraft_mod_ai.incremental_java_values",
                 "__package__": "minecraft_mod_ai", "finish_new_members": lambda *args: None}
    exec(compile(ast.Module(body=[finish], type_ignores=[]), "finish_helper", "exec"), namespace)
    current = method("m3", "current", status="authoring")
    another = method("m2", "other")
    b = builder(current, another)
    b.pending, b.value_stack = [], []
    author = SimpleNamespace(builder=b)
    assert namespace["_finish_helper"](author, another, 0)["id"] == "m2"
    assert namespace["_finish_helper"](author, current, 0) is None


def test_platform_index_cannot_reintroduce_current_generated_overload():
    source = (Path(__file__).parents[1] /
              "minecraft_mod_ai/incremental_java_calls.py").read_text()
    module = ast.parse(source)
    fn = next(n for n in module.body if isinstance(n, ast.FunctionDef)
              and n.name == "_api_methods")
    current = method("m3", "current", status="authoring")
    b = builder(current)
    b.api = SimpleNamespace(override=lambda *a: ())
    candidate = {"kind": "METHOD", "owner": "Feature", "name": "current",
                 "parameters": []}
    independent = {"kind": "METHOD", "owner": "Feature", "name": "setValue",
                   "parameters": ["int"]}
    namespace = {
        "_erase": lambda x: x,
        "_lookup_pages": lambda *args: [{"members": [candidate, independent]}],
        "_page_methods": lambda page, owner, method: [
            row for row in page["members"] if row["name"] == method
        ],
        "_method_key": lambda row: (row["name"], tuple(row["parameters"])),
        "selectable_generated_call": selectable_generated_call,
    }
    exec(compile(ast.Module(body=[fn], type_ignores=[]), "api_gate", "exec"), namespace)
    assert namespace["_api_methods"](b, "Feature", "current") == []
    assert namespace["_api_methods"](b, "Feature", "setValue") == [independent]
