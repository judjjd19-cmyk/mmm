"""Malformed terminal pages cannot silently drop independent occurrences."""
import json

import pytest

from minecraft_mod_ai.construction_planner import author_behavior_requirements


def _page(status, intent='', quote='', trigger='', effects='', reads=(), writes=()):
    return dict(status=status, intent=intent, source_quote=quote, trigger=trigger,
                effects=effects, state_reads=list(reads), state_writes=list(writes))


def _scope():
    source = 'Place a device and process material on each clock transition.'
    return {'requested_prompt': source, 'requirements': [
        {'requirement_id': 'r1', 'statement': source,
         'source_span': {'start': 0, 'end': len(source), 'text': source}}]}


class Router:
    def __init__(self, pages):
        self.pages = iter(pages)
        self.requests = []

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        self.requests.append(json.loads(messages[-1]['content']))
        return next(self.pages)


def test_incomplete_terminal_cannot_replace_clock_occurrence():
    scope = _scope()
    source = scope['requested_prompt']
    invalid = _page('complete', writes=['block.progress'])
    router = Router([_page('behavior', 'Place', source, 'Block placement', 'Initialize progress'),
                     invalid,
                     _page('behavior', 'Advance', source, 'On each clock transition',
                           'Advance progress', ['block.progress'], ['block.progress']),
                     _page('complete')])
    rows = author_behavior_requirements(scope, router, require_complete=True)
    assert [r.intent for r in rows] == ['Place', 'Advance']
    assert rows[1].state_writes == ('block.progress',)
    assert router.requests[2]['invalid_terminal'] == invalid
    assert router.requests[2]['source_text'] == source
    assert len(router.requests[2]['previous_behaviors']) == 1


@pytest.mark.parametrize('field,value', [('source_quote', 'Place'), ('intent', 'More work'),
                                        ('trigger', 'On tick'), ('effects', 'Advance'),
                                        ('state_reads', ['block.progress']), ('state_writes', ['block.progress'])])
def test_repeated_nonempty_terminal_fails_even_after_full_character_coverage(field, value):
    scope = _scope()
    malformed = {**_page('complete'), field: value}
    router = Router([_page('behavior', 'Place', scope['requested_prompt'], 'Place', 'Initialize'),
                     malformed, malformed])
    with pytest.raises(ValueError, match='CONSTRUCTION_BEHAVIOR_COMPLETION_INVALID'):
        author_behavior_requirements(scope, router)


def test_llama_wire_discriminates_action_and_clean_completion():
    from jsonschema import Draft202012Validator
    from minecraft_mod_ai.construction_planner import _BEHAVIOR_SCHEMA
    from minecraft_mod_ai.llama_server_hardware_policy import _server_payload
    from minecraft_mod_ai.model_adapters.base import AdapterConfig, GenerationRequest
    from minecraft_mod_ai.model_adapters.llama_cpp_adapter import LlamaCppAdapter
    from minecraft_mod_ai.model_output_atomicity_contract import (
        assert_atomic_model_schema, effective_model_transport_schema,
    )

    assert_atomic_model_schema(_BEHAVIOR_SCHEMA, surface="construction_behavior_next")
    adapter = LlamaCppAdapter(AdapterConfig(role="planner", adapter="llama_cpp", model_id="local"))
    request = GenerationRequest(messages=({"role": "user", "content": "Choose next behavior."},),
                                response_format="json", response_schema=_BEHAVIOR_SCHEMA)
    wire = _server_payload(adapter, request)["json_schema"]
    assert wire == effective_model_transport_schema(_BEHAVIOR_SCHEMA)
    action = _page("behavior", "Place", "Place a device", "Player action", "Initialize", writes=["block.progress"])
    terminal = {"status": "complete"}
    explanation = _page("complete", "No further independent behavior", "Place a device",
                        "Not applicable", "No additional effect")
    for schema in (_BEHAVIOR_SCHEMA, wire):
        validator = Draft202012Validator(schema)
        validator.validate(action)
        validator.validate(terminal)
        assert not validator.is_valid(explanation)
        assert not validator.is_valid({"status": "behavior"})
        for key in action.keys() - {"status"}:
            assert not validator.is_valid({**terminal, key: action[key]})
            assert not validator.is_valid({k: v for k, v in action.items() if k != key})


def test_clean_terminal_preserves_uncovered_source_and_replays_without_inference(tmp_path):
    from minecraft_mod_ai.construction_journal import JournaledConstructionRouter

    scope = _scope()
    pages = [_page("behavior", "Place", "Place a device", "Placement", "Initialize"),
             {"status": "complete"}]
    spec = {"target_path": "src/main/java/example/Device.java", "language": "java"}
    context = {"target": {"minecraft": "26.2", "loader": "fabric"},
               "prerequisite_hashes": {}, "authoring_contract": {}}
    first = JournaledConstructionRouter(Router(pages), tmp_path, spec, context)
    rows = author_behavior_requirements(scope, first, require_complete=True)
    assert [r.source_status for r in rows] == ["grounded", "source_preserved_unresolved"]
    assert "process material" in rows[1].source_quote
    assert json.loads(first.rows[-1]["response_json"]) == {"status": "complete"}
    replay = JournaledConstructionRouter(Router([]), tmp_path, spec, context)
    assert author_behavior_requirements(scope, replay, require_complete=True) == rows


def test_legacy_empty_placeholders_are_accepted_only_when_all_are_empty():
    scope = _scope()
    row = _page("behavior", "Place", scope["requested_prompt"], "Place", "Initialize")
    assert author_behavior_requirements(scope, Router([row, _page("complete")])) == (
        author_behavior_requirements(scope, Router([row, {"status": "complete"}])))
