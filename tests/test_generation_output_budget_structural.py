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
