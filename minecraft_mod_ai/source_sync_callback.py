"""Compile structured synchronization into a real deferred source callback.

A worksheet record is not a packet authorization. The host binds a verified
Fabric SAM and owns the registration; the coder implements the actual
trigger/recipient operation inside the typed callback. Structural proof is
necessary, not a claim that the game has been played.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping


def sync_callback_name(atom):
    return "syncSourcePart" + hashlib.sha256(
        str(atom["atomic_ref"]).encode("utf-8")).hexdigest()[:20]


def plan_sync_callback(router, atom, candidates, *, state_contracts=(), symbols=None,
                       target_path="src/main/java/", owner=""):

    from .source_platform_member_units import structured_source_sync, source_sync_read_contracts
    from .host_behavior_event_binding import select_behavior_callback
    from .generation_source_recovery import SourceDependencyFailure

    record = structured_source_sync(atom["record"], atom["record_ref"])
    if record is None:
        return None
    # A synchronization observer must not change a cancellable callback's
    # return contract. Keep the actual indexed receiver and signature.
    offered = [row for row in candidates if row.get("return_type") == "void"
               and not row.get("type_parameters")]
    if not offered:
        raise SourceDependencyFailure("SOURCE_SYNC_CALLBACK_ABI_UNAVAILABLE",
                                      atomic_ref=atom["atomic_ref"])
    behavior = {
        "behavior_id": atom["atomic_ref"],
        "intent": "Synchronize " + record["state"] + " to " + json.dumps(record["recipients"]),
        "trigger": record["trigger"],
        "effects": [atom["responsibility"]],
        "state_reads": record["state_names"],
        "state_writes": [],
    }
    reads = source_sync_read_contracts(atom["record"], atom["record_ref"], state_contracts) or []
    from .host_typed_state_access import verified_state_accessor_symbols
    from .host_callback_state_context import callback_state_owner_conflicts, _identity
    from .construction_file_api_evidence import FileAPIEvidence
    from .first_pass_java_declarations import callback_parameter_metadata
    owners = {}
    for contract in reads:
        for name, scope in contract.get("state_owners", {}).items():
            if name not in record["state_names"]:
                continue
            if name in owners and owners[name] != scope:
                raise SourceDependencyFailure("SOURCE_SYNC_STATE_OWNER_AMBIGUOUS",
                                              atomic_ref=atom["atomic_ref"], detail=name)
            owners[name] = scope
    api = FileAPIEvidence(symbols or {}, target_path=target_path, owner=owner)
    offered = [candidate for candidate in offered
               if not callback_state_owner_conflicts(candidate, behavior, owners, api)]
    if not offered:
        raise SourceDependencyFailure("SOURCE_SYNC_CALLBACK_STATE_OWNER_UNREACHABLE",
                                      atomic_ref=atom["atomic_ref"])
    event = select_behavior_callback(router, behavior, offered)
    inputs = [(row["type"], row["name"]) for row in callback_parameter_metadata(event)]
    bound_reads = {}
    available = verified_state_accessor_symbols(reads)
    for name in record["state_names"]:
        candidates = [row for row in available.values() if row.get("kind") == "METHOD"
                      and row.get("name") == "readState_" + name]
        if not candidates:
            continue
        scope = owners.get(name)
        for member in candidates:
            if scope in {"server", "global", "system"} and not member["parameters"]:
                expression = member["owner"] + "." + member["name"] + "()"
            elif scope in {"world", "dimension", "player"} and member["parameters"] == ["java.util.Map"]:
                context = _identity(api, inputs, scope)
                if context is None:
                    continue
                receiver, getter = context
                expression = (member["owner"] + "." + member["name"] + "(java.util.Map.of("
                              + json.dumps(scope) + ", (" + receiver + ")." + getter + "))")
            else:
                continue
            if name in bound_reads:
                raise SourceDependencyFailure("SOURCE_SYNC_STATE_READER_AMBIGUOUS",
                                              atomic_ref=atom["atomic_ref"], detail=name)
            bound_reads[name] = {"expression": expression, "java_type": member["return_type"],
                                 "scope": scope}
        if scope is not None and name not in bound_reads:
            raise SourceDependencyFailure("SOURCE_SYNC_STATE_READER_UNREACHABLE",
                                          atomic_ref=atom["atomic_ref"], detail=name)
    return {"atom": atom, "event": event, "method": sync_callback_name(atom),
            "work": record, "state_reads": reads, "bound_state_reads": bound_reads,
            "unbound_state_names": [name for name in record["state_names"]
                                    if name not in bound_reads]}


def sync_callback_parts(plan):
    from .first_pass_java_declarations import callback_parameter_metadata
    event = plan["event"]
    return {"name": plan["method"], "visibility": "private", "static": True,
            "return_type": "void", "type_parameters": "",
            "parameters": callback_parameter_metadata(event),
            "throws": list(event.get("throws") or ()), "annotations": [],
            "host_source_auxiliary": True, "host_source_sync_callback": plan}


def sync_registration(owner, plan):
    event = plan["event"]
    return (event["event_owner"].replace("$", ".") + "." + event["event_field"] +
            ".register(" + owner + "::" + plan["method"] + ");")


def validate_sync_callback_body(body, frame):
    from .host_java_statement_author import _executable_effect
    from .java_region_parser import _parse
    from .host_typed_state_access import verified_state_accessor_symbols
    from .source_producer_abi import _consumes_source_output

    if not _executable_effect(body, transfer_only=True):
        raise ValueError("SOURCE_SYNC_CALLBACK_TRANSFER_REQUIRED")
    contracts = frame.get("host_state_access") or ()
    symbols = verified_state_accessor_symbols(contracts)
    required = {}
    for row in symbols.values():
        if row.get("kind") == "METHOD" and row["name"].startswith("readState_"):
            required.setdefault((row["owner"], row["name"]), set()).add(len(row["parameters"]))
    # Source-owned collection/data outputs can be the real producer of a
    # derived state even when no scalar accessor was declared. Enforce every
    # selected edge here rather than requiring a meaningless initializer read.
    for reader in frame.get("host_required_source_readers", ()):
        required.setdefault((reader["owner"], reader["name"]), set()).add(0)
    if not required:
        return
    raw, root = _parse("class MmmSyncFlow { void f() {\n" + body + "\n} }")
    method = root.named_children[0].child_by_field_name("body").named_children[0]
    node = method.child_by_field_name("body")
    for (owner, name), arities in required.items():
        if not _consumes_source_output(
            raw, node, owner=owner, plan={"reader": name},
            consumer_owner=frame.get("host_source_producer_owner"),
            reader_arities=arities, reader_owners={owner, owner.rsplit(".", 1)[-1]},
            require_transfer_value=True):
            raise ValueError("SOURCE_SYNC_STATE_NOT_DELIVERED: " + name)


def verify_sync_binding(raw, nested, producer, atom, *, state_contracts=(), expected_plan=None,
                        required_readers=()):
    """Re-prove the lifecycle connection and actual callback from Java source."""
    from .java_region_parser import _name, _text, _modifiers
    owner = _name(nested, raw)
    expected = sync_callback_name(atom)
    body = producer.child_by_field_name("body")
    statements = [n for n in body.named_children
                  if n.type not in {"line_comment", "block_comment"}] if body else []
    if len(statements) != 1 or statements[0].type != "expression_statement":
        raise ValueError("SOURCE_SYNC_REGISTRATION_INVALID")
    calls = [n for n in statements[0].named_children if n.type == "method_invocation"]
    if len(calls) != 1:
        raise ValueError("SOURCE_SYNC_REGISTRATION_INVALID")
    call = calls[0]
    receiver = call.child_by_field_name("object")
    args = call.child_by_field_name("arguments")
    if (_name(call, raw) != "register" or receiver is None
            or not _text(raw, receiver).startswith("net.fabricmc.fabric.api.")
            or args is None or len(args.named_children) != 1
            or args.named_children[0].type != "method_reference"
            or "".join(_text(raw, args.named_children[0]).split()) != owner + "::" + expected):
        raise ValueError("SOURCE_SYNC_REGISTRATION_INVALID")
    methods = [n for n in nested.child_by_field_name("body").named_children
               if n.type == "method_declaration" and _name(n, raw) == expected]
    if len(methods) != 1 or not {"private", "static"} <= _modifiers(methods[0], raw):
        raise ValueError("SOURCE_SYNC_CALLBACK_MISSING")
    callback = methods[0].child_by_field_name("body")
    if callback is None:
        raise ValueError("SOURCE_SYNC_CALLBACK_MISSING")
    if expected_plan is not None:
        from .first_pass_java_declarations import callback_parameter_metadata
        from .java_region_parser import _node_contracts
        event = expected_plan["event"]
        if (expected_plan.get("atom", {}).get("atomic_ref") != atom["atomic_ref"]
                or expected_plan.get("method") != expected
                or _text(raw, receiver) != event["event_owner"].replace("$", ".") + "." + event["event_field"]):
            raise ValueError("SOURCE_SYNC_EVENT_PLAN_DRIFT")
        metadata = _node_contracts(methods[0], raw)[0]
        if metadata.get("return_type") != "void" or metadata.get("parameters") != callback_parameter_metadata(event):
            raise ValueError("SOURCE_SYNC_CALLBACK_ABI_DRIFT")
    from .source_platform_member_units import source_sync_read_contracts
    reads = source_sync_read_contracts(atom.get("record"), atom.get("record_ref"), state_contracts)
    validate_sync_callback_body(_text(raw, callback), {
        "host_state_access": reads or (), "host_source_producer_owner": owner,
        "host_required_source_readers": required_readers})
    return {"callback": expected, "registration": _text(raw, receiver),
            "transfer_structurally_present": True, "runtime_verified": False}
