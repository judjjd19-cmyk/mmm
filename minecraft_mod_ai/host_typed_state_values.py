"""Host-owned Java scalar literal lowering for canonical state writers.

A model may select a typed JSON value, not a Java statement or expression.
This is a syntax/type boundary; the originating behavior still needs a real
trigger, meaningful state transitions, and runtime gameplay verification.
"""
from __future__ import annotations

import json
import math
import re

_TYPES = {
    "boolean": "boolean", "java.lang.Boolean": "boolean", "Boolean": "boolean",
    "byte": "byte", "short": "short", "int": "int", "long": "long",
    "float": "float", "double": "double",
    "String": "string", "java.lang.String": "string",
}
_COLLECTION_VALUE_CASTS = {
    "boolean": "java.lang.Boolean", "long": "java.lang.Long",
    "double": "java.lang.Double", "string": "java.lang.String",
}


def _collection_scalar_reads(observations, kind):
    """Read only keys and positions whose value types the host materialized."""
    cast = _COLLECTION_VALUE_CASTS.get(kind)
    if cast is None:
        return []
    from .java_operation_ir import java_literal

    reads = []
    for row in observations:
        name = row["name"]
        if row["type"] == "java.util.Map":
            for key, value_type in sorted(row.get("key_types", {}).items()):
                if _TYPES.get(value_type) == kind:
                    key_source = java_literal(key, "java.lang.String")
                    reads.append(f"({cast}) {name}.get({key_source})")
        elif row["type"] == "java.util.List":
            for index, value_type in enumerate(row.get("item_types", ())):
                if _TYPES.get(value_type) == kind:
                    reads.append(f"({cast}) {name}.get({index})")
    return reads


def callback_value_sources(messages, frame, java_type, *, state_context=None):
    """Expose values the actual callback can supply to this exact typed slot."""
    from .host_verified_callback_ops import _callback_parameters

    kind = _TYPES.get(java_type.strip(), java_type.strip())
    parameters = _callback_parameters(frame)
    task = None
    for message in messages:
        if message.get("role") == "user":
            try:
                row = json.loads(message.get("content") or "{}")
            except (TypeError, ValueError):
                continue
            if isinstance(row, dict) and isinstance(row.get("verified_event_callback"), dict):
                task = row
    if task is None or [typ for typ, _ in parameters] != task["verified_event_callback"].get("parameters"):
        return {}
    observations = frame.get("host_runtime_value_inputs", ())
    values = [row["name"] for row in observations
              if _TYPES.get(row["type"], row["type"]) == kind]
    values.extend(_collection_scalar_reads(observations, kind))
    has_observed_type = bool(values)
    already_sampled = {row["direct_input"] for row in observations if "direct_input" in row}
    if state_context is not None:
        from .host_callback_state_context import callback_state_reads
        types = {key for key, value in _TYPES.items() if value == kind}
        values.extend(callback_state_reads(frame, java_types=types, context=state_context))
    for typ, name in parameters:
        if _TYPES.get(typ, typ) == kind:
            values.append(name)
        if has_observed_type:
            continue
        for api in task.get("callback_input_api") or ():
            if api.get("verified_class") != typ:
                continue
            for member in api.get("members") or ():
                method = member.get("name") or ""
                output = member.get("return_type")
                if (member.get("kind") == "METHOD" and not member.get("static")
                        and not member.get("parameters") and not member.get("throws")
                        and _TYPES.get(output, output) == kind
                        and re.fullmatch(r"(?:get|is|has|read|peek)[A-Za-z0-9_$]+", method)):
                    values.append(f"{name}.{method}()")
    unique = [value for value in dict.fromkeys(values) if value not in already_sampled]
    return {"v" + str(i): expression for i, expression in enumerate(unique)}


def typed_value_schema(java_type: str) -> dict:
    """Use the JSON decoder to disallow code tokens in a scalar slot."""
    kind = _TYPES.get(java_type.strip())
    if kind is None:
        raise ValueError("CALLBACK_REQUIRED_STATE_TYPED_VALUE_UNSUPPORTED: " + java_type)
    value = {"type": "string"} if kind == "string" else (
        {"type": "boolean"} if kind == "boolean" else
        {"type": "integer"} if kind in {"byte", "short", "int", "long"} else
        {"type": "number"}
    )
    if kind in {"byte", "short", "int", "long"}:
        limits = {"byte": (-128, 127), "short": (-32768, 32767),
                  "int": (-(2 ** 31), 2 ** 31 - 1),
                  "long": (-(2 ** 63), 2 ** 63 - 1)}
        value["minimum"], value["maximum"] = limits[kind]
    if kind == "string":
        value["maxLength"] = 1024
    return {"type": "object", "properties": {"value": value},
            "required": ["value"], "additionalProperties": False}


def lower_typed_java_value(row: dict, java_type: str) -> str:
    """Compile exactly one model-selected JSON primitive to a Java literal."""
    kind = _TYPES.get(java_type.strip())
    if kind is None:
        raise ValueError("CALLBACK_REQUIRED_STATE_TYPED_VALUE_UNSUPPORTED: " + java_type)
    if not isinstance(row, dict) or set(row) != {"value"}:
        raise ValueError("CALLBACK_REQUIRED_STATE_VALUE_SCHEMA_INVALID")
    value = row["value"]
    if kind == "boolean":
        if type(value) is not bool:
            raise ValueError("CALLBACK_REQUIRED_STATE_VALUE_TYPE_MISMATCH")
        return "true" if value else "false"
    if kind == "string":
        if not isinstance(value, str) or len(value) > 1024:
            raise ValueError("CALLBACK_REQUIRED_STATE_VALUE_TYPE_MISMATCH")
        # JSON escapes Java string syntax too, except JSON permits \u2028 and
        # \u2029 as literal characters. Escape those for portable Java source.
        return json.dumps(value, ensure_ascii=True)
    if kind in {"byte", "short", "int", "long"}:
        if type(value) is not int:
            raise ValueError("CALLBACK_REQUIRED_STATE_VALUE_TYPE_MISMATCH")
        low, high = {"byte": (-128, 127), "short": (-32768, 32767),
                     "int": (-(2 ** 31), 2 ** 31 - 1),
                     "long": (-(2 ** 63), 2 ** 63 - 1)}[kind]
        if not low <= value <= high:
            raise ValueError("CALLBACK_REQUIRED_STATE_VALUE_OUT_OF_RANGE")
        return str(value) + ("L" if kind == "long" else "")
    if type(value) not in (float, int) or not math.isfinite(float(value)):
        raise ValueError("CALLBACK_REQUIRED_STATE_VALUE_TYPE_MISMATCH")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("CALLBACK_REQUIRED_STATE_VALUE_TYPE_MISMATCH") from exc
    if not math.isfinite(number):
        raise ValueError("CALLBACK_REQUIRED_STATE_VALUE_OUT_OF_RANGE")
    if kind == "float" and abs(number) > 3.4028235e38:
        raise ValueError("CALLBACK_REQUIRED_STATE_VALUE_OUT_OF_RANGE")
    return repr(number) + ("f" if kind == "float" else "d")



def state_update_reader(frame, slot, name, context):
    """Bind read/modify/write to the very same receiver, type and owner context."""
    from .host_typed_state_access import verified_state_accessor_symbols
    if slot["value_type"] not in {"int", "long", "float", "double"}:
        return None
    args = ["java.util.Map"] if slot["contextual"] else []
    for member in verified_state_accessor_symbols(frame.get("host_state_access", ())).values():
        if (member["owner"] == slot["owner"] and member["name"] == "readState_" + name
                and member.get("parameters") == args and member.get("return_type") == slot["value_type"]):
            return member["owner"] + "." + member["name"] + "(" + (context if args else "") + ")"
    return None


def state_value_choices(sources, slot, reader, *, computed):
    from .structured_json_schema import closed_object_schema
    options = []
    if sources:
        options.append(closed_object_schema({"source_id": {"type": "string", "enum": list(sources)}}))
    if slot["value_type"] in _TYPES:
        literal = typed_value_schema(slot["value_type"])
        options.append(literal)
        if reader:
            options.append(closed_object_schema({"delta": literal["properties"]["value"]}))
    if computed:
        options.append(closed_object_schema({"compute": {"type": "string", "enum": ["expression"]}}))
    if not options:
        raise ValueError("CALLBACK_REQUIRED_STATE_TYPED_VALUE_UNSUPPORTED: " + slot["value_type"])
    return options[0] if len(options) == 1 else {"oneOf": options}


def state_value_expression(row, sources, slot, reader):
    """The scalar transport carries data, never Java syntax or accessor names."""
    if "compute" in row:
        return None
    if "source_id" in row:
        return sources[row["source_id"]]
    if "delta" in row:
        delta = lower_typed_java_value({"value": row["delta"]}, slot["value_type"])
        return reader + " + (" + delta + ")"
    return lower_typed_java_value(row, slot["value_type"])
