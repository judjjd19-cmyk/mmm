import json
import pytest
from minecraft_mod_ai.fixed_template_generation import generate_fixed_planner_value
from minecraft_mod_ai.structured_output import StructuredOutputValidationError
from minecraft_mod_ai.construction_journal import JournaledConstructionRouter

MESSAGES = (
    {"role": "user", "content": "Return the required distinct source entries."},
)
ROW = {
    "type": "object",
    "properties": {
        "id": {"type": "string", "enum": ["A", "B"]},
        "quantity": {"type": "integer", "enum": [1, 2]},
    },
    "required": ["id", "quantity"],
    "additionalProperties": False,
}


def schema(min_items=1, unique=True):
    return {
        "type": "object",
        "properties": {
            "units": {
                "type": "array",
                "items": ROW,
                "minItems": min_items,
                "maxItems": 4,
                "uniqueItems": unique,
            }
        },
        "required": ["units"],
        "additionalProperties": False,
    }


A = {"id": "A", "quantity": 1}
B = {"id": "B", "quantity": 1}
C = {"id": "A", "quantity": 2}


class Backend:
    def __init__(self, *rows):
        self.rows = list(rows)
        self.calls = []

    def generate_text(self, role, messages, **kw):
        self.calls.append((role, messages, kw))
        value = self.rows.pop(0)
        if isinstance(value, Exception):
            raise value
        return json.dumps({"units": value})


def run(b, s=None, **kw):
    return generate_fixed_planner_value(
        b, MESSAGES, response_schema=s or schema(), **kw
    )


def test_repair_before_dedup():
    b = Backend([A, A, A, A], [A, B])
    assert run(b) == {"units": [A, B]}
    assert len(b.calls) == 2
    assert b.calls[0][2] == b.calls[1][2]
    assert b.calls[1][1][: len(MESSAGES)] == MESSAGES
    assert all(c[2]["enable_tools"] is False for c in b.calls)


def test_persistent_duplicates_preserve_order_and_diagnostics(capsys):
    b = Backend([A, A, A, A], [B, A, B, A])
    assert run(b) == {"units": [B, A]}
    assert len(b.calls) == 2
    assert "duplicate" in capsys.readouterr().out.lower()


def test_legitimate_multiplicity_untouched():
    b = Backend([A, A])
    assert run(b, schema(unique=False)) == {"units": [A, A]}
    assert len(b.calls) == 1


def test_conflicts_not_deduped():
    b = Backend([A, A, A, A], [A, C, A])
    assert run(b) == {"units": [A, C]}


def test_invalid_minimum_never_passes():
    b = Backend([A, A], [A, A])
    with pytest.raises(StructuredOutputValidationError):
        run(b, schema(min_items=2))
    assert len(b.calls) == 2


def test_invalid_survivor_never_passes():
    b = Backend([A, A], [A, A, {"id": "bad", "quantity": 1}])
    with pytest.raises(StructuredOutputValidationError):
        run(b)


def test_semantics_repaired_once():
    def validator(v):
        if v["units"] != [B]:
            raise ValueError("SOURCE_NOT_OWNED")

    b = Backend([A], [B])
    assert run(b, validate_planner_value=validator) == {"units": [B]}
    b = Backend([A, A], [A, A])
    with pytest.raises(ValueError, match="SOURCE_NOT_OWNED") as error:
        run(b, validate_planner_value=validator)
    assert error.value.repair_attempts == 1


def test_journal_only_accepted_and_no_replay(tmp_path):
    spec = {"target_path": "src/main/java/example/Feature.java"}
    ctx = {
        "target": {"loader": "fabric", "minecraft": "26.2"},
        "prerequisite_hashes": {},
    }
    b = Backend([A, A], [A, A])
    j = JournaledConstructionRouter(b, tmp_path, spec, ctx)
    assert run(j) == {"units": [A]}
    assert len(j.rows) == 1 and len(b.calls) == 2
    b2 = Backend()
    assert run(JournaledConstructionRouter(b2, tmp_path, spec, ctx)) == {"units": [A]}
    assert not b2.calls


@pytest.mark.parametrize(
    "profile_name", ["Muse-Glimmer-1.5-30B-Nagi-v2", "Qwen4-35B-A3B-KLX-IQ1_S"]
)
def test_real_router_logical_uniqueness_and_family_budget(monkeypatch, profile_name):
    from test_structured_planner_repetition_recovery import Router
    from minecraft_mod_ai import llama_exact_context
    from minecraft_mod_ai.model_adapters import llama_cpp_adapter as llama

    router = Router(profile_name)
    requests = []
    monkeypatch.setattr(router.adapter, "_server_url", lambda _: "http://test/v1")
    monkeypatch.setattr(
        llama_exact_context,
        "live_context_accounting",
        lambda *_: llama_exact_context.LiveContextAccounting(1000, 32768),
    )
    monkeypatch.setattr(
        "minecraft_mod_ai.llama_stream_efficiency_contract._report_server_connection",
        lambda _: None,
    )
    monkeypatch.delenv("MMM_GENERATION_MAX_TOKENS", raising=False)

    def complete(_url, payload):
        requests.append(payload)
        return {
            "content": json.dumps(
                {"units": [A, A, A, A] if len(requests) == 1 else [A, B]}
            ),
            "reasoning_content": "",
        }

    monkeypatch.setattr(llama, "_completion_message", complete)
    assert run(router) == {"units": [A, B]}
    assert len(requests) == 2
    first, retry = requests
    assert first["messages"] == retry["messages"][:-1]
    for key in (
        "response_format",
        "json_schema",
        "max_tokens",
        "reasoning_effort",
        "chat_template_kwargs",
        "temperature",
        "top_p",
        "repeat_penalty",
    ):
        assert first.get(key) == retry.get(key)
    assert not first.get("tools") and not retry.get("tools")
    assert "uniqueItems" not in json.dumps(first.get("response_format"))


@pytest.mark.parametrize(
    "profile_name", ["Muse-Glimmer-1.5-30B-Nagi-v2", "Qwen4-35B-A3B-KLX-IQ1_S"]
)
@pytest.mark.parametrize(
    "repair_rows,expected", [([A, B], [A, B]), ([B, A, A, B], [B, A])]
)
def test_direct_structured_data_uses_same_policy(
    monkeypatch, profile_name, repair_rows, expected
):
    from test_structured_planner_repetition_recovery import Router

    router = Router(profile_name)
    requests = []

    def complete(request):
        requests.append(request)
        return json.dumps(
            {"units": [A, A, A, A] if len(requests) == 1 else repair_rows}
        )

    monkeypatch.setattr(router.adapter, "generate", complete)
    assert router.generate_structured_data(
        "planner", MESSAGES, data_name="test_data", parameters=schema()
    ) == {"units": expected}
    a, b = requests
    assert a.messages == b.messages[:-1]
    assert (
        a.metadata == b.metadata
        and a.response_schema == b.response_schema
        and not a.tools
        and not b.tools
    )


def test_direct_structured_data_preserves_duplicates_when_legal_and_never_replays_java(
    monkeypatch,
):
    from test_structured_planner_repetition_recovery import Router, MUSE

    router = Router(MUSE)
    requests = []

    def complete(request):
        requests.append(request)
        return json.dumps({"units": [A, A]})

    monkeypatch.setattr(router.adapter, "generate", complete)
    assert router.generate_structured_data(
        "planner", MESSAGES, data_name="test_data", parameters=schema(unique=False)
    ) == {"units": [A, A]}
    assert len(requests) == 1
    native_schema = schema(min_items=3, unique=False)
    native_schema["properties"]["units"].pop("uniqueItems")
    with pytest.raises(StructuredOutputValidationError):
        router.generate_structured_data(
            "planner",
            MESSAGES,
            data_name="test_data",
            parameters=native_schema,
            java_source_frame={"kind": "field"},
        )
    assert len(requests) == 2


def test_direct_structured_data_invalid_survivor_fails_closed(monkeypatch):
    from test_structured_planner_repetition_recovery import Router, MUSE

    router = Router(MUSE)
    requests = []

    def complete(request):
        requests.append(request)
        return json.dumps(
            {
                "units": [A, A]
                if len(requests) == 1
                else [A, A, {"id": "invented", "quantity": 1}]
            }
        )

    monkeypatch.setattr(router.adapter, "generate", complete)
    with pytest.raises(StructuredOutputValidationError):
        router.generate_structured_data(
            "planner", MESSAGES, data_name="test_data", parameters=schema()
        )
    assert len(requests) == 2
