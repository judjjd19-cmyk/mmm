"""One immutable conversion-data authority per approved resource.

Consumers may ask for different Java views of this value. They cannot
reauthor its metadata, select new row identities, or overwrite input and
output ports. The host derives the authority from the source record,
its source requirement, and the already registered directed conversions.
"""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from dataclasses import replace

KEY = "_runtime_conversion_authorities"
SCHEMA = "mmm/runtime-conversion-authority-v1"


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _base_record(record):
    # A consumer may already have a materialized view. Only the original
    # conversion ports and source metadata participate in the authority.
    return {k: deepcopy(v) for k, v in record.items()
            if k not in {"runtime_conversion_authority_sha256"}}


def source_identity(record, index):
    return digest([SCHEMA, index, _base_record(record)])


def make_authority(record, index, value, *, context_sha256=""):
    from .runtime_data_record_views import conversion_table_from_record, extend_conversion_table
    fixed = conversion_table_from_record(record)
    if fixed is None:
        raise ValueError("RUNTIME_CONVERSION_AUTHORITY_SOURCE_REQUIRED")
    if record.get("runtime_conversion_table_complete", True):
        if value != fixed:
            raise ValueError("RUNTIME_CONVERSION_AUTHORITY_FIXED_TABLE_DRIFT")
        complete = deepcopy(fixed)
    else:
        complete = extend_conversion_table(fixed, value, record=record)
    return {"schema": SCHEMA, "source_sha256": source_identity(record, index),
            "value": complete, "value_sha256": digest(complete),
            "context_sha256": context_sha256}


def accepted_authority(record, index, receipt):
    if not isinstance(receipt, dict) or receipt != make_authority(
            record, index, receipt.get("value"), context_sha256=receipt.get("context_sha256", "")):
        raise ValueError("RUNTIME_CONVERSION_AUTHORITY_DRIFT")
    return deepcopy(receipt["value"])


def materialized_record(record, index, design):
    receipt = design.get(KEY, {}).get(str(index))
    if receipt is None:
        return record
    value = accepted_authority(record, index, receipt)
    return {**record, "runtime_conversion_table": value,
            "runtime_conversion_table_complete": True,
            "runtime_conversion_authority_sha256": receipt["value_sha256"]}


def _author(router, *, record, index, requirement, related):
    from .source_conversion_metadata import author_conversion_metadata
    from .source_platform_data_compiler import _collect_source_data_pages, _source_data_from_nodes
    from .runtime_data_record_views import conversion_table_from_record, extend_conversion_table
    fixed = conversion_table_from_record(record)
    # The same owner, source and metadata are used even when a different
    # behavior later asks for the table under a different observation name.
    identity = digest([source_identity(record, index), requirement, related])
    quote = requirement.get("statement") or requirement.get("source_span", {}).get("text")
    evidence = {**record, "same_requirement_execution_contracts": related}

    def collect(delegate, messages, data_name, **kwargs):
        return _collect_source_data_pages(delegate, messages, data_name,
                                          role="planner", **kwargs)

    tree = author_conversion_metadata(
        router, table=fixed, record=evidence, source_quote=quote,
        identity=identity, collect_pages=collect, decode_nodes=_source_data_from_nodes)
    return extend_conversion_table(fixed, _source_data_from_nodes(tree), record=record)


def _related_source_records(sections, rid):
    """Runtime partition/alias migrations must not change data authorship.

    The original interaction receipt owns its source text. Derived open
    and submit rows are execution projections of that one source, not
    independent opportunities to choose new metadata.
    """
    from .source_interaction_partition import PARTITION
    result = {}
    for section in ("behavior_contract", "algorithm", "integration", "resources_and_ui"):
        for concern, rows in sections.get(section, {}).get("specification", {}).items():
            if not isinstance(rows, list) or concern in ("assets", "data_resources"):
                continue
            accepted = {}
            for row in rows:
                if not isinstance(row, dict) or row.get("source_requirement_id") != rid:
                    continue
                receipt = row.get(PARTITION)
                if receipt is not None:
                    raw = receipt["original_json"]
                    if hashlib.sha256(raw.encode()).hexdigest() != receipt["original_sha256"]:
                        raise ValueError("RUNTIME_CONVERSION_INTERACTION_SOURCE_DRIFT")
                    row = json.loads(raw)
                    if row.get("source_requirement_id") != rid:
                        raise ValueError("RUNTIME_CONVERSION_INTERACTION_OWNER_DRIFT")
                accepted.setdefault(digest(row), deepcopy(row))
            if accepted:
                result[section + "." + concern] = list(accepted.values())
    return result


def bind_conversion_authorities(router, plan, *, author=None):
    from .source_recipe_collection import _base_runtime_conversion_record
    from .source_owner_inference_cache import infer_shared_source_owner
    design = plan.content_design
    tables = design.get("_runtime_item_conversions", {})
    if not tables and KEY not in design:
        return plan
    resources = plan.structured_sections.get("resources_and_ui", {}).get("specification", {}).get("data_resources", ())
    requirements = {row["requirement_id"]: row for row in plan.request_scope.get("requirements", ())}
    previous = design.get(KEY, {})
    result = {}
    for key in sorted(tables, key=int):
        index = int(key)
        if not 0 <= index < len(resources) or str(index) != key:
            raise ValueError("RUNTIME_CONVERSION_AUTHORITY_RECORD_INVALID")
        record = _base_runtime_conversion_record(resources[index], index, design)
        rid = record["source_requirement_id"]
        requirement = requirements[rid]
        related = _related_source_records(plan.structured_sections, rid)
        old = previous.get(key)
        identity = source_identity(record, index)
        context_sha = digest([identity, requirement, related])
        if (old is not None and old.get("source_sha256") == identity
                and old.get("context_sha256") == context_sha):
            accepted_authority(record, index, old)
            result[key] = deepcopy(old)
            continue
        if record.get("runtime_conversion_table_complete", True):
            value = record["runtime_conversion_table"]
        else:
            # Inference may be paged, but only the complete value becomes an
            # authority; no individual consumer can publish a partial table.
            def publish():
                value = (author or _author)(router, record=record, index=index,
                                             requirement=requirement, related=related)
                return make_authority(record, index, value, context_sha256=context_sha)
            cache_id = context_sha
            result[key] = infer_shared_source_owner(router, "runtime-conversion-authority", cache_id, publish)
            continue
        result[key] = make_authority(record, index, value, context_sha256=context_sha)
    if result == previous:
        return plan
    return replace(plan, content_design={**design, KEY: result})
