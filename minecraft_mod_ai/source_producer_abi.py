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
_NESTED = {"map_list": "list", "map_set": "set"}
_MODES = ("native_operation", *_STORAGE, *_NESTED, "source_required")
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
    if mode not in _STORAGE and mode not in _NESTED:
        raise ValueError("SOURCE_STORAGE_KIND_INVALID")
    interface, implementation, arity = _STORAGE["map" if mode in _NESTED else mode]
    if (not isinstance(type_indices, (list, tuple)) or len(type_indices) != arity
            or any(type(i) is not int or not 0 <= i < len(types)
                   for i in type_indices)):
        raise ValueError("SOURCE_STORAGE_TYPE_SELECTION_INVALID")
    selected = [types[i] for i in type_indices]
    if any(not isinstance(t, str) or not _FQCN.fullmatch(t)
           or t == "java.lang.Object" for t in selected):
        raise ValueError("SOURCE_STORAGE_UNBOUND_TYPE")
    field, reader = storage_identity(atom)
    rendered = list(selected)
    if mode in _NESTED:
        rendered[1] = _STORAGE[_NESTED[mode]][0] + "<" + rendered[1] + ">"
    java_type = interface + "<" + ", ".join(rendered) + ">"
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
    if plan["kind"] in _NESTED:
        inner = _NESTED[plan["kind"]]
        implementation = _STORAGE[inner][1]
        wrapper = "unmodifiableList" if inner == "list" else "unmodifiableSet"
        return ("java.util.Collections.unmodifiableMap(" + plan["field"]
                + ".entrySet().stream().collect(java.util.stream.Collectors.toMap("
                + "entry -> entry.getKey(), entry -> java.util.Collections."
                + wrapper + "(new " + implementation + "<>(entry.getValue())), "
                + "(left, right) -> left, java.util.LinkedHashMap::new)))")
    interface, implementation, _arity = _STORAGE[plan["kind"]]
    wrapper = {"list": "unmodifiableList", "set": "unmodifiableSet",
               "map": "unmodifiableMap"}[plan["kind"]]
    return ("java.util.Collections." + wrapper + "(new " + implementation
            + "<>(" + plan["field"] + "))")


def registered_population_candidates(plan, fields):
    """Concrete checked source operands grouped by the actual Java slot type."""
    result = []
    for kind in plan["types"]:
        candidates = [dict(row) for row in fields
                      if row.get("type") == kind]
        if any(not isinstance(row.get("ref"), str)
               or not isinstance(row.get("owner"), str) or not _FQCN.fullmatch(row["owner"])
               or not isinstance(row.get("name"), str) or not _IDENTIFIER.fullmatch(row["name"])
               or not isinstance(row.get("source_hash"), str)
               or not re.fullmatch(r"[a-f0-9]{64}", row["source_hash"])
               for row in candidates):
            raise ValueError("SOURCE_STORAGE_REGISTERED_OPERAND_INVALID")
        if len({row["ref"] for row in candidates}) != len(candidates):
            raise ValueError("SOURCE_STORAGE_REGISTERED_OPERAND_DUPLICATE")
        result.append(candidates)
    return result


def compile_registered_population(plan, candidates, selections):
    """Lower exact materialized Java field references; never invent values."""
    if len(candidates) != len(plan["types"]) or not selections:
        raise ValueError("SOURCE_STORAGE_REGISTERED_POPULATION_EMPTY")
    seen = set()
    statements = []
    for selection in selections:
        if (len(selection) != len(candidates)
                or any(type(index) is not int or not 0 <= index < len(candidates[pos])
                       for pos, index in enumerate(selection))):
            raise ValueError("SOURCE_STORAGE_REGISTERED_OPERAND_SELECTION_INVALID")
        rows = [candidates[pos][index] for pos, index in enumerate(selection)]
        if any(row["type"] != kind for row, kind in zip(rows, plan["types"], strict=True)):
            raise ValueError("SOURCE_STORAGE_REGISTERED_OPERAND_TYPE_MISMATCH")
        identity = tuple(row["ref"] for row in rows) if plan["kind"] in _NESTED else rows[0]["ref"]
        if identity in seen:
            raise ValueError("SOURCE_STORAGE_REGISTERED_KEY_DUPLICATE")
        seen.add(identity)
        values = [row["owner"] + "." + row["name"] for row in rows]
        if plan["kind"] in _NESTED:
            implementation = _STORAGE[_NESTED[plan["kind"]]][1]
            statements.append(plan["field"] + ".computeIfAbsent(" + values[0]
                              + ", key -> new " + implementation + "<>()).add("
                              + values[1] + ");")
        else:
            operation = "put" if plan["kind"] == "map" else "add"
            statements.append(plan["field"] + "." + operation + "(" + ", ".join(values) + ");")
    return statements


def producer_operation_catalog(atom, fields, symbols):
    """Carry actual registered values and inspected native signatures to ABI selection.

    The registered catalogue is derived from materialized source, not from
    the model's proposed Java names. Native signatures use the same
    record-specific inspection as the subsequent body author.
    """
    from .source_platform_member_units import inspected_source_record_apis

    registered = []
    seen = set()
    for row in fields:
        if (not isinstance(row, Mapping)
                or not isinstance(row.get("ref"), str)
                or not isinstance(row.get("owner"), str)
                or not _FQCN.fullmatch(row["owner"])
                or not isinstance(row.get("name"), str)
                or not _IDENTIFIER.fullmatch(row["name"])
                or not isinstance(row.get("type"), str)
                or not _FQCN.fullmatch(row["type"])
                or not isinstance(row.get("source_hash"), str)
                or not re.fullmatch(r"[a-f0-9]{64}", row["source_hash"])
                or row["ref"] in seen):
            raise ValueError("SOURCE_PRODUCER_OPERAND_CATALOGUE_INVALID")
        seen.add(row["ref"])
        registered.append({k: row[k] for k in
                           ("ref", "owner", "name", "type", "source_hash")})
    return {
        "registered_operands": sorted(registered, key=lambda row: row["ref"]),
        "inspected_native_operations": inspected_source_record_apis(
            atom["record"], symbols or {}, record_ref=atom["record_ref"]),
    }


def plan_source_producer(router, unit, prerequisites, *, symbols=None):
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
        catalogue = producer_operation_catalog(atom, fields, symbols)
        mode = choose(atom, "mode", {"mode": {"type": "string",
                      "enum": list(_MODES)}}, {
                          "storage_shapes": {**{k: v[0] for k, v in _STORAGE.items()},
                              **{k: "java.util.Map<K," + _STORAGE[v][0] + "<V>>"
                                 for k, v in _NESTED.items()}},
                          "available_types": list(enumerate(types)),
                          **catalogue,
                      })["mode"]
        if mode == "source_required":
            raise ValueError("SOURCE_PRODUCER_ABI_UNRESOLVED: " + atom["atomic_ref"])
        if mode == "native_operation":
            continue
        count = _STORAGE["map" if mode in _NESTED else mode][2]
        selected = []
        for index in range(count):
            selected.append(choose(atom, "type_" + str(index), {
                "type_index": {"type": "integer", "enum": list(range(len(types)))},
            }, {"storage_kind": mode, "type_slot": index,
                "selected_type_indices": selected,
                "available_types": list(enumerate(types)),
                **catalogue})["type_index"])
        plan = compile_storage(atom, mode, types, selected)
        candidates = registered_population_candidates(plan, fields)
        # When every slot can be populated from real registered values, let
        # the model choose exact input identities rather than generate Java.
        # Arbitrary runtime-derived/literal inputs retain native source work.
        if all(candidates) and all(len(page) <= 256 for page in candidates):
            population = choose(atom, "population", {"population": {
                "type": "string", "enum": ["registered_values", "native_operation", "source_required"],
            }}, {"storage": plan, "registered_operands": candidates})["population"]
            if population == "source_required":
                raise ValueError("SOURCE_STORAGE_POPULATION_UNRESOLVED: " + atom["atomic_ref"])
            if population == "registered_values":
                nested = mode in _NESTED
                maximum = (min(256, len(candidates[0]) * len(candidates[1]))
                           if nested else len(candidates[0]))
                count = choose(atom, "entry_count", {"count": {
                    "type": "integer", "enum": list(range(1, maximum + 1)),
                }}, {"storage": plan, "registered_operands": candidates})["count"]
                entries = []
                used = set()
                for entry in range(count):
                    selected_operands = []
                    for pos, page in enumerate(candidates):
                        if nested:
                            allowed = ([i for i in range(len(page))
                                        if any((i, j) not in used for j in range(len(candidates[1])))]
                                       if pos == 0 else
                                       [i for i in range(len(page))
                                        if (selected_operands[0], i) not in used])
                        else:
                            allowed = [i for i in range(len(page))
                                       if pos != 0 or i not in used]
                        index = choose(atom, "entry_" + str(entry) + "_operand_" + str(pos),
                            {"index": {"type": "integer", "enum": allowed}},
                            {"storage": plan, "entry_index": entry, "operand_index": pos,
                             "registered_operands": [dict(index=i, **page[i]) for i in allowed],
                             "accepted_entries": entries, "selected_operands": selected_operands})["index"]
                        selected_operands.append(index)
                    used.add(tuple(selected_operands) if nested else selected_operands[0])
                    entries.append(selected_operands)
                plan["registered_population"] = entries
                plan["registered_inputs"] = candidates
                plan["registered_writes"] = compile_registered_population(plan, candidates, entries)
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


def project_owned_members(members, *, owner, signature, readers=()):
    """Preserve owned data and exact, earlier producer reader ABIs."""
    allowed = {(r["owner"], r["name"], r["signature"]) for r in readers}
    return [
        item for item in members if isinstance(item, Mapping)
        and ((str(item.get("signature") or "") == signature
              and (not owner or item.get("owner") == owner))
             or (isinstance(owner, str) and owner and item.get("owner") == owner
                 and (item.get("kind") == "field" or
                      (item.get("kind") == "method" and
                       str(item.get("name") or "").startswith(_READER_PREFIX))))
             or (item.get("kind") == "method"
                 and (item.get("owner"), item.get("name"), item.get("signature")) in allowed))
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
        "map_list": {}, "map_set": {},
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
            if (plan["kind"] in _NESTED and receiver is not None
                    and receiver.type == "method_invocation" and name is not None
                    and _text(raw, name) == "add" and arguments is not None
                    and len(arguments.named_children) == 1):
                base = receiver.child_by_field_name("object")
                called = receiver.child_by_field_name("name")
                args = receiver.child_by_field_name("arguments")
                if (base is not None and _text(raw, base) in {field, owner + "." + field}
                        and called is not None and _text(raw, called) == "computeIfAbsent"
                        and args is not None and len(args.named_children) == 2):
                    factory = args.named_children[1]
                    implementation = _STORAGE[_NESTED[plan["kind"]]][1]
                    if (factory.type == "lambda_expression"
                            and re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*->new"
                                             + re.escape(implementation) + r"<>\(\)",
                                             _without_space(_text(raw, factory)))):
                        return
            if (receiver is not None and name is not None and arguments is not None
                    and _text(raw, receiver) in {field, owner + "." + field}
                    and len(arguments.named_children) in methods.get(_text(raw, name), ())):
                return
    raise ValueError("SOURCE_STORAGE_OUTPUT_NOT_WRITTEN: " + field)


def _without_space(text):
    return "".join(text.split())


def verify_materialized_storage(raw, nested, atom, producer_node):
    """Reconstruct the typed output ABI from actual Java after compile/repair.

    This is intentionally source proof, not runtime evidence. No field or
    getter may substitute for the source operation that populates it.
    """
    from .java_region_parser import _text, _name
    field, reader = storage_identity(atom)
    body = nested.child_by_field_name("body")
    fields, readers = [], []
    for member in body.named_children:
        if member.type == "field_declaration":
            for child in member.named_children:
                if child.type == "variable_declarator" and _name(child, raw) == field:
                    fields.append((member, child))
        elif member.type == "method_declaration" and _name(member, raw) == reader:
            readers.append(member)
    if not fields and not readers:
        return None
    if len(fields) != 1 or len(readers) != 1:
        raise ValueError("SOURCE_STORAGE_OUTPUT_ABI_MISSING: " + field)
    declared, variable = fields[0]
    getter = readers[0]
    declared_type = _text(raw, declared.child_by_field_name("type"))
    normalized = _without_space(declared_type)
    match = re.fullmatch(r"(java\.util\.(?:List|Set|Map))<([^<>]+)>", normalized)
    nested = re.fullmatch(r"java\.util\.Map<([^<>,]+),java\.util\.(List|Set)<([^<>,]+)>>", normalized)
    if nested is not None:
        mode = "map_" + nested[2].lower()
        kinds = (nested[1], nested[3])
    elif match is not None:
        mode = {value[0]: key for key, value in _STORAGE.items()}[match[1]]
        kinds = tuple(match[2].split(","))
    else:
        raise ValueError("SOURCE_STORAGE_OUTPUT_TYPE_INVALID: " + field)
    plan = compile_storage(atom, mode, kinds, tuple(range(len(kinds))))
    modifiers = next((c for c in declared.named_children if c.type == "modifiers"), None)
    flags = set(_text(raw, modifiers).split()) if modifiers is not None else set()
    value = variable.child_by_field_name("value")
    if (not {"private", "static", "final"} <= flags or value is None
            or _without_space(_text(raw, value)) != _without_space(plan["initializer"])):
        raise ValueError("SOURCE_STORAGE_OUTPUT_INITIALIZER_DRIFT: " + field)
    getter_flags = next((c for c in getter.named_children if c.type == "modifiers"), None)
    parameters = getter.child_by_field_name("parameters")
    return_type = getter.child_by_field_name("type")
    getter_body = getter.child_by_field_name("body")
    if (getter_flags is None or not {"public", "static"} <= set(_text(raw, getter_flags).split())
            or parameters is None or parameters.named_children or return_type is None
            or _without_space(_text(raw, return_type)) != normalized
            or getter_body is None
            or _without_space(_text(raw, getter_body))
               != _without_space("{ return " + reader_expression(plan) + "; }")):
        raise ValueError("SOURCE_STORAGE_OUTPUT_READER_DRIFT: " + field)
    producer_body = producer_node.child_by_field_name("body")
    verify_storage_write(_text(raw, producer_body)[1:-1], plan, _name(nested, raw))
    return plan


def verify_connected_storage_consumers(raw, root, storage_outputs, source_consumers):
    """Require a structurally consumed read, not a detached producer store.

    Only later source operations with an existing lifecycle proof are admitted
    by this narrow backend. A genuine runtime/event-only consumer needs a
    separate typed callback binding, not a guessed association. Calls or field
    reads must reach an effect or returned value used by the consumer; a bare
    getter statement, self-read, or dead branch is not a consumer.
    """
    from .java_region_parser import _text
    from .host_source_callback_values import _effect_dependencies
    for output in storage_outputs:
        owner, plan, index = output["owner"], output["plan"], output["index"]
        field, reader = plan["field"], plan["reader"]
        found = False
        for consumer in source_consumers:
            if consumer["index"] <= index:
                continue
            method = consumer["method"]
            body = method.child_by_field_name("body")
            if body is None:
                continue
            dependency_ids = _effect_dependencies(raw, body, predicate=False)
            # Verify an exact receiver/field on the admitted source operation,
            # rather than accepting the occurrence of a matching word.
            if not ({field, reader} & dependency_ids):
                continue
            pending = [body]
            while pending:
                node = pending.pop()
                if node.type == "method_invocation":
                    name = node.child_by_field_name("name")
                    receiver = node.child_by_field_name("object")
                    args = node.child_by_field_name("arguments")
                    if (name is not None and _text(raw, name) == reader
                            and args is not None and not args.named_children
                            and ((receiver is not None and _text(raw, receiver) == owner)
                                 or (receiver is None and consumer["owner"] == owner))):
                        if node.parent.type != "expression_statement":
                            found = True
                if node.type == "field_access":
                    obj = node.child_by_field_name("object")
                    name = node.child_by_field_name("field")
                    if (obj is not None and name is not None
                            and _text(raw, obj) == owner and _text(raw, name) == field
                            and consumer["owner"] == owner):
                        if node.parent.type != "assignment_expression":
                            found = True
                pending.extend(node.named_children)
                if found:
                    break
            if found:
                break
        if not found:
            raise ValueError("SOURCE_STORAGE_CONSUMER_UNCONNECTED: " + plan["atomic_ref"])
