"""Regression for cefced5: import pages were sent as unconstrained native tools."""
import json
from contextlib import contextmanager
import pytest

from minecraft_mod_ai.first_pass_java_source import _one_structured_action
from minecraft_mod_ai.model_router import ModelRouter
from minecraft_mod_ai.model_adapters.base import AdapterConfig
from minecraft_mod_ai.model_adapters.llama_cpp_adapter import LlamaCppAdapter
from minecraft_mod_ai import llama_exact_context, llama_structured_decode_policy
from minecraft_mod_ai.model_adapters import llama_cpp_adapter

IMPORT_PAGE = {
    'type': 'object', 'properties': {'value': {'type': 'string', 'maxLength': 240}},
    'required': ['value'], 'additionalProperties': False,
}

class DataRouter(ModelRouter):
    def __init__(self, adapter): self.adapter = adapter
    def _generation_adapter(self, role): return self.adapter.config, self.adapter
    @contextmanager
    def _generation_scope(self, config): yield


def test_first_pass_import_uses_sampler_constrained_data_payload(monkeypatch):
    config = AdapterConfig(role='coder', adapter='llama_cpp', model_id='MiMo',
                           max_new_tokens=8192, max_context=32768,
                           extra={'runtime_contract': 'mimo', 'dynamic_output_budget': True})
    adapter = LlamaCppAdapter(config)
    monkeypatch.setattr(adapter, '_server_url', lambda request: 'http://local/v1')
    monkeypatch.setattr(llama_exact_context, 'capacity_safe_payload',
                        lambda url, payload, **kw: dict(payload))
    captured = []
    def completion(url, payload):
        captured.append(payload)
        # The deterministic server fixture fails if there is no actual sampler schema.
        assert not payload.get('tools')
        assert payload['json_schema'] == IMPORT_PAGE
        return {'content': json.dumps({'value': 'java.util.List'})}
    monkeypatch.setattr(llama_cpp_adapter, '_completion_message', completion)
    result = _one_structured_action(DataRouter(adapter), [], name='import_page', schema=IMPORT_PAGE)
    assert result == {'value': 'java.util.List'}
    assert len(captured) == 1
    assert captured[0]['chat_template_kwargs'] == {'enable_thinking': False}
    assert captured[0]['response_format']['type'] == 'json_object'


def test_strict_data_does_not_downgrade_schema_on_format_error(monkeypatch):
    from minecraft_mod_ai.llama_sse_protocol import LlamaNativeResponseFormatError
    from minecraft_mod_ai.model_adapters.base import GenerationRequest, ModelBackendError
    adapter = LlamaCppAdapter(AdapterConfig(role='coder', adapter='llama_cpp'))
    monkeypatch.setattr(adapter, '_server_url', lambda request: 'http://local/v1')
    calls = []
    def fail(adapter, url, request):
        calls.append(request)
        raise LlamaNativeResponseFormatError(500, 'common_chat_peg_parse failed')
    monkeypatch.setattr(llama_cpp_adapter, '_generate_one_turn', fail)
    request = GenerationRequest(messages=(), response_format='json',
                                response_schema=IMPORT_PAGE,
                                metadata={'mmm_strict_structured_data': True})
    with pytest.raises(ModelBackendError):
        adapter.generate_turn(request)
    assert len(calls) == 1


def test_data_page_does_not_extract_json_from_prose(monkeypatch):
    # Exercise the validation wrapper installed by production bootstrap as well.
    llama_structured_decode_policy._bind_structured_generation_retry(llama_cpp_adapter)
    config = AdapterConfig(role='coder', adapter='llama_cpp', max_new_tokens=8192,
                           extra={'runtime_contract': 'mimo', 'dynamic_output_budget': True})
    adapter = LlamaCppAdapter(config)
    monkeypatch.setattr(adapter, '_server_url', lambda request: 'http://local/v1')
    monkeypatch.setattr(llama_exact_context, 'capacity_safe_payload',
                        lambda url, payload, **kw: dict(payload))
    monkeypatch.setattr(llama_cpp_adapter, '_completion_message',
                        lambda url, payload: {'content': 'Here is the result: {"value":"java.util.List"}'})
    with pytest.raises(json.JSONDecodeError):
        _one_structured_action(DataRouter(adapter), [], name='import_page', schema=IMPORT_PAGE)


@pytest.mark.parametrize("interrupted", [False, True])
def test_strict_coder_data_page_keeps_schema_cap_after_exact_live_context(monkeypatch, interrupted):
    """Real transport path must not undo the host-proven JSON page ceiling."""
    from types import SimpleNamespace
    import httpx
    from minecraft_mod_ai.model_output_atomicity_contract import (
        effective_structured_output_token_ceiling,
    )
    from minecraft_mod_ai import (
        llama_lora_runtime, llama_server_autotune, llama_stream_efficiency_contract,
    )

    config = AdapterConfig(
        role="coder", adapter="llama_cpp", model_id="MiMo",
        max_new_tokens=8192, max_context=32768,
        extra={"runtime_contract": "mimo", "dynamic_output_budget": True},
    )
    adapter = LlamaCppAdapter(config)
    monkeypatch.setattr(adapter, "_server_url", lambda _request: "http://local/v1")
    monkeypatch.setattr(
        llama_exact_context, "live_context_accounting",
        lambda _url, _payload: SimpleNamespace(remaining_tokens=31_400),
    )
    monkeypatch.setattr(
        llama_lora_runtime, "apply_request_lora",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        llama_stream_efficiency_contract, "_report_server_connection",
        lambda *_args, **_kwargs: None,
    )
    captured = []
    schema = {
        "type": "object",
        "properties": {"initializer": {"type": "string", "maxLength": 1024}},
        "required": ["initializer"], "additionalProperties": False,
    }

    recovery_calls = []

    def recover(_config, request, *, failed_url):
        assert request.response_schema == schema
        assert request.metadata["mmm_strict_structured_data"] is True
        recovery_calls.append(failed_url)
        return "http://recovered/v1"

    def completion(url, payload):
        captured.append(dict(payload))
        if interrupted and len(captured) == 1:
            raise httpx.RemoteProtocolError("incomplete chunked read")
        assert url == ("http://recovered/v1" if interrupted else "http://local/v1")
        return {"content": '{"initializer":"42"}'}

    monkeypatch.setattr(llama_server_autotune, "recover_managed_server", recover)
    monkeypatch.setattr(llama_cpp_adapter, "_completion_message", completion)
    assert DataRouter(adapter).generate_structured_data(
        "coder", [{"role": "user", "content": "one bounded initializer"}],
        data_name="actual_initializer_transport", parameters=schema,
    ) == {"initializer": "42"}

    assert len(captured) == (2 if interrupted else 1)
    assert recovery_calls == (["http://local/v1"] if interrupted else [])
    assert captured[0] == captured[-1]
    required = effective_structured_output_token_ceiling(
        schema, absolute_ceiling=None,
    )
    assert captured[0]["max_tokens"] == required
    assert captured[0]["max_tokens"] < 31_400
    assert captured[0]["json_schema"] == schema


def test_unbounded_source_text_still_uses_available_live_context(monkeypatch):
    """The fix must not truncate legitimate unconstrained Java-source edits."""
    from types import SimpleNamespace
    from minecraft_mod_ai.model_adapters.base import GenerationRequest
    from minecraft_mod_ai import (
        llama_lora_runtime, llama_stream_efficiency_contract,
    )

    config = AdapterConfig(
        role="coder", adapter="llama_cpp", model_id="MiMo",
        max_new_tokens=8192, max_context=32768,
        extra={"runtime_contract": "mimo", "dynamic_output_budget": True},
    )
    adapter = LlamaCppAdapter(config)
    monkeypatch.setattr(
        llama_exact_context, "live_context_accounting",
        lambda _url, _payload: SimpleNamespace(remaining_tokens=31_400),
    )
    monkeypatch.setattr(
        llama_lora_runtime, "apply_request_lora",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        llama_stream_efficiency_contract, "_report_server_connection",
        lambda *_args, **_kwargs: None,
    )
    captured = []
    monkeypatch.setattr(
        llama_cpp_adapter, "_completion_message",
        lambda _url, payload: (captured.append(dict(payload))
                               or {"content": "public class Result {}"}),
    )
    request = GenerationRequest(
        messages=({"role": "user", "content": "write Java source"},),
        response_format="text", metadata={"role": "coder"},
    )
    result, _payload, _message = llama_cpp_adapter._completion_exchange(
        adapter, "http://local/v1", request,
    )
    assert result.content == "public class Result {}"
    assert captured[0]["max_tokens"] == 31_400


def test_planner_schema_page_remains_bounded_through_live_context(monkeypatch):
    """Planner pages share the same host-proven budget as strict coder atoms."""
    from types import SimpleNamespace
    from minecraft_mod_ai.model_adapters.base import GenerationRequest
    from minecraft_mod_ai.model_output_atomicity_contract import (
        effective_structured_output_token_ceiling,
    )
    from minecraft_mod_ai import (
        llama_lora_runtime, llama_stream_efficiency_contract,
    )

    config = AdapterConfig(
        role="planner", adapter="llama_cpp", model_id="MiMo",
        max_new_tokens=8192, max_context=32768,
        extra={"runtime_contract": "mimo", "dynamic_output_budget": True},
    )
    adapter = LlamaCppAdapter(config)
    monkeypatch.setattr(
        llama_exact_context, "live_context_accounting",
        lambda _url, _payload: SimpleNamespace(remaining_tokens=31_400),
    )
    monkeypatch.setattr(
        llama_lora_runtime, "apply_request_lora",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        llama_stream_efficiency_contract, "_report_server_connection",
        lambda *_args, **_kwargs: None,
    )
    captured = []
    monkeypatch.setattr(
        llama_cpp_adapter, "_completion_message",
        lambda _url, payload: (captured.append(dict(payload))
                               or {"content": '{"value":"ok"}'}),
    )
    schema = {
        "type": "object",
        "properties": {"value": {"type": "string", "maxLength": 64}},
        "required": ["value"], "additionalProperties": False,
    }
    ceiling = effective_structured_output_token_ceiling(
        schema, absolute_ceiling=None,
    )
    request = GenerationRequest(
        messages=({"role": "user", "content": "one planner value"},),
        response_format="json", response_schema=schema,
        metadata={"role": "planner", "mmm_output_token_ceiling": ceiling},
    )
    response, _payload, _message = llama_cpp_adapter._completion_exchange(
        adapter, "http://local/v1", request,
    )
    assert response.content == '{"value":"ok"}'
    assert captured[0]["max_tokens"] == ceiling
    assert captured[0]["max_tokens"] < 31_400

def test_native_field_grammar_survives_actual_llama_transport(monkeypatch):
    from types import SimpleNamespace
    from minecraft_mod_ai import (
        llama_lora_runtime, llama_stream_efficiency_contract,
    )
    from minecraft_mod_ai.java_fragment_grammar import native_java_implementation_grammar
    from minecraft_mod_ai.model_output_atomicity_contract import (
        effective_structured_output_token_ceiling,
    )

    config = AdapterConfig(
        role="coder", adapter="llama_cpp", model_id="MiMo",
        max_new_tokens=8192, max_context=32768,
        extra={"runtime_contract": "mimo", "dynamic_output_budget": True},
    )
    adapter = LlamaCppAdapter(config)
    monkeypatch.setattr(adapter, "_server_url", lambda _request: "http://local/v1")
    monkeypatch.setattr(
        llama_exact_context, "live_context_accounting",
        lambda _url, _payload: SimpleNamespace(remaining_tokens=31_400),
    )
    monkeypatch.setattr(
        llama_lora_runtime, "apply_request_lora",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        llama_stream_efficiency_contract, "_report_server_connection",
        lambda *_args, **_kwargs: None,
    )
    captured = []

    def reply(_url, payload):
        captured.append(dict(payload))
        return {"content": '{"implementation":"42L"}'}

    monkeypatch.setattr(llama_cpp_adapter, "_completion_message", reply)
    schema = {
        "type": "object",
        "properties": {"implementation": {"type": "string", "maxLength": 1024}},
        "required": ["implementation"],
        "additionalProperties": False,
    }
    assert DataRouter(adapter).generate_structured_data(
        "coder", [{"role": "user", "content": "field only"}],
        data_name="real_field", parameters=schema, java_source_frame={"kind": "field"},
    ) == {"implementation": "42L"}
    assert len(captured) == 1
    payload = captured[0]
    assert payload["grammar"] == native_java_implementation_grammar("field")
    assert payload["max_tokens"] == effective_structured_output_token_ceiling(
        schema, absolute_ceiling=None,
    )
    assert payload["max_tokens"] < 31_400
    assert payload.get("response_format") is None
    assert "json_schema" not in payload
    assert payload.get("json_schema") is None


@pytest.mark.parametrize("observed_repair", [False, True])
def test_scoped_member_uses_java_fragment_grammar_on_the_production_wire(monkeypatch, observed_repair):
    from minecraft_mod_ai.construction_journal import _ObservedFailureRouter
    from minecraft_mod_ai.host_java_member_escalation import author_scoped_source_body
    from minecraft_mod_ai.java_fragment_grammar import native_java_implementation_grammar

    config = AdapterConfig(
        role="coder", adapter="llama_cpp", model_id="MiMo",
        max_new_tokens=8192, max_context=32768,
        extra={"runtime_contract": "mimo", "dynamic_output_budget": True},
    )
    adapter = LlamaCppAdapter(config)
    monkeypatch.setattr(adapter, "_server_url", lambda _request: "http://local/v1")
    monkeypatch.setattr(llama_exact_context, "capacity_safe_payload",
                        lambda _url, payload, **_kwargs: dict(payload))

    def completion(_url, payload):
        assert payload["grammar"] == native_java_implementation_grammar("field")
        assert "json_schema" not in payload
        assert not payload.get("tools")
        assert payload["chat_template_kwargs"] == {"enable_thinking": False}
        return {"content": '{"implementation":"java.util.List.of(1, 2)"}'}

    monkeypatch.setattr(llama_cpp_adapter, "_completion_message", completion)
    frame = {
        "kind": "field", "prefix": "private static final java.util.List<Integer> values = ",
        "suffix": ";",
    }
    router = DataRouter(adapter)
    if observed_repair:
        router = _ObservedFailureRouter(router, {"expected": "two values"})
    assert author_scoped_source_body(
        router, [], data_name="values", frame=frame, require_effect=False,
    ) == "private static final java.util.List<Integer> values = java.util.List.of(1, 2);"


@pytest.mark.parametrize("kind", ["field", "method"])
@pytest.mark.parametrize("stop, diagnostic, recovered", [
    ("repetition", "MEMBER_DECODE_REPEATED", True),
    ("length", "INCOMPLETE_MEMBER_OUTPUT", True),
    ("repetition", "MEMBER_DECODE_REPEATED", False),
])
def test_scoped_member_uses_bounded_json_for_its_only_decode_recovery(
    monkeypatch, kind, stop, diagnostic, recovered,
):
    from types import SimpleNamespace

    from minecraft_mod_ai import llama_lora_runtime, llama_stream_efficiency_contract
    from minecraft_mod_ai.host_java_member_escalation import author_scoped_source_body
    from minecraft_mod_ai.llama_completion_liveness_contract import LlamaDegenerateOutputError
    from minecraft_mod_ai.llama_finish_reason_contract import (
        LlamaCompletionBoundaryError, OUTPUT_EXHAUSTED,
    )
    from minecraft_mod_ai.model_adapters.base import ModelBackendError

    adapter = LlamaCppAdapter(AdapterConfig(
        role="coder", adapter="llama_cpp", model_id="MiMo",
        max_new_tokens=8192, max_context=32768,
        extra={"runtime_contract": "mimo", "dynamic_output_budget": True},
    ))
    monkeypatch.setattr(adapter, "_server_url", lambda _request: "http://local/v1")
    monkeypatch.setattr(llama_exact_context, "live_context_accounting",
                        lambda *_: SimpleNamespace(remaining_tokens=30_000))
    monkeypatch.setattr(llama_lora_runtime, "apply_request_lora", lambda *_: None)
    monkeypatch.setattr(llama_stream_efficiency_contract, "_report_server_connection", lambda *_: None)
    calls = []
    prefix, implementation, suffix = (
        ("private int value = ", "7", ";") if kind == "field"
        else ("private int value() {\n", "return 7;", "\n}")
    )

    def completion(_url, payload):
        calls.append(payload)
        if len(calls) == 1:
            assert ("grammar" in payload) == (kind == "field")
            if kind == "method":
                assert payload["json_schema"]["properties"]["implementation"]["maxLength"] == 8000
                assert payload["temperature"] == 0.0
            if stop == "repetition":
                raise LlamaDegenerateOutputError(
                    "LLAMA_DEGENERATE_REPEATED_OUTPUT: whitespace-only grammar slot"
                )
            raise LlamaCompletionBoundaryError(
                "bounded output exhausted", kind=OUTPUT_EXHAUSTED,
                partial_message={"content": '{"implementation":"return 0;'},
            )
        assert "grammar" not in payload
        assert payload["response_format"] == {"type": "json_object"}
        schema = payload["json_schema"]
        assert schema["required"] == ["implementation"]
        assert schema["additionalProperties"] is False
        assert schema["properties"]["implementation"]["maxLength"] == 8000
        assert 0 < payload["max_tokens"] <= calls[0]["max_tokens"]
        assert not payload.get("tools")
        repairs = [json.loads(row["content"]) for row in payload["messages"]
                   if row["role"] == "user" and row["content"].startswith('{"diagnostic"')]
        assert len(repairs) == 1
        assert diagnostic in repairs[0]["diagnostic"]
        assert repairs[0]["previous_implementation"] is None
        if not recovered:
            raise LlamaDegenerateOutputError("second decoder loop")
        return {"content": json.dumps({"implementation": implementation})}

    monkeypatch.setattr(llama_cpp_adapter, "_completion_message", completion)
    frame = {"kind": kind, "prefix": prefix, "suffix": suffix}
    if recovered:
        assert author_scoped_source_body(
            DataRouter(adapter), [], data_name="value", frame=frame, require_effect=False,
        ) == prefix + implementation + suffix
    else:
        with pytest.raises(ModelBackendError, match="second decoder loop"):
            author_scoped_source_body(
                DataRouter(adapter), [], data_name="value", frame=frame, require_effect=False,
            )
    assert len(calls) == 2


@pytest.mark.parametrize("bad_body, reason, accepted_body", [
    ('net.minecraft.world.item.crafting.RecipeType.register("demo:crop", null);',
     "RecipeType.register(java.lang.String)",
     'net.minecraft.world.item.crafting.RecipeType.register("demo:crop");'),
    ("return;", "JAVA_MEMBER_RECOVERY_EFFECT_REQUIRED", "published = 7;"),
    ("int local = 1;\nprivate static void obsolete() { published = 7; }",
     "expected", "int local = 1;\npublished = local;"),
    ("return;", "JAVA_MEMBER_RECOVERY_EFFECT_REQUIRED", None),
])
def test_scoped_member_repairs_java_rejected_after_decode_recovery(
    monkeypatch, tmp_path, bad_body, reason, accepted_body,
):
    from minecraft_mod_ai.construction_journal import JournaledConstructionRouter
    from minecraft_mod_ai.host_java_member_escalation import author_scoped_source_body
    from minecraft_mod_ai.llama_completion_liveness_contract import LlamaDegenerateOutputError

    adapter = LlamaCppAdapter(AdapterConfig(
        role="coder", adapter="llama_cpp", model_id="MiMo",
        max_new_tokens=8192, max_context=32768,
        extra={"runtime_contract": "mimo", "dynamic_output_budget": True},
    ))
    monkeypatch.setattr(adapter, "_server_url", lambda _request: "http://local/v1")
    monkeypatch.setattr(llama_exact_context, "capacity_safe_payload",
                        lambda _url, payload, **_kwargs: dict(payload))
    frame = {
        "kind": "method", "prefix": "private static void publish() {\n", "suffix": "\n}",
        "host_single_source_record": "resources[0]", "host_source_owner_fields": ["published"],
        "host_inspected_source_api": [{
            "kind": "METHOD", "owner": "net.minecraft.world.item.crafting.RecipeType",
            "name": "register", "parameters": ["java.lang.String"], "static": True,
        }],
    }
    spec = {"language": "java", "target_path": "src/main/java/demo/Producer.java"}
    context = {"target": {"minecraft": "26.2"}, "prerequisite_hashes": {}}
    calls = []

    def completion(_url, payload):
        calls.append(payload)
        if len(calls) == 1:
            raise LlamaDegenerateOutputError("LLAMA_DEGENERATE_REPEATED_OUTPUT")
        if len(calls) == 2:
            return {"content": json.dumps({"implementation": bad_body})}
        assert len(calls) == 3
        assert "grammar" not in payload
        assert payload["json_schema"]["required"] == ["implementation"]
        correction = json.loads(next(row["content"] for row in reversed(payload["messages"])
                                     if row["role"] == "user"))
        assert reason in correction["diagnostic"]
        assert correction["immutable_signature"] == frame["prefix"]
        assert correction["previous_implementation"] == {"implementation": bad_body}
        return {"content": json.dumps({"implementation": accepted_body or bad_body})}

    monkeypatch.setattr(llama_cpp_adapter, "_completion_message", completion)
    if accepted_body is None:
        journal = JournaledConstructionRouter(DataRouter(adapter), tmp_path, spec, context)
        with pytest.raises(ValueError, match=reason):
            author_scoped_source_body(journal, [], data_name="publish", frame=frame)
        assert not journal.rows
        assert len(calls) == 3
        return
    for _ in range(2):  # the second author starts from the published journal
        journal = JournaledConstructionRouter(DataRouter(adapter), tmp_path, spec, context)
        result = author_scoped_source_body(journal, [], data_name="publish", frame=frame)
        assert result == frame["prefix"] + accepted_body + frame["suffix"]
        assert len(journal.rows) == 1
        assert json.loads(journal.rows[0]["response_json"]) == {"implementation": accepted_body}
        assert len(calls) == 3


def test_scoped_member_native_call_ignores_argument_comments():
    from minecraft_mod_ai.host_java_member_escalation import validate_inspected_native_calls

    owner = "net.minecraft.world.item.crafting.RecipeType"
    validate_inspected_native_calls(f'void source() {{ {owner}.register(/* id */ "demo:crop"); }}', [{
        "kind": "METHOD", "owner": owner, "name": "register",
        "parameters": ["java.lang.String"], "static": True,
    }])


def test_scoped_member_recovers_token_identical_nested_header():
    from minecraft_mod_ai.host_java_member_escalation import _unwrap_exact_source_member

    frame = {"kind": "method", "prefix": "private static void publish(int value) {\n",
             "suffix": "\n}"}
    body = "int local = value;\nprivate static void publish ( int value ) {\n" \
           "    example.External.publish(local);\n}"
    result = _unwrap_exact_source_member({"implementation": body}, frame)
    assert result["implementation"] == (
        "int local = value;\n{\n    example.External.publish(local);\n}"
    )
    # Another method's declaration is not a transport wrapper.
    different = body.replace("void publish (", "void unrelated (")
    assert _unwrap_exact_source_member({"implementation": different}, frame) == {
        "implementation": different,
    }


def test_scoped_member_parser_failure_records_source_and_corrects_scope(monkeypatch):
    from minecraft_mod_ai import construction_source_repair
    from minecraft_mod_ai.host_java_member_escalation import author_scoped_source_body

    frame = {"kind": "method", "prefix": "private static void publish() {\n",
             "suffix": "\n}"}
    invalid = "int local = 1;\nprivate static void unrelated() { example.External.publish(local); }"
    corrected = "int local = 1;\nexample.External.publish(local);"
    recorded = []
    monkeypatch.setattr(construction_source_repair, "preserve_failed_java",
                        lambda exc, candidate, **kwargs: recorded.append((exc, candidate, kwargs)))

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            if data_name.endswith("_body"):
                return {"implementation": invalid}
            correction = json.loads(messages[-1]["content"])
            assert "A method declaration is not a Java statement" in correction["diagnostic"]
            assert correction["previous_implementation"] == {"implementation": invalid}
            return {"implementation": corrected}

    result = author_scoped_source_body(
        Router(), [], data_name="publish", frame=frame, require_effect=False)
    assert result == frame["prefix"] + corrected + frame["suffix"]
    assert len(recorded) == 1
    exc, source, metadata = recorded[0]
    assert source == frame["prefix"] + invalid + frame["suffix"]
    assert json.loads(exc.failed_response) == {"implementation": invalid}
    assert metadata["phase"] == "_body"


def test_scoped_producer_recovers_exact_root_and_uses_materialized_helper():
    from minecraft_mod_ai.host_java_member_escalation import author_scoped_source_body

    frame = {
        "kind": "method", "prefix": "private static void produce() {\n", "suffix": "\n}",
        "host_source_producer_owner": "Publisher", "host_single_source_record": "resources[0]",
        "host_source_owner_fields": ["published"],
        "host_completed_owner_fields": ["private static int published = 0;"],
        "host_completed_owner_auxiliaries": ["private static void publish() { published = 7; }"],
    }
    body = ("private static int published = 0;\n"
            "private static void produce () { publish(); }\n"
            "private static void publish() { return; }")

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            assert data_name == "publish_body"
            return {"implementation": body}

    assert author_scoped_source_body(Router(), [], data_name="publish", frame=frame) == (
        frame["prefix"] + " publish(); " + frame["suffix"])


@pytest.mark.parametrize("leaked", [
    "static { publish(); }\nprivate static void produce() { publish(); }",
    "private static void unknown() {}\nprivate static void produce() { publish(); }",
])
def test_scoped_producer_regenerates_without_copying_rejected_class(monkeypatch, leaked):
    from minecraft_mod_ai import construction_source_repair
    from minecraft_mod_ai.host_java_member_escalation import author_scoped_source_body

    frame = {
        "kind": "method", "prefix": "private static void produce() {\n", "suffix": "\n}",
        "host_source_producer_owner": "Publisher", "host_single_source_record": "resources[0]",
        "host_source_owner_fields": ["published"],
        "host_completed_owner_auxiliaries": ["private static void publish() { published = 7; }"],
    }
    recorded = []
    monkeypatch.setattr(construction_source_repair, "preserve_failed_java",
                        lambda exc, candidate, **kwargs: recorded.append(exc.failed_response))

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            if data_name == "publish_body":
                return {"implementation": leaked}
            correction = json.loads(messages[-1]["content"])
            assert "A method declaration is not a Java statement" in correction["diagnostic"]
            assert correction["previous_implementation"] is None
            return {"implementation": "publish();"}

    assert author_scoped_source_body(Router(), [], data_name="publish", frame=frame) == (
        frame["prefix"] + "publish();" + frame["suffix"])
    assert [json.loads(response) for response in recorded] == [{"implementation": leaked}]


def test_scoped_producer_rejects_empty_root_even_if_sibling_has_an_effect():
    from minecraft_mod_ai.host_java_member_escalation import validate_complete_source_member

    frame = {
        "kind": "method", "prefix": "private static void produce() {\n", "suffix": "\n}",
        "host_source_producer_owner": "Publisher", "host_single_source_record": "resources[0]",
        "host_source_owner_fields": ["published"],
        "host_completed_owner_auxiliaries": ["private static void publish() { published = 7; }"],
    }
    body = "private static void produce() {}\nprivate static void publish() { published = 7; }"
    with pytest.raises(ValueError, match="^JAVA_MEMBER_RECOVERY_EFFECT_REQUIRED$"):
        validate_complete_source_member({"implementation": body}, frame, True)
