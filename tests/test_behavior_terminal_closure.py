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
