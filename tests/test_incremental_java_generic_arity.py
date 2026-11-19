import pytest

from minecraft_mod_ai.incremental_java_context import _type_mapping


def test_parameterized_class_keeps_every_formal_binding():
    declaration = {"type_parameters": ["T", "U"]}
    result = _type_mapping(
        declaration, "example.Pair<java.lang.String, java.lang.Long>")
    assert result == {"T": "java.lang.String", "U": "java.lang.Long"}


@pytest.mark.parametrize("type_name", [
    "example.Pair<java.lang.String>",
    "example.Pair<java.lang.String, java.lang.Long, java.lang.Boolean>",
    "example.Pair<>",
])
def test_parameterized_class_cannot_silently_drop_or_add_type_arguments(type_name):
    with pytest.raises(ValueError, match="JAVA_GENERIC_TYPE_ARGUMENT_ARITY"):
        _type_mapping({"type_parameters": ["T", "U"]}, type_name)


def test_java_raw_generic_type_remains_valid():
    assert _type_mapping(
        {"type_parameters": ["T", "U"]}, "example.Pair") == {}
