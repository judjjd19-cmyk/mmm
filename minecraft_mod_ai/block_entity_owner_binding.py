"""Typed block-to-block-entity ownership and deterministic constructor lowering."""
from __future__ import annotations

import re


def resolve_block_entity_owners(facts):
    """Bind a block entity to an explicit single block dependency.

    Keep the original registry ID of the block and the independent type ID.
    No names, source prompts or display-name similarity participate.
    An ambiguous attachment is not automatically resolved to the first block.
    """
    from .implementation_fact import FactType
    blocks = {f.subject for f in facts if f.fact_type == FactType.BLOCK_EXISTS}
    entities = {f.subject for f in facts if f.fact_type == FactType.BLOCK_ENTITY_EXISTS}
    candidates = {}
    for fact in facts:
        if (fact.fact_type != FactType.CONTENT_RELATION or fact.subject not in entities
                or fact.object not in blocks or not isinstance(fact.value, dict)
                or fact.value.get("relation") not in {"requires", "attached_to"}):
            continue
        candidates.setdefault(fact.subject, set()).add(fact.object)
    result = {}
    reverse = {}
    for entity, attached in sorted(candidates.items()):
        if len(attached) != 1:
            raise ValueError("BLOCK_ENTITY_ATTACHMENT_AMBIGUOUS: " + entity)
        block = next(iter(attached))
        if block in reverse and reverse[block] != entity:
            raise ValueError("BLOCK_ENTITY_BLOCK_FACTORY_CONFLICT: " + block)
        result[entity] = block
        reverse[block] = entity
    return result


def lower_bound_block_factory(rendered, java_constant, factory):
    """Replace only the approved block constructor, keeping BlockItem and ID."""
    if (not isinstance(factory, str)
            or not re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*(?:\.[A-Za-z_$][A-Za-z0-9_$]*)+\.createBoundBlock", factory)
            or not isinstance(java_constant, str)
            or not re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", java_constant)):
        raise ValueError("BLOCK_ENTITY_BOUND_FACTORY_INVALID")
    marker = "new Block(BlockBehaviour.Properties.of().setId(ModBlockIds." + java_constant + "_KEY)"
    if rendered.count(marker) != 1:
        raise ValueError("BLOCK_ENTITY_BOUND_FACTORY_ANCHOR_MISMATCH")
    return rendered.replace(marker, factory + "(BlockBehaviour.Properties.of().setId(ModBlockIds."
                            + java_constant + "_KEY)", 1)
