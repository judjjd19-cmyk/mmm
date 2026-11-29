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


def _compiled_projection_digest(plan, fact):
    from .runtime_registry_projection import _lower

    try:
        lowered = _lower(fact)
    except (KeyError, TypeError, ValueError):
        return None
    if any(key not in plan or plan[key] != value for key, value in lowered.items()):
        return None
    return lowered["clock_registry_projection_sha256"]


def _asset_projection_port(unit, record, atom, *, plan, fact, source_name, projections):
    """Reuse an exact value name on a single authoritative work unit."""
    from .source_platform_partitions import record_digest

    ref = unit["source_platform_record_ref"]
    if (not re.fullmatch(r"resources_and_ui\.assets\[\d+\]", ref)
            or not isinstance(record, Mapping) or record.get("kind") != "registry"
            or "source_value" in record or not isinstance(atom, Mapping)
            or atom.get("route") != "COMMON" or atom.get("execution_side") != "COMMON"):
        return None
    registry = fact.get("registry") or {}
    definition = registry.get("record")
    if not isinstance(definition, Mapping):
        return None
    requirement = record.get("source_requirement_id")
    if (not requirement or fact.get("original_requirement_id") != requirement
            or definition.get("source_requirement_id") != requirement
            or definition.get("binding_requirement") != requirement
            or fact.get("source_name") != source_name):
        return None
    names = [definition.get("identifier"), source_name]
    approved = [
        row for row in (projections or {}).values()
        if row.get("requirement_id") == requirement and row.get("source_name") == source_name
        and row.get("record_ref") == registry.get("record_ref")
        and row.get("record_sha256") == record_digest(definition)
    ]
    if len(approved) == 1:
        names.append(approved[0]["output"])

    def normalized(text):
        return re.sub(r"[\s_-]+", " ", text.strip(" ,.;\r\n").casefold())

    purpose = record.get("purpose")
    quote = atom.get("source_text")
    start, end = atom.get("start"), atom.get("end")
    if (not isinstance(purpose, str) or not isinstance(quote, str)
            or type(start) is not int or type(end) is not int
            or not 0 <= start < end <= len(purpose) or purpose[start:end] != quote
            or normalized(quote).removeprefix("authoritative ") not in {
                normalized(name) for name in names if isinstance(name, str) and name.strip()}):
        return None
    digest = _compiled_projection_digest(plan, fact)
    if digest is None:
        return None
    return _digest({"kind": "compiled_registry_alias", "record_ref": ref, "record": record,
                    "atom": atom, "projection_sha256": digest})


def checked_projection_value_port(unit, *, plan, source_name, projections=None):
    """A compiler-owned value port for an exact canonical registry definition.

    Older approved worksheets have no source_output field. Do not modify
    that worksheet, invent a new role with the model, or equate its whole
    requirement with one getter. A registry definition can be implemented
    by its own already-lowered clock projection; separate operation/asset
    atoms remain mandatory. Require the canonical definition row, complete
    atom, independently reproducible policy and exact original source.
    """
    if not isinstance(unit, Mapping) or not isinstance(plan, Mapping):
        return None
    fact = plan.get("clock_registry_projection")
    if not isinstance(fact, Mapping):
        return None
    explicit = exact_value_port(unit, source_record=fact.get("registry"),
                                source_name=source_name, java_type=plan.get("java_type"))
    if explicit is not None:
        return explicit
    record = unit.get("source_platform_record")
    atom = unit.get("source_platform_atomic")
    ref = unit.get("source_platform_record_ref")
    if isinstance(ref, str) and ref.startswith("resources_and_ui.assets["):
        return _asset_projection_port(unit, record, atom, plan=plan, fact=fact,
                                      source_name=source_name, projections=projections)
    if (not isinstance(record, Mapping) or not isinstance(atom, Mapping)
            or not isinstance(ref, str)
            or not re.fullmatch(r"resources_and_ui\.registries\[\d+\]", ref)
            or unit.get("source_platform_partition") is not None
            or set(record) != {"identifier", "purpose", "binding_requirement", "source_requirement_id"}
            or not isinstance(record.get("identifier"), str) or not record["identifier"].strip()
            or not isinstance(record.get("source_requirement_id"), str)
            or not record["source_requirement_id"]
            or record["binding_requirement"] != record["source_requirement_id"]
            or fact.get("original_requirement_id") != record["source_requirement_id"]
            or fact.get("source_name") != source_name
            or fact.get("registry") != {"record_ref": ref, "record": dict(record)}
            or atom.get("count") != 1 or atom.get("atomic_ref") != ref):
        return None
    purpose = record.get("purpose")
    if (not isinstance(purpose, str) or atom.get("source_text") != purpose
            or atom.get("start") != 0 or atom.get("end") != len(purpose)):
        return None
    # Only a definition, with optional subordinate purpose, is eligible.
    # An imperative second sentence or coordinated independent duty must
    # remain source work. This is a generic declaration grammar, not a
    # mechanic-specific vocabulary or a model-generated success assertion.
    sentence = purpose.strip().removesuffix(".")
    if not re.match(r"^(?:define|declare|specify)\s+", sentence, re.I):
        return None
    if re.search(r"[.;!?\n]", sentence):
        return None
    definition = re.split(r",?\s+so(?:\s+that)?\s+", sentence, maxsplit=1, flags=re.I)[0]
    if re.search(r"\b(?:and|then|also)\b", definition, re.I):
        return None
    recurrence = fact.get("recurrence_evidence")
    if (not isinstance(recurrence, Mapping)
            or not isinstance(recurrence.get("sources"), Mapping)
            or recurrence["sources"].get("registry_purpose") != purpose):
        return None
    digest = _compiled_projection_digest(plan, fact)
    if digest is None:
        return None
    return _digest({"kind": "compiled_registry_definition", "record_ref": ref,
                    "record": record, "atom": atom, "output": source_name,
                    "java_type": plan["java_type"], "projection_sha256": digest})
