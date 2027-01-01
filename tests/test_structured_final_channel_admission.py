"""A transport stop is not a final structured-data candidate."""
from __future__ import annotations

import json
from contextlib import nullcontext

import pytest

from minecraft_mod_ai import llama_exact_context
from minecraft_mod_ai.model_adapters import llama_cpp_adapter as llama
from minecraft_mod_ai.model_adapters.base import GenerationRequest, ModelBackendError
from minecraft_mod_ai.model_router import ModelRouter
from minecraft_mod_ai.model_registry import ModelRegistry


SCHEMA = {
    "type": "object",
    "properties": {"value": {"type": "string", "maxLength": 64}},
    "required": ["value"],
    "additionalProperties": False,
}
MESSAGES = ({"role": "user", "content": "Resolve the current data page."},)


def setup_router(monkeypatch, messages):
    # This fixture asserts Qwen4-specific reasoning disable/replay semantics.
    # t4_local now selects Muse, which does not support non-thinking mode.
    qwen_profile = "Qwen4-35B-A3B-KLX-IQ1_S"
    router = ModelRouter(profile=qwen_profile)
    config = ModelRegistry().role(qwen_profile, "planner")
    adapter = llama.LlamaCppAdapter(config)
    monkeypatch.setattr(router, "_generation_adapter", lambda _: (config, adapter))
    monkeypatch.setattr(router, "_generation_scope", lambda _: nullcontext())
    monkeypatch.setattr(adapter, "_server_url", lambda _: "http://127.0.0.1:8910/v1")
    monkeypatch.setattr("minecraft_mod_ai.llama_stream_efficiency_contract._report_server_connection",
                        lambda _: None)
    monkeypatch.setattr(
        llama_exact_context, "live_context_accounting",
        lambda *_: llama_exact_context.LiveContextAccounting(2048, 32768),
    )
    payloads = []

    def complete(_url, payload):
        payloads.append(payload)
        return messages.pop(0)

    monkeypatch.setattr(llama, "_completion_message", complete)
    return router, adapter, payloads


@pytest.mark.parametrize("first", [
    {"reasoning_content": '{"value":"draft, not committed"}'},
    {"content": "", "reasoning_content": '{"value":"draft, not committed"}'},
    {"content": " \t\n", "reasoning_content": "Need more information."},
    {"content": None},
    {"content": ""},
])
def test_only_the_missing_final_page_retries_with_same_native_schema(monkeypatch, first):
    router, _, payloads = setup_router(monkeypatch, [
        first, {"content": '{"value":"final accepted"}'},
    ])
    result = router.generate_structured_data("planner", MESSAGES,
                                             data_name="test_page", parameters=SCHEMA)
    assert result == {"value": "final accepted"}
    assert len(payloads) == 2
    a, b = payloads
    assert a["messages"] == b["messages"]
    assert a["json_schema"] == b["json_schema"]
    assert a["response_format"] == b["response_format"] == {"type": "json_object"}
    assert not a.get("tools") and not b.get("tools")
    assert a["chat_template_kwargs"]["reasoning_effort"] == "low"
    assert a["reasoning_budget_tokens"] == 512
    assert b["chat_template_kwargs"] == {
        "reasoning_effort": "off", "enable_thinking": False, "preserve_thinking": False,
    }
    assert "reasoning_budget_tokens" not in b
    assert b["max_tokens"] == a["max_tokens"] - 513


def test_second_missing_final_is_a_typed_failure_not_a_published_draft(monkeypatch):
    router, _, payloads = setup_router(monkeypatch, [
        {"reasoning_content": '{"value":"not final"}'},
        {"reasoning_content": '{"value":"still not final"}'},
    ])
    with pytest.raises(ModelBackendError, match="STRUCTURED_FINAL_CONTENT_MISSING") as error:
        router.generate_structured_data("planner", MESSAGES,
                                         data_name="test_page", parameters=SCHEMA)
    assert isinstance(error.value.__cause__, llama.MissingStructuredFinalError)
    assert "still not final" not in str(error.value)
    assert len(payloads) == 2


@pytest.fixture(params=[False, True], ids=["transport", "installed-validation"])
def production_validation_wrapper(monkeypatch, request):
    """Exercise both paths, without leaking the production wrapper into other tests."""
    if request.param:
        from minecraft_mod_ai.llama_structured_decode_policy import _bind_structured_generation_retry

        monkeypatch.setattr(llama.LlamaCppAdapter, "generate", llama.LlamaCppAdapter.generate)
        _bind_structured_generation_retry(llama)


def test_a_nonempty_invalid_final_is_not_promoted_and_gets_one_host_correction(
    monkeypatch, production_validation_wrapper,
):
    router, _, payloads = setup_router(monkeypatch, [
        {"content": "{broken", "reasoning_content": '{"value":"not final"}'},
        {"content": "{still broken", "reasoning_content": '{"value":"still not final"}'},
    ])
    with pytest.raises(json.JSONDecodeError) as error:
        router.generate_structured_data("planner", MESSAGES,
                                         data_name="test_page", parameters=SCHEMA)
    assert error.value.repair_attempts == 1
    assert len(payloads) == 2
    assert payloads[0]["response_format"] == payloads[1]["response_format"]


def test_malformed_final_can_be_reauthored_but_reasoning_is_never_promoted(
    monkeypatch, production_validation_wrapper,
):
    router, _, payloads = setup_router(monkeypatch, [
        {"content": "{broken", "reasoning_content": '{"value":"not final"}'},
        {"content": '{"value":"corrected"}', "reasoning_content": '{"value":"draft"}'},
    ])
    assert router.generate_structured_data("planner", MESSAGES,
                                           data_name="test_page", parameters=SCHEMA) == {"value":"corrected"}
    assert len(payloads) == 2
    assert payloads[0]["response_format"] == payloads[1]["response_format"]


def test_valid_final_remains_single_call_even_with_reasoning(monkeypatch):
    router, _, payloads = setup_router(monkeypatch, [
        {"content": '{"value":"actual"}', "reasoning_content": '{"value":"draft"}'},
    ])
    assert router.generate_structured_data("planner", MESSAGES,
                                            data_name="test_page", parameters=SCHEMA) == {"value": "actual"}
    assert len(payloads) == 1


def test_freeform_and_native_tool_channels_are_not_reclassified():
    message = {"reasoning_content": "A separate reasoning channel"}
    llama._require_structured_final(GenerationRequest(response_format="text"), message)
    llama._require_structured_final(
        GenerationRequest(response_format="json", tools=({"type": "function"},)), message,
    )


def test_fixed_template_json_path_uses_same_recovery(monkeypatch):
    _, adapter, payloads = setup_router(monkeypatch, [
        {"reasoning_content": '{"value":"draft"}'},
        {"content": '{"value":"final"}'},
    ])
    request = GenerationRequest(messages=MESSAGES, response_format="json",
                                response_schema=SCHEMA, metadata={"mmm_force_non_thinking": True})
    assert adapter.generate(request) == '{"value":"final"}'
    assert len(payloads) == 2
    assert payloads[0]["json_schema"] == payloads[1]["json_schema"]

def test_untyped_transport_json_error_is_not_semantic_repair():
    from minecraft_mod_ai.fixed_template_generation import recover_host_schema_value

    calls = []
    original = json.JSONDecodeError("transport envelope", "{broken", 0)
    def generate(messages):
        calls.append(messages)
        raise original

    with pytest.raises(json.JSONDecodeError) as error:
        recover_host_schema_value(generate, json.loads, MESSAGES, SCHEMA)
    assert error.value is original and not hasattr(error.value, "repair_attempts")
    assert len(calls) == 1
