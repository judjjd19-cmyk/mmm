"""Typed source producer selection and host lowering for immutable data.

Any canonical source record first selects a producer class. Immutable data uses
a host-compiled Java value owner; live/native operations retain their existing
inspected-API compilation path. Neither class is inferred from prompt-specific
keywords or model-authored Java syntax. This cannot certify gameplay behavior.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping

from .source_runtime_values import _CONFIG_SCHEMA, _configuration_value
from .java_region_parser import _parse

_SOURCE_TABLE = "__mmmSourceData"
_SOURCE_GETTER = "mmmSourceRecordData"
_SOURCE_BACKEND_SCHEMA = {
    "type": "object",
    "properties": {
        "producer_kind": {
            "type": "string", "enum": ["immutable_data", "native_or_live"]
        }
    },
    "required": ["producer_kind"],
    "additionalProperties": False,
}


def source_data_candidate(unit: Mapping) -> bool:
    """The canonical concern, not free-text kind/owner words, admits a data job."""
    record = unit.get("source_platform_record")
    reference = unit.get("source_platform_record_ref")
    if not isinstance(record, Mapping) or not isinstance(reference, str):
        return False
    return reference.startswith((
        "resources_and_ui.registries[",
        "resources_and_ui.data_resources[",
        "resources_and_ui.assets[",
    )) and bool(record.get("source_requirement_id"))


def select_source_producer(router, unit: Mapping, *,
                           original_requirement: str,
                           verified_prerequisites=()) -> str:
    """Select a generic source representation, not a task-specific API name.

    Semantic selection is still model-authored and not runtime proof. Native
    registration or changing state NEVER enters the immutable data compiler.
    """
    if not source_data_candidate(unit):
        return "native_or_live"
    record = unit["source_platform_record"]
    reference = unit["source_platform_record_ref"]
    request = {
        "record_ref": reference, "record": record,
        "original_requirement": original_requirement,
        "verified_prerequisite_api": list(verified_prerequisites),
        "allowed": list(_SOURCE_BACKEND_SCHEMA["properties"]["producer_kind"]["enum"]),
    }
    digest = hashlib.sha256(json.dumps(
        request, ensure_ascii=False, sort_keys=True, default=str,
    ).encode()).hexdigest()[:20]
    response = router.generate_structured_data(
        "coder",
        [{"role": "system", "content": (
            "Classify the concrete source producer obligation, not the topic "
            "or spelling of its identifiers. immutable_data means a static "
            "nonempty configuration value that does NOT itself register any "
            "Minecraft object, run an event, or mutate live state. "
            "native_or_live means an executable registration/binding, runtime "
            "observation, or mutable world state. Do not use immutable_data "
            "as a substitute for native work."
        )}, {"role": "user", "content": json.dumps(request, ensure_ascii=False, default=str)}],
        data_name="select_source_producer_" + digest,
        parameters=_SOURCE_BACKEND_SCHEMA,
    )
    if (not isinstance(response, Mapping) or
            set(response) != {"producer_kind"} or
            response["producer_kind"] not in {"immutable_data", "native_or_live"}):
        raise ValueError("SOURCE_PRODUCER_CLASSIFICATION_INVALID")
    return response["producer_kind"]


def materialize_source_data(router, unit: Mapping, *,
                            original_requirement: str) -> dict:
    """Obtain a typed immutable source value, not model-authored Java.

    The source record's immutable identity survives the data request. All Java
    expressions are host-compiled; a model-provided source string can never be
    smuggled through the transport.
    """
    if not source_data_candidate(unit):
        raise ValueError("SOURCE_DATA_CANONICAL_RECORD_REQUIRED")
    record = dict(unit["source_platform_record"])
    reference = unit["source_platform_record_ref"]
    digest = hashlib.sha256(json.dumps(
        {"ref": reference, "record": record},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()[:20]
    task = {
        "record_ref": reference,
        "record": record,
        "original_requirement": original_requirement,
        "output_contract": (
            "One actual nonempty JSON domain value (map, list or scalar) "
            "with source identifiers, ordering and values preserved. "
            "A worksheet description is not a data value."
        ),
    }
    response = router.generate_structured_data(
        "coder",
        [{"role": "system", "content": (
            "Materialize exactly the canonical source record's immutable DATA "
            "as one JSON map, list or scalar. Use actual domain values. "
            "Do not output Java, invented APIs, worksheet wrappers, implementation "
            "notes or transport fields. Preserve identifiers from the source "
            "and available content. Runtime state and native Minecraft registry "
            "mutations are separate obligations."
        )}, {"role": "user", "content": json.dumps(task, ensure_ascii=False)}],
        data_name="materialize_source_data_" + digest,
        parameters=_CONFIG_SCHEMA,
    )
    if not isinstance(response, Mapping) or set(response) != {"json_value"}:
        raise ValueError("SOURCE_DATA_MODEL_SCHEMA_INVALID")
    from .typed_resources import JsonResource
    try:
        document = JsonResource.parse(response["json_value"]).value
    except (TypeError, ValueError) as exc:
        raise ValueError("SOURCE_DATA_JSON_INVALID") from exc
    if isinstance(document, Mapping) and set(document) <= {
        "implementation_obligations", "record", "record_ref",
        "original_requirement", "output_contract", "production_owner",
        "source_requirement_id", "requirement_refs", "feature_work_order",
    }:
        raise ValueError("SOURCE_DATA_PROMPT_TRANSPORT_NOT_DOMAIN_DATA")
    plan = _configuration_value(
        response["json_value"], reference, None, task=task,
    )
    if not plan["expression"] or not plan["java_type"]:
        raise ValueError("SOURCE_DATA_VALUE_REQUIRED")
    # _configuration_value validates non-null, non-empty and bounded values.
    # Parsing the complete Java expression in a method is an independent
    # syntax boundary, not permission to mark gameplay verified.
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
        "data_source_sha256": hashlib.sha256(
            response["json_value"].encode("utf-8")).hexdigest(),
        "source_record_ref": reference,
        "java_type": plan["java_type"],
        "key_types": plan["key_types"],
        "item_types": plan["item_types"],
        "provenance": "authored_configuration_unverified",
        "runtime_verified": False,
    }


def source_data_support_members() -> tuple[str, str]:
    """Add one actual producer storage and read API per feature class."""
    return (
        "private static final java.util.concurrent.ConcurrentMap<String, Object> " + _SOURCE_TABLE
        + " = new java.util.concurrent.ConcurrentHashMap<>();",
        "public static Object " + _SOURCE_GETTER + "(String recordRef) {\n"
        "    if (!" + _SOURCE_TABLE + ".containsKey(recordRef)) {\n"
        "        throw new IllegalArgumentException(\"Unknown source record: \" + recordRef);\n"
        "    }\n"
        "    return " + _SOURCE_TABLE + ".get(recordRef);\n"
        "}",
    )



def verify_compiled_source_data_identity(source: str, spec: Mapping,
                                         receipts) -> dict[str, str]:
    """Bind the final Java DATA values to their original immutable producers.

    A compiler repair may replace a Map.ofEntries value with a different map
    while retaining the same record key and consuming method. Neither javac
    nor the record-level API proof catches that substitution. This checker
    compares the exact executable Java statement inside the original
    canonical owner against the pre-repair producer receipt.
    """
    import re
    from .java_region_parser import _name, _parse, _text
    from .source_platform_member_units import source_platform_units

    bindings = spec.get("bindings") or {}
    units = source_platform_units(
        bindings.get("source_platform_records_json") or "[]",
        side=spec.get("side"))
    assigned = {row["source_platform_record_ref"]: row["name"]
                for row in units}
    if not isinstance(receipts, (list, tuple)):
        raise ValueError("SOURCE_DATA_FINAL_RECEIPTS_INVALID")
    if not receipts:
        # Non-data construction units are not obliged to declare this
        # private producer ABI. The caller separately checks that there are
        # no source-platform data consumers without corresponding receipts.
        return {}
    raw, root = _parse(source)
    methods = {}
    class_name = str(bindings.get("class_name") or "")
    classes = [node for node in root.named_children
               if node.type == "class_declaration"
               and _name(node, raw) == class_name]
    if len(classes) != 1:
        raise ValueError("SOURCE_DATA_FINAL_CLASS_OWNER_MISSING")
    body = classes[0].child_by_field_name("body")
    for node in body.named_children:
        if node.type == "method_declaration":
            methods.setdefault(_name(node, raw), []).append(node)
    verified: dict[str, str] = {}
    for receipt in receipts:
        if not isinstance(receipt, Mapping):
            raise ValueError("SOURCE_DATA_FINAL_RECEIPT_NOT_A_RECORD")
        reference = receipt.get("source_record_ref")
        statement = receipt.get("statement")
        original_hash = receipt.get("data_source_sha256")
        consumer = receipt.get("consumer_id")
        if (not isinstance(reference, str) or reference not in assigned
                or reference in verified or not isinstance(statement, str)
                or not statement.startswith(
                    "this." + _SOURCE_TABLE + ".put("
                    + json.dumps(reference) + ", ")
                or receipt.get("provenance") != "authored_configuration_unverified"
                or receipt.get("runtime_verified") is not False
                or not isinstance(consumer, str) or not consumer
                or not isinstance(original_hash, str)
                or re.fullmatch(r"[0-9a-f]{64}", original_hash) is None):
            raise ValueError("SOURCE_DATA_FINAL_RECEIPT_IDENTITY_INVALID")
        implementations = methods.get(assigned[reference], ())
        if len(implementations) != 1:
            raise ValueError("SOURCE_DATA_FINAL_MEMBER_MISSING: " + reference)
        method_body = implementations[0].child_by_field_name("body")
        actual = ([] if method_body is None else [
            _text(raw, child)
            for child in method_body.named_children
            if child.type == "expression_statement"
        ])
        if actual != [statement]:
            raise ValueError("SOURCE_DATA_FINAL_CONTENT_CHANGED: " + reference)
        verified[reference] = consumer
    return verified


__all__ = [
    "source_data_candidate", "select_source_producer",
    "materialize_source_data", "source_data_support_members",
    "verify_compiled_source_data_identity",
]
