from __future__ import annotations

from dataclasses import dataclass, field

from minecraft_mod_ai.generation_output_budget import (
    apply_payload_generation_budget,
    generation_output_token_budget,
    tools_require_expansive_output,
)


def _source_edit_schema() -> dict:
    return {
        "type": "function",
        "function": {
            "name": "apply_source_edit",
            "description": "Apply one bounded structural source edit",
            "parameters": {"type": "object", "properties": {}},
        },
    }


@dataclass
class _DynamicConfig:
    adapter: str = "test"
    max_context: int = 32768
    max_input_tokens: int = 0
    max_new_tokens: int = 8192
    extra: dict = field(default_factory=lambda: {"dynamic_output_budget": True})


@dataclass
class _StaticConfig:
    adapter: str = "test"
    max_context: int = 32768
    max_input_tokens: int = 0
    max_new_tokens: int = 1024
    extra: dict = field(default_factory=dict)


def test_apply_source_edit_keeps_expansive_effect_classification() -> None:
    assert tools_require_expansive_output((_source_edit_schema(),)) is True


def test_source_mutation_is_not_capped_by_compact_tool_action_budget() -> None:
    budget = generation_output_token_budget(
        _DynamicConfig(),
        input_tokens=1_000,
        tools=(_source_edit_schema(),),
    )

    assert budget > 8192


def test_large_prompt_does_not_starve_forced_source_edit_output() -> None:
    payload = {
        "model": "local",
        "messages": [{"role": "user", "content": "x" * 100_000}],
        "tools": [_source_edit_schema()],
        "tool_choice": {
            "type": "function",
            "function": {"name": "apply_source_edit"},
        },
        "parallel_tool_calls": False,
        "max_tokens": 151,
    }

    bounded = apply_payload_generation_budget(payload, config=_DynamicConfig())

    assert bounded["max_tokens"] >= 4096


def test_dynamic_normal_source_edit_uses_remaining_context_not_compact_ceiling() -> None:
    payload = {
        "model": "local",
        "messages": [{"role": "user", "content": "x" * 55_000}],
        "tools": [_source_edit_schema()],
    }

    bounded = apply_payload_generation_budget(payload, config=_DynamicConfig())

    assert bounded["max_tokens"] > 8192


def test_explicit_static_output_ceiling_is_never_raised_by_floor() -> None:
    payload = {
        "model": "local",
        "messages": [{"role": "user", "content": "x" * 100_000}],
        "tools": [_source_edit_schema()],
    }

    bounded = apply_payload_generation_budget(payload, config=_StaticConfig())

    assert bounded["max_tokens"] == 1024


def test_host_validated_json_page_retains_budget_without_wire_grammar() -> None:
    # Qwen3.5 removes wire JSON constraints and native tools before this boundary.
    payload = {"messages": [{"role": "user", "content": "x" * 112_616}], "max_tokens": 1}
    bounded = apply_payload_generation_budget(
        payload, config=_DynamicConfig(), structured_output=True,
    )
    assert bounded["max_tokens"] >= 4096
    assert "tools" not in bounded
    assert "response_format" not in bounded


def test_static_json_page_limit_is_respected() -> None:
    bounded = apply_payload_generation_budget(
        {"messages": [{"role": "user", "content": "x" * 112_616}]},
        config=_StaticConfig(), structured_output=True,
    )
    assert bounded["max_tokens"] == 1024


def test_llama_budget_uses_request_contract_when_qwen_removes_grammar() -> None:
    from types import SimpleNamespace
    from minecraft_mod_ai.llama_generation_budget import install
    hardware = SimpleNamespace(_server_payload=lambda adapter, request: {
        "messages": [{"role": "user", "content": "x" * 112_616}],
        "max_tokens": 1,
    })
    install(hardware)
    request = SimpleNamespace(tools=(), response_format="json", response_schema={
        "type": "object", "properties": {"operation": {"type": "string"}},
    })
    payload = hardware._server_payload(SimpleNamespace(config=_DynamicConfig()), request)
    assert payload["max_tokens"] >= 4096
    assert "response_format" not in payload

def test_dynamic_llama_budget_does_not_truncate_source_to_page_estimate() -> None:
    from types import SimpleNamespace
    from minecraft_mod_ai.llama_generation_budget import install

    tool = _source_edit_schema()
    hardware = SimpleNamespace(_server_payload=lambda adapter, request: {
        "messages": [{"role": "user", "content": "perform one atomic edit"}],
        "tools": [tool],
        "tool_choice": {
            "type": "function",
            "function": {"name": "apply_source_edit"},
        },
        "max_tokens": 8192,
    })
    install(hardware)
    request = SimpleNamespace(
        tools=(tool,),
        response_format="text",
        response_schema=None,
        metadata={"mmm_output_token_ceiling": 4096},
    )

    payload = hardware._server_payload(SimpleNamespace(config=_DynamicConfig()), request)

    # Dynamic profiles reserve the remaining context for complete edits. The
    # per-action metadata ceiling is a packing estimate, not a transport cap.
    assert payload["max_tokens"] > 8192


def test_static_llama_budget_obeys_explicit_request_output_ceiling() -> None:
    from types import SimpleNamespace

    from minecraft_mod_ai.generation_output_budget import apply_request_generation_budget

    config = _StaticConfig(max_new_tokens=8192)
    request = SimpleNamespace(
        response_format="text",
        metadata={"mmm_output_token_ceiling": 4096},
    )
    payload = apply_request_generation_budget(
        {
            "messages": [{"role": "user", "content": "one atomic edit"}],
            "max_tokens": 8192,
        },
        config=config,
        request=request,
    )
    assert payload["max_tokens"] == 4096




def test_dynamic_mimo_honors_verified_planner_json_page_budget_not_remaining_context():
    from types import SimpleNamespace
    from minecraft_mod_ai.generation_output_budget import apply_request_generation_budget
    from minecraft_mod_ai.model_output_atomicity_contract import (
        effective_structured_output_token_ceiling,
    )
    schema = {
        "type": "object", "properties": {
            "value": {"type": "string", "maxLength": 128},
        }, "required": ["value"], "additionalProperties": False,
    }
    expected = effective_structured_output_token_ceiling(
        schema, absolute_ceiling=None)
    request = SimpleNamespace(
        response_format="json", response_schema=schema, tools=(),
        metadata={"role": "planner", "mmm_output_token_ceiling": expected},
    )
    bounded = apply_request_generation_budget(
        {"messages": [{"role": "user", "content": "one typed design row"}]},
        config=_DynamicConfig(), request=request,
    )
    assert bounded["max_tokens"] == expected
    assert bounded["max_tokens"] < 4096


def test_dynamic_source_code_or_unschematized_json_is_never_arbitrarily_capped():
    from types import SimpleNamespace
    from minecraft_mod_ai.generation_output_budget import apply_request_generation_budget
    schema = {"type": "object", "properties": {
        "implementation": {"type": "string", "maxLength": 128},
    }, "required": ["implementation"], "additionalProperties": False}
    for request in (
        SimpleNamespace(response_format="text", response_schema=None, tools=(),
                        metadata={"role": "coder", "mmm_output_token_ceiling": 4096}),
        SimpleNamespace(response_format="json", response_schema=schema, tools=(),
                        metadata={"role": "coder", "mmm_output_token_ceiling": 4096}),
        SimpleNamespace(response_format="json", response_schema=None, tools=(),
                        metadata={"role": "planner", "mmm_output_token_ceiling": 4096}),
    ):
        bounded = apply_request_generation_budget(
            {"messages": [{"role": "user", "content": "source edit"}]},
            config=_DynamicConfig(), request=request,
        )
        assert bounded["max_tokens"] > 8192


def test_bad_planner_metadata_cannot_truncate_host_proven_schema():
    from types import SimpleNamespace
    import pytest
    from minecraft_mod_ai.generation_output_budget import (
        GenerationOutputBudgetError, apply_request_generation_budget,
    )
    schema = {"type": "object", "properties": {
        "value": {"type": "string", "maxLength": 1024},
    }, "required": ["value"], "additionalProperties": False}
    request = SimpleNamespace(
        response_format="json", response_schema=schema, tools=(),
        metadata={"role": "planner", "mmm_output_token_ceiling": 64},
    )
    with pytest.raises(GenerationOutputBudgetError, match="BELOW_SCHEMA"):
        apply_request_generation_budget(
            {"messages": [{"role": "user", "content": "data"}]},
            config=_DynamicConfig(), request=request,
        )

def test_dynamic_coder_value_page_honors_verified_schema_cap_but_not_source_edits():
    from types import SimpleNamespace
    from minecraft_mod_ai.generation_output_budget import apply_request_generation_budget
    from minecraft_mod_ai.model_output_atomicity_contract import (
        effective_structured_output_token_ceiling,
    )
    schema = {
        "type": "object", "properties": {
            "initializer": {"type": "string", "maxLength": 256},
        }, "required": ["initializer"], "additionalProperties": False,
    }
    needed = effective_structured_output_token_ceiling(
        schema, absolute_ceiling=None,
    )
    request = SimpleNamespace(
        response_format="json", response_schema=schema, tools=(),
        metadata={
            "role": "coder", "mmm_strict_structured_data": True,
            "mmm_output_token_ceiling": needed,
        },
    )
    actual = apply_request_generation_budget(
        {"messages": [{"role": "user", "content": "one JSON value"}]},
        config=_DynamicConfig(), request=request,
    )
    assert actual["max_tokens"] == needed
    assert actual["max_tokens"] < 4096
    unconstrained = SimpleNamespace(
        response_format="json", response_schema=schema, tools=(),
        metadata={"role": "coder", "mmm_output_token_ceiling": needed},
    )
    expansive = apply_request_generation_budget(
        {"messages": [{"role": "user", "content": "source edit"}]},
        config=_DynamicConfig(), request=unconstrained,
    )
    assert expansive["max_tokens"] > 8192

def test_native_java_field_grammar_retains_finite_decode_allowance():
    from types import SimpleNamespace
    from minecraft_mod_ai.generation_output_budget import (
        apply_request_generation_budget, GenerationOutputBudgetError,
    )
    import pytest

    frame = {
        "kind": "field", "prefix": "private static final int count = ",
        "suffix": ";", "host_native_field_max_initializer_chars": 1024,
    }
    minimum = 6 * (len(frame["prefix"]) + 1024 + len(frame["suffix"])) + 32
    request = SimpleNamespace(
        response_format="text", response_schema=None, tools=(),
        metadata={
            "role": "coder", "mmm_java_source_frame": frame,
            "mmm_native_java_field": True, "mmm_output_token_ceiling": minimum,
        },
    )
    limited = apply_request_generation_budget(
        {"messages": [{"role": "user", "content": "one Java field"}]},
        config=_DynamicConfig(), request=request,
    )
    assert limited["max_tokens"] == minimum
    request.metadata["mmm_output_token_ceiling"] = minimum - 1
    with pytest.raises(GenerationOutputBudgetError, match="BELOW_FRAME"):
        apply_request_generation_budget(
            {"messages": [{"role": "user", "content": "one Java field"}]},
            config=_DynamicConfig(), request=request,
        )


def _native_field_request():
    from types import SimpleNamespace
    from minecraft_mod_ai.generation_output_budget import native_field_output_contract
    frame = {
        "kind": "field", "prefix": "private final java.util.List values = ",
        "suffix": ";", "host_native_field_max_initializer_chars": 1024,
    }
    ceiling, floor = native_field_output_contract(frame)
    return SimpleNamespace(response_format="text", response_schema=None, tools=(),
        metadata={"role": "coder", "mmm_native_java_field": True,
                  "mmm_java_source_frame": frame,
                  "mmm_output_token_ceiling": ceiling}), ceiling, floor


def test_decoder_grammar_bytes_are_not_prompt_tokens(monkeypatch):
    from minecraft_mod_ai.generation_output_budget import payload_input_token_estimate
    monkeypatch.delenv("MMM_GENERATION_MAX_TOKENS", raising=False)
    plain = {"messages": [{"role": "user", "content": "a" * 3640}]}
    for size in (1, 92880, 200000):
        grammar = {**plain, "grammar": "a" * size}
        assert payload_input_token_estimate(grammar) == payload_input_token_estimate(plain)
        assert apply_payload_generation_budget(grammar, config=_DynamicConfig())["max_tokens"] == (
            apply_payload_generation_budget(plain, config=_DynamicConfig())["max_tokens"])
        assert grammar["grammar"] == "a" * size
    assert payload_input_token_estimate({
        **plain, "messages": [{"role": "user", "content": "a" * 200000}],
    }) > payload_input_token_estimate(plain)


def test_native_source_decode_uses_exact_context_not_serialized_size(monkeypatch):
    from minecraft_mod_ai.generation_output_budget import (
        apply_request_generation_budget, request_output_token_floor,
        assert_request_output_capacity,
    )
    from minecraft_mod_ai import llama_exact_context as exact
    monkeypatch.delenv("MMM_GENERATION_MAX_TOKENS", raising=False)
    request, ceiling, floor = _native_field_request()
    # Include large messages to exercise the path where an approximate
    # packing estimate is overly pessimistic, even without the grammar.
    payload = {"messages": [{"role": "user", "content": "a" * 100000}],
               "grammar": "a" * 92880, "max_tokens": 1}
    bounded = apply_request_generation_budget(payload, config=_DynamicConfig(), request=request)
    assert bounded["max_tokens"] == ceiling
    assert bounded["grammar"] == payload["grammar"]
    assert request_output_token_floor(request) == floor
    monkeypatch.setattr(exact, "live_context_accounting",
                        lambda *_: exact.LiveContextAccounting(1388, 32768))
    wire = exact.capacity_safe_payload("fake", bounded,
                                      required_output_tokens=request_output_token_floor(request))
    assert wire["max_tokens"] == ceiling
    assert_request_output_capacity(request, wire)
    assert wire["grammar"] == payload["grammar"]


def test_native_source_actual_context_pressure_and_final_wire_floor(monkeypatch):
    import pytest
    from minecraft_mod_ai.generation_output_budget import (
        apply_request_generation_budget, request_output_token_floor,
        assert_request_output_capacity, GenerationOutputBudgetError,
    )
    from minecraft_mod_ai import llama_exact_context as exact
    from minecraft_mod_ai.llama_finish_reason_contract import LlamaCompletionBoundaryError
    monkeypatch.delenv("MMM_GENERATION_MAX_TOKENS", raising=False)
    request, ceiling, floor = _native_field_request()
    payload = apply_request_generation_budget({"messages": []}, config=_DynamicConfig(), request=request)
    monkeypatch.setattr(exact, "live_context_accounting",
                        lambda *_: exact.LiveContextAccounting(32768 - floor, 32768))
    clamped = exact.capacity_safe_payload("fake", payload,
                                         required_output_tokens=request_output_token_floor(request))
    assert clamped["max_tokens"] == floor < ceiling
    assert_request_output_capacity(request, clamped)
    monkeypatch.setattr(exact, "live_context_accounting",
                        lambda *_: exact.LiveContextAccounting(32768 - floor + 1, 32768))
    with pytest.raises(LlamaCompletionBoundaryError, match="required_output_tokens"):
        exact.capacity_safe_payload("fake", payload,
                                    required_output_tokens=request_output_token_floor(request))
    with pytest.raises(GenerationOutputBudgetError, match="available=1"):
        assert_request_output_capacity(request, {**payload, "max_tokens": 1})


def test_native_source_honors_explicit_limits_but_rejects_unviable_caps(monkeypatch):
    import pytest
    from minecraft_mod_ai.generation_output_budget import (
        apply_request_generation_budget, GenerationOutputBudgetError,
    )
    monkeypatch.delenv("MMM_GENERATION_MAX_TOKENS", raising=False)
    request, ceiling, floor = _native_field_request()
    payload = {"messages": [], "grammar": "a" * 92880}
    assert apply_request_generation_budget(payload, config=_StaticConfig(), request=request)["max_tokens"] == 1024
    assert apply_request_generation_budget({**payload, "max_tokens": 512},
                                           config=_StaticConfig(), request=request)["max_tokens"] == 512
    monkeypatch.setenv("MMM_GENERATION_MAX_TOKENS", "512")
    assert apply_request_generation_budget(payload, config=_DynamicConfig(), request=request)["max_tokens"] == 512
    monkeypatch.setenv("MMM_GENERATION_MAX_TOKENS", "1")
    with pytest.raises(GenerationOutputBudgetError, match="available=1"):
        apply_request_generation_budget(payload, config=_DynamicConfig(), request=request)


def test_planner_page_cap_and_decoder_agree_when_formatting_headroom_exceeds_cap():
    import json
    from types import SimpleNamespace
    from minecraft_mod_ai.fixed_template_generation import generate_fixed_template_value
    from minecraft_mod_ai.generation_output_budget import apply_request_generation_budget
    from minecraft_mod_ai.model_output_atomicity_contract import (
        effective_structured_output_token_ceiling,
        effective_structured_output_token_minimum,
    )
    # Exercise the production caller and adapter together at the actual
    # worksheet boundary: compact capacity fits, preferred formatting does not.
    schema = {
        "type": "object", "properties": {
            "value": {"type": "array", "minItems": 1, "maxItems": 8,
                      "items": {"type":"string", "maxLength": 83}},
        }, "required": ["value"], "additionalProperties": False,
    }
    minimum = effective_structured_output_token_minimum(schema)
    preferred = effective_structured_output_token_ceiling(schema, absolute_ceiling=None)
    assert minimum < 4096 < preferred, (minimum, preferred)
    calls = []
    class Router:
        def generate_text(self, role, messages, **kwargs):
            request = SimpleNamespace(
                response_format=kwargs["response_format"],
                response_schema=kwargs["response_schema"],
                tools=(),
                metadata={"role":role, "mmm_output_token_ceiling":kwargs["output_token_ceiling"]},
            )
            payload = apply_request_generation_budget(
                {"messages": list(messages)}, config=_DynamicConfig(), request=request)
            calls.append(payload["max_tokens"])
            return json.dumps({"value":["a complete authored field"]})
    result = generate_fixed_template_value(Router(), "planner",
        ({"role":"user","content":"Author a design page."},), response_schema=schema)
    assert result == {"value":["a complete authored field"]}
    assert calls == [4096]
