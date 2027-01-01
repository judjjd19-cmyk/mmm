from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from minecraft_mod_ai import llama_completion_liveness_contract as liveness
from minecraft_mod_ai import llama_server_autotune as owner
from minecraft_mod_ai import llama_stream_efficiency_contract as stream_contract
from minecraft_mod_ai import runtime_memory_watchdog as watchdog
from minecraft_mod_ai.runtime_memory_watchdog import managed_completion_lease
from minecraft_mod_ai.llama_stream_efficiency_contract import _StreamingCompletionClient
from minecraft_mod_ai.model_adapters import llama_cpp_adapter as adapter_module
from minecraft_mod_ai.model_adapters.base import AdapterConfig, GenerationRequest, GenerationResponse


OLD = "http://127.0.0.1:8910/v1"
NEW = "http://127.0.0.1:8911/v1"


@pytest.fixture
def trial(monkeypatch):
    old = SimpleNamespace(pid=91, poll=lambda: None)
    new = SimpleNamespace(pid=92, poll=lambda: None)
    monkeypatch.setattr(owner, "_MANAGED_PROCESS", old)
    monkeypatch.setattr(owner, "_MANAGED_URL", OLD)
    monkeypatch.setattr(owner, "_MANAGED_KEY", "old-key")
    monkeypatch.setenv("MMM_COLAB_SETUP_RECEIPT", "fixture")
    states = SimpleNamespace(available=1014, checks=[], sent=[], stopped=[], starts=[])
    request = GenerationRequest(messages=({"role": "user", "content": "one page"},))
    adapter = adapter_module.LlamaCppAdapter(AdapterConfig(
        role="planner", adapter="llama_cpp", model_id="local"
    ))

    def check(stage):
        states.checks.append(stage)
        reserve = 2048 if stage == "llama_server_startup" else 1024
        if states.available < reserve:
            raise watchdog.MemoryHeadroomError(
                "COLAB_RAM_HEADROOM_EXHAUSTED: available_mib=1014; reserve_mib=1024"
            )
        return {"effective_mem_available_bytes": states.available * 1048576}

    def shutdown():
        states.stopped.append(owner._MANAGED_PROCESS)
        states.available = getattr(states, "after_shutdown", 4096)
        monkeypatch.setattr(owner, "_MANAGED_PROCESS", None)
        monkeypatch.setattr(owner, "_MANAGED_URL", None)
        monkeypatch.setattr(owner, "_MANAGED_KEY", None)

    def start(config, received):
        states.starts.append((config, received))
        monkeypatch.setattr(owner, "_MANAGED_PROCESS", new)
        monkeypatch.setattr(owner, "_MANAGED_URL", NEW)
        monkeypatch.setattr(owner, "_MANAGED_KEY", "new-key")
        states.available = getattr(states, "after_restart", 2048)
        return NEW

    def post(url, **kwargs):
        states.sent.append((url, kwargs["json"]))
        return object()

    client = _StreamingCompletionClient(SimpleNamespace(post=post))

    def plain(_adapter, url, received):
        assert received is request
        client.post(url + "/chat/completions", json={"stream": True, "messages": list(received.messages)})
        return GenerationResponse(content="complete")

    monkeypatch.setattr(watchdog, "assert_memory_headroom", check)
    monkeypatch.setattr(watchdog, "_reclaim_local_python_memory", lambda: None)
    monkeypatch.setattr(watchdog.time, "sleep", lambda _: None)
    monkeypatch.setattr(owner, "_shutdown_managed_server", shutdown)
    monkeypatch.setattr(owner, "ensure_tuned_server", start)
    monkeypatch.setattr(adapter_module, "_plain_completion", plain)
    return states, adapter, request, old


def test_memory_admission_relaunches_only_owned_idle_and_resends_unchanged(trial):
    states, adapter, request, old = trial
    assert adapter_module._generate_one_turn(adapter, OLD, request).content == "complete"
    assert states.stopped == [old]
    assert states.starts == [(adapter.config, request)]
    assert states.sent == [(NEW + "/chat/completions", {
        "stream": True, "messages": list(request.messages),
    })]
    assert states.checks == ["llama_completion_preflight"] * 4 + ["llama_server_startup", "llama_completion_preflight"]


def test_memory_admission_does_not_restart_peer_or_external_endpoint(trial):
    states, adapter, request, _ = trial
    with managed_completion_lease(OLD):
        with pytest.raises(watchdog.MemoryHeadroomError):
            adapter_module._generate_one_turn(adapter, OLD, request)
    with pytest.raises(watchdog.MemoryHeadroomError):
        adapter_module._generate_one_turn(adapter, "http://external/v1", request)
    assert states.stopped == states.starts == states.sent == []


def test_memory_admission_sustained_pressure_fails_closed_after_one_restart(trial):
    states, adapter, request, old = trial
    states.after_restart = 1014
    with pytest.raises(watchdog.MemoryHeadroomError):
        adapter_module._generate_one_turn(adapter, OLD, request)
    assert states.stopped == [old]
    assert len(states.starts) == 1
    assert states.sent == []


def test_allocator_failure_is_not_completion_admission(trial, monkeypatch):
    states, adapter, request, _ = trial

    def fail(*args):
        raise MemoryError("allocation failed elsewhere")

    monkeypatch.setattr(adapter_module, "_plain_completion", fail)
    with pytest.raises(MemoryError, match="allocation failed elsewhere"):
        adapter_module._generate_one_turn(adapter, OLD, request)
    assert states.stopped == states.starts == states.sent == []


@pytest.mark.parametrize("progress_wrapped", [False, True])
def test_real_native_stream_context_holds_peer_lease_until_exit(trial, progress_wrapped):
    states, adapter, request, old = trial
    captured = []
    response = SimpleNamespace(status_code=200, peer_active=True)

    def raw_stream(*args, **kwargs):
        captured.append(kwargs["json"])
        return nullcontext(response)

    raw = SimpleNamespace(stream=raw_stream)
    if progress_wrapped:
        raw = liveness._wrap_raw_client(raw, stream_contract)
    client = _StreamingCompletionClient(raw)
    stream = client.stream(method="POST", url=OLD + "/chat/completions",
                           json={"stream": True})
    assert len(captured) == 1 and captured[0]["return_progress"] is True
    assert watchdog._ACTIVE_COMPLETION_LEASES == {}
    with stream as peer:
        assert peer.status_code == 200 and peer.peer_active is True
        with pytest.raises(watchdog.MemoryHeadroomError):
            adapter_module._generate_one_turn(adapter, OLD, request)
        assert states.stopped == []
    assert adapter_module._generate_one_turn(adapter, OLD, request).content == "complete"
    assert states.stopped == [old]


def test_relaunch_failure_keeps_original_admission_diagnosis_and_never_posts(trial, monkeypatch):
    states, adapter, request, old = trial

    def failed_start(*_args):
        raise watchdog.MemoryHeadroomError("startup reserve admission failed")

    monkeypatch.setattr(owner, "ensure_tuned_server", failed_start)
    with pytest.raises(watchdog.MemoryHeadroomError, match="startup reserve") as raised:
        adapter_module._generate_one_turn(adapter, OLD, request)
    assert isinstance(raised.value.__cause__, watchdog.CompletionMemoryAdmissionError)
    assert "available_mib=1014" in str(raised.value.__cause__)
    assert states.stopped == [old]
    assert states.sent == []


def test_midflight_native_unavailability_replays_only_unpublished_owned_turn(trial, monkeypatch):
    from minecraft_mod_ai.llama_sse_protocol import LlamaServerUnavailableError

    states, adapter, request, old = trial
    states.available = 2048
    calls = []
    monkeypatch.setattr(owner, "_server_url_is_ready", lambda *args, **kwargs: False)

    def plain(_adapter, url, received):
        assert received is request
        calls.append((url, received))
        if url == OLD:
            old.poll = lambda: -15
            states.available = 741
            raise LlamaServerUnavailableError(503, {
                "code": 503, "type": "unavailable_error", "message": "server is shutting down",
            })
        return GenerationResponse(content="complete, not partial")

    monkeypatch.setattr(adapter_module, "_plain_completion", plain)
    assert adapter_module._generate_one_turn(adapter, OLD, request).content == "complete, not partial"
    assert calls == [(OLD, request), (NEW, request)]
    assert states.stopped == [old]
    assert states.starts == [(adapter.config, request)]


def test_midflight_unavailability_preserves_peer_and_never_restarts_external(trial, monkeypatch):
    from minecraft_mod_ai.llama_sse_protocol import LlamaServerUnavailableError

    states, adapter, request, _ = trial
    states.available = 2048

    def fail(*_args):
        raise LlamaServerUnavailableError(503, {
            "code": 503, "type": "unavailable_error", "message": "unavailable",
        })

    monkeypatch.setattr(adapter_module, "_plain_completion", fail)
    with managed_completion_lease(OLD):
        with pytest.raises(LlamaServerUnavailableError):
            adapter_module._generate_one_turn(adapter, OLD, request)
    with pytest.raises(LlamaServerUnavailableError):
        adapter_module._generate_one_turn(adapter, "http://external/v1", request)
    assert states.stopped == states.starts == []


def test_native_structured_unavailable_error_remains_typed_at_response_boundary(monkeypatch):
    import httpx
    from minecraft_mod_ai.llama_sse_protocol import LlamaServerUnavailableError

    payload = {"error": {"code": 503, "type": "unavailable_error",
                         "message": "server is shutting down"}}
    monkeypatch.setattr(adapter_module, "_post_completion",
                        lambda *_: httpx.Response(503, json=payload))
    with pytest.raises(LlamaServerUnavailableError) as raised:
        adapter_module._completion_message(OLD, {})
    assert raised.value.error == payload["error"]


def test_archived_http503_payload_is_recovered_before_turn_publication(trial, monkeypatch):
    import httpx

    states, adapter, request, old = trial
    states.available = 2048
    payload = {"messages": list(request.messages), "max_tokens": 32}

    def post(url, sent):
        states.sent.append((url, sent))
        if url == OLD:
            old.poll = lambda: -15
            states.available = 741
            return httpx.Response(503, json={"error": {
                "code": 503, "type": "unavailable_error", "message": "server is shutting down",
            }})
        return httpx.Response(200, json={"choices": [{"message": {"content": "complete"}}]})

    def plain(_adapter, url, received):
        assert received is request
        return adapter_module._plain_generation_response(adapter_module._completion_message(url, payload))

    monkeypatch.setattr(adapter_module, "_post_completion", post)
    monkeypatch.setattr(adapter_module, "_plain_completion", plain)
    assert adapter_module._generate_one_turn(adapter, OLD, request).content == "complete"
    assert states.sent == [(OLD, payload), (NEW, payload)]
    assert states.stopped == [old]


def test_relaunch_is_not_attempted_without_actual_startup_headroom(trial, monkeypatch):
    from minecraft_mod_ai.llama_sse_protocol import LlamaServerUnavailableError
    states, adapter, request, old = trial
    states.available = 2048
    states.after_shutdown = 1200

    def fail(*_args):
        old.poll = lambda: -15
        raise LlamaServerUnavailableError(503, {"code": 503, "type": "unavailable_error"})

    monkeypatch.setattr(adapter_module, "_plain_completion", fail)
    with pytest.raises(watchdog.MemoryHeadroomError) as raised:
        adapter_module._generate_one_turn(adapter, OLD, request)
    assert isinstance(raised.value.__cause__, LlamaServerUnavailableError)
    assert states.stopped == [old]
    assert states.starts == states.sent == []


def test_arbitrary_http503_is_not_native_unavailability(monkeypatch):
    import httpx
    monkeypatch.setattr(adapter_module, "_post_completion",
                        lambda *_: httpx.Response(503, text="external maintenance"))
    with pytest.raises(RuntimeError, match="external maintenance") as raised:
        adapter_module._completion_message(OLD, {})
    from minecraft_mod_ai.llama_sse_protocol import LlamaServerUnavailableError
    assert not isinstance(raised.value, LlamaServerUnavailableError)


def test_partial_native_sse_response_cannot_publish_and_only_owned_turn_is_replayed(trial, monkeypatch):
    states, adapter, request, old = trial
    states.available = 2048
    payload = {"messages": list(request.messages), "max_tokens": 32}

    class Response:
        status_code = 200

        def __init__(self, endpoint):
            self.endpoint = endpoint

        def iter_lines(self):
            if self.endpoint.startswith(OLD):
                yield 'data: {"choices":[{"delta":{"content":"partial"}}]}'
                old.poll = lambda: -15
                states.available = 741
                yield 'data: {"error":{"code":503,"type":"unavailable_error","message":"server is shutting down"}}'
            else:
                yield 'data: {"choices":[{"delta":{"content":"complete"},"finish_reason":"stop"}]}'
                yield 'data: [DONE]'

    def stream(method, endpoint, **kwargs):
        states.sent.append((endpoint, kwargs["json"]))
        return nullcontext(Response(endpoint))

    client = _StreamingCompletionClient(SimpleNamespace(stream=stream))

    def post(url, sent):
        return client.post(url + "/chat/completions", json=sent)

    def plain(_adapter, url, received):
        assert received is request
        return adapter_module._plain_generation_response(adapter_module._completion_message(url, payload))

    monkeypatch.setattr(adapter_module, "_post_completion", post)
    monkeypatch.setattr(adapter_module, "_plain_completion", plain)
    assert adapter_module._generate_one_turn(adapter, OLD, request).content == "complete"
    assert [url for url, _ in states.sent] == [OLD + "/chat/completions", NEW + "/chat/completions"]
    assert states.sent[0][1] == states.sent[1][1]
    assert states.stopped == [old]


def test_second_native_unavailability_does_not_recurse(trial, monkeypatch):
    from minecraft_mod_ai.llama_sse_protocol import LlamaServerUnavailableError

    states, adapter, request, old = trial
    states.available = 2048
    calls = []

    def plain(_adapter, url, received):
        calls.append((url, received))
        if url == OLD:
            old.poll = lambda: -15
        raise LlamaServerUnavailableError(503, {"code": 503, "type": "unavailable_error"})

    monkeypatch.setattr(adapter_module, "_plain_completion", plain)
    with pytest.raises(LlamaServerUnavailableError):
        adapter_module._generate_one_turn(adapter, OLD, request)
    assert calls == [(OLD, request), (NEW, request)]
    assert states.stopped == [old]
    assert len(states.starts) == 1
