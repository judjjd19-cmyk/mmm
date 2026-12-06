"""Bind one authored operation to real API/source evidence and signature facts."""
from __future__ import annotations
import hashlib
import json

from .construction_author import ID, TEXT, ask, obj, operation_schema
from .token_budgeted_text import token_budgeted_array
from .construction_declaration_choices import action_schema, choice_actions, type_candidates
from .construction_operation_choices import (operation_context_branches, MAX_OPERATION_EVIDENCE_READS,
                                           dependency_revision_schema, dependency_revision_choices)
from .construction_state import symbol_record, RECENT_SIZE, RESELECTABLE_OPERATIONS
from .java_operation_ir import (ASSIGNMENT_OPERATORS, EXPRESSIONS, LEAVES, NON_NULL_LITERAL_TYPES, STATEMENTS,
                                assignment_value_fits, is_final_field, is_null_literal,
                                operation_input_mode, parameter_types)
from .construction_shared_inputs import input_use_count, VALUE_READS
from .construction_operation_contracts import named_values, pending_input_contracts, result_fits
from .construction_operation_context import (API_KINDS, api_input_slots, api_use_claim,
                                            focus_selected_api_memory)
from .construction_api_admission import api_semantic_admissible
from .construction_feedback import operation_identity

TYPE_BOUND_OPERATIONS = frozenset({'declare', 'literal', 'cast', 'ternary', 'array_get', 'new_array'})
SYMBOL_BOUND_OPERATIONS = frozenset(API_KINDS) | TYPE_BOUND_OPERATIONS | {
    'lambda', 'instanceof', 'foreach', 'try',
}
_CONTROL_ROLES = {
    'if': ('condition', 'then'),
    'while': ('condition', 'loop_body'),
    'do_while': ('condition', 'loop_body'),
    'for': ('initializer', 'condition', 'update', 'loop_body'),
    'foreach': ('iterable', 'loop_body'),
    'synchronized': ('monitor', 'guarded_body'),
    'lambda': ('callback_body',),
}


def _requires_missing_self_receiver(row, requirements, evidence_index):
    """Returning a receiver's type does not construct the required receiver."""
    if not requirements or row.get('static') or row.get('access', 0) & 8:
        return False
    return (evidence_index.assignable(row.get('return_type', 'void'), row['owner'])
            and result_fits(row['owner'], requirements, evidence_index))


def _automatic_literal_type(op, requirements, branches):
    """Bind a unique scalar type without wasting a model completion."""
    if op != 'literal' or not requirements:
        return None
    options = [branch['properties'] for branch in branches
               if branch['properties'].get('action', {}).get('const') == 'write_type']
    if len(options) != 1:
        return None
    dim = options[0]['array_dimensions']
    if not (dim.get('enum') == [0] or
            (dim.get('minimum') == 0 and dim.get('maximum') == 0)):
        return None
    return {'action': 'write_type', 'base_type': options[0]['base_type']['const'],
            'array_dimensions': 0}


def _usable_api_candidate(key, row, *, op, kinds, current_member, rejected_symbols, state, fits,
                          requirements=(), purpose="", missing_host_receiver=False, retained_api=None):
    # A declaration whose body is being authored is an obligation, not
    # existing implementation evidence. Keep sibling helpers available.
    if op == 'call' and (key == current_member or row.get('inherited_from') == current_member):
        return False
    if key in rejected_symbols or row.get('inherited_from') in rejected_symbols:
        return False
    if retained_api and key != retained_api:
        return False
    if op == 'field' and is_final_field(row) and any('write_operator' in item for item in requirements):
        return False
    if (missing_host_receiver and op in {'call', 'field'} and row['owner'] == state.owner
            and not row.get('static')):
        return False
    if op == 'call' and _requires_missing_self_receiver(row, requirements, state.evidence_index):
        return False
    if not retained_api and not api_semantic_admissible(op, purpose, row, requirements):
        return False
    return (row['kind'] in kinds
            and state.evidence_index.accessible(key, constructor=op == 'new')
            and (op != 'call' or retained_api or state.evidence_index.intent_compatible(key))
            and (op not in API_KINDS or fits(row['owner'] if op == 'new' else row['return_type'])))


def forbidden_input_references(nodes, goal_id, *, declaration=None, symbols=None):
    """Exclude all consumers of the missing slot, not just the slot itself.

    Forward references are allowed, but an existing node which transitively
    depends on the selected hole cannot also become that hole's input.
    """
    consumers = {}
    for node in nodes:
        for ref in node['input_refs']:
            consumers.setdefault(ref, set()).add(node['node_id'])
    blocked = {goal_id}
    pending = [goal_id]
    while pending:
        for user in consumers.get(pending.pop(), ()):
            if user not in blocked:
                blocked.add(user)
                pending.append(user)
    used = {ref for node in nodes if node['node_id'] != goal_id for ref in node['input_refs']}
    blocked.update(node['node_id'] for node in nodes
                   if node.get('op') not in LEAVES and node['node_id'] in used)
    if declaration is not None:
        from .construction_lexical import lexical_sites
        visible = None
        for key, env, _writing, _context in lexical_sites(nodes, declaration, symbols, slot=goal_id):
            if key != goal_id:
                continue
            bindings = {(name, value[0], value[1], value[3]) for name, value in env.items()}
            visible = bindings if visible is None else visible & bindings
        values = {(name, type_, kind) for name, type_, kind, _identity in visible or ()}
        # Input roles decide definite assignment. An uninitialized local is a
        # valid assignment target, while a name absent from this scope is not.
        blocked.update(node['node_id'] for node in nodes
                       if node['op'] in {'local', 'parameter'}
                       and (node['attributes']['name'], node['typed_result'], node['op']) not in values)
    return blocked


def available_types(state, nodes, declaration, requirements):
    types = set(type_candidates(state))
    selected = state.operation_draft.get('binding_choice', {}).get('base_type')
    if selected in state.symbols and state.evidence_index.accessible(selected):
        types.add(selected)
    types.update(row['typed_result'] for row in nodes)
    types.update(parameter_types(declaration))
    types.add(declaration['return_type'])
    types.update(row['expected_type'] for row in requirements if row.get('expected_type'))
    types.update(row['expected_element_type'] for row in requirements if row.get('expected_element_type'))
    types.update(value for row in requirements for value in row.get('expected_types', ()))
    types.update(value for row in requirements for value in row.get('allowed_types', ()))
    for name in ('java.lang.String', 'java.lang.Object'):
        if name in state.symbols:
            types.add(name)
    return types


def type_binding_branches(state, types, requirements, op):
    branches = []
    bases = sorted({type_.split('[', 1)[0] for type_ in types} - {'void'})
    for base in bases:
        # JVMS array dimensions are structural syntax, not an inventory/name
        # lookup. Keep every valid dimension without materializing huge enums.
        minimum, maximum = (1, 255) if op == 'new_array' else (0, 254 if op == 'array_get' else 255)
        if op == 'literal' and any(row.get('requires_instance') for row in requirements):
            if base not in NON_NULL_LITERAL_TYPES:
                continue
            maximum = 0
        dimensions = [dimension for dimension in range(minimum, maximum + 1)
                      if result_fits(base + '[]' * dimension, requirements, state.evidence_index)]
        if not dimensions:
            continue
        if dimensions == list(range(dimensions[0], dimensions[-1] + 1)):
            shape = {'type': 'integer', 'minimum': dimensions[0], 'maximum': dimensions[-1]}
        else:
            shape = {'enum': dimensions}
        properties = {'base_type': {'const': base}, 'array_dimensions': shape}
        if op == 'new_array':
            properties['sized'] = {'type': 'boolean'}
        branches.append(action_schema('write_type', properties))
    return branches


def _bind_operands(router, state, current, goal, nodes, slots, save_author, *, control=False,
                   previous_inputs=()):
    declaration = current['declaration']
    slot_id = goal['node_id']
    blocked = forbidden_input_references(nodes, slot_id, declaration=declaration, symbols=state.symbols)
    by_id = {node['node_id']: node for node in nodes}
    reserved = {slot_id, *(node['node_id'] for node in nodes),
                *(ref for node in nodes for ref in node['input_refs'])}
    values = named_values(nodes, declaration, state.symbols, node_id=slot_id)
    if not declaration.get('static') and goal['action'] != 'constructor_call':
        values['this'] = [('this', state.owner)]
    draft = state.operation_draft.setdefault('control_operands' if control else 'api_operands', {})
    revision_index = None
    revisions = {}
    identities = {}
    if previous_inputs:
        alternatives = [slot for slot in slots if not slot.get('host_required_parameter')]
        indices = [slot['input_index'] for slot in alternatives]
        if indices:
            revision_index = state.operation_draft.get('revision_input_index')
            if revision_index not in indices:
                revision_index = indices[0] if len(indices) == 1 else ask(router,
                    'construction_revision_input', {'operation_goal': goal, 'signature_inputs': [
                        {**slot, 'previous_input': by_id.get(previous_inputs[slot['input_index']])}
                        for slot in alternatives]}, obj({'input_index': {'enum': indices}}),
                    'Choose which operand must change to implement this correction. '
                    'Retain the selected callable and other compatible operands.')['input_index']
                state.operation_draft['revision_input_index'] = revision_index
                save_author()
    refs, leaves = [], []
    for slot in slots:
        position = str(slot['input_index'])
        node_id = 'operand_' + hashlib.sha256((slot_id + ':' + position).encode()).hexdigest()[:20]
        while node_id in reserved:
            node_id += '_'
        reserved.add(node_id)
        needs_instance = slot['role'] == 'receiver' or slot.get('enclosing_instance') or slot.get('requires_instance')
        requirement = {**slot, 'mode': operation_input_mode(goal['action'], slot['input_index'])}
        operations = EXPRESSIONS if requirement['mode'] == 'expression' else STATEMENTS
        if requirement.get('allowed_operations'):
            operations = operations.intersection(requirement['allowed_operations'])
        operand_values = values
        if 'write_operator' in requirement:
            operand_values = named_values(nodes, declaration, state.symbols, node_id=slot_id,
                                          assignment_operator=requirement['write_operator'])
        choices = {'compose': {'source': 'compose', 'node_id': node_id}}
        previous_ref = previous_inputs[slot['input_index']] if slot['input_index'] == revision_index else None
        previous = by_id.get(previous_ref)
        previous_identity = operation_identity(by_id, previous_ref, identities) if previous is not None else None
        for node in nodes:
            key = node['node_id']
            if 'write_operator' in requirement:
                if (node['op'] == 'local' and (node['attributes']['name'], node['typed_result'])
                        not in operand_values['local']):
                    continue
                if node['op'] == 'field' and is_final_field(state.symbols[node['attributes']['symbol_ref']]):
                    continue
            if (key not in blocked and node['op'] in operations
                    and result_fits(node['typed_result'], (requirement,), state.evidence_index)
                    and not (needs_instance and is_null_literal(node, by_id))
                    and (previous_identity is None or
                         operation_identity(by_id, key, identities) != previous_identity)):
                choices['node:' + key] = {
                    'source': 'graph', 'node_id': key, 'type': node['typed_result'],
                    'purpose': state.node_purposes.get(key, ''),
                    **({'operation': node['op']} if control else {}),
                }
        if requirement['mode'] == 'expression':
            for kind, names in operand_values.items():
                for name, type_ in names:
                    attrs = {} if kind == 'this' else {'name': name}
                    same_leaf = (previous is not None and previous['op'] == kind
                                 and previous['typed_result'] == type_ and previous['attributes'] == attrs)
                    if kind in operations and not same_leaf and result_fits(type_, (requirement,), state.evidence_index):
                        choices[kind + ':' + name] = {
                            'source': kind, 'name': name, 'type': type_, 'node_id': node_id,
                        }
        required_parameter = slot.get('host_required_parameter')
        if required_parameter:
            required = 'parameter:' + required_parameter
            if required not in choices:
                raise ValueError('CALLBACK_STATE_CONTEXT_PARAMETER_UNAVAILABLE: ' + required_parameter)
            choices = {required: choices[required]}
        selected = draft.get(position)
        if selected not in choices:
            selected = next(iter(choices))
            if len(choices) > 1:
                # The API and use were already selected. Repeating the
                # retrieval and graph history consumes the local model's slot.
                construction = current['construction_state']
                context = ({'control_operation': goal['action']} if control else {
                    'selected_api': current['selected_api'],
                    'intended_contribution': current['api_use_claim']['intended_contribution'],
                })
                action = 'construction_control_operand' if control else 'construction_operation_api_operand'
                result = ask(router, action, {
                    'construction_state': {key: construction[key] for key in ('phase', 'revision', 'graph')},
                    'task_intent': current['required_task']['intent'],
                    'operation_goal': goal,
                    **context,
                    'signature_inputs': [requirement if control else slot],
                    'operand_choices': choices,
                    **({'previous_operand': previous} if previous is not None else {}),
                }, obj({'value_ref': {'enum': list(choices)}}),
                    'Bind this exact operand to an available implementation that serves its purpose. '
                    'Choose compose if the position requires a new expression or statement.' if control else
                    'Bind this exact receiver or argument to an available value that serves its purpose. '
                    'Choose compose if a separate typed expression is required.')
                selected = result['value_ref']
            draft[position] = selected
            save_author()
        binding = choices[selected]
        ref = binding['node_id']
        refs.append(ref)
        if binding['source'] == 'graph' and by_id[ref]['op'] not in LEAVES:
            blocked.add(ref)
        if control and binding['source'] == 'compose':
            state.remember_node_purpose(ref, slot['value_purpose'])
        if binding['source'] == 'compose' and previous is not None:
            revisions[ref] = {**{key: previous[key] for key in ('op', 'typed_result', 'attributes')},
                              'identity': previous_identity}
        if binding['source'] in values:
            leaves.append({
                'node_id': ref, 'op': binding['source'], 'typed_result': binding['type'],
                'input_refs': [], 'attributes': {} if binding['source'] == 'this' else {'name': binding['name']},
            })
    return refs, leaves, revisions


def _block_operand_plan(router, state, current, goal, save_author, *, minimum, remaining_steps):
    from .execution_contract_policy import DEFAULT_ATOMIC_SCHEMA_LIMITS

    draft = state.operation_draft
    context = {'block_purpose': goal['purpose'], 'task_intent': current['required_task']['intent'],
               'enclosing_slot': current['slot_context']}
    if 'block_size' not in draft:
        # New work is one coherent statement plan. Retain the old page reader
        # below only for in-progress checkpoints written by previous versions.
        statement_schema = token_budgeted_array(ID, min_items=minimum)
        if remaining_steps is not None:
            statement_schema = {'type': 'array', 'items': ID, 'minItems': minimum,
                                'maxItems': max(minimum, remaining_steps)}
        decision = ask(router, 'construction_block_plan', context,
                       obj({'purposes': statement_schema}),
                       'Return all necessary statements in their execution order. '
                       'Use a control statement as one entry and keep its children '
                       'for that control author. Do not invent filler statements.')
        draft['statement_purposes'] = list(decision['purposes'])
        draft['block_size'] = len(draft['statement_purposes'])
        save_author()
    purposes = draft.setdefault('statement_purposes', [])
    while len(purposes) < draft['block_size']:
        amount = min(DEFAULT_ATOMIC_SCHEMA_LIMITS.max_array_items, draft['block_size'] - len(purposes))
        decision = ask(router, 'construction_block_statement_page', {
            **context, 'statement_count': draft['block_size'], 'first_position': len(purposes),
            'previous_purposes': purposes[-RECENT_SIZE:],
        }, obj({'purposes': {'type': 'array', 'items': ID, 'minItems': amount, 'maxItems': amount}}),
            'Describe each requested statement in execution order. Give each position one concrete '
            'purpose within the block. The host allocates node identities. Keep one structured '
            'operation per purpose and distinguish it from earlier positions.')
        purposes.extend(decision['purposes'])
        save_author()
    return [{'input_index': index, 'role': 'block_statement', 'value_purpose': purpose}
            for index, purpose in enumerate(purposes)]


def _bind_structured_operands(router, state, current, goal, nodes, *, result, attrs, roles, save_author):
    # Use the same port contracts which expose unresolved operands after this
    # node is admitted, including boolean conditions and the for-loop header.
    placeholders = [f"{goal['node_id']}:{index}" for index in range(len(roles))]
    control = {'node_id': goal['node_id'], 'op': goal['action'], 'input_refs': placeholders,
               'typed_result': result, 'attributes': attrs}
    contracts = pending_input_contracts([control], current['declaration'], state.symbols)
    slots = [{**contracts[key][0], 'role': role,
              'value_purpose': (f'Implement the {role.replace("_", " ")} for ' + goal['purpose'])}
             for key, role in zip(placeholders, roles, strict=True)]
    refs, leaves, _ = _bind_operands(router, state, current, goal, nodes, slots, save_author, control=True)
    return {'node_id': goal['node_id'], 'input_refs': refs, 'typed_result': result,
            'attributes': attrs, 'bound_inputs': leaves}


def _exclude_literal(schema, previous):
    """Project exact scalar exclusions through the native decoder's supported shapes."""
    if 'anyOf' in schema:
        choices = [option for child in schema['anyOf'] if (option := _exclude_literal(child, previous)) is not None]
        return {'anyOf': choices} if len(choices) > 1 else choices[0]
    kind = schema['type']
    if kind == 'null':
        return None if previous is None else schema
    if previous is None:
        return schema
    if kind == 'integer':
        from .construction_sequence import unused_integer_labels
        return unused_integer_labels(schema['minimum'], schema['maximum'], [previous])
    if kind == 'boolean':
        return {'const': not previous}
    if kind == 'string':
        return {**schema, 'not': {'enum': [previous]}}
    # Numeric JSON transport accepts equivalent decimal spellings. The typed
    # graph check compares their decoded value when the revision is admitted.
    return schema


def _has_host_receiver(state, nodes, declaration, slot_id):
    """Check a static callback for an actual route to its own instance."""
    index = state.evidence_index
    owner, current = state.owner, declaration['symbol_id']
    blocked = forbidden_input_references(nodes, slot_id, declaration=declaration, symbols=state.symbols)
    values = named_values(nodes, declaration, state.symbols, node_id=slot_id)
    by_id = {node['node_id']: node for node in nodes}
    live_types = {type_ for rows in values.values() for _, type_ in rows}
    live_types.update(node['typed_result'] for node in nodes if node['node_id'] not in blocked
                      and node['op'] in EXPRESSIONS and not is_null_literal(node, by_id))
    # Leave casts and array element reads available when their source is in scope.
    if any(index.assignable(type_, owner) or index.assignable(owner, type_)
           for type_ in (value.split('[', 1)[0] for value in live_types)):
        return True
    pending, seen = [owner], {owner}
    for type_ in pending:
        for key in index.member_result_keys.get(type_, ()):
            producer = state.symbols[key]
            constructor = producer['kind'] == 'CONSTRUCTOR'
            if (key != current and index.accessible(key, constructor=constructor)
                    and (constructor or producer.get('static')
                         or not index.assignable(type_, producer['owner']))):
                return True
        children = index.children_by_parent.get(type_, set()) - seen
        seen.update(children)
        pending.extend(sorted(children))
    return False


def bind_operation(router, state, *, goal, payload, nodes, source_units, pinned_source,
                   read_lookup, instruction, save_author, operation_scope='member', remaining_steps=None):
    op = goal['action']
    if input_use_count(nodes, goal['node_id']) > 1 and op not in VALUE_READS:
        # A stale operation draft cannot bypass the current slot's shape.
        return {'action': 'resolve_shared_input'}
    kinds = (API_KINDS[op],) if op in API_KINDS else ('CLASS',)
    requirements = pending_input_contracts(nodes, payload['declaration'], state.symbols,
                                           replacing=goal['node_id']).get(goal['node_id'], ())
    current_member = payload['declaration']['symbol_id']
    rejected_symbols = set((state.selection_goal or {}).get('rejected_symbol_refs', ()))
    rejected_symbols.update(state.rejected_apis(goal['node_id']))
    previous = next((node for node in nodes if node['node_id'] == goal['node_id']), None)
    previous_api = previous['attributes'].get('symbol_ref') if previous is not None and previous['op'] == op else None
    retained_api = (state.selection_goal or {}).get('retained_api') if op == 'call' else None
    if previous_api in state.symbols and not previous['input_refs']:
        # The same callable cannot change a zero-input operation.
        rejected_symbols.add(previous_api)

    def fits(type_):
        return result_fits(type_, requirements, state.evidence_index)

    from functools import partial
    missing_host_receiver = (op in {'call', 'field'} and operation_scope != 'member'
        and payload['declaration'].get('static')
        and not _has_host_receiver(state, nodes, payload['declaration'], goal['node_id']))
    usable_api = partial(_usable_api_candidate, op=op, kinds=kinds,
                         current_member=current_member, rejected_symbols=rejected_symbols,
                         state=state, fits=fits, requirements=requirements,
                         purpose=goal["purpose"], missing_host_receiver=missing_host_receiver,
                         retained_api=retained_api)

    # Retrieval must describe the specific Java dependency, not the full game
    # story. Narrative terms such as "fight aliens / colonize planets" diluted
    # registration-method ranking in the production trace.
    purpose = '\n'.join(dict.fromkeys(str(value) for value in (
        goal['purpose'],
        *[row.get('expected_type', '') for row in requirements],
        *[row.get('expected_element_type', '') for row in requirements],
        *[value for row in requirements for value in row.get('expected_types', ())],
        *[value for row in requirements for value in row.get('allowed_types', ())],
    ) if value))
    # A literal is a typed value, not an API lookup. The prior search paged
    # 33,169 unrelated classes before writing a java.lang.String literal.
    resolve_symbols = op in SYMBOL_BOUND_OPERATIONS and op != 'literal' and not retained_api
    preferred_field = (state.selection_goal or {}).get('preferred_api') if op == 'field' else None
    if preferred_field in state.symbols:
        resolve_symbols = False

    def prepare_selection():
        rejected_symbols.update(state.rejected_apis(goal['node_id']))
        if not resolve_symbols:
            return
        selection = None
        if op in API_KINDS:
            fields = {'mode', 'expected_type', 'expected_types', 'allowed_types',
                      'expected_element_type', 'required_shape'}
            excluded = rejected_symbols | ({current_member} if op == 'call' else set())
            if missing_host_receiver:
                excluded.update(key for key in state.evidence_index.by_owner[state.owner]
                                if not state.symbols[key].get('static'))
            selection = {'contracts': [{key: value for key, value in row.items() if key in fields}
                                       for row in requirements],
                         'excluded_symbols': sorted(excluded),
                         'constructor_result': op == 'new'}
        # Apply the real slot contract before selecting representatives or
        # scopes. Filtering an incompatible page afterwards made a healthy
        # classpath look empty to the small author.
        state.prepare_symbols(purpose, kinds=kinds, preserve_scope=True, selection=selection)

    prepare_selection()
    save_author()
    draft = state.operation_draft
    saved_binding = draft.get('binding_choice', {})
    saved_key = saved_binding.get('symbol_ref')
    if (saved_binding.get('action') == 'api' and (saved_key not in state.symbols
            or not usable_api(saved_key, state.symbols[saved_key]))):
        draft.pop('binding_choice')
        draft.pop('api_operands', None)
        save_author()
    while True:
        evidence = state.symbol_lookup
        visible = {row['symbol_id']: row for row in [*evidence.get('matches', ()), *state.memory.visible_symbols()]}
        selected = draft.get('binding_choice', {}).get('symbol_ref') or draft.get('binding_choice', {}).get('type_ref')
        if selected in state.symbols:
            visible[selected] = symbol_record(selected, state.symbols[selected])
        if preferred_field in state.symbols:
            visible[preferred_field] = symbol_record(preferred_field, state.symbols[preferred_field])
        if retained_api in state.symbols:
            visible[retained_api] = symbol_record(retained_api, state.symbols[retained_api])
        matches = [row for row in visible.values() if usable_api(row['symbol_id'], row)]
        if op in API_KINDS:
            local_keys = set(state.declaration_ids[-RECENT_SIZE:])
            if state.lookup.get('kind') == 'declarations':
                local_keys.update(row['symbol_id'] for row in state.lookup.get('declarations', ()))
            shown = {row['symbol_id'] for row in matches}
            for key in sorted(local_keys - shown):
                row = state.symbols[key]
                if usable_api(key, row):
                    matches.append(symbol_record(key, row))
            if op == 'constructor_call':
                declaration = payload['declaration']
                parent = declaration.get('class_superclass') or state.symbols[state.owner].get('superclass') or 'java.lang.Object'
                matches = [row for row in matches if row['owner'] in {state.owner, parent}
                           and row['symbol_id'] != declaration['symbol_id']]
                # The selected header and own declaration set already prove
                # these exact constructor owners; no guessed-name search.
                shown = {row['symbol_id'] for row in matches}
                for key, row in state.symbols.items():
                    if (key not in shown and key != declaration['symbol_id'] and row.get('kind') == 'CONSTRUCTOR'
                            and row['owner'] in {state.owner, parent}
                            and usable_api(key, row)):
                        matches.append(symbol_record(key, row))
        if kinds == ('CLASS',):
            # A previously selected API's input signature is already actual
            # type evidence, including callback interfaces not on this page.
            required_types = {row['expected_type'].split('[', 1)[0] for row in requirements if row.get('expected_type')}
            required_types.update(value.split('[', 1)[0] for row in requirements for value in row.get('expected_types', ()))
            shown = {row['symbol_id'] for row in matches}
            matches.extend(symbol_record(key, state.symbols[key]) for key in sorted(required_types - shown)
                           if state.symbols.get(key, {}).get('kind') == 'CLASS' and state.evidence_index.accessible(key))
        if op in API_KINDS and not matches and max(len(state.requests), state.operation_reads) >= MAX_OPERATION_EVIDENCE_READS:
            # No verified API found in this evidence window. Return to the
            # operation selector instead of reading 484,405 candidates forever.
            # The author checkpoints this rejection and tries another operation.
            return None
        if retained_api and not matches:
            return None
        branches = operation_context_branches(state, nodes=nodes, source_units=source_units,
                                             pinned_source=pinned_source,
                                             resolve_symbols=resolve_symbols)
        branches.extend(dependency_revision_schema(state, nodes, operation_scope=operation_scope))
        if op in API_KINDS:
            if matches:
                candidates = [row['symbol_id'] for row in matches]
                api_branches = []
                for row in matches:
                    count = len(api_input_slots(op, row, state.owner, state.symbols))
                    api_branches.append(action_schema('api', {
                        'symbol_ref': {'const': row['symbol_id']},
                        'intended_contribution': ID,
                        'input_purposes': {'type': 'array', 'items': ID,
                                           'minItems': count, 'maxItems': count},
                    }))
                branches[0:0] = api_branches
                # Reject just the incompatible symbol; a different callable
                # remains eligible for the same call/new/field operation.
                if not retained_api:
                    branches.append(action_schema('reject_api', {
                        'symbol_ref': {'enum': candidates},
                        'reason': ID,
                    }))
        elif op == 'lambda':
            functional = [row['symbol_id'] for row in matches
                          if 'functional_parameters' in row and fits(row['symbol_id'])]
            if functional:
                branches.insert(0, action_schema('functional_type', {'type_ref': {'enum': functional}}))
        elif op in TYPE_BOUND_OPERATIONS:
            branches[0:0] = type_binding_branches(state,
                available_types(state, nodes, payload['declaration'], requirements), requirements, op)
        else:
            branches.insert(0, action_schema('write'))
        if op in RESELECTABLE_OPERATIONS:
            branches.append(action_schema('compose_locally', {'reason': ID}))
        if not branches:
            # A type/callback-specific choice without verified evidence must
            # return to operation selection instead of failing the entire mod.
            if op == 'lambda' or op in TYPE_BOUND_OPERATIONS:
                return None
            raise ValueError('CONSTRUCTION_OPERATION_EVIDENCE_MISSING: ' + op)
        schema = {'oneOf': branches}
        if op in API_KINDS:
            print('CONSTRUCTION API CANDIDATES: ' + json.dumps({
                'node_id': goal['node_id'], 'operation': op,
                'current_member_excluded': current_member if op == 'call' else None,
                'candidate_count': len(matches),
                'selected_page_names': [row['symbol_id'] for row in matches[:8]],
                'evidence_reads': max(len(state.requests), state.operation_reads),
            }, ensure_ascii=False), flush=True)
        current = {**payload, 'operation_context_phase': 'bind', 'operation_goal': goal,
                   **state.payload(choice_actions(schema), **{key: payload['construction_state'][key]
                       for key in ('current_member', 'graph', 'sources') if key in payload['construction_state']}),
                   'api_candidates': [{'signature': row,
                                       'signature_inputs': api_input_slots(op, row, state.owner, state.symbols)}
                                      if op in API_KINDS else {'signature': row} for row in matches],
                   'provisional_parent_strategies': dependency_revision_choices(state, nodes, operation_scope=operation_scope)}
        automatic_api = None
        if (preferred_field in {row['symbol_id'] for row in matches}
                and not api_input_slots(op, state.symbols[preferred_field], state.owner, state.symbols)):
            automatic_api = {'action': 'api', 'symbol_ref': preferred_field,
                             'intended_contribution': 'Read the uniquely selected target static field as this input value.',
                             'input_purposes': []}
        # A single real, semantically admissible zero-input method requires
        # neither more retrieval nor another small-model choice.
        if (automatic_api is None and op == 'call' and len(matches) == 1
                and not api_input_slots(op, matches[0], state.owner, state.symbols)):
            automatic_api = {
                'action': 'api', 'symbol_ref': matches[0]['symbol_id'],
                'intended_contribution': goal['purpose'],
                'input_purposes': [],
            }
        saved_choice = draft.get('binding_choice')
        choice = (saved_choice or automatic_api
                  or _automatic_literal_type(op, requirements, branches)
                  or ask(router, 'construction_operation_bind', current, schema,
            'Resolve only this selected operation. Select the real API whose behavior and signature '
            'fit operation_goal, or read a returned source/type/configuration pointer to resolve a '
            'specific missing fact. For api, state intended_contribution to the immutable required_task '
            'through this local slot, and one concrete value purpose for every signature_inputs entry '
            'in its exact input_index order. A receiver purpose names the needed object value; an '
            'argument purpose names the needed argument value. These are model-authored, unverified '
            'claims, not proof from a method name or a successful partial admission. '
            'scopes selects a real package/type branch by meaning when '
            'the right API is not on the current page. API names are returned candidates, not search guesses. '
            'When this operation can be written, select api, write_type, functional_type or write now. '
            'Do not search for a ready-made implementation of custom gameplay. If this selected '
            'candidate is semantically incorrect or its input cannot be constructed, reject_api '
            'rejects only that exact symbol; continue with other actual candidates. If the entire '
            'abstraction is unsuitable, compose_locally returns the same missing slot to Java '
            'operation selection. Explain the missing behavior and decompose it into concrete '
            'smaller steps using inspected APIs and supported local operations. This does not '
            'prove an API is absent and does not implement the slot. Never substitute a null, '
            'constant success or empty block for the required effect. '
            'write_type binds an actual base type plus array dimensions; new_array also binds sized/initializer form. '
            'If the parent API creates an input which does not serve the requested behavior or '
            'cannot be obtained here, reconsider_parent selects that actual parent for replacement. '
            'Partial admission is provisional; it does not prove its inputs are constructible. '
            'Outside compose_locally or reconsider_parent, another operation is chosen '
            'only after this node is written. ' + instruction))
        if choice is automatic_api:
            draft['binding_author'] = (
                'host_static_provider' if op == 'field' else 'host_unique_semantic_api'
            )
        elif not saved_choice:
            draft.pop('binding_author', None)
        if choice['action'] == 'reject_api':
            from .fixed_template_generation import _validate_native_arguments
            _validate_native_arguments(choice, schema)
            state.reject_api(goal['node_id'], choice['symbol_ref'], choice['reason'])
            prepare_selection()
            save_author()
            continue
        if choice['action'] == 'compose_locally':
            from .fixed_template_generation import _validate_native_arguments
            _validate_native_arguments(choice, schema)
            state.reject_operation(goal, choice['reason'])
            save_author()
            return None
        if choice['action'] == 'reconsider_parent':
            from .fixed_template_generation import _validate_native_arguments
            _validate_native_arguments(choice, schema)
            return dict(choice)
        if choice['action'] in {'api', 'write', 'write_type', 'functional_type'}:
            from .fixed_template_generation import _validate_native_arguments
            _validate_native_arguments(choice, schema)
            draft['binding_choice'] = dict(choice)
            save_author()
            break
        read_lookup(choice)
        save_author()
    if op in API_KINDS:
        key = choice['symbol_ref']
        row = state.symbols[key]
        slots = api_input_slots(op, row, state.owner, state.symbols)
        current['selected_api'] = symbol_record(key, row)
        slots = [{**slot, 'value_purpose': purpose}
                 for slot, purpose in zip(slots, choice['input_purposes'], strict=True)]
        if row.get('host_state_context_parameter'):
            slots[-1]['host_required_parameter'] = row['host_state_context_parameter']
        current['api_use_claim'] = api_use_claim(op, choice, author=draft.get('binding_author', 'model'))
        focus_selected_api_memory(state, key)
        refs, leaves, revisions = _bind_operands(router, state, current, goal, nodes, slots, save_author,
            previous_inputs=previous['input_refs'] if previous_api == key else ())
        attrs = {'symbol_ref': key}
        result = row['return_type']
        if op == 'constructor_call':
            attrs['target'] = 'this' if row['owner'] == state.owner else 'super'
            result = 'void'
        elif op == 'new':
            result = row['owner']
        return {'node_id': goal['node_id'], 'input_refs': refs, 'typed_result': result,
                'attributes': attrs, 'bound_inputs': leaves, 'operand_revisions': revisions}
    elif op == 'block':
        minimum = int(bool(state.operation_rejections or (operation_scope == 'source_effect' and not requirements)))
        slots = _block_operand_plan(router, state, current, goal, save_author,
                                    minimum=minimum, remaining_steps=remaining_steps)
        refs, leaves, _ = _bind_operands(router, state, current, goal, nodes, slots, save_author, control=True)
        return {'node_id': goal['node_id'], 'input_refs': refs, 'typed_result': 'void',
                'attributes': {}, 'bound_inputs': leaves}
    else:
        schema = operation_schema(op, node_ids=(row['node_id'] for row in nodes))
        schema['properties']['node_id'] = {'const': goal['node_id']}
        from .construction_declaration_choices import string_excluding
        from .construction_operation_choices import NODE_ID_ALPHABET
        schema['properties']['input_refs']['items'] = string_excluding(
            forbidden_input_references(nodes, goal['node_id'], declaration=payload['declaration'],
                                       symbols=state.symbols), alphabet=NODE_ID_ALPHABET)
        types = available_types(state, nodes, payload['declaration'], requirements)
        selected_type = None
        if op in TYPE_BOUND_OPERATIONS:
            selected_type = choice['base_type'] + '[]' * choice['array_dimensions']
            types.add(selected_type)
        nonvoid = sorted(types - {'void'})
        result_types = sorted(type_ for type_ in types if fits(type_))
        # Statement nodes' void result describes syntax; declarations still
        # carry the actual local type. Consumer expression contracts constrain
        # only value-producing nodes.
        schema['properties']['typed_result'] = {'enum': result_types}
        attrs = schema['properties']['attributes']['properties']
        from .construction_lexical import declared_names_at_slot
        from .construction_declaration_choices import identifier_schema
        declared_names = declared_names_at_slot(nodes, payload['declaration'], state.symbols, goal['node_id'])
        if op in {'declare', 'foreach'}:
            attrs['name'] = identifier_schema(declared_names)
        operators = {
            'binary': ['==', '!=', '&&', '||', '+', '-', '*', '/', '%', '<', '>', '<=', '>=', '&', '|', '^', '<<', '>>', '>>>'],
            'unary': ['!', '+', '-', '~'],
        }
        if op in operators:
            attrs['operator'] = {'enum': operators[op]}
        if op in {'literal', 'parameter', 'local', 'declare', 'binary', 'unary', 'assign',
                  'cast', 'array_get', 'new_array', 'ternary', 'lambda'}:
            result_types = [type_ for type_ in result_types if type_ != 'void']
            schema['properties']['typed_result'] = {'enum': result_types}
        if selected_type is not None:
            result_types = [selected_type]
            schema['properties']['typed_result'] = {'const': selected_type}
        for field in ('type_ref', 'element_type'):
            if field in attrs:
                attrs[field] = {'enum': nonvoid}
        if op in {'block', 'return', 'if', 'while', 'for', 'do_while', 'foreach', 'switch',
                  'throw', 'try', 'synchronized', 'break', 'continue'}:
            schema['properties']['typed_result'] = {'const': 'void'}
        elif op == 'this':
            schema['properties']['typed_result'] = {'const': state.owner}
        elif op == 'array_length':
            schema['properties']['typed_result'] = {'const': 'int'}
        elif op == 'instanceof':
            schema['properties']['typed_result'] = {'const': 'boolean'}
        elif op == 'lambda':
            key = choice['type_ref']
            row = state.symbols[key]
            schema['properties']['typed_result'] = {'const': key}
            schema['properties']['input_refs'].update(minItems=1, maxItems=1)
            prefix = 'lambda_' + hashlib.sha256(goal['node_id'].encode()).hexdigest()[:16] + '_arg'
            while any(prefix + str(index) in declared_names for index in range(len(row['functional_parameters']))):
                prefix += '_'
            attrs['parameters'] = {'const': [prefix + str(index) for index in range(len(row['functional_parameters']))]}
            current['functional_signature'] = symbol_record(key, row)
        if op in {'literal', 'parameter', 'local', 'this', 'break', 'continue'}:
            schema['properties']['input_refs'].update(minItems=0, maxItems=0)
        if op in {'parameter', 'local'}:
            write_operator = next((row['write_operator'] for row in requirements if 'write_operator' in row), None)
            values = named_values(nodes, payload['declaration'], state.symbols, node_id=goal['node_id'],
                                  assignment_operator=write_operator)[op]
            variants = []
            from copy import deepcopy
            for name, type_ in values:
                if not fits(type_):
                    continue
                baseline = state.operand_revisions.get(goal['node_id']) or previous
                if (baseline and baseline['op'] == op and baseline['typed_result'] == type_
                        and baseline['attributes']['name'] == name):
                    continue
                branch = deepcopy(schema)
                branch['properties']['typed_result'] = {'const': type_}
                branch['properties']['attributes']['properties']['name'] = {'const': name}
                variants.append(branch)
            if not variants:
                return None
            schema = {'oneOf': variants}
        if op == 'cast':
            from copy import deepcopy
            variants = []
            for type_ in result_types:
                if type_ == 'void':
                    continue
                branch = deepcopy(schema)
                branch['properties']['typed_result'] = {'const': type_}
                branch['properties']['attributes']['properties']['type_ref'] = {'const': type_}
                variants.append(branch)
            schema = {'oneOf': variants}
        if op == 'new_array':
            sized = choice['sized']
            attrs['sized'] = {'const': sized}
            attrs['element_type'] = {'const': choice['base_type'] if sized else selected_type[:-2]}
            if sized:
                schema['properties']['input_refs'].update(minItems=choice['array_dimensions'], maxItems=choice['array_dimensions'])
        if op == 'literal':
            from copy import deepcopy
            variants = []
            needs_instance = any(row.get('requires_instance') for row in requirements)
            for type_ in result_types:
                value = None
                if type_ == 'boolean':
                    value = {'type': 'boolean'}
                elif type_ in {'byte', 'short', 'int', 'long'}:
                    bits = {'byte': 8, 'short': 16, 'int': 32, 'long': 64}[type_]
                    value = {'type': 'integer', 'minimum': -(2 ** (bits - 1)), 'maximum': 2 ** (bits - 1) - 1}
                elif type_ in {'float', 'double'}:
                    value = {'type': 'number'}
                elif type_ == 'char':
                    value = {'type': 'string', 'minLength': 1, 'maxLength': 1}
                elif type_ == 'java.lang.String':
                    value = dict(TEXT)
                    if not needs_instance:
                        value = {'anyOf': [value, {'type': 'null'}]}
                elif type_ != 'void' and not needs_instance:
                    value = {'type': 'null'}
                if value is not None:
                    baseline = state.operand_revisions.get(goal['node_id']) or previous
                    if baseline and baseline['op'] == op and (baseline['typed_result'] == type_
                            or baseline['attributes']['value'] is None):
                        value = _exclude_literal(value, baseline['attributes']['value'])
                        if value is None:
                            continue
                    branch = deepcopy(schema)
                    branch['properties']['typed_result'] = {'const': type_}
                    branch['properties']['attributes']['properties']['value'] = value
                    variants.append(branch)
            if not variants:
                return None
            schema = {'oneOf': variants}
        if op == 'assign':
            if 'assignment_shape' not in draft:
                shapes = [obj({'target_type': {'const': type_}, 'operator': {'enum': [operator
                    for operator in ASSIGNMENT_OPERATORS
                    if assignment_value_fits(state.evidence_index.assignable, type_, type_, operator)]}})
                    for type_ in result_types]
                if not shapes:
                    return None
                draft['assignment_shape'] = ask(router, 'construction_assignment_shape', {
                    'operation_goal': goal, 'visible_values': current.get('named_values', {}),
                    'required_result': requirements,
                }, {'oneOf': shapes}, 'Choose the type of the storage being written and its assignment operator. '
                    'The host binds the writable destination and the value independently.')
                save_author()
            shape = draft['assignment_shape']
            return _bind_structured_operands(router, state, current, goal, nodes, result=shape['target_type'],
                attrs={'operator': shape['operator']}, roles=('assignment_target', 'assigned_value'),
                save_author=save_author)
        if op in _CONTROL_ROLES:
            if 'control_shape' not in draft:
                if op == 'if':
                    shape_schema = obj({'has_else': {'type': 'boolean'}})
                elif op == 'foreach':
                    shape_schema = obj({'name': attrs['name'], 'element_type': attrs['element_type']})
                else:
                    shape_schema = None
                draft['control_shape'] = (ask(router, 'construction_control_shape', {
                    'operation': op, 'purpose': goal['purpose'], 'visible_values': current.get('named_values', {}),
                }, shape_schema, 'Choose the structural metadata for this control statement. '
                                 'The host binds its values and executable children separately.')
                    if shape_schema is not None else {})
                save_author()
            shape = draft['control_shape']
            roles = _CONTROL_ROLES[op]
            if op == 'if':
                if shape['has_else']:
                    roles = (*roles, 'else')
                shape = {}
            result = 'void'
            if op == 'lambda':
                result = schema['properties']['typed_result']['const']
                shape = {'parameters': attrs['parameters']['const']}
            return _bind_structured_operands(router, state, current, goal, nodes, result=result,
                                             attrs=shape, roles=roles, save_author=save_author)
        arities = {'binary': (2, 2), 'unary': (1, 1), 'cast': (1, 1),
                   'instanceof': (1, 1), 'array_get': (2, 2), 'array_length': (1, 1),
                   'ternary': (3, 3), 'declare': (0, 1), 'return': (0, 1), 'throw': (1, 1)}
        if operation_scope == 'single_value':
            arities['return'] = (1, 1)
        if op in {'switch', 'try'}:
            from .construction_sequence import sequence_item, unused_integer_labels
            sequence_options = dict(nodes=nodes, source_units=source_units, pinned_source=pinned_source,
                read_lookup=read_lookup, save_author=save_author, instruction=instruction,
                resolve_symbols=resolve_symbols)
            if op == 'switch':
                selector_types = ['byte', 'short', 'char', 'int']
                if 'java.lang.String' in state.symbols:
                    selector_types.append('java.lang.String')
                selector = draft.get('selector_type')
                if selector is None:
                    selected = sequence_item(router, state, 'construction_switch_selector_type', current,
                        {'select_type': {'selector_type': {'enum': selector_types}}}, [], **sequence_options)
                    selector = selected['selector_type']
                    draft['selector_type'] = selector
                    save_author()
                if selector not in selector_types:
                    raise ValueError('CONSTRUCTION_SWITCH_TYPE')
                if selector == 'java.lang.String':
                    literal = {'type': 'string'}
                elif selector == 'char':
                    from .native_string_exclusions import BMP_SCALAR_PATTERN
                    literal = {'type': 'string', 'minLength': 1, 'maxLength': 1, 'pattern': BMP_SCALAR_PATTERN}
                else:
                    bits = {'byte': 8, 'short': 16, 'int': 32}[selector]
                    literal = {'type': 'integer', 'minimum': -(2 ** (bits - 1)), 'maximum': 2 ** (bits - 1) - 1}
                if 'switch_shape' not in draft:
                    count = {'type': 'integer', 'minimum': 0}
                    if remaining_steps is not None:
                        count['maximum'] = max(0, remaining_steps) + len(nodes)
                    if selector == 'byte':
                        count['maximum'] = min(256, count.get('maximum', 256))
                    draft['switch_shape'] = ask(router, 'construction_switch_shape', {
                        'purpose': goal['purpose'], 'selector_type': selector,
                    }, obj({'value_case_count': count, 'default_case': {'type': 'boolean'}}),
                        'Count the distinct value labels required by this switch and decide if it needs '
                        'a default. The host will ask for exactly that many labels.')
                    save_author()
                shape = draft['switch_shape']
                labels = draft.setdefault('labels', [])
                while len(labels) < shape['value_case_count']:
                    available_literal = ({**literal, 'not': {'enum':
                        [row['value'] for row in labels if row['kind'] == 'value']}}
                        if selector in {'char', 'java.lang.String'} else
                        unused_integer_labels(literal['minimum'], literal['maximum'],
                                              [row['value'] for row in labels if row['kind'] == 'value']))
                    if available_literal is None:
                        raise ValueError('CONSTRUCTION_SWITCH_CASES')
                    label = ask(router, 'construction_switch_label', {
                        'purpose': goal['purpose'], 'selector_type': selector,
                        'position': len(labels), 'total_value_labels': shape['value_case_count'],
                        'previous_labels': labels[-RECENT_SIZE:],
                    }, obj({'value': available_literal}),
                        'Give the next distinct value label in the required switch. Use an actual '
                        'domain value for this selector.')
                    labels.append({'kind': 'value', 'value': label['value']})
                    save_author()
                cases = [*labels, {'kind': 'default'}] if shape['default_case'] else list(labels)
                control_attributes = {'selector_type': selector, 'cases': cases}
            else:
                throwable_types = sorted(key for key, row in state.symbols.items()
                    if row.get('kind') == 'CLASS' and state.evidence_index.accessible(key)
                    and state.evidence_index._subtype(key, 'java.lang.Throwable'))
                catches = draft.setdefault('catches', [])
                while not draft.get('catches_finished'):
                    available = [type_ for type_ in throwable_types if not any(
                        state.evidence_index._subtype(type_, catch['type_ref']) for catch in catches)]
                    actions = {'finish_catches': {'finally': {'type': 'boolean'} if catches else {'const': True}}}
                    if available:
                        actions['catch'] = {
                            'name': identifier_schema(declared_names), 'type_ref': {'enum': available}}
                    catch = sequence_item(router, state, 'construction_try_catch_next',
                        {**current, 'catch_count': len(catches), 'recent_catches': catches[-RECENT_SIZE:]},
                        actions, catches, **sequence_options)
                    if catch['action'] == 'finish_catches':
                        draft['catches_finished'], draft['finally'] = True, catch['finally']
                        save_author()
                        break
                    catches.append({'name': catch['name'], 'type_ref': catch['type_ref']})
                    save_author()
                control_attributes = {'catches': catches, 'finally': draft['finally']}
            if op == 'switch':
                slots = [{'input_index': 0, 'role': 'selector',
                          'allowed_types': [selector],
                          'value_purpose': ('Read the value that selects a branch for ' + goal['purpose'])}]
                for index, label in enumerate(cases, 1):
                    description = 'default branch' if label['kind'] == 'default' else f"case {label['value']!r}"
                    slots.append({'input_index': index, 'role': 'case_body',
                                  'case_label': label,
                                  'value_purpose': (f'Implement {description} for ' + goal['purpose'])})
            else:
                bodies = [('try_body', 'Execute the guarded body', {})]
                bodies.extend(('catch_body', f"Handle {handler['type_ref']}", {'catch': handler})
                              for handler in catches)
                if control_attributes['finally']:
                    bodies.append(('finally_body', 'Execute cleanup on exit', {}))
                slots = [{'input_index': index, 'role': role,
                          'value_purpose': (description + ' for ' + goal['purpose']), **details}
                         for index, (role, description, details) in enumerate(bodies)]
            refs, leaves, _ = _bind_operands(router, state, current, goal, nodes, slots, save_author, control=True)
            return {'node_id': goal['node_id'], 'input_refs': refs, 'typed_result': 'void',
                    'attributes': control_attributes, 'bound_inputs': leaves}
        if op in arities:
            minimum, maximum = arities[op]
            for branch in schema.get('oneOf', [schema]):
                branch['properties']['input_refs'].update(minItems=minimum, maxItems=maximum)
        if op == 'new_array' and not choice['sized']:
            from .construction_sequence import sequence_item
            references = draft.setdefault('input_refs', [])
            while not draft.get('inputs_finished'):
                actions = {'input': {'node_ref': schema['properties']['input_refs']['items'], 'purpose': ID},
                           'finish_inputs': {}}
                reference = sequence_item(router, state, 'construction_' + op + '_input_next',
                    {**current, 'input_count': len(references), 'recent_input_refs': references[-RECENT_SIZE:]},
                    actions, references, nodes=nodes, source_units=source_units, pinned_source=pinned_source,
                    read_lookup=read_lookup, save_author=save_author,
                    instruction='Choose one actual or forward input node reference in execution order. '
                    'Give that child its own concrete implementation purpose, not the whole gameplay '
                    'description. Decompose rejected API searches into smaller executable steps. '
                    'Finish only after every required step has a reference. ' + instruction)
                if reference['action'] == 'finish_inputs':
                    draft['inputs_finished'] = True
                    save_author()
                    break
                state.remember_node_purpose(reference['node_ref'], reference['purpose'])
                references.append(reference['node_ref'])
                save_author()
            schema['properties']['input_refs'] = {'const': references}
    return dict(ask(router, 'construction_operation_' + op,
        {**current, 'operation_context_phase': 'write',
         'previous_operand': state.operand_revisions.get(goal['node_id']) or previous,
         **state.payload(choice_actions(schema, default_action='write_' + op),
            **{key: payload['construction_state'][key] for key in ('current_member', 'graph', 'sources')
               if key in payload['construction_state']})}, schema, instruction))
