"""Reuse a checked live source output across explicit worksheet obligations.

A source value is not a lifecycle command. A value obligation may bind an
already scheduled producer with the same original requirement. Its canonical
link method then returns the real value and is invoked in the real callback
chain; no empty initializer, duplicate store, or guessed Java API is emitted.
The model selects identity only. The host owns every type and argument.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping

_LINK = re.compile(r"linkSourceRecord[a-f0-9]{20}")
_PRODUCER = re.compile(r"produceRuntime[a-f0-9]{16,64}")
_HANDLER = re.compile(r"handleBehavior[a-f0-9]{20}")


def select_source_runtime_bindings(router, units, runtime_slots, events):
    """Offer already verified live outputs, never a fabricated candidate.

    Scope to the exact original requirement; cross-record reuse is an
    explicit semantic decision, not equality of words or names. Other
    obligations remain separately required and may not be auto-satisfied.
    """
    from .first_pass_java_declarations import callback_parameter_metadata
    from .fixed_template_generation import _validate_native_arguments
    from .runtime_source_scheduler import verify_runtime_source_execution_receipt
    from .source_platform_data_compiler import source_data_candidate
    candidates = []
    for behavior_id, slots in sorted(runtime_slots.items()):
        for slot in slots:
            plan = slot["plan"]
            fact = plan.get("clock_registry_projection")
            # Only checked live output contracts with a canonical source
            # record can currently discharge a worksheet value obligation.
            if not isinstance(fact, Mapping):
                continue
            verify_runtime_source_execution_receipt(
                plan, behavior_id=behavior_id, source_name=slot["source_name"])
            event = events.get(behavior_id)
            if not isinstance(event, Mapping):
                raise ValueError("SOURCE_RUNTIME_REUSE_CALLBACK_ABI_MISSING")
            if not _PRODUCER.fullmatch(plan["name"]):
                raise ValueError("SOURCE_RUNTIME_REUSE_PRODUCER_ID_INVALID")
            candidates.append({
                "behavior_id": behavior_id, "producer": plan["name"],
                "source_name": slot["source_name"],
                "source_requirement_id": fact["original_requirement_id"],
                "source_record": fact["registry"],
                "java_type": plan["java_type"],
                "item_types": plan.get("item_types", []),
                "parameters": callback_parameter_metadata(event),
                "throws": list(event.get("throws") or []),
                "type_parameters": ", ".join(event.get("type_parameters") or []),
                "expression": plan["expression"],
                "projection_sha256": plan["clock_registry_projection_sha256"],
            })
    chains = {}
    for unit in units:
        if source_data_candidate(unit):
            continue
        record = unit["source_platform_record"]
        atom = unit["source_platform_atomic"]
        requirement = record.get("source_requirement_id")
        available = [c for c in candidates if requirement
                     and c["source_requirement_id"] == requirement]
        if not available:
            continue
        choices = ["new_source_work"] + [
            "existing_output_" + str(i) for i in range(len(available))]
        if len(choices) > 256:
            raise ValueError("SOURCE_RUNTIME_REUSE_CATALOGUE_REQUIRES_DECOMPOSITION")
        schema = {"type": "object", "properties": {
            "binding": {"type": "string", "enum": choices}},
            "required": ["binding"], "additionalProperties": False}
        payload = {
            "source_record_ref": unit["source_platform_record_ref"],
            "source_record": record, "source_atom": atom,
            "checked_live_outputs": [
                {**{k: v for k, v in c.items() if k != "expression"},
                 "binding": choices[i + 1]} for i, c in enumerate(available)],
        }
        digest = hashlib.sha256(json.dumps(
            payload, ensure_ascii=False, sort_keys=True,
            separators=(",", ":")).encode()).hexdigest()[:20]
        result = _validate_native_arguments(router.generate_structured_data(
            "coder", [
                {"role": "system", "content": (
                    "Bind this exact original source atom to an existing checked "
                    "live output only if that output implements the atom's value "
                    "definition. A separate mutation, registration, presentation, "
                    "timer, or other independent output is new source work. "
                    "Do not claim another obligation has been implemented. "
                    "Choose one offered identity, not Java code."
                )},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ], data_name="source_runtime_reuse_" + digest, parameters=schema), schema)
        if result["binding"] == "new_source_work":
            continue
        selected = available[choices.index(result["binding"]) - 1]
        unit["host_source_runtime_binding"] = dict(selected)
        chains.setdefault(selected["producer"], []).append(unit)
    for producer, chain in chains.items():
        if len({unit["name"] for unit in chain}) != len(chain):
            raise ValueError("SOURCE_RUNTIME_REUSE_DUPLICATE_ATOM")
        for i, unit in enumerate(chain):
            binding = unit["host_source_runtime_binding"]
            binding["next_method"] = chain[i + 1]["name"] if i + 1 < len(chain) else None
    return {name: chain[0]["name"] for name, chain in chains.items()}


def alias_parts(binding):
    return {"visibility": "private", "static": False,
            "return_type": binding["java_type"],
            "parameters": list(binding["parameters"]),
            "type_parameters": binding["type_parameters"],
            "throws": list(binding["throws"]), "annotations": []}


def forward_expression(name, parameters):
    if not _LINK.fullmatch(name):
        raise ValueError("SOURCE_RUNTIME_REUSE_ALIAS_ID_INVALID")
    return "this." + name + "(" + ", ".join(p["name"] for p in parameters) + ")"


def _method_parameters(raw, node):
    from .java_region_parser import _text
    params = node.child_by_field_name("parameters")
    rows = []
    if params is None:
        raise ValueError("SOURCE_RUNTIME_REUSE_PARAMETER_LIST_MISSING")
    for param in params.named_children:
        type_node, name = param.child_by_field_name("type"), param.child_by_field_name("name")
        if (param.type != "formal_parameter" or type_node is None or name is None):
            raise ValueError("SOURCE_RUNTIME_REUSE_PARAMETER_INVALID")
        rows.append((_text(raw, type_node), _text(raw, name)))
    return rows


def _return_expression(raw, node):
    body = node.child_by_field_name("body")
    statements = [c for c in body.named_children
                  if c.type not in {"line_comment", "block_comment"}] if body is not None else []
    if (len(statements) != 1 or statements[0].type != "return_statement"
            or len(statements[0].named_children) != 1):
        raise ValueError("SOURCE_RUNTIME_REUSE_RETURN_INVALID")
    return statements[0].named_children[0]


def _typed_forward_target(raw, expression, parameters):
    from .java_region_parser import _text
    if expression.type != "method_invocation":
        return None
    name = expression.child_by_field_name("name")
    if name is None or not _LINK.fullmatch(_text(raw, name)):
        return None
    receiver = expression.child_by_field_name("object")
    arguments = expression.child_by_field_name("arguments")
    if (receiver is None or _text(raw, receiver) != "this"
            or arguments is None
            or [(_text(raw, arg) if arg.type == "identifier" else None)
                for arg in arguments.named_children] != [name for _, name in parameters]):
        raise ValueError("SOURCE_RUNTIME_REUSE_ARGUMENT_DRIFT")
    return _text(raw, name)


def trace_runtime_source_output(raw, producer, *, expected_expression=None):
    """Follow exact same-owner typed forwarding, ending in the approved value.

    Replaying the producer requires its actual original expression, not only
    a bridge name. Any deleted method, changed input, cycle, overload or
    detached body is rejected. The standalone final artifact verifier can
    independently inspect the same chain even without the planning receipt.
    """
    from .java_region_parser import _name, _text
    owner_body = producer.parent
    if owner_body is None or owner_body.type != "class_body":
        raise ValueError("SOURCE_RUNTIME_REUSE_OWNER_INVALID")
    type_node = producer.child_by_field_name("type")
    if type_node is None:
        raise ValueError("SOURCE_RUNTIME_REUSE_TYPE_MISSING")
    kind = _text(raw, type_node)
    parameters = _method_parameters(raw, producer)
    current = producer
    visited = {_name(producer, raw)}
    chain = []
    while True:
        expression = _return_expression(raw, current)
        target = _typed_forward_target(raw, expression, parameters)
        if target is None:
            if expected_expression is not None and (
                    _text(raw, expression).strip() != expected_expression.strip()):
                raise ValueError("SOURCE_RUNTIME_VALUE_ORIGINAL_CONTENT_CHANGED")
            return chain
        if target in visited:
            raise ValueError("SOURCE_RUNTIME_REUSE_CYCLE")
        visited.add(target)
        matches = [m for m in owner_body.named_children
                   if m.type == "method_declaration" and _name(m, raw) == target]
        if len(matches) != 1:
            raise ValueError("SOURCE_RUNTIME_REUSE_ALIAS_MISSING_OR_AMBIGUOUS")
        current = matches[0]
        actual = current.child_by_field_name("type")
        modifiers = next((c for c in current.named_children if c.type == "modifiers"), None)
        flags = set(_text(raw, modifiers).split()) if modifiers is not None else set()
        if (actual is None or _text(raw, actual) != kind
                or "private" not in flags or "static" in flags
                or _method_parameters(raw, current) != parameters):
            raise ValueError("SOURCE_RUNTIME_REUSE_ALIAS_ABI_DRIFT")
        chain.append(target)


def connected_runtime_source_aliases(raw, outer_body, invoked):
    """Map aliases to actual, lifecycle-connected callback producers.

    Structural proof only. The independent runtime-value proof also compares
    the terminal expression with the accepted producer receipt and checks
    exact callback dataflow. No uncalled getter may discharge a source atom.
    """
    from .java_region_parser import _name, _text
    from .source_runtime_values import _reachable_handler_nodes
    methods = {}
    for node in outer_body.named_children:
        if node.type == "method_declaration":
            methods.setdefault(_name(node, raw), []).append(node)
    outputs = {}
    for name, nodes in methods.items():
        if not _PRODUCER.fullmatch(name) or len(nodes) != 1:
            continue
        producer = nodes[0]
        # Leave unrelated (non-forwarding) producer bodies to their
        # existing independent validators.
        body = producer.child_by_field_name("body")
        if body is None or not any(
                c.type == "return_statement" and len(c.named_children) == 1
                and c.named_children[0].type == "method_invocation"
                and c.named_children[0].child_by_field_name("name") is not None
                and _LINK.fullmatch(_text(raw, c.named_children[0].child_by_field_name("name")))
                for c in body.named_children):
            continue
        chain = trace_runtime_source_output(raw, producer)
        if not chain:
            continue
        owners = []
        for handler_name, handler_nodes in methods.items():
            if not _HANDLER.fullmatch(handler_name) or len(handler_nodes) != 1:
                continue
            suffix = handler_name.removeprefix("handleBehavior")
            registrar = "registerBehavior" + suffix
            if invoked.get(registrar, 0) != 1 or len(methods.get(registrar, [])) != 1:
                continue
            # Verify actual method reference to this handler from the
            # unconditional, lifecycle-connected registration.
            reg_body = methods[registrar][0].child_by_field_name("body")
            if not any(n.type == "method_reference"
                       and "".join(_text(raw, n).split()) == "this::" + handler_name
                       for n in _reachable_handler_nodes(raw, reg_body)):
                continue
            body = handler_nodes[0].child_by_field_name("body")
            live = _reachable_handler_nodes(raw, body)
            locals_ = []
            for n in live:
                if n.type != "variable_declarator":
                    continue
                value, identifier = n.child_by_field_name("value"), n.child_by_field_name("name")
                if value is None or identifier is None or value.type != "method_invocation":
                    continue
                receiver, called = value.child_by_field_name("object"), value.child_by_field_name("name")
                if (receiver is not None and called is not None
                        and _text(raw, receiver) == "this" and _text(raw, called) == name):
                    locals_.append(_text(raw, identifier))
            if len(locals_) != 1:
                continue
            local = locals_[0]
            called_consumers = set()
            for n in live:
                if n.type != "method_invocation":
                    continue
                called, args = n.child_by_field_name("name"), n.child_by_field_name("arguments")
                receiver = n.child_by_field_name("object")
                if (called is not None and args is not None and receiver is not None
                        and _text(raw, receiver) == "this"
                        and any(a.type == "identifier" and _text(raw, a) == local
                                for a in args.named_children)):
                    called_consumers.add(_text(raw, called))
            if {"matchesBehavior" + suffix, "applyBehavior" + suffix} <= called_consumers:
                owners.append(handler_name)
        if not owners:
            raise ValueError("SOURCE_RUNTIME_REUSE_CONSUMER_UNCONNECTED: " + name)
        for alias in chain:
            if alias in outputs:
                raise ValueError("SOURCE_RUNTIME_REUSE_ALIAS_MULTIPLE_OWNERS")
            outputs[alias] = {"producer_method": name, "callback_methods": sorted(owners)}
    return outputs
