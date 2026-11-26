"""Field initializer source is a typed expression, not a Java document."""
import pytest

from minecraft_mod_ai.host_field_initializer import (
    author_host_field_initializer, compile_host_field_value,
)


def test_host_compiles_field_expression_without_freeform_source(monkeypatch):
    field = {"kind": "field", "prefix": "private static final long count = ",
             "suffix": ";"}

    from minecraft_mod_ai.host_typed_member_author import HostTypedMemberCompiler
    from minecraft_mod_ai import construction_author
    from test_host_typed_member_author import cls, node

    def graph(router, task, context):
        nodes = [node("count", "literal", "long", value=42)]
        context["completion_validator"](nodes)
        return nodes

    monkeypatch.setattr(construction_author, "author_task_operations", graph)
    compiler = HostTypedMemberCompiler({"java.lang.Object": cls("java.lang.Object")},
        outer_owner="example.Feature", target_path="src/main/java/example/Feature.java")
    source = author_host_field_initializer(
        object(), data_name="one_field", frame=field, typed_compiler=compiler,
        field_name="count", field_type="long",
        owner="Feature", obligation="Store the declared counter",
    )
    assert source == "private static final long count = 42L;"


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

def test_field_author_does_not_publish_unparsed_json_as_java():
    frame = {"kind": "field", "prefix": "private int count = ",
             "suffix": ";", "empty_value": "private int count;"}

    class BadRouter:
        def generate_java_source(self, role, messages, *, data_name, source_frame):
            from minecraft_mod_ai.construction_source_repair import (
                validate_generated_java_source,
            )
            return validate_generated_java_source(
                "private int count = import java.util.*;",
                source_frame, source_frame["prefix"], source_frame["suffix"],
            )

    with pytest.raises(ValueError):
        author_host_field_initializer(
            BadRouter(), data_name="bad_field", frame=frame,
            field_name="count", field_type="int", obligation="one real field",
            owner="Owner",
        )


@pytest.mark.parametrize("candidate", [
    "private int count = import java.util.*;",
    "private int count = 1; int extra = 2;",
    "private int other = 1;",
])
def test_field_author_rejects_invalid_router_output_at_admission(candidate):
    frame = {"kind": "field", "prefix": "private int count = ",
             "suffix": ";", "empty_value": "private int count;"}

    class UncheckedRouter:
        def generate_java_source(self, *args, **kwargs):
            return candidate

    with pytest.raises(ValueError):
        author_host_field_initializer(
            UncheckedRouter(), data_name="field", frame=frame,
            field_name="count", field_type="int", obligation="counter",
            owner="Owner",
        )


def test_native_field_shared_admission_enforces_limit_for_replay_and_adapters():
    from minecraft_mod_ai.construction_source_repair import validate_generated_java_source
    from minecraft_mod_ai.model_adapters.base import ModelConfigurationError

    frame = {"kind": "field", "prefix": "private String value = ",
             "suffix": ";", "empty_value": "private String value;",
             "host_native_field_grammar": True,
             "host_native_field_max_initializer_chars": 1024}

    def validate(source):
        return validate_generated_java_source(
            source, frame, frame["prefix"], frame["suffix"])

    valid = frame["prefix"] + '"' + "x" * 1022 + '";'
    assert validate(valid) == valid
    assert validate(frame["empty_value"]) == frame["empty_value"]
    with pytest.raises(ModelConfigurationError, match="HOST_NATIVE_FIELD_INITIALIZER_TOO_LARGE"):
        validate(frame["prefix"] + '"' + "x" * 1023 + '";')
