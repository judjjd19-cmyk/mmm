import json

from minecraft_mod_ai.host_java_member_escalation import author_scoped_source_body


def test_scoped_body_implements_real_member_without_operation_graph():
    frame = {"kind": "method", "prefix": "private static void connect() {\n",
             "suffix": "\n}", "host_single_source_record": "resources[0]"}
    calls = []

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            calls.append(data_name)
            assert list(parameters["properties"]) == ["implementation"]
            return {"implementation": "example.External.publish(7);"}

    assert author_scoped_source_body(
        Router(), [], data_name="connect", frame=frame
    ) == frame["prefix"] + "example.External.publish(7);" + frame["suffix"]
    assert calls == ["connect_body"]


def test_scoped_body_corrects_invalid_body_without_repeating_graph():
    frame = {"kind": "method", "prefix": "private static void connect() {\n",
             "suffix": "\n}", "host_single_source_record": "resources[0]"}
    calls = []

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            calls.append(data_name)
            if len(calls) == 1:
                return {"implementation": "java.lang.System.nanoTime();"}
            assert "JAVA_MEMBER_RECOVERY_EFFECT_REQUIRED" in json.loads(messages[-1]["content"])["diagnostic"]
            return {"implementation": "example.External.publish(7);"}

    source = author_scoped_source_body(Router(), [], data_name="connect", frame=frame)
    assert "publish(7)" in source
    assert calls == ["connect_body", "connect_body_correction"]


def test_scoped_body_corrects_schema_failure_without_repeating_a_whole_class():
    from minecraft_mod_ai.structured_output import StructuredOutputValidationError

    frame = {"kind": "method", "prefix": "private static int value() {\n", "suffix": "\n}"}
    rejected = "private static void other() {}\n" * 400
    calls = []

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            calls.append(data_name)
            if len(calls) == 1:
                raise StructuredOutputValidationError(
                    output=json.dumps({"implementation": rejected}),
                    errors=[repr(rejected) + " is too long"],
                )
            correction = json.loads(messages[-1]["content"])
            assert "INVALID_MEMBER_ENVELOPE" in correction["diagnostic"]
            assert rejected[:50] not in messages[-1]["content"]
            return {"implementation": "return 3;"}

    assert author_scoped_source_body(
        Router(), [], data_name="value", frame=frame, require_effect=False,
    ) == frame["prefix"] + "return 3;" + frame["suffix"]
    assert calls == ["value_body", "value_body_correction"]


def test_scoped_body_retries_an_exhausted_decode_without_using_partial_code():
    from minecraft_mod_ai.llama_finish_reason_contract import (
        LlamaCompletionBoundaryError, OUTPUT_EXHAUSTED,
    )
    from minecraft_mod_ai.model_adapters.base import ModelBackendError

    frame = {"kind": "method", "prefix": "private static int value() {\n", "suffix": "\n}"}
    calls = []

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            calls.append(data_name)
            if len(calls) == 1:
                boundary = LlamaCompletionBoundaryError(
                    "output length", kind=OUTPUT_EXHAUSTED,
                    partial_message={"content": '{"implementation":"return 1;'},
                )
                raise ModelBackendError(role=role, model_id="local", cause=boundary)
            correction = json.loads(messages[-1]["content"])
            assert "INCOMPLETE_MEMBER_OUTPUT" in correction["diagnostic"]
            assert correction["previous_implementation"] is None
            return {"implementation": "return 3;"}

    assert author_scoped_source_body(
        Router(), [], data_name="value", frame=frame, require_effect=False,
    ) == frame["prefix"] + "return 3;" + frame["suffix"]
    assert calls == ["value_body", "value_body_correction"]


def test_scoped_field_correction_preserves_verified_owner_and_method():
    frame = {
        "kind": "field", "prefix": "private static final int count = ", "suffix": ";",
        "host_source_auxiliary": True,
        "host_verified_prerequisite_api": [
            {"types": [
                {"owner": "example.Items", "members": ["public static void register()"]},
                {"owner": "example.Registry", "members": ["public static int count()"]},
            ]},
        ],
    }
    calls = []

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            calls.append(data_name)
            if len(calls) == 1:
                return {"implementation": "example.Items.count()"}
            correction = json.loads(messages[-1]["content"])
            assert "example.Items.count absent from materialized declarations" in correction["diagnostic"]
            assert "methods on this owner: register" in correction["diagnostic"]
            return {"implementation": "example.Registry.count()"}

    assert author_scoped_source_body(
        Router(), [], data_name="count", frame=frame, require_effect=False,
    ) == "private static final int count = example.Registry.count();"
    assert calls == ["count_body", "count_body_correction"]


def test_scoped_field_recovers_a_misqualified_exact_local_helper():
    method = "mmmAux_read_count_2dc4e7f45f8c2814c13b"
    frame = {
        "kind": "field", "prefix": "private static final int count = ", "suffix": ";",
        "host_single_source_record": "resources[0]", "host_source_auxiliary": True,
        "host_source_producer_owner": "SourceOwner",
        "host_verified_prerequisite_api": [
            {"types": [{"owner": "example.Items", "members": ["public static void register()"]}]},
        ],
    }
    messages = [{
        "role": "user",
        "content": json.dumps({
            "response_source_frame": frame,
            "host_signature": frame["prefix"],
            "declared_member_api": [
                {"kind": "method", "name": method, "owner": "SourceOwner",
                 "signature": f"private static int {method}(String state)",
                 "source_owner_auxiliary": True},
            ],
        }),
    }]
    calls = []

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            calls.append(data_name)
            return {"implementation": f'example.Items.{method}("상태")'}

    source = author_scoped_source_body(
        Router(), messages, data_name="count", frame=frame, require_effect=False,
    )
    assert source == frame["prefix"] + f'SourceOwner.{method}("상태");'
    assert calls == ["count_body"]
