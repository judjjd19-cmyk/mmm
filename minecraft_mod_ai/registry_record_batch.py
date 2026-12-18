"""Materialize ordinary keyed registries in one typed response.

The model supplies values, never pointers, continuation flags, or Java. The
host lowers records to the same replayable node format as the tree compiler.
"""
from __future__ import annotations

import json

from .host_port_schema import closed_object
from .source_data_progress import SourceDataProgress
from .token_budgeted_text import token_budgeted_array, token_budgeted_text


def _fields(levels):
    # The llama transport encodes numeric JSON as decimal strings. Tag
    # them so "001" and similar string identifiers never change type.
    number = closed_object({"numeric": {"type": "string", "maxLength": 64,
                              "pattern": r"^-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?$"}})
    choices = [token_budgeted_text({"type": "string"}), {"type": "boolean"}, number]
    if levels:
        choices.append(closed_object({"fields": _fields(levels - 1)}))
    value = {"anyOf": [*choices, token_budgeted_array({"anyOf": choices})]}
    return token_budgeted_array(closed_object({"key": token_budgeted_text(), "value": value}), min_items=1)


_SCHEMA = closed_object({"entries": _fields(2)})


def _emit(nodes, path, value, pointer):
    if isinstance(value, dict) and "numeric" in value:
        text = value["numeric"]
        kind = "integer" if text.lstrip("-").isdigit() else "number"
        nodes.append({"path": pointer(path), "kind": kind, "text": text})
    elif isinstance(value, dict):
        nodes.append({"path": pointer(path), "kind": "map", "text": ""})
        _emit_fields(nodes, path, value["fields"], pointer)
    elif isinstance(value, list):
        nodes.append({"path": pointer(path), "kind": "list", "text": ""})
        for index, item in enumerate(value):
            _emit(nodes, (*path, str(index)), item, pointer)
    else:
        kind = {str: "string", bool: "boolean"}[type(value)]
        text = value if kind == "string" else json.dumps(value, allow_nan=False)
        nodes.append({"path": pointer(path), "kind": kind, "text": text})


def _emit_fields(nodes, path, fields, pointer):
    seen = set()
    for field in fields:
        key = field["key"]
        if not key.strip() or key in seen:
            raise ValueError("REGISTRY_RECORD_INVALID_OR_DUPLICATE_KEY")
        seen.add(key)
        _emit(nodes, (*path, key), field["value"], pointer)


def _batch_contract(evidence):
    rows = evidence["source_records"]
    registration = rows[0].get("registration") if len(rows) == 1 else None
    if not registration:
        return _SCHEMA, "Return entries of {key,value}. Each top-level key is a distinct lookup key. "
    return (closed_object({key: _fields(0) for key in registration["item_ids"]}),
            "All registered item IDs are fixed top-level keys. For each, return a nonempty list "
            "of {key,value} property pairs. Follow the registration requirements and supply "
            "the declared static attributes. Do not substitute examples for the registered IDs. ")


def _batch_entries(data, schema):
    if schema is _SCHEMA:
        return data["entries"]
    return [{"key": key, "value": {"fields": data[key]}} for key in schema["properties"]]


def collect_registry_entries(delegate, messages, identity, pointer, validate):
    name = "design_registry_entries_" + identity
    SourceDataProgress(name).before_call((), 0, 0)
    # Preserve the approved data and source quote. Replace the generic
    # incremental tree protocol rather than giving the model two contracts.
    evidence = json.loads(messages[-1]["content"])
    evidence.pop("contract", None)
    schema, instructions = _batch_contract(evidence)
    reply = delegate.generate_structured_data("coder", [
        {"role": "system", "content": (
            "Produce the complete finite keyed registry for this source in ONE response. "
            + instructions + "Use strings for identifiers, {numeric:\"2\"} for numbers, booleans, arrays or {fields:[{key,value},...]} "
            "for records. Preserve ordered groups as arrays of records, including all "
            "declared keys, quantities, field names, and relationships. Keep every data "
            "entry concrete and usable. Do not add headings, wrappers, example schemas, "
            "references, Java or serialized JSON. No pagination. Never invent live state.")},
        {"role": "user", "content": json.dumps(evidence, ensure_ascii=False)}],
        data_name=name, parameters=schema)
    entries = _batch_entries(validate(reply, schema), schema)
    nodes = []
    _emit_fields(nodes, (), entries, pointer)
    return {"root_kind": "map", "root_text": "", "nodes": nodes}
