"""Typed callback and incremental value regression tests."""
from types import SimpleNamespace
import pytest

from minecraft_mod_ai.host_typed_callback import compile_standalone_value, _single_value_graph
from minecraft_mod_ai.host_callback_dispatch import select_callback_results
from minecraft_mod_ai.incremental_java_typecheck import binary_type, bound_parameter, require_assignable
from minecraft_mod_ai.incremental_java_values_model import JavaValue


class NoRawRouter:
    def generate_java_source(self, *args, **kwargs):
        pytest.fail("raw source inference is forbidden")

    def generate_structured_data(self, *args, **kwargs):
        pytest.fail("fixture supplies only the typed graph")


def test_callback_return_graph_is_rendered_and_validated(monkeypatch):
    from minecraft_mod_ai import construction_author
    def author(router, task, context):
        nodes = [
            {"node_id": "value", "op": "literal", "typed_result": "int",
             "input_refs": [], "attributes": {"value": 7}},
            {"node_id": "return", "op": "return", "typed_result": "void",
             "input_refs": ["value"], "attributes": {}},
        ]
        context["completion_validator"](nodes)
        return nodes
    monkeypatch.setattr(construction_author, "author_task_operations", author)
    symbols = {"java.lang.Object": {"kind": "CLASS", "owner": "java.lang.Object", "access": 1}}
    assert compile_standalone_value(NoRawRouter(), [], symbols=symbols,
        parameters=[], java_type="int", data_name="test", purpose="Supply typed result") == "7"
    assert select_callback_results(NoRawRouter(), {"return_type": "int", "parameters": []}, symbols) == {
        "unhandled": "7", "handled": "7"}


def test_callback_value_graph_cannot_smuggle_statement():
    with pytest.raises(ValueError, match="SINGLE_VALUE_REQUIRED"):
        _single_value_graph([{"node_id": "effect", "op": "assign", "input_refs": []}])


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
