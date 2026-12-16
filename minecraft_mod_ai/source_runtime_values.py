"""Typed runtime value production for source-owned Fabric feature callbacks.

Unbound runtime reads are values, not boolean predicates. A source may be
a nonempty design-authored configuration or a live, callback-derived read.
The host owns JSON decoding, Java literal rendering and the exact value ABI.
All semantic content is still unverified until independent gameplay tests.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping
from copy import deepcopy

from .fixed_template_generation import _validate_native_arguments
from .java_operation_ir import java_literal
from .structured_output import StructuredOutputValidationError
from .typed_resources import JsonResource

def requires_live_observer_binding(binding):
    """Distinguish an actual runtime owner from a provisional read-only label.

    Behavior-state reconciliation marks every undeclared read as world_state,
    even when it is immutable authored configuration. Only the provisional
    host_classified_unbound_read status may be resolved by the typed source
    author; explicit/native owners and inspected symbol pins stay fail-closed.
    """
    if not isinstance(binding, Mapping):
        return False
    if binding.get("verified_symbol_ref"):
        return True
    if binding.get("binding") != "world_state":
        return False
    if binding.get("semantic_status") != "host_classified_unbound_read":
        return True
    # Saved unbound-read records predate native classification improvements.
    # Reclassify by the intrinsic runtime owner, never by a generation prompt.
    from .construction_behavior_state import _runtime_owned_state_reference
    name = binding.get("original_name")
    return isinstance(name, str) and _runtime_owned_state_reference(name)


def required_live_runtime_reads(behavior, bindings):
    """Classify read obligations once for event selection and typed lowering.

    Canonical runtime objects and explicitly bound live observations require a
    checked source. Provisional read-only design values may instead be sourced
    from authored configuration later; treating those as missing live getters
    incorrectly eliminates valid inspected callbacks.
    """
    from .construction_behavior_state import _runtime_owned_state_reference

    bindings = bindings or {}
    writable = set(behavior.get("runtime_state_writes") or ())
    return tuple(
        name for name in dict.fromkeys(behavior.get("runtime_state_reads") or ())
        if name in writable
        or _runtime_owned_state_reference(name)
        or requires_live_observer_binding(bindings.get(name))
    )


_KIND_SCHEMA = {
    "type": "object",
    "properties": {
        "source_kind": {
            "type": "string",
            "enum": ["authored_configuration", "live_runtime_read"],
        },
    },
    "required": ["source_kind"],
    "additionalProperties": False,
}

def _materialize_paged_runtime_configuration(
        router, config_task, *, request_id, source_name, required_java_type):
    """One atomic validated journal receipt for many bounded typed model pages.

    All syntax and Java rendering are compiled by the host; the model does
    not author a JSON document inside an escaped JSON string.
    """
    from .source_platform_data_compiler import (
        _validated_source_data_inference, _source_data_from_nodes,
        _SOURCE_DATA_NODE_SCHEMA,
    )
    from .construction_journal import JournaledConstructionRouter
    messages = [
        {"role": "system", "content": (
            "Materialize immutable domain data as typed nodes. "
            "Do NOT serialize a JSON document into any string field. "
            "Return immediate typed children of the host-selected container. "
            "Preserve source identifiers and ordering; the host assigns positions. "
            "Every map and list must be nonempty and every element must "
            "be a real source value, not a copied task envelope. "
            "This is design-authored data, not runtime observation proof."
        )},
        {"role": "user", "content": json.dumps(config_task, ensure_ascii=False)},
    ]
    name = "runtime_value_config_paged_" + request_id

    def validate(combined):
        document = _source_data_from_nodes(combined)
        payload = json.dumps(
            document, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        return _configuration_value(
            payload, source_name, required_java_type, task=config_task)

    if isinstance(router, JournaledConstructionRouter):
        def infer(delegate):
            return _validated_source_data_inference(
                delegate, messages, name, validate, require_nonempty_root=True)
        return router.generate_validated_structured_data(
            "coder", messages, data_name=name,
            parameters=_SOURCE_DATA_NODE_SCHEMA, validate=validate, infer=infer)
    return _validated_source_data_inference(
        router, messages, name, validate, require_nonempty_root=True)[1]



def runtime_value_method(behavior_id: str, source_name: str) -> str:
    from .feature_source_work_graph import _id
    return "produceRuntime" + _id(
        "runtime_producer", behavior_id, source_name).partition(":")[2]


def runtime_value_local(behavior_id: str, source_name: str) -> str:
    return "__mmmRuntimeValue" + hashlib.sha256(
        (behavior_id + "\0" + source_name).encode("utf-8")
    ).hexdigest()[:16]


def _request(router, schema, task, *, name: str, instruction: str, lower,
             repair_attempts: int = 0):
    """Validate each semantic decision before durable journal publication."""
    messages = [
        {"role": "system", "content": instruction},
        {"role": "user", "content": json.dumps(task, ensure_ascii=False, default=str)},
    ]

    def validate(result):
        return lower(_validate_native_arguments(result, schema))

    def infer(delegate):
        failure = None
        rejected_payloads = set()
        for attempt in range(repair_attempts + 1):
            attempt_messages = messages
            if failure is not None:
                attempt_messages = [
                    *messages, {"role": "system", "content": (
                        "The prior response failed host validation (" +
                        str(failure).split(":")[0][:120] + "). "
                        "Correct the same original typed decision without "
                        "inventing additional obligations or source evidence."
                    )},
                ]
            result = delegate.generate_structured_data(
                "coder", attempt_messages,
                data_name=name + "_attempt_" + str(attempt),
                parameters=schema)
            fingerprint = json.dumps(
                result, ensure_ascii=False, sort_keys=True, default=str)
            if fingerprint in rejected_payloads:
                raise ValueError(
                    str(failure) + " (identical rejected model response)"
                ) from failure
            try:
                return result, validate(result)
            except (ValueError, StructuredOutputValidationError) as error:
                rejected_payloads.add(fingerprint)
                failure = error
                if attempt == repair_attempts:
                    raise
        raise AssertionError("SOURCE_RUNTIME_DECISION_RETRY_UNREACHABLE")

    from .construction_journal import JournaledConstructionRouter
    if isinstance(router, JournaledConstructionRouter):
        return router.generate_validated_structured_data(
            "coder", messages, data_name=name, parameters=schema,
            validate=validate, infer=infer if repair_attempts else None)
    if repair_attempts:
        return infer(router)[1]
    return validate(router.generate_structured_data(
        "coder", messages, data_name=name, parameters=schema))



def _java_literal(value, *, depth=0, budget=None):
    if budget is None:
        budget = [0]
    budget[0] += 1
    if value is None:
        raise ValueError("SOURCE_RUNTIME_DATA_NULL_UNSUPPORTED")
    if type(value) is bool:
        return "java.lang.Boolean." + ("TRUE" if value else "FALSE")
    if type(value) is int:
        try:
            return java_literal(value, "long")
        except ValueError as exc:
            raise ValueError("SOURCE_RUNTIME_DATA_INTEGER_RANGE") from exc
    if type(value) is float:
        if not math.isfinite(value):
            raise ValueError("SOURCE_RUNTIME_DATA_NONFINITE")
        return java_literal(value, "double")
    if isinstance(value, str):
        return java_literal(value, "java.lang.String")
    if isinstance(value, list):
        if not value and depth == 0:
            raise ValueError("SOURCE_RUNTIME_DATA_EMPTY_COLLECTION")
        elements = [_java_literal(v, depth=depth+1, budget=budget) for v in value]
        return "java.util.List.of(" + ", ".join(elements) + ")"
    if isinstance(value, dict):
        if not value and depth == 0:
            raise ValueError("SOURCE_RUNTIME_DATA_EMPTY_COLLECTION")
        if any(not isinstance(key, str) or not key.strip()
               for key in value):
            raise ValueError("SOURCE_RUNTIME_DATA_MAP_KEY_INVALID")
        entries = [
            "java.util.Map.entry(" + _java_literal(k, depth=depth+1, budget=budget)
            + ", " + _java_literal(v, depth=depth+1, budget=budget) + ")"
            for k, v in value.items()
        ]
        return "java.util.Map.ofEntries(" + ", ".join(entries) + ")"
    raise ValueError("SOURCE_RUNTIME_DATA_TYPE_UNSUPPORTED")


def _authored_configuration_records(source_records, source_name, behavior):
    """Keep this read's worksheet evidence without sending the feature's full inventory."""
    from .host_rule_provenance import observation_words

    wanted = observation_words(source_name)
    owner = behavior.get("requirement_id")
    ranked = []
    for entry in source_records:
        if not isinstance(entry, Mapping) or not isinstance(entry.get("record"), Mapping):
            continue
        row = entry["record"]
        record_owner = row.get("source_requirement_id")
        if owner and record_owner and owner != record_owner:
            continue
        overlap = wanted & observation_words(json.dumps(row, ensure_ascii=False, default=str))
        if overlap:
            ranked.append((len(overlap), entry))
    return [entry for _, entry in sorted(ranked, key=lambda pair: -pair[0])[:14]]


def render_runtime_value_dispatch(slots, callback_arguments: str, *, unhandled=None):
    """Host-only Java local declarations and the matching argument references."""
    statements, names = [], []
    seen = set()
    for slot in slots:
        plan = slot["plan"]
        local_name = slot["local_name"]
        if not local_name.startswith("__mmmRuntimeValue") or local_name in seen:
            raise ValueError("SOURCE_RUNTIME_VALUE_LOCAL_IDENTITY_INVALID")
        if plan["name"] != runtime_value_method(
                slot["behavior_id"], slot["source_name"]):
            raise ValueError("SOURCE_RUNTIME_VALUE_METHOD_IDENTITY_INVALID")
        seen.add(local_name)
        names.append(local_name)
        statements.append(
            "final " + plan["java_type"] + " " + local_name
            + " = this." + plan["name"] + "("
            + callback_arguments + ");"
        )
        if plan.get("nullable_runtime_source") is True:
            rejected = "return" + (" " + unhandled if unhandled else "") + ";"
            statements.append(f"if ({local_name} == null) {rejected}")
    return statements, names


def _java_type(value):
    return (
        "java.util.Map" if isinstance(value, dict)
        else "java.util.List" if isinstance(value, list)
        else "java.lang.String" if isinstance(value, str)
        else "boolean" if type(value) is bool
        else "long" if type(value) is int
        else "double" if type(value) is float
        else None
    )


def _reject_configuration_prompt_echo(value, task):
    """Reject worksheet transport copied verbatim as supposed game data."""
    if isinstance(value, list):
        # A batch of provenance records is not a runtime table. The returned
        # list must contain the domain data, not the author's evidence pages.
        if value and all(
            isinstance(item, dict) and {"record_ref", "record"} <= set(item)
            for item in value
        ):
            raise ValueError("SOURCE_RUNTIME_DATA_PROMPT_ECHO")
        if any(
            value == original for original in task.values()
            if isinstance(original, list)
        ):
            raise ValueError("SOURCE_RUNTIME_DATA_PROMPT_ECHO")
        return
    if not isinstance(value, dict):
        return
    # These are framework transport fields. A real event configuration can
    # legitimately contain intent/trigger/effects keys; those alone are not
    # evidence that the model copied the request.
    transport = {
        "behavior_id", "missing_value", "saved_semantic_binding",
        "verified_callback_parameters", "available_source_records",
        "runtime_state_reads", "runtime_state_writes", "compiler_diagnostic",
        "required_java_type", "behavior", "source_quote", "intent",
        "trigger", "effects", "requested_value_name",
        "original_requirement", "materialized_records",
    }
    envelope = {
        "missing_value", "saved_semantic_binding",
        "verified_callback_parameters", "available_source_records",
        "runtime_state_reads", "runtime_state_writes",
        "compiler_diagnostic", "required_java_type",
        "requested_value_name", "materialized_records",
    }
    echoes = sum(
        key in value and value[key] == original
        for key, original in task.items()
    )
    evidence_keys = set(value) & transport
    if ({"record_ref", "record"} <= set(value)
            or echoes >= 2
            or (len(evidence_keys) >= 4 and bool(evidence_keys & envelope))):
        raise ValueError("SOURCE_RUNTIME_DATA_PROMPT_ECHO")


def _configuration_value(payload, source_name, required_java_type, *, task=None):
    try:
        value = JsonResource.parse(payload).value
    except (ValueError, TypeError) as exc:
        # A registry identifier is not serialized JSON data. Classify it
        # separately so the bounded repair path can switch output structure.
        if (isinstance(payload, str)
                and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_./:-]*", payload)):
            raise ValueError(
                "SOURCE_RUNTIME_DATA_REFERENCE_NOT_VALUE: " + source_name
            ) from exc
        raise ValueError("SOURCE_RUNTIME_DATA_INVALID_JSON: " + source_name) from exc
    _reject_configuration_prompt_echo(value, task or {})
    result_type = _java_type(value)
    if result_type is None:
        raise ValueError("SOURCE_RUNTIME_DATA_TYPE_UNSUPPORTED")
    if required_java_type and result_type != required_java_type:
        raise ValueError("SOURCE_RUNTIME_DATA_REPAIR_TYPE_MISMATCH")
    return {
        "java_type": result_type, "expression": _java_literal(value),
        "provenance": "model_authored_configuration_unverified",
        "key_types": {key: _java_type(child) for key, child in value.items()} if isinstance(value, dict) else {},
        "item_types": [_java_type(child) for child in value] if isinstance(value, list) else [],
    }


def validate_live_runtime_value(expression: str, source_name: str, callback_params):
    """Reject disconnected constants and unrelated getters, before javac."""
    from .host_callback_body import parse_expression
    from .host_rule_provenance import observation_words
    from .java_region_parser import _parse, _text

    expression = parse_expression(expression, predicate=True)
    raw, root = _parse(
        "class MmmRuntimeSource { Object read() { return " + expression + "; } }")
    params = {str(row.get("name") or "") for row in callback_params
              if isinstance(row, Mapping)}
    accessed_members = set()
    touched_receiver = False
    nodes = [root]
    while nodes:
        node = nodes.pop()
        if node.type in {"method_invocation", "field_access"}:
            receiver = node.child_by_field_name("object")
            member = node.child_by_field_name(
                "name" if node.type == "method_invocation" else "field")
            if receiver is not None:
                receiver_identifiers = set()
                visit = [receiver]
                while visit:
                    element = visit.pop()
                    if element.type == "identifier":
                        receiver_identifiers.add(_text(raw, element))
                    visit.extend(element.named_children)
                if params.intersection(receiver_identifiers):
                    touched_receiver = True
                    if member is not None:
                        accessed_members.update(observation_words(
                            _text(raw, member)))
        nodes.extend(node.named_children)
    required = observation_words(source_name)
    if not touched_receiver:
        raise ValueError("SOURCE_RUNTIME_VALUE_NO_LIVE_RECEIVER: " + source_name)
    if not required or not required <= accessed_members:
        raise ValueError("SOURCE_RUNTIME_VALUE_SEMANTIC_UNVERIFIED: " + source_name)
    return expression


def inspected_live_value_type(expression: str, callback_params, symbols) -> str:
    """Derive the return type from a reachable, inspected Java member only.

    A free-text getter string cannot authorize an Object-typed producer: that
    destroys the numeric/String/collection ABI required by downstream effects.
    """
    from .java_region_parser import _parse, _text

    if not isinstance(symbols, Mapping) or not symbols:
        raise ValueError("SOURCE_RUNTIME_LIVE_SYMBOLS_REQUIRED")
    params = {
        str(row["name"]): str(row["type"])
        for row in callback_params
        if isinstance(row, Mapping) and row.get("name") and row.get("type")
    }
    raw, root = _parse(
        "class MmmRuntimeType { Object read() { return "
        + expression + "; } }")
    methods = []
    todo = [root]
    while todo:
        node = todo.pop()
        if node.type == "method_declaration":
            methods.append(node)
        todo.extend(node.named_children)
    if len(methods) != 1:
        raise ValueError("SOURCE_RUNTIME_LIVE_EXPRESSION_INVALID")
    returns = [node for node in methods[0].child_by_field_name("body").named_children
               if node.type == "return_statement"]
    if len(returns) != 1 or len(returns[0].named_children) != 1:
        raise ValueError("SOURCE_RUNTIME_LIVE_EXPRESSION_INVALID")
    value_node = returns[0].named_children[0]

    def owners(kind):
        found, pending = set(), [kind]
        while pending:
            current = pending.pop()
            if current in found:
                continue
            found.add(current)
            row = symbols.get(current)
            if isinstance(row, Mapping):
                pending.extend(
                    value for value in (
                        row.get("superclass"), *(row.get("interfaces") or ()))
                    if isinstance(value, str))
        return found

    def resolve(node):
        if node.type == "identifier":
            return params.get(_text(raw, node))
        if node.type not in {"method_invocation", "field_access"}:
            return None
        receiver = node.child_by_field_name("object")
        member = node.child_by_field_name(
            "name" if node.type == "method_invocation" else "field")
        if receiver is None or member is None:
            return None
        kind = resolve(receiver)
        if kind is None:
            return None
        method_name = _text(raw, member)
        desired_kind = ("METHOD" if node.type == "method_invocation"
                        else "FIELD")
        if desired_kind == "METHOD":
            args = node.child_by_field_name("arguments")
            if args is not None and args.named_children:
                return None  # exact zero-argument producer, not guessed arg ABI
        candidates = {
            row.get("return_type")
            for row in symbols.values()
            if isinstance(row, Mapping)
            and row.get("kind") == desired_kind
            and row.get("owner") in owners(kind)
            and row.get("name") == method_name
            and bool(int(row.get("access") or 0) & 1)
            and not row.get("static")
            and not bool(int(row.get("access") or 0) & 8)
            and (desired_kind == "FIELD" or not row.get("parameters"))
            and not row.get("throws")
            and row.get("return_type") not in {None, "void"}
        }
        return next(iter(candidates)) if len(candidates) == 1 else None

    resolved = resolve(value_node)
    if not isinstance(resolved, str) or not resolved:
        raise ValueError("SOURCE_RUNTIME_LIVE_TYPE_NOT_INSPECTED")
    return resolved


def _live_value(expression, source_name, callback_params, symbols, required_java_type):
    expression = validate_live_runtime_value(expression, source_name, callback_params)
    result_type = inspected_live_value_type(expression, callback_params, symbols)
    if required_java_type and result_type != required_java_type:
        raise ValueError("SOURCE_RUNTIME_LIVE_REPAIR_TYPE_MISMATCH")
    return {
        "java_type": result_type, "expression": expression,
        "provenance": "checked_callback_member_type_unverified", "key_types": {}, "item_types": [],
    }


def _preexisting_source_value(
    behavior: Mapping, source_name: str, source_records,
    required_java_type, *, strict_provenance: bool = False,
):
    """Compile an exact canonical source value without a new LLM decision.

    The source record must explicitly bind its typed domain value to this
    runtime identifier and its original requirement. Prose descriptions,
    partial identifier similarity and a model-invented source classification
    do not authorize a static replacement for gameplay data.
    """
    owner = str(behavior.get("requirement_id") or "")
    from .runtime_data_record_views import record_reference_from_name
    direct = record_reference_from_name(source_name) is not None
    direct_owner = None
    if direct:
        from .runtime_source_authority import resolve_owned_design_data_resource
        direct_owner = resolve_owned_design_data_resource(
            behavior, source_name, None, source_records)
        if direct_owner is None:
            return None
    matches = []
    for entry in source_records:
        if not isinstance(entry, Mapping):
            continue
        record = entry.get("record")
        reference = entry.get("record_ref")
        if not isinstance(record, Mapping) or not isinstance(reference, str):
            continue
        if not reference.startswith((
            "resources_and_ui.data_resources[",
            "resources_and_ui.assets[",
        )):
            continue
        if ("source_value" not in record
                or (entry != direct_owner if direct
                    else record.get("source_value_name") != source_name)):
            continue
        if (not owner or record.get("source_requirement_id") != owner):
            raise ValueError("SOURCE_RUNTIME_DATA_OWNER_MISMATCH: " + source_name)
        if strict_provenance:
            from .source_platform_data_compiler import _canonical_source_data_payload
            verified = _canonical_source_data_payload({
                "source_platform_record": record,
                "source_platform_record_ref": reference,
            })
            if verified is None:
                raise ValueError(
                    "SOURCE_RUNTIME_UNMATERIALIZED_CANONICAL_VALUE: " + reference)
        matches.append((reference, record["source_value"]))
    if not matches:
        return None
    if len(matches) != 1:
        raise ValueError("SOURCE_RUNTIME_DATA_MULTIPLE_OWNERS: " + source_name)
    reference, value = matches[0]
    try:
        payload = json.dumps(
            value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ValueError("SOURCE_RUNTIME_DATA_CANONICAL_VALUE_INVALID") from exc
    plan = _configuration_value(
        payload, source_name, required_java_type)
    return {
        **plan, "provenance": "bound_canonical_source_value_unverified",
        "source_record_ref": reference,
    }


def _schedule_missing_runtime_value(
    *, behavior, source_name, callback_params, required_java_type,
    binding, symbols, source_records, verified_state_access=(),
    inspected_planner=None, router=None, allow_source_authoring=False,
    compiler_diagnostic="", rejected_source_expression="",
    allow_design_data=False, materialized_prerequisite_api=(), shared_plan=None,
):
    """Execute pending source work before failing into a report-only state."""
    from .runtime_source_graph import (
        RuntimeSourceWorkRequired, pending_runtime_source_work,
    )
    from .runtime_source_scheduler import (
        SourceWorkExecutionBlocked, execute_missing_runtime_producer,
    )

    graph = pending_runtime_source_work(
        behavior, source_name, required_java_type=required_java_type,
        binding=binding, inspected_callback=callback_params,
        source_record_refs=[
            row.get("record_ref") for row in source_records
            if isinstance(row, Mapping)
        ],
    )
    # The exact materialized declaration catalog is part of the scheduler
    # input identity. A change to the state source invalidates prior receipts.
    graph["verified_state_access_sha256"] = hashlib.sha256(
        json.dumps(verified_state_access, sort_keys=True,
                   ensure_ascii=False, default=str).encode("utf-8")
    ).hexdigest()
    graph["materialized_prerequisite_api_sha256"] = hashlib.sha256(
        json.dumps(materialized_prerequisite_api, sort_keys=True,
                   ensure_ascii=False, default=str).encode("utf-8")
    ).hexdigest()
    if compiler_diagnostic:
        graph["compiler_diagnostic"] = str(compiler_diagnostic)[:1200]
        graph["rejected_source_expression"] = str(
            rejected_source_expression)[:2048]
    try:
        execution = execute_missing_runtime_producer(
            graph, callback_params=callback_params, symbols=symbols or {},
            verified_state_access=verified_state_access,
            materialized_prerequisite_api=materialized_prerequisite_api,
            inspected_planner=inspected_planner,
            router=router, allow_source_authoring=allow_source_authoring,
            behavior=behavior, source_records=source_records,
            allow_design_data=allow_design_data, shared_plan=shared_plan)
    except SourceWorkExecutionBlocked as exc:
        # Missing authoring evidence remains a real producer obligation.
        # Never mark it implemented just because the scheduler attempted it.
        graph["blocking_reason"] = exc.reason
        raise RuntimeSourceWorkRequired(graph) from exc
    # The result and its evidence must never share mutable Python objects.
    # Editing a candidate must not mutate the receipt of already executed work.
    plan = deepcopy(dict(execution["last_result"]))
    if not plan.get("expression") or not plan.get("source_symbol_refs"):
        raise ValueError("SOURCE_WORK_MATERIALIZED_EXPRESSION_REQUIRED")
    return {
        **plan,
        "source_work_receipt": execution,
        "name": runtime_value_method(
            str(behavior["behavior_id"]), source_name),
        "source_name": source_name,
        "runtime_verified": False,
    }


def plan_runtime_value(
    router, *, behavior: Mapping, source_name: str, callback_params,
    binding=None, source_records=(), compiler_diagnostic="",
    required_java_type=None, symbols=None, prior_plan=None,
    strict_source: bool = False,
    verified_state_access=(),
    inspected_planner=None,
    allow_source_authoring: bool = False,
    materialized_prerequisite_api=(),
    shared_plan=None,
):
    """Materialize one real typed value expression with explicit provenance.

    World/entity/inventory writes can never be compiled into an unrelated
    immutable table. Design-authored constants are allowed only for read-only
    non-native values; correctness remains dependent on playtest evidence.
    """
    behavior_id = str(behavior.get("behavior_id") or "")
    if not behavior_id or not source_name:
        raise ValueError("SOURCE_RUNTIME_VALUE_IDENTITY_REQUIRED")
    from .construction_behavior_state import _runtime_owned_state_reference
    writable = source_name in (behavior.get("runtime_state_writes") or ())
    native = _runtime_owned_state_reference(source_name)
    runtime_owned = requires_live_observer_binding(binding)
    from .runtime_source_authority import (
        explicitly_owned_design_data, original_source_mutates_named_value,
    )
    source_changes = original_source_mutates_named_value(behavior, source_name)
    provisional_design = explicitly_owned_design_data(
        behavior, source_name, binding, source_records,
    ) and not native and not runtime_owned
    # Existing accepted, digest-bound data is different from model permission
    # to AUTHOR a new immutable value. Reuse only the named original owner.
    canonical_source = None
    if (strict_source and not writable and not native
            and not runtime_owned and not source_changes):
        canonical_source = _preexisting_source_value(
            behavior, source_name, source_records, required_java_type,
            strict_provenance=True,
        )
    # A canonical value can be a real design constant but is NOT permission
    # to replace a live changing state. Model-authored data records and old
    # checkpoints must pass exactly the same original-source authority as
    # newly generated design-data sources.
    if (strict_source and isinstance(prior_plan, Mapping)
            and prior_plan.get("provenance") == "bound_canonical_source_value_unverified"
            and not (provisional_design or canonical_source is not None)):
        raise ValueError("SOURCE_RUNTIME_CANONICAL_DATA_NOT_ORIGINAL_READONLY")
    if prior_plan is not None:
        if (strict_source and isinstance(prior_plan, Mapping)
                and prior_plan.get("provenance") == "model_authored_configuration_unverified"):
            raise ValueError("SOURCE_RUNTIME_LEGACY_GUESSED_DATA_REJECTED")
        if (isinstance(prior_plan, Mapping)
                and prior_plan.get("provenance") in {
                    "model_authored_configuration_unverified",
                    "bound_canonical_source_value_unverified",
                }
                and (writable or native or requires_live_observer_binding(binding))):
            raise ValueError("SOURCE_RUNTIME_VALUE_REPAIR_RUNTIME_OWNER_AS_CONFIGURATION")
        if (not isinstance(prior_plan, Mapping)
                or prior_plan.get("name") != runtime_value_method(
                    behavior_id, source_name)
                or prior_plan.get("source_name") != source_name
                or (required_java_type is not None
                    and prior_plan.get("java_type") != required_java_type)
                or prior_plan.get("provenance") not in {
                    "model_authored_configuration_unverified",
                    "bound_canonical_source_value_unverified",
                    "checked_callback_member_type_unverified",
                    "checked_materialized_static_member_unverified",
                    "host_composed_inspected_source_unverified",
                    "host_authored_checked_source_unverified",
                    "host_authored_design_data_unverified",
                }):
            raise ValueError("SOURCE_RUNTIME_VALUE_REPAIR_PLAN_IDENTITY_DRIFT")
        if prior_plan["provenance"] in {
                "model_authored_configuration_unverified",
                "bound_canonical_source_value_unverified",
        }:
            # A compiler error is never evidence for reauthoring game data.
            # In strict production, re-read the exact materialized source
            # and reject a stale checkpoint if the value/owner has changed.
            if strict_source:
                current = _preexisting_source_value(
                    behavior, source_name, source_records, required_java_type,
                    strict_provenance=True)
                if (current is None
                        or current["expression"] != prior_plan["expression"]
                        or current["java_type"] != prior_plan["java_type"]
                        or current.get("source_record_ref")
                           != prior_plan.get("source_record_ref")):
                    raise ValueError(
                        "SOURCE_RUNTIME_REPAIR_MATERIALIZED_SOURCE_DRIFT: " + source_name)
            return dict(prior_plan)
        if strict_source:
            from .runtime_source_graph import (
                RuntimeSourceWorkRequired, unique_inspected_runtime_read,
                pending_runtime_source_work,
            )
            exact = unique_inspected_runtime_read(
                source_name, callback_params, symbols or {},
                required_java_type, binding=binding)
            if prior_plan.get("provenance") == "host_authored_design_data_unverified":
                from .runtime_source_scheduler import (
                    verify_runtime_source_execution_receipt,
                )
                verify_runtime_source_execution_receipt(
                    prior_plan, behavior_id=behavior_id,
                    source_name=source_name)
                from .host_authored_data_producer import (
                    verify_design_source_receipt,
                )
                verify_design_source_receipt(
                    prior_plan, behavior_id=behavior_id,
                    source_name=source_name,
                    source_requirement_id=str(
                        behavior.get("requirement_id") or ""),
                    original_source_quote=str(
                        behavior.get("source_quote") or "").strip(),
                    source_records=source_records,
                )
                if not provisional_design:
                    raise ValueError(
                        "SOURCE_RUNTIME_DESIGN_PRODUCER_NO_LONGER_READONLY")
                # Do not use compiler errors to silently change approved
                # game data. A Java literal lowering/compiler bug belongs
                # to host code, not another 9B semantic design sample.
                if compiler_diagnostic:
                    raise ValueError(
                        "SOURCE_RUNTIME_DESIGN_DATA_COMPILER_REPAIR_REQUIRED")
                return dict(prior_plan)
            if prior_plan.get("provenance") == "host_authored_checked_source_unverified":
                from .runtime_source_scheduler import (
                    verify_runtime_source_execution_receipt,
                )
                verify_runtime_source_execution_receipt(
                    prior_plan, behavior_id=behavior_id, source_name=source_name)
                if prior_plan.get("registered_tag_projection") is not None:
                    from .runtime_registry_tags import try_registered_tags
                    current = try_registered_tags(
                        graph={**prior_plan["source_work_receipt"]["graph"], "binding": binding,
                               "required_java_type": required_java_type,
                               "original_source_quote": behavior.get("source_quote")},
                        behavior=behavior, source_records=source_records,
                        materialized_prerequisite_api=materialized_prerequisite_api)
                    if not current or any(prior_plan.get(k) != v for k, v in current.items()):
                        raise ValueError("REGISTERED_TAG_SOURCE_DRIFT")
                    if compiler_diagnostic:
                        raise ValueError("REGISTERED_TAG_HOST_COMPILER_REPAIR_REQUIRED")
                projection = prior_plan.get("clock_registry_projection")
                if projection is not None:
                    from .runtime_registry_projection import (
                        LEGACY_CLOCK_REGISTRY_PROJECTION, verify_clock_registry_projection,
                    )
                    old_graph = prior_plan["source_work_receipt"]["graph"]
                    verify_clock_registry_projection(
                        prior_plan, graph=old_graph, behavior=behavior,
                        callback_params=callback_params, symbols=symbols,
                        source_records=source_records,
                        materialized_prerequisite_api=materialized_prerequisite_api,
                        inspected_planner=inspected_planner)
                    if compiler_diagnostic:
                        raise ValueError("CLOCK_REGISTRY_HOST_COMPILER_REPAIR_REQUIRED")
                    if (allow_source_authoring
                            and projection["schema"] == LEGACY_CLOCK_REGISTRY_PROJECTION):
                        return _schedule_missing_runtime_value(
                            behavior=behavior, source_name=source_name,
                            callback_params=callback_params,
                            required_java_type=prior_plan["java_type"],
                            binding=binding, symbols=symbols, source_records=source_records,
                            verified_state_access=verified_state_access,
                            inspected_planner=inspected_planner, router=router,
                            allow_source_authoring=True,
                            materialized_prerequisite_api=materialized_prerequisite_api)
                if not compiler_diagnostic:
                    return dict(prior_plan)
                if not allow_source_authoring:
                    raise ValueError("SOURCE_RUNTIME_REPAIR_AUTHOR_BACKEND_REQUIRED")
                correction = _schedule_missing_runtime_value(
                    behavior=behavior, source_name=source_name,
                    callback_params=callback_params,
                    required_java_type=required_java_type,
                    binding=binding, symbols=symbols,
                    source_records=source_records,
                    verified_state_access=verified_state_access,
                    inspected_planner=inspected_planner,
                    router=router, allow_source_authoring=True,
                    materialized_prerequisite_api=materialized_prerequisite_api,
                    compiler_diagnostic=compiler_diagnostic,
                    rejected_source_expression=prior_plan["expression"])
                if correction["expression"] == prior_plan["expression"]:
                    raise ValueError("SOURCE_RUNTIME_REPAIR_NO_SEMANTIC_PROGRESS")
                return correction
            if prior_plan.get("provenance") == "host_composed_inspected_source_unverified":
                if prior_plan.get("source_formula_receipt") is not None:
                    from .runtime_source_scheduler import verify_runtime_source_execution_receipt
                    verify_runtime_source_execution_receipt(
                        prior_plan, behavior_id=behavior_id, source_name=source_name)
                # A saved expression cannot certify a changed generated owner:
                # matching method names may hide a different method body.
                old_graph = (prior_plan.get("source_work_receipt") or {}).get("graph") or {}
                expected_digest = hashlib.sha256(json.dumps(
                    materialized_prerequisite_api, sort_keys=True,
                    ensure_ascii=False, default=str).encode("utf-8")
                ).hexdigest()
                if old_graph.get("materialized_prerequisite_api_sha256") != expected_digest:
                    raise ValueError("SOURCE_RUNTIME_REPAIR_MATERIALIZED_API_DRIFT")
                # Ordinary replay must retain the exact prior producer.
                # A compiler diagnostic is different: the old expression is
                # explicitly rejected and may not be returned as progress.
                # Preserve formula and fixed semantic identity contracts;
                # an alternative must still use the prior inspected symbols.
                if compiler_diagnostic:
                    if prior_plan.get("source_formula_receipt") is not None:
                        raise ValueError("SOURCE_FORMULA_HOST_COMPILER_REPAIR_REQUIRED")
                    corrected = _schedule_missing_runtime_value(
                        behavior=behavior, source_name=source_name,
                        callback_params=callback_params,
                        required_java_type=prior_plan["java_type"],
                        binding=binding, symbols=symbols, source_records=source_records,
                        verified_state_access=verified_state_access,
                        inspected_planner=inspected_planner, router=router,
                        allow_source_authoring=allow_source_authoring,
                        allow_design_data=False,
                        materialized_prerequisite_api=materialized_prerequisite_api,
                        compiler_diagnostic=compiler_diagnostic,
                        rejected_source_expression=prior_plan["expression"])
                    if (corrected["expression"] == prior_plan["expression"]
                            or set(corrected.get("source_symbol_refs", ())) != set(prior_plan.get("source_symbol_refs", ()))):
                        raise ValueError("SOURCE_RUNTIME_REPAIR_PRODUCER_IDENTITY_DRIFT")
                    return corrected
                exact = _schedule_missing_runtime_value(
                    behavior=behavior, source_name=source_name,
                    callback_params=callback_params,
                    required_java_type=required_java_type,
                    binding=binding, symbols=symbols,
                    source_records=source_records,
                    verified_state_access=verified_state_access,
                    inspected_planner=inspected_planner,
                    router=router, allow_source_authoring=allow_source_authoring,
                    allow_design_data=provisional_design,
                    materialized_prerequisite_api=materialized_prerequisite_api)
                if (exact["expression"] != prior_plan.get("expression")
                        or exact.get("source_symbol_refs") != prior_plan.get("source_symbol_refs")
                        or exact.get("source_formula_receipt") != prior_plan.get("source_formula_receipt")):
                    raise ValueError("SOURCE_RUNTIME_REPAIR_PRODUCER_IDENTITY_DRIFT")
                return exact
            if exact is None:
                raise RuntimeSourceWorkRequired(pending_runtime_source_work(
                    behavior, source_name, required_java_type=required_java_type,
                    binding=binding, inspected_callback=callback_params,
                    source_record_refs=[
                        row.get("record_ref") for row in source_records
                        if isinstance(row, Mapping)
                    ],
                ))
            if (prior_plan.get("expression") != exact["expression"]
                    or (prior_plan.get("source_symbol_ref") is not None
                        and prior_plan["source_symbol_ref"] != exact["source_symbol_ref"])):
                # A javac error cannot authorize replacing the observed
                # semantic owner with a different static/callback getter.
                raise ValueError("SOURCE_RUNTIME_REPAIR_PRODUCER_IDENTITY_DRIFT")
            return {
                **exact, "name": runtime_value_method(behavior_id, source_name),
                "source_name": source_name, "runtime_verified": False,
            }
    if binding is not None and not isinstance(binding, Mapping):
        raise ValueError("SOURCE_RUNTIME_VALUE_SEMANTIC_BINDING_INVALID")
    # When preflight has established a shared owner, a consumer must sample
    # that owner instead of discovering another same-named native getter.
    from .runtime_shared_level_source import is_shareable_level_source
    shared_owner = (strict_source and isinstance(shared_plan, Mapping)
                    and not writable and not native and not source_changes
                    and not (binding or {}).get("verified_symbol_ref")
                    and ("clock_registry_projection" in shared_plan
                         or is_shareable_level_source(shared_plan)
                         or (provisional_design and "design_source_receipt" in shared_plan)))
    if (prior_plan is None and not shared_owner and not writable and not native
            and not runtime_owned and not source_changes
            and (provisional_design or canonical_source is not None or not strict_source)):
        # Preview authoring is non-authoritative; strict production reuses
        # only the canonical, digest-checked source owner.
        preexisting = canonical_source if canonical_source is not None else _preexisting_source_value(
            behavior, source_name, source_records, required_java_type,
            strict_provenance=strict_source)
        if preexisting is not None:
            return {
                **preexisting,
                "name": runtime_value_method(behavior_id, source_name),
                "source_name": source_name, "runtime_verified": False,
            }
    if strict_source and prior_plan is None:
        # Model-selected 'authored_configuration' is not proof of an actual
        # source. The production graph consumes only materialized values or an
        # exact checked callback member, not a guessed JSON tree.
        from .runtime_source_graph import (
            RuntimeSourceWorkRequired, unique_inspected_runtime_read,
            pending_runtime_source_work,
        )
        exact = (None if shared_owner else unique_inspected_runtime_read(
            source_name, callback_params, symbols or {},
            required_java_type, binding=binding))
        if exact is not None:
            return {
                **exact, "name": runtime_value_method(behavior_id, source_name),
                "source_name": source_name, "runtime_verified": False,
            }
        return _schedule_missing_runtime_value(
            behavior=behavior, source_name=source_name,
            callback_params=callback_params,
            required_java_type=required_java_type,
            binding=binding, symbols=symbols,
            source_records=source_records,
            verified_state_access=verified_state_access,
            inspected_planner=inspected_planner,
            router=router, allow_source_authoring=allow_source_authoring,
            allow_design_data=provisional_design,
            materialized_prerequisite_api=materialized_prerequisite_api,
            shared_plan=shared_plan)
    allowed = ["live_runtime_read"]
    # Legacy *preview* can author creative, explicitly UNVERIFIED design
    # samples without a source resource. Strict production is handled above
    # and rejects those model-selected kinds/checkpoints as source authority.
    if not writable and not native and not runtime_owned and prior_plan is None:
        allowed.append("authored_configuration")
    evidence = {
        "behavior": {key: behavior.get(key) for key in (
            "behavior_id", "intent", "trigger", "effects", "source_quote",
            "runtime_state_reads", "runtime_state_writes")},
        "missing_value": source_name,
        "saved_semantic_binding": binding,
        "verified_callback_parameters": list(callback_params),
        "available_source_records": _authored_configuration_records(source_records, source_name, behavior),
        "compiler_diagnostic": compiler_diagnostic,
        "required_java_type": required_java_type,
    }
    kind_schema = {
        **_KIND_SCHEMA,
        "properties": {"source_kind": {
            "type": "string", "enum": allowed}},
    }
    request_id = hashlib.sha256((behavior_id + "\0" + source_name).encode()).hexdigest()[:16]
    selected = allowed[0] if len(allowed) == 1 else _request(
        router, kind_schema, evidence,
        name="runtime_value_kind_" + request_id,
        instruction=(
            "This missing runtime value MUST become a typed value consumed by "
            "the original behavior, not a boolean existence check. Choose "
            "live_runtime_read only for an actual changing receiver value with "
            "a compilable checked Java accessor. Choose authored_configuration "
            "only for an immutable data table/list/constant grounded in the "
            "original user requirement and materialized content. Never invent "
            "a default for a live world/entity/inventory mutation. No Java code."
        ),
        lower=lambda row: row["source_kind"],
    )
    if selected == "authored_configuration":
        # Give the small model just the requested value and its provenance.
        # Passing the entire behavior/worksheet envelope led it to reproduce
        # that envelope as JSON data instead of authoring the actual value.
        config_task = {
            "requested_value_name": source_name,
            "original_requirement": behavior.get("source_quote"),
            "behavior_intent": behavior.get("intent"),
            "behavior_effect": behavior.get("effects"),
            "required_java_type": required_java_type,
            "materialized_records": evidence["available_source_records"][:6],
        }
        from .host_clock_schedule import (
            CLOCK_SCHEDULE_SCHEMA, materialize_clock_schedule,
        )
        formats = ["json_data"]
        if required_java_type in (None, "java.util.Map"):
            formats.append("cyclic_tick_schedule")
        format_schema = {
            "type": "object",
            "properties": {"format": {"type": "string", "enum": formats}},
            "required": ["format"], "additionalProperties": False,
        }
        selected_format = _request(
            router, format_schema, config_task,
            name="runtime_value_format_" + request_id,
            instruction=(
                "Choose the authored source data's actual representation using "
                "the original requirement and materialized data records. "
                "cyclic_tick_schedule is exclusively a periodic game-tick "
                "boundary table; other data uses json_data. Do not infer a "
                "format from a variable name, invent gameplay timing or claim "
                "unverified values are runtime evidence."
            ),
            lower=lambda row: row["format"],
        )
        if selected_format == "cyclic_tick_schedule":
            value_plan = _request(
                router, CLOCK_SCHEDULE_SCHEMA, config_task,
                name="runtime_value_clock_schedule_" + request_id,
                instruction=(
                    "Author exactly one CYCLIC GAME CLOCK BOUNDARY schedule. "
                    "cycle_ticks is a positive integer number of in-game ticks "
                    "per full repetition. start_offsets are strictly increasing "
                    "zero-based in-game tick offsets inside that cycle, with "
                    "0 as the first boundary. Preserve the original behavior "
                    "and the materialized source records; author any unspecified "
                    "duration as an explicit UNVERIFIED design decision. "
                    "Never return season names, ISO/calendar dates, a resource "
                    "identifier, schema keys, or Java code instead of tick "
                    "numbers. These values are not runtime observation proof."
                ),
                lower=lambda row: materialize_clock_schedule(
                    row, required_java_type),
                repair_attempts=1,
            )
        else:
            value_plan = _materialize_paged_runtime_configuration(
                router, config_task, request_id=request_id,
                source_name=source_name, required_java_type=required_java_type)

    else:
        from .runtime_source_graph import unique_inspected_runtime_read
        from .runtime_source_scheduler import _author_new_checked_producer
        exact = unique_inspected_runtime_read(source_name, callback_params, symbols or {},
                                              required_java_type, binding=binding)
        if exact is None:
            from .runtime_source_scheduler import _inspected_chain_candidates
            chains = _inspected_chain_candidates(
                source_name, callback_params, symbols or {}, required_java_type,
                inspected_planner=inspected_planner)
            pinned = (binding or {}).get("verified_symbol_ref")
            if pinned:
                chains = [row for row in chains if pinned in row.get("source_symbol_refs", ())]
            if len(chains) == 1:
                exact = chains[0]
            elif len(chains) > 1 or pinned:
                raise ValueError("SOURCE_RUNTIME_VALUE_SEMANTIC_UNVERIFIED: " + source_name)
        if exact is not None:
            value_plan = exact
        else:
            from .runtime_source_scheduler import SourceWorkExecutionBlocked
            try:
                value_plan = _author_new_checked_producer(
                    router, {"behavior_id": behavior_id, "source_name": source_name,
                             "original_source_quote": behavior.get("source_quote") or "",
                             "compiler_diagnostic": compiler_diagnostic or "",
                             "rejected_source_expression": (prior_plan or {}).get("expression", "")},
                    callback_params, symbols or {}, required_java_type,
                )
            except SourceWorkExecutionBlocked as exc:
                raise ValueError("SOURCE_RUNTIME_VALUE_SEMANTIC_UNVERIFIED: " + source_name
                                 + ": " + str(exc)) from exc
    return {
        **value_plan,
        "name": runtime_value_method(behavior_id, source_name),
        "source_name": source_name,
        "runtime_verified": False,
    }


def collection_predicate_options(runtime_inputs, numeric_sources):
    """Closed semantic options for already-produced immutable Map inputs.

    Keys are not free-text LLM guesses; they must exist in the authoring data.
    The host emits all Java collection reads and numeric type conversions.
    """
    options = []
    numeric = [key for key, (kind, _) in numeric_sources.items()
               if kind in {"int", "long", "double"}]
    from .host_clock_schedule import CLOCK_SCHEDULE_CONTRACT
    for source in runtime_inputs:
        if (source.get("type") != "java.util.Map"
                or source.get("source_contract") == CLOCK_SCHEDULE_CONTRACT):
            continue
        name = source["name"]
        typed = source.get("key_types")
        if not isinstance(typed, dict) or not typed:
            continue
        keys = sorted(typed)
        def closed(fields):
            return {"type": "object", "properties": fields,
                    "required": list(fields), "additionalProperties": False}
        options.append(closed({
            "map_id": {"type": "string", "enum": [name]},
            "key": {"type": "string", "enum": keys},
            "present": {"type": "boolean"},
        }))
        numerical_keys = sorted(
            key for key, kind in typed.items() if kind in {"long", "double"})
        if numerical_keys and numeric:
            options.append(closed({
                "map_id": {"type": "string", "enum": [name]},
                "key": {"type": "string", "enum": numerical_keys},
                "operator": {"type": "string", "enum": [
                    "==", "!=", "<", "<=", ">", ">="]},
                "right_id": {"type": "string", "enum": numeric},
            }))
        boolean_keys = sorted(
            key for key, kind in typed.items() if kind == "boolean")
        if boolean_keys:
            options.append(closed({
                "map_id": {"type": "string", "enum": [name]},
                "key": {"type": "string", "enum": boolean_keys},
                "boolean_value": {"type": "boolean"},
            }))
    return options


def lower_collection_predicate(row, runtime_inputs, numeric_sources):
    if "map_id" not in row:
        raise ValueError("SOURCE_RUNTIME_COLLECTION_PREDICATE_ID_REQUIRED")
    source = next((r for r in runtime_inputs
                   if r.get("name") == row["map_id"]
                   and r.get("type") == "java.util.Map"), None)
    if source is None:
        raise ValueError("SOURCE_RUNTIME_COLLECTION_MAP_UNBOUND")
    from .host_clock_schedule import CLOCK_SCHEDULE_CONTRACT
    if source.get("source_contract") == CLOCK_SCHEDULE_CONTRACT:
        # A known cyclic schedule must be consumed by its typed recurrence
        # operator, never generalized into Map.containsKey/isEmpty queries.
        raise ValueError("SOURCE_RUNTIME_COLLECTION_TYPED_CONTRACT_MISMATCH")
    key = row["key"]
    kinds = source.get("key_types") or {}
    if key not in kinds:
        raise ValueError("SOURCE_RUNTIME_COLLECTION_MAP_KEY_UNBOUND")
    key_literal = json.dumps(key, ensure_ascii=True)
    call = source["name"] + ".get(" + key_literal + ")"
    if "present" in row:
        return ("" if row["present"] else "!") + (
            source["name"] + ".containsKey(" + key_literal + ")")
    if "boolean_value" in row:
        if kinds[key] != "boolean":
            raise ValueError("SOURCE_RUNTIME_COLLECTION_MAP_BOOLEAN_MISMATCH")
        predicate = "java.lang.Boolean.TRUE.equals(" + call + ")"
        return predicate if row["boolean_value"] else "!" + predicate
    if "right_id" in row:
        if kinds[key] not in {"long", "double"}:
            raise ValueError("SOURCE_RUNTIME_COLLECTION_MAP_NUMERIC_MISMATCH")
        rhs = numeric_sources.get(row["right_id"])
        if rhs is None or rhs[0] not in {"int", "long", "double"}:
            raise ValueError("SOURCE_RUNTIME_COLLECTION_NUMERIC_INPUT_MISSING")
        conversion = "longValue" if kinds[key] == "long" else "doubleValue"
        compare = "((java.lang.Number)" + call + ")." + conversion + "()"
        return ("(" + call + " instanceof java.lang.Number && "
                + compare + " " + row["operator"] + " " + rhs[1] + ")")
    raise ValueError("SOURCE_RUNTIME_COLLECTION_PREDICATE_SHAPE_INVALID")


def normalize_runtime_value_manifest(manifest, behaviors):
    """Canonical immutable obligations stamped by source authoring, not Java AST.

    A self-describing Java file cannot prove completeness: compiler repair may
    delete both a producer and its consumer and still compile successfully.
    """
    if not isinstance(manifest, Mapping):
        raise ValueError("SOURCE_RUNTIME_VALUE_MANIFEST_REQUIRED")  # noqa: TRY004 - invalid checkpoint data
    behavior_reads = {
        str(row["behavior_id"]): tuple(dict.fromkeys(
            row.get("runtime_state_reads") or ()))
        for row in behaviors
    }
    if set(manifest) != set(behavior_reads):
        raise ValueError("SOURCE_RUNTIME_VALUE_MANIFEST_BEHAVIOR_DRIFT")
    normalized = {}
    for behavior_id, names in sorted(manifest.items()):
        if (not isinstance(names, (list, tuple))
                or any(not isinstance(name, str) or not name.strip()
                       for name in names)
                or len(set(names)) != len(names)):
            raise ValueError("SOURCE_RUNTIME_VALUE_MANIFEST_INVALID")
        if set(names) - set(behavior_reads[behavior_id]):
            raise ValueError("SOURCE_RUNTIME_VALUE_MANIFEST_UNOWNED")
        normalized[behavior_id] = sorted(names)
    return normalized



_IMMUTABLE_COLLECTION_MUTATORS = frozenset({
    "put", "putAll", "remove", "clear", "replace", "replaceAll",
    "compute", "computeIfAbsent", "computeIfPresent", "merge",
    "add", "addAll", "set", "sort", "removeIf", "retainAll",
    "removeAll", "setValue", "sort",
})
_IMMUTABLE_COLLECTION_VIEWS = frozenset({
    "get", "values", "keySet", "entrySet", "iterator", "listIterator",
    "next", "getValue", "getKey", "subList", "reversed",
})


def _reject_immutable_runtime_mutation(raw, consumers, immutable_names, behavior_id):
    """Reject direct, aliased and nested mutators on host-authored immutable data.

    Map.ofEntries/List.of and their nested collections cannot be mutated.
    A model-generated consumer may alias them through a local or get()/view()
    chain. A fresh mutable copy (new HashMap<>(data)) is independent and is
    not tainted. This is independent of the gameplay-effect verifier.
    """
    from .java_region_parser import _text

    def is_immutable(node, aliases):
        if node is None:
            return False
        if node.type == "identifier":
            return _text(raw, node) in aliases
        if node.type == "method_invocation":
            member = node.child_by_field_name("name")
            return (
                member is not None
                and _text(raw, member) in _IMMUTABLE_COLLECTION_VIEWS
                and is_immutable(node.child_by_field_name("object"), aliases)
            )
        if node.type == "field_access":
            return is_immutable(node.child_by_field_name("object"), aliases)
        if node.type in {"parenthesized_expression", "cast_expression",
                         "array_access", "ternary_expression"}:
            return any(is_immutable(child, aliases) for child in node.named_children)
        # A constructor produces a new owner, not an alias of its argument.
        return False

    for consumer in consumers:
        aliases = set(immutable_names)

        def inspect(node):
            if node is None or node.type in {
                    "class_declaration", "lambda_expression", "method_declaration"}:
                return
            if node.type == "variable_declarator":
                name = node.child_by_field_name("name")
                value = node.child_by_field_name("value")
                if name is not None:
                    identifier = _text(raw, name)
                    if is_immutable(value, aliases):
                        aliases.add(identifier)
                    else:
                        aliases.discard(identifier)
            if node.type == "assignment_expression":
                left = node.child_by_field_name("left")
                right = node.child_by_field_name("right")
                if left is not None and left.type == "identifier":
                    identifier = _text(raw, left)
                    if is_immutable(right, aliases):
                        aliases.add(identifier)
                    else:
                        aliases.discard(identifier)
            if node.type == "method_invocation":
                member = node.child_by_field_name("name")
                if (member is not None
                        and _text(raw, member) in _IMMUTABLE_COLLECTION_MUTATORS
                        and is_immutable(node.child_by_field_name("object"), aliases)):
                    raise ValueError(
                        "SOURCE_RUNTIME_IMMUTABLE_CONFIGURATION_MUTATED: "
                        + behavior_id)
            for child in node.named_children:
                inspect(child)

        inspect(consumer.child_by_field_name("body"))


def _reachable_handler_nodes(raw, body):
    """Inspect only Java handler code that can execute synchronously.

    A producer call inside an if(false), while(false), deferred lambda, or
    after an unconditional return cannot be used as source-to-consumer proof.
    Unknown conditions conservatively keep both branches possible.
    """
    from .java_region_parser import _text

    def walk(node):
        if node is None:
            return [], True
        kind = node.type
        if kind in {"class_declaration", "class_body", "lambda_expression"}:
            return [], True
        if kind == "block":
            seen = [node]
            for child in node.named_children:
                rows, continues = walk(child)
                seen.extend(rows)
                if not continues:
                    return seen, False
            return seen, True
        if kind == "if_statement":
            condition = node.child_by_field_name("condition")
            literal = _text(raw, condition).strip("() \t\r\n") if condition else ""
            guard, _ = walk(condition)
            then = node.child_by_field_name("consequence")
            alternate = node.child_by_field_name("alternative")
            if literal == "false":
                rows, continues = walk(alternate)
            elif literal == "true":
                rows, continues = walk(then)
            else:
                left, yes = walk(then)
                right, no = walk(alternate)
                rows, continues = left + right, yes or no
            return [node, *guard, *rows], continues
        if kind == "while_statement":
            condition = node.child_by_field_name("condition")
            literal = _text(raw, condition).strip("() \t\r\n") if condition else ""
            guard, _ = walk(condition)
            if literal == "false":
                return [node, *guard], True
            rows, _ = walk(node.child_by_field_name("body"))
            return [node, *guard, *rows], True
        result = [node]
        for child in node.named_children:
            rows, _ = walk(child)
            result.extend(rows)
        return result, kind not in {"return_statement", "throw_statement"}

    return walk(body)[0]

def _verify_nullable_source_guard(raw, handler, local_name):
    """A nullable producer must be rejected before any consumer is called."""
    from .java_region_parser import _text

    from .placed_instance_dispatch import operation_body
    body = operation_body(raw, handler)
    if body is None:
        raise ValueError("SOURCE_RUNTIME_VALUE_NULL_GUARD_MISSING: " + local_name)
    statements = [node for node in body.named_children
                  if node.type not in {"line_comment", "block_comment"}]
    matches = []
    for index, node in enumerate(statements):
        if node.type != "local_variable_declaration":
            continue
        for child in node.named_children:
            if child.type == "variable_declarator":
                name = child.child_by_field_name("name")
                if name is not None and _text(raw, name) == local_name:
                    matches.append(index)
    if len(matches) != 1 or matches[0] + 1 >= len(statements):
        raise ValueError("SOURCE_RUNTIME_VALUE_NULL_GUARD_MISSING: " + local_name)
    guard = statements[matches[0] + 1]
    condition = guard.child_by_field_name("condition")
    consequence = guard.child_by_field_name("consequence")
    if (guard.type != "if_statement" or condition is None or consequence is None
            or re.sub(r"\s+", "", _text(raw, condition)) != "(" + local_name + "==null)"
            or consequence.type != "return_statement"
            or guard.child_by_field_name("alternative") is not None):
        raise ValueError("SOURCE_RUNTIME_VALUE_NULL_GUARD_MISSING: " + local_name)


def verify_materialized_runtime_values(
        source: str, behaviors, *, required_manifest=None, required_plans=None,
        derived_plans=None, registry_collection_writes=None,
        prerequisite_api=(), state_contracts=()) -> dict:
    """Verify actual Java producer-to-consumer wiring after compiler repair.

    This is a source/ABI receipt, not proof that data equals the user's
    requested world behavior. The independent Minecraft playtest remains
    mandatory for release certification.
    """
    from .host_source_callback_values import verify_callback_value_uses
    from .java_region_parser import _parse, _text

    raw, tree = _parse(source)
    methods = {}
    pending = [tree]
    while pending:
        node = pending.pop()
        if node.type == "method_declaration":
            name = node.child_by_field_name("name")
            if name is not None:
                key = _text(raw, name)
                if (key.startswith(("produceRuntime", "observeRuntime",
                                      "handleBehavior", "matchesBehavior", "applyBehavior"))
                        and key in methods):
                    raise ValueError("SOURCE_RUNTIME_VALUE_DUPLICATE_JAVA_METHOD: " + key)
                methods.setdefault(key, node)
        pending.extend(node.named_children)

    from .feature_source_work_graph import source_observer_for_method
    legacy_observers = [
        name for name in methods
        if name.startswith("observeRuntime")
        and source_observer_for_method(behaviors, name) is not None
    ]
    if legacy_observers:
        # Only the reserved observer identity for one of this feature's
        # ORIGINAL missing runtime reads is forbidden. Unrelated Java helper
        # names are not evidence of a failed runtime-value producer.
        raise ValueError(
            "SOURCE_RUNTIME_LEGACY_BOOLEAN_OBSERVER_FORBIDDEN: "
            + ", ".join(sorted(legacy_observers)))
    required = (
        normalize_runtime_value_manifest(required_manifest, behaviors)
        if required_manifest is not None else None
    )
    plans = required_plans
    if required is not None and (
        not isinstance(plans, Mapping) or set(plans) - set(required)
        or any(not isinstance(plans.get(owner, {}), Mapping)
               or set(plans.get(owner, {})) != set(names)
               for owner, names in required.items())
    ):
        raise ValueError("SOURCE_RUNTIME_VALUE_ORIGINAL_PLANS_MISSING")
    if required is not None:
        for owner, names in required.items():
            for name in names:
                plan = plans[owner][name]
                if (not isinstance(plan, Mapping)
                        or any(not isinstance(plan.get(field), str)
                               or not plan[field].strip()
                               for field in ("name", "source_name", "java_type",
                                             "expression", "provenance"))):
                    raise ValueError(
                        "SOURCE_RUNTIME_VALUE_ORIGINAL_PLAN_INVALID: "
                        + owner + "/" + name)
                if plan.get("provenance") in {
                        "host_composed_inspected_source_unverified",
                        "host_authored_checked_source_unverified",
                        "host_authored_design_data_unverified",
                }:
                    from .runtime_source_scheduler import (
                        verify_runtime_source_execution_receipt,
                    )
                    verify_runtime_source_execution_receipt(
                        plan, behavior_id=owner, source_name=name)
    # Cyclic policies are original read-only design data; the required
    # inspected clock is an INTERNAL source dependency, not a new original
    # feature requirement. Keep its own source/ABI receipt and verify it after
    # compiler repair and again on checkpoint replay. A constant clock or
    # a deleted helper cannot pass merely because the cycle table survived.
    from .host_clock_schedule import CLOCK_SCHEDULE_CONTRACT
    internal = derived_plans if derived_plans is not None else {}
    if not isinstance(internal, Mapping):
        raise ValueError("SOURCE_DERIVED_CLOCK_PLAN_INVALID")
    for behavior in behaviors:
        owner = str(behavior.get("behavior_id") or "")
        original = (plans or {}).get(owner, {})
        has_cycle = any(
            isinstance(plan, Mapping)
            and plan.get("source_contract") == CLOCK_SCHEDULE_CONTRACT
            for plan in original.values()
        )
        declared = internal.get(owner, {})
        if has_cycle and (
            not isinstance(declared, Mapping)
            or set(declared) != {"__mmmSampledClock"}
        ):
            raise ValueError("SOURCE_CYCLIC_CLOCK_DEPENDENCY_RECEIPT_REQUIRED")
        if declared and not has_cycle:
            raise ValueError("SOURCE_DERIVED_CLOCK_UNOWNED")
        if not declared:
            continue
        name = "__mmmSampledClock"
        item = declared[name]
        method_name = runtime_value_method(owner, name)
        if (not isinstance(item, Mapping)
                or item.get("name") != method_name
                or item.get("java_type") != "long"
                or item.get("source_name") != name
                or item.get("provenance") not in {
                    "checked_callback_member_type_unverified",
                    "host_composed_inspected_source_unverified",
                }
                or not (item.get("source_symbol_ref")
                        or item.get("source_symbol_refs"))):
            raise ValueError("SOURCE_CYCLIC_CLOCK_INSPECTED_ABI_REQUIRED")
        producer = methods.get(method_name)
        if producer is None:
            raise ValueError("SOURCE_CYCLIC_CLOCK_METHOD_MISSING")
        return_kind = producer.child_by_field_name("type")
        body = producer.child_by_field_name("body")
        if (return_kind is None or _text(raw, return_kind) != "long"
                or body is None):
            raise ValueError("SOURCE_CYCLIC_CLOCK_METHOD_ABI_DRIFT")
        result_statements = [
            row for row in body.named_children
            if row.type == "return_statement"
        ]
        if (len(result_statements) != 1
                or len(result_statements[0].named_children) != 1
                or _text(raw, result_statements[0].named_children[0]).strip()
                   != item.get("expression", "").strip()):
            raise ValueError("SOURCE_CYCLIC_CLOCK_ORIGINAL_CODE_CHANGED")
        suffix = hashlib.sha256(owner.encode()).hexdigest()[:20]
        handler = methods.get("handleBehavior" + suffix)
        predicate = methods.get("matchesBehavior" + suffix)
        local = runtime_value_local(owner, name)
        if handler is None or predicate is None:
            raise ValueError("SOURCE_CYCLIC_CLOCK_CONSUMER_MISSING")
        from .placed_instance_dispatch import operation_body
        handler_body = operation_body(raw, handler)
        pred_body = predicate.child_by_field_name("body")
        if handler_body is None or pred_body is None:
            raise ValueError("SOURCE_CYCLIC_CLOCK_CONSUMER_DISCONNECTED")
        # AST evidence, not a substring that can be planted in a comment or
        # unrelated string. The exact local must be initialized by this
        # producer and consumed by the real predicate expression.
        clock_reads = []
        for node in _reachable_handler_nodes(raw, handler_body):
            if node.type != "variable_declarator":
                continue
            identifier = node.child_by_field_name("name")
            expression = node.child_by_field_name("value")
            if identifier is None or _text(raw, identifier) != local:
                continue
            clock_reads.append(expression)
        if len(clock_reads) != 1 or clock_reads[0] is None:
            raise ValueError("SOURCE_CYCLIC_CLOCK_CONSUMER_DISCONNECTED")
        invocation = clock_reads[0]
        receiver = (invocation.child_by_field_name("object")
                    if invocation.type == "method_invocation" else None)
        target = (invocation.child_by_field_name("name")
                  if invocation.type == "method_invocation" else None)
        if (receiver is None or target is None
                or _text(raw, receiver) != "this"
                or _text(raw, target) != method_name):
            raise ValueError("SOURCE_CYCLIC_CLOCK_CONSUMER_DISCONNECTED")
        used_in_predicate = False
        pending = [pred_body]
        while pending:
            node = pending.pop()
            if node.type == "identifier" and _text(raw, node) == local:
                used_in_predicate = True
                break
            pending.extend(node.named_children)
        if not used_in_predicate:
            raise ValueError("SOURCE_CYCLIC_CLOCK_CONSUMER_DISCONNECTED")

    obligations = []
    for behavior in behaviors:
        behavior_id = str(behavior.get("behavior_id") or "")
        if not behavior_id:
            continue
        suffix = hashlib.sha256(behavior_id.encode()).hexdigest()[:20]
        handler = methods.get("handleBehavior" + suffix)
        active = []
        immutable_config_inputs = set()
        for source_name in dict.fromkeys(behavior.get("runtime_state_reads") or ()):
            producer_name = runtime_value_method(behavior_id, source_name)
            method = methods.get(producer_name)
            if method is None:
                if required is not None and source_name in required[behavior_id]:
                    raise ValueError(
                        "SOURCE_RUNTIME_VALUE_REQUIRED_PRODUCER_MISSING: "
                        + behavior_id + "/" + source_name)
                continue
            if required is not None and source_name not in required[behavior_id]:
                raise ValueError(
                    "SOURCE_RUNTIME_VALUE_MANIFEST_PRODUCER_UNEXPECTED: "
                    + behavior_id + "/" + source_name)
            if handler is None:
                raise ValueError("SOURCE_RUNTIME_VALUE_HANDLER_MISSING: " + behavior_id)
            returned_type = method.child_by_field_name("type")
            if returned_type is None or _text(raw, returned_type) == "void":
                raise ValueError("SOURCE_RUNTIME_VALUE_TYPE_INVALID: " + source_name)
            if required is not None:
                original_plan = plans[behavior_id][source_name]
                if (not isinstance(original_plan, Mapping)
                        or original_plan.get("name") != producer_name
                        or original_plan.get("source_name") != source_name
                        or original_plan.get("java_type") != _text(raw, returned_type)):
                    raise ValueError(
                        "SOURCE_RUNTIME_VALUE_PRODUCER_PLAN_IDENTITY_DRIFT: "
                        + source_name)
                producer_body = method.child_by_field_name("body")
                if producer_body is None:
                    raise ValueError(
                        "SOURCE_RUNTIME_VALUE_PRODUCER_BODY_MISSING: " + source_name)
                if original_plan.get("clock_registry_projection") is not None:
                    from .source_runtime_reuse import trace_runtime_source_output
                    trace_runtime_source_output(
                        raw, method, expected_expression=original_plan["expression"])
                else:
                    returns = [node for node in producer_body.named_children
                               if node.type == "return_statement"]
                    if (len(returns) != 1 or len(returns[0].named_children) != 1
                            or _text(raw, returns[0].named_children[0]).strip()
                               != original_plan.get("expression", "").strip()):
                        raise ValueError(
                            "SOURCE_RUNTIME_VALUE_ORIGINAL_CONTENT_CHANGED: "
                            + source_name)
            local_name = runtime_value_local(behavior_id, source_name)
            if required is not None and original_plan.get("nullable_runtime_source") is True:
                _verify_nullable_source_guard(raw, handler, local_name)
            if (required is not None
                    and (original_plan.get("registered_tag_projection") is not None
                         or original_plan.get("provenance") in {
                        "model_authored_configuration_unverified",
                        "bound_canonical_source_value_unverified",
                        "host_authored_design_data_unverified",
                    })):
                # Any immutable source remains immutable regardless of which
                # producer created it. Compiler repair must not turn a
                # read-only typed value into a writable runtime object.
                immutable_config_inputs.add(local_name)
            declarations = []
            callback_calls = {"matchesBehavior" + suffix: False,
                              "applyBehavior" + suffix: False}
            from .placed_instance_dispatch import operation_body
            for node in _reachable_handler_nodes(raw, operation_body(raw, handler)):
                if node.type == "variable_declarator":
                    name_node = node.child_by_field_name("name")
                    value = node.child_by_field_name("value")
                    if name_node is not None and _text(raw, name_node) == local_name:
                        declarations.append(value)
                elif node.type == "method_invocation":
                    name_node = node.child_by_field_name("name")
                    if name_node is not None:
                        method_called = _text(raw, name_node)
                        if method_called in callback_calls:
                            args = node.child_by_field_name("arguments")
                            if args is None:
                                args = next((c for c in node.named_children
                                             if c.type == "argument_list"), None)
                            if args is not None and any(
                                    c.type == "identifier" and _text(raw, c) == local_name
                                    for c in args.named_children):
                                callback_calls[method_called] = True
            if len(declarations) != 1 or declarations[0] is None:
                raise ValueError("SOURCE_RUNTIME_VALUE_LOCAL_MISSING: " + source_name)
            call = declarations[0]
            receiver = (call.child_by_field_name("object")
                        if call.type == "method_invocation" else None)
            name_node = (call.child_by_field_name("name")
                         if call.type == "method_invocation" else None)
            if (receiver is None or name_node is None
                    or _text(raw, receiver) != "this"
                    or _text(raw, name_node) != producer_name):
                raise ValueError("SOURCE_RUNTIME_VALUE_PRODUCER_NOT_CALLED: " + source_name)
            if not all(callback_calls.values()):
                raise ValueError("SOURCE_RUNTIME_VALUE_CONSUMER_CALL_MISSING: " + source_name)
            active.append({"name": local_name, "observation": source_name})
            obligations.append({
                "behavior_id": behavior_id, "source_name": source_name,
                "method": producer_name,
                "type": _text(raw, returned_type),
                "status": "source_materialized",
                "runtime_verified": False,
            })
        if active:
            condition = methods.get("matchesBehavior" + suffix)
            effect = methods.get("applyBehavior" + suffix)
            if condition is None or effect is None:
                raise ValueError("SOURCE_RUNTIME_VALUE_CONSUMER_MISSING: " + behavior_id)
            verify_callback_value_uses(
                behavior, active, [_text(raw, condition), _text(raw, effect)])
            if immutable_config_inputs:
                _reject_immutable_runtime_mutation(
                    raw, (condition, effect), immutable_config_inputs, behavior_id)
            from .host_java_statement_author import _executable_effect
            effect_node = effect.child_by_field_name("body")
            if effect_node is None:
                raise ValueError(
                    "SOURCE_RUNTIME_VALUE_NO_GAMEPLAY_EFFECT: " + behavior_id)
            effect_body = _text(raw, effect_node)
            if not _executable_effect(effect_body):
                # A true return, a detached local and a pure getter can all
                # compile; none is evidence that the game world was changed.
                raise ValueError(
                    "SOURCE_RUNTIME_VALUE_NO_GAMEPLAY_EFFECT: " + behavior_id)

    if registry_collection_writes:
        from .registry_collection_state import verify_projected_writes
        verify_projected_writes(raw, methods, registry_collection_writes,
                                plans, prerequisite_api, state_contracts)

    return {
        "schema": "mmm/source-runtime-value-materialization-v1",
        "source_sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
        "producers": obligations,
        "required_manifest": required,
        "original_plan_sha256": (hashlib.sha256(
            json.dumps(plans, ensure_ascii=False, sort_keys=True).encode(
                "utf-8")).hexdigest() if required is not None else None),
        **({"derived_clock_plan_sha256": hashlib.sha256(
            json.dumps(internal, ensure_ascii=False, sort_keys=True).encode(
                "utf-8")).hexdigest()}
           if internal else {}),
        "compilation_verified": False,
        "runtime_verified": False,
    }
