"""Materialize ordinary keyed registries in one typed response.

The model supplies values, never pointers, continuation flags, or Java. The
host lowers records to the same replayable node format as the tree compiler.
"""
from __future__ import annotations

import json

from .host_port_schema import closed_object
from .source_data_progress import SourceDataProgress
from .token_budgeted_text import token_budgeted_array, token_budgeted_text


def _fields(levels, references=()):
    # The llama transport encodes numeric JSON as decimal strings. Tag
    # them so "001" and similar string identifiers never change type.
    number = closed_object({"numeric": {"type": "string", "maxLength": 64,
                              "pattern": r"^-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?$"}})
    choices = [token_budgeted_text({"type": "string"}), {"type": "boolean"}, number, *references]
    if levels:
        choices.append(closed_object({"fields": _fields(levels - 1, references)}))
    value = {"anyOf": [*choices, token_budgeted_array({"anyOf": choices})]}
    return token_budgeted_array(closed_object({"key": token_budgeted_text(), "value": value}), min_items=1)


def _resolve_refs(value, ids):
    """Lower catalogue operands to the exact registered IDs before Java rendering."""
    if isinstance(value, list):
        return [_resolve_refs(item, ids) for item in value]
    if isinstance(value, dict):
        if "registered" in value:
            return ids[value["registered"]]
        return {key: _resolve_refs(item, ids) for key, item in value.items()}
    return value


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


def _registered_entries(data):
    return [{"key": key, "value": {"fields": fields}} for key, fields in data.items()]


def _batch_contract(evidence):
    rows = evidence["source_records"]
    registration = rows[0].get("registration") if len(rows) == 1 else None
    if registration:
        keys = registration["item_ids"]
        return (closed_object({key: _fields(0) for key in keys}),
                "All registered item IDs are fixed top-level keys. For each, return a nonempty list "
                "of {key,value} property pairs. Follow the registration requirements and supply "
                "the declared static attributes. Do not substitute examples for the registered IDs. ",
                _registered_entries)
    return _lookup_contract(evidence.get("registered_ids", ()))


def _lookup_contract(ids):
    instruction = "Return entries of {key,value}. Each top-level key is a distinct lookup key. "
    references = []
    if ids:
        references.append(closed_object({"registered": {
            "type": "integer", "minimum": 0, "maximum": len(ids) - 1}}))
        instruction += (
            "For registered game objects use {registered: zero-based index in registered_ids}. "
            "Use the exact ID for an object used as a key. Keep ordinary labels as strings. ")
    schema = closed_object({"entries": _fields(2, references)})
    return schema, instruction, lambda data: _resolve_refs(data["entries"], ids)


def _remember_registry_row(signatures, value):
    """Reject exact repeats; report distinct values sharing a key for repair."""
    signature = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)
    if signature in signatures:
        raise ValueError("REGISTRY_RECORD_INVALID_OR_DUPLICATE_KEY")
    has_conflict = bool(signatures)
    signatures.add(signature)
    return has_conflict


def _find_key_violations(fields, path=()):
    seen, bad = {}, []
    for field in fields:
        key = field["key"]
        value = field["value"]
        label = ".".join((*path, key)) if path else key
        if not key.strip():
            bad.append("<blank>" if not path else ".".join((*path, "<blank>")))
        elif _remember_registry_row(seen.setdefault(key, set()), value):
            bad.append(label)
        if isinstance(value, dict) and "fields" in value:
            bad.extend(_find_key_violations(value["fields"], (*path, key)))
        elif isinstance(value, list):
            for idx, item in enumerate(value):
                if isinstance(item, dict) and "fields" in item:
                    bad.extend(_find_key_violations(item["fields"], (*path, f"{key}[{idx}]")))
    return list(dict.fromkeys(bad))


def _request_registry_entries(delegate, evidence, schema, instructions, data_name, repair_note=""):
    system = (
        "Produce the complete finite keyed registry for this source in ONE response. "
        + instructions
        + "Every key inside entries or any {fields:[...]} list MUST be non-empty and "
        "unique at that level; to store multiple records under one category, use an "
        "array of {fields:[...]} records under a single key or give each entry a distinct "
        "lookup key. Use {numeric:\"2\"} for numbers, booleans, "
        "arrays or {fields:[{key,value},...]} for records. Preserve ordered groups as arrays "
        "of records, including all declared keys, quantities, field names, and relationships. "
        "Keep every data entry concrete and usable. Do not add headings, wrappers, example "
        "schemas, references, Java or serialized JSON. No pagination. Never invent live state."
        + repair_note
    )
    return delegate.generate_structured_data(
        "coder",
        [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(evidence, ensure_ascii=False)},
        ],
        data_name=data_name,
        parameters=schema,
    )


def _collect_with_key_repair(delegate, evidence, name, pointer, validate):
    schema, instructions, decode = _batch_contract(evidence)
    reply = _request_registry_entries(delegate, evidence, schema, instructions, name)
    entries = decode(validate(reply, schema))
    bad = _find_key_violations(entries)
    if bad:
        note = (
            " Previous response failed validation due to duplicate or blank keys: "
            + ", ".join(bad[:12])
            + ". Re-emit the complete registry with strictly unique, non-empty keys at every map level."
        )
        reply = _request_registry_entries(delegate, evidence, schema, instructions, name + "_repair", note)
        entries = decode(validate(reply, schema))
    nodes = []
    _emit_fields(nodes, (), entries, pointer)
    return {"root_kind": "map", "root_text": "", "nodes": nodes}


def collect_registry_entries(delegate, messages, identity, pointer, validate):
    name = "design_registry_entries_" + identity
    SourceDataProgress(name).before_call((), 0, 0)
    # Preserve the approved data and source quote. Replace the generic
    # incremental tree protocol rather than giving the model two contracts.
    evidence = json.loads(messages[-1]["content"])
    evidence.pop("contract", None)
    return _collect_with_key_repair(delegate, evidence, name, pointer, validate)
