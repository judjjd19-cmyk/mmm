"""Typed block-to-block-entity ownership and deterministic constructor lowering."""
from __future__ import annotations

import re


def _physical_relation(fact, blocks, entities):
    from .implementation_fact import FactType
    return (fact.fact_type == FactType.CONTENT_RELATION and fact.subject in entities
            and fact.object in blocks and isinstance(fact.value, dict)
            and fact.value.get("relation") in {"requires", "attached_to"})


def _proved_physical_host(proof, fact=None):
    if (not isinstance(proof, dict) or proof.get("attachment") != "physical_block_entity_host"
            or not isinstance(proof.get("source_clause"), str) or not proof["source_clause"].strip()):
        return False
    if proof.get("contract") == "mmm/content-edge-adjudication-v4":
        return True
    if proof.get("contract") != "mmm/block-instance-sampling-host-v1" or fact is None:
        return False
    blocks = proof.get("host_blocks")
    return (isinstance(blocks, list) and len(blocks) > 1
            and all(isinstance(b, str) for b in blocks) and blocks == sorted(set(blocks))
            and proof.get("host_entity") == fact.subject and proof.get("host_block") == fact.object
            and fact.object in blocks)

def resolve_block_entity_host_sets(facts):
    """Resolve a type's exact physical host set, preserving legacy single edges.

    Multiple hosts require explicit physical-attachment receipts on ALL edges.
    One block cannot belong to two competing entity factories.
    """
    from .implementation_fact import FactType
    blocks = {f.subject for f in facts if f.fact_type == FactType.BLOCK_EXISTS}
    entities = {f.subject for f in facts if f.fact_type == FactType.BLOCK_ENTITY_EXISTS}
    candidates = {}
    proofs = {}
    sampling_sets = {}
    for fact in facts:
        if not _physical_relation(fact, blocks, entities):
            continue
        candidates.setdefault(fact.subject, set()).add(fact.object)
        proof = fact.value.get("relation_evidence")
        if _proved_physical_host(proof, fact):
            proofs.setdefault(fact.subject, set()).add(fact.object)
            if proof["contract"] == "mmm/block-instance-sampling-host-v1":
                sampling_sets.setdefault(fact.subject, set()).add(tuple(proof["host_blocks"]))
    result = {}
    reverse = {}
    for entity, attached in sorted(candidates.items()):
        if entity in sampling_sets and sampling_sets[entity] != {tuple(sorted(attached))}:
            raise ValueError("BLOCK_ENTITY_SAMPLING_HOST_SET_DRIFT: " + entity)
        if len(attached) > 1 and proofs.get(entity) != attached:
            raise ValueError("BLOCK_ENTITY_ATTACHMENT_AMBIGUOUS: " + entity)
        for block in sorted(attached):
            if block in reverse and reverse[block] != entity:
                raise ValueError("BLOCK_ENTITY_BLOCK_FACTORY_CONFLICT: " + block)
            reverse[block] = entity
        result[entity] = tuple(sorted(attached))
    return result


def resolve_block_entity_owners(facts):
    """Compatibility adapter for legacy callers expecting one block per type."""
    sets = resolve_block_entity_host_sets(facts)
    if any(len(hosts) != 1 for hosts in sets.values()):
        raise ValueError("BLOCK_ENTITY_MULTIPLE_HOSTS_REQUIRE_SET_API")
    return {owner: hosts[0] for owner, hosts in sets.items()}


def bound_block_factory_method(hosts, subject):
    if subject not in hosts or len(hosts) != len(set(hosts)) or tuple(sorted(hosts)) != tuple(hosts):
        raise ValueError("BLOCK_ENTITY_BOUND_FACTORY_OWNER_INVALID")
    return "createBoundBlock" if len(hosts) == 1 else "createBoundBlock" + str(hosts.index(subject))


def lower_bound_block_factory(rendered, java_constant, factory):
    """Replace only the approved block constructor, keeping BlockItem and ID."""
    if (not isinstance(factory, str)
            or not re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*(?:\.[A-Za-z_$][A-Za-z0-9_$]*)+\.createBoundBlock(?:[0-9]+)?", factory)
            or not isinstance(java_constant, str)
            or not re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", java_constant)):
        raise ValueError("BLOCK_ENTITY_BOUND_FACTORY_INVALID")
    marker = "new Block(BlockBehaviour.Properties.of().setId(ModBlockIds." + java_constant + "_KEY)"
    if rendered.count(marker) != 1:
        raise ValueError("BLOCK_ENTITY_BOUND_FACTORY_ANCHOR_MISMATCH")
    return rendered.replace(marker, factory + "(BlockBehaviour.Properties.of().setId(ModBlockIds."
                            + java_constant + "_KEY)", 1)
