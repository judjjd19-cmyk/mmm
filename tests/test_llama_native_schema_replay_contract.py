"""Regression for a bounded state operand after llama.cpp PEG rejection."""

from __future__ import annotations

import json

import pytest

from minecraft_mod_ai.llama_sse_protocol import LlamaNativeResponseFormatError
from minecraft_mod_ai.model_adapters import llama_cpp_adapter as llama
from minecraft_mod_ai.model_adapters.base import (
    AdapterConfig,
    GenerationRequest,
    GenerationResponse,
)
from minecraft_mod_ai.structured_output import (
    StructuredOutputValidationError,
    validate_structured_output,
)


_VALUE_SCHEMA = {
    "type": "object",
    "properties": {
        "value": {
            "type": "string",
            "maxLength": 24,
            "pattern": r"^[^{}\[\]]{0,24}$",
        },
    },
    "required": ["value"],
    "additionalProperties": False,
}


def _request():
    return GenerationRequest(
        messages=(
            {"role": "system", "content": "Choose one state comparison operand."},
            {"role": "user", "content": "Choose only the string value."},
        ),
        response_format="json",
        response_schema=_VALUE_SCHEMA,
    )


def test_native_replay_exposes_the_complete_unchanged_contract():
    request = _request()
    replay = llama._native_format_replay_request(request)

    assert replay.metadata["mmm_disable_native_json_schema"] is True
    assert replay.metadata["mmm_native_format_replay"] is True
    assert replay.response_schema == _VALUE_SCHEMA
    assert request.messages == replay.messages[:-1]
    assert len(request.messages) == 2
    hint = replay.messages[-1]["content"]
    assert json.dumps(_VALUE_SCHEMA, ensure_ascii=False, separators=(",", ":")) in hint
    assert "required" in hint
    assert "value" in hint


def test_peg_500_recovery_does_not_lose_required_value(monkeypatch):
    adapter = llama.LlamaCppAdapter(
        AdapterConfig(role="planner", adapter="llama_cpp", model_id="local")
    )
    monkeypatch.setattr(adapter, "_server_url", lambda _request: "http://fake")
    calls = []

    def fake_turn(_adapter, _url, request):
        calls.append(request)
        if len(calls) == 1:
            raise LlamaNativeResponseFormatError(
                500,
                "The model produced output that does not match the expected peg-native format",
            )
        assert request.metadata["mmm_disable_native_json_schema"]
        # In the logged replay the small model produced an invalid guard wrapper.
        assert '"required":["value"]' in request.messages[-1]["content"]
        return GenerationResponse(content='{"value":"ship_section"}')

    monkeypatch.setattr(llama, "_generate_one_turn", fake_turn)
    reply = adapter.generate_turn(_request())
    assert json.loads(validate_structured_output(
        reply.content,
        response_format="json",
        response_schema=_VALUE_SCHEMA,
    )) == {"value": "ship_section"}
    assert len(calls) == 2


def test_recovery_does_not_weaken_host_validation():
    with pytest.raises(StructuredOutputValidationError):
        validate_structured_output(
            '{"guard":"ship_section"}',
            response_format="json",
            response_schema=_VALUE_SCHEMA,
        )


def test_text_replay_does_not_inject_schema():
    request = GenerationRequest(messages=({"role": "user", "content": "Hello"},))
    replay = llama._native_format_replay_request(request)
    assert replay.messages == request.messages
    assert "mmm_disable_native_json_schema" not in replay.metadata
