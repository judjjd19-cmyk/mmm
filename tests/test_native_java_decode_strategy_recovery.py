"""Java bodies use JSON transport and host-owned declaration frames."""
from __future__ import annotations

import json
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from minecraft_mod_ai import llama_exact_context, llama_stream_efficiency_contract
from minecraft_mod_ai.host_java_member_escalation import author_scoped_source_body
from minecraft_mod_ai.model_adapters import llama_cpp_adapter
from minecraft_mod_ai.model_adapters.base import AdapterConfig
from test_first_pass_java_data_transport import DataRouter
from minecraft_mod_ai.model_adapters.base import ModelBackendError


@pytest.fixture
def native_transport(monkeypatch):
    adapter = llama_cpp_adapter.LlamaCppAdapter(AdapterConfig(
        role="coder", adapter="llama_cpp", model_id="MiMo", max_new_tokens=8192,
        max_context=32768, extra={"runtime_contract": "mimo", "dynamic_output_budget": True},
    ))
    # With native tuning installed, the managed adapter can use strict SSE
    # instead of the completion helper. Both transports use this exact fixture
    # endpoint, so neither can bootstrap or download a real model.
    endpoint = "http://127.0.0.1:18912/v1"
    monkeypatch.setenv("LLAMA_SERVER_URL", endpoint)
    monkeypatch.delenv("MMM_LLAMA_AUXILIARY_TELEMETRY", raising=False)
    monkeypatch.setattr(adapter, "_server_url", lambda _request: endpoint)
    monkeypatch.setattr(llama_exact_context, "capacity_safe_payload",
                        lambda _url, payload, **_kwargs: dict(payload))

    def connect(*, body=" return; ", failure=None):
        requests = []

        def native_completion(_url, payload):
            requests.append(payload)
            if failure is not None:
                raise failure
            return {"content": json.dumps({"implementation": body})}

        class StreamResponse:
            status_code = 200

            def __init__(self, response):
                self.response = response

            def iter_lines(self):
                yield "data: " + json.dumps({"choices": [{"delta": self.response}]})
                yield "data: [DONE]"

        class Client:
            @contextmanager
            def stream(self, method, url, *, json, timeout):
                assert method == "POST" and url == endpoint + "/chat/completions"
                assert json["stream"] is True
                yield StreamResponse(native_completion(endpoint, json))

        monkeypatch.setattr(llama_stream_efficiency_contract, "_client", lambda _url: Client())
        monkeypatch.setattr(llama_cpp_adapter, "_completion_message", native_completion)
        return DataRouter(adapter), requests

    return connect


def _execute(router, frame=None):
    frame = frame or {"kind": "method", "prefix": "public void foo() {", "suffix": "}"}
    messages = [{"role": "user", "content": json.dumps({
        "response_source_frame": frame,
        "host_signature": frame["prefix"],
        "current_unit_purpose": "Implement this one fixed Java declaration.",
    })}]
    return author_scoped_source_body(
        router, messages, data_name="construction_unit_foo", frame=frame,
        require_effect=False,
    )


def test_java_source_starts_with_closed_member_json_and_no_recovery_cap(native_transport):
    router, requests = native_transport()
    assert _execute(router) == "public void foo() { return; }"
    assert len(requests) == 1
    payload = requests[0]
    assert "grammar" not in payload
    schema = payload["json_schema"]
    assert schema["required"] == ["implementation"]
    assert schema["additionalProperties"] is False
    assert "maxLength" not in schema["properties"]["implementation"]
    assert not payload.get("tools")
    assert payload["chat_template_kwargs"] == {"enable_thinking": False}
    assert "public void foo() {" in str(payload["messages"])


def test_complete_long_declaration_is_not_truncated_by_a_recovery_ceiling(native_transport):
    body = "\n".join(
        f"int local{i} = {i};" for i in range(1500)
    ) + "\n"
    source = "public void foo() {" + body + "}"
    router, requests = native_transport(body=body)
    assert _execute(router) == source
    assert len(requests) == 1
    assert "maxLength" not in requests[0]["json_schema"]["properties"]["implementation"]


def test_source_cannot_bypass_host_owned_declaration_signature(native_transport):
    from minecraft_mod_ai.java_region_parser import JavaRegionParseError

    with pytest.raises(JavaRegionParseError):
        _execute(native_transport(body="public void other() { return; }")[0])


def test_uninitialized_field_remains_a_valid_frame_alternative(native_transport):
    frame = {"kind": "field", "prefix": "private int count = ",
             "suffix": ";", "empty_value": "private int count;"}
    assert _execute(native_transport(body="")[0], frame) == "private int count;"


@pytest.mark.parametrize("extra", [
    " static { System.setProperty(\"escaped\", \"true\"); }",
    " public void other() {}",
    " } class Extra { static {}",
])
def test_raw_declaration_cannot_add_sibling_members_or_initializers(extra, native_transport):
    from minecraft_mod_ai.java_region_parser import JavaRegionParseError

    with pytest.raises(JavaRegionParseError):
        _execute(native_transport(body=" return; }" + extra + " {")[0])


def test_backend_failure_does_not_replay_a_second_generation_strategy(native_transport):
    router, requests = native_transport(failure=ModelBackendError(
        role="coder", model_id="mimo", cause=RuntimeError("connection denied"),
    ))
    with pytest.raises(ModelBackendError):
        _execute(router)
    assert len(requests) == 1


def test_legacy_recovery_metadata_cannot_shrink_dynamic_context(monkeypatch):
    from minecraft_mod_ai import generation_output_budget as budget

    monkeypatch.setattr(budget, "apply_payload_generation_budget",
                        lambda _payload, **_kwargs: {"max_tokens": 30000})
    monkeypatch.setattr(budget, "dynamic_output_budget_enabled", lambda _config: True)
    request = SimpleNamespace(response_format="text", metadata={
        "mmm_output_token_ceiling": 4096, "mmm_native_java_recovery": True,
        "mmm_strict_source_data": True,
    })
    assert budget.apply_request_generation_budget(
        {}, config=SimpleNamespace(), request=request,
    )["max_tokens"] == 30000
