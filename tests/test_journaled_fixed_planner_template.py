"""The fixed planner transport must work inside any source journal, not just packets."""

import pytest

from minecraft_mod_ai.construction_journal import JournaledConstructionRouter
from minecraft_mod_ai.fixed_template_generation import (
    generate_fixed_template_value, generate_fixed_planner_value,
)

SPEC = {"target_path": "src/main/java/example/Feature.java"}
CONTEXT = {"target": {"loader": "fabric", "minecraft": "26.2"},
           "prerequisite_hashes": {}}
MESSAGES = ({"role": "user", "content": "Select the owned behavior."},)
SCHEMA = {"type": "object", "properties": {"choice": {"type": "string",
          "enum": ["accepted", "rejected"]}}, "required": ["choice"],
          "additionalProperties": False}


class Backend:
    def __init__(self, raw):
        self.raw = raw
        self.calls = []

    def generate_text(self, role, messages, **kwargs):
        assert role == "planner"
        assert kwargs["response_format"] == "json"
        assert kwargs["enable_tools"] is False
        assert kwargs["force_non_thinking"] is True
        self.calls.append(kwargs)
        return self.raw


def journal(backend, path):
    return JournaledConstructionRouter(backend, path, SPEC, CONTEXT)


def generate(router, schema=SCHEMA, **kwargs):
    if kwargs:
        return generate_fixed_planner_value(router, MESSAGES, response_schema=schema, **kwargs)
    return generate_fixed_template_value(router, "planner", MESSAGES,
        response_schema=schema, enable_tools=False)


@pytest.mark.parametrize("schema,raw,expected", [
    (SCHEMA, '{"choice":"accepted"}', {"choice": "accepted"}),
    ({"type": "string", "enum": ["accepted", "rejected"]}, '"accepted"', "accepted"),
])
def test_fixed_planner_data_replays_without_raw_source_route(tmp_path, schema, raw, expected):
    backend = Backend(raw)
    first = journal(backend, tmp_path)
    assert not hasattr(first, "generate_text")
    assert generate(first, schema) == expected
    assert len(backend.calls) == len(first.rows) == 1
    second = Backend("must not infer")
    assert generate(journal(second, tmp_path), schema) == expected
    assert not second.calls


@pytest.mark.parametrize("raw", [
    '{"choice":"invented"}',
    '{"choice":"accepted","extra":true}',
])
def test_invalid_fixed_planner_data_is_not_journaled(tmp_path, raw):
    first = journal(Backend(raw), tmp_path)
    with pytest.raises(Exception):
        generate(first)
    assert first.rows == []
    assert generate(journal(Backend('{"choice":"accepted"}'), tmp_path)) == {"choice": "accepted"}


def test_fixed_planner_semantic_validation_precedes_publication_and_replay(tmp_path):
    def require_owned(value):
        if value["choice"] != "accepted":
            raise ValueError("not owned")
    bad = journal(Backend('{"choice":"rejected"}'), tmp_path)
    with pytest.raises(ValueError, match="not owned"):
        generate(bad, validate_planner_value=require_owned)
    assert bad.rows == []
    good = journal(Backend('{"choice":"accepted"}'), tmp_path)
    assert generate(good, validate_planner_value=require_owned) == {"choice": "accepted"}
    assert len(good.rows) == 1

    def changed_contract(value):
        raise ValueError("new semantic rejection")
    replay = journal(Backend("must not infer"), tmp_path)
    with pytest.raises(ValueError, match="new semantic rejection"):
        generate(replay, validate_planner_value=changed_contract)
    assert replay.position == 0
