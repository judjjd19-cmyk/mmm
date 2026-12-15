"""Bounded, source-owned closure of missing registered physical receivers.

Do not create a block from a failed relationship alone. The entity discovery
contract may author concrete receivers only from the same approved source;
the independent physical host selector must then admit the complete set.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from copy import deepcopy

KEY = "_physical_owner_catalogue"
VERSION = "mmm/physical-owner-catalogue-v2"


class PhysicalHostSetUnresolved(ValueError):
    def __init__(self, source_id, *, mode="unresolved"):
        self.source_id = source_id
        self.mode = mode
        super().__init__("BLOCK_ENTITY_HOST_SET_UNRESOLVED: " + source_id)


def _related_records(physical):
    rows = [row for group in physical.get("occurrences", {}).values() for row in group]
    rows.extend(item["record"] for item in physical.get("source_records", ()))
    return deepcopy(rows)


def relation_requirements(owned, host_constraints):
    """Expose exact physical lifetime records alongside the original source."""
    physical = host_constraints.get("physical_instance_obligations", {})
    result = []
    for context in owned:
        rid = context["requirement_id"]
        record = {"requirement_id": rid, "requirement": context["requirement"]}
        rows = deepcopy(context.get("source_records", []))
        for row in _related_records(physical.get(rid, {})):
            if row not in rows:
                rows.append(row)
        if rows or "source_records" in context:
            record["source_records"] = rows
        result.append(record)
    return result


def recover_owner_catalogue(entities, failure, owned, host_constraints, *,
                            author, collision_safe_id, source_clause):
    """One transactional discovery attempt for a missing type.

    Source-owned gameplay records can point back to their original feature.
    An aggregate concern is not authority to attach all of its unrelated
    features to a new receiver. No existing material identity is removed.
    """
    source = entities.get(failure.source_id)
    if source is None or source.get("kind") != "block_entity":
        raise failure
    by_id = {ctx["requirement_id"]: ctx for ctx in owned}
    refs = source.get("requirement_refs", ())
    if not refs or any(rid not in by_id for rid in refs):
        raise failure
    parents = []
    for rid in refs:
        context = by_id[rid]
        design = context.get("design_context", {})
        record = design.get("gameplay_record", {})
        parent = record.get("source_requirement_id")
        if parent in by_id:
            if parent not in parents:
                parents.append(parent)
        elif design.get("source_section") == "request_scope":
            if rid not in parents:
                parents.append(rid)
    # A concern-only declaration can still be repaired from its exact rows,
    # but must not guess which unrelated original feature owns the state.
    anchors = parents or list(dict.fromkeys(refs))
    physical = host_constraints.get("physical_instance_obligations", {})
    result = deepcopy(entities)
    for rid in anchors:
        original = by_id[rid]
        records = deepcopy(original.get("source_records", []))
        for row in _related_records(physical.get(rid, {})):
            if row not in records:
                records.append(row)
        context = {
            "requirement_id": rid, "requirement": original["requirement"],
            "allowed_content_kinds": ["block"], "minimum_entity_count": 0,
            "existing_content_entities": [
                {k: node[k] for k in ("entity_id", "kind", "role")} for node in result.values()
            ],
            "source_records": records,
            "design_context": {
                "source_section": "physical_owner_recovery",
                "source_concern": "registered_block_owners",
                "original_source": deepcopy(original.get("design_context", {})),
                "unbound_state_type": {k: deepcopy(source[k]) for k in
                    ("entity_id", "kind", "role", "implementation_obligations", "requirement_refs")
                    if k in source},
                "policy": ("Recover only the concrete placed content required by the original "
                           "source to own this state throughout its physical lifetime. "
                           "A built-in substrate is not a new registered mod block. "
                           "An internal state holder is not itself a gameplay block. "
                           "Return no new block if the source needs only native state. "
                           "Reuse an existing concrete block when it is the actual owner. "
                           "The independent host selector will verify the full set."),
            },
        }
        for node in author(context):
            if node.get("kind") != "block" or not isinstance(node.get("entity_id"), str) or not node["entity_id"] or not isinstance(node.get("role"), str) or not node["role"].strip():
                raise ValueError("CONTENT_PHYSICAL_NONBLOCK_OWNER: " + rid)
            eid = collision_safe_id(node, rid, result)
            if eid not in result:
                result[eid] = {**node, "entity_id": eid, "requirement_refs": [],
                               "source_clauses": [], "implementation_obligations": []}
            entry = result[eid]
            if entry.get("kind") != "block":
                raise ValueError("CONTENT_PHYSICAL_NONBLOCK_OWNER: " + rid)
            clause = source_clause(original)
            for key, value in (("requirement_refs", rid), ("source_clauses", clause),
                               ("implementation_obligations", node["role"])):
                if value not in entry[key]:
                    entry[key].append(value)
    if result == entities:
        raise failure
    return result


def catalogue_receipt(design):
    """All concrete type declarations must have real, disjoint block owners."""
    entities = {node["entity_id"]: node for node in design.get("_content_entities", ())}
    types = {eid for eid, node in entities.items() if node.get("kind") == "block_entity"}
    if not types:
        return None
    contracts = design.get("_physical_host_contracts", {})
    if not isinstance(contracts, Mapping) or set(contracts) != types:
        raise ValueError("CONTENT_PHYSICAL_HOST_COVERAGE_INCOMPLETE")
    attached = {eid: set() for eid in types}
    proofs = {}
    for edge in design.get("_content_relations", ()):
        source, target = edge.get("source_id"), edge.get("target_id")
        if (source in types and edge.get("relation_type") == "requires"
                and entities.get(target, {}).get("kind") == "block"):
            proof = edge.get("relation_evidence", {})
            if (not isinstance(proof, Mapping)
                    or proof.get("attachment") != "physical_block_entity_host"
                    or proof.get("contract") != "mmm/content-edge-adjudication-v4"
                    or proof.get("requirement_id") not in entities[source].get("requirement_refs", ())
                    or not isinstance(proof.get("source_clause"), str)
                    or not proof["source_clause"].strip()):
                raise ValueError("CONTENT_PHYSICAL_ATTACHMENT_PROOF_REQUIRED: " + source)
            pair = (source, target)
            if pair in proofs:
                raise ValueError("CONTENT_PHYSICAL_ATTACHMENT_DUPLICATE: " + source)
            proofs[pair] = dict(proof)
            attached[source].add(target)
    reverse = {}
    for source in sorted(types):
        contract = contracts[source]
        blocks = contract.get("blocks", ())
        if (contract.get("mode") != "existing_blocks" or not isinstance(blocks, list)
                or not blocks or blocks != sorted(set(blocks)) or set(blocks) != attached[source]):
            raise PhysicalHostSetUnresolved(source)
        for block in blocks:
            if block in reverse and reverse[block] != source:
                raise ValueError("BLOCK_ENTITY_BLOCK_FACTORY_CONFLICT: " + block)
            reverse[block] = source
    # Validate the lowered producer graph as well as the semantic catalogue.
    # Initial compilation uses dataclasses; cached proposals use dictionaries.
    modules = {module["module_id"]: module["kind"] for module in design.get("modules", ())}
    facts = [fact if isinstance(fact, Mapping) else fact.to_dict()
             for fact in design.get("_implementation_facts", ())]
    exists = {(fact.get("subject"), fact.get("fact_type")) for fact in facts}
    for source in types:
        if modules.get(source) != "block_entity" or (source, "BLOCK_ENTITY_EXISTS") not in exists:
            raise ValueError("CONTENT_PHYSICAL_STATE_PRODUCER_MISSING: " + source)
    for block in reverse:
        if modules.get(block) != "block" or (block, "BLOCK_EXISTS") not in exists:
            raise ValueError("CONTENT_PHYSICAL_BLOCK_PRODUCER_MISSING: " + block)
    lowered = {}
    for fact in facts:
        pair = (fact.get("subject"), fact.get("object"))
        value = fact.get("value")
        if (fact.get("fact_type") != "CONTENT_RELATION" or pair[0] not in types
                or entities.get(pair[1], {}).get("kind") != "block"
                or not isinstance(value, Mapping) or value.get("relation") != "requires"):
            continue
        if pair in lowered:
            raise ValueError("CONTENT_PHYSICAL_FACT_DUPLICATE: " + pair[0])
        lowered[pair] = value.get("relation_evidence")
    if lowered != proofs:
        raise ValueError("CONTENT_PHYSICAL_LOWERED_ATTACHMENT_DRIFT")
    payload = {"version": VERSION, "contracts": contracts,
               "owners": {source: sorted(attached[source]) for source in sorted(types)},
               "proofs": [{"source": pair[0], "target": pair[1], "evidence": proof}
                          for pair, proof in sorted(proofs.items())],
               "types": {eid: entities[eid] for eid in sorted(types | set(reverse))}}
    return {"schema": VERSION, "sha256": hashlib.sha256(json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()).hexdigest()}


def needs_physical_reauthoring(design):
    # Legacy direct graph callers can keep their historical standalone shell
    # semantics. New source-owned production must not reuse an implicit host.
    if not isinstance(design, Mapping) or not design.get("_request_requirements"):
        return False
    try:
        return catalogue_receipt(design) != design.get(KEY)
    except (KeyError, TypeError, ValueError, AttributeError):
        return True
