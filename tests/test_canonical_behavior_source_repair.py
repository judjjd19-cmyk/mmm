"""Canonical owner provenance and isolated recovery of rejected behavior plans."""
from copy import deepcopy
import json

import pytest

from minecraft_mod_ai.construction_planner import (
    author_behavior_requirements, bind_behavior_scope, plan_construction_tasks,
)
from minecraft_mod_ai.construction_task import BehaviorRequirement


def _scope():
    source = '\uad11\ubb3c\uc744 \uce90\uace0 \uc81c\ub828\ud55c\ub2e4.'
    fragment = '\uc81c\ub828\ud55c\ub2e4'
    start = source.index(fragment)
    return {
        'schema_version': 'mmm/request-scope-v1', 'requested_prompt': source,
        'requirements': [
            {'requirement_id': 'mine', 'statement': 'Mine ore',
             'source_span': {'text': source, 'start': 0, 'end': len(source)}},
            {'requirement_id': 'refine', 'statement': 'Refine ore into metal',
             'source_span': {'text': fragment, 'start': start, 'end': start + len(fragment)}},
        ],
        'approved_worksheet_occurrences': {'refine': [
            {'concern': 'state_model.transitions', 'record': {'trigger': 'Confirm refining'}},
            {'concern': 'behavior_contract.outputs', 'record': {'side_effect': 'Consume ore and produce metal'}},
        ]},
    }


def _page(quote='Refine ore into metal', *, status='behavior', intent='Refine material'):
    return {'status': status, 'source_quote': quote, 'intent': intent,
            'trigger': 'Confirm refining', 'effects': 'Consume ore and produce metal',
            'state_reads': ['block.ore_count'], 'state_writes': ['block.metal_count']}


def _complete():
    return {**_page('', status='complete', intent=''), 'trigger': '', 'effects': '',
            'state_reads': [], 'state_writes': []}


class Router:
    def __init__(self, rows):
        self.rows = iter(rows)
        self.calls = []

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        assert role == 'planner'
        if data_name == 'construction_source_remainder_disposition':
            return {'decision': 'SOURCE_REQUIRED'}
        assert data_name == 'construction_behavior_next'
        self.calls.append(json.loads(messages[-1]['content']))
        return next(self.rows)


def _saved_scope():
    scope = _scope()
    source = scope['requested_prompt']
    fragment = scope['requirements'][1]['source_span']['text']
    scope['behavior_requirements'] = [
        BehaviorRequirement('mine-real', 'mine', 'Mine ore', source, 'Break ore', 'Drop ore').to_dict(),
        BehaviorRequirement('raw-refine', 'refine', fragment, fragment, '', fragment,
                            source_status='source_preserved_unresolved').to_dict(),
        BehaviorRequirement('source_native.preview', 'refine', 'Preview recipe', fragment,
                            'Open station', 'Display ingredients only').to_dict(),
    ]
    return scope


@pytest.mark.parametrize('quote', ['Refine ore into metal', 'Refine  ore into metal'])
def test_exact_approved_statement_maps_to_original_interval(quote):
    scope = _scope()
    scope['requirements'] = scope['requirements'][1:]
    router = Router([_page(quote), _complete()])
    row, = author_behavior_requirements(scope, router)
    assert row.source_status == 'grounded'
    assert row.source_quote == scope['requirements'][0]['source_span']['text']
    assert row.state_writes == ('block.metal_count',)
    assert len(router.calls) == 2


@pytest.mark.parametrize('quote,drift', [('Refine ore', False), ('Mine ore', False),
                                       ('Refine ore into gold', False), ('Refine ore into metal', True)])
def test_unowned_or_drifted_statement_remains_unresolved(quote, drift):
    scope = _scope()
    scope['requirements'] = scope['requirements'][1:]
    if drift:
        scope['requested_prompt'] = 'X' + scope['requested_prompt']
    row, = author_behavior_requirements(scope, Router([_page(quote)]))
    assert row.source_status == 'source_preserved_unresolved'


def test_saved_whole_envelope_reauthored_without_regenerating_other_owners(monkeypatch):
    monkeypatch.delenv('MMM_COLAB_SETUP_RECEIPT', raising=False)
    monkeypatch.delenv('MMM_CONSTRUCTION_BEHAVIOR_CACHE_ROOT', raising=False)
    original = _saved_scope()
    router = Router([_page(), _complete()])
    repaired = bind_behavior_scope(original, router)
    assert [call['requirement_id'] for call in router.calls] == ['refine', 'refine']
    assert router.calls[0]['previous_behaviors'][0]['intent'] == 'Preview recipe'
    rows = repaired['behavior_requirements']
    assert len(rows) == 3
    assert rows[:2] == [original['behavior_requirements'][0], original['behavior_requirements'][2]]
    assert all(row['source_status'] == 'grounded' for row in rows)
    receipt = repaired['behavior_source_reauthoring']['raw-refine']
    assert receipt['source_behavior'] == original['behavior_requirements'][1]
    assert receipt['owner_behavior_ids'] == [rows[-1]['behavior_id']]
    assert len(plan_construction_tasks(repaired, (), {}, None)) == 6
    assert bind_behavior_scope(repaired, Router([])) == repaired
    drifted = deepcopy(repaired)
    drifted['behavior_requirements'].pop()
    with pytest.raises(ValueError, match='CONSTRUCTION_SOURCE_REVIEW_REQUIRED: raw-refine'):
        plan_construction_tasks(drifted, (), {}, None)
    assert original == _saved_scope()


@pytest.mark.parametrize('pages', [[_complete()], [_page('Invented anchor')],
                                  [_page(), _page('Invented anchor')],
                                  [_page(intent='Preview recipe')]])
def test_failed_reauthoring_keeps_original_obligation(monkeypatch, pages):
    monkeypatch.delenv('MMM_COLAB_SETUP_RECEIPT', raising=False)
    monkeypatch.delenv('MMM_CONSTRUCTION_BEHAVIOR_CACHE_ROOT', raising=False)
    scope = _saved_scope()
    result = bind_behavior_scope(scope, Router(pages))
    assert any(row['behavior_id'] == 'raw-refine' for row in result['behavior_requirements'])
    assert 'behavior_source_reauthoring' not in result
    with pytest.raises(ValueError, match='CONSTRUCTION_SOURCE_REVIEW_REQUIRED: raw-refine'):
        plan_construction_tasks(result, (), {}, None)
