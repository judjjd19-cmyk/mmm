"""Typed source producer selection and host lowering for immutable data.

Any canonical source record first selects a producer class. Immutable data uses
a host-compiled Java value owner; live/native operations retain their existing
inspected-API compilation path. Neither class is inferred from prompt-specific
keywords or model-authored Java syntax. This cannot certify gameplay behavior.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping

from .source_runtime_values import _configuration_value
from .java_region_parser import _parse

_SOURCE_TABLE = "__mmmSourceData"
_SOURCE_GETTER = "mmmSourceRecordData"
_SOURCE_BACKEND_SCHEMA = {
    "type": "object",
    "properties": {
        "producer_kind": {
            "type": "string", "enum": ["immutable_data", "native_or_live"]
        }
    },
    "required": ["producer_kind"],
    "additionalProperties": False,
}



# Model output is a bounded, NON-RECURSIVE typed value tree.  Unlike a JSON
# document hidden inside a string, this transport cannot contain malformed JSON
# object/list syntax: the host alone owns nesting, encoding and Java lowering.
# A page with more than this many nodes needs decomposition, never truncation.
_SOURCE_DATA_NODE_SCHEMA = {
    "type": "object",
    "properties": {
        "root_kind": {
            "type": "string",
            "enum": ["map", "list", "string", "integer", "number", "boolean"],
        },
        "root_text": {"type": "string", "maxLength": 128},
        "nodes": {
            "type": "array", "maxItems": 512,
            "items": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "minLength": 1, "maxLength": 48},
                    "kind": {
                        "type": "string",
                        "enum": ["map", "list", "string", "integer", "number", "boolean"],
                    },
                    "text": {"type": "string", "maxLength": 64},
                },
                "required": ["path", "kind", "text"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["root_kind", "root_text", "nodes"],
    "additionalProperties": False,
}


_INTEGER = re.compile(r"-?(?:0|[1-9][0-9]*)\Z")
_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?\Z")


# Unlike the host's aggregate node schema, this schema is sent to the model.
# Three nodes keep the same effective llama.cpp decoder well below the global
# 4096-token atomic output limit. Each page is independently schema-enforced.
_SOURCE_DATA_PAGE_SCHEMA = {
    "type": "object",
    "properties": {
        "root_kind": _SOURCE_DATA_NODE_SCHEMA["properties"]["root_kind"],
        "root_text": _SOURCE_DATA_NODE_SCHEMA["properties"]["root_text"],
        "nodes": {
            "type": "array", "minItems": 0, "maxItems": 3,
            "items": _SOURCE_DATA_NODE_SCHEMA["properties"]["nodes"]["items"],
        },
        "has_more": {"type": "boolean"},
    },
    "required": ["root_kind", "root_text", "nodes", "has_more"],
    "additionalProperties": False,
}


def _collect_source_data_pages(delegate, messages, data_name):
    """Page real model inference; reject all cross-page inconsistencies.

    The journal receives only the fully validated aggregate, never a broken
    partial page. No stringified JSON can cross this boundary.
    """
    from .fixed_template_generation import _validate_native_arguments
    from .model_output_atomicity_contract import (
        effective_model_transport_schema, structured_output_token_ceiling,
    )
    from .execution_contract_policy import PLANNER_RECORD_PAGE_OUTPUT_TOKEN_CEILING

    structured_output_token_ceiling(
        effective_model_transport_schema(_SOURCE_DATA_PAGE_SCHEMA),
        absolute_ceiling=PLANNER_RECORD_PAGE_OUTPUT_TOKEN_CEILING,
    )
    nodes = []
    used_paths = set()
    root_kind = root_text = None
    for page_idx in range(171):
        page_context = {
            "page": page_idx,
            "previous_root_kind": root_kind,
            "accepted_nodes_count": len(nodes),
            "accepted_node_paths": sorted(used_paths),
            # Paths alone cannot tell the next page whether an already
            # materialized parent is a map or list. Carry every container's
            # immutable type and recent scalar decisions into continuation,
            # without duplicating the entire generated value payload.
            "accepted_containers": [
                {"path": node["path"], "kind": node["kind"]}
                for node in nodes if node["kind"] in {"map", "list"}
            ],
            "recent_accepted_nodes": nodes[-16:],
        }
        page = delegate.generate_structured_data(
            "coder",
            [*messages, {"role": "user", "content": json.dumps(
                page_context, ensure_ascii=False, sort_keys=True)}],
            data_name=data_name + "_page_" + str(page_idx),
            parameters=_SOURCE_DATA_PAGE_SCHEMA,
        )
        page = _validate_native_arguments(page, _SOURCE_DATA_PAGE_SCHEMA)
        if root_kind is None:
            root_kind, root_text = page["root_kind"], page["root_text"]
        elif (page["root_kind"], page["root_text"]) != (root_kind, root_text):
            raise ValueError("SOURCE_DATA_PAGE_ROOT_DRIFT")
        fresh = page["nodes"]
        if root_kind in {"map", "list"}:
            if not fresh:
                raise ValueError("SOURCE_DATA_PAGE_EMPTY_PROGRESS")
            for node in fresh:
                if node["path"] in used_paths:
                    raise ValueError("SOURCE_DATA_PAGE_DUPLICATE_PATH")
                used_paths.add(node["path"])
            nodes.extend(fresh)
            if len(nodes) > 512:
                raise ValueError("SOURCE_DATA_REQUIRES_DECOMPOSITION")
        elif fresh or page["has_more"]:
            raise ValueError("SOURCE_DATA_SCALAR_PAGE_INVALID")
        if not page["has_more"]:
            return {"root_kind": root_kind, "root_text": root_text, "nodes": nodes}
    raise ValueError("SOURCE_DATA_PAGES_REQUIRE_DECOMPOSITION")



def _validated_source_data_inference(delegate, messages, data_name, validate):
    """At most one fresh attempt after a rejected *whole* typed data tree.

    No partial tree or invalid candidate is journaled. A second rejection
    propagates the original type of host-validation failure.
    """
    from .structured_output import StructuredOutputValidationError
    last_error = None
    for attempt in range(2):
        try:
            combined = _collect_source_data_pages(
                delegate, messages, data_name + "_attempt_" + str(attempt))
            return combined, validate(combined)
        except (ValueError, StructuredOutputValidationError) as error:
            last_error = error
    assert last_error is not None
    raise last_error



def _source_atom(kind: str, text: str):
    if kind == "map":
        if text:
            raise ValueError("SOURCE_DATA_CONTAINER_TEXT_FORBIDDEN")
        return {}
    if kind == "list":
        if text:
            raise ValueError("SOURCE_DATA_CONTAINER_TEXT_FORBIDDEN")
        return []
    if kind == "string":
        return text
    if kind == "boolean":
        if text not in {"true", "false"}:
            raise ValueError("SOURCE_DATA_BOOLEAN_INVALID")
        return text == "true"
    if kind == "integer":
        if not _INTEGER.fullmatch(text):
            raise ValueError("SOURCE_DATA_INTEGER_INVALID")
        return int(text)
    if kind == "number":
        if not _NUMBER.fullmatch(text):
            raise ValueError("SOURCE_DATA_NUMBER_INVALID")
        value = float(text)
        if not math.isfinite(value):
            raise ValueError("SOURCE_DATA_NUMBER_NONFINITE")
        return value
    raise ValueError("SOURCE_DATA_NODE_TYPE_INVALID")


def _source_pointer(pointer: str) -> tuple[str, ...]:
    """Strict RFC 6901 pointer, with no implicit object/array guessing."""
    if not pointer.startswith("/") or pointer == "/":
        raise ValueError("SOURCE_DATA_POINTER_INVALID")
    raw = pointer[1:].split("/")
    if len(raw) > 10:
        raise ValueError("SOURCE_DATA_DEPTH_REQUIRES_DECOMPOSITION")
    parts = []
    for part in raw:
        if not part or re.search(r"~(?![01])", part):
            raise ValueError("SOURCE_DATA_POINTER_INVALID")
        parts.append(part.replace("~1", "/").replace("~0", "~"))
    return tuple(parts)


def _source_data_from_nodes(response: Mapping):
    """Assemble a typed tree without parsing model-authored JSON text."""
    from .fixed_template_generation import _validate_native_arguments
    wire = _validate_native_arguments(response, _SOURCE_DATA_NODE_SCHEMA)
    kind = wire["root_kind"]
    rows = wire["nodes"]
    if kind not in {"map", "list"}:
        if rows:
            raise ValueError("SOURCE_DATA_SCALAR_HAS_CHILDREN")
        return _source_atom(kind, wire["root_text"])
    if wire["root_text"]:
        raise ValueError("SOURCE_DATA_CONTAINER_TEXT_FORBIDDEN")
    if not rows:
        raise ValueError("SOURCE_DATA_EMPTY_COLLECTION")

    root = _source_atom(kind, "")
    # Placeholder values are never published: any missing array index is fatal.
    missing = object()
    allocated: dict[tuple[str, ...], object] = {(): root}
    encountered = set()
    decoded = []
    for row in rows:
        path = _source_pointer(row["path"])
        if path in encountered:
            raise ValueError("SOURCE_DATA_DUPLICATE_PATH")
        encountered.add(path)
        decoded.append((path, row["kind"], row["text"]))
    # Parent-first assembly is deterministic even when the model emits leaves
    # before containers. Original sibling order is retained for mappings.
    decoded.sort(key=lambda item: len(item[0]))
    for path, item_kind, item_text in decoded:
        parent_path, leaf = path[:-1], path[-1]
        if parent_path not in allocated:
            raise ValueError("SOURCE_DATA_MISSING_PARENT")
        parent = allocated[parent_path]
        value = _source_atom(item_kind, item_text)
        if isinstance(parent, dict):
            if leaf in parent:
                raise ValueError("SOURCE_DATA_DUPLICATE_KEY")
            parent[leaf] = value
        elif isinstance(parent, list):
            if not _INTEGER.fullmatch(leaf) or leaf.startswith("-") or leaf != str(int(leaf)):
                raise ValueError("SOURCE_DATA_ARRAY_INDEX_INVALID")
            index = int(leaf)
            if index >= 512:
                raise ValueError("SOURCE_DATA_ARRAY_REQUIRES_DECOMPOSITION")
            while len(parent) <= index:
                parent.append(missing)
            if parent[index] is not missing:
                raise ValueError("SOURCE_DATA_DUPLICATE_INDEX")
            parent[index] = value
        else:
            raise ValueError("SOURCE_DATA_PARENT_NOT_CONTAINER")
        allocated[path] = value
    def check_complete(value):
        if isinstance(value, dict):
            if not value:
                raise ValueError("SOURCE_DATA_EMPTY_COLLECTION")
            for child in value.values():
                check_complete(child)
        elif isinstance(value, list):
            if not value or any(child is missing for child in value):
                raise ValueError("SOURCE_DATA_ARRAY_GAP_OR_EMPTY")
            for child in value:
                check_complete(child)
    check_complete(root)
    return root


def source_data_candidate(unit: Mapping) -> bool:
    """The canonical concern, not free-text kind/owner words, admits a data job."""
    record = unit.get("source_platform_record")
    reference = unit.get("source_platform_record_ref")
    if not isinstance(record, Mapping) or not isinstance(reference, str):
        return False
    # Registries are native Minecraft registration obligations, not static
    # Java configuration. A model verdict cannot satisfy an item/block/entity
    # registration by placing a map in __mmmSourceData. The worksheet concern,
    # rather than guessed type words, is the authority for this distinction.
    return reference.startswith((
        "resources_and_ui.data_resources[",
        "resources_and_ui.assets[",
    )) and bool(record.get("source_requirement_id"))


def select_source_producer(router, unit: Mapping, *,
                           original_requirement: str,
                           verified_prerequisites=()) -> str:
    """Select a generic source representation, not a task-specific API name.

    Semantic selection is still model-authored and not runtime proof. Native
    registration or changing state NEVER enters the immutable data compiler.
    """
    if not source_data_candidate(unit):
        return "native_or_live"
    record = unit["source_platform_record"]
    reference = unit["source_platform_record_ref"]
    request = {
        "record_ref": reference, "record": record,
        "original_requirement": original_requirement,
        "verified_prerequisite_api": list(verified_prerequisites),
        "allowed": list(_SOURCE_BACKEND_SCHEMA["properties"]["producer_kind"]["enum"]),
    }
    digest = hashlib.sha256(json.dumps(
        request, ensure_ascii=False, sort_keys=True, default=str,
    ).encode()).hexdigest()[:20]
    response = router.generate_structured_data(
        "coder",
        [{"role": "system", "content": (
            "Classify the concrete source producer obligation, not the topic "
            "or spelling of its identifiers. immutable_data means a static "
            "nonempty configuration value that does NOT itself register any "
            "Minecraft object, run an event, or mutate live state. "
            "native_or_live means an executable registration/binding, runtime "
            "observation, or mutable world state. Do not use immutable_data "
            "as a substitute for native work."
        )}, {"role": "user", "content": json.dumps(request, ensure_ascii=False, default=str)}],
        data_name="select_source_producer_" + digest,
        parameters=_SOURCE_BACKEND_SCHEMA,
    )
    if (not isinstance(response, Mapping) or
            set(response) != {"producer_kind"} or
            response["producer_kind"] not in {"immutable_data", "native_or_live"}):
        raise ValueError("SOURCE_PRODUCER_CLASSIFICATION_INVALID")
    return response["producer_kind"]


def materialize_source_data(router, unit: Mapping, *,
                            original_requirement: str) -> dict:
    """Compile a typed model value tree into host-owned Java data.

    No model-authored JSON text is parsed and no Java text from the model
    reaches the source. Failed drafts are rejected BEFORE journal publication.
    """
    if not source_data_candidate(unit):
        raise ValueError("SOURCE_DATA_CANONICAL_RECORD_REQUIRED")
    record = dict(unit["source_platform_record"])
    reference = unit["source_platform_record_ref"]
    digest = hashlib.sha256(json.dumps(
        {"ref": reference, "record": record},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()[:20]
    task = {
        "record_ref": reference,
        "record": record,
        "original_requirement": original_requirement,
        "output_contract": (
            "One typed domain value tree with source identifiers, values and "
            "ordering preserved. No worksheet/transport fields or invented API. "
            "For map/list root, root_text is empty and nodes use RFC6901 paths. "
            "Every child, including list elements and nested containers, has "
            "one row. Follow previous accepted container types and node paths "
            "from the continuation context without renaming or duplicating them. "
            "For scalar root, nodes is empty. Container text is empty; "
            "scalar text is a RAW unquoted value, not JSON syntax. "
            "Large values must be decomposed rather than truncated."
        ),
    }
    messages = [
        {"role": "system", "content": (
            "Create canonical immutable domain DATA, not a serialized JSON "
            "document, Java code or a worksheet. Return root_kind, root_text "
            "and typed nodes only. Paths are JSON Pointers: /group, /group/0, "
            "/map/key. A map/list node has empty text. For scalar node types, "
            "text is the literal string, base-10 number, or true/false, with "
            "no quotation marks or embedded JSON. Give all array elements "
            "0..n-1 and all parents; preserve identifiers and ordering. "
            "Never fabricate supposedly verified runtime observations."
        )},
        {"role": "user", "content": json.dumps(task, ensure_ascii=False)},
    ]
    def validate(wire):
        document = _source_data_from_nodes(wire)
        if isinstance(document, Mapping) and set(document) <= {
            "implementation_obligations", "record", "record_ref",
            "original_requirement", "output_contract", "production_owner",
            "source_requirement_id", "requirement_refs", "feature_work_order",
        }:
            raise ValueError("SOURCE_DATA_PROMPT_TRANSPORT_NOT_DOMAIN_DATA")
        payload = json.dumps(
            document, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        plan = _configuration_value(payload, reference, None, task=task)
        if not plan["expression"] or not plan["java_type"]:
            raise ValueError("SOURCE_DATA_VALUE_REQUIRED")
        method = (
            "private void " + unit["name"] + "() {\n"
            "    this." + _SOURCE_TABLE + ".put(" + json.dumps(reference)
            + ", " + plan["expression"] + ");\n"
            "}\n"
        )
        _, root = _parse("class MmmSourceDataFrame {\n"
                         "private final java.util.Map<String,Object> " + _SOURCE_TABLE
                         + " = new java.util.LinkedHashMap<>();\n"
                         + method + "}")
        if root.has_error:
            raise ValueError("SOURCE_DATA_GENERATED_JAVA_SYNTAX_INVALID")
        return {
            "member_source": method,
            "statement": ("this." + _SOURCE_TABLE + ".put(" + json.dumps(reference)
                          + ", " + plan["expression"] + ");"),
            "data_source_sha256": hashlib.sha256(payload.encode("utf-8")).hexdigest(),
            "source_record_ref": reference,
            "java_type": plan["java_type"],
            "key_types": plan["key_types"],
            "item_types": plan["item_types"],
            "provenance": "authored_configuration_unverified",
            "runtime_verified": False,
        }
    from .construction_journal import JournaledConstructionRouter
    data_name = "materialize_source_data_paged_nodes_" + digest
    if isinstance(router, JournaledConstructionRouter):
        def infer(delegate):
            return _validated_source_data_inference(
                delegate, messages, data_name, validate)
        return router.generate_validated_structured_data(
            "coder", messages, data_name=data_name,
            parameters=_SOURCE_DATA_NODE_SCHEMA, validate=validate, infer=infer)
    return _validated_source_data_inference(
        router, messages, data_name, validate)[1]



def source_data_support_members() -> tuple[str, str]:
    """Add one actual producer storage and read API per feature class."""
    return (
        "private final java.util.Map<String, Object> " + _SOURCE_TABLE
        + " = new java.util.LinkedHashMap<>();",
        "public Object " + _SOURCE_GETTER + "(String recordRef) {\n"
        "    if (!this." + _SOURCE_TABLE + ".containsKey(recordRef)) {\n"
        "        throw new IllegalArgumentException(\"Unknown source record: \" + recordRef);\n"
        "    }\n"
        "    return this." + _SOURCE_TABLE + ".get(recordRef);\n"
        "}",
    )


__all__ = [
    "source_data_candidate", "select_source_producer",
    "materialize_source_data", "source_data_support_members",
]
