import hashlib

import pytest

from minecraft_mod_ai.host_block_entity_shell import basic_block_entity_candidate_contract
from minecraft_mod_ai.host_timed_block_operation import (
    completion_duration, duration_ticks, materialized_timer_owners,
    plan_timed_operations, start_candidates, timed_callback, operation_instruction,
)


def behaviors():
    start = dict(behavior_id='start', requirement_id='machine',
                 trigger='Player uses the machine', effects='Start a 2-second timer.')
    done = dict(behavior_id='finish', requirement_id='machine',
                trigger='A 2-second timer on the MachineBlockEntity completes',
                effects='Deliver the saved item stack to the initiating player')
    return start, done


def mold(bound=True):
    return basic_block_entity_candidate_contract(
        package_name='org.example.machine', class_name='MachineRegistry',
        mod_id='machine', subject='machine_entity', minecraft_version='26.2',
        bound_block_subject='machine_block' if bound else None,
        bound_registry_owner='org.example.machine.BlockRegistry' if bound else None,
    )['render_mold']


def context(tmp_path):
    relative = 'src/main/java/org/example/machine/MachineRegistry.java'
    f = tmp_path / relative
    f.parent.mkdir(parents=True)
    f.write_text(mold())
    return {'project_root': str(tmp_path), 'target': {'minecraft_version': '26.2'},
            'host_verified_prerequisite_api': [{'authority': 'materialized_prerequisite_declarations',
                'path': relative, 'source_sha256': hashlib.sha256(f.read_bytes()).hexdigest()}]}


class Router:
    def __init__(self, choice=0):
        self.choice = choice
    def generate_structured_data(self, role, messages, *, data_name, parameters):
        assert role == 'planner'
        assert self.choice in parameters['properties']['choice']['enum']
        return {'choice': self.choice}


def test_duration_is_from_source_not_default():
    assert duration_ticks('2 seconds') == 40
    assert duration_ticks('7 ticks') == 7
    assert duration_ticks('2 seconds or 3 seconds') is None
    assert duration_ticks('0 seconds') is None
    start, done = behaviors()
    assert completion_duration(done) == 40
    assert completion_duration(start) is None
    assert completion_duration({**done, 'trigger': 'Player cooldown expires after 2 seconds'}) is None
    assert completion_duration({**done, 'event_binding': 'other'}) is None


def test_only_same_requirement_start():
    start, done = behaviors()
    assert start_candidates(done, [start, done], 40) == [start]
    assert not start_candidates(done, [{**start, 'requirement_id': 'different'}], 40)
    assert not start_candidates({**done, 'requirement_id': None}, [{**start, 'requirement_id': None}], 40)
    assert not start_candidates(done, [start], 60)


def test_exact_materialized_bound_mold(tmp_path):
    ctx = context(tmp_path)
    assert 'TIMED_OPERATION_FINISHED' not in mold(False)
    assert 'createTickerHelper(type, TYPE, GeneratedBlockEntity::tickInstance)' in mold()
    assert 'tickTimedOperation(level, pos, state, entity);' in mold()
    assert 'org.example.machine.MachineRegistry' in materialized_timer_owners(ctx)
    f = tmp_path / ctx['host_verified_prerequisite_api'][0]['path']
    f.write_text(f.read_text() + '\n// unauthorized edit\n')
    assert not materialized_timer_owners(ctx)
    ctx['host_verified_prerequisite_api'][0]['source_sha256'] = hashlib.sha256(f.read_bytes()).hexdigest()
    assert not materialized_timer_owners(ctx)


def test_actual_owner_start_and_callback(tmp_path):
    start, done = behaviors()
    ctx = context(tmp_path)
    plan = plan_timed_operations(Router(), [start, done], ctx, side='COMMON')['finish']
    assert plan['start'] == 'start'
    assert plan['ticks'] == 40
    assert plan['block_id'] == 'machine:machine_block'
    event = timed_callback(plan)
    assert event['event_id'] == 'org.example.machine.MachineRegistry#TIMED_OPERATION_FINISHED'
    assert event['return_type'] == 'boolean'
    assert 'net.minecraft.world.item.ItemStack' in event['parameters']
    assert '"finish", 40' in operation_instruction(plan, start=True)
    assert not plan_timed_operations(Router(), [start, done], ctx, side='CLIENT')
    with pytest.raises(ValueError, match='TIMED_OPERATION_OWNER_UNRESOLVED'):
        plan_timed_operations(Router(-1), [start, done], ctx, side='COMMON')
    with pytest.raises(ValueError, match='TIMED_OPERATION_START_OR_MATERIALIZED_OWNER_REQUIRED'):
        plan_timed_operations(Router(), [done], ctx, side='COMMON')


def test_dispatch_preserves_guard_and_transaction():
    from minecraft_mod_ai.host_callback_dispatch import render_callback_dispatch
    call = 'MachineRegistry.runTimedOperationStart(() -> this.applyBehaviorX(player))'
    body = render_callback_dispatch('matchesBehaviorX', 'applyBehaviorX', 'player',
        {'unhandled': 'false', 'handled': 'true'}, effect_call=call)
    assert body.index('matchesBehaviorX') < body.index(call)
    assert body.count('applyBehaviorX(') == 1
    assert 'if (!' + call + ')' in body


def test_timed_reservation_preflights_absolute_deadline_and_stale_owner():
    from minecraft_mod_ai.host_timed_block_operation import ENTITY_MEMBERS, REGISTRY_MEMBERS
    source = mold()
    assert "now > Long.MAX_VALUE - (long) ticks" in REGISTRY_MEMBERS
    assert "reservation.dueTick = now + (long) ticks;" in REGISTRY_MEMBERS
    assert "mmmDueTick = dueTick;" in ENTITY_MEMBERS
    assert "serverLevel.getGameTime() < entity.mmmDueTick" in ENTITY_MEMBERS
    ticker = source.index("private static void tickInstance(")
    assert source.index("serverLevel.getBlockEntity(pos) != entity", ticker) < source.index("tickTimedOperation(level, pos, state, entity);", ticker)
