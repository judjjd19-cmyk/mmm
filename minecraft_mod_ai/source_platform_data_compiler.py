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


def _canonical_source_data_page(page: Mapping) -> dict:
    """Normalize an unambiguous pointer spelling BEFORE cross-page identity.

    A model may omit the initial slash of an RFC 6901 pointer even when
    constrained to the correct node schema. Prefixing that separator changes
    only its notation, never a path segment or a typed value. The strict
    pointer decoder remains the single validity/escaping/depth authority.
    Direct consumers of _source_data_from_nodes still require proper RFC 6901.
    """
    normalized = []
    for node in page["nodes"]:
        raw = node["path"]
        pointer = raw if raw.startswith("/") else "/" + raw
        _source_pointer(pointer)
        if len(pointer) > _SOURCE_DATA_NODE_SCHEMA["properties"][
                "nodes"]["items"]["properties"]["path"]["maxLength"]:
            raise ValueError("SOURCE_DATA_POINTER_TOO_LONG")
        normalized.append({**node, "path": pointer})
    return {**page, "nodes": normalized}


def _collect_source_data_pages(
    delegate, messages, data_name, *, fixed_root_kind=None,
    transaction_retry_budget=None,
):
    """Page real model inference; reject all cross-page inconsistencies.

    The journal receives only the fully validated aggregate, never a broken
    partial page. No stringified JSON can cross this boundary.
    """
    from .fixed_template_generation import _validate_native_arguments
    from .structured_output import StructuredOutputValidationError
    from .model_output_atomicity_contract import (
        effective_model_transport_schema, structured_output_token_ceiling,
    )
    from .execution_contract_policy import PLANNER_RECORD_PAGE_OUTPUT_TOKEN_CEILING

    from copy import deepcopy
    schema = deepcopy(_SOURCE_DATA_PAGE_SCHEMA)
    if fixed_root_kind is not None:
        if fixed_root_kind not in {
            "map", "list", "string", "integer", "number", "boolean",
        }:
            raise ValueError("SOURCE_DATA_FIXED_ROOT_KIND_INVALID")
        schema["properties"]["root_kind"] = {
            "type": "string", "const": fixed_root_kind,
        }
        if fixed_root_kind in {"map", "list"}:
            # JSON text stuffed into a container was the old failure mode.
            # There is no content ambiguity: container roots have empty text.
            schema["properties"]["root_text"] = {
                "type": "string", "const": "",
            }
        else:
            # A typed scalar cannot contain RFC-6901 child nodes or request
            # continuation pages. Make this a CLOSED decoder contract, not
            # a downstream exception after an expensive model response.
            # Its semantic type is already selected by the source producer
            # contract; the model only supplies the literal value.
            schema["properties"]["nodes"] = {
                "type": "array", "minItems": 0, "maxItems": 0,
                # The model-output bounded-schema checker still requires a
                # concrete item schema even for an empty-only array.
                "items": _SOURCE_DATA_NODE_SCHEMA["properties"][
                    "nodes"]["items"],
            }
            schema["properties"]["has_more"] = {
                "type": "boolean", "const": False,
            }
    structured_output_token_ceiling(
        effective_model_transport_schema(schema),
        absolute_ceiling=PLANNER_RECORD_PAGE_OUTPUT_TOKEN_CEILING,
    )
    nodes = []
    used_paths = set()
    nodes_by_path = {}
    root_kind = root_text = None
    # The transport schema bounds one page, but does not make the LLM obey
    # an append-only cursor. Keep the accepted tree immutable and repair a
    # *single* rejected page with explicit counterexamples, without throwing
    # away already accepted nodes or blessing an echoed page as progress.
    for page_idx in range(171):
        page_context = {
            "page": page_idx,
            "previous_root_kind": root_kind,
            "accepted_nodes_count": len(nodes),
            "accepted_node_paths": sorted(used_paths),
            "accepted_containers": [
                {"path": node["path"], "kind": node["kind"]}
                for node in nodes if node["kind"] in {"map", "list"}
            ],
            "recent_accepted_nodes": nodes[-16:],
            "append_only": True,
            "required_new_node": root_kind in {"map", "list"},
        }
        rejected = None
        # A whole-tree transaction owns its retry budget. With no accepted
        # page, let that transaction retry the root once; repairing here as
        # well would multiply inference calls. For later pages, spend the
        # same budget to preserve the accepted prefix instead of restarting.
        corrections = 1 if transaction_retry_budget is not None and page_idx == 0 else 3
        for correction in range(corrections):
            if correction and transaction_retry_budget is not None:
                if transaction_retry_budget[0] <= 0:
                    raise ValueError(
                        "SOURCE_DATA_PAGE_NO_SEMANTIC_PROGRESS: "
                        + str(rejected.get("error") if rejected else "unknown")
                    )
                transaction_retry_budget[0] -= 1
            context = dict(page_context)
            if rejected is not None:
                context["rejected_page"] = rejected
                context["required_action"] = (
                    "Keep the accepted tree unchanged. Return ONLY NEW RFC-6901 "
                    "paths not in accepted_node_paths. Do not repeat previous "
                    "pages, do not rewrite a value at an accepted path, and "
                    "ensure at least one new node before has_more=false."
                )
            request_messages = [
                *messages,
                {"role": "user", "content": json.dumps(
                    context, ensure_ascii=False, sort_keys=True)},
            ]
            # Keep the numeric _page_ suffix for existing journal/decoder
            # adapters; change the preceding identity on repair to avoid
            # replaying a rejected cached page.
            name = data_name
            if correction:
                name += "_repair_" + str(correction)
            name += "_page_" + str(page_idx)
            # A rejected native response is a failure of this page, not of
            # the already accepted prefix. Keep the same bounded grammar
            # and repair using the actual decoder/schema diagnostic.
            try:
                page = delegate.generate_structured_data(
                    "coder", request_messages, data_name=name,
                    parameters=schema,
                )
                page = _validate_native_arguments(page, schema)
            except (StructuredOutputValidationError, json.JSONDecodeError) as exc:
                rejected = {"error": "SOURCE_DATA_PAGE_SCHEMA_INVALID",
                            "diagnostic": str(exc)[:1200],
                            "requested_page": page_idx}
                continue
            try:
                page = _canonical_source_data_page(page)
            except ValueError as exc:
                # Reject the malformed page before it can enter the immutable
                # accepted tree; retry only this page with the actual bad paths.
                rejected = {
                    "error": str(exc),
                    "invalid_paths": [node["path"] for node in page["nodes"]],
                    "accepted_paths": sorted(used_paths),
                    "requested_page": page_idx,
                }
                continue
            proposed_root = (page["root_kind"], page["root_text"])
            if root_kind is not None and proposed_root != (root_kind, root_text):
                rejected = {
                    "error": "SOURCE_DATA_PAGE_ROOT_DRIFT",
                    "expected_root_kind": root_kind,
                    "expected_root_text": root_text,
                }
                continue
            fresh = []
            echoed = []
            conflicting = []
            seen_in_page = set()
            for node in page["nodes"]:
                path = node["path"]
                if path in seen_in_page:
                    conflicting.append(path)
                seen_in_page.add(path)
                if path not in used_paths:
                    fresh.append(node)
                elif nodes_by_path[path] == node:
                    echoed.append(path)
                else:
                    conflicting.append(path)
            # Repeated path with different contents is never a valid update.
            # Identical echoed nodes are non-progress context, not new data.
            if conflicting or (
                page["root_kind"] in {"map", "list"} and not fresh
            ):
                rejected = {
                    "error": (
                        "SOURCE_DATA_PAGE_CONFLICTING_PATH" if conflicting
                        else "SOURCE_DATA_PAGE_NO_NEW_PATH"
                    ),
                    "conflicting_paths": sorted(set(conflicting)),
                    "echoed_paths": sorted(set(echoed)),
                    "accepted_paths": sorted(used_paths),
                    "requested_page": page_idx,
                }
                continue
            if page["root_kind"] not in {"map", "list"} and (
                fresh or page["has_more"]
            ):
                rejected = {"error": "SOURCE_DATA_SCALAR_PAGE_INVALID"}
                continue
            # Validate the tentative aggregate BEFORE mutating the accepted
            # tree. A malformed scalar, scalar parent, or illegal array index
            # cannot be repaired after its path becomes immutable.
            staged = {
                "root_kind": proposed_root[0], "root_text": proposed_root[1],
                "nodes": [*nodes, *fresh],
            }
            try:
                _validate_source_data_delta(staged)
                if not page["has_more"]:
                    _source_data_from_nodes(staged)
            except ValueError as exc:
                rejected = {"error": str(exc),
                            "rejected_paths": [node["path"] for node in fresh],
                            "accepted_paths": sorted(used_paths),
                            "requested_page": page_idx}
                continue

            # Commit only a validated delta. Never add anything from a failed
            # correction attempt, and never erase an already accepted node.
            if root_kind is None:
                root_kind, root_text = proposed_root
            nodes.extend(fresh)
            for node in fresh:
                used_paths.add(node["path"])
                nodes_by_path[node["path"]] = node
            if len(nodes) > 512:
                raise ValueError("SOURCE_DATA_REQUIRES_DECOMPOSITION")
            if not page["has_more"]:
                response = {
                    "root_kind": root_kind,
                    "root_text": root_text,
                    "nodes": nodes,
                }
                # Completion was validated against the tentative aggregate,
                # before any accepted paths were committed.
                return response
            break
        else:
            raise ValueError(
                "SOURCE_DATA_PAGE_NO_SEMANTIC_PROGRESS: "
                + str(rejected.get("error") if rejected else "unknown")
            )
    raise ValueError("SOURCE_DATA_PAGES_REQUIRE_DECOMPOSITION")



def _validated_source_data_inference(delegate, messages, data_name, validate):
    """One correction budget shared by page repair and whole-tree recovery.

    Valid continuation pages do not consume the budget. An invalid root
    restarts the transaction; a rejected continuation may repair its delta.
    No failed or partial tree is journaled and nested retries cannot multiply.
    """
    from .structured_output import StructuredOutputValidationError
    retry_budget = [1]
    attempt = 0
    while True:
        try:
            combined = _collect_source_data_pages(
                delegate, messages, data_name + "_attempt_" + str(attempt),
                transaction_retry_budget=retry_budget)
            return combined, validate(combined)
        except (ValueError, StructuredOutputValidationError):
            if retry_budget[0] <= 0:
                raise
            retry_budget[0] -= 1
            attempt += 1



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


def _validate_source_data_delta(response: Mapping) -> None:
    """Validate irreversible tree invariants while allowing future parents.

    Intermediate pages can contain a child before its parent or temporarily
    leave a list gap. A declared scalar cannot acquire children, and a
    declared list can never have a non-canonical or out-of-range index.
    """
    rows = response["nodes"]
    if len(rows) > 512:
        raise ValueError("SOURCE_DATA_REQUIRES_DECOMPOSITION")
    kind = response["root_kind"]
    _source_atom(kind, response["root_text"])
    shapes = {(): kind}
    for row in rows:
        path = _source_pointer(row["path"])
        if path in shapes:
            raise ValueError("SOURCE_DATA_DUPLICATE_PATH")
        _source_atom(row["kind"], row["text"])
        shapes[path] = row["kind"]
    for path in shapes:
        if not path:
            continue
        # Every known ancestor must be a container, even if an intermediate
        # parent will only be supplied on a future page.
        for depth in range(len(path)):
            ancestor = path[:depth]
            parent_kind = shapes.get(ancestor)
            if parent_kind is None:
                continue
            if parent_kind not in {"map", "list"}:
                raise ValueError("SOURCE_DATA_PARENT_NOT_CONTAINER")
            if parent_kind == "list":
                leaf = path[depth]
                if not _INTEGER.fullmatch(leaf) or leaf.startswith("-") or leaf != str(int(leaf)):
                    raise ValueError("SOURCE_DATA_ARRAY_INDEX_INVALID")
                if int(leaf) >= 512:
                    raise ValueError("SOURCE_DATA_ARRAY_REQUIRES_DECOMPOSITION")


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


def _canonical_source_data_payload(unit: Mapping) -> tuple[str, str, str] | None:
    """Resolve a *materialized* source value, never a new model-authored guess.

    A worksheet data-resource description is a source WORK item, not a data
    value. A record may become a static producer only after a host stage has
    attached an exact typed value, source identity and byte digest. This is
    source-neutral: it works for any JSON-compatible domain, not named mods.
    """
    record = unit.get("source_platform_record")
    reference = unit.get("source_platform_record_ref")
    if not isinstance(record, Mapping) or not isinstance(reference, str):
        return None
    if not reference.startswith("resources_and_ui.data_resources["):
        return None
    if not record.get("source_requirement_id"):
        return None
    if "source_value" not in record:
        return None
    if record.get("source_value_origin") not in {
        "materialized_resource", "accepted_design_value",
    }:
        raise ValueError("SOURCE_DATA_MATERIALIZED_ORIGIN_REQUIRED: " + reference)
    digest = record.get("source_value_sha256")
    if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("SOURCE_DATA_MATERIALIZED_DIGEST_REQUIRED: " + reference)
    try:
        payload = json.dumps(
            record["source_value"], ensure_ascii=False, allow_nan=False,
            separators=(",", ":"),
        )
    except (TypeError, ValueError) as exc:
        raise ValueError("SOURCE_DATA_MATERIALIZED_PAYLOAD_INVALID: " + reference) from exc
    actual = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    if actual != digest:
        raise ValueError("SOURCE_DATA_MATERIALIZED_DIGEST_MISMATCH: " + reference)
    return reference, payload, record["source_value_origin"]


def source_data_candidate(unit: Mapping) -> bool:
    """Only an already materialized, checksum-bound immutable data value qualifies.

    Non-value source records (including data_resources with purpose/owner prose)
    remain real native/resource producer work for the code/artifact scheduler.
    They must not be substituted with an invented Java Map merely because a
    9B model labels them as configuration.
    """
    return _canonical_source_data_payload(unit) is not None


def select_source_producer(router, unit: Mapping, *,
                           original_requirement: str,
                           verified_prerequisites=()) -> str:
    """Host-owned source/data distinction, without an LLM classification call."""
    del router, original_requirement, verified_prerequisites
    return "immutable_data" if source_data_candidate(unit) else "native_or_live"


def materialize_source_data(router, unit: Mapping, *,
                            original_requirement: str) -> dict:
    """Compile an existing source-owned immutable value into real Java, no LLM.

    The first materialization stage must attach the canonical payload and its
    digest. This stage is a consumer of approved data, never an author of the
    missing gameplay rules, data or identifiers.
    """
    del router, original_requirement
    materialized = _canonical_source_data_payload(unit)
    if materialized is None:
        raise ValueError("SOURCE_DATA_PRODUCER_WORK_NOT_MATERIALIZED")
    reference, payload, origin = materialized
    plan = _configuration_value(payload, reference, None)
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
        "provenance": "materialized_source_value_unverified",
        "source_value_origin": origin,
        "runtime_verified": False,
    }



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


def verify_materialized_source_data(raw, class_body, units):
    """Recompile accepted data and verify the complete host-owned Java ABI.

    A matching record key or a non-null expression is not evidence of the
    approved value. Compare Java tokens (including literal contents), and
    reject additional access to the reserved mutable backing table.
    """
    from .java_region_parser import _name, _text, class_body_token_identity

    expected = {unit["name"]: materialize_source_data(
        None, unit, original_requirement="")["member_source"]
        for unit in units if source_data_candidate(unit)}
    table, getter = source_data_support_members()

    def references_table(node):
        pending = [node]
        while pending:
            current = pending.pop()
            if current.type == "identifier" and _text(raw, current) == _SOURCE_TABLE:
                return True
            pending.extend(current.named_children)
        return False

    seen = set()
    allowed = {**expected, _SOURCE_GETTER: getter, _SOURCE_TABLE: table} if expected else {}
    for node in class_body.named_children:
        key = _name(node, raw) if node.type == "method_declaration" else None
        if node.type == "field_declaration" and references_table(node):
            key = _SOURCE_TABLE
        if key in allowed:
            if key in seen or class_body_token_identity(_text(raw, node)) != (
                    class_body_token_identity(allowed[key])):
                raise ValueError("SOURCE_PLATFORM_DATA_MATERIALIZATION_UNVERIFIED: " + key)
            seen.add(key)
        elif key in {_SOURCE_GETTER, _SOURCE_TABLE} or references_table(node):
            raise ValueError("SOURCE_PLATFORM_DATA_MATERIALIZATION_UNVERIFIED: reserved table access")
    if seen != set(allowed):
        raise ValueError("SOURCE_PLATFORM_DATA_MATERIALIZATION_UNVERIFIED: missing canonical member")
    return set(expected)


__all__ = [
    "source_data_candidate", "select_source_producer",
    "materialize_source_data", "source_data_support_members",
]
