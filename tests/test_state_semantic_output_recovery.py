"""State planner fallback must stay bounded and semantically verified."""

from __future__ import annotations

import json

import pytest

from minecraft_mod_ai import authored_structured_design as design
from minecraft_mod_ai import llama_server_hardware_policy as hardware
from minecraft_mod_ai import planner_state_authoring as state
from minecraft_mod_ai.llama_finish_reason_contract import (
    LlamaCompletionBoundaryError,
    OUTPUT_EXHAUSTED,
)
from minecraft_mod_ai.model_router import ModelRouter
from minecraft_mod_ai.worksheet_atomic_chunker import pack_section_concerns


def _exhausted() -> LlamaCompletionBoundaryError:
    return LlamaCompletionBoundaryError(
        "output exhausted", kind=OUTPUT_EXHAUSTED,
        prompt_tokens=739, completion_tokens=814, max_tokens=814,
    )


MUSE = "Muse-Glimmer-1.5-30B-Nagi-v2"
QWEN = "Qwen4-35B-A3B-KLX-IQ1_S"


class _StatePageRouter(ModelRouter):
    def __init__(self, responses, profile):
        super().__init__(profile=profile)
        self.config = self.registry.role(self.profile, "planner")
        self.responses = iter(responses)
        self.requests = []

    def _generation_adapter(self, role):
        assert role == "planner"
        return self.config, self

    def generate(self, request):
        payload = hardware._server_payload(self, request)
        fields = tuple(payload["json_schema"]["required"])
        self.requests.append((fields, request.messages, payload))
        return json.dumps(next(self.responses))


def _variable_unit_page():
    chunks = pack_section_concerns("state_model")
    index, projection = next(
        (index, chunk) for index, chunk in enumerate(chunks, start=1)
        if "unit" in chunk.field_projection.get("variables", ())
    )
    return design._PlannerPageRequest("state_model", index, len(chunks), projection, {}, ())


@pytest.mark.parametrize(("kind", "authored", "canonical"), [
    ("boolean", "none", "unitless"),
    ("string", " Not applicable ", "unitless"),
    ("double", "N/A", "unitless"),
    ("int", "ticks", "ticks"),
])
@pytest.mark.parametrize("profile", [MUSE, QWEN])
def test_typed_variable_unit_page_distinguishes_absence_from_missing(kind, authored, canonical, profile):
    record = {"type": kind, "owner": "world", "unit": authored}
    router = _StatePageRouter([record], profile)
    assert design._generate_authored_chunk(
        router, "Track the state of a world object.", page=_variable_unit_page(),
        record_counts={"variables": 1},
        on_additional_call=lambda: pytest.fail("a valid unit must not retry"),
    ) == {"variables": [{**record, "unit": canonical}]}
    assert len(router.requests) == 1
    payload = router.requests[0][2]
    if profile == MUSE:
        assert payload["reasoning_effort"] == "low"
        assert "chat_template_kwargs" not in payload
    else:
        assert payload["chat_template_kwargs"]["reasoning_effort"] == "off"


@pytest.mark.parametrize("correction", ["ticks", "TBD"])
@pytest.mark.parametrize("profile", [MUSE, QWEN])
def test_unauthored_unit_corrects_only_one_field_or_fails(correction, profile):
    records = [{"type": "boolean", "owner": "world", "unit": "flag"},
               {"type": "long", "owner": "server", "unit": "TODO"}]
    router = _StatePageRouter([*records, {"unit": correction}], profile)
    costs = []

    def generate():
        return design._generate_authored_chunk(
            router, "Track a switch and its elapsed ticks.", page=_variable_unit_page(),
            record_counts={"variables": 2}, on_additional_call=lambda: costs.append(1),
        )

    if correction == "TBD":
        with pytest.raises(ValueError, match=r"variables\[1\]\.unit: unauthored"):
            generate()
    else:
        assert generate() == {"variables": [records[0], {**records[1], "unit": correction}]}

    assert [fields for fields, _, _ in router.requests] == [
        ("type", "owner", "unit"), ("type", "owner", "unit"), ("unit",),
    ]
    assert costs == [1]
    _, messages, payload = router.requests[-1]
    if profile == MUSE:
        assert payload["reasoning_effort"] == "low"
        assert "chat_template_kwargs" not in payload
        assert "reasoning_budget_tokens" not in payload
    else:
        assert payload["chat_template_kwargs"]["reasoning_effort"] == "xhigh"
        assert payload["reasoning_budget_tokens"] == 4096
    assert '"owner": "server", "type": "long"' in messages[-1]["content"]


def test_single_state_field_recovers_peg_failure_without_dropping_semantic_gate(
    monkeypatch,
) -> None:
    schemas = []
    costs = []

    def generate(_router, _role, _messages, **kwargs):
        schemas.append(kwargs["response_schema"])
        if len(schemas) == 1:
            raise _exhausted()
        return {"label": "planet_ore"}

    monkeypatch.setattr(state, "generate_fixed_template_value", generate)
    output = state.author_state_semantic_page(
        None, "Add a planet ore type",
        concern="resources", fields=("label",), count=1,
        item_schema={"properties": {
            "label": {"type": "string", "maxLength": 32, "pattern": "^[a-z_]+$"},
        }},
        on_additional_call=lambda: costs.append(1),
    )
    assert output == {"resources": [{"label": "planet_ore"}]}
    assert "pattern" in schemas[0]["properties"]["label"]
    assert "pattern" not in schemas[1]["properties"]["label"]
    assert costs == [1]


def test_scalar_recovery_does_not_accept_invalid_meaning(monkeypatch) -> None:
    calls = []

    def generate(_router, _role, _messages, **kwargs):
        calls.append(kwargs["response_schema"])
        if len(calls) == 1:
            raise _exhausted()
        return {"label": "{invalid}"}

    monkeypatch.setattr(state, "generate_fixed_template_value", generate)
    with pytest.raises(ValueError, match="STATE_SEMANTIC_FIELD_INVALID"):
        state.author_state_semantic_page(
            None, "Add a planet ore type",
            concern="resources", fields=("label",), count=1,
            item_schema={"properties": {
                "label": {"type": "string", "maxLength": 32, "pattern": "^[a-z_]+$"},
            }},
        )
    assert len(calls) == 2


def test_multi_field_output_exhaustion_splits_only_failed_row(monkeypatch) -> None:
    calls = []
    additional = []

    def generate(_router, _role, _messages, **kwargs):
        fields = tuple(kwargs["response_schema"]["required"])
        calls.append(fields)
        if fields == ("type", "label"):
            raise _exhausted()
        return {"type": "number"} if fields == ("type",) else {"label": "ship_power"}

    monkeypatch.setattr(state, "generate_fixed_template_value", generate)
    output = state.author_state_semantic_page(
        None, "Add ship power",
        concern="resources", fields=("type", "label"), count=1,
        item_schema={"properties": {
            "type": {"type": "string", "enum": ["number", "boolean"]},
            "label": {"type": "string", "maxLength": 32},
        }},
        on_additional_call=lambda: additional.append(1),
    )
    assert output == {"resources": [{"type": "number", "label": "ship_power"}]}
    assert calls == [("type", "label"), ("type",), ("label",)]
    assert additional == [1, 1]


def test_unsplittable_second_exhaustion_is_not_silenced(monkeypatch) -> None:
    calls = []

    def generate(_router, _role, _messages, **kwargs):
        calls.append(kwargs["response_schema"])
        raise _exhausted()

    monkeypatch.setattr(state, "generate_fixed_template_value", generate)
    with pytest.raises(LlamaCompletionBoundaryError):
        state.author_state_semantic_page(
            None, "Build a spaceship",
            concern="resources", fields=("label",), count=1,
            item_schema={"properties": {
                "label": {"type": "string", "maxLength": 32},
            }},
        )
    assert len(calls) == 2


def test_scalar_fallback_consumes_budget_before_second_call(monkeypatch) -> None:
    calls = []

    def generate(_router, _role, _messages, **kwargs):
        calls.append(kwargs["response_schema"])
        raise _exhausted()

    def budget_denied():
        raise RuntimeError("budget exceeded")

    monkeypatch.setattr(state, "generate_fixed_template_value", generate)
    with pytest.raises(RuntimeError, match="budget exceeded"):
        state.author_state_semantic_page(
            None, "Build a spaceship",
            concern="resources", fields=("label",), count=1,
            item_schema={"properties": {
                "label": {"type": "string", "maxLength": 32},
            }},
            on_additional_call=budget_denied,
        )
    assert len(calls) == 1


def test_numeric_state_default_recovers_without_accepting_text(monkeypatch) -> None:
    """The exact logged 814-token failure can occur on a 128-char default."""
    schemas = []

    def generate(_router, _role, _messages, **kwargs):
        schemas.append(kwargs["response_schema"])
        if len(schemas) == 1:
            raise _exhausted()
        return {"default": "100"}

    monkeypatch.setattr(state, "generate_fixed_template_value", generate)
    output = state.author_state_semantic_page(
        None, "Ship power starts at 100",
        concern="variables", fields=("default",), count=1,
        item_schema={"properties": {
            "default": {
                "type": "string", "maxLength": 128,
                "pattern": r"^[^{}\\[\\]]*$",
            },
        }},
        existing_rows=({"type": "number", "name": "ship_power"},),
    )
    assert output == {"variables": [{"default": "100"}]}
    assert "pattern" in schemas[0]["properties"]["default"]
    assert "pattern" not in schemas[1]["properties"]["default"]

