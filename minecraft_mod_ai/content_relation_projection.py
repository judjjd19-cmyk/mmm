"""Host-owned relation proof and record metadata projection."""
from copy import deepcopy
from collections.abc import Mapping
from typing import Any

from .implementation_fact import FactType
from .template_errors import TemplateBlocked


def relation_fact_value(edge, src_cap, tgt_cap):
    value = {"relation": edge["relation_type"]}
    proof = edge.get("relation_evidence")
    if (edge["relation_type"] == "requires" and src_cap == FactType.BLOCK_ENTITY_EXISTS
            and tgt_cap == FactType.BLOCK_EXISTS and isinstance(proof, Mapping)
            and proof.get("attachment") == "physical_block_entity_host"):
        value["relation_evidence"] = dict(proof)
    return value


def relation_metadata(record):
    return {key: deepcopy(record[key]) for key in (
        "_relation_candidates", "_physical_host_contracts") if key in record}


def collect_records(runner, metadata, router, progress, checkpoint, identifier, context):
    batch = runner(router, identifier, context=context, allowed_refs=(), progress=progress, checkpoint=checkpoint)
    if identifier == "design/content_relation":
        metadata.update(relation_metadata(batch))
    return batch["records"]


def relation_result_metadata(identifier, record):
    return relation_metadata(record) if identifier == "design/content_relation" else {}


def relation_entities(normalized):
    entity_ids = normalized.get("entity_ids")
    if not isinstance(entity_ids, list):
        raise TemplateBlocked("TEMPLATE_RELATION_ENTITY_IDS_REQUIRED")
    if len(entity_ids) != len(set(entity_ids)):
        raise TemplateBlocked("TEMPLATE_RELATION_ENTITY_IDS_DUPLICATE")

    raw_entities = normalized.get("entities")
    if not isinstance(raw_entities, list):
        raise TemplateBlocked("TEMPLATE_RELATION_ENTITIES_REQUIRED")
    entity_kind_by_id: dict[str, str] = {}
    entity_by_id: dict[str, dict[str, Any]] = {}
    for entity in raw_entities:
        if not isinstance(entity, dict):
            raise TemplateBlocked("TEMPLATE_RELATION_ENTITY_INVALID")
        entity_id = entity.get("entity_id")
        kind = entity.get("kind")
        if not isinstance(entity_id, str) or not isinstance(kind, str):
            raise TemplateBlocked("TEMPLATE_RELATION_ENTITY_INVALID")
        if entity_id in entity_kind_by_id and entity_kind_by_id[entity_id] != kind:
            raise TemplateBlocked(f"TEMPLATE_RELATION_ENTITY_KIND_CONFLICT: {entity_id}")
        entity_kind_by_id[entity_id] = kind
        entity_by_id[entity_id] = dict(entity)
    if set(entity_ids) != set(entity_kind_by_id):
        raise TemplateBlocked("TEMPLATE_RELATION_ENTITY_CONTEXT_MISMATCH")

    return entity_ids, entity_kind_by_id, entity_by_id
