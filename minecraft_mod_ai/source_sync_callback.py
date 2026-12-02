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


def _scoped_sync_read(name, member, scope, identity, *, membership=None):
    """Sample an actual receiver and owner identity before any state transfer.

    Scoped state must never be read through a null owner or a fabricated key.
    A custom team uses the canonical player membership, not a caller-supplied
    custom-team identifier.
    """
    receiver, getter = identity
    suffix = hashlib.sha256(name.encode("utf-8")).hexdigest()[:20]
    local = "__mmmSyncOwner" + suffix
    key_local = "__mmmSyncIdentity" + suffix
    key = "player" if scope == "custom_team" else scope
    context = "java.util.Map.of(" + json.dumps(key) + ", " + key_local + ")"
    guard = [
        "final var " + local + " = " + receiver + ";",
        "if (" + local + " == null) return;",
        "final var " + key_local + " = " + local + "." + getter + ";",
        "if (" + key_local + " == null || " + key_local + ".toString().isBlank()) return;",
    ]
    scope_identity = key_local
    if scope == "custom_team":
        if membership is None:
            raise ValueError("SOURCE_SYNC_CUSTOM_TEAM_MEMBERSHIP_ABI_REQUIRED")
        membership_local = "__mmmSyncMembership" + suffix
        scope_identity = membership_local
        guard.extend([
            "final var " + membership_local + " = " + membership["owner"] + "." + membership["name"] + "(" + context + ");",
            "if (" + membership_local + " == null || " + membership_local + ".isBlank()) return;",
        ])
    return {"expression": member["owner"] + "." + member["name"] + "(" + context + ")",
            "java_type": member["return_type"], "scope": scope, "guard": guard,
            **({"scope_identity": scope_identity} if scope in {"team", "custom_team"} else {})}


def plan_sync_callback(router, atom, candidates, *, state_contracts=(), symbols=None,
                       target_path="src/main/java/", owner="", state_section=None,
                       ui_delivery=None, source_occurrences=(), linked_requirement=None,
                       linked_event_id=None):

    from .source_platform_member_units import structured_source_sync, source_sync_read_contracts
    from .host_behavior_event_binding import select_behavior_callback
    from .generation_source_recovery import SourceDependencyFailure

    record = structured_source_sync(atom["record"], atom["record_ref"])
    if record is None:
        return None
    from .source_sync_change import bind_work, select_change_event
    record, change = bind_work(record, state_section)
    if ui_delivery is not None and ui_delivery.get("runtime_provider"):
        from .source_ui_runtime_provider import plan_ui_runtime_provider
        return plan_ui_runtime_provider(atom, record, ui_delivery, candidates,
            symbols=symbols or {}, target_path=target_path, owner=owner, state_contracts=state_contracts)
    from .source_ui_delivery import remaining_sync_work
    record = remaining_sync_work(record, ui_delivery)
    # A synchronization observer must not change a cancellable callback's
    # return contract. Keep the actual indexed receiver and signature.
    # Include the real post-success events emitted by owned actions, not
    # invented native events named after the domain action.
    from .source_ui_actions import source_ui_success_callback
    from .request_record_ownership import source_trigger_identity
    requirement_id = atom["record"].get("source_requirement_id")
    action_owner = linked_requirement or atom["record"].get("binding_requirement") or requirement_id
    owned = [source_ui_success_callback(row) for row in source_occurrences
             if (row.get("provenance") == "host_source_ui_action"
                 or (row.get("provenance") == "host_typed_ui_action"
                     and row.get("post_success_event") is True))
             and action_owner and row.get("source_requirement_id") == action_owner]
    owned.extend(row for row in source_occurrences
                 if row.get("provenance") == "host_behavior_success"
                 and action_owner and row.get("source_requirement_id") == action_owner)
    owned = list({row["event_id"]: row for row in owned}.values())
    offered = [row for row in [*candidates, *owned] if row.get("return_type") == "void"
               and not row.get("type_parameters")]
    if not offered:
        raise SourceDependencyFailure("SOURCE_SYNC_CALLBACK_ABI_UNAVAILABLE",
                                      atomic_ref=atom["atomic_ref"])
    payload_names = list(record["state_names"])
    read_names = list(payload_names)
    if change is not None and change["state_name"] not in read_names:
        read_names.append(change["state_name"])
    behavior = {
        "behavior_id": atom["atomic_ref"],
        "intent": "Synchronize " + record["state"] + " to " + json.dumps(record["recipients"]),
        "trigger": record["trigger"],
        "effects": [atom["responsibility"]],
        "state_reads": read_names,
        "state_writes": [],
    }
    reads = source_sync_read_contracts(atom["record"], atom["record_ref"], state_contracts,
                                       state_names=read_names) or []
    from .host_typed_state_access import verified_state_accessor_symbols
    from .host_callback_state_context import callback_state_owner_conflicts, _identity
    from .construction_file_api_evidence import FileAPIEvidence
    from .first_pass_java_declarations import callback_parameter_metadata
    owners = {}
    for contract in reads:
        for name, scope in contract.get("state_owners", {}).items():
            if name not in read_names:
                continue
            if name in owners and owners[name] != scope:
                raise SourceDependencyFailure("SOURCE_SYNC_STATE_OWNER_AMBIGUOUS",
                                              atomic_ref=atom["atomic_ref"], detail=name)
            owners[name] = scope
    api = FileAPIEvidence(symbols or {}, target_path=target_path, owner=owner)
    adapter = None
    if change is not None:
        if owners.get(change["state_name"]) != change["scope"]:
            raise SourceDependencyFailure("SOURCE_SYNC_CHANGE_STATE_OWNER_UNMATERIALIZED",
                                          atomic_ref=atom["atomic_ref"])
        if change["scope"] in {"team", "custom_team"} and record["recipients"] != ["owner"]:
            # A per-member observer cannot implement a team broadcast
            # without duplicating deliveries. Preserve that distinct duty.
            raise SourceDependencyFailure("SOURCE_SYNC_TEAM_CHANGE_RECIPIENT_ABI_REQUIRED",
                                          atomic_ref=atom["atomic_ref"])
        observation = change
        if (change["scope"] in {"server", "global", "system"}
                and set(owners.values()) & {"player", "world", "dimension", "team", "custom_team"}
                and set(record["recipients"]) <= {"player", "owner", "server"}
                and set(record["recipients"]) & {"player", "owner"}):
            observation = {**change, "scope": "player"}
        event, callback_event, adapter = select_change_event(observation, offered, api)
        if callback_state_owner_conflicts(callback_event, behavior, owners, api):
            raise SourceDependencyFailure("SOURCE_SYNC_CALLBACK_STATE_OWNER_UNREACHABLE",
                                          atomic_ref=atom["atomic_ref"])
    else:
        offered = [candidate for candidate in offered
                   if not callback_state_owner_conflicts(candidate, behavior, owners, api)]
        if not offered:
            raise SourceDependencyFailure("SOURCE_SYNC_CALLBACK_STATE_OWNER_UNREACHABLE",
                                          atomic_ref=atom["atomic_ref"])
        from .host_rule_provenance import _canonical_words
        trigger = _canonical_words(record["trigger"])
        matches = [row for row in offered
                   if row.get("provenance") in {"host_source_ui_success", "host_behavior_success"}
                   and (source_trigger_identity(row) == source_trigger_identity(atom["record"])
                        or (trigger and _canonical_words(row.get("trigger") or "") == trigger))]
        # A known completion is the original producer, not a competing
        # native observation point. If multiple actual completions match,
        # select between those actual producers using their full effect ABI.
        # Every imported completion has an exact consumer record. Other
        # bridges for the same behavior may expose different scoped inputs.
        # Reuse that exact materialized ABI instead of selecting again.
        if linked_event_id:
            event = select_behavior_callback(router,
                {**behavior, "event_binding": linked_event_id}, offered)
        else:
            # Exact trigger identity needs no inference. When a worksheet
            # paraphrases the trigger, keep the real completion callbacks of
            # its admitted owner visible to the existing semantic selector.
            # Do not force a native event merely because the strings differ.
            event = (matches[0] if len(matches) == 1 else
                     select_behavior_callback(router, behavior, matches or offered))
        callback_event = event
    inputs = [(row["type"], row["name"]) for row in callback_parameter_metadata(callback_event)]
    bound_reads = {}
    # Only add the exact membership reader as a guard dependency. It is not
    # another payload field, and must not authorize arbitrary state reads.
    guard_membership = None
    if "custom_team" in owners.values():
        reads = source_sync_read_contracts(atom["record"], atom["record_ref"], state_contracts,
            state_names=[*read_names, "custom_team_id"]) or []
        membership_owners = {row["owner"] for row in reads
                             if row.get("state_owners", {}).get("custom_team_id") == "player"}
        candidates = [row for row in verified_state_accessor_symbols(reads).values()
                      if row.get("name") == "readState_custom_team_id"
                      and row.get("owner") in membership_owners
                      and row.get("parameters") == ["java.util.Map"]
                      and row.get("return_type") == "java.lang.String"]
        if len(candidates) != 1:
            raise SourceDependencyFailure("SOURCE_SYNC_CUSTOM_TEAM_MEMBERSHIP_ABI_REQUIRED",
                                          atomic_ref=atom["atomic_ref"])
        guard_membership = candidates[0]
    available = verified_state_accessor_symbols(reads)
    for name in read_names:
        candidates = [row for row in available.values() if row.get("kind") == "METHOD"
                      and row.get("name") == "readState_" + name]
        scope = owners.get(name)
        for member in candidates:
            if scope in {"server", "global", "system"} and not member["parameters"]:
                binding = {"expression": member["owner"] + "." + member["name"] + "()",
                           "java_type": member["return_type"], "scope": scope}
            elif scope in {"world", "dimension", "player", "team", "custom_team"} and member["parameters"] == ["java.util.Map"]:
                identity = _identity(api, inputs, scope)
                if identity is None:
                    continue
                if scope == "custom_team" and guard_membership["owner"] != member["owner"]:
                    continue
                binding = _scoped_sync_read(name, member, scope, identity,
                                            membership=guard_membership)
            else:
                continue
            if name in bound_reads:
                raise SourceDependencyFailure("SOURCE_SYNC_STATE_READER_AMBIGUOUS",
                                              atomic_ref=atom["atomic_ref"], detail=name)
            bound_reads[name] = binding
        if scope is not None and name not in bound_reads:
            raise SourceDependencyFailure("SOURCE_SYNC_STATE_READER_UNREACHABLE",
                                          atomic_ref=atom["atomic_ref"], detail=name)
    if change is not None and change["state_name"] not in bound_reads:
        raise SourceDependencyFailure("SOURCE_SYNC_CHANGE_READER_REQUIRED",
                                      atomic_ref=atom["atomic_ref"])
    observation_read = bound_reads.get(change["state_name"]) if change is not None else None
    # Observation-only data belongs to the host registration, not to the
    # transmitted payload or the model's delivery body.
    bound_reads = {name: value for name, value in bound_reads.items() if name in payload_names}
    guard_names = ["custom_team_id"] if any(
        value.get("scope") == "custom_team" for value in bound_reads.values()) else []
    reads = source_sync_read_contracts(atom["record"], atom["record_ref"], state_contracts,
                                       state_names=[*payload_names, *guard_names]) or []
    return {"atom": atom, "event": event, "callback_event": callback_event,
            "change_observation": change, "observation_adapter": adapter,
            **({"observation_read": observation_read} if observation_read is not None else {}),
            **({"ui_delivery": ui_delivery} if ui_delivery is not None else {}),
            "method": sync_callback_name(atom),
            "work": record, "state_reads": reads, "bound_state_reads": bound_reads,
            "unbound_state_names": [name for name in record["state_names"]
                                    if name not in bound_reads]}


def exact_sync_source_output(name, source_readers, source_atoms, *, consumer_ref):
    """Resolve a named synchronization value through its exact approved edge."""
    from .host_rule_provenance import _canonical_words
    from .generation_source_recovery import SourceDependencyFailure

    by_ref = {row["atomic_ref"]: row for row in source_atoms}
    matches = []
    for reader in source_readers:
        if reader.get("consumer_atomic_ref") != consumer_ref:
            continue
        record = by_ref.get(reader["atomic_ref"], {}).get("record", {})
        identifiers = [record.get("identifier"), record.get("name")]
        declared = record.get("source_output")
        if isinstance(declared, Mapping) and declared.get("kind") == "value_definition":
            identifiers.append(declared.get("name"))
        if any(isinstance(value, str) and _canonical_words(value) == _canonical_words(name)
               for value in identifiers):
            matches.append(reader)
    if len(matches) > 1:
        raise SourceDependencyFailure("SOURCE_SYNC_VALUE_PRODUCER_AMBIGUOUS",
                                      atomic_ref=consumer_ref, detail=name)
    if not matches:
        return None
    row = matches[0]
    return {"kind": "source_output", "java_type": row["java_type"],
            "expression": row["owner"] + "." + row["name"] + "()",
            "atomic_ref": row["atomic_ref"]}


def materialize_sync_values(router, plan, *, source_readers=(), source_atoms=(),
                            symbols=None, source_records=(), prerequisite_api=(),
                            original_requirement="", runtime_bindings=None,
                            runtime_plans=None, source_behaviors=()):
    """Resolve every named value through an actual producer, not a guessed default."""
    from .first_pass_java_declarations import callback_parameter_metadata
    from .source_runtime_values import plan_runtime_value
    from .host_rule_source_plan import RuntimeSourcePlanner
    from .generation_source_recovery import SourceDependencyFailure
    from .runtime_source_graph import RuntimeSourceWorkRequired

    work, atom = plan["work"], plan["atom"]
    if plan.get("ui_runtime_provider"):
        from .source_ui_runtime_provider import materialize_ui_runtime_provider
        return materialize_ui_runtime_provider(router, plan, symbols=symbols or {},
            source_records=source_records, prerequisite_api=prerequisite_api,
            original_requirement=original_requirement, runtime_bindings=runtime_bindings,
            runtime_plans=runtime_plans, source_behaviors=source_behaviors)
    values = {name: {**row, "kind": "canonical_state"}
              for name, row in plan["bound_state_reads"].items()}
    params = callback_parameter_metadata(plan.get("callback_event", plan["event"]))
    planner = None
    for name in plan["unbound_state_names"]:
        # Only an exact identifier on the original source record can bind a
        # prepared storage output without running a semantic source planner.
        exact = exact_sync_source_output(name, source_readers, source_atoms,
                                         consumer_ref=atom["atomic_ref"])
        if exact is not None:
            values[name] = exact
            continue
        if planner is None:
            planner = RuntimeSourcePlanner(symbols or {})
        behavior = {"behavior_id": atom["atomic_ref"], "requirement_id": atom["record"].get("source_requirement_id"),
                    "source_quote": original_requirement, "intent": atom["responsibility"],
                    "trigger": work["trigger"], "effects": atom["responsibility"],
                    "runtime_state_reads": [name], "runtime_state_writes": []}
        binding = (runtime_bindings or {}).get(name)
        if not isinstance(binding, Mapping):
            binding = {"binding": "world_state", "original_name": name, "observation": name,
                       "semantic_status": "host_sync_live_value"}
        try:
            producer = plan_runtime_value(
                router, behavior=behavior, source_name=name, callback_params=params,
                binding=binding, source_records=source_records, symbols=symbols or {},
                strict_source=True, verified_state_access=plan["state_reads"],
                inspected_planner=planner, allow_source_authoring=True,
                materialized_prerequisite_api=prerequisite_api)
        except RuntimeSourceWorkRequired as exc:
            raise SourceDependencyFailure("SOURCE_SYNC_VALUE_PRODUCER_REQUIRED",
                atomic_ref=atom["atomic_ref"], detail=name + ": " + str(exc)) from exc
        if (not producer.get("expression") or not producer.get("java_type")
                or producer.get("provenance") in {"model_authored_configuration_unverified",
                                                  "bound_canonical_source_value_unverified",
                                                  "host_authored_design_data_unverified"}):
            raise SourceDependencyFailure("SOURCE_SYNC_LIVE_VALUE_REQUIRED",
                                          atomic_ref=atom["atomic_ref"], detail=name)
        values[name] = {"kind": "runtime_producer", "java_type": producer["java_type"],
                        "expression": producer["expression"], "producer": producer}
    if set(values) != set(work["state_names"]):
        raise SourceDependencyFailure("SOURCE_SYNC_VALUE_COVERAGE_DRIFT",
                                      atomic_ref=atom["atomic_ref"])
    plan["value_sources"] = values
    return values


def sync_value_prelude(values):
    """Host emits the exact producer expressions. The coder consumes locals."""
    rows = [{"name": name, "local": "__mmmSyncValue" + str(index),
             "java_type": values[name]["java_type"],
             "expression": values[name]["expression"]}
            for index, name in enumerate(sorted(values))]
    return rows, "".join(
        "".join(statement + "\n" for statement in values[row["name"]].get("guard", ()))
        + "final var " + row["local"] + " = " + row["expression"] + ";\n"
        for row in rows)


def install_sync_value_frame(frame, values):
    rows, prelude = sync_value_prelude(values)
    frame["host_sync_value_sources"] = values
    frame["host_sync_value_prelude"] = prelude
    frame["prefix"] += prelude
    return rows


def sync_callback_parts(plan):
    from .first_pass_java_declarations import callback_parameter_metadata
    event = plan.get("callback_event", plan["event"])
    return {"name": plan["method"], "visibility": "private", "static": True,
            "return_type": "java.util.Map<String, Object>" if plan.get("ui_runtime_provider") else "void", "type_parameters": "",
            "parameters": callback_parameter_metadata(event),
            "throws": list(event.get("throws") or ()), "annotations": [],
            "host_source_auxiliary": True, "host_source_sync_callback": plan}


def sync_registration(owner, plan):
    if plan.get("ui_runtime_provider"):
        from .source_ui_runtime_provider import provider_registration
        return provider_registration(owner, plan)
    if plan.get("change_observation") is not None:
        from .source_sync_change import change_registration
        return change_registration(owner, plan)
    event = plan["event"]
    return (event["event_owner"].replace("$", ".") + "." + event["event_field"] +
            ".register(" + owner + "::" + plan["method"] + ");")


def validate_sync_callback_body(body, frame):
    from .host_java_statement_author import _executable_effect
    from .java_region_parser import _parse
    from .host_typed_state_access import verified_state_accessor_symbols
    from .source_producer_abi import _consumes_source_output

    body = frame.get("host_sync_value_prelude", "") + body
    if not _executable_effect(body, transfer_only=True):
        raise ValueError("SOURCE_SYNC_CALLBACK_TRANSFER_REQUIRED")
    contracts = frame.get("host_state_access") or ()
    symbols = verified_state_accessor_symbols(contracts)
    required = {}
    sources = frame.get("host_sync_value_sources") or {}
    for row in symbols.values():
        if row.get("kind") == "METHOD" and row["name"].startswith("readState_"):
            # A host membership guard is not a payload obligation.
            if sources and row["name"] == "readState_custom_team_id" and "custom_team_id" not in sources:
                continue
            required.setdefault((row["owner"], row["name"]), set()).add(len(row["parameters"]))
    # Source-owned collection/data outputs can be the real producer of a
    # derived state even when no scalar accessor was declared. Enforce every
    # selected edge here rather than requiring a meaningless initializer read.
    for reader in frame.get("host_required_source_readers", ()):
        required.setdefault((reader["owner"], reader["name"]), set()).add(0)
    if not required and not sources:
        return
    raw, root = _parse("class MmmSyncFlow { void f() {\n" + body + "\n} }")
    method = root.named_children[0].child_by_field_name("body").named_children[0]
    node = method.child_by_field_name("body")
    for name, value in sources.items():
        # The exact source expression, including the scoped state owner,
        # must contribute data to the actual transfer. A mere read/guard is
        # insufficient and another same-named getter cannot substitute.
        if not _consumes_source_output(
            raw, node, owner="", plan={"reader": "", "source_expression": value["expression"]},
            consumer_owner=frame.get("host_source_producer_owner"),
            require_transfer_value=True):
            raise ValueError("SOURCE_SYNC_VALUE_NOT_DELIVERED: " + name)
    for (owner, name), arities in required.items():
        if not _consumes_source_output(
            raw, node, owner=owner, plan={"reader": name},
            consumer_owner=frame.get("host_source_producer_owner"),
            reader_arities=arities, reader_owners={owner, owner.rsplit(".", 1)[-1]},
            require_transfer_value=True):
            raise ValueError("SOURCE_SYNC_STATE_NOT_DELIVERED: " + name)


def verify_sync_binding(raw, nested, producer, atom, *, state_contracts=(), expected_plan=None,
                        required_readers=(), source_atoms=(), state_section=None, ui_delivery=None):
    """Re-prove the lifecycle connection and actual callback from Java source."""
    from .java_region_parser import _name, _text, _modifiers
    if ui_delivery is not None and ui_delivery.get("runtime_provider"):
        from .source_ui_runtime_provider import verify_ui_runtime_provider
        return verify_ui_runtime_provider(raw, nested, producer, atom, expected_plan, ui_delivery)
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
    selected = (expected_plan or {}).get("event", {})
    actual_receiver = _text(raw, receiver) if receiver is not None else ""
    source_success = (selected.get("provenance") in {"host_source_ui_success", "host_behavior_success"}
                      and actual_receiver == selected.get("event_owner", "") + "." + selected.get("event_field", ""))
    if (_name(call, raw) != "register" or receiver is None
            or (not actual_receiver.startswith("net.fabricmc.fabric.api.") and not source_success)
            or args is None or len(args.named_children) != 1):
        raise ValueError("SOURCE_SYNC_REGISTRATION_INVALID")
    if expected_plan is not None and expected_plan.get("change_observation") is not None:
        from .source_sync_change import verify_observer_field
        from .java_region_parser import class_body_token_identity
        if class_body_token_identity("void f() {" + _text(raw, statements[0]) + "}") != (
                class_body_token_identity("void f() {" + sync_registration(owner, expected_plan) + "}")):
            raise ValueError("SOURCE_SYNC_CHANGE_OBSERVER_DRIFT")
        verify_observer_field(raw, nested, expected_plan, producer)
    elif (args.named_children[0].type != "method_reference"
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
        if metadata.get("return_type") != "void" or metadata.get("parameters") != callback_parameter_metadata(expected_plan.get("callback_event", event)):
            raise ValueError("SOURCE_SYNC_CALLBACK_ABI_DRIFT")
        if "value_sources" not in expected_plan:
            raise ValueError("SOURCE_SYNC_VALUE_PLAN_REQUIRED")
        if "value_sources" in expected_plan:
            from .source_platform_member_units import structured_source_sync
            original = structured_source_sync(atom.get("record"), atom.get("record_ref"))
            from .source_sync_change import bind_work
            original, change = bind_work(original, state_section)
            from .source_ui_delivery import remaining_sync_work
            original = remaining_sync_work(original, ui_delivery)
            if expected_plan.get("ui_delivery") != ui_delivery:
                raise ValueError("SOURCE_UI_DELIVERY_SYNC_CONTRACT_DRIFT")
            if change != expected_plan.get("change_observation"):
                raise ValueError("SOURCE_SYNC_CHANGE_TRANSITION_DRIFT")
            if original != expected_plan.get("work") or atom.get("record") != expected_plan.get("atom", {}).get("record"):
                raise ValueError("SOURCE_SYNC_ORIGINAL_WORK_DRIFT")
            if original is None or set(expected_plan["value_sources"]) != set(original["state_names"]):
                raise ValueError("SOURCE_SYNC_VALUE_COVERAGE_DRIFT")
            # Compare Java tokens, ignoring source assembly indentation.
            from .java_region_parser import _parse
            _rows, expected_prelude = sync_value_prelude(expected_plan["value_sources"])
            expected_raw, expected_root = _parse("class MmmSyncPrelude { void f() {" + expected_prelude + "} }")
            expected_body = expected_root.named_children[0].child_by_field_name("body").named_children[0].child_by_field_name("body")
            def tokens(data, node):
                if node.type in {"line_comment", "block_comment"}:
                    return ()
                if node.children:
                    return tuple(item for child in node.children for item in tokens(data, child))
                return ((node.type, _text(data, node)),)
            statements = [n for n in callback.named_children if n.type not in {"line_comment", "block_comment"}]
            if len(statements) < len(expected_body.named_children) or any(
                    tokens(expected_raw, left) != tokens(raw, right)
                    for left, right in zip(expected_body.named_children, statements)):
                raise ValueError("SOURCE_SYNC_VALUE_PRELUDE_DRIFT")
            for name, value in expected_plan["value_sources"].items():
                if value["kind"] == "canonical_state" and value != {
                        **expected_plan["bound_state_reads"][name], "kind": "canonical_state"}:
                    raise ValueError("SOURCE_SYNC_STATE_EXPRESSION_DRIFT")
                if value["kind"] == "source_output":
                    exact = exact_sync_source_output(name, required_readers, source_atoms,
                                                    consumer_ref=atom["atomic_ref"])
                    if exact is None or value != exact:
                        raise ValueError("SOURCE_SYNC_VALUE_PRODUCER_DRIFT: " + name)
                elif value["kind"] not in {"canonical_state", "runtime_producer"}:
                    raise ValueError("SOURCE_SYNC_VALUE_KIND_INVALID: " + name)
                if value["kind"] == "runtime_producer":
                    producer = value["producer"]
                    if producer.get("expression") != value["expression"] or producer.get("source_name") != name:
                        raise ValueError("SOURCE_SYNC_VALUE_PRODUCER_DRIFT")
                    if "source_work_receipt" in producer:
                        from .runtime_source_scheduler import verify_runtime_source_execution_receipt
                        verify_runtime_source_execution_receipt(producer, behavior_id=atom["atomic_ref"], source_name=name)
    from .source_platform_member_units import source_sync_read_contracts
    names = expected_plan["work"]["state_names"] if expected_plan else None
    if expected_plan and any(value.get("scope") == "custom_team"
                             for value in expected_plan["bound_state_reads"].values()):
        names = list(dict.fromkeys([*names, "custom_team_id"]))
    reads = source_sync_read_contracts(atom.get("record"), atom.get("record_ref"), state_contracts,
                                       state_names=names)
    if expected_plan is not None and expected_plan.get("change_observation") is not None:
        from .host_typed_state_access import verified_state_accessor_symbols
        name = expected_plan["change_observation"]["state_name"]
        scope = expected_plan["change_observation"]["scope"]
        observer_reads = source_sync_read_contracts(atom.get("record"), atom.get("record_ref"),
                                                    state_contracts, state_names=[name]) or []
        if not any(row.get("state_owners", {}).get(name) == scope for row in observer_reads):
            raise ValueError("SOURCE_SYNC_CHANGE_STATE_OWNER_DRIFT")
        if not any(row.get("name") == "readState_" + name for row in verified_state_accessor_symbols(observer_reads).values()):
            raise ValueError("SOURCE_SYNC_CHANGE_READER_DRIFT")
    validate_sync_callback_body(_text(raw, callback), {
        "host_state_access": reads or (), "host_source_producer_owner": owner,
        "host_required_source_readers": required_readers,
        "host_sync_value_sources": expected_plan.get("value_sources", {}) if expected_plan else {}})
    return {"callback": expected, "registration": _text(raw, receiver),
            "transfer_structurally_present": True, "runtime_verified": False}


def _sync_evidence_path(project_root, target_path):
    from .construction_coverage import _safe_source_evidence_path
    return _safe_source_evidence_path(project_root, "construction_source_sync", target_path)


def save_sync_evidence(project_root, target_path, source, plans):
    if not plans:
        return
    from .construction_direct_writer import _save_checkpoint
    from .source_storage_evidence import _identity
    _save_checkpoint(_sync_evidence_path(project_root, target_path), _identity(target_path, source),
                     {"plans_json": json.dumps(plans, ensure_ascii=False, sort_keys=True)})


def read_sync_evidence(project_root, target_path, source):
    from .construction_direct_writer import _read_checkpoint
    from .source_storage_evidence import _identity
    result = _read_checkpoint(_sync_evidence_path(project_root, target_path), _identity(target_path, source))
    if set(result) != {"plans_json"}:
        raise ValueError("SOURCE_SYNC_FINAL_EVIDENCE_REQUIRED")
    plans = json.loads(result["plans_json"])
    if not isinstance(plans, dict) or not plans:
        raise ValueError("SOURCE_SYNC_FINAL_EVIDENCE_INVALID")
    return plans
