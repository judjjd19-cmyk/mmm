"""Bounded, source-owned closure of missing registered physical receivers.

Do not create a block from a failed relationship alone. The entity discovery
contract may author concrete receivers only from the same approved source;
the independent physical host selector must then admit the complete set.
"""
from __future__ import annotations

from .source_operation_graph import digest
from collections.abc import Mapping
from copy import deepcopy

KEY = "_physical_owner_catalogue"
VERSION = "mmm/physical-owner-catalogue-v2"
RELATION_AUDIT_VERSION = "mmm/content-edge-adjudication-v4"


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


def source_owned_production(owned):
    return any(ctx.get("design_context", {}).get("source_section") == "request_scope" for ctx in owned)


def _endpoint_record(node, resource_sources):
    eid = node["entity_id"]
    result = {key: node[key] for key in
              ("entity_id", "kind", "role", "implementation_obligations")}
    result["requirement_refs"] = list(dict.fromkeys(node["requirement_refs"]))
    if eid in resource_sources:
        result["source_resource_record"] = resource_sources[eid]
    return result


def relation_context(prompt, entities, owned, host_constraints, *,
                     resource_sources=None, explicit=False, physical_only=False):
    """Share exactly one source/endpoint projection across both relation phases."""
    shared = []
    for context in owned:
        design = context.get("design_context")
        if design is not None and design not in shared:
            shared.append(design)
    return {
        "relation_discovery_contract": "typed_endpoint_batch_v2",
        "requirement": prompt, "requirements": relation_requirements(owned, host_constraints),
        "require_explicit_physical_hosts": explicit, "physical_hosts_only": physical_only,
        "design_contexts": shared,
        "requirement_design_contexts": [
            {"requirement_id": context["requirement_id"], "design_context": context["design_context"]}
            for context in owned if "design_context" in context],
        "entity_ids": list(entities),
        "entities": [_endpoint_record(node, resource_sources or {}) for node in entities.values()],
        "source_owned_recipe_relations": [edge for node in entities.values()
                                          for edge in node.get("recipe_collection_links", ())],
        "source_owned_recipe_ids": [node["entity_id"] for node in entities.values()
                                    if "recipe_collection_result" in node],
    }


def _recovery_anchors(source, failure, by_id):
    if source is None or source.get("kind") != "block_entity":
        raise failure
    refs = source.get("requirement_refs", ())
    if not refs or any(rid not in by_id for rid in refs):
        raise failure
    parents = []
    for rid in refs:
        design = by_id[rid].get("design_context", {})
        parent = design.get("gameplay_record", {}).get("source_requirement_id")
        if parent in by_id:
            parents.append(parent)
        elif design.get("source_section") == "request_scope":
            parents.append(rid)
    return list(dict.fromkeys(parents or refs))


def _link_lifetime_sources(entities, owned, host_constraints, source_clause):
    """Keep a gameplay state's direct provenance and its exact physical parent.

    The selector, saved graph and lowered proofs must all see the same IDs.
    Sharing a feature supplies evidence only, never a block attachment.
    """
    physical = host_constraints.get("physical_instance_obligations", {})
    by_id = {ctx["requirement_id"]: ctx for ctx in owned}
    result = dict(entities)
    for eid, node in entities.items():
        if node.get("kind") != "block_entity":
            continue
        refs = list(node.get("requirement_refs", ()))
        clauses = list(node.get("source_clauses", ()))
        for rid in node.get("requirement_refs", ()):
            design = by_id.get(rid, {}).get("design_context", {})
            parent = design.get("gameplay_record", {}).get("source_requirement_id")
            if parent not in physical or parent not in by_id or parent in refs:
                continue
            refs.append(parent)
            clause = source_clause(by_id[parent])
            if clause not in clauses:
                clauses.append(clause)
        if refs != list(node.get("requirement_refs", ())):
            result[eid] = {**node, "requirement_refs": refs, "source_clauses": clauses}
    return result


def _behavior_records_for_requirement(host_constraints, rid):
    rows = []
    for item in host_constraints.get("resource_execution_behaviors", ()):
        if isinstance(item, Mapping) and item.get("requirement_id") == rid and isinstance(item.get("record"), Mapping):
            rows.append(deepcopy(item["record"]))
    return rows


def _recovery_source_records(original, physical, host_constraints, rid):
    records = deepcopy(original.get("source_records", []))
    records.extend(row for row in _related_records(physical.get(rid, {})) if row not in records)
    if not records and isinstance(host_constraints, Mapping):
        records.extend(row for row in _behavior_records_for_requirement(host_constraints, rid) if row not in records)
    return records


def _has_block_entity(entities):
    return any(node.get("kind") == "block_entity" for node in entities.values())


def _recovery_context(source, original, physical, entities, host_constraints=None):
    rid = original["requirement_id"]
    records = _recovery_source_records(original, physical, host_constraints, rid)
    return {
        "requirement_id": rid, "requirement": original["requirement"],
        "allowed_content_kinds": ["block"], "minimum_entity_count": 0,
        "existing_content_entities": [
            {k: node[k] for k in ("entity_id", "kind", "role")} for node in entities.values()],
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


def _merge_recovered_node(result, node, original, collision_safe_id, source_clause):
    rid = original["requirement_id"]
    if (node.get("kind") != "block" or not isinstance(node.get("entity_id"), str)
            or not node["entity_id"] or not isinstance(node.get("role"), str)
            or not node["role"].strip()):
        raise ValueError("CONTENT_PHYSICAL_NONBLOCK_OWNER: " + rid)
    eid = collision_safe_id(node, rid, result)
    if eid not in result:
        result[eid] = {**node, "entity_id": eid, "requirement_refs": [],
                       "source_clauses": [], "implementation_obligations": []}
    entry = result[eid]
    if entry.get("kind") != "block":
        raise ValueError("CONTENT_PHYSICAL_NONBLOCK_OWNER: " + rid)
    for key, value in (("requirement_refs", rid), ("source_clauses", source_clause(original)),
                       ("implementation_obligations", node["role"])):
        if value not in entry[key]:
            entry[key].append(value)


def recover_owner_catalogue(entities, failure, owned, host_constraints, *,
                            author, collision_safe_id, source_clause):
    """One source-scoped transaction; do not mutate the previous graph."""
    source = entities.get(failure.source_id)
    by_id = {ctx["requirement_id"]: ctx for ctx in owned}
    anchors = _recovery_anchors(source, failure, by_id)
    physical = host_constraints.get("physical_instance_obligations", {})
    result = deepcopy(entities)
    for rid in anchors:
        original = by_id[rid]
        context = _recovery_context(source, original, physical, result, host_constraints)
        for node in author(context):
            _merge_recovered_node(result, node, original, collision_safe_id, source_clause)
    # Recovery can only add blocks. Rewording existing roles does not add
    # a receiver and must not commit speculative changes to the catalogue.
    if result.keys() == entities.keys():
        raise failure
    return result


def _ownership_evidence(source, owned, host_constraints):
    by_id = {ctx["requirement_id"]: ctx for ctx in owned}
    physical = host_constraints.get("physical_instance_obligations", {})
    requirements, records = [], []
    for rid in dict.fromkeys(source.get("requirement_refs", ())):
        if rid not in by_id:
            continue
        ctx = by_id[rid]
        requirements.append({"requirement_id": rid, "requirement": ctx["requirement"],
                             "design_context": ctx.get("design_context", {})})
        rows = _recovery_source_records(ctx, physical, host_constraints, rid)
        rows.extend(_behavior_records_for_requirement(host_constraints, rid))
        for row in rows:
            if row not in records:
                records.append(row)
    return {"source_requirements": requirements, "behavior_records": records}


def _adjudicate_non_block_entity(router, source, owned, host_constraints):
    """Closed semantic check for a misclassified non-BlockEntity runtime subsystem."""
    if router is None or source is None or source.get("kind") != "block_entity":
        return False
    import json
    from jsonschema import Draft202012Validator
    schema = {
        "type": "object",
        "properties": {"classification": {"type": "string", "enum": [
            "runtime_subsystem_not_block_entity", "missing_physical_block_host",
        ]}},
        "required": ["classification"],
        "additionalProperties": False,
    }
    payload = {
        "unbound_entity": {k: deepcopy(source[k]) for k in
            ("entity_id", "kind", "role", "implementation_obligations", "requirement_refs") if k in source},
        **_ownership_evidence(source, owned, host_constraints),
    }
    answer = router.generate_structured_data(
        "planner",
        [
            {"role": "system", "content": (
                "Identify where the original source stores this state. The proposed type and role "
                "are fallible. Prefer explicit storage, save and load records over an inferred name. "
                "In Minecraft/Fabric, a BlockEntity can ONLY belong to a mod's own registered Block, "
                "never to a built-in/vanilla block, a mod_initialize handler, an event listener, or "
                "a server-side subsystem/manager. Choose runtime_subsystem_not_block_entity ONLY when "
                "the source describes world-managed data (including records keyed by dimension and "
                "position), a runtime subsystem, event handler, "
                "manager, or hook on vanilla blocks rather than persistent state on a custom mod block. "
                "Choose missing_physical_block_host if the source genuinely requires a custom mod block "
                "to host this BlockEntity or the evidence is ambiguous. No code or invented identifiers."
            )},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
        data_name="adjudicate_unbound_block_entity_" + source["entity_id"],
        parameters=schema,
    )
    Draft202012Validator(schema).validate(answer)
    return answer["classification"] == "runtime_subsystem_not_block_entity"


def _retire_runtime_identity(entities, failure, owned, host_constraints, router):
    """Remove only the incorrect registry identity, leaving runtime obligations intact."""
    source = entities.get(failure.source_id)
    if not _adjudicate_non_block_entity(router, source, owned, host_constraints):
        raise failure
    print("CONTENT_PHYSICAL_NON_BLOCK_ENTITY_RETIRED: " + failure.source_id, flush=True)
    return {eid: node for eid, node in entities.items() if eid != failure.source_id}


def _resolve_owner_failures(entities, validate, recover, retire):
    """Each state gets one speculative block discovery, followed by a real host decision."""
    attempted = set()
    pending_source = None
    committed = entities
    while _has_block_entity(entities):
        try:
            validate(entities)
            return entities
        except PhysicalHostSetUnresolved as failure:
            source = failure.source_id
            if source == pending_source:
                # The new blocks did not bind this state. Restore the complete
                # previous catalogue, including descriptions of reused blocks.
                entities = retire(committed, failure)
                pending_source = None
                continue
            if source in attempted:
                raise
            attempted.add(source)
            committed = entities
            try:
                entities = recover(committed, failure)
            except PhysicalHostSetUnresolved as unresolved:
                if unresolved is not failure:
                    raise
                entities = retire(committed, failure)
                pending_source = None
            else:
                pending_source = source
    return entities


def close_owner_catalogue(entities, owned, host_constraints, prompt, *,
                          validate, author, collision_safe_id, source_clause, router=None):
    """Resolve physical ownership before producing any dependent resource."""
    if not source_owned_production(owned) or not _has_block_entity(entities):
        return entities

    def select(graph):
        validate(relation_context(prompt, graph, owned, host_constraints,
                                  explicit=True, physical_only=True))

    def recover(graph, failure):
        return recover_owner_catalogue(
            graph, failure, owned, host_constraints, author=author,
            collision_safe_id=collision_safe_id, source_clause=source_clause)

    def retire(graph, failure):
        return _retire_runtime_identity(graph, failure, owned, host_constraints, router)

    linked = _link_lifetime_sources(entities, owned, host_constraints, source_clause)
    return _resolve_owner_failures(linked, select, recover, retire)


def _attachment_proofs(design, entities, types):
    attached = {eid: set() for eid in types}
    proofs = {}
    for edge in design.get("_content_relations", ()):
        source, target = edge.get("source_id"), edge.get("target_id")
        if not (source in types and edge.get("relation_type") == "requires"
                and entities.get(target, {}).get("kind") == "block"):
            continue
        proof = edge.get("relation_evidence", {})
        if (not isinstance(proof, Mapping) or proof.get("attachment") != "physical_block_entity_host"
                or proof.get("contract") != RELATION_AUDIT_VERSION
                or proof.get("requirement_id") not in entities[source].get("requirement_refs", ())
                or not isinstance(proof.get("source_clause"), str) or not proof["source_clause"].strip()):
            raise ValueError("CONTENT_PHYSICAL_ATTACHMENT_PROOF_REQUIRED: " + source)
        pair = (source, target)
        if pair in proofs:
            raise ValueError("CONTENT_PHYSICAL_ATTACHMENT_DUPLICATE: " + source)
        proofs[pair] = dict(proof)
        attached[source].add(target)
    return attached, proofs


def _validate_host_sets(contracts, types, attached):
    if not isinstance(contracts, Mapping) or set(contracts) != types:
        raise ValueError("CONTENT_PHYSICAL_HOST_COVERAGE_INCOMPLETE")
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
    return reverse


def _lowered_attachment_proofs(facts, entities, types):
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
    return lowered


def _validate_producers(design, entities, types, reverse, proofs):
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
    if _lowered_attachment_proofs(facts, entities, types) != proofs:
        raise ValueError("CONTENT_PHYSICAL_LOWERED_ATTACHMENT_DRIFT")


def catalogue_receipt(design):
    """All concrete type declarations must have real, disjoint block owners."""
    entities = {node["entity_id"]: node for node in design.get("_content_entities", ())}
    types = {eid for eid, node in entities.items() if node.get("kind") == "block_entity"}
    if not types:
        return None
    contracts = design.get("_physical_host_contracts", {})
    attached, proofs = _attachment_proofs(design, entities, types)
    reverse = _validate_host_sets(contracts, types, attached)
    _validate_producers(design, entities, types, reverse, proofs)
    payload = {"version": VERSION, "contracts": contracts,
               "owners": {source: sorted(attached[source]) for source in sorted(types)},
               "proofs": [{"source": pair[0], "target": pair[1], "evidence": proof}
                          for pair, proof in sorted(proofs.items())],
               "types": {eid: entities[eid] for eid in sorted(types | set(reverse))}}
    return {"schema": VERSION, "sha256": digest(payload)}


def stamp_physical_catalogue(design, *, explicit):
    if explicit:
        receipt = catalogue_receipt(design)
        if receipt is not None:
            design[KEY] = receipt


def needs_physical_reauthoring(design):
    # Legacy direct graph callers can keep their historical standalone shell
    # semantics. New source-owned production must not reuse an implicit host.
    if not isinstance(design, Mapping) or not design.get("_request_requirements"):
        return False
    try:
        return catalogue_receipt(design) != design.get(KEY)
    except (KeyError, TypeError, ValueError, AttributeError):
        return True
