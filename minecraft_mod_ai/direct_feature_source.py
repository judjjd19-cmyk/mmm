"""Member-authoring policy for new gameplay source, without existence gates."""
from __future__ import annotations

import hashlib
import json
from itertools import zip_longest


def direct_feature_mode(spec, context):
    return bool(context is not None and context.get("host_direct_feature_source")
                and spec.get("bindings", {}).get("request_feature_entrypoint"))


def direct_behavior_registrar(behavior, name):
    return {
        "kind": "method", "name": name,
        "purpose": (
            "Implement and register this behavior's actual activation: "
            + str(behavior.get("trigger") or behavior["intent"])
            + ". Implement its effects: " + str(behavior.get("effects") or behavior["intent"])
            + ". Connect the declared helpers and actual target APIs; create the "
            "required input/observer logic instead of searching for an already "
            "implemented gameplay method."
        ),
        "host_required_behavior": behavior["behavior_id"],
    }


def behavior_registrar_name(behavior_id):
    return "registerBehavior" + hashlib.sha256(str(behavior_id).strip().encode("utf-8")).hexdigest()[:20]


_MEMBER_PROTOCOL = (
    "Return JSON with one implementation string containing only the field "
    "initializer or method/constructor body. The host fixes the signature "
    "and adds all declaration delimiters. Do not repeat the signature. "
    "An empty string may select an approved uninitialized field. "
    "Never return package/import directives, an outer class or extra members. "
    "Respect implementation_requirements, side, current_unit_purpose and "
    "actual prerequisite/member APIs. For shared state use only host_state_access "
    "typed readState_/writeState_ methods; the host owns state keys, value casts "
    "and context signatures. "
)

_FIELD_VALUE = (
    "Initialize only this field's value with one Java expression matching "
    "declaration_metadata.type and current_unit_purpose. The feature goal "
    "is background context; lifecycle and behavior registration belong to "
    "the declared methods, not this initializer. Do not emit statements, "
    "a field declaration, a callback class, or the surrounding file. "
    "For example, a Set<String> storage field can receive "
    "new java.util.HashSet<>() as its implementation string. An initializer "
    "may construct an object, lambda or anonymous implementation when the "
    "declared type and purpose require one. Supply only the expression "
    "between immutable_signature.prefix and immutable_signature.suffix. "
    "An empty string is allowed only when the host explicitly permits an "
    "uninitialized field. Use declared_member_api for exact helper signatures."
)


def member_implementation_instruction(direct_feature, kind=None):
    if kind == "field":
        return _MEMBER_PROTOCOL + _FIELD_VALUE
    return _body_implementation_instruction(direct_feature)


def _body_implementation_instruction(direct_feature):
    common = _MEMBER_PROTOCOL
    if direct_feature:
        common += (
            "New feature-local state and helpers are the actual declarations in "
            "declared_member_api. Implement them directly. Register real event "
            "listeners or interactions and connect every effect to its activation. "
            "An unavailable custom gameplay method is work to implement, not a "
            "reason to decline or return SOURCE_REQUIRED. Use retained UI action "
            "contracts when the feature already has an authored input. "
        )
    else:
        common += (
            "An undeclared work-order state is NOT a Java accessor: use only "
            "verified callback/world inputs when that preserves behavior, never "
            "substitute an unrelated state field. Persistent state absent from "
            "the canonical plan must be resolved upstream, not fabricated in Java. "
        )
    return common + (
        "declared_member_api contains the exact signatures of all helpers, "
        "including forward references. Implement the requested behavior "
        "without placeholders or TODOs."
    )


def plan_direct_support(task, plan_schema, behaviors):
    """Expose already-owned behavior declarations before planning extra members."""
    if not task["host_java_authoring"]:
        return {}
    registrars = {}
    for behavior in behaviors:
        name = behavior_registrar_name(behavior["behavior_id"])
        registrars[name] = direct_behavior_registrar(behavior, name)
    task["host_owned_members"] = [
        {"kind": "method", "name": row["name"], "purpose": row["purpose"],
         "signature": "private void " + row["name"] + "()"}
        for row in registrars.values()
    ]
    properties = plan_schema["properties"]["units"]["items"]["properties"]
    plan_schema["properties"]["units"]["items"]["properties"] = {
        key: properties[key] for key in ("purpose", "kind", "name")}
    return registrars


def support_plan_instruction(direct_feature):
    lifecycle = "authors the required lifecycle body. "
    if not direct_feature:
        return lifecycle + "The host assigns internal helper names. "
    return lifecycle + (
        "host_owned_members already declares every behavior registration method; "
        "their implementations will be authored after the supporting members. "
        "Only plan additional storage, helper logic or nested data types actually "
        "needed by those methods. Zero supporting members is valid. A field "
        "stores a typed value; it cannot stand for the callback class, the "
        "lifecycle method or a behavior registration method. First state its "
        "specific supporting purpose, then choose its declaration kind and name. "
    )


def _callback_constants(index, owner):
    from .construction_type_contracts import inspected_subtype

    if index is None or not index._accessible(owner):
        return ""
    names = [row["name"] for _, row in index._member_options(owner)
             if row["kind"] == "FIELD" and row.get("access", 0) & 0x19 == 0x19
             and row["owner"] == owner and inspected_subtype(index.type_symbols, row["return_type"], owner)]
    return " (constants: " + ", ".join(names) + ")" if names else ""


def _callback_results(events, index):
    return {owner: _callback_constants(index, owner) for owner in
            dict.fromkeys(event["return_type"] for event in events)}


def feature_callbacks(events, *, index=None):
    """Pair each callback signature with real assignable result constants."""
    results = _callback_results(events, index)
    return [f"{event['event_owner']}.{event['event_field']}.register: "
            f"({', '.join(event['parameters'])}) -> {event['return_type']}{results[event['return_type']]}"
            for event in events]


def _repair_signatures(records):
    # Lead with javac's negative facts, then rotate through receiver types.
    for record in records:
        for name in record.get("unavailable_requested_members", ()):
            yield f"{record['verified_class']} :: unavailable {name}"
    for priority in (True, False):
        yield from _interleaved_members([r for r in records
                                        if bool(r.get("unavailable_requested_members")) == priority])


def _interleaved_members(records):
    for group in zip_longest(*(record.get("members", ()) for record in records)):
        for record, row in zip(records, group):
            if row is None:
                continue
            name = row["name"]
            if "parameters" in row:
                params = row.get("generic_parameters") or row["parameters"]
                name += "(" + ", ".join(params) + ")"
            result = row.get("generic_return_type") or row.get("return_type", "")
            prefix = "static " if row.get("static") else ""
            yield f"{record['verified_class']} :: {prefix}{result} {name}"


def _encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _pack_rows(payload, room, **groups):
    # Interleave complete rows so a large registry cannot crowd out every
    # callback or compiler suggestion. Account for each key and array once.
    for batch in zip_longest(*groups.values()):
        for key, row in zip(groups, batch):
            if not row:
                continue
            cost = len(_encode(row).encode("utf-8")) + 1
            if key not in payload:
                cost += len(key) + 6
            if cost <= room:
                payload.setdefault(key, []).append(row)
                room -= cost
        if room <= 0:
            break
    return room


def _feature_payload(task, project, content, events, repair, actions, room, guard):
    payload = dict(task)
    candidate, diagnostic, records = repair or (None, "", ())
    if candidate:
        size = len(_encode(candidate).encode("utf-8")) + 16
        if size <= room - guard // 2:
            payload["candidate"] = candidate
            room -= size
    if diagnostic:
        feedback_budget = max(0, room * 2 // 3)
        unused = _pack_rows(payload, feedback_budget, compiler_feedback=diagnostic.splitlines())
        room -= feedback_budget - unused
    _pack_rows(payload, room, gameplay_actions=actions,
               target_signatures=_repair_signatures(records), project_content=content,
               project_dependencies=project, fabric_callbacks=events)
    return payload


def _fits_expansion(usage, actual, reserve):
    return (actual is not None and actual.context_tokens == usage.context_tokens
            and reserve <= actual.remaining_tokens < usage.remaining_tokens)


def feature_messages(router, instruction, task, schema, project, content, events, repair, *, guard):
    """Count complete rows on the active backend before dropping useful signatures."""
    def messages(payload):
        return [{"role": "system", "content": instruction},
                {"role": "user", "content": _encode(payload)}]

    def measure(turn):
        return count("coder", turn, response_format="json", response_schema=schema,
                     enable_tools=False)

    # Budget full action records alongside real API signatures. A large
    # worksheet must leave room for the generated code and repair schema.
    task = dict(task)
    actions = task.pop("gameplay_actions", ())
    count = getattr(router, "input_context_accounting", None)
    usage = measure(messages(task)) if callable(count) else None
    evidence = task, project, content, events, repair, actions
    if usage is None:
        return messages(_feature_payload(*evidence, 16384, guard))
    reserve = usage.context_tokens // 3 + guard
    room = usage.remaining_tokens - reserve
    if task.get("compiler_context") and room < 0:
        # Exact compiler evidence is mandatory; never silently truncate it
        # just to make a repair prompt appear to fit.
        from .construction_project_compile import JavaRepairContextCapacity
        raise JavaRepairContextCapacity(
            "JAVA_REPAIR_CONTEXT_CAPACITY: complete compiler evidence and response do not fit")
    # A byte is a conservative bound, but long Java packages tokenize much
    # more compactly. Probe at the output budget estimator’s three bytes per token.
    # Only use it with an actual measurement on the same model slot.
    expanded = messages(_feature_payload(*evidence, room * 3, guard))
    if len(expanded[1]["content"].encode("utf-8")) <= room:
        return expanded
    if _fits_expansion(usage, measure(expanded), reserve):
        return expanded
    return messages(_feature_payload(*evidence, room, guard))
