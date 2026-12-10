"""Only implementation data crosses the model boundary; the host emits Java frames."""
from __future__ import annotations

import json

import pytest

from minecraft_mod_ai import llama_exact_context
from minecraft_mod_ai.host_java_member_escalation import author_scoped_source_body
from minecraft_mod_ai.model_adapters import llama_cpp_adapter
from minecraft_mod_ai.model_adapters.base import AdapterConfig, ModelConfigurationError
from minecraft_mod_ai.structured_output import StructuredOutputValidationError
from test_first_pass_java_data_transport import DataRouter
from minecraft_mod_ai.java_region_parser import JavaRegionParseError


FRAME = {"kind": "constructor", "prefix": (
    "public AlienCombatHostileEntity(net.minecraft.world.entity.EntityType type, "
    "net.minecraft.world.level.Level level) {\n"
), "suffix": "\n}"}


@pytest.fixture
def member_transport(monkeypatch):
    adapter = llama_cpp_adapter.LlamaCppAdapter(AdapterConfig(
        role="coder", adapter="llama_cpp", model_id="MiMo", max_new_tokens=8192,
        max_context=32768, extra={"runtime_contract": "mimo", "dynamic_output_budget": True},
    ))
    monkeypatch.setattr(adapter, "_server_url", lambda _request: "http://local/v1")
    monkeypatch.setattr(llama_exact_context, "capacity_safe_payload",
                        lambda _url, payload, **_kwargs: dict(payload))

    class Transport:
        def __init__(self, *responses):
            self.responses = responses
            self.requests = []

        def author(self, frame=FRAME):
            def completion(_url, payload):
                index = min(len(self.requests), len(self.responses) - 1)
                self.requests.append(payload)
                return {"content": self.responses[index]}

            monkeypatch.setattr(llama_cpp_adapter, "_completion_message", completion)
            return author_scoped_source_body(
                DataRouter(adapter), [], data_name="submit_java_implementation_1",
                frame=frame, require_effect=False,
            )

    return Transport


def _correction(request):
    return json.loads(next(message["content"] for message in reversed(request["messages"])
                           if message["role"] == "user"))


def test_constructor_body_is_json_decoded_then_host_framed(member_transport):
    body = "    super(type, level);"
    router = member_transport(json.dumps({"implementation": body}))
    assert router.author() == FRAME["prefix"] + body + FRAME["suffix"]
    request = router.requests[0]
    assert "grammar" not in request
    assert "maxLength" not in request["json_schema"]["properties"]["implementation"]
    assert not request.get("tools")
    assert request["chat_template_kwargs"] == {"enable_thinking": False}


def test_json_transport_distinguishes_layout_newlines_from_java_string_escapes(member_transport):
    frame = {"kind": "method", "prefix": "public String text() {\n", "suffix": "\n}"}
    body = 'String path = "C:\\\\new";\nreturn path + "\\n";'
    source = member_transport(json.dumps({"implementation": body})).author(frame)
    assert source == frame["prefix"] + body + frame["suffix"]
    assert '"\\n"' in source
    assert '"C:\\\\new"' in source


def test_long_implementation_keeps_every_statement_without_transport_page_cap(member_transport):
    frame = {"kind": "method", "prefix": "public void work() {\n", "suffix": "\n}"}
    body = "\n".join(f"int local{i} = {i};" for i in range(1500))
    assert len(body) > 16384
    assert member_transport(json.dumps({"implementation": body})).author(frame) == (
        frame["prefix"] + body + frame["suffix"])


@pytest.mark.parametrize("response", [
    '{"wrong": "super(type, level);"}',
    '{"implementation": 1}',
    '{"implementation": "super(type, level);", "signature": "Other"}',
    '"super(type, level);"',
    'super(type, level);',
])
def test_invalid_implementation_envelope_preserves_rejected_content(response, member_transport):
    router = member_transport(response)
    try:
        value = json.loads(response)
    except json.JSONDecodeError:
        with pytest.raises((StructuredOutputValidationError, json.JSONDecodeError)) as failure:
            router.author()
        assert getattr(failure.value, "output", getattr(failure.value, "doc", None)) == response
        assert len(router.requests) == 2
    else:
        if not isinstance(value, dict):
            with pytest.raises(ModelConfigurationError, match="STRUCTURED_DATA_OBJECT_REQUIRED"):
                router.author()
            assert len(router.requests) == 1
        else:
            with pytest.raises(StructuredOutputValidationError) as failure:
                router.author()
            assert json.loads(failure.value.output) == value
            assert len(router.requests) == 2


@pytest.mark.parametrize("body", [
    'super(type, level); } public void extra() {',
    'super(type, level); } } class Extra { void extra() {',
    'public AlienCombatHostileEntity() {}',
])
def test_implementation_cannot_replace_signature_or_escape_member(body, member_transport):
    with pytest.raises(JavaRegionParseError):
        member_transport(json.dumps({"implementation": body})).author()


def test_empty_initializer_only_uses_host_approved_uninitialized_field(member_transport):
    frame = {"kind": "field", "prefix": "private int count = ", "suffix": ";",
             "empty_value": "private int count;"}
    assert member_transport('{"implementation": ""}').author(frame) == frame["empty_value"]
    del frame["empty_value"]
    with pytest.raises((JavaRegionParseError, StructuredOutputValidationError)):
        member_transport('{"implementation": ""}').author(frame)


def test_production_literal_newline_failure_is_returned_as_member_correction(member_transport):
    # The exact output shape from production: a full declaration with literal
    # backslash-n characters and an extra escaped newline after its closing brace.
    rejected = FRAME["prefix"].replace("\n", "\\n") + (
        "    super(type, level);\\n}\\n")

    router = member_transport(rejected, '{"implementation": "    super(type, level);"}')
    assert router.author() == FRAME["prefix"] + "    super(type, level);" + FRAME["suffix"]
    assert len(router.requests) == 2
    correction = _correction(router.requests[1])
    assert correction["immutable_signature"] == FRAME["prefix"]
    assert "INVALID_MEMBER" in correction["diagnostic"]


def test_persistent_invalid_response_stops_after_one_member_correction(member_transport):
    router = member_transport('{"implementation": "super(type, level); } void escape() {"}')
    with pytest.raises(JavaRegionParseError):
        router.author()
    assert len(router.requests) == 2


def test_native_payload_enforces_member_boundaries_without_a_full_java_peg(member_transport):
    router = member_transport('{"implementation": "super(type, level);"}')
    router.author()
    payload = router.requests[0]
    assert "grammar" not in payload
    schema = payload["json_schema"]
    assert schema["required"] == ["implementation"]
    assert schema["additionalProperties"] is False
    assert "maxLength" not in schema["properties"]["implementation"]
    assert payload["chat_template_kwargs"] == {"enable_thinking": False}


def test_native_route_keeps_exact_rejected_json_for_diagnostics(member_transport):
    rejected = 'not JSON with non-member text'
    router = member_transport(rejected)
    with pytest.raises((StructuredOutputValidationError, json.JSONDecodeError)) as failure:
        router.author()
    assert getattr(failure.value, "output", getattr(failure.value, "doc", None)) == rejected
    assert len(router.requests) == 2
    assert _correction(router.requests[1])["previous_implementation"] is None


def test_host_removes_only_proven_surplus_outer_brace(member_transport):
    # Replay from production-logs (14): the model repeated a host-owned
    # trailing brace after two legitimate registration calls.
    frame = {"kind": "method", "prefix": "public void onInitialize() {\n",
             "suffix": "\n}"}
    body = ("registerBehavior48b495a6ef6dd67d6375();\n"
            "registerBehavior0a2ee99147396b090c42();\n}")
    accepted = member_transport(json.dumps({"implementation": body})).author(frame)
    assert accepted.count("registerBehavior48b495a6ef6dd67d6375();") == 1
    assert accepted.count("registerBehavior0a2ee99147396b090c42();") == 1
    assert accepted == frame["prefix"] + body[:-1].rstrip() + frame["suffix"]


def test_host_does_not_strip_valid_java_control_flow_braces(member_transport):
    frame = {"kind": "method", "prefix": "public void action() {\n",
             "suffix": "\n}"}
    body = "if (true) { System.out.println(1); }"
    assert member_transport(json.dumps({"implementation": body})).author(frame) == (
        frame["prefix"] + body + frame["suffix"])


def test_host_rejects_extra_declarations_even_with_surplus_brace(member_transport):
    frame = {"kind": "method", "prefix": "public void action() {\n",
             "suffix": "\n}"}
    body = "return; } void inject() {"
    with pytest.raises(JavaRegionParseError):
        member_transport(json.dumps({"implementation": body})).author(frame)
