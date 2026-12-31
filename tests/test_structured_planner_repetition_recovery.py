"""A typed, side-effect-free planner page owns bounded repetition recovery."""

from contextlib import contextmanager
from dataclasses import replace
import json
from types import SimpleNamespace

import pytest

from minecraft_mod_ai import (
    llama_exact_context,
    llama_server_hardware_policy as hardware,
)
from minecraft_mod_ai.fixed_template_generation import generate_fixed_planner_value
from minecraft_mod_ai.llama_completion_liveness_contract import (
    _RepeatedOutputWatchdog,
)
from minecraft_mod_ai.model_adapters import llama_cpp_adapter as llama
from minecraft_mod_ai.model_adapters.base import GenerationRequest, ModelBackendError
from minecraft_mod_ai.model_registry import ModelRegistry
from minecraft_mod_ai.model_router import ModelRouter
from minecraft_mod_ai.token_budgeted_text import (
    token_budgeted_array,
    token_budgeted_text,
)


MUSE = "Muse-Glimmer-1.5-30B-Nagi-v2"
QWEN = "Qwen4-35B-A3B-KLX-IQ1_S"
SCHEMA = {
    "type": "object",
    "properties": {"items": token_budgeted_array(token_budgeted_text(), min_items=1)},
    "required": ["items"],
    "additionalProperties": False,
}
MESSAGES = (
    {"role": "user", "content": "List the two explicitly required source items."},
)


class Router(ModelRouter):
    def __init__(self, profile):
        self.profile = profile
        self.registry = ModelRegistry()
        self.adapter = llama.LlamaCppAdapter(self.registry.role(profile, "planner"))
        self._agent_require_fresh_evidence = False

    def _generation_adapter(self, role):
        return self.adapter.config, self.adapter

    def _tools_enabled(self, **kwargs):
        return False

    @contextmanager
    def _generation_scope(self, config):
        yield


def _actual_periodic_stream():
    # Same observable 22-character periodic JSON-list failure as the original
    # production journal. The detector, not the test, raises the real error.
    detector = _RepeatedOutputWatchdog()
    prefix = '{"items":['
    for part in (prefix, *(['"one spring_harvest", '] * 220)):
        detector.observe(
            "data: " + json.dumps({"choices": [{"delta": {"content": part}}]})
        )
    raise AssertionError(
        "the native liveness detector failed to stop the periodic output"
    )


def _transport(monkeypatch, router, *, failure_count=1):
    monkeypatch.setattr(router.adapter, "_server_url", lambda _: "http://test/v1")
    monkeypatch.setattr(
        llama_exact_context,
        "live_context_accounting",
        lambda *_: llama_exact_context.LiveContextAccounting(1075, 32768),
    )
    monkeypatch.setattr(
        "minecraft_mod_ai.llama_stream_efficiency_contract._report_server_connection",
        lambda _: None,
    )
    monkeypatch.delenv("MMM_GENERATION_MAX_TOKENS", raising=False)
    requests = []

    def complete(_url, payload):
        requests.append(payload)
        if len(requests) <= failure_count:
            _actual_periodic_stream()
        # A legitimate repeated item is allowed by the same logical contract.
        return {
            "content": '{"items":["same material","same material"]}',
            "reasoning_content": "",
        }

    monkeypatch.setattr(llama, "_completion_message", complete)
    return requests


def test_actual_fixed_planner_path_recovers_periodic_stream_in_same_scope(monkeypatch):
    router = Router(MUSE)
    requests = _transport(monkeypatch, router)
    assert generate_fixed_planner_value(router, MESSAGES, response_schema=SCHEMA) == {
        "items": ["same material", "same material"],
    }
    assert len(requests) == 2
    first, retry = requests
    for k in (
        "messages",
        "response_format",
        "json_schema",
        "max_tokens",
        "reasoning_effort",
    ):
        assert retry[k] == first[k]
    assert first["max_tokens"] == 32768 - 1075
    assert first["temperature"] == 0.0
    assert "dry_multiplier" not in first
    assert retry["temperature"] > 0 and retry["dry_multiplier"] > 0
    assert retry["dry_allowed_length"] >= 6
    assert retry["dry_penalty_last_n"] > 0
    assert retry["dry_sequence_breakers"] == ["\n"]
    assert retry.get("repeat_penalty") == first.get("repeat_penalty")
    assert "tools" not in retry
    assert "chat_template_kwargs" not in retry and retry["reasoning_effort"] == "low"
    # Recovery never leaks into the next page.
    assert generate_fixed_planner_value(router, MESSAGES, response_schema=SCHEMA)[
        "items"
    ]
    assert len(requests) == 3 and requests[2] == first


def test_failed_recovery_stops_after_exactly_one_new_sample(monkeypatch):
    router = Router(MUSE)
    requests = _transport(monkeypatch, router, failure_count=20)
    with pytest.raises(ModelBackendError, match="LLAMA_DEGENERATE_REPEATED_OUTPUT"):
        generate_fixed_planner_value(router, MESSAGES, response_schema=SCHEMA)
    assert len(requests) == 2


@pytest.mark.parametrize("profile", [MUSE, QWEN])
def test_legitimate_repeated_values_need_no_recovery_or_default_penalty(
    monkeypatch, profile
):
    router = Router(profile)
    requests = _transport(monkeypatch, router, failure_count=0)
    assert generate_fixed_planner_value(router, MESSAGES, response_schema=SCHEMA)[
        "items"
    ] == [
        "same material",
        "same material",
    ]
    assert len(requests) == 1 and "dry_multiplier" not in requests[0]


def test_unrelated_schema_free_and_native_tool_requests_do_not_get_dry():
    cfg = ModelRegistry().role(MUSE, "planner")
    adapter = llama.LlamaCppAdapter(cfg)
    base = GenerationRequest(
        messages=MESSAGES,
        response_format="json",
        response_schema=SCHEMA,
        metadata={
            "role": "planner",
            "mmm_output_token_ceiling": 4096,
            "mmm_force_non_thinking": True,
            "mmm_data_page_repetition_recovery": True,
        },
    )
    assert hardware._server_payload(adapter, base)["dry_multiplier"] > 0
    free = replace(base, response_format="text", response_schema=None)
    assert "dry_multiplier" not in hardware._server_payload(adapter, free)
    no_native_schema = replace(
        base, metadata={**base.metadata, "mmm_disable_native_json_schema": True}
    )
    assert "dry_multiplier" not in hardware._server_payload(adapter, no_native_schema)
    source = replace(
        base, metadata={**base.metadata, "mmm_source_implementation": True}
    )
    assert "dry_multiplier" not in hardware._server_payload(adapter, source)
    tool = {
        "type": "function",
        "function": {
            "name": "submit",
            "description": "A real tool",
            "parameters": {"type": "object", "properties": {}},
        },
    }
    native_tool = replace(base, tools=(tool,), tool_choice="auto")
    assert "dry_multiplier" not in hardware._server_payload(adapter, native_tool)


def test_nonperiodic_error_is_not_reclassified_as_repetition(monkeypatch):
    router = Router(MUSE)
    seen = []
    monkeypatch.setattr(router.adapter, "_server_url", lambda _: "http://test/v1")

    def bad_turn(_adapter, _url, request):
        seen.append(request)
        raise ValueError("invalid domain result")

    monkeypatch.setattr(llama, "_generate_one_turn", bad_turn)
    with pytest.raises(ModelBackendError, match="invalid domain result"):
        generate_fixed_planner_value(router, MESSAGES, response_schema=SCHEMA)
    assert len(seen) == 1


def test_other_host_owned_schema_pages_share_recovery_without_a_recipe(monkeypatch):
    cfg = ModelRegistry().role(MUSE, "visual_critic")
    adapter = llama.LlamaCppAdapter(cfg)
    monkeypatch.setattr(adapter, "_server_url", lambda _: "http://test/v1")
    schema = {
        "type": "object",
        "properties": {"verdict": {"enum": ["pass", "fail"]}},
        "required": ["verdict"],
        "additionalProperties": False,
    }
    request = GenerationRequest(
        messages=MESSAGES,
        response_format="json",
        response_schema=schema,
        metadata={
            "role": "visual_critic",
            "mmm_output_token_ceiling": 128,
            "mmm_force_non_thinking": True,
        },
    )
    seen = []

    def turn(_adapter, _url, value):
        from minecraft_mod_ai.model_adapters.base import GenerationResponse

        seen.append(value)
        if len(seen) == 1:
            _actual_periodic_stream()
        return GenerationResponse(content='{"verdict":"pass"}')

    monkeypatch.setattr(llama, "_generate_one_turn", turn)
    assert adapter.generate(request) == '{"verdict":"pass"}'
    assert len(seen) == 2 and seen[1].response_schema == request.response_schema
    assert seen[1].metadata["mmm_data_page_repetition_recovery"] is True


def test_failed_tool_turn_is_not_replayed_as_a_data_page(monkeypatch):
    adapter = Router(MUSE).adapter
    monkeypatch.setattr(adapter, "_server_url", lambda _: "http://test/v1")
    tool = {
        "type": "function",
        "function": {
            "name": "submit",
            "description": "A real tool",
            "parameters": {"type": "object", "properties": {}},
        },
    }
    request = GenerationRequest(
        messages=MESSAGES,
        response_format="json",
        response_schema=SCHEMA,
        tools=(tool,),
        tool_choice="auto",
        metadata={
            "role": "planner",
            "mmm_force_non_thinking": True,
            "mmm_output_token_ceiling": 4096,
        },
    )
    seen = []

    def turn(_adapter, _url, value):
        seen.append(value)
        _actual_periodic_stream()

    monkeypatch.setattr(llama, "_generate_one_turn", turn)
    with pytest.raises(ModelBackendError, match="LLAMA_DEGENERATE_REPEATED_OUTPUT"):
        adapter.generate_turn(request)
    assert len(seen) == 1


def test_successful_transport_recovery_still_rejects_invalid_host_value(monkeypatch):
    from minecraft_mod_ai.structured_output import StructuredOutputValidationError

    router = Router(MUSE)
    seen = []
    monkeypatch.setattr(router.adapter, "_server_url", lambda _: "http://test/v1")

    def turn(_adapter, _url, value):
        from minecraft_mod_ai.model_adapters.base import GenerationResponse

        seen.append(value)
        if len(seen) == 1:
            _actual_periodic_stream()
        return GenerationResponse(content='{"wrong": ["bad"]}')

    monkeypatch.setattr(llama, "_generate_one_turn", turn)
    with pytest.raises(StructuredOutputValidationError):
        generate_fixed_planner_value(router, MESSAGES, response_schema=SCHEMA)
    # One decoder-loop recovery is followed by one distinct logical
    # validation correction; still-invalid host values never pass.
    assert len(seen) == 3
    assert seen[1].metadata["mmm_data_page_repetition_recovery"] is True
    assert not seen[2].metadata.get("mmm_data_page_repetition_recovery")
    assert seen[2].response_schema == seen[0].response_schema
    assert seen[2].metadata["mmm_output_token_ceiling"] == seen[0].metadata["mmm_output_token_ceiling"]


def test_installed_native_hardware_path_keeps_canonical_schema_recovery(monkeypatch):
    # The optional installed hardware streaming shim must not be a second
    # owner of schema decode, liveness, or accepted planner data.
    monkeypatch.setattr(
        llama.LlamaCppAdapter, "generate", llama.LlamaCppAdapter.generate
    )
    autotune = SimpleNamespace(
        _server_binary=lambda: "test",
        _base_args=lambda *_: [],
        _variant_args=lambda *_: [],
        _probe_server=lambda *_a, **_k: None,
        ensure_tuned_server=lambda *_: "http://test/v1",
    )
    hardware.install(autotune)
    monkeypatch.setattr(
        hardware,
        "_strict_server_generate",
        lambda *_: (_ for _ in ()).throw(
            AssertionError("host schema bypassed canonical liveness")
        ),
    )
    router = Router(MUSE)
    requests = _transport(monkeypatch, router)
    assert generate_fixed_planner_value(router, MESSAGES, response_schema=SCHEMA)[
        "items"
    ]
    assert len(requests) == 2


def test_installed_structured_payload_wrapper_does_not_replace_muse_reasoning():
    from minecraft_mod_ai.llama_structured_decode_policy import (
        bind_structured_decode_policy,
    )

    module = SimpleNamespace(_server_payload=hardware._server_payload)
    bind_structured_decode_policy(module)
    router = Router(MUSE)
    request = GenerationRequest(
        messages=MESSAGES,
        response_format="json",
        response_schema=SCHEMA,
        metadata={
            "role": "planner",
            "mmm_output_token_ceiling": 4096,
            "mmm_force_non_thinking": True,
        },
    )
    payload = module._server_payload(router.adapter, request)
    assert payload["reasoning_effort"] == "low"
    assert "chat_template_kwargs" not in payload
