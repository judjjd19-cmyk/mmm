"""Owner selection, actual artifact dependencies and per-instance runtime ABI."""
import hashlib
import json
from dataclasses import replace

import pytest

from minecraft_mod_ai.artifact_expansion import expand_facts_to_jobs
from minecraft_mod_ai.authored_plan import AuthoredPlan
from minecraft_mod_ai.block_entity_owner_binding import resolve_block_entity_host_sets
from minecraft_mod_ai.authored_feature_implementation import route_content_runtime_owners
from minecraft_mod_ai.block_instance_sampling_plan import (
    BINDING, KEY, bind_sampling_plan, bind_feature_sampling_contracts, checked_sampling_plan,
    sampling_entity_id,
)
from minecraft_mod_ai.block_instance_sampling_runtime import materialized_sampling_events
from minecraft_mod_ai.block_instance_tick_abi import PARAMETERS, is_block_instance_tick
from minecraft_mod_ai.complete_spec import ProductionModule
from minecraft_mod_ai.feature_registration_proof import _registered_event_catalog, _eligible_events
from minecraft_mod_ai.host_block_entity_shell import basic_block_entity_candidate_contract
from minecraft_mod_ai.host_tick_activation import select_sampled_activation
from minecraft_mod_ai.host_timed_block_operation import materialized_timer_owners
from minecraft_mod_ai.host_version_catalog import host_target
from minecraft_mod_ai.implementation_fact import ImplementationFact, FactType
from minecraft_mod_ai.sampled_value_transition import activation_options


class Select:
    def __init__(self, block):
        self.block = block
        self.calls = 0

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        self.calls += 1
        assert self.block in parameters['properties']['block']['enum']
        return {'block': self.block}


def fixture(block='relay', state='phase'):
    row = dict(behavior_id='work', requirement_id='r', intent='advance local state',
               trigger='Each calendar boundary', source_quote='advance each calendar boundary',
               effects='advance local state', state_reads=[state], state_writes=[state])
    modules = (ProductionModule(block, 'block', {}),)
    facts = (ImplementationFact(block + '.exists', FactType.BLOCK_EXISTS, block, parent_requirement='r'),)
    plan = AuthoredPlan('original', 'design', structured_sections={'state_model': {'specification': {
        'variables': [{'name': state, 'owner': 'block'}]}}}, content_design={
            'modules': [{'module_id': block, 'kind': 'block'}],
            '_implementation_facts': [fact.to_dict() for fact in facts],
            '_content_entities': [{'entity_id': block, 'kind': 'block', 'requirement_refs': ['r']}],
        }, request_scope={'behavior_requirements': [row], 'source_ui_behavior_plan': {
            'occurrence': {'behavior_id': 'work', 'occurrence': {'family': 'sampled_world_clock'}}}})
    return plan, modules, facts, row


def materialize(tmp_path, spec):
    path = tmp_path / spec['target_path']
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(spec['render_mold'].encode("utf-8"))
    return path, {'project_root': str(tmp_path), 'target': {'minecraft_version': '26.2'},
                  'host_verified_prerequisite_api': [{'authority': 'materialized_prerequisite_declarations',
                    'path': spec['target_path'], 'source_sha256': hashlib.sha256(path.read_bytes()).hexdigest()}]}


@pytest.mark.parametrize('block,state', [('relay', 'phase'), ('obelisk', 'charge')])
def test_approved_block_producer_is_materialized_without_extra_block(tmp_path, block, state):
    plan, modules, facts, row = fixture(block, state)
    router = Select(block)
    plan = bind_sampling_plan(router, plan, '26.2')
    assert bind_sampling_plan(router, plan, '26.2') == plan and router.calls == 1
    modules, facts = route_content_runtime_owners(plan, modules, facts, lambda p, m, f: (m, f))
    assert resolve_block_entity_host_sets(facts) == {sampling_entity_id(block): (block,)}
    assert [f.subject for f in facts if f.fact_type == FactType.BLOCK_EXISTS] == [block]
    jobs = expand_facts_to_jobs(facts, mod_id='testmod', package_name='example.testmod',
                                version_context=host_target('26.2').version_context)
    registry = next(j for j in jobs if j.template_id == 'fabric/block/register_basic')
    assert registry.deterministic_inputs['bound_block_factory'].endswith('.createBoundBlock')
    owner = next(j for j in jobs if j.canonical_leaf == 'minecraft/block_entity/registry')
    spec = owner.deterministic_inputs['_canonical_inputs']['block_entity_registry_input']
    path, ctx = materialize(tmp_path, spec)
    bindings = {'mod_id': 'testmod'}
    bind_feature_sampling_contracts(plan, bindings, ['r'])
    event, = materialized_sampling_events(bindings, [row], materialized_timer_owners(ctx)).values()
    assert is_block_instance_tick(event) and event['block_id'] == 'testmod:' + block
    assert event['parameters'] == PARAMETERS
    assert 'getBlockEntity(pos) != entity' in spec['render_mold']
    assert 'INSTANCE_TICK.invoker().tick(entity, serverLevel, pos, actual)' in spec['render_mold']
    path.write_text(path.read_text().replace('getBlockEntity(pos) != entity', 'getBlockEntity(pos) == entity'))
    ctx['host_verified_prerequisite_api'][0]['source_sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match='MATERIALIZED_OWNER_REQUIRED'):
        materialized_sampling_events(bindings, [row], materialized_timer_owners(ctx))


@pytest.mark.parametrize('family', ['physical_interaction', 'ui_action', None])
def test_non_sampled_occurrence_never_gets_backend(family):
    plan, _, _, _ = fixture()
    scope = plan.request_scope
    scope['source_ui_behavior_plan']['occurrence']['occurrence']['family'] = family
    router = Select('relay')
    result = bind_sampling_plan(router, replace(plan, request_scope=scope), '26.2')
    assert KEY not in result.request_scope and router.calls == 0


def test_declined_or_unreviewed_owner_does_not_create_content():
    plan, modules, facts, _ = fixture()
    router = Select('SOURCE_REQUIRED')
    assert bind_sampling_plan(router, plan, '1.21.1') == plan and router.calls == 0
    plan = bind_sampling_plan(router, plan, '26.2')
    assert checked_sampling_plan(plan) == {}
    assert route_content_runtime_owners(plan, modules, facts, lambda p, m, f: (m, f)) == (modules, facts)


def test_saved_selection_cannot_survive_changed_behavior_or_content():
    plan, _, _, _ = fixture()
    plan = bind_sampling_plan(Select('relay'), plan, '26.2')
    scope = plan.to_dict()['request_scope']
    scope['behavior_requirements'][0]['effects'] = 'other effect'
    with pytest.raises(ValueError, match='BEHAVIOR_DRIFT'):
        checked_sampling_plan(replace(plan, request_scope=scope))
    design = plan.to_dict()['content_design']
    design['_content_entities'][0]['requirement_refs'] = ['other']
    with pytest.raises(ValueError, match='CONTENT_OWNER_DRIFT'):
        checked_sampling_plan(replace(plan, content_design=design))


def test_shared_type_uses_distinct_fields_and_instance_owned_history(tmp_path):
    plan, _, _, row = fixture('a')
    selected = bind_sampling_plan(Select('a'), plan, '26.2')
    bindings = {'mod_id': 'testmod', BINDING: json.dumps(selected.request_scope[KEY])}
    spec = basic_block_entity_candidate_contract(package_name='example.testmod', class_name='Registry',
        mod_id='testmod', subject='storage', minecraft_version='26.2',
        bound_block_subjects=('a', 'b'))
    _, ctx = materialize(tmp_path, {**spec, 'target_path': 'src/main/java/example/testmod/Registry.java'})
    event, = materialized_sampling_events(bindings, [row], materialized_timer_owners(ctx)).values()
    assert event['event_field'] == 'INSTANCE_TICK_0'
    assert 'INSTANCE_TICK_1.invoker().tick(entity, serverLevel, pos, actual)' in spec['render_mold']
    values = [{'name': 'currentDay', 'type': 'long'}]
    modes = activation_options(event, values)
    assert modes['value_transition_0']['owner_type'] == PARAMETERS[0]
    assert activation_options({**event, 'provenance': 'unverified'}, values) == {}
    class Activation:
        def generate_structured_data(self, *args, **kwargs):
            return {'activation': 'value_transition_0'}
    assert select_sampled_activation(Activation(), row, event, values) == 'value_transition_0'
    another = {**event, 'behavior_id': 'other'}
    available, sampled = _registered_event_catalog([], [event, another])
    assert _eligible_events('work', '', available, sampled) == [event]
    assert _eligible_events('other', '', available, sampled) == [another]
    assert _eligible_events('unowned', '', available, sampled) == []
    with pytest.raises(ValueError, match='OWNER_DRIFT'):
        _eligible_events('work', 'other#EVENT', available, sampled)
