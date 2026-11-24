"""Typed, source-owned storage declarations; no model-authored Java type strings.

Only concrete Java types, actual materialized registered values, and explicit
storage requirements are admitted. Allocation is not a source effect or proof
of a connected consumer. Native operations retain the independent API gate.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping

_VALUE_TYPES = (
    "java.lang.String", "java.lang.Boolean", "java.lang.Integer",
    "java.lang.Long", "java.lang.Double", "java.lang.Float",
    "java.lang.Byte", "java.lang.Short", "java.lang.Character",
    "java.util.UUID",
)
_STORAGE = {
    "list": ("java.util.List", "java.util.ArrayList", 1),
    "set": ("java.util.Set", "java.util.LinkedHashSet", 1),
    "map": ("java.util.Map", "java.util.LinkedHashMap", 2),
}
_MODES = ("native_operation", *_STORAGE, "source_required")
_IDENTIFIER = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_FQCN = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*(?:\.[A-Za-z_$][A-Za-z0-9_$]*)+")
_FIELD_PREFIX = "__mmmSourceSlot"
_READER_PREFIX = "readSourcePart"


def storage_types(registered_fields):
    """Use only actual materialized element types plus concrete JDK values."""
    return tuple(dict.fromkeys((*_VALUE_TYPES, *sorted({
        row["type"] for row in registered_fields
        if isinstance(row, Mapping) and isinstance(row.get("type"), str)
        and _FQCN.fullmatch(row["type"])
        and row["type"] != "java.lang.Object"
    }))))


def storage_identity(atom):
    method = atom.get("method")
    if not isinstance(method, str) or not re.fullmatch(
            r"produceSourcePart[a-f0-9]{20}", method):
        raise ValueError("SOURCE_STORAGE_ATOMIC_ID_INVALID")
    suffix = method.removeprefix("produceSourcePart")
    return _FIELD_PREFIX + suffix, _READER_PREFIX + suffix


def compile_storage(atom, mode, types, type_indices):
    """Compile a semantic slot selection into immutable field/getter ABI."""
    if mode not in _STORAGE:
        raise ValueError("SOURCE_STORAGE_KIND_INVALID")
    interface, implementation, arity = _STORAGE[mode]
    if (not isinstance(type_indices, (list, tuple)) or len(type_indices) != arity
            or any(type(i) is not int or not 0 <= i < len(types)
                   for i in type_indices)):
        raise ValueError("SOURCE_STORAGE_TYPE_SELECTION_INVALID")
    selected = [types[i] for i in type_indices]
    if any(not isinstance(t, str) or not _FQCN.fullmatch(t)
           or t == "java.lang.Object" for t in selected):
        raise ValueError("SOURCE_STORAGE_UNBOUND_TYPE")
    field, reader = storage_identity(atom)
    java_type = interface + "<" + ", ".join(selected) + ">"
    return {
        "atomic_ref": atom["atomic_ref"], "method": atom["method"],
        "field": field, "reader": reader, "kind": mode,
        "types": selected, "java_type": java_type,
        "initializer": "new " + implementation + "<>()",
    }


def storage_field(plan):
    return {"name": plan["field"], "type": plan["java_type"],
            "visibility": "private", "static": True, "final": True,
            "host_storage_plan": plan}


def storage_reader(plan):
    return {"name": plan["reader"], "return_type": plan["java_type"],
            "visibility": "public", "static": True, "type_parameters": "",
            "parameters": [], "throws": [], "annotations": [],
            "host_storage_reader": plan}


def reader_expression(plan):
    # Copy the container so the consumer cannot silently mutate the producer.
    # The source type remains exactly the type chosen from the real catalogue.
    interface, implementation, _arity = _STORAGE[plan["kind"]]
    wrapper = {"list": "unmodifiableList", "set": "unmodifiableSet",
               "map": "unmodifiableMap"}[plan["kind"]]
    return ("java.util.Collections." + wrapper + "(new " + implementation
            + "<>(" + plan["field"] + "))")


def plan_source_producer(router, unit, prerequisites):
    """Plan each original atomic output before any Java declaration/body.

    A model selects a concrete executable storage ABI or a native effect.
    It cannot invent fields/types/initializers, or substitute a new source
    when the necessary representation is missing. The decisions are scoped
    to the original record identity; no feature vocabulary drives routing.
    """
    from .fixed_template_generation import _validate_native_arguments
    from .runtime_registry_projection import _fields
    from .source_owned_producers import bind_source_producer_declaration

    producer = unit.get("host_source_producer")
    if not isinstance(producer, Mapping):
        raise ValueError("SOURCE_PRODUCER_OWNER_METADATA_REQUIRED")
    fields = _fields(prerequisites)
    types = storage_types(fields)
    if len(types) > 256:
        raise ValueError("SOURCE_STORAGE_TYPE_CATALOGUE_REQUIRES_DECOMPOSITION")
    plans = []
    methods = {}
    def choose(atom, action, props, context):
        schema = {"type": "object", "properties": props,
                  "required": list(props), "additionalProperties": False}
        payload = {
            "protocol": "mmm/typed-source-producer-v1",
            "source_record": producer["record"], "source_atom": atom,
            "existing_output_contracts": plans, **context,
        }
        digest = hashlib.sha256(json.dumps(
            [payload, schema], ensure_ascii=False, sort_keys=True,
            separators=(",", ":")).encode()).hexdigest()[:20]
        result = router.generate_structured_data(
            "coder", [
                {"role": "system", "content": (
                    "Select the typed source operation contract. Native operation "
                    "requires a real inspected external effect, not a generic "
                    "initializer. Choose a collection only for an actual required "
                    "owned output; its elements/keys must use the supplied type IDs. "
                    "Use source_required when no supported contract represents "
                    "the original source obligation. No Java source or invented types."
                )},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ], data_name="source_producer_abi_" + action + "_" + digest,
            parameters=schema)
        return _validate_native_arguments(result, schema)

    for atom in producer["atoms"]:
        mode = choose(atom, "mode", {"mode": {"type": "string",
                      "enum": list(_MODES)}}, {
                          "storage_shapes": {k: v[0] for k, v in _STORAGE.items()},
                          "available_types": list(enumerate(types)),
                      })["mode"]
        if mode == "source_required":
            raise ValueError("SOURCE_PRODUCER_ABI_UNRESOLVED: " + atom["atomic_ref"])
        if mode == "native_operation":
            continue
        count = _STORAGE[mode][2]
        selected = []
        for index in range(count):
            selected.append(choose(atom, "type_" + str(index), {
                "type_index": {"type": "integer", "enum": list(range(len(types)))},
            }, {"storage_kind": mode, "type_slot": index,
                "selected_type_indices": selected,
                "available_types": list(enumerate(types))})["type_index"])
        plan = compile_storage(atom, mode, types, selected)
        plans.append(plan)
        methods[atom["method"]] = plan
    parts = bind_source_producer_declaration(unit, {
        "visibility": "private", "static": True,
        "superclass": "", "interfaces": [], "constructors": [],
        "fields": [storage_field(plan) for plan in plans],
        "methods": [],
    })
    for method in parts["methods"]:
        if method["name"] in methods:
            method["host_storage_write"] = methods[method["name"]]
    parts["methods"].extend(storage_reader(plan) for plan in plans)
    return parts


def project_owned_members(members, *, owner, signature):
    """Preserve the actual owned data ABI, not unrelated lifecycle helpers."""
    return [
        item for item in members if isinstance(item, Mapping)
        and (str(item.get("signature") or "") == signature
             or (isinstance(owner, str) and owner
                 and item.get("owner") == owner
                 and (item.get("kind") == "field"
                      or item.get("kind") == "method"
                      and str(item.get("name") or "").startswith(_READER_PREFIX))))
    ]


def verify_storage_write(body, plan, owner):
    """Prove an admitted body reaches its exact allocated field.

    The final Java compiler still checks actual argument types. A lifecycle
    call, local collection mutation or another atom's field is not a write
    to this source output. Reject local shadowing of the host-owned slot.
    """
    from .java_region_parser import _parse, _text
    field = plan["field"]
    if not _IDENTIFIER.fullmatch(field) or not _IDENTIFIER.fullmatch(owner):
        raise ValueError("SOURCE_STORAGE_OWNER_INVALID")
    methods = {
        "list": {"add": (1, 2), "addAll": (1, 2), "set": (2,)},
        "set": {"add": (1,), "addAll": (1,)},
        "map": {"put": (2,), "putAll": (1,), "putIfAbsent": (2,)},
    }[plan["kind"]]
    raw, tree = _parse("class MmmSourceStorage { void f() {\n" + body + "\n} }")
    method = tree.named_children[0].child_by_field_name("body").named_children[0]
    root = method.child_by_field_name("body")
    nodes = [root]
    while nodes:
        node = nodes.pop()
        if node.type in {"variable_declarator", "formal_parameter", "catch_formal_parameter"}:
            name = node.child_by_field_name("name")
            if name is not None and _text(raw, name) == field:
                raise ValueError("SOURCE_STORAGE_FIELD_SHADOWED: " + field)
        if node.type == "enhanced_for_statement":
            name = node.child_by_field_name("name")
            if name is not None and _text(raw, name) == field:
                raise ValueError("SOURCE_STORAGE_FIELD_SHADOWED: " + field)
        nodes.extend(node.named_children)

    # Conservative effect proof: a direct reachable write is enough for
    # structural admission. A branch-only write needs a real control-flow
    # backend and must not be certified by searching arbitrary descendants.
    for statement in root.named_children:
        if statement.type in {"return_statement", "throw_statement"}:
            break
        if statement.type != "expression_statement":
            continue
        for call in statement.named_children:
            if call.type != "method_invocation":
                continue
            receiver = call.child_by_field_name("object")
            name = call.child_by_field_name("name")
            arguments = call.child_by_field_name("arguments")
            if (receiver is not None and name is not None and arguments is not None
                    and _text(raw, receiver) in {field, owner + "." + field}
                    and len(arguments.named_children) in methods.get(_text(raw, name), ())):
                return
    raise ValueError("SOURCE_STORAGE_OUTPUT_NOT_WRITTEN: " + field)
