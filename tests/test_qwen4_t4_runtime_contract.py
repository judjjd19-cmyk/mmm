from __future__ import annotations

import os
import sys
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace

import pytest

from minecraft_mod_ai import (
    llama_exact_context,
    llama_multimodal_contract,
    llama_server_autotune as autotune,
    llama_server_hardware_policy as hardware,
    llama_vram_parallel_policy as vram_policy,
    runtime_memory_watchdog,
)
from minecraft_mod_ai.construction_author import ask
from minecraft_mod_ai.model_adapters import llama_cpp_adapter
from minecraft_mod_ai.model_adapters.base import GenerationRequest, GenerationResponse
from minecraft_mod_ai.model_adapters.llama_cpp_adapter import _native_tool_generation_response
from minecraft_mod_ai.model_registry import ModelRegistry
from minecraft_mod_ai.model_router import ModelRouter
from minecraft_mod_ai.reviewed_tool_loop import generate_with_reviewed_tools


def _request() -> GenerationRequest:
    return GenerationRequest(messages=({"role": "user", "content": "Look up the atlas."},))


@pytest.mark.parametrize("ram_gib", [42, 1])
def test_qwen4_managed_start_and_vision_keep_the_fixed_t4_profile(
    monkeypatch, tmp_path, ram_gib,
) -> None:
    config = ModelRegistry().role("Qwen4-35B-A3B-KLX-IQ1_S", "coder")
    model = tmp_path / config.extra["gguf_filename"]
    projector = tmp_path / config.extra["mmproj_filename"]
    image = tmp_path / "atlas.png"
    image.write_bytes(b"image payload")

    launches = []
    stops = []
    downloads = []

    def download(**kwargs):
        downloads.append(kwargs)
        return str(projector if kwargs["filename"].startswith("mmproj-") else model)

    def popen(args, **kwargs):
        launches.append(args)
        return SimpleNamespace(pid=len(launches), poll=lambda: None)

    monkeypatch.setitem(sys.modules, "huggingface_hub", SimpleNamespace(hf_hub_download=download))
    llama_multimodal_contract._download_projector.cache_clear()
    monkeypatch.delenv("LLAMA_SERVER_URL", raising=False)
    monkeypatch.setenv("MMM_LLAMA_AUTOTUNE_SEARCH", "fast")
    monkeypatch.setenv("MMM_LLAMA_PARALLEL", "8")
    monkeypatch.setenv("MMM_LLAMA_PARALLEL_ORIGIN", "operator")
    monkeypatch.setenv("MMM_LLAMA_KV_BYTES_PER_TOKEN", "163840")
    monkeypatch.setenv("MMM_LLAMA_SERVER_CTX", "262144")
    monkeypatch.setenv("MMM_LLAMA_UBATCH", "2048")
    monkeypatch.setenv("MMM_KV_CACHE_QUANT", "f16")
    monkeypatch.setenv("MMM_LLAMA_SERVER_AUTOTUNE_INLINE", "1")
    monkeypatch.setattr(autotune, "_MANAGED_PROCESS", None)
    monkeypatch.setattr(autotune, "_MANAGED_URL", None)
    monkeypatch.setattr(autotune, "_MANAGED_KEY", None)
    monkeypatch.setattr(autotune, "_ATTEMPTED_KEYS", set())
    monkeypatch.setattr(autotune, "_server_binary", lambda: "llama-server")
    monkeypatch.setattr(autotune, "_server_version", lambda _: "version: 1.1.1 (build 1, commit 1579b0254)")
    monkeypatch.setattr(autotune, "_fingerprint", lambda *args: "qwen4-memory-profile")
    monkeypatch.setattr(autotune, "_wait_ready", lambda proc, _: f"http://127.0.0.1:{proc.pid}/v1")
    monkeypatch.setattr(autotune, "_stop_server", lambda proc: stops.append(proc.pid))
    monkeypatch.setattr(autotune, "_benchmark", lambda *args: pytest.fail("unexpected autotune"))
    from minecraft_mod_ai import llama_server_runtime_tuning as tuning

    # Keep the OS resource probe independent from the fake server process.
    monkeypatch.setattr(autotune, "ensure_tuned_server", autotune.ensure_tuned_server)
    vram_policy._install_fast_start_profile(tuning, autotune)
    gib = 1024**3
    monkeypatch.setattr(tuning, "_runtime_resources", lambda: tuning.RuntimeResources(
        gpu_free_bytes=14 * gib, gpu_total_bytes=15 * gib,
        ram_available_bytes=ram_gib * gib, cpu_count=2,
    ))
    # Both launch owners use Popen; other subprocess callers stay real.
    for owner in (autotune, tuning):
        monkeypatch.setattr(owner, "subprocess", SimpleNamespace(
            **{**vars(owner.subprocess), "Popen": popen},
        ))
    monkeypatch.setattr(runtime_memory_watchdog, "start_managed_process_watchdog", lambda _: None)
    monkeypatch.setattr(runtime_memory_watchdog, "stop_managed_process_watchdog", lambda: None)

    request = _request()
    if ram_gib == 1:
        with pytest.raises(tuning.RecoverableResourceLaunchError, match="slots=1 "):
            autotune.ensure_tuned_server(config, request)
        assert launches == []
        assert os.environ["MMM_LLAMA_PARALLEL"] == "8"
        return

    assert autotune.ensure_tuned_server(config, request).endswith(":1/v1")
    assert "--mmproj" not in launches[0]
    assert "--chat-template-file" not in launches[0]
    for flag, value in {
        "--ctx-size": "32768",
        "--parallel": "1",
        "--flash-attn": "on",
        "--batch-size": "512",
        "--ubatch-size": "256",
        "--cache-type-k": "q8_0",
        "--cache-type-v": "q8_0",
        "--cache-ram": "256",
        "--load-mode": "mmap",
        "--lazy-mode": "on",
        "--fit": "on",
        "--fit-target": "1024",
        "--gpu-layers": "auto",
        "--spec-type": "none",
    }.items():
        assert launches[0][launches[0].index(flag) + 1] == value

    vision = replace(request, media_paths=(image,))
    assert autotune.ensure_tuned_server(config, vision).endswith(":2/v1")
    assert autotune.ensure_tuned_server(config, request).endswith(":2/v1")
    assert len(launches) == 2
    assert os.environ["MMM_LLAMA_PARALLEL"] == "8"
    assert stops == [1]
    assert "--no-mmproj-offload" in launches[1]
    assert launches[1][launches[1].index("--mmproj") + 1] == str(projector)
    assert all(str(model) in command for command in launches)
    filenames = [item["filename"] for item in downloads]
    assert filenames[0] == model.name
    assert set(filenames) == {model.name, projector.name}
    assert filenames.count(projector.name) == 1
    assert {item["repo_id"] for item in downloads} == {"KarLexAI/Qwen4-35B-A3B-GGUF"}
    assert {item["revision"] for item in downloads} == {"ecda9cdba21b4b57f614cef1b9ae798750be6344"}

    parts = hardware._server_payload(SimpleNamespace(config=config), vision)["messages"][0]["content"]
    assert parts[0]["image_url"]["url"].startswith("data:image/png;base64,")
    assert parts[1]["text"] == request.messages[0]["content"]
    llama_multimodal_contract._download_projector.cache_clear()


def test_qwen4_rejects_the_previous_colab_binary(monkeypatch) -> None:
    config = ModelRegistry().role("Qwen4-35B-A3B-KLX-IQ1_S", "planner")
    monkeypatch.setattr(autotune, "_server_version", lambda _: "version: 0.6.0 (build 1, commit d812350)")
    with pytest.raises(RuntimeError, match="Qwen4 requires .*1579b02"):
        autotune._base_args("llama-server", "model.gguf", config, 8910)


@pytest.mark.parametrize("effort", ["off", "low", "high", "xhigh"])
def test_qwen4_uses_native_reasoning_levels(effort) -> None:
    config = ModelRegistry().role("Qwen4-35B-A3B-KLX-IQ1_S", "planner")
    adapter = SimpleNamespace(config=replace(
        config, extra={**config.extra, "thinking_reasoning_effort": effort},
    ))
    kwargs = hardware._server_payload(adapter, _request())["chat_template_kwargs"]
    assert kwargs == {
        "reasoning_effort": effort,
        "enable_thinking": effort != "off",
        "preserve_thinking": effort != "off",
    }


def test_qwen4_bounded_data_keeps_the_projected_schema_with_low_reasoning() -> None:
    config = ModelRegistry().role("Qwen4-35B-A3B-KLX-IQ1_S", "coder")
    schema = {
        "type": "object",
        "properties": {"slots": {"type": "integer", "minimum": 1}},
        "required": ["slots"],
        "additionalProperties": False,
    }
    request = replace(_request(), response_format="json", response_schema=schema)
    payload = hardware._server_payload(SimpleNamespace(config=config), request)
    wire_schema = payload["json_schema"]
    assert wire_schema["required"] == ["slots"]
    assert wire_schema["additionalProperties"] is False
    assert wire_schema["properties"]["slots"]["type"] == "string"
    assert wire_schema["properties"]["slots"]["pattern"]
    assert request.response_schema["properties"]["slots"] == {"type": "integer", "minimum": 1}
    assert payload["chat_template_kwargs"] == {
        "reasoning_effort": "low", "enable_thinking": True, "preserve_thinking": True,
    }
    assert payload["reasoning_budget_tokens"] == 512
    assert payload["reasoning_format"] == "deepseek"
    assert "reasoning_effort" not in payload


def test_qwen4_host_rejection_raises_effort_and_protects_the_json_answer(monkeypatch) -> None:
    router = ModelRouter(profile="Qwen4-35B-A3B-KLX-IQ1_S")
    config = router.registry.role("Qwen4-35B-A3B-KLX-IQ1_S", "coder")
    adapter = llama_cpp_adapter.LlamaCppAdapter(config)
    monkeypatch.setattr(router, "_generation_adapter", lambda _: (config, adapter))
    monkeypatch.setattr(adapter, "_server_url", lambda _: "http://127.0.0.1:8910/v1")
    monkeypatch.setattr("minecraft_mod_ai.llama_stream_efficiency_contract._report_server_connection", lambda _: None)
    room = 12000
    monkeypatch.setattr(
        llama_exact_context, "live_context_accounting",
        lambda *_: llama_exact_context.LiveContextAccounting(32768 - room, 32768),
    )
    payloads = []

    def complete(server_url, payload):
        payloads.append(payload)
        return {"content": '{"value":"validated"}', "reasoning_content": "Review the field contract."}

    monkeypatch.setattr(llama_cpp_adapter, "_completion_message", complete)
    schema = {
        "type": "object",
        "properties": {"value": {"type": "string", "maxLength": 240}},
        "required": ["value"],
        "additionalProperties": False,
    }
    context = {"construction_state": {"phase": "operation_graph"}, "description": "Repair the entry"}

    assert ask(router, "bounded_value", context, schema, "Read the current value") == {"value": "validated"}
    ordinary = payloads[-1]
    assert ordinary["chat_template_kwargs"]["reasoning_effort"] == "low"
    assert ordinary["reasoning_budget_tokens"] == 512
    answer_ceiling = ordinary["max_tokens"] - ordinary["reasoning_budget_tokens"] - 1

    rejected = {**context, "operation_observation": {
        "status": "rejected", "node_id": "value", "diagnostic": "CONSTRUCTION_INVALID_VALUE",
    }}
    assert ask(router, "bounded_value", rejected, schema, "Read the current value") == {"value": "validated"}
    repair = payloads[-1]
    assert repair["chat_template_kwargs"]["reasoning_effort"] == "xhigh"
    assert repair["reasoning_budget_tokens"] == 4096
    assert repair["max_tokens"] - repair["reasoning_budget_tokens"] - 1 == answer_ceiling
    assert repair["json_schema"] == ordinary["json_schema"]

    room = answer_ceiling + 24
    ask(router, "bounded_value", rejected, schema, "Read the current value")
    assert payloads[-1]["max_tokens"] == room
    assert payloads[-1]["reasoning_budget_tokens"] == 23
    assert payloads[-1]["chat_template_kwargs"]["reasoning_effort"] == "xhigh"


def test_qwen4_required_tool_repair_and_transport_replay_use_distinct_efforts() -> None:
    config = ModelRegistry().role("Qwen4-35B-A3B-KLX-IQ1_S", "coder")
    adapter = SimpleNamespace(config=config)
    tool = {"type": "function", "function": {
        "name": "read_slot",
        "parameters": {"type": "object", "properties": {"key": {"type": "string"}}},
    }}
    request = replace(_request(), tools=(tool,), tool_choice="required")
    ordinary = hardware._server_payload(adapter, request)
    assert ordinary["chat_template_kwargs"]["reasoning_effort"] == "off"
    assert ordinary["temperature"] == 0
    assert "reasoning_budget_tokens" not in ordinary

    metadata = {"mmm_repair_reasoning": True}
    repair = hardware._server_payload(adapter, replace(request, metadata=metadata))
    assert repair["chat_template_kwargs"]["reasoning_effort"] == "xhigh"
    assert repair["reasoning_budget_tokens"] == 4096
    assert repair["tool_choice"] == ordinary["tool_choice"] == "required"
    assert repair["tools"] == ordinary["tools"]
    assert repair["temperature"] == 1.0 and repair["top_p"] == 0.95

    replay = hardware._server_payload(
        adapter, replace(request, metadata={**metadata, "mmm_force_non_thinking": True})
    )
    assert replay["chat_template_kwargs"]["reasoning_effort"] == "off"
    assert "reasoning_budget_tokens" not in replay


def test_qwen4_raw_source_grammar_keeps_its_exact_output_frame() -> None:
    config = ModelRegistry().role("Qwen4-35B-A3B-KLX-IQ1_S", "coder")
    request = replace(_request(), response_format="json", metadata={
        "mmm_source_implementation": True,
        "mmm_source_declaration_frame": {"kind": "field"},
        "mmm_repair_reasoning": True,
    })
    payload = hardware._server_payload(SimpleNamespace(config=config), request)
    assert payload["grammar"].startswith("root ::=")
    assert payload["chat_template_kwargs"]["reasoning_effort"] == "off"
    assert "reasoning_budget_tokens" not in payload


def test_qwen4_native_tool_result_keeps_call_id_and_reasoning() -> None:
    config = ModelRegistry().role("Qwen4-35B-A3B-KLX-IQ1_S", "researcher")
    tool = {"type": "function", "function": {
        "name": "archive_lookup",
        "parameters": {"type": "object", "properties": {"shelf": {"type": "integer"}}, "required": ["shelf"]},
    }}
    request = replace(_request(), tools=(tool,), tool_choice="auto")
    assistant = {
        "role": "assistant",
        "content": None,
        "reasoning_content": "Check the catalog.",
        "tool_calls": [{"id": "catalog-42", "type": "function", "function": {
            "name": "archive_lookup", "arguments": '{"shelf":42}',
        }}],
    }
    adapter = SimpleNamespace(config=config)

    def generate_turn(turn_request):
        payload = hardware._server_payload(adapter, turn_request)
        assert payload["chat_template_kwargs"] == {
            "reasoning_effort": "high", "enable_thinking": True, "preserve_thinking": True,
        }
        assert payload["reasoning_budget_tokens"] == 2048
        if len(turn_request.messages) == 1:
            return _native_tool_generation_response(assistant, turn_request, runtime_contract="qwen")
        assert payload["messages"][-2] == assistant
        result = payload["messages"][-1]
        assert result["role"] == "tool"
        assert result["tool_call_id"] == "catalog-42"
        assert "Northern Atlas" in result["content"]
        return GenerationResponse(content="Northern Atlas")

    adapter.generate_turn = generate_turn
    runtime = SimpleNamespace(call=lambda stage, name, args: "Northern Atlas")
    result = generate_with_reviewed_tools(
        SimpleNamespace(_generation_scope=lambda _: nullcontext()),
        config=config, adapter=adapter, request=request, runtime=runtime,
        stage="research", role="researcher",
    )
    assert result == "Northern Atlas"


def test_qwen4_reviewed_tool_rejection_escalates_only_until_the_next_result() -> None:
    config = ModelRegistry().role("Qwen4-35B-A3B-KLX-IQ1_S", "researcher")
    tool = {"type": "function", "function": {
        "name": "archive_lookup",
        "parameters": {
            "type": "object",
            "properties": {"shelf": {"type": "integer", "minimum": 1}},
            "required": ["shelf"],
        },
    }}
    request = replace(_request(), tools=(tool,), tool_choice="auto")
    adapter = SimpleNamespace(config=config)
    efforts = []
    calls = []

    def generate_turn(turn_request):
        payload = hardware._server_payload(adapter, turn_request)
        efforts.append(payload["chat_template_kwargs"]["reasoning_effort"])
        if len(efforts) == 3:
            return GenerationResponse(content="Northern Atlas")
        if len(efforts) == 2:
            assert payload["messages"][-1]["role"] == "tool"
            assert "TOOL_SCHEMA_INVALID" in payload["messages"][-1]["content"]
        shelf = -1 if len(efforts) == 1 else 42
        return _native_tool_generation_response({
            "tool_calls": [{"type": "function", "id": f"call-{len(efforts)}", "function": {
                "name": "archive_lookup", "arguments": {"shelf": shelf},
            }}],
        }, turn_request, runtime_contract="qwen")

    def execute(stage, name, args):
        calls.append((name, dict(args)))
        return "Northern Atlas"

    adapter.generate_turn = generate_turn
    result = generate_with_reviewed_tools(
        SimpleNamespace(_generation_scope=lambda _: nullcontext()),
        config=config, adapter=adapter, request=request,
        runtime=SimpleNamespace(call=execute), stage="research", role="researcher",
    )
    assert efforts == ["high", "xhigh", "high"]
    assert calls == [("archive_lookup", {"shelf": 42})]
    assert result == "Northern Atlas"
