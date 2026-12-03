from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from minecraft_mod_ai.llama_server_hardware_policy import _server_payload
from minecraft_mod_ai.model_adapters import GenerationRequest
from minecraft_mod_ai.structured_output import (
    StructuredOutputValidationError,
    validate_structured_output,
)

_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "count": {"type": "integer"},
        "keep": {"type": "integer"},
    },
    "required": ["name", "count"],
    "additionalProperties": False,
}

_RESEARCH_SCHEMA = {
    "type": "object",
    "properties": {
        "research_note": {
            "type": "object",
            "properties": {
                "domain_id": {"type": "string"},
                "claims": {"type": "array", "items": {}},
                "gaps": {"type": "array", "items": {}},
                "next_queries": {"type": "array", "items": {}},
                "sufficient": {"type": "boolean"},
                "procedures": {"type": "array", "items": {}},
            },
            "additionalProperties": True,
        }
    },
    "additionalProperties": True,
}


def _request(*, schema=_SCHEMA) -> GenerationRequest:
    return GenerationRequest(
        messages=({"role": "user", "content": "ORIGINAL_TASK_SENTINEL"},),
        response_format="json",
        response_schema=schema,
    )


def _validate(output: str, request: GenerationRequest | None = None) -> str:
    value = request or _request()
    return validate_structured_output(
        output,
        response_format=value.response_format,
        response_schema=value.response_schema,
    )


def test_qwen35_llama_server_keeps_schema_validation_host_owned() -> None:
    adapter = SimpleNamespace(
        config=SimpleNamespace(
            max_new_tokens=512,
            model_id="unsloth/Qwen3.5-9B-MTP-GGUF",
            extra={"gguf_filename": "Qwen3.5-9B-UD-Q4_K_XL.gguf"},
        )
    )
    payload = _server_payload(adapter, _request())

    assert payload["response_format"] == {"type": "json_object"}
    from minecraft_mod_ai.model_output_atomicity_contract import effective_model_transport_schema

    # The native grammar is projected to finite llama.cpp wire constraints;
    # the host still validates against the original integer schema.
    assert payload["json_schema"] == effective_model_transport_schema(_SCHEMA)
    assert "grammar" not in payload
    assert "reasoning_effort" not in payload


def test_valid_structured_output_is_returned_unchanged() -> None:
    output = '{"name":"ok","count":1}'
    assert _validate(output) == output


def test_schema_violation_fails_without_repair_or_coercion() -> None:
    output = '{"name":"ok","count":"wrong","keep":7}'

    with pytest.raises(StructuredOutputValidationError) as raised:
        _validate(output)

    assert raised.value.output == output
    assert raised.value.repair_attempts == 0
    assert any("is not of type 'integer'" in error for error in raised.value.errors)


def test_invalid_json_reports_location_and_preserves_original_output() -> None:
    output = '{"name":"ok"\n"count":1}'

    with pytest.raises(StructuredOutputValidationError) as raised:
        _validate(output)

    assert raised.value.output == output
    assert raised.value.repair_attempts == 0
    assert raised.value.errors[0].startswith("$: invalid JSON at line ")


def test_invalid_json_console_log_contains_exact_raw_output_and_location(capsys) -> None:
    output = '{"name":"VISIBLE_RAW_FAILURE"\n"count":1}'

    with pytest.raises(StructuredOutputValidationError):
        _validate(output)

    logged = capsys.readouterr().out
    assert "MODEL STRUCTURED OUTPUT FAILURE:" in logged
    assert "VISIBLE_RAW_FAILURE" in logged
    assert '"output_chars"' in logged
    assert '"output_sha256"' in logged
    assert "invalid JSON at line" in logged
    assert '"response_schema"' in logged


def test_schema_failure_console_log_contains_exact_path_schema_and_raw_output(capsys) -> None:
    output = '{"name":"VISIBLE_SCHEMA_FAILURE","count":"wrong"}'

    with pytest.raises(StructuredOutputValidationError):
        _validate(output)

    logged = capsys.readouterr().out
    assert "MODEL STRUCTURED OUTPUT FAILURE:" in logged
    assert "VISIBLE_SCHEMA_FAILURE" in logged
    assert "$[\\\"count\\\"]" in logged
    assert "is not of type 'integer'" in logged
    assert '"required": ["name", "count"]' in logged


def test_long_schema_failure_saves_complete_output_without_flooding_console(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("MMM_ROOT_CAUSE_TRACE_PATH", str(tmp_path / "root_cause.jsonl"))
    output = json.dumps({"name": "sample", "count": "head" + "x" * 10000 + "tail"})
    with pytest.raises(StructuredOutputValidationError) as caught:
        _validate(output)

    assert caught.value.output == output
    assert "is not of type 'integer'" in str(caught.value)
    assert len(str(caught.value)) < 1200
    logged = capsys.readouterr().out
    report = json.loads(logged.split(": ", 1)[1])
    from pathlib import Path

    path = Path(report["report_artifact"]["path"])
    original = json.loads(path.read_text(encoding="utf-8"))
    assert original["output"] == output
    assert original["errors"] == list(caught.value.errors)
    assert original["response_schema"] == _SCHEMA
    assert len(logged) < 2500
    assert "x" * 2000 not in logged


def test_parser_owned_research_schema_recovers_prose_wrapped_json(capsys) -> None:
    output = (
        "연구 결과입니다.\n"
        '{"research_note":{"domain_id":"request","claims":["grounded"],'
        '"gaps":[],"next_queries":[],"sufficient":true}}\n끝'
    )
    request = _request(schema=_RESEARCH_SCHEMA)

    recovered = json.loads(_validate(output, request))
    assert recovered["research_note"]["claims"] == ["grounded"]
    logged = capsys.readouterr().out
    assert "MODEL STRUCTURED OUTPUT RECOVERED:" in logged
    assert "parser_owned_embedded_json_recovery" in logged
    assert "grounded" in logged
    assert "MODEL STRUCTURED OUTPUT FAILURE:" not in logged


def test_parser_owned_research_leaves_semantic_rejection_to_host_parser(capsys) -> None:
    output = (
        '{"research_note":{"domain_id":"request","claims":[],"gaps":[],'
        '"next_queries":[],"sufficient":true}}'
    )
    request = _request(schema=_RESEARCH_SCHEMA)

    recovered = json.loads(_validate(output, request))
    assert recovered["research_note"]["sufficient"] is True
    assert recovered["research_note"]["claims"] == []
    assert "MODEL STRUCTURED OUTPUT FAILURE:" not in capsys.readouterr().out


def test_parser_owned_research_normalizes_pre_design_aliases() -> None:
    output = json.dumps(
        {
            "pre_design_claims": [
                {
                    "claim_id": "PC-001",
                    "content": "Target-neutral architecture claim",
                    "evidence_refs": ["source:receipt"],
                }
            ],
            "procedures": [],
            "deferred_questions": [
                {
                    "question_id": "DQ-001",
                    "content": "Resolve exact mappings after target freeze",
                    "reason": "target_version_unknown",
                }
            ],
        }
    )
    request = _request(schema=_RESEARCH_SCHEMA)

    note = json.loads(_validate(output, request))["research_note"]
    assert note["claims"][0]["claim"] == "Target-neutral architecture claim"
    assert note["claims"][0]["evidence_refs"] == ["source:receipt"]
    assert note["next_queries"] == ["Resolve exact mappings after target freeze"]
    assert note["sufficient"] is False


def test_parser_owned_research_allows_explicit_insufficient_gap_receipt() -> None:
    output = (
        '{"research_note":{"domain_id":"request","claims":[],'
        '"gaps":["missing evidence"],"next_queries":["more evidence"],'
        '"sufficient":false}}'
    )
    request = _request(schema=_RESEARCH_SCHEMA)

    recovered = json.loads(_validate(output, request))
    assert recovered["research_note"]["sufficient"] is False
    assert recovered["research_note"]["gaps"] == ["missing evidence"]


def test_strict_schema_recovers_one_schema_valid_embedded_object() -> None:
    output = 'prefix {"name":"ok","count":1} suffix'

    assert json.loads(_validate(output)) == {"name": "ok", "count": 1}


def test_strict_schema_rejects_ambiguous_multiple_valid_embedded_objects() -> None:
    output = '{"name":"first","count":1} and {"name":"second","count":2}'

    with pytest.raises(StructuredOutputValidationError):
        _validate(output)


@pytest.mark.parametrize("output", [
    'prefix {"outer":{"name":"ok","count":1}, "broken": } suffix',
    'prefix {"name":"wrong","count":,"nested":{"name":"ok","count":1}} suffix',
    'prefix [{"name":"ok","count":1}, INVALID] suffix',
])
def test_schema_recovery_must_not_extract_nested_value_from_invalid_parent(output):
    with pytest.raises(StructuredOutputValidationError):
        _validate(output)


def test_schema_recovery_handles_braces_inside_json_strings():
    output = 'prefix {"name":"hello { world }","count":1} suffix'
    assert json.loads(_validate(output)) == {"name": "hello { world }", "count": 1}




def test_json_without_schema_is_still_strictly_validated() -> None:
    request = GenerationRequest(
        messages=({"role": "user", "content": "json only"},),
        response_format="json",
    )

    assert _validate("[1,2,3]", request) == "[1,2,3]"
    with pytest.raises(StructuredOutputValidationError):
        _validate("not json", request)


def test_non_json_request_is_untouched_without_schema() -> None:
    request = GenerationRequest(
        messages=({"role": "user", "content": "plain"},),
        response_format="text",
    )
    output = "not json"

    assert _validate(output, request) == output


def test_invalid_schema_fails_at_router_validation_boundary() -> None:
    request = _request(schema={"type": "definitely-not-a-json-schema-type"})

    with pytest.raises(ValueError, match="invalid response_schema"):
        _validate("{}", request)


def test_runtime_does_not_install_blind_grammar_retry() -> None:
    from minecraft_mod_ai.model_adapters import llama_cpp_adapter

    assert not getattr(llama_cpp_adapter._post_completion, "_mmm_grammar_retry_v1", False)

def test_bounded_numeric_transport_decodes_inside_oneof_branch() -> None:
    schema = {
        "oneOf": [
            {
                "type": "object",
                "properties": {
                    "action": {"const": "permission"},
                    "level": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": 4,
                    },
                },
                "required": ["action", "level"],
                "additionalProperties": False,
            },
            {
                "type": "object",
                "properties": {
                    "action": {"const": "message"},
                    "text": {"type": "string", "maxLength": 32},
                },
                "required": ["action", "text"],
                "additionalProperties": False,
            },
        ]
    }
    request = _request(schema=schema)

    decoded = json.loads(
        _validate('{"action":"permission","level":"4"}', request)
    )

    assert decoded == {"action": "permission", "level": 4}


def test_bounded_numeric_transport_rejects_out_of_range_oneof_value() -> None:
    schema = {
        "oneOf": [
            {
                "type": "object",
                "properties": {
                    "action": {"const": "permission"},
                    "level": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": 4,
                    },
                },
                "required": ["action", "level"],
                "additionalProperties": False,
            }
        ]
    }

    with pytest.raises(StructuredOutputValidationError):
        _validate(
            '{"action":"permission","level":"3208975804"}',
            _request(schema=schema),
        )



def test_closed_schema_rejects_extra_semantic_output_without_dropping_it():
    output = '{"name":"ok","count":1,"unexpected_gameplay_effect":"damage + 3"}'
    with pytest.raises(StructuredOutputValidationError) as raised:
        _validate(output)
    assert raised.value.output == output
    assert any("Additional properties are not allowed" in error
               for error in raised.value.errors)


def test_schema_recovery_refuses_prose_wrapped_object_with_extra_fields():
    output = 'prefix {"name":"ok","count":1,"left_out":"important"} suffix'
    with pytest.raises(StructuredOutputValidationError):
        _validate(output)


def test_schema_transport_rejects_valid_second_draft_after_invalid_first():
    output = ('first {"name":"wrong","count":"invalid"} '
              'revised {"name":"right","count":3}')
    with pytest.raises(StructuredOutputValidationError):
        _validate(output)


def test_parser_owned_research_rejects_two_conflicting_top_level_drafts():
    output = (
        'draft {"research_note":{"domain_id":"r","claims":["old"],'
        '"gaps":[],"next_queries":[],"sufficient":true}} '
        'final {"research_note":{"domain_id":"r","claims":["new"],'
        '"gaps":[],"next_queries":[],"sufficient":true}}'
    )
    with pytest.raises(StructuredOutputValidationError):
        _validate(output, _request(schema=_RESEARCH_SCHEMA))


def test_parser_owned_research_without_explicit_sufficiency_cannot_pass_by_claim_count():
    payload = {
        "domain_id": "request",
        "claims": ["a statement without sufficient evidence"],
        "gaps": ["unknown causal effect"],
    }
    note = json.loads(_validate(
        json.dumps(payload), _request(schema=_RESEARCH_SCHEMA),
    ))["research_note"]
    assert note["claims"] == payload["claims"]
    assert note["gaps"] == payload["gaps"]
    assert note["sufficient"] is False
