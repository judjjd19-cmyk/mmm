"""Typed producer ports bound to actual callback operands.

One requirement is not one value. A concrete value definition owns a
port, and an invocation is an ordered sequence of actual callback inputs.
These are host-side graph constraints, not text prompts or Java generation.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence

_IDENT = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_PRIMITIVES = frozenset({"boolean", "byte", "short", "int", "long", "char", "float", "double"})


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def unique_callback_arguments(declared, callback_params, symbols):
    """Resolve exactly one injective ABI mapping, with no invented operands.

    Prefer an exact type for each slot over a supertype conversion. If two
    callback operands still compete, do not choose by position or reuse a
    single object for two semantically distinct inputs. Explicitly bound
    operand identities can be added by an upstream contract in the future.
    """
    from .runtime_source_graph import _receiver_owners

    if not isinstance(declared, (list, tuple)):
        return None
    if len(declared) > len(callback_params):
        return None
    if not declared:
        return []
    if any(not isinstance(row, Mapping) or not isinstance(row.get("type"), str)
           or not isinstance(row.get("name"), str)
           or not _IDENT.fullmatch(row["name"]) for row in callback_params):
        return None
    if len({p["name"] for p in callback_params}) != len(callback_params):
        return None
    domains = []
    for required in declared:
        if not isinstance(required, str) or required in {"void", "java.lang.Object", "Object"}:
            return None
        exact = [i for i, row in enumerate(callback_params) if row["type"] == required]
        widened = [i for i, row in enumerate(callback_params)
                   if row["type"] not in _PRIMITIVES and required not in _PRIMITIVES
                   and required in _receiver_owners(row["type"], symbols)]
        domain = exact or widened
        if not domain:
            return None
        domains.append(domain)
    # Find one bipartite matching, then remove each matched edge in
    # turn. Any second complete matching proves ambiguity. This is polynomial
    # rather than enumerating exponentially many invalid assignments.
    order = sorted(range(len(domains)), key=lambda i: (len(domains[i]), i))

    def matching(forbidden=None):
        owner = {}
        def place(slot, visited):
            for index in domains[slot]:
                if (slot, index) == forbidden or index in visited:
                    continue
                visited.add(index)
                previous = owner.get(index)
                if previous is None or place(previous, visited):
                    owner[index] = slot
                    return True
            return False
        for slot in order:
            if not place(slot, set()):
                return None
        result = [None] * len(domains)
        for index, slot in owner.items():
            result[slot] = index
        return result

    chosen = matching()
    if chosen is None:
        return None
    if any(matching((slot, index)) is not None for slot, index in enumerate(chosen)):
        return None
    return chosen



def exact_value_port(unit, *, source_record, source_name, java_type):
    """Return a port only for the exact explicitly typed value-only atom.

    The accepted worksheet record must declare an output identity, result
    type and the hash of the precise value definition. No legacy prose,
    shared requirement ID, timer, network operation or side-effect
    obligation may become a value alias by a new model decision.
    """
    if not isinstance(unit, Mapping) or not isinstance(source_record, Mapping):
        return None
    record = unit.get("source_platform_record")
    atom = unit.get("source_platform_atomic")
    ref = unit.get("source_platform_record_ref")
    if (not isinstance(record, Mapping) or not isinstance(atom, Mapping)
            or source_record != {"record_ref": ref, "record": dict(record)}
            or not isinstance(ref, str) or not ref.startswith(
                ("resources_and_ui.registries[", "resources_and_ui.data_resources["))
            or atom.get("count") != 1 or atom.get("atomic_ref") != ref
            or "source_value" in record):
        return None
    port = record.get("source_output")
    if not isinstance(port, Mapping) or set(port) != {
            "kind", "name", "java_type", "definition_sha256"}:
        return None
    if (port["kind"] != "value_definition" or port["name"] != source_name
            or port["java_type"] != java_type
            or not isinstance(atom.get("source_text"), str)
            or port["definition_sha256"] != hashlib.sha256(
                atom["source_text"].encode()).hexdigest()):
        return None
    return _digest({"record_ref": ref, "record": record,
                    "atom": atom, "output": dict(port)})


def unique_argument_indices(declared, input_types, symbols):
    """The same graph binding for the inspected-rule and source-author routes."""
    return unique_callback_arguments(
        declared, [{"name": "arg" + str(i), "type": typ}
                   for i, typ in enumerate(input_types)], symbols)
