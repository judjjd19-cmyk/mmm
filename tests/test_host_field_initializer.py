"""Field initializer source is a typed expression, not a Java document."""
import pytest

from minecraft_mod_ai.host_field_initializer import (
    author_host_field_initializer, compile_host_field_value,
)


def test_host_compiles_field_expression_without_freeform_source():
    field = {"kind": "field", "prefix": "private static final long count = ",
             "suffix": ";"}

    class Recorder:
        def __init__(self):
            self.calls = []
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.calls.append((role, messages, data_name, parameters))
            return {"initializer": "42L"}

    router = Recorder()
    source = author_host_field_initializer(
        router, data_name="one_field", frame=field,
        field_name="count", field_type="long",
        owner="Feature", obligation="Store the declared counter",
    )
    assert source == "private static final long count = 42L;"
    assert len(router.calls) == 1
    assert router.calls[0][0] == "coder"
    assert router.calls[0][2] == "one_field_field_value"


@pytest.mark.parametrize("injection", [
    "package injected;", "import java.util.*;", "int another = 3;",
    "7L; class Other {}", "7L; System.exit(0);",
    "7L + (0); } void extra() {",
])
def test_field_value_cannot_escape_owned_declaration(injection):
    field = {"kind": "field", "prefix": "private static final long count = ",
             "suffix": ";"}
    with pytest.raises(ValueError):
        compile_host_field_value({"initializer": injection}, field)


def test_required_field_never_receives_a_guessed_fallback():
    frame = {"kind": "field", "prefix": "private final String name = ",
             "suffix": ";"}
    with pytest.raises(ValueError, match="HOST_FIELD_REQUIRED_INITIALIZER_MISSING"):
        compile_host_field_value({"initializer": ""}, frame)


def test_optional_field_is_uninitialized_only_when_frame_authorizes_it():
    frame = {"kind": "field", "prefix": "private int total = ",
             "suffix": ";", "empty_value": "private int total;"}
    assert compile_host_field_value({"initializer": ""}, frame) == "private int total;"


def test_field_schema_refuses_extra_model_owned_declarations():
    frame = {"kind": "field", "prefix": "private int total = ",
             "suffix": ";"}
    with pytest.raises(ValueError):
        compile_host_field_value(
            {"initializer": "5", "package": "injected"}, frame)

def test_field_initializer_is_a_bounded_value_not_a_java_document():
    from minecraft_mod_ai.host_field_initializer import _FIELD_VALUE
    from minecraft_mod_ai.structured_output import StructuredOutputValidationError

    assert _FIELD_VALUE["properties"]["initializer"]["maxLength"] == 1024
    frame = {"kind": "field", "prefix": "private final String value = ",
             "suffix": ";"}

    # The largest permitted initializer is accepted as one Java expression.
    valid = '"' + "x" * 1022 + '"'
    assert len(valid) == 1024
    assert compile_host_field_value(
        {"initializer": valid}, frame
    ) == "private final String value = " + valid + ";"

    # A larger value fails at the JSON contract before Java parsing. This
    # validator deliberately raises RuntimeError, not ValueError.
    with pytest.raises(StructuredOutputValidationError) as caught:
        compile_host_field_value(
            {"initializer": "0" * 1025}, frame,
        )
    assert any(
        '$["initializer"]' in error and "too long" in error
        for error in caught.value.errors
    )
