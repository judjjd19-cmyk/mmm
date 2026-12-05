"""Host-owned operation observations and exact single-node graph revisions."""
from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy


def graph_digest(nodes):
    return hashlib.sha256(json.dumps(nodes, ensure_ascii=False, sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def operation_identity(nodes, key, known=None):
    """Compare actual operations and operands independently of node IDs."""
    identities = {} if known is None else known
    pending = [(key, False)]
    while pending:
        current, children_ready = pending.pop()
        if current in identities:
            continue
        row = nodes.get(current)
        if row is None:
            identities[current] = graph_digest(['missing', current])
        elif children_ready or not row['input_refs']:
            identities[current] = graph_digest([row['op'], row['typed_result'], row['attributes'],
                                                [identities[ref] for ref in row['input_refs']]])
        else:
            pending.append((current, True))
            pending.extend((ref, False) for ref in row['input_refs'] if ref not in identities)
    return identities[key]


def repeated_source_call(checked, roots, previously_validated, *, authorized_repeat=None):
    """Identify a newly resolved adjacent call whose actual inputs are unchanged."""
    ready = set(checked.validated_node_ids)
    new_calls = ready - set(previously_validated)
    pairs = [(prior, current) for prior, current in zip(roots, roots[1:])
             if prior in ready and current in new_calls and prior != authorized_repeat
             and checked.nodes[prior]['op'] == checked.nodes[current]['op'] == 'call'
             and checked.nodes[prior]['attributes'] == checked.nodes[current]['attributes']]
    identities = {}
    return next((current for prior, current in pairs
                 if operation_identity(checked.nodes, prior, identities)
                 == operation_identity(checked.nodes, current, identities)), None)


def consumer_ancestors(nodes, node_id):
    """Nearest existing strategies which depend on this input, in graph order."""
    consumers = {}
    for node in nodes:
        for ref in node['input_refs']:
            consumers.setdefault(ref, []).append(node['node_id'])
    seen, pending, result = {node_id}, [node_id], []
    for current in pending:
        for parent in consumers.get(current, ()):
            if parent not in seen:
                seen.add(parent)
                pending.append(parent)
                result.append(parent)
    return result


def unresolved_api_cycle_parent(nodes, candidate, *, previous_validation, candidate_validation):
    """Find a repeated unresolved API dependency, not a repeated sibling call.

    A new expression which repeats an ancestor's exact API and leaves its
    own dependencies unresolved has extended the same provisional branch.
    Only progress on the candidate's own inputs can justify extending that
    branch. Newly validated unrelated nodes do not resolve its dependencies.
    Closed nested calls and independently grounded repeated calls remain legal.
    """
    key = candidate.get('node_id')
    symbol = candidate.get('attributes', {}).get('symbol_ref')
    if not symbol or key not in candidate_validation.deferred_node_ids:
        return None
    by_id = {row['node_id']: row for row in nodes}
    # Bound inputs may be newly emitted alongside the candidate, so keep
    # their IDs even if they are not yet in the original graph.
    inputs, pending = set(), list(candidate.get('input_refs', ()))
    while pending:
        ref = pending.pop()
        if ref in inputs:
            continue
        inputs.add(ref)
        pending.extend(by_id.get(ref, {}).get('input_refs', ()))
    newly_validated = set(candidate_validation.validated_node_ids) - set(previous_validation.validated_node_ids)
    if newly_validated & inputs:
        return None
    deferred = set(previous_validation.deferred_node_ids)
    for parent in consumer_ancestors(nodes, key):
        row = by_id[parent]
        if (parent in deferred and row['op'] == candidate['op']
                and row['attributes'].get('symbol_ref') == symbol):
            return parent
    return None


def value_revision_target(nodes, node_id):
    """Resolve the structural single-value return to its exact producer slot."""
    row = next((node for node in nodes if node['node_id'] == node_id), None)
    if row is None or row['op'] != 'return':
        return node_id
    if len(row['input_refs']) != 1:
        raise ValueError('CALLBACK_TYPED_SINGLE_VALUE_REQUIRED')
    return row['input_refs'][0]


def replace_node(nodes, replacement):
    """Keep original roots/shared inputs; remove only newly orphaned descendants."""
    by_id = {node['node_id']: node for node in nodes}
    key = replacement['node_id']
    if key not in by_id:
        raise ValueError('CONSTRUCTION_REVISION_TARGET_INVALID')
    if by_id[key] == replacement:
        raise ValueError('CONSTRUCTION_REVISION_NO_PROGRESS: ' + key)
    consumed = {ref for node in nodes for ref in node['input_refs']}
    roots = [node_id for node_id in by_id if node_id not in consumed]
    by_id[key] = replacement
    live, pending = set(), list(roots)
    while pending:
        current = pending.pop()
        if current in live or current not in by_id:
            continue
        live.add(current)
        pending.extend(by_id[current]['input_refs'])
    if key not in live:
        raise ValueError('CONSTRUCTION_REVISION_TARGET_UNREACHABLE')
    return tuple(deepcopy(by_id[node['node_id']]) for node in nodes if node['node_id'] in live)


def rejection(error, nodes, *, candidate=None, phase='partial'):
    diagnostic = str(error)
    if not diagnostic.startswith('CONSTRUCTION_'):
        raise error
    return {'status': 'rejected', 'phase': phase, 'graph_sha256': graph_digest(nodes),
            'node_id': getattr(error, 'node_id', None) or (candidate or {}).get('node_id'),
            'diagnostic': diagnostic,
            'rejected_node': deepcopy(candidate),
            'validated_node_count': 0, 'deferred_node_count': 0}


def admission(nodes, graph, node_id):
    return {'status': 'admitted', 'phase': 'partial', 'graph_sha256': graph_digest(nodes),
            'node_id': node_id, 'diagnostic': '', 'rejected_node': None,
            'validated_node_count': len(graph.validated_node_ids),
            'deferred_node_count': len(graph.deferred_node_ids)}


def validate_observation(record):
    if record is None:
        return
    fields = {'status', 'phase', 'graph_sha256', 'node_id', 'diagnostic', 'rejected_node',
              'validated_node_count', 'deferred_node_count'}
    if (not isinstance(record, dict) or set(record) != fields
            or record['status'] not in {'rejected', 'admitted'}
            or record['phase'] not in {'partial', 'complete'}
            or not isinstance(record['graph_sha256'], str)
            or not re.fullmatch(r'[a-f0-9]{64}', record['graph_sha256'])
            or (record['node_id'] is not None and (not isinstance(record['node_id'], str)
                or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,240}', record['node_id'])))
            or not isinstance(record['diagnostic'], str)
            or (record['rejected_node'] is not None and not isinstance(record['rejected_node'], dict))
            or any(type(record[key]) is not int or record[key] < 0
                   for key in ('validated_node_count', 'deferred_node_count'))):
        raise ValueError('CONSTRUCTION_OBSERVATION_INVALID')


def observation_view(record):
    """One local result, not a growing conversation or a repeated full graph."""
    if record is None:
        return None
    result = deepcopy(record)
    node = result.get('rejected_node')
    if node:
        refs = node.get('input_refs', [])
        node['input_ref_count'] = len(refs)
        node['input_refs'] = refs[:8]
        attributes = node.get('attributes', {})
        node['attribute_sequence_counts'] = {
            key: len(value) for key, value in attributes.items() if isinstance(value, list)}
        node['attributes'] = {key: value[:8] if isinstance(value, list) else value
                              for key, value in attributes.items()}
    result['meaning'] = ('A partial type/access check is not behavior or runtime verification. '
                         'Correct the diagnostic in the same slot; keep unrelated work.')
    return result
