"""Source-agnostic, host-owned producer graph for standalone worksheet obligations.

A source connection cannot implement an absent producer inside a no-argument
initializer method. Build an actual owner type before any connection is
authored, with one owned implementation operation for each original atomic
source span. Java is still checked independently; this is not gameplay proof.
"""
from __future__ import annotations

import hashlib
import json
from collections import OrderedDict
from collections.abc import Mapping, Sequence

from .source_platform_data_compiler import source_data_candidate


def _canonical_owner_identity(reference: str, record: Mapping) -> str:
    return json.dumps(
        {"record_ref": reference, "record": dict(record)},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False,
    )


def source_producer_owner(reference: str, record: Mapping) -> str:
    """Stable typed owner derived from the original source identity."""
    digest = hashlib.sha256(
        _canonical_owner_identity(reference, record).encode("utf-8")
    ).hexdigest()[:20]
    return "MmmSourceProducer" + digest


def source_producer_method(atomic: Mapping) -> str:
    """Exactly one producer entrypoint for an exact source-span identity."""
    reference = atomic.get("atomic_ref")
    content = atomic.get("source_text")
    if not isinstance(reference, str) or not reference:
        raise ValueError("SOURCE_PRODUCER_ATOMIC_REFERENCE_REQUIRED")
    if not isinstance(content, str):
        raise ValueError("SOURCE_PRODUCER_ATOMIC_CONTENT_REQUIRED")
    # Preserve unaffected siblings across source changes, but invalidate
    # a producer body whenever its exact original clause changes.
    identity = json.dumps(
        {"atomic_ref": reference, "source_text": content},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )
    return "produceSourcePart" + hashlib.sha256(
        identity.encode("utf-8")
    ).hexdigest()[:20]


def build_source_producer_units(source_units: Sequence[dict]) -> list[dict]:
    """Bind each non-immutable source obligation to a real nested owner.

    This stage never guesses game features from strings or marks content
    complete. Immutable materialized data keeps its existing typed lowering.
    Live/registry/presentation connection methods delegate to a typed owner
    whose full implementation must be authored, parsed and later compiled.
    """
    grouped: OrderedDict[str, list[dict]] = OrderedDict()
    for unit in source_units:
        if "source_platform_atomic" not in unit or source_data_candidate(unit):
            continue
        reference = unit["source_platform_record_ref"]
        grouped.setdefault(reference, []).append(unit)
    result = []
    occupied = {unit.get("name") for unit in source_units}
    for reference, original_units in grouped.items():
        record = original_units[0]["source_platform_record"]
        owner = source_producer_owner(reference, record)
        if owner in occupied:
            raise ValueError("SOURCE_PRODUCER_OWNER_COLLISION: " + owner)
        occupied.add(owner)
        atoms = []
        methods = set()
        for unit in original_units:
            if unit["source_platform_record"] != record:
                raise ValueError("SOURCE_PRODUCER_ORIGINAL_RECORD_DRIFT: " + reference)
            atomic = unit["source_platform_atomic"]
            method = source_producer_method(atomic)
            if method in methods:
                raise ValueError("SOURCE_PRODUCER_METHOD_COLLISION: " + method)
            methods.add(method)
            unit["host_source_producer_link"] = {
                "owner": owner, "method": method,
                "atomic_ref": atomic["atomic_ref"],
            }
            atoms.append({
                "method": method,
                "record_ref": reference,
                "atomic_ref": atomic["atomic_ref"],
                "source_text": atomic["source_text"],
                "responsibility": atomic["responsibility"],
                "record": dict(record),
                **{key: atomic[key] for key in ("execution_side", "route") if key in atomic},
            })
        result.append({
            "kind": "class",
            "name": owner,
            "purpose": (
                "Implement the typed, source-owned producer for "
                + reference + ". Every independent source span has its own "
                "host-fixed producer method. Declare required fields, helper "
                "methods and types before the source connection is generated. "
                "The owner must implement the original requirements with real "
                "inspected APIs and materialized resources, not placeholder "
                "state, helper calls, logs or declarations alone."
            ),
            "host_source_producer": {
                "record_ref": reference,
                "record": dict(record),
                "atoms": atoms,
            },
        })
    return result


def source_producer_fixed_methods(unit: Mapping) -> list[dict]:
    """Signatures are fixed by the host, not proposed by the small coder."""
    producer = unit.get("host_source_producer")
    if not isinstance(producer, Mapping):
        return []
    return [{
        "name": atom["method"],
        "visibility": "private",
        "static": True,
        "return_type": "void",
        "type_parameters": "",
        "parameters": [],
        "throws": [],
        "annotations": [],
    } for atom in producer["atoms"]]


def bind_source_producer_declaration(unit: Mapping, authored: Mapping) -> dict:
    """Preserve allowed model-authored helpers and inject mandatory producer ABI."""
    producer = unit.get("host_source_producer")
    if not isinstance(producer, Mapping):
        raise ValueError("SOURCE_PRODUCER_OWNER_METADATA_REQUIRED")
    parts = dict(authored)
    parts["visibility"] = "private"
    parts["static"] = True
    parts["superclass"] = ""
    parts["interfaces"] = []
    methods = parts.get("methods")
    if not isinstance(methods, list):
        raise ValueError("SOURCE_PRODUCER_METHOD_METADATA_INVALID")
    forced = source_producer_fixed_methods(unit)
    forced_by_name = {method["name"]: method for method in forced}
    # The mandatory ABI is owned exclusively by the host, not by a model
    # declaration. Discard every model-authored declaration of a reserved
    # method before planning bodies, even if its signature differs. Only the
    # canonical, separately verified host method will be emitted. Never
    # silently rename arbitrary non-reserved helpers or suppress their clashes.
    helpers = []
    helper_names = set()
    for method in methods:
        if not isinstance(method, Mapping):
            raise ValueError("SOURCE_PRODUCER_METHOD_METADATA_INVALID")
        name = method.get("name")
        if not isinstance(name, str) or not name:
            raise ValueError("SOURCE_PRODUCER_METHOD_METADATA_INVALID")
        if name in forced_by_name:
            continue
        if name in helper_names:
            raise ValueError("SOURCE_PRODUCER_RESERVED_METHOD_COLLISION")
        helper_names.add(name)
        helpers.append(method)
    parts["methods"] = [*helpers, *forced]
    if any(field.get("name") in {m["name"] for m in parts["methods"]}
           for field in parts.get("fields", ())):
        raise ValueError("SOURCE_PRODUCER_FIELD_METHOD_COLLISION")
    return parts


def source_producer_operations(units: Sequence[Mapping]) -> dict[tuple[str, str], dict]:
    """Resolve child method => source span without any untrusted name matching."""
    result = {}
    for unit in units:
        producer = unit.get("host_source_producer")
        if not isinstance(producer, Mapping):
            continue
        for atom in producer["atoms"]:
            key = (unit["name"], atom["method"])
            if key in result:
                raise ValueError("SOURCE_PRODUCER_OPERATION_DUPLICATE")
            result[key] = atom
    return result


def merge_source_owner_auxiliaries(unit, base, authored):
    """Materialize new owner-local declarations BEFORE implementing any body.

    Existing producer/reader/field ABIs remain immutable. New members are
    implementation work, never a replacement for a required source atom.
    """
    from copy import deepcopy
    import re
    result = deepcopy(base)
    if not isinstance(authored, Mapping) or set(authored) != {"fields", "methods"}:
        raise ValueError("SOURCE_OWNER_DECLARATION_INVALID")
    reserved = {row["name"] for kind in ("fields", "methods") for row in result[kind]}
    for kind in ("fields", "methods"):
        rows = authored[kind]
        if not isinstance(rows, list) or len(rows) > 8:
            raise ValueError("SOURCE_OWNER_DECLARATION_INVALID")
        for row in rows:
            if not isinstance(row, Mapping):
                raise ValueError("SOURCE_OWNER_DECLARATION_INVALID")
            name = row.get("name")
            if (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", name)
                    or name in reserved or name.startswith(("__mmmSourceSlot", "__mmmSyncSeen", "readSourcePart", "produceSourcePart", "syncSourcePart"))
                    or row.get("static") is not True or row.get("visibility") != "private"):
                raise ValueError("SOURCE_OWNER_DECLARATION_COLLISION: " + str(name))
            reserved.add(name)
            result[kind].append({**row, "host_source_auxiliary": True})
    # No other declaration kinds or constructors can alter the fixed owner.
    from .first_pass_java_declarations import validate_declaration_metadata
    validate_declaration_metadata("class", unit["name"], result, owner="MmmSourceOwner")
    return result


def source_owner_member_api(raw, nested):
    """Read the actual candidate owner's ABI, not other owners' declarations."""
    from .java_region_parser import _name, _node_contracts

    owner = _name(nested, raw)
    body = nested.child_by_field_name("body")
    rows = []
    for child in body.named_children if body is not None else ():
        for member in _node_contracts(child, raw):
            if member["kind"] not in {"method", "field"}:
                continue
            name = member["symbol"]
            auxiliary = (member["visibility"] == "private"
                         and member["static"]
                         and not name.startswith(("produceSourcePart", "readSourcePart",
                                                 "__mmmSourceSlot", "__mmmSyncSeen", "syncSourcePart")))
            rows.append({"owner": owner, "name": name, "kind": member["kind"],
                         "signature": member["declaration"],
                         **({"source_owner_auxiliary": True} if auxiliary else {})})
    return rows


def source_owner_auxiliary_sources(raw, nested):
    """Only real, parsed, private static helper implementations are evidence."""
    from .java_region_parser import _name, _text, _modifiers
    return [_text(raw, node) for node in nested.child_by_field_name("body").named_children
            if node.type == "method_declaration"
            and {"private", "static"} <= _modifiers(node, raw)
            and not _name(node, raw).startswith((
                "produceSourcePart", "readSourcePart", "syncSourcePart", "__mmmSyncSeen"))]


def source_owner_fields(raw, nested):
    from .java_region_parser import _modifiers, _name

    return {
        _name(field, raw)
        for member in nested.child_by_field_name("body").named_children
        if member.type == "field_declaration" and "static" in _modifiers(member, raw)
        for field in member.named_children if field.type == "variable_declarator"
    }


def _owner_effect_resolver(raw, nested, fields=()):
    from .java_region_parser import _name, _text, _modifiers
    from .host_java_statement_author import _executable_effect

    owner = _name(nested, raw)
    methods = {}
    for child in nested.child_by_field_name("body").named_children:
        if child.type != "method_declaration":
            continue
        parameters = child.child_by_field_name("parameters")
        key = (_name(child, raw), len(parameters.named_children))
        methods.setdefault(key, []).append(child)

    def resolve(receiver, name, arity, active=frozenset()):
        if receiver not in (None, "this", owner):
            return None
        candidates = methods.get((name, arity), ())
        if not candidates:
            # In an owned static source member, an unqualified invocation
            # cannot be a proven external effect. It must resolve locally.
            return False
        if (len(candidates) != 1 or name.startswith((
                "produceSourcePart", "readSourcePart", "syncSourcePart"))):
            return False
        method = candidates[0]
        if (method.start_byte in active
                or not {"private", "static"} <= _modifiers(method, raw)):
            return False
        member_body = method.child_by_field_name("body")
        if member_body is None:
            return False
        parameter_names = {_name(p, raw) for p in method.child_by_field_name("parameters").named_children
                           if p.type == "formal_parameter"}
        return _executable_effect(
            _text(raw, member_body), source_connection=True,
            owned_fields=set(fields) - parameter_names,
            owned_method_effect=lambda r, n, a: resolve(r, n, a, active | {method.start_byte}))

    return resolve


def frame_source_owner_effect(frame):
    """Reconstruct the exact same effect proof used after source assembly.

    The completed helper bodies are host data, not model-selected effect flags.
    This also binds journal replay to the source bytes that justified the call.
    """
    from .java_region_parser import _parse
    owner = frame.get("host_source_producer_owner")
    if not owner:
        return None
    helpers = frame.get("host_completed_owner_auxiliaries")
    if helpers is None:
        return None
    raw, root = _parse("class " + owner + " {\n" + "\n".join(helpers) + "\n}")
    return _owner_effect_resolver(raw, root.named_children[0], frame.get("host_source_owner_fields", ()))


def bind_source_effect_helpers(router, *, frame, purpose, declarations, data_name):
    """Compile an ordered call list to already implemented source-owner effects.

    A helper is eligible only after its actual body proves a reachable effect.
    Operations with required input bindings go through the typed compiler so a
    zero-argument dispatch cannot discard a reader or its value provenance.
    """
    from .construction_journal import JournaledConstructionRouter
    from .fixed_template_generation import _validate_native_arguments
    from .host_java_member_escalation import validate_complete_source_member
    from .java_region_parser import _name, _parse, _text
    from .llama_finish_reason_contract import CONTEXT_PRESSURE, completion_boundary_error

    owner = frame["host_source_producer_owner"]
    helpers = frame.get("host_completed_owner_auxiliaries", ())
    if not helpers or frame.get("host_required_source_readers"):
        return None
    raw, tree = _parse("class " + owner + " {\n" + "\n".join(helpers) + "\n}")
    nested = tree.named_children[0]
    resolve = _owner_effect_resolver(raw, nested, frame.get("host_source_owner_fields", ()))
    planned_purposes = {row["name"]: row.get("purpose", "") for row in declarations
                        if row.get("owner") == owner and row.get("source_owner_auxiliary") is True}
    candidates = []
    for member in nested.child_by_field_name("body").named_children:
        if member.type != "method_declaration":
            continue
        signature_type = member.child_by_field_name("type")
        name = _name(member, raw)
        params = member.child_by_field_name("parameters")
        if (signature_type is not None and _text(raw, signature_type) == "void"
                and not params.named_children and not any(n.type == "throws" for n in member.named_children)
                and resolve(None, name, 0)):
            candidates.append({"index": len(candidates), "call": name + "()",
                               "purpose": planned_purposes.get(name, ""),
                               "implementation": _text(raw, member.child_by_field_name("body"))})
    if not candidates:
        return None
    schema = {"type": "object", "additionalProperties": False, "required": ["calls"],
              "properties": {"calls": {"type": "array", "maxItems": len(candidates),
                                        "items": {"type": "integer", "enum": list(range(len(candidates)))}}}}
    messages = [
        {"role": "system", "content": (
            "Select the already implemented helper calls that together fulfill the exact source duty. "
            "Use indices in execution order, at most once each. Inspect the implementations, "
            "including the data they actually affect. Return an empty list if these calls cannot "
            "fully implement this duty. The host emits the Java invocation statements.")},
        {"role": "user", "content": json.dumps({"source_duty": purpose,
             "atomic_ref": frame["host_single_source_record"],
             "source_record": frame.get("host_source_record_payload"),
             "candidates": candidates}, ensure_ascii=False)},
    ]

    def lower(result):
        indices = _validate_native_arguments(result, schema)["calls"]
        if not indices:
            return None
        if len(set(indices)) != len(indices):
            raise ValueError("SOURCE_EFFECT_HELPER_CALL_REPEATED")
        body = "\n".join(candidates[index]["call"] + ";" for index in indices)
        checked = validate_complete_source_member({"implementation": body}, frame, require_effect=True)
        return frame["prefix"] + checked["implementation"] + frame["suffix"]

    action = data_name + "_effect_helper_calls"

    def infer(base_router):
        try:
            result = base_router.generate_structured_data(
                "coder", messages, data_name=action, parameters=schema)
        except Exception as error:
            boundary = completion_boundary_error(error)
            if boundary is None or boundary.kind != CONTEXT_PRESSURE:
                raise
            # The local Java bodies may not fit together. Record the switch
            # to typed operations so resume reaches the same journal slot.
            result = {"calls": []}
        return result, lower(result)

    if isinstance(router, JournaledConstructionRouter):
        return router.generate_validated_structured_data(
            "coder", messages, data_name=action, parameters=schema, validate=lower, infer=infer)
    return infer(router)[1]


def verify_source_owner_effect(raw, nested, producer):
    """Follow owner-local effect helpers; never accept circular or empty effects."""
    from .java_region_parser import _text
    from .host_java_statement_author import _executable_effect
    body = producer.child_by_field_name("body")
    fields = source_owner_fields(raw, nested)
    return body is not None and _executable_effect(
        _text(raw, body), source_connection=True,
        owned_fields=fields, owned_method_effect=_owner_effect_resolver(raw, nested, fields))
