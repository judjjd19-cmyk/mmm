"""Typed callback and incremental value regression tests."""
from types import SimpleNamespace
import pytest

from minecraft_mod_ai.host_typed_callback import compile_standalone_value, _single_value_graph
from minecraft_mod_ai.host_callback_dispatch import select_callback_results
from minecraft_mod_ai.incremental_java_typecheck import binary_type, bound_parameter, require_assignable
from minecraft_mod_ai.incremental_java_values_model import JavaValue


class SingleValueRouter:
    def __init__(self, bodies):
        self.bodies = iter(bodies)
        self.requests = []

    def generate_java_source(self, *args, **kwargs):
        pytest.fail("Raw compilation units may not be requested for callback values")

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        assert "_scoped_value_body" in data_name
        assert set(parameters["properties"]) == {"implementation"}
        assert parameters["required"] == ["implementation"]
        assert parameters["additionalProperties"] is False
        self.requests.append((data_name, messages))
        return {"implementation": next(self.bodies)}


def test_callback_return_is_rendered_and_validated():
    symbols = {"java.lang.Object": {"kind": "CLASS", "owner": "java.lang.Object", "access": 1}}
    router = SingleValueRouter(["return 7;"] * 3)
    assert compile_standalone_value(router, [], symbols=symbols,
        parameters=[], java_type="int", data_name="test", purpose="Supply typed result") == "7"
    assert select_callback_results(router, {"return_type": "int", "parameters": []}, symbols) == {
        "unhandled": "7", "handled": "7"}
    assert len(router.requests) == 3


def test_callback_value_graph_cannot_smuggle_statement():
    with pytest.raises(ValueError, match="SINGLE_VALUE_REQUIRED"):
        _single_value_graph([{"node_id": "effect", "op": "assign", "input_refs": []}])


def test_callback_value_rejects_multiple_statements_then_uses_only_the_bound_input():
    router = SingleValueRouter(["int next = current + 1; return next;", "return current;"])
    symbols = {"java.lang.Object": {"kind": "CLASS", "owner": "java.lang.Object", "access": 1}}
    result = compile_standalone_value(router, [], symbols=symbols, java_type="int",
        parameters=[{"name": "current", "type": "int"}], data_name="actual_value",
        purpose="Read the exact current value")
    assert result == "current"
    assert len(router.requests) == 2
    assert "CALLBACK_TYPED_SINGLE_VALUE_REQUIRED" in str(router.requests[1][1])


def test_numeric_promotion_and_invalid_primitive_conversion():
    builder = SimpleNamespace()
    assert binary_type(builder, "+", JavaValue("1", "int"), JavaValue("2L", "long")) == "long"
    with pytest.raises(ValueError, match="JAVA_TYPED_BOOLEAN"):
        binary_type(builder, "&&", JavaValue("1", "int"), JavaValue("true", "boolean"))
    with pytest.raises(ValueError, match="JAVA_TYPED_VALUE_MISMATCH"):
        require_assignable(builder, "long", "int", slot="argument:0")


def test_generic_method_bound_not_substituted_as_invariant_object():
    contract = {"type_parameters": ["T"]}
    assert bound_parameter(contract, "java.util.List<T>") == "java.util.List<? extends java.lang.Object>"


def test_single_value_recovery_targets_producer_not_return_wrapper():
    from minecraft_mod_ai.construction_feedback import value_revision_target, replace_node
    from minecraft_mod_ai.construction_operation_choices import dependency_revision_choices, dependency_revision_schema

    nodes = [
        {"node_id": "return", "op": "return", "typed_result": "void",
         "input_refs": ["producer"], "attributes": {}},
        {"node_id": "producer", "op": "call", "typed_result": "boolean",
         "input_refs": ["operand"], "attributes": {"symbol_ref": "actual#read"}},
    ]
    state = SimpleNamespace(selection_goal={"node_id": "operand"}, lookup={},
        memory=SimpleNamespace(active=[], records={}), node_purposes={}, symbols={})
    assert [row["node_id"] for row in dependency_revision_choices(state, nodes)] == ["producer", "return"]
    assert [row["node_id"] for row in dependency_revision_choices(
        state, nodes, operation_scope="single_value")] == ["producer"]
    state.selection_goal = {"node_id": "producer"}
    assert not dependency_revision_schema(state, nodes, operation_scope="single_value")
    assert value_revision_target(nodes, "return") == "producer"
    assert value_revision_target(nodes[:1], "return") == "producer"
    assert value_revision_target(nodes, "producer") == "producer"
    with pytest.raises(ValueError, match="CONSTRUCTION_REVISION_NO_PROGRESS"):
        replace_node(nodes, dict(nodes[0]))
    replacement = {"node_id": "producer", "op": "parameter", "typed_result": "boolean",
                   "input_refs": [], "attributes": {"name": "allowed"}}
    revised = replace_node(nodes, replacement)
    assert revised == (nodes[0], replacement)
    _single_value_graph(revised)
