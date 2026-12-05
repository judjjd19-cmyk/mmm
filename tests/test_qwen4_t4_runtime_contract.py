from __future__ import annotations

import sys
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace

import pytest

from minecraft_mod_ai import (
    llama_multimodal_contract,
    llama_server_autotune as autotune,
    llama_server_hardware_policy as hardware,
    runtime_memory_watchdog,
)
from minecraft_mod_ai.model_adapters.base import GenerationRequest, GenerationResponse
from minecraft_mod_ai.model_adapters.llama_cpp_adapter import _native_tool_generation_response
from minecraft_mod_ai.model_registry import ModelRegistry
from minecraft_mod_ai.reviewed_tool_loop import generate_with_reviewed_tools


def _request() -> GenerationRequest:
    return GenerationRequest(messages=({"role": "user", "content": "Look up the atlas."},))


def test_qwen4_managed_start_and_vision_keep_the_fixed_t4_profile(monkeypatch, tmp_path) -> None:
    config = ModelRegistry().role("t4_local", "coder")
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
    monkeypatch.setenv("MMM_LLAMA_PARALLEL", "8")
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
    monkeypatch.setattr(autotune.subprocess, "Popen", popen)
    monkeypatch.setattr(runtime_memory_watchdog, "start_managed_process_watchdog", lambda _: None)
    monkeypatch.setattr(runtime_memory_watchdog, "stop_managed_process_watchdog", lambda: None)

    request = _request()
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
    assert stops == [1]
    assert "--no-mmproj-offload" in launches[1]
    assert launches[1][launches[1].index("--mmproj") + 1] == str(projector)
    assert [item["filename"] for item in downloads] == [model.name, projector.name, model.name]
    assert {item["repo_id"] for item in downloads} == {"KarLexAI/Qwen4-35B-A3B-GGUF"}
    assert {item["revision"] for item in downloads} == {"d92d79d5bcbe5028d3f296d3abb23cb4aaa572dd"}

    parts = hardware._server_payload(SimpleNamespace(config=config), vision)["messages"][0]["content"]
    assert parts[0]["image_url"]["url"].startswith("data:image/png;base64,")
    assert parts[1]["text"] == request.messages[0]["content"]
    llama_multimodal_contract._download_projector.cache_clear()


def test_qwen4_rejects_the_previous_colab_binary(monkeypatch) -> None:
    config = ModelRegistry().role("t4_local", "planner")
    monkeypatch.setattr(autotune, "_server_version", lambda _: "version: 0.6.0 (build 1, commit d812350)")
    with pytest.raises(RuntimeError, match="Qwen4 requires .*1579b02"):
        autotune._base_args("llama-server", "model.gguf", config, 8910)


@pytest.mark.parametrize("effort", ["off", "low", "high", "xhigh"])
def test_qwen4_uses_native_reasoning_levels(effort) -> None:
    config = ModelRegistry().role("t4_local", "planner")
    adapter = SimpleNamespace(config=replace(
        config, extra={**config.extra, "thinking_reasoning_effort": effort},
    ))
    kwargs = hardware._server_payload(adapter, _request())["chat_template_kwargs"]
    assert kwargs == {
        "reasoning_effort": effort,
        "enable_thinking": effort != "off",
        "preserve_thinking": effort != "off",
    }


def test_qwen4_structured_decode_uses_schema_and_disables_thinking() -> None:
    config = ModelRegistry().role("t4_local", "coder")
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
    assert payload["chat_template_kwargs"] == {"enable_thinking": False, "preserve_thinking": False}
    assert "reasoning_effort" not in payload


def test_qwen4_native_tool_result_keeps_call_id_and_reasoning() -> None:
    config = ModelRegistry().role("t4_local", "researcher")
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
            "enable_thinking": False, "preserve_thinking": True,
        }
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
