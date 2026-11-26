"""Real failure from production (17): periodic source JSON cannot use text-only replay."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from minecraft_mod_ai import llama_server_hardware_policy as hardware
from minecraft_mod_ai.model_adapters import llama_cpp_adapter as adapter_module
from minecraft_mod_ai.model_adapters.base import (
    AdapterConfig, GenerationRequest, GenerationResponse, ModelBackendError,
)
from minecraft_mod_ai.llama_completion_liveness_contract import LlamaDegenerateOutputError


def _request(*, source=True, schema=None):
    return GenerationRequest(
        messages=({"role": "user", "content": "Implement one framed Java member"},),
        response_format="json", response_schema=schema,
        metadata=(
            {"mmm_source_implementation": True, "mmm_strict_source_data": True}
            if source else {"mmm_strict_structured_data": True}
        ),
    )


def test_host_framed_java_json_loop_is_replayed_once_with_new_decode_profile(monkeypatch):
    adapter = adapter_module.LlamaCppAdapter(
        AdapterConfig(role="coder", adapter="llama_cpp", model_id="test"),
    )
    monkeypatch.setattr(adapter, "_server_url", lambda _request: "http://127.0.0.1:80/v1")
    seen = []

    def turn(_adapter, url, request):
        seen.append(request)
        if len(seen) == 1:
            raise LlamaDegenerateOutputError("LLAMA_DEGENERATE_REPEATED_OUTPUT")
        return GenerationResponse(content='{"implementation":"return 7;"}')

    monkeypatch.setattr(adapter_module, "_generate_one_turn", turn)
    value = adapter.generate_turn(_request())
    assert value.content == '{"implementation":"return 7;"}'
    assert len(seen) == 2
    assert seen[1].metadata["mmm_decode_repetition_recovery"] is True
    assert seen[1].metadata["mmm_strict_source_data"] is True
    assert seen[1].response_format == "json"
    assert seen[1].response_schema is None


def test_structured_planner_json_is_not_replayed_as_free_java(monkeypatch):
    adapter = adapter_module.LlamaCppAdapter(
        AdapterConfig(role="coder", adapter="llama_cpp", model_id="test"),
    )
    monkeypatch.setattr(adapter, "_server_url", lambda _request: "http://127.0.0.1:80/v1")
    seen = []

    def turn(_adapter, url, request):
        seen.append(request)
        raise LlamaDegenerateOutputError("LLAMA_DEGENERATE_REPEATED_OUTPUT")

    monkeypatch.setattr(adapter_module, "_generate_one_turn", turn)
    with pytest.raises(ModelBackendError):
        adapter.generate_turn(_request(
            source=False, schema={"type": "object", "properties": {}, "required": []},
        ))
    assert len(seen) == 1


def test_native_payload_changes_sampling_only_for_framed_source_json():
    adapter = SimpleNamespace(config=SimpleNamespace(
        role="coder", max_new_tokens=4096, max_context=32768,
        model_id="bartowski/MiMo-V2.6-Distill-Qwen-9B-GGUF",
        extra={"runtime_contract": "mimo"},
    ))
    src = _request()
    src = GenerationRequest(
        messages=src.messages, response_format=src.response_format,
        metadata={**src.metadata, "mmm_decode_repetition_recovery": True},
    )
    replay = hardware._server_payload(adapter, src)
    assert replay["temperature"] == 0.35
    assert replay["repeat_penalty"] == 1.20
    assert replay["response_format"]["type"] == "json_object"
    strict = GenerationRequest(
        messages=src.messages, response_format="json",
        response_schema={"type": "object", "properties": {}},
        metadata={"mmm_decode_repetition_recovery": True},
    )
    normal = hardware._server_payload(adapter, strict)
    assert normal.get("repeat_penalty") != 1.20


def test_native_java_fragment_loop_recovery_switches_transport_not_validation():
    from minecraft_mod_ai.java_fragment_grammar import constrain_java_implementation
    frame = {"kind": "field", "prefix": "private Object value = ", "suffix": ";"}
    original = _request()
    original = GenerationRequest(
        messages=original.messages, response_format="json", response_schema=None,
        metadata={**original.metadata, "mmm_source_declaration_frame": frame},
    )
    replay = GenerationRequest(
        messages=original.messages, response_format="json", response_schema=None,
        metadata={**original.metadata, "mmm_decode_repetition_recovery": True},
    )
    raw = {"response_format": {"type": "json_object"}}
    assert constrain_java_implementation(raw, original)
    assert "grammar" in raw and "response_format" not in raw
    recovered = {"grammar": raw["grammar"]}
    assert constrain_java_implementation(recovered, replay)
    assert recovered == {"response_format": {"type": "json_object"},
                         "chat_template_kwargs": {"enable_thinking": False}}
    assert replay.metadata["mmm_strict_source_data"] is True
    assert replay.metadata["mmm_source_declaration_frame"] == frame


@pytest.mark.parametrize("succeeds", [True, False])
def test_bounded_schema_page_recovers_with_same_schema_and_no_tools(monkeypatch, succeeds):
    adapter = adapter_module.LlamaCppAdapter(
        AdapterConfig(role="coder", adapter="llama_cpp", model_id="test"),
    )
    monkeypatch.setattr(adapter, "_server_url", lambda _request: "http://127.0.0.1:80/v1")
    schema = {"type": "object", "properties": {"mode": {"type": "string", "enum": ["a", "b"]}},
              "required": ["mode"], "additionalProperties": False}
    original = _request(source=False, schema=schema)
    original = GenerationRequest(messages=original.messages, response_format="json",
        response_schema=schema, tools=(),
        metadata={**original.metadata, "mmm_data_page": "generic_choice",
                  "mmm_output_token_ceiling": 128})
    seen = []
    def turn(_adapter, url, request):
        seen.append(request)
        if len(seen) == 1 or not succeeds:
            raise LlamaDegenerateOutputError("LLAMA_DEGENERATE_REPEATED_OUTPUT")
        return GenerationResponse(content='{"mode":"a"}')
    monkeypatch.setattr(adapter_module, "_generate_one_turn", turn)
    if succeeds:
        assert adapter.generate_turn(original).content == '{"mode":"a"}'
    else:
        with pytest.raises(ModelBackendError):
            adapter.generate_turn(original)
    assert len(seen) == 2
    retry = seen[1]
    assert retry.messages == original.messages
    assert retry.response_schema == schema
    assert retry.response_format == "json" and not retry.tools
    assert retry.metadata["mmm_output_token_ceiling"] == 128
    assert retry.metadata["mmm_data_page_repetition_recovery"] is True
    assert "mmm_disable_native_json_schema" not in retry.metadata


def test_bounded_schema_page_sampling_recovery_preserves_response_schema():
    adapter = SimpleNamespace(config=SimpleNamespace(
        role="coder", max_new_tokens=4096, max_context=32768,
        model_id="bartowski/MiMo-V2.6-Distill-Qwen-9B-GGUF",
        extra={"runtime_contract": "mimo"},
    ))
    schema = {"type": "object", "properties": {"mode": {"type": "string", "enum": ["a", "b"]}},
              "required": ["mode"], "additionalProperties": False}
    request = GenerationRequest(messages=({"role": "user", "content": "Choose a mode"},),
        response_format="json", response_schema=schema,
        metadata={"mmm_strict_structured_data": True, "mmm_data_page": "generic_choice"})
    retry = GenerationRequest(messages=request.messages, response_format="json",
        response_schema=schema, metadata={**request.metadata, "mmm_data_page_repetition_recovery": True})
    normal_payload = hardware._server_payload(adapter, request)
    retry_payload = hardware._server_payload(adapter, retry)
    assert retry_payload["response_format"] == normal_payload["response_format"]
    assert retry_payload["temperature"] == 0.25
    assert retry_payload["repeat_penalty"] == 1.12
    assert retry_payload.get("max_tokens") == normal_payload.get("max_tokens")
