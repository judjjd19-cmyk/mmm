"""One bounded typed node per inference; host graph/inventory never enter prompts."""
from __future__ import annotations
import json
from copy import deepcopy
from itertools import islice
from .java_operation_ir import ATTRIBUTES, REQUIRED, JavaOperations
from .fixed_template_generation import _validate_native_arguments
from .model_reasoning import repair_reasoning_scope
from .construction_state import (ConstructionState, STATE_INSTRUCTION, PAGE_SIZE,
                                 page_result, symbol_record)

from .token_budgeted_text import token_budgeted_text

TEXT = token_budgeted_text({"type": "string", "minLength": 0})
ID = token_budgeted_text()
_MISSING_SOURCE_EFFECT = 'CONSTRUCTION_TYPED_MEMBER_CONTRACT: JAVA_MEMBER_RECOVERY_EFFECT_REQUIRED'

def obj(properties, required=None):
    return {'type': 'object', 'properties': properties, 'required': list(properties) if required is None else required, 'additionalProperties': False}

def array(items, maximum=None):
    return {'type': 'array', 'items': items, **({'maxItems': maximum} if maximum is not None else {})}

def ask(router, name, payload, schema, instruction):
    from .model_concurrency import raise_if_model_execution_cancelled
    raise_if_model_execution_cancelled()
    state = payload.get('construction_state', {})
    selection = payload.get('selection_goal') or {}
    observation = payload.get('operation_observation') or {}
    # API browsing and choosing a different implementation strategy are
    # ordinary coding decisions, not a compiler-proven defect. Spending the
    # repair reasoning budget on every page repeated minutes of reasoning.
    repairing = bool(observation.get('status') == 'rejected')
    if name in {'construction_operation_next', 'construction_operation_bind'}:
        # Search selection remains cheap even when the graph is being repaired.
        repairing = False
    if state.get('phase') == 'operation_graph':
        from .construction_operation_context import focused_operation_payload
        payload = focused_operation_payload(payload)
    messages = [{'role': 'system', 'content': instruction}, {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)}]
    with repair_reasoning_scope(repairing):
        answer = router.generate_structured_data('coder', messages, data_name=name, parameters=schema)
    decision = _validate_native_arguments(answer, schema)
    raise_if_model_execution_cancelled()
    state = payload.get('construction_state', {})
    print('CONSTRUCTION DECISION: ' + json.dumps({
        'decision': name, 'phase': state.get('phase'), 'revision': state.get('revision'),
        'declaration_count': state.get('declarations', {}).get('total_count'),
        'accepted_node_count': state.get('graph', {}).get('accepted_node_count'),
        'lookups_since_progress': state.get('lookups_since_progress'),
        'choice': {key: decision[key] for key in
                   ('action', 'complete', 'query', 'offset', 'name', 'symbol_ref', 'type_ref', 'base_type',
                    'node_ref', 'value_ref', 'input_index', 'target_type', 'operator',
                    'port', 'behavior_id', 'node_id', 'purpose', 'intended_contribution', 'input_purposes',
                    'selector_type', 'value_case_count', 'default_case', 'has_else')
                   if key in decision},
        **({'api_use_semantic_status': 'model_authored_unverified'}
           if 'intended_contribution' in decision else {}),
    }, ensure_ascii=False), flush=True)
    return decision

def operation_schema(op, *, node_ids=()):
    from .construction_declaration_choices import identifier_schema, string_excluding
    from .construction_operation_choices import NODE_ID_ALPHABET
    scalar = {'anyOf': [TEXT, {'type': 'number'}, {'type': 'boolean'}, {'type': 'null'}]}
    node_id = string_excluding(node_ids, alphabet=NODE_ID_ALPHABET)
    node_ref = string_excluding((), alphabet=NODE_ID_ALPHABET)
    attributes = {'value': scalar, 'name': identifier_schema(), 'symbol_ref': ID, 'type_ref': ID, 'element_type': ID,
        'operator': {'type': 'string', 'maxLength': 4}, 'final': {'type': 'boolean'}, 'sized': {'type': 'boolean'},
        'target': {'enum': ['this', 'super']},
        'finally': {'type': 'boolean'}, 'parameters': array(identifier_schema()),
        'selector_type': ID, 'cases': array({'oneOf': [obj({'kind': {'const': 'default'}}),
                                                    obj({'kind': {'const': 'value'}, 'value': scalar})]}),
        'catches': array(obj({'name': identifier_schema(), 'type_ref': ID}))}
    return obj({'node_id': node_id, 'input_refs': array(node_ref), 'typed_result': ID,
                'attributes': obj({key: attributes[key] for key in sorted(ATTRIBUTES[op])}, sorted(REQUIRED[op]))})


def _node_summary(row):
    return {k: row[k] for k in ('node_id', 'op', 'typed_result', 'input_refs')} | {
        'names': {k: v for k, v in row['attributes'].items() if k in {'name', 'parameters'}}}


def _graph_refs(nodes):
    by_id = {row['node_id']: row for row in nodes}
    referenced = {ref for row in nodes for ref in row['input_refs']}
    pending = dict.fromkeys(ref for row in nodes for ref in row['input_refs'] if ref not in by_id)
    roots = dict.fromkeys(key for key in by_id if key not in referenced)
    return by_id, referenced, pending, roots


def _has_observable_effect(nodes, owner_symbol):
    # A coarse completion hint only; actual source effects are verified by the completion validator.
    return any(
        row['op'] in {'assign', 'constructor_call'} or
        (row['op'] == 'call' and row['attributes']['symbol_ref'] != owner_symbol)
        for row in nodes
    )


def author_task_operations(router, task, context):
    # Choice helpers import the shared schema primitives above; load them only
    # after this module is initialized, avoiding a declaration/author cycle.
    from .construction_operation_choices import (operation_next_schema, operation_context_branches,
                                               MAX_OPERATION_EVIDENCE_READS, dependency_revision_choices)
    from .construction_declaration_choices import choice_actions
    from .construction_operation_binding import bind_operation
    from .construction_operation_contracts import named_values, pending_input_contracts
    from .construction_shared_inputs import shared_input_choices, bind_shared_input
    from .construction_operation_context import (API_KINDS, api_use_claim, slot_context,
                                                 body_progress, task_context_bindings)
    if not callable(context.get('checkpoint_transaction')):
        raise ValueError('CONSTRUCTION_CHECKPOINT_TRANSACTION_REQUIRED')
    symbols = context['symbols']
    operation_scope = context.get('operation_scope', 'member')
    declaration = symbols.get(task.owner_symbol)
    if declaration is None:
        raise ValueError('CONSTRUCTION_SYMBOL_MISSING: ' + task.owner_symbol)
    task_pages, task_pointers = task_context_bindings(context)
    binding_pages = {**(context.get('binding_pages') or {}), **task_pages}
    authoring_contract = deepcopy(context.get('authoring_contract', {}))
    authoring_contract['binding_pages'] = [*authoring_contract.get('binding_pages', ()), *task_pointers]
    base = {'required_task': {'intent': task.intent, 'trigger': task.trigger, 'effects': task.effects,
                             'state_reads': list(task.state_reads), 'state_writes': list(task.state_writes),
                             'meaning': 'Immutable required behavior; each local slot serves this task.'},
            'task_id': task.task_id,
            'declaration': symbol_record(task.owner_symbol, declaration), 'target_path': task.target_path,
            'task_context_bindings': task_pointers,
            'port_source_ref': context.get('port_source_ref', '')}
    resume = context.get('resume_nodes')
    existing, stage = resume(task) if callable(resume) else ((), '')
    nodes = [deepcopy(node) for node in existing]
    by_id, referenced, pending, roots = _graph_refs(nodes)
    if len(by_id) != len(nodes):
        raise ValueError('CONSTRUCTION_CHECKPOINT_NODES_INVALID')
    completion_validator = context.get("completion_validator")
    if stage == 'validated':
        JavaOperations(task, nodes, symbols)
        # Legacy validated graph checkpoints are not proof of the requested
        # gameplay effect. Prevent old return-only bodies bypassing this gate.
        if callable(completion_validator):
            completion_validator(tuple(nodes))
        elif task.behavior_id and not _has_observable_effect(nodes, task.owner_symbol):
            raise ValueError('CONSTRUCTION_BEHAVIOR_EFFECT_MISSING: ' + task.task_id)
        return tuple(nodes)
    from .construction_feedback import (
        graph_digest, replace_node, rejection, admission, value_revision_target,
        unresolved_api_cycle_parent, repeated_source_call, operation_identity,
    )
    validator = JavaOperations(task, (), symbols, partial=True)
    validation = validator.validate(nodes)
    declaration_ids = context.get('construction_declaration_ids')
    if declaration_ids is None:
        declaration_ids = sorted(key for key, row in symbols.items()
                                 if row.get('owner') == declaration['owner'] and row.get('kind') != 'CLASS')
    source_units = context.get('source_pages', {})
    evidence_index = context.get('evidence_index')
    if evidence_index is None:
        from .construction_retrieval import ConstructionEvidenceIndex
        evidence_index = ConstructionEvidenceIndex(symbols, source_units, router,
            target_path=task.target_path, owner=declaration['owner'],
            authoring_contract=authoring_contract)
    state = ConstructionState(symbols, declaration['owner'], task.target_path,
        declaration_ids=declaration_ids, revision=len(nodes),
        authoring_contract=authoring_contract, binding_pages=binding_pages,
        evidence_index=evidence_index)
    state.enter('operation_graph')
    source_ids = sorted(source_units)
    read_refs = context.get('recorded_source_refs')
    read_sources = set(read_refs() if callable(read_refs) else ())

    def lookup_result(action, query, offset):
        if action == 'symbols':
            return state.symbol_result(query, offset)
        if action == 'scopes':
            return evidence_index.scope_page(query, offset)
        if action == 'declarations':
            return page_result([symbol_record(key, symbols[key]) for key in declaration_ids],
                               offset, field='declarations')
        if action == 'node_index':
            matches = [row for row in nodes if query.strip() in row['node_id']]
            result = page_result(matches, offset, field='nodes')
            result['nodes'] = [_node_summary(row) for row in result['nodes']]
            return result
        if action == 'nodes':
            keys = [key.strip() for key in query.split(',')]
            if offset != 0:
                raise ValueError('CONSTRUCTION_LOOKUP_OFFSET_INVALID')
            if len(keys) > PAGE_SIZE or any(key not in by_id for key in keys):
                raise ValueError('CONSTRUCTION_NODE_REFERENCE_MISSING')
            return {'nodes': [{**by_id[key], 'api_use_claim': state.node_api_uses.get(key)} for key in keys],
                    'total_count': len(keys),
                    'status': 'matches', 'next_offset': None}
        if action == 'sources':
            return evidence_index.source_page(query, offset)
        if action == 'bindings':
            return state.binding_result(query, offset)
        if action != 'source' or query not in source_units:
            raise ValueError('CONSTRUCTION_SOURCE_PAGE_MISSING')
        pages = source_units[query]
        if offset >= len(pages):
            raise ValueError('CONSTRUCTION_SOURCE_PAGE_OFFSET_INVALID')
        return {'source': pages[offset:offset + 1], 'total_count': len(pages),
                'status': 'matches', 'next_offset': offset + 1 if len(pages) > offset + 1 else None}

    resume_author = context.get('resume_author_state')
    saved_state = resume_author(task, tuple(nodes)) if callable(resume_author) else None
    if saved_state is not None:
        last = state.restore(saved_state, resolve_lookup=lookup_result)
        if not set(state.symbol_rejections) <= (by_id.keys() | referenced | {
                (state.selection_goal or {}).get('node_id')}):
            raise ValueError('CONSTRUCTION_AUTHOR_STATE_INVALID')
        if not set(state.operand_revisions) <= (set(validation.deferred_node_ids) | set(pending)):
            raise ValueError('CONSTRUCTION_AUTHOR_STATE_INVALID')
        if any(key not in by_id or claim['operation'] != by_id[key]['op']
               or claim['symbol_ref'] != by_id[key]['attributes'].get('symbol_ref')
               or len(claim['input_purposes']) != len(by_id[key]['input_refs'])
               for key, claim in state.node_api_uses.items()):
            raise ValueError('CONSTRUCTION_AUTHOR_STATE_INVALID')
        if last is not None:
            state.lookup = {**lookup_result(last['kind'], last['query'], last['offset']), **last}
    else:
        recover_purposes = context.get('resume_node_purposes')
        if callable(recover_purposes):
            for key, purpose in (recover_purposes(task, tuple(nodes)) or {}).items():
                state.remember_node_purpose(key, purpose)

    def save_author():
        callback = context.get('checkpoint_author_state')
        if callable(callback):
            callback(task, tuple(nodes), state.export())

    def read_lookup(choice):
        # Memory navigation is a model decision too. Counting only symbol
        # requests allowed infinite recall/index cycles with zero Java nodes.
        if state.phase == 'operation_graph':
            state.operation_reads += 1
        action = choice['action']
        if action == 'memory_index':
            state.memory.select_index(choice['offset'])
            return
        if action == 'recall':
            state.memory.recall(choice['evidence_id'])
            return
        if action == 'more_symbols':
            action = 'symbols'
        query = choice.get('query', '').strip()
        offset = choice.get('offset', 0)
        if action == 'scopes':
            state.lookup_scopes(query, offset)
        else:
            state.consume_lookup(action, query, offset, lookup_result(action, query, offset))
        if action == 'source':
            callback = context.get('source_read')
            if callable(callback):
                callback(task, query)
            read_sources.add(query)

    def reject_candidate(error, *, candidate=None, phase='partial'):
        observation = rejection(error, nodes, candidate=candidate, phase=phase)
        state.validation_observation = observation
        old_slot = (state.selection_goal or {}).get('node_id')
        target = observation['node_id']
        # A node diagnostic can concern its authored inputs or placement, not
        # the selected API. Only an explicit strategy decision rejects an API;
        # keep the callable available when correcting this actual diagnostic.
        state.reconsider_operation()
        if target != old_slot:
            state.operation_rejections = {}
        if target in by_id:
            previous = state.selection_goal or {}
            revision = previous if previous.get('node_id') == target and previous.get('revising') else {}
            state.selection_goal = {**revision, 'node_id': target,
                'purpose': revision.get('purpose', state.node_purposes.get(target, task.intent)),
                'excluded_operations': []}
        elif candidate is None:
            state.selection_goal = None
        elif state.selection_goal is not None and target != old_slot:
            state.selection_goal['excluded_operations'] = []
        print('CONSTRUCTION OPERATION OBSERVATION: ' + json.dumps({
            'status': 'rejected', 'phase': phase, 'node_id': target,
            'diagnostic': observation['diagnostic'], 'graph_changed': False,
        }, ensure_ascii=False), flush=True)
        save_author()

    def checkpoint_graph(stage, expected=None):
        context['checkpoint_transaction'](task, tuple(nodes), stage, state.export(), expected)

    def check_candidate(candidate_nodes):
        checked = validator.validate(candidate_nodes)
        ready = set(checked.validated_node_ids)
        for key in ready & state.operand_revisions.keys():
            if operation_identity(checked.nodes, key) == state.operand_revisions[key]['identity']:
                from .java_operation_ir import JavaOperationError
                raise JavaOperationError('CONSTRUCTION_REVISION_NO_PROGRESS: ' + key, key)
        return checked

    def accept_graph(candidate_nodes, checked, *, node_id, purposes, expected=None,
                     changed=(), initializer=None, api_use=None, operand_revisions=None):
        nonlocal nodes, by_id, referenced, pending, roots, validation, stage
        previous_ids = set(by_id)
        for key, purpose in purposes.items():
            state.remember_node_purpose(key, purpose, replace=True)
        nodes = list(candidate_nodes)
        by_id, referenced, pending, roots = _graph_refs(nodes)
        state.memory.invalidate_nodes((previous_ids - by_id.keys()) | set(changed))
        live = set(by_id) | referenced
        state.node_purposes = {key: purpose for key, purpose in state.node_purposes.items() if key in live}
        state.node_api_uses = {key: claim for key, claim in state.node_api_uses.items()
                              if key in by_id and key != node_id}
        if api_use is not None:
            state.node_api_uses[node_id] = api_use
        state.symbol_rejections = {key: rows for key, rows in state.symbol_rejections.items() if key in live}
        outstanding = set(checked.deferred_node_ids) | set(pending)
        state.operand_revisions = {key: baseline for key, baseline in
            {**state.operand_revisions, **(operand_revisions or {})}.items() if key in outstanding}
        state.advance(preserve_symbols=True)
        state.revision = len(nodes)
        if initializer:
            state.selection_goal = {'node_id': initializer, 'purpose': purposes[initializer],
                                    'excluded_operations': []}
        state.validation_observation = admission(nodes, checked, node_id)
        validation, stage = checked, 'authoring'
        checkpoint_graph('authoring', expected)
        print('CONSTRUCTION OPERATION OBSERVATION: ' + json.dumps({
            'status': 'admitted', 'node_id': node_id, 'revised': expected is not None,
            'validated_node_count': len(validation.validated_node_ids),
            'deferred_node_count': len(validation.deferred_node_ids), 'behavior_verified': False,
        }, ensure_ascii=False), flush=True)
        save_author()

    def reconsider_node(choice):
        key = choice['node_ref']
        if ((state.selection_goal or {}).get('revising')
                and key == state.selection_goal['node_id']):
            # Revising is a selection state, not a graph mutation. Repeating
            # it would reissue the same model prompt indefinitely.
            raise ValueError('CONSTRUCTION_REVISION_NO_PROGRESS: ' + key)
        if key not in by_id:
            raise ValueError('CONSTRUCTION_REVISION_TARGET_INVALID')
        if choice['action'] == 'reconsider_parent' and key not in {
                row['node_id'] for row in dependency_revision_choices(state, nodes, operation_scope=operation_scope)}:
            raise ValueError('CONSTRUCTION_REVISION_TARGET_INVALID')
        purpose = choice.get('purpose') or state.node_purposes.get(key, task.intent)
        api = by_id[key]['attributes'].get('symbol_ref')
        reason = choice.get('problem') or choice.get('reason') or purpose
        if choice['action'] in {'replace_wrong_root', 'revise_root_inputs'}:
            # Earlier choices concerned other operands or a previous goal.
            # The checked-source review starts a new correction at this root.
            state.symbol_rejections.pop(key, None)
        if choice['action'] in {'reconsider_parent', 'replace_wrong_root'}:
            # Inherited aliases are the same API strategy, not independent
            # alternatives. Exclude the inspected alias and its declaration.
            if api in symbols:
                state.reject_api(key, api, reason)
        rejected = list(state.rejected_apis(key))
        state.remember_node_purpose(key, purpose)
        state.selection_goal = {'node_id': key, 'purpose': purpose, 'excluded_operations': [],
                                'revising': True,
                                'revision_reason': reason,
                                'rejected_symbol_refs': rejected}
        if choice['action'] == 'revise_root_inputs':
            state.selection_goal['retained_api'] = api
        state.reconsider_operation()
        state.operation_rejections = {}
        print('CONSTRUCTION STRATEGY RECONSIDER: ' + json.dumps({
            'node_id': key, 'reason': state.selection_goal['revision_reason'],
            'rejected_symbol_refs': state.selection_goal['rejected_symbol_refs'],
            'graph_changed': False,
        }, ensure_ascii=False), flush=True)
        save_author()

    if base['port_source_ref'] and base['port_source_ref'] not in read_sources:
        read_lookup({'action': 'source', 'query': base['port_source_ref'], 'offset': 0})
    save_author()

    instruction = ('Author this current behavior as typed Java operations, one node per turn. No Java source strings. '
        'selection_goal identifies the current missing input or root slot and its implementation purpose. '
        'required_task is the immutable intended behavior. slot_context states this local value or '
        'statement purpose and shows the exact selected signatures which consume it; do not replace '
        'a receiver or argument value purpose with the whole task effect. '
        'Choose the Java operation from the required behavior and known values first. '
        'Read configuration or source only for a specific missing fact. API and type lookup happens '
        'after the operation is selected; do not browse APIs to decide whether to implement it. '
        'Exact API names come from returned declarations. Context reads keep '
        'the same slot and purpose; when the facts are sufficient, choose its Java operation. '
        'State the operation purpose in plain language, then bind the correct actual API before writing its node. '
        'API signatures fix result types and receiver/argument counts. Required inputs may be forward '
        'references, and each missing input must be authored. Relevant graph nodes are stored on the '
        'host; do not recreate them. '
        'body_progress shows accepted root operations, their actual input values and structural status. '
        'Review this work before adding another root. Repair an existing root when it has the wrong '
        'inputs or strategy; add a new root only for a distinct remaining contribution. '
        'A typed root is not proof of the intended effect, and using the same API for different '
        'required values is permitted. '
        'A shared input cannot contain a repeated computation. bind_shared_input explicitly chooses '
        'one evaluation before the supplied statement, stores it in a final local and exposes a new '
        'initializer slot. Check its prior_evaluation_refs before choosing this order. Otherwise '
        'use a local/parameter/this value, a requirement-grounded literal, or revise its consumers. '
        'Implement only owned runtime records; never duplicate effects already provided by Typed/UI. '
        'task_context_bindings points to the exact owned records, existing effects and donor obligations; '
        'read their bindings pages when those records determine this slot. '
        'When a pinned donor source is installed, use its exact inspected callable symbols '
        'through typed call/field/new operations and implement missing state and event glue. '
        'operation_observation is the actual result of the previous operation. A rejected node '
        'was not admitted: correct its diagnostic in the same slot. If an earlier provisional '
        'parent is the cause, reconsider_parent returns to that actual parent strategy with its '
        'original purpose, even when no type error has occurred. It may be replaced while keeping '
        'independent work. revise_node selects a visible existing node to correct a diagnostic. '
        'A parent that needs an unavailable input must not force endless construction of that input. '
        'Partial admission proves only '
        'closed type/access constraints, not the requested gameplay effect. '
        'Only the latest four node summaries are shown. Use node_index to discover older node IDs, '
        'then nodes to read one complete known node. Use sources to discover source IDs, then source '
        'to read one complete unit. Use bindings with a binding_id from authoring_contract.binding_pages '
        'to read complete configuration records. Respect the canonical responsibility, exact identities '
        'and implementation_requirements in authoring_contract. Forward references are allowed; pending_input_refs must be authored '
        'before complete. Finish only after all effects and return paths are represented. '
        'Only the supported typed operations can be authored; the host validates operation/type/access '
        'and complete behavior contracts before rendering. No raw Java or placeholder success. ' + STATE_INSTRUCTION)
    if operation_scope == 'source_effect':
        instruction += (
            ' Implement the exact source obligation; prepare typed values and locals before calls or writes when needed. '
            'Bind intermediate values to the operations that use them. An ordered block may contain local '
            'declarations needed by its effect; a detached variable or allocation cannot fulfill the obligation.')
    steps = 0
    reviewed_effect_graph = None
    source_effect_diagnostic = None
    authorized_repeat = None
    while True:
        steps += 1
        if context.get("operation_step_budget") is not None and steps > context["operation_step_budget"]:
            raise ValueError("CONSTRUCTION_TYPED_OPERATION_STEP_BUDGET")
        observation = state.validation_observation or {}
        if observation and observation['graph_sha256'] != graph_digest(nodes):
            raise ValueError('CONSTRUCTION_OBSERVATION_GRAPH_MISMATCH')
        repair_id = (observation.get('node_id') if observation.get('status') == 'rejected'
                     and observation.get('node_id') in by_id else None)
        if (state.selection_goal or {}).get('revising'):
            repair_id = state.selection_goal['node_id']
            if repair_id not in by_id:
                raise ValueError('CONSTRUCTION_REVISION_TARGET_INVALID')
        if operation_scope == 'single_value' and repair_id:
            target = value_revision_target(nodes, repair_id)
            if target != repair_id:
                # A resumed selection or validator may point at the return
                # wrapper. Preserve it and repair its real expression slot.
                state.reconsider_operation()
                repair_id = target if target in by_id else None
                state.selection_goal = {'node_id': target,
                    'purpose': state.node_purposes.get(target, task.intent),
                    'excluded_operations': [],
                    **({'revising': True} if repair_id else {})}
                save_author()
        # A redirected missing operand is not a revision of the wrapper
        # named by a historical validation observation.
        if state.selection_goal and not state.selection_goal.get('revising') and state.selection_goal['node_id'] not in by_id:
            repair_id = None
        working_nodes = nodes
        contracts = pending_input_contracts(nodes, declaration, symbols, replacing=repair_id)
        if state.selection_goal is None:
            if repair_id:
                slot = repair_id
            elif pending:
                slot = next(iter(pending))
            else:
                index = len(nodes)
                slot = 'operation_' + str(index)
                while slot in by_id:
                    index += 1
                    slot = 'operation_' + str(index)
            if slot in state.node_purposes:
                purpose = state.node_purposes[slot]
            elif not contracts.get(slot):
                purpose = task.intent
            else:
                # Older accepted graphs may lack per-input purposes. Their
                # exact consumer roles/types are shown separately below; the
                # enclosing task effect is not itself a receiver/argument value.
                purpose = 'Provide the value or statement required by the shown consumer inputs.'
            state.selection_goal = {'node_id': slot, 'purpose': purpose, 'excluded_operations': []}
            # Never pre-browse the entire dependency inventory before the model
            # chooses call/new/field/control flow. API lookup happens in binding.
            save_author()
        slot = state.selection_goal['node_id']
        if slot != repair_id and (slot in by_id or (pending and slot not in pending)):
            raise ValueError('CONSTRUCTION_SELECTION_GOAL_NODE_INVALID')
        recent = [_node_summary(row) for row in nodes[-4:]]
        # A gameplay behavior must not certify a syntactically valid no-op.
        # Actual runtime verification remains separate, but a body containing
        # only return/literal/block cannot fulfill an observable effect.
        can_complete = bool(nodes) and not pending and not repair_id and observation.get('status') != 'rejected' \
                       and (callable(completion_validator) or not task.behavior_id
                            or _has_observable_effect(nodes, task.owner_symbol))
        if can_complete and operation_scope == 'source_effect' and callable(completion_validator):
            current_graph = graph_digest(nodes)
            if reviewed_effect_graph != current_graph:
                try:
                    validator.validate(nodes, partial=False)
                    candidate = completion_validator(tuple(nodes))
                except ValueError as error:
                    if str(error) != _MISSING_SOURCE_EFFECT:
                        reject_candidate(error, phase='complete')
                        continue
                    # Valid setup alone is a prefix of the method. Preserve
                    # its locals for subsequent operations that publish them.
                    source_effect_diagnostic = str(error)
                else:
                    source_effect_diagnostic = None
                    call_roots = [key for key in roots if by_id[key]['op'] == 'call']
                    coverage_actions = [
                        obj({'action': {'const': 'complete'}}),
                        obj({'action': {'const': 'append_missing'}, 'purpose': ID}),
                    ]
                    if roots:
                        coverage_actions.append(obj({'action': {'const': 'replace_wrong_root'},
                                                     'node_ref': {'enum': list(roots)}, 'problem': ID,
                                                     'purpose': ID}))
                    if call_roots:
                        coverage_actions.append(obj({'action': {'const': 'repeat'},
                                                     'node_ref': {'enum': call_roots}, 'purpose': ID}))
                    input_roots = [key for key in call_roots if by_id[key]['input_refs']]
                    if input_roots:
                        coverage_actions.append(obj({'action': {'const': 'revise_root_inputs'},
                                                     'node_ref': {'enum': input_roots}, 'problem': ID,
                                                     'purpose': ID}))
                    decision = ask(router, 'construction_source_effect_coverage', {
                        'source_duty': task.intent,
                        'source_contract': authoring_contract.get('original_member_contract', {}),
                        'checked_member': candidate,
                        'root_operations': body_progress(state, nodes, validation, can_complete=True),
                    }, {'oneOf': coverage_actions}, (
                        'Compare every required step with the actual member. A required setup call counts '
                        'as work even when a later call consumes its result. Preserve each existing root '
                        'that implements a required step. Choose complete only when all duties are met. '
                        'Choose append_missing when a distinct required step is absent. Choose '
                        'replace_wrong_root when the operation or API itself is wrong. Choose '
                        'revise_root_inputs when its API is right and an input must change. State '
                        'the concrete error in problem and provide the correction purpose. Choose '
                        'repeat and the exact call only when the duty explicitly needs that same invocation '
                        'with the same values again. Describe the remaining work in purpose using the '
                        'recorded duties and existing signatures.'
                    ))
                    if decision['action'] == 'complete':
                        checkpoint_graph('validated')
                        return tuple(nodes)
                    authorized_repeat = decision.get('node_ref') if decision['action'] == 'repeat' else None
                    if decision['action'] in {'replace_wrong_root', 'revise_root_inputs'}:
                        reconsider_node(decision)
                        reviewed_effect_graph = current_graph
                        continue
                    state.selection_goal['purpose'] = decision['purpose']
                    save_author()
                reviewed_effect_graph = current_graph
            can_complete = False
        schema = operation_next_schema(state, nodes=working_nodes, declaration=declaration,
            can_complete=can_complete, operation_scope=operation_scope,
            context_branches=operation_context_branches(state, nodes=nodes,
                source_units=source_units, pinned_source=base['port_source_ref'],
                resolve_symbols=False))
        actions = choice_actions(schema)
        payload = {**base, 'operation_context_phase': 'select', 'recent_nodes': recent, **state.payload(actions,
            current_member=task.owner_symbol,
            graph={'accepted_node_count': len(nodes), 'resumed_node_count': len(existing),
                   'checkpoint_stage': stage or 'new',
                   'validated_node_count': len(validation.validated_node_ids),
                   'deferred_node_count': len(validation.deferred_node_ids),
                   'behavior_verified': False, 'repair_node_id': repair_id,
                   'pending_input_ref_count': len(pending), 'pending_input_refs': list(islice(pending, PAGE_SIZE)),
                   'root_count': len(roots), 'root_ids': list(islice(roots, PAGE_SIZE))},
            sources={'total_count': len(source_ids), 'recent_ids': source_ids[:PAGE_SIZE],
                     'lookup_action': 'sources',
                     'pinned_source_read': bool(base['port_source_ref'] in read_sources)})}
        payload['slot_context'] = slot_context(state, working_nodes, declaration, contracts)
        payload['body_progress'] = body_progress(state, nodes, validation, can_complete=can_complete)
        if source_effect_diagnostic:
            payload['body_progress']['source_effect_diagnostic'] = source_effect_diagnostic
        payload['provisional_parent_strategies'] = dependency_revision_choices(state, nodes, operation_scope=operation_scope)
        if operation_scope != 'single_value':
            payload['shared_input_resolution'] = shared_input_choices(state, nodes, declaration)
        write_operator = next((row['write_operator'] for row in contracts.get(slot, ())
                               if 'write_operator' in row), None)
        payload['named_values'] = named_values(working_nodes, declaration, symbols, node_id=slot,
                                                assignment_operator=write_operator)
        # A uniquely typed, source-backed static field is a mechanical
        # dependency decision, not an open-ended coding question.
        from .construction_static_providers import preferred_static_field
        preferred = preferred_static_field(
            symbols, state.evidence_index, contracts.get(slot, ()),
            state.selection_goal['purpose'], excluded=state.rejected_apis(slot))
        if preferred and 'field' in actions and not repair_id:
            state.selection_goal['preferred_api'] = preferred
        direct = ({'action': 'field', 'node_id': slot,
                   'purpose': state.selection_goal['purpose']}
                  if preferred and 'field' in actions and not repair_id else None)
        if state.selection_goal.get('retained_api') and 'call' in actions:
            direct = {'action': 'call', 'node_id': slot, 'purpose': state.selection_goal['purpose']}
        choice = state.operation_goal or direct or ask(
            router, 'construction_operation_next', payload, schema, instruction)
        action = choice['action']
        if action in {'symbols', 'more_symbols', 'scopes', 'bindings', 'source', 'sources',
                      'declarations', 'nodes', 'node_index', 'memory_index', 'recall'}:
            read_lookup(choice)
            save_author()
            continue
        if action in {'revise_node', 'reconsider_parent'}:
            reconsider_node(choice)
            continue
        if action == 'bind_shared_input':
            shared = shared_input_choices(state, nodes, declaration)
            if (not shared or not shared['placement']
                    or choice['placement_ref'] != shared['placement']['placement_ref']
                    or choice['type_ref'] not in shared['binding_types']
                    or choice['evaluation_policy'] != shared['evaluation_policy']):
                raise ValueError('CONSTRUCTION_SHARED_BINDING_INVALID')
            try:
                candidate_nodes, binding = bind_shared_input(nodes, slot, choice['type_ref'],
                                                           choice['placement_ref'], declaration)
                checked = check_candidate(candidate_nodes)
            except ValueError as error:
                reject_candidate(error, candidate={'node_id': slot, 'op': 'local',
                    'input_refs': [], 'typed_result': choice['type_ref'], 'attributes': {}})
                state.selection_goal.setdefault('rejected_shared_bindings', []).append(
                    {key: choice[key] for key in ('placement_ref', 'type_ref')})
                save_author()
                continue
            initializer = binding['initializer']
            if slot in state.symbol_rejections:
                state.symbol_rejections[initializer] = state.symbol_rejections.pop(slot)
            accept_graph(candidate_nodes, checked, node_id=slot, expected=graph_digest(nodes),
                         purposes={key: choice['purpose'] for key in
                                   (slot, binding['declaration'], initializer)},
                         changed=binding['changed_nodes'] | {slot}, initializer=initializer)
            print('CONSTRUCTION SHARED INPUT BOUND: ' + json.dumps({
                'node_id': slot, 'initializer': initializer, 'declaration': binding['declaration'],
                'name': binding['name'], 'type_ref': choice['type_ref'],
                'placement_ref': choice['placement_ref'], 'behavior_verified': False,
            }, ensure_ascii=False), flush=True)
            continue
        if action == 'complete':
            try:
                validator.validate(nodes, partial=False)
                if callable(completion_validator):
                    completion_validator(tuple(nodes))
            except ValueError as error:
                reject_candidate(error, phase='complete')
                continue
            checkpoint_graph('validated')
            return tuple(nodes)
        if max(len(state.requests), state.operation_reads) >= MAX_OPERATION_EVIDENCE_READS:
            # Migrate in-progress checkpoints captured during the historic
            # 240-page browsing loop to a fresh, operation-specific window.
            # Keep the selected operation and accepted nodes unchanged.
            state.reconsider_operation()
            print('CONSTRUCTION EVIDENCE WINDOW RESET: ' + json.dumps({
                'node_id': slot, 'operation': action,
                'reason': 'legacy_or_exhausted_preselection_navigation',
            }, ensure_ascii=False), flush=True)
        if (state.selection_goal or {}).get('revising'):
            choice = {**choice, 'purpose': state.selection_goal['purpose']}
        state.operation_goal = dict(choice)
        if choice['node_id'] != repair_id and (choice['node_id'] in by_id or (pending and choice['node_id'] not in pending)):
            raise ValueError('CONSTRUCTION_OPERATION_GOAL_NODE_INVALID')
        try:
            step_budget = context.get('operation_step_budget')
            with repair_reasoning_scope(bool(repair_id or state.selection_goal.get('revising'))):
                row = bind_operation(router, state, goal=choice, payload=payload, nodes=working_nodes,
                    source_units=source_units, pinned_source=base['port_source_ref'],
                    read_lookup=read_lookup, instruction=instruction, save_author=save_author,
                    operation_scope=operation_scope, remaining_steps=step_budget - steps if step_budget is not None else None)
        except ValueError as error:
            if not str(error).startswith(('CONSTRUCTION_OPERATION_NAMED_VALUE_MISSING',
                                          'CONSTRUCTION_OPERATION_EVIDENCE_MISSING')):
                raise
            reject_candidate(error, candidate={'node_id': slot, 'op': action,
                'input_refs': [], 'attributes': {}, 'purpose': choice['purpose']})
            continue
        if row is not None and row.get('action') == 'reconsider_parent':
            reconsider_node(row)
            continue
        if row is not None and row.get('action') == 'resolve_shared_input':
            state.reconsider_operation()
            save_author()
            continue
        if row is None:
            # Keep the slot available for a different implementation or an
            # explicit reconsider_parent decision. Exhausting a local evidence
            # window is not a compiler diagnostic against the parent API.
            excluded = state.selection_goal.setdefault('excluded_operations', [])
            if action not in excluded:
                excluded.append(action)
            print('CONSTRUCTION OPERATION RECONSIDER: ' + json.dumps({
                'node_id': slot, 'rejected_operation': action,
                'excluded_operations': excluded,
                'reason': 'no_usable_api_evidence',
            }, ensure_ascii=False), flush=True)
            state.reconsider_operation()
            save_author()
            continue
        row['op'] = action
        bound_inputs = row.pop('bound_inputs', ())
        operand_revisions = row.pop('operand_revisions', None)
        # A completed source graph can be type-correct yet lack any reachable
        # observable effect. Appending the identical independent void call
        # cannot satisfy that structural diagnostic. Repair the real prior
        # root instead of accepting a new ID and erasing the failed proof.
        # Do not deduplicate calls in a graph that has not failed this proof:
        # repeated effects can be explicitly required.
        failed_effect_proof = source_effect_diagnostic == _MISSING_SOURCE_EFFECT or (
            observation.get('status') == 'rejected' and observation.get('phase') == 'complete'
            and observation.get('diagnostic') == _MISSING_SOURCE_EFFECT)
        if (operation_scope == 'source_effect' and not repair_id and not pending and failed_effect_proof
                and row['op'] == 'call' and row['typed_result'] == 'void'
                and not row['input_refs'] and not bound_inputs):
            prior = next((node for node in reversed(nodes)
                          if node['node_id'] in roots and node['op'] == 'call'
                          and node['typed_result'] == 'void' and not node['input_refs']
                          and node['attributes'] == row['attributes']), None)
            if prior is not None:
                reason = ('The completed graph lacks a reachable source effect; '
                          'repeating this same independent call cannot repair that proof.')
                state.reject_api(prior['node_id'], prior['attributes']['symbol_ref'], reason)
                reconsider_node({'action': 'revise_node', 'node_ref': prior['node_id'],
                                 'reason': reason})
                continue
        if row['node_id'] in by_id and row['node_id'] != repair_id:
            raise ValueError('CONSTRUCTION_NODE_DUPLICATE')
        try:
            candidate_nodes = replace_node(nodes, row) if repair_id else (*nodes, row)
            candidate_nodes = (*candidate_nodes, *bound_inputs)
            candidate_validation = check_candidate(candidate_nodes)
            if (repair_id and repair_id in validation.validated_node_ids
                    and repair_id in candidate_validation.validated_node_ids
                    and operation_identity(validation.nodes, repair_id)
                    == operation_identity(candidate_validation.nodes, repair_id)):
                raise ValueError('CONSTRUCTION_REVISION_NO_PROGRESS: ' + repair_id)
        except ValueError as error:
            reject_candidate(error, candidate=row)
            continue
        if operation_scope == 'source_effect' and reviewed_effect_graph is not None:
            _, _, _, candidate_roots = _graph_refs(candidate_nodes)
            duplicate = repeated_source_call(candidate_validation, list(candidate_roots),
                                              validation.validated_node_ids,
                                              authorized_repeat=authorized_repeat)
            if duplicate is not None:
                repeated = candidate_validation.nodes[duplicate]
                reason = 'This call repeats the preceding source effect with the same inputs. Implement the missing duty.'
                state.reject_api(duplicate, repeated['attributes']['symbol_ref'], reason)
                if duplicate in by_id:
                    reconsider_node({'action': 'revise_node', 'node_ref': duplicate, 'reason': reason})
                else:
                    from .java_operation_ir import JavaOperationError
                    reject_candidate(JavaOperationError('CONSTRUCTION_SOURCE_CALL_REPEATED: ' + duplicate,
                                                        duplicate), candidate=row)
                continue
        # A forward-reference graph can grow forever without proving any
        # input. Rewind the actual repeated parent strategy before admitting
        # another copy; do not let new operand IDs reset semantic progress.
        if not repair_id:
            cyclic_parent = unresolved_api_cycle_parent(
                nodes, row, previous_validation=validation,
                candidate_validation=candidate_validation)
            if cyclic_parent is not None:
                symbol = by_id[cyclic_parent]['attributes']['symbol_ref']
                reason = 'Unresolved API dependency repeats its own ancestor without a validated input; use a grounded value or different parent strategy.'
                state.reject_api(cyclic_parent, symbol, reason)
                reconsider_node({'action': 'revise_node', 'node_ref': cyclic_parent,
                                 'reason': reason})
                print('CONSTRUCTION_UNRESOLVED_API_CYCLE: ' + json.dumps({
                    'rejected_symbol_ref': symbol, 'parent_node_id': cyclic_parent,
                    'proposed_node_id': row['node_id'],
                    'validated_node_count': len(validation.validated_node_ids),
                    'deferred_node_count': len(validation.deferred_node_ids),
                    'behavior_verified': False,
                }, ensure_ascii=False), flush=True)
                continue
        responsibility = (choice['purpose'] if repair_id else
                          state.node_purposes.get(row['node_id'], choice['purpose']))
        purposes = {row['node_id']: responsibility}
        api_use = None
        if action in API_KINDS:
            api_use = api_use_claim(action, state.operation_draft['binding_choice'],
                                    author=state.operation_draft.get('binding_author', 'model'))
            for reference, value_purpose in zip(row['input_refs'], api_use['input_purposes'], strict=True):
                if reference not in by_id:
                    purposes[reference] = value_purpose
        accept_graph(candidate_nodes, candidate_validation, node_id=row['node_id'],
                     purposes=purposes, api_use=api_use,
                     expected=graph_digest(nodes) if repair_id else None, operand_revisions=operand_revisions,
                     changed={repair_id} if repair_id else ())
