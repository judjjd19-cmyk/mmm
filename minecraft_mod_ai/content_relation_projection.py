"""Host-owned relation proof and record metadata projection."""
from copy import deepcopy
from collections.abc import Mapping

from .implementation_fact import FactType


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
