"""Typed source-design operands, separate from materialized Java object identities."""
from __future__ import annotations

import json
import math
import re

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
    if len(candidates) != len(plan["types"]) or not 1 <= len(entries) <= 64:
        raise ValueError("SOURCE_MIXED_POPULATION_INVALID")
    seen = set()
    output = []
    for entry in entries:
        if len(entry) != len(candidates):
            raise ValueError("SOURCE_MIXED_ENTRY_ARITY_INVALID")
        args, identities = [], []
        for slot, operand in enumerate(entry):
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
            and bool(atom.get("source_text"))
            and any(candidates)
            and any(kind in _SCALAR_TYPES for kind in plan["types"])
            and all(bool(page) or kind in _SCALAR_TYPES
                    for kind, page in zip(plan["types"], candidates, strict=True)))


def plan_mixed_population(atom, plan, candidates, choose):
    """Perform bounded source-value authoring before Java body generation."""
    if not mixed_population_supported(atom, plan, candidates):
        return None
    count = choose(atom, "source_values_entry_count", {"count": {
        "type": "integer", "minimum": 1, "maximum": 64}}, {
            "source_work": "produce_typed_collection_values",
            "storage": plan, "registered_operands": candidates,
            "scalar_origin": "new_unverified_game_design",
        })["count"]
    entries = []
    for entry in range(count):
        operands = []
        for slot, kind in enumerate(plan["types"]):
            page = candidates[slot]
            if page:
                # Registered object identities are never authored as strings.
                index = choose(atom, f"source_values_{entry}_{slot}_registered",
                    {"index": {"type": "integer", "enum": list(range(len(page)))}}, {
                        "storage": plan, "entry": entry, "slot": slot,
                        "prior_entries": entries, "selected_operands": operands,
                        "registered_operands": page,
                    })["index"]
                operands.append({"origin": "registered", "index": index,
                                 "ref": page[index]["ref"]})
            else:
                value = choose(atom, f"source_values_{entry}_{slot}_scalar",
                    {"value": scalar_schema(kind)}, {
                        "source_work": "author_new_design_scalar",
                        "storage": plan, "entry": entry, "slot": slot,
                        "prior_entries": entries, "selected_operands": operands,
                        "source_value_origin": "new_unverified_game_design",
                    })["value"]
                scalar_expression(kind, value)
                operands.append({"origin": "new_unverified_game_design", "value": value})
        entries.append(operands)
    result = dict(plan)
    result["mixed_inputs"] = candidates
    result["mixed_entries"] = entries
    result["mixed_writes"] = compile_mixed_population(result, candidates, entries)
    result["mixed_source_provenance"] = "host_compiled_new_design_values_unverified"
    return result
