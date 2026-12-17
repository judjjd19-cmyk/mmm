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

from .source_data_progress import SourceDataProgress
from .source_runtime_values import _configuration_value
from .java_region_parser import _parse
from .token_budgeted_text import token_budgeted_text, token_budgeted_array

_SOURCE_TABLE = "__mmmSourceData"
_SOURCE_GETTER = "mmmSourceRecordData"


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
        "root_text": token_budgeted_text({"type": "string"}),
        "nodes": token_budgeted_array({
                "type": "object",
                "properties": {
                    "path": token_budgeted_text({"type": "string", "minLength": 1}),
                    "kind": {
                        "type": "string",
                        "enum": ["map", "list", "string", "integer", "number", "boolean"],
                    },
                    "text": token_budgeted_text({"type": "string"}),
                },
                "required": ["path", "kind", "text"],
                "additionalProperties": False,
        }),
    },
    "required": ["root_kind", "root_text", "nodes"],
    "additionalProperties": False,
}


_INTEGER = re.compile(r"-?(?:0|[1-9][0-9]*)\Z")
_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?\Z")


# Model pages contain only direct children of a host-selected container.
# Paths and array indices exist only in the aggregate host receipt.
_SOURCE_DATA_PAGE_SCHEMA = {
    "type": "object",
    "properties": {
        "root_kind": _SOURCE_DATA_NODE_SCHEMA["properties"]["root_kind"],
        "root_text": _SOURCE_DATA_NODE_SCHEMA["properties"]["root_text"],
        "nodes": token_budgeted_array({
            "type": "object",
            "properties": {
                "key": token_budgeted_text({"type": "string"}),
                "kind": _SOURCE_DATA_NODE_SCHEMA["properties"]["root_kind"],
                "text": token_budgeted_text({"type": "string"}),
            },
            "required": ["key", "kind", "text"],
            "additionalProperties": False,
        }),
        "has_more": {"type": "boolean"},
    },
    "required": ["root_kind", "root_text", "nodes", "has_more"],
    "additionalProperties": False,
}


def _source_atom_text_schema(kind):
    # The selected type owns its lexical representation. Containers do not
    # have a separate value: their contents are authored in child pages.
    if kind in {"map", "list"}:
        return {"type": "string", "const": ""}
    if kind == "boolean":
        return {"type": "string", "enum": ["true", "false"]}
    if kind == "integer":
        return {"type": "string", "maxLength": 64, "pattern": r"^-?(?:0|[1-9][0-9]*)$"}
    if kind == "number":
        return {"type": "string", "maxLength": 64,
                "pattern": r"^-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?$"}
    return token_budgeted_text({"type": "string"})


def _child_page_schema(kind, depth, *, accepted_keys=()):
    from copy import deepcopy
    kinds = _SOURCE_DATA_NODE_SCHEMA["properties"]["root_kind"]["enum"]
    if kind is None:
        # The first page selects an entire valid root shape, rather than
        # independently selecting a type, incompatible text, and children.
        return {"anyOf": [_child_page_schema(choice, depth) for choice in kinds]}
    if kind not in kinds:
        raise ValueError("SOURCE_DATA_FIXED_ROOT_KIND_INVALID")
    schema = deepcopy(_SOURCE_DATA_PAGE_SCHEMA)
    props = schema["properties"]
    children = props["nodes"]
    props["root_kind"] = {"type": "string", "const": kind}
    props["root_text"] = _source_atom_text_schema(kind)
    if kind in {"map", "list"}:
        children["minItems"] = 0
        key = (token_budgeted_text({"type": "string", "minLength": 1})
               if kind == "map" else {"type": "string", "const": ""})
        # Resolve key ownership in host assembly, not a growing decoder grammar.
        # Exact duplicates are idempotent; conflicting values require correction.
        choices = kinds
        children["items"] = {"anyOf": [
            {"type": "object", "properties": {
                "key": deepcopy(key),
                "kind": {"type": "string", "const": choice},
                "text": _source_atom_text_schema(choice),
            }, "required": ["key", "kind", "text"], "additionalProperties": False}
            for choice in choices]}
    else:
        children.pop("x-mmm-token-budgeted-array", None)
        children["maxItems"] = 0
        props["has_more"] = {"type": "boolean", "const": False}
    return schema


def _host_pointer(parts):
    return "/" + "/".join(part.replace("~", "~0").replace("/", "~1")
                          for part in parts)


def _collect_source_data_pages(
    delegate, messages, data_name, *, fixed_root_kind=None,
    transaction_retry_budget=None, require_nonempty_root=False, role="coder", progress=None,
):
    """Author values, not addressing instructions.

    The host owns traversal, parents, append positions, and RFC-6901
    encoding. A model page describes only one container's immediate values.
    Pending child containers are real host work items, even after the model
    closes its parent. Only the complete tree can enter the journal.
    """
    from collections import deque
    from .fixed_template_generation import _validate_native_arguments
    from .structured_output import StructuredOutputValidationError
    from .model_output_atomicity_contract import (
        effective_model_transport_schema, structured_output_token_ceiling,
    )
    from .execution_contract_policy import PLANNER_RECORD_PAGE_OUTPUT_TOKEN_CEILING

    progress = progress or SourceDataProgress(data_name)
    pending = deque([((), fixed_root_kind)])
    nodes = []
    root_kind = root_text = None
    page_idx = 0
    while pending:
        parent, kind = pending.popleft()
        siblings = {}
        while True:
            schema = _child_page_schema(kind, len(parent),
                                        accepted_keys=tuple(siblings) if kind == "map" else ())
            # _child_page_schema allows a final empty page for every container.
            structured_output_token_ceiling(
                effective_model_transport_schema(schema),
                absolute_ceiling=PLANNER_RECORD_PAGE_OUTPUT_TOKEN_CEILING,
            )
            context = {
                "container_keys": list(parent),
                "container_kind": kind,
                "accepted_sibling_count": len(siblings),
                "accepted_map_keys": list(siblings) if kind == "map" else [],
                "recent_siblings": list(siblings.values())[-12:],
                "accepted_nodes_count": len(nodes),
                "recent_tree_nodes": nodes[-16:],
                "contract": (
                    "Provide a finite concrete value, never an expanding template. "
                    "Return all remaining immediate children that fit, then set has_more=false. "
                    "A map child key is its literal property name; a list "
                    "child key is empty. The host assigns array positions "
                    "and visits every nested map/list separately. For a "
                    "container child, text is empty. has_more means more "
                     "siblings in this container, not descendants. "
                    "Do not repeat keys already accepted; the host owns key identity. "
                    "If this container "
                     "is complete, return nodes=[] and has_more=false. "
                     "Never add another value merely to close a container."
                ),
            }
            rejected = None
            accepted = False
            corrections = 1 if transaction_retry_budget is not None and page_idx == 0 else 3
            for correction in range(corrections):
                if correction and transaction_retry_budget is not None:
                    if transaction_retry_budget[0] <= 0:
                        break
                    transaction_retry_budget[0] -= 1
                name = data_name
                if correction:
                    name += "_repair_" + str(correction)
                name += "_page_" + str(page_idx)
                remaining = progress.before_call(parent, len(pending), len(nodes))
                request_context = dict(context, spare_calls_after_queued_containers=remaining)
                if rejected:
                    request_context["rejected_page"] = rejected
                try:
                    page = _validate_native_arguments(
                        delegate.generate_structured_data(
                            role, [*messages, {"role": "user", "content": json.dumps(
                                request_context, ensure_ascii=False, sort_keys=True)}],
                            data_name=name, parameters=schema,
                        ), schema)
                except (StructuredOutputValidationError, json.JSONDecodeError) as exc:
                    rejected = {"error": "SOURCE_DATA_PAGE_SCHEMA_INVALID",
                                "diagnostic": str(exc)[:1200]}
                    continue
                try:
                    chosen = page["root_kind"]
                    _source_atom(chosen, page["root_text"])
                    if chosen not in {"map", "list"}:
                        if parent or page["nodes"] or page["has_more"]:
                            raise ValueError("SOURCE_DATA_SCALAR_PAGE_INVALID")
                        return {"root_kind": chosen, "root_text": page["root_text"],
                                "nodes": []}
                    staged = {}
                    fresh = []
                    children = []
                    for row in page["nodes"]:
                        _source_atom(row["kind"], row["text"])
                        if chosen == "list":
                            if row["key"]:
                                raise ValueError("SOURCE_DATA_LIST_KEY_NOT_EMPTY")
                            key = str(len(siblings) + len(staged))
                        else:
                            key = row["key"]
                            if not key:
                                raise ValueError("SOURCE_DATA_EMPTY_MAP_KEY")
                        if key in staged:
                            if staged[key] == row:
                                continue
                            raise ValueError("SOURCE_DATA_PAGE_CONFLICTING_KEY")
                        if key in siblings:
                            if siblings[key] == row:
                                continue
                            raise ValueError("SOURCE_DATA_PAGE_CONFLICTING_KEY")
                        parts = (*parent, key)
                        staged[key] = row
                        fresh.append({"path": _host_pointer(parts),
                                      "kind": row["kind"], "text": row["text"]})
                        if row["kind"] in {"map", "list"}:
                            children.append((parts, row["kind"]))
                    # General data trees can contain empty containers. A caller
                    # that needs a concrete collection value must reject an empty
                    # first root page before accepting or journaling any result.
                    if require_nonempty_root and not parent and not siblings and not fresh:
                        raise ValueError("SOURCE_DATA_ROOT_COLLECTION_EMPTY")
                    if not fresh and page["has_more"]:
                        raise ValueError("SOURCE_DATA_PAGE_NO_NEW_KEY")
                    # An explicit terminal map page containing only identical
                    # already-accepted values is an idempotent close. Any
                    # conflicting value was rejected above; no content is
                    # fabricated or removed.
                except ValueError as exc:
                    rejected = {"error": str(exc)}
                    continue
                if root_kind is None:
                    root_kind, root_text = chosen, page["root_text"]
                kind = chosen
                progress.observe(parent, page)
                siblings.update(staged)
                nodes.extend(fresh)
                pending.extend(children)
                page_idx += 1
                accepted = True
                break
            if not accepted:
                raise ValueError("SOURCE_DATA_PAGE_NO_SEMANTIC_PROGRESS: "
                                 + str(rejected.get("error") if rejected else "unknown"))
            if not page["has_more"]:
                break
    response = {"root_kind": root_kind, "root_text": root_text, "nodes": nodes}
    _source_data_from_nodes(response)
    return response


def _validated_source_data_inference(delegate, messages, data_name, validate, *,
                                     require_nonempty_root=False):
    """One correction budget shared by page repair and whole-tree recovery.

    Valid continuation pages do not consume the budget. An invalid root
    restarts the transaction; a rejected continuation may repair its delta.
    No failed or partial tree is journaled and nested retries cannot multiply.
    """
    from .structured_output import StructuredOutputValidationError
    progress = SourceDataProgress(data_name)
    retry_budget = [1]
    attempt = 0
    correction = None
    while True:
        try:
            scoped = messages if correction is None else [
                *messages, {"role": "user", "content": json.dumps({
                    "rejected_tree_diagnostic": correction,
                    "instruction": "Correct the original typed source data. Preserve all source obligations and do not repeat the rejected tree.",
                }, ensure_ascii=False)}]
            combined = _collect_source_data_pages(
                delegate, scoped, data_name + "_attempt_" + str(attempt),
                transaction_retry_budget=retry_budget, progress=progress,
                require_nonempty_root=require_nonempty_root)
            return combined, validate(combined)
        except (ValueError, StructuredOutputValidationError) as error:
            if retry_budget[0] <= 0:
                raise
            retry_budget[0] -= 1
            attempt += 1
            correction = str(error)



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
            # A complete tree cannot have more direct list slots than
            # its total node count. Reject impossible indices before allocating.
            if index >= len(rows):
                raise ValueError("SOURCE_DATA_ARRAY_GAP_OR_EMPTY")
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
            for child in value.values():
                check_complete(child)
        elif isinstance(value, list):
            if any(child is missing for child in value):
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
    "source_data_candidate",
    "materialize_source_data", "source_data_support_members",
]
