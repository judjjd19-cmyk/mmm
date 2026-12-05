"""Mechanical input obligations derived from the accepted partial operation graph."""
from __future__ import annotations
from .java_operation_ir import (API_KINDS, ASSIGNMENT_TARGETS, FOR_HEADER_OPERATIONS, PRIMITIVES,
                                api_input_slots, assignment_value_fits, operation_input_mode)


def result_fits(type_, consumers, evidence_index):
    for row in consumers:
        if row['mode'] == 'expression' and type_ == 'void':
            return False
        if row.get('expected_type') and not evidence_index.assignable(type_, row['expected_type']):
            return False
        if row.get('expected_types') and not all(evidence_index.assignable(type_, value) for value in row['expected_types']):
            return False
        if row.get('allowed_types') and type_ not in row['allowed_types']:
            return False
        if row.get('assignment_target_type') and not assignment_value_fits(
                evidence_index.assignable, row['assignment_target_type'], type_, row['operator']):
            return False
        if row.get('required_shape') == 'array' and not type_.endswith('[]'):
            return False
        if row.get('required_shape') == 'reference' and type_ in PRIMITIVES:
            return False
        if row.get('required_shape') == 'iterable' and not (
                type_.endswith('[]') or evidence_index.assignable(type_, 'java.lang.Iterable')):
            return False
        if row.get('expected_element_type') and (
                (type_.endswith('[]') and not evidence_index.assignable(type_[:-2], row['expected_element_type']))
                or (not type_.endswith('[]') and row.get('required_shape') != 'iterable')):
            return False
    return True


def named_values(nodes, declaration, symbols, *, node_id=None, assignment_operator=None):
    from .construction_lexical import names_at_slot
    # A new root follows preceding roots. An input slot has only the names
    # visible in all its actual lexical contexts, never sibling callback names.
    slot = node_id if node_id is not None else '__construction_next_root__'
    while node_id is None and any(node['node_id'] == slot or slot in node['input_refs'] for node in nodes):
        slot += '_'
    return names_at_slot(nodes, declaration, symbols, slot, assignment_operator=assignment_operator)


def pending_input_contracts(nodes, declaration, symbols, *, replacing=None):
    # Replacing an existing node changes its own implementation, not its
    # enclosing lexical topology. Only contract derivation treats it as a hole.
    by_id = {row['node_id']: row for row in nodes if row['node_id'] != replacing}
    parents = {}
    for row in nodes:
        if row['node_id'] == replacing:
            continue
        for ref in row['input_refs']:
            parents.setdefault(ref, []).append(row)

    def returns_for(key):
        frontier, seen = [(key, 0)], set()
        nearest, results = None, set()
        while frontier:
            current, depth = frontier.pop(0)
            if current in seen or (nearest is not None and depth > nearest):
                continue
            seen.add(current)
            for parent in parents.get(current, ()):
                if parent['op'] == 'lambda':
                    nearest = depth
                    results.add(symbols.get(parent['typed_result'], {}).get('functional_return_type', 'void'))
                else:
                    frontier.append((parent['node_id'], depth + 1))
        return sorted(results or {declaration.get('return_type', 'void')})

    result = {}
    for node in nodes:
        if node['node_id'] == replacing:
            continue
        op, refs, attrs = node['op'], node['input_refs'], node['attributes']
        api_slots = (api_input_slots(op, symbols[attrs['symbol_ref']], declaration['owner'], symbols)
                     if op in API_KINDS else ())
        for index, ref in enumerate(refs):
            if ref in by_id:
                continue
            row = {'consumer': node['node_id'], 'operation': op, 'input_index': index,
                   'mode': operation_input_mode(op, index)}
            if index < len(api_slots):
                slot = api_slots[index]
                row['expected_type'] = slot['expected_type']
                if slot['role'] == 'receiver' or slot.get('enclosing_instance') or slot.get('requires_instance'):
                    row['requires_instance'] = True
            elif op == 'assign' and index == 0:
                row.update(allowed_operations=list(ASSIGNMENT_TARGETS), allowed_types=[node['typed_result']],
                           write_operator=attrs.get('operator', '='))
            elif op == 'assign':
                operator = attrs.get('operator', '=')
                if operator == '=':
                    row['expected_type'] = node['typed_result']
                else:
                    row.update(assignment_target_type=node['typed_result'], operator=operator)
            elif op == 'declare':
                row['expected_type'] = node['typed_result']
            elif (op in {'if', 'while', 'do_while', 'ternary'} and index == 0) or (op == 'for' and index == 1):
                row['allowed_types'] = ['boolean']
            elif op == 'return':
                row['expected_types'] = returns_for(node['node_id'])
            elif op == 'array_get':
                row['allowed_types'] = [node['typed_result'] + '[]'] if index == 0 else ['int', 'byte', 'short', 'char']
            elif op == 'new_array':
                if attrs.get('sized'):
                    row['allowed_types'] = ['int', 'byte', 'short', 'char']
                else:
                    row['expected_type'] = attrs['element_type']
            elif op == 'ternary' and index > 0:
                row['expected_type'] = node['typed_result']
            elif op == 'foreach' and index == 0:
                row.update(required_shape='iterable' if declaration.get('host_typed_generics') else 'array',
                           expected_element_type=attrs['element_type'])
            elif op == 'array_length':
                row['required_shape'] = 'array'
            elif op == 'switch' and index == 0:
                row['allowed_types'] = [attrs['selector_type']]
            elif op == 'switch' and index <= len(attrs['cases']):
                row['case_label'] = attrs['cases'][index - 1]
            elif op == 'synchronized' and index == 0:
                row.update(required_shape='reference', requires_instance=True)
            elif op == 'throw':
                row['expected_type'] = 'java.lang.Throwable'
            elif op == 'for' and index in FOR_HEADER_OPERATIONS:
                row['allowed_operations'] = list(FOR_HEADER_OPERATIONS[index])
            result.setdefault(ref, []).append(row)
    return result
