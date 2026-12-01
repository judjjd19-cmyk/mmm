"""Host-owned typed inputs for source consumer methods.

An approved producer/consumer edge supplies a real Java reader ABI. The
decoder does not reconstruct its type, field, population, or call expression.
The exact prelude is part of the accepted member, not a success receipt.
The independent required-reader dataflow proof still requires an effect.
"""
from __future__ import annotations

import re
from collections.abc import Mapping

_IDENTIFIER = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_READER = re.compile(r"readSourcePart[a-f0-9]{20}")
_SLOT = re.compile(r"__mmmSourceSlot[a-f0-9]{20}")


def source_input_bindings(readers):
    result = []
    seen = set()
    for reader in readers:
        if not isinstance(reader, Mapping):
            raise ValueError("SOURCE_INPUT_READER_INVALID")
        owner, name, java_type, ref, field = (reader.get(k) for k in
            ("owner", "name", "java_type", "atomic_ref", "field"))
        if (not isinstance(owner, str) or not _IDENTIFIER.fullmatch(owner)
                or not isinstance(name, str) or not _READER.fullmatch(name)
                or not isinstance(field, str) or not _SLOT.fullmatch(field)
                or name.removeprefix("readSourcePart") != field.removeprefix("__mmmSourceSlot")
                or not isinstance(java_type, str) or not java_type
                or not isinstance(ref, str) or not ref or ref in seen
                or reader.get("signature") != "public static " + java_type + " " + name + "()"):
            raise ValueError("SOURCE_INPUT_READER_ABI_INVALID")
        seen.add(ref)
        result.append({"java_type": java_type, "atomic_ref": ref,
                       "owner": owner, "reader": name,
                       "expression": owner + "." + name + "()"})
    # The persisted manifest is sorted by key; the original declaration
    # list is in construction order. Neither order defines input identity.
    result.sort(key=lambda row: row["atomic_ref"])
    return [{"name": "__mmmSourceInput" + str(index), **row}
            for index, row in enumerate(result)]


def source_input_prelude(bindings):
    # Java's var inference uses the exact verified generic reader ABI; no
    # source-model type or raw cast is involved. A final local cannot be
    # reassigned by authored Java. The AST flow checker follows this alias.
    return "".join("final var " + row["name"] + " = " + row["expression"] + ";\n"
                   for row in bindings)


def verified_source_input_prelude(frame):
    bindings = frame.get("host_source_input_bindings")
    if bindings is None:
        return ""
    if bindings != source_input_bindings(frame.get("host_required_source_readers", ())):
        raise ValueError("SOURCE_INPUT_BINDING_DRIFT")
    return source_input_prelude(bindings)


def bind_source_member_frame(frame):
    prelude = verified_source_input_prelude(frame)
    return {**frame, "prefix": frame["prefix"] + prelude}, prelude


def verify_source_input_body(body, frame):
    prelude = verified_source_input_prelude(frame)
    if prelude and not body.startswith(prelude):
        raise ValueError("SOURCE_INPUT_HOST_PRELUDE_CHANGED")


def required_storage_readers(units, storage_plans, consumer_ref):
    """Reconstruct the approved input ABI from the same persisted source edges."""
    from .source_owned_producers import source_producer_owner, source_producer_method

    by_ref = {unit["source_platform_atomic"]["atomic_ref"]: unit for unit in units}
    result = []
    for ref, entry in (storage_plans or {}).items():
        plan = entry["plan"]
        if plan.get("consumer_atomic_ref") != consumer_ref:
            continue
        producer, consumer = by_ref.get(ref), by_ref.get(consumer_ref)
        if producer is None or consumer is None or ref == consumer_ref:
            raise ValueError("SOURCE_STORAGE_REPAIR_RECORD_MISSING")
        record = producer["source_platform_record"]
        requirement = record.get("source_requirement_id")
        from .source_producer_abi import source_record_can_supply
        if (not source_record_can_supply(record, consumer["source_platform_record"])
                or plan["atomic_ref"] != ref
                or entry["owner"] != source_producer_owner(producer["source_platform_record_ref"], record)
                or plan["method"] != source_producer_method(producer["source_platform_atomic"])):
            raise ValueError("SOURCE_STORAGE_INPUT_OWNER_DRIFT: " + ref)
        result.append({
            "owner": entry["owner"], "kind": "method", "name": plan["reader"],
            "field": plan["field"], "atomic_ref": ref,
            "source_definition": producer["source_platform_atomic"]["responsibility"],
            "requirement_id": requirement, "java_type": plan["java_type"],
            "consumer_atomic_ref": consumer_ref,
            "signature": "public static " + plan["java_type"] + " " + plan["reader"] + "()",
        })
    source_input_bindings(result)
    return sorted(result, key=lambda row: row["atomic_ref"])


def storage_manifest(owner_declarations):
    """Extract the one authoritative storage contract from declared owners."""
    result = {}
    for owner, parts in owner_declarations:
        for method in parts["methods"]:
            plan = method.get("host_storage_reader")
            if plan is None:
                continue
            ref = plan["atomic_ref"]
            if ref in result:
                raise ValueError("SOURCE_STORAGE_MANIFEST_DUPLICATE_ATOM")
            if (method["name"] != plan["reader"]
                    or method["return_type"] != plan["java_type"]
                    or method.get("parameters") != []
                    or method.get("visibility") != "public"
                    or method.get("static") is not True):
                raise ValueError("SOURCE_STORAGE_DECLARED_READER_DRIFT: " + ref)
            result[ref] = {"owner": owner, "plan": plan}
    return result
