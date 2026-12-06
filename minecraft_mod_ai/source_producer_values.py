"""Typed source-design operands, separate from materialized Java object identities."""
from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping

_SCALAR_TYPES = (
    "java.lang.String", "java.lang.Boolean", "java.lang.Integer",
    "java.lang.Long", "java.lang.Double",
)


def scalar_expression(kind, value):
    """Lower a typed scalar; never accept model-authored Java expressions."""
    if kind == "java.lang.String":
        if (not isinstance(value, str) or not 1 <= len(value) <= 128
                or any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in value)):
            raise ValueError("SOURCE_DESIGN_STRING_INVALID")
        return json.dumps(value, ensure_ascii=False)
    if kind == "java.lang.Boolean":
        if type(value) is not bool:
            raise ValueError("SOURCE_DESIGN_BOOLEAN_INVALID")
        return "true" if value else "false"
    if kind in {"java.lang.Integer", "java.lang.Long"}:
        bits = 32 if kind == "java.lang.Integer" else 64
        if type(value) is not int or not -(1 << (bits - 1)) <= value < (1 << (bits - 1)):
            raise ValueError("SOURCE_DESIGN_INTEGER_INVALID")
        return str(value) + ("L" if bits == 64 else "")
    if kind == "java.lang.Double":
        if (type(value) not in {float, int} or abs(value) > 1e100
                or not math.isfinite(float(value))):
            raise ValueError("SOURCE_DESIGN_NUMBER_INVALID")
        return repr(float(value)) + "d"
    raise ValueError("SOURCE_DESIGN_SCALAR_TYPE_UNSUPPORTED")


def scalar_schema(kind):
    if kind == "java.lang.String":
        return {"type": "string", "minLength": 1, "maxLength": 128}
    if kind == "java.lang.Boolean":
        return {"type": "boolean"}
    if kind in {"java.lang.Integer", "java.lang.Long"}:
        bits = 32 if kind == "java.lang.Integer" else 64
        return {"type": "integer", "minimum": -(1 << (bits - 1)),
                "maximum": (1 << (bits - 1)) - 1}
    if kind == "java.lang.Double":
        return {"type": "number", "minimum": -1e100, "maximum": 1e100}
    raise ValueError("SOURCE_DESIGN_SCALAR_TYPE_UNSUPPORTED")


def compile_mixed_population(plan, candidates, entries):
    """Re-derive all Java writes from typed design values or exact registered refs."""
    from .source_producer_abi import _NESTED, _STORAGE
    if (len(candidates) != len(plan["types"]) or not entries
            or not any(candidates) or all(candidates)
            or any(not page and kind not in _SCALAR_TYPES
                   for page, kind in zip(candidates, plan["types"], strict=True))):
        raise ValueError("SOURCE_MIXED_POPULATION_INVALID")
    seen = set()
    output = []
    for entry in entries:
        if len(entry) != len(candidates):
            raise ValueError("SOURCE_MIXED_ENTRY_ARITY_INVALID")
        args, identities = [], []
        for slot, operand in enumerate(entry):
            if not isinstance(operand, Mapping):
                raise ValueError("SOURCE_MIXED_OPERAND_ORIGIN_INVALID")
            kind = plan["types"][slot]
            if operand.get("origin") == "registered":
                index = operand.get("index")
                if type(index) is not int or not 0 <= index < len(candidates[slot]):
                    raise ValueError("SOURCE_MIXED_REGISTERED_INDEX_INVALID")
                row = candidates[slot][index]
                if (row["type"] != kind or operand.get("ref") != row["ref"]
                        or not re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*(?:\.[A-Za-z_$][A-Za-z0-9_$]*)+", row["owner"])
                        or not re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", row["name"])
                        or not re.fullmatch(r"[a-f0-9]{64}", row["source_hash"])):
                    raise ValueError("SOURCE_MIXED_REGISTERED_IDENTITY_INVALID")
                args.append(row["owner"] + "." + row["name"])
                identities.append(("registered", row["ref"]))
            elif operand.get("origin") == "new_unverified_game_design":
                if candidates[slot]:
                    raise ValueError("SOURCE_MIXED_REGISTERED_SLOT_ORIGIN_DRIFT")
                expression = scalar_expression(kind, operand.get("value"))
                args.append(expression)
                identities.append(("design", kind, expression))
            else:
                raise ValueError("SOURCE_MIXED_OPERAND_ORIGIN_INVALID")
        identity = tuple(identities) if plan["kind"] in _NESTED else identities[0]
        if identity in seen:
            raise ValueError("SOURCE_MIXED_DUPLICATE_ENTRY")
        seen.add(identity)
        if plan["kind"] in _NESTED:
            inner = _STORAGE[_NESTED[plan["kind"]]][1]
            output.append(plan["field"] + ".computeIfAbsent(" + args[0]
                          + ", key -> new " + inner + "<>()).add(" + args[1] + ");")
        else:
            operation = "put" if plan["kind"] == "map" else "add"
            output.append(plan["field"] + "." + operation + "(" + ", ".join(args) + ");")
    return output


def mixed_population_supported(atom, plan, candidates):
    # Newly authored scalar data is not an inspected Minecraft runtime value.
    # At least one actual source object must anchor a mixed collection. A
    # separate explicit value-definition route owns wholly authored data.
    record = atom.get("record") or {}
    return (bool(record.get("source_requirement_id"))
            and bool(atom.get("responsibility") or atom.get("source_text"))
            and any(candidates) and not all(candidates)
            and any(kind in _SCALAR_TYPES for kind in plan["types"])
            and all(bool(page) or kind in _SCALAR_TYPES
                    for kind, page in zip(plan["types"], candidates, strict=True)))


def plan_mixed_population(atom, plan, candidates, choose, *, recovery=None):
    """Perform bounded source-value authoring before Java body generation."""
    if not mixed_population_supported(atom, plan, candidates):
        return None
    from .source_producer_abi import _NESTED, _selection_catalogue
    from .generation_source_recovery import SourceDependencyFailure

    def unresolved():
        return SourceDependencyFailure("SOURCE_STORAGE_POPULATION_UNRESOLVED",
                                       atomic_ref=atom["atomic_ref"])

    # If the key domain is finite, do not request more distinct keys than
    # actually exist. A boolean scalar has only two possible values.
    capacities = [len(page) if page else 2 if kind == "java.lang.Boolean" else None
                  for kind, page in zip(plan["types"], candidates, strict=True)]
    maximum = capacities[0]
    if plan["kind"] in _NESTED:
        maximum = (None if maximum is None or capacities[1] is None
                   else maximum * capacities[1])
    cardinality = {"type": "integer", "minimum": 0}
    if maximum is not None:
        cardinality["maximum"] = maximum
    count = choose(atom, "source_values_entry_count", {"count": cardinality}, {
            "source_work": "produce_typed_collection_values",
            "storage": plan, "operand_catalogues": _selection_catalogue(candidates),
            "scalar_origin": "new_unverified_game_design",
            "maximum_entry_count": maximum,
            "count_contract": "Choose the required number of entries, not maximum capacity. Use 0 when the mapping is unresolved.",
        })["count"]
    if type(count) is not int or count < 1 or (maximum is not None and count > maximum):
        raise unresolved()
    entries = []
    slot_names = ["key", "value"][:len(candidates)]
    slot_schema = {}
    for name, kind, page in zip(slot_names, plan["types"], candidates, strict=True):
        slot_schema[name] = ({"type": "integer", "minimum": 0,
                              "maximum": len(page) - 1} if page else scalar_schema(kind))

    def compact_entry(entry):
        return {name: operand["index"] if operand["origin"] == "registered" else operand["value"]
                for name, operand in zip(slot_names, entry, strict=True)}

    def operand(slot, value):
        kind, page = plan["types"][slot], candidates[slot]
        if page:
            if type(value) is not int or not 0 <= value < len(page):
                raise ValueError("SOURCE_MIXED_REGISTERED_INDEX_INVALID")
            return {"origin": "registered", "index": value, "ref": page[value]["ref"]}
        scalar_expression(kind, value)
        return {"origin": "new_unverified_game_design", "value": value}

    def slot_identity(slot, value):
        return (value["index"] if candidates[slot]
                else scalar_expression(plan["types"][slot], value["value"]))

    def single_entry(rejected):
        selected = []
        nested = plan["kind"] in _NESTED
        for slot, name in enumerate(slot_names):
            # For a map, key identity is unique; for nested containers,
            # the pair is unique. An already admitted key can be reused
            # only when another distinct nested value remains available.
            forbidden = []
            if slot == 0 and not nested:
                forbidden = [slot_identity(0, row[0]) for row in entries]
            elif slot == 0 and nested:
                # Do not select a key whose finite value domain has already
                # been completely consumed. Otherwise the subsequent scalar
                # slot is impossible even while other keys remain available.
                finite_values = (
                    len(candidates[1]) if candidates[1] else
                    2 if plan["types"][1] == "java.lang.Boolean" else None
                )
                if finite_values is not None:
                    by_key = {}
                    for row in entries:
                        by_key.setdefault(slot_identity(0, row[0]), set()).add(
                            slot_identity(1, row[1]))
                    forbidden = [
                        key for key, values in by_key.items()
                        if len(values) >= finite_values
                    ]
            elif slot == 1 and nested:
                forbidden = [slot_identity(1, row[1]) for row in entries
                             if slot_identity(0, row[0]) == slot_identity(0, selected[0])]
            page = candidates[slot]
            kind = plan["types"][slot]
            if page:
                allowed = [index for index in range(len(page)) if index not in forbidden]
                if not allowed:
                    raise unresolved()
                schema = {"value": {"type": "integer", "enum": [-1, *allowed]}}
            elif kind == "java.lang.Boolean":
                allowed = [value for value in (False, True)
                           if scalar_expression(kind, value) not in forbidden]
                if not allowed:
                    raise unresolved()
                schema = {"value": {"type": "boolean", "enum": allowed}}
            else:
                schema = {"value": scalar_schema(kind)}
            for attempt in range(2):
                answer = choose(atom, f"source_values_entry_{len(entries)}_slot_{slot}_{attempt}",
                    schema, {"storage": plan, "entry_count": count,
                             "entry_index": len(entries), "operand_index": slot,
                             "operand_catalogues": _selection_catalogue(candidates),
                             "accepted_entries": [compact_entry(row) for row in entries],
                             "selected_operands": selected,
                             "forbidden_operand_identities": forbidden,
                             "page_recovery": rejected})["value"]
                if page and answer == -1:
                    raise unresolved()
                try:
                    item = operand(slot, answer)
                    if slot_identity(slot, item) in forbidden:
                        raise ValueError("SOURCE_MIXED_DUPLICATE_ENTRY")
                except ValueError as exc:
                    rejected = {"reason": str(exc), "value": answer}
                    continue
                selected.append(item)
                break
            else:
                raise unresolved()
        compile_mixed_population(plan, candidates, [*entries, selected])
        return selected

    # A rejected page is never published. Recovery changes the actual
    # decoding frontier to individual operands and finite admissible domains.
    scalar_recovery = recovery
    while len(entries) < count:
        if scalar_recovery is not None:
            entries.append(single_entry(scalar_recovery))
            continue
        size = min(4, count - len(entries))
        schema = {"rows": {"type": "array", "minItems": size, "maxItems": size,
                           "items": {"type": "object", "properties": slot_schema,
                                     "required": slot_names, "additionalProperties": False}}}
        payload = {
            "storage": plan, "entry_count": count, "page_start": len(entries), "page_size": size,
            "operand_catalogues": _selection_catalogue(candidates),
            "accepted_entries": [compact_entry(row) for row in entries],
            "slot_origins": dict(zip(slot_names, ["registered_index" if page else
                                "new_unverified_game_design" for page in candidates], strict=True)),
        }
        rejected = None
        for attempt in range(2):
            answer = choose(atom, f"source_values_page_{len(entries)}_{attempt}", schema,
                            {**payload, "rejected_page": rejected})["rows"]
            staged = []
            try:
                if not isinstance(answer, list) or len(answer) != size:
                    raise ValueError("SOURCE_MIXED_PAGE_SIZE_INVALID")
                for row in answer:
                    if not isinstance(row, Mapping) or set(row) != set(slot_names):
                        raise ValueError("SOURCE_MIXED_ENTRY_ARITY_INVALID")
                    staged.append([operand(slot, row[name])
                                   for slot, name in enumerate(slot_names)])
                compile_mixed_population(plan, candidates, [*entries, *staged])
            except ValueError as exc:
                rejected = {"reason": str(exc), "rows": answer}
                continue
            entries.extend(staged)
            break
        else:
            scalar_recovery = {"reason": "mixed_page_selection_failed",
                               "failed_page_start": len(entries), "rejected_page": rejected}
    result = dict(plan)
    result["mixed_inputs"] = candidates
    result["mixed_entries"] = entries
    result["mixed_writes"] = compile_mixed_population(result, candidates, entries)
    result["mixed_source_provenance"] = "host_compiled_new_design_values_unverified"
    return result
