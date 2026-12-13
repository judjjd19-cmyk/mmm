"""Retain host callback ownership when a real compiler rejects a body."""
from __future__ import annotations

import hashlib
import json

from .host_callback_body import author_callback_body
from .java_region_parser import _text


def _restore_transaction_frame(frame, bindings, behaviors, prerequisite_api):
    """Re-derive the first-pass transaction authority for compiler repair."""
    feature = getattr(bindings, "feature_bindings", {})
    if not feature:
        return
    from .native_inventory_plan import resolve_inventory_bindings
    from .placed_instance_dispatch import resolve_placed_receipts
    from .host_timed_block_operation import materialized_timer_owners

    contracts = frame.get("host_state_access", ())
    identity = frame["host_behavior_contract"]["behavior_id"]
    inventories = resolve_inventory_bindings(feature, behaviors, contracts)
    owners = materialized_timer_owners({
        **getattr(bindings, "target_context", {}),
        "host_verified_prerequisite_api": prerequisite_api,
    })
    placed = resolve_placed_receipts(feature, behaviors, owners, contracts)
    if identity in placed:
        frame["host_placed_instance"] = placed[identity]
    if identity in inventories:
        frame["host_inventory_transaction"] = inventories[identity]


def _prepare_native_repair(api, task, frame, predicate):
    receipts = []
    if not predicate and task["assigned_behavior"].get("runtime_state_writes"):
        from .host_runtime_mutation_catalog import bind_runtime_mutation_catalog
        frame["host_verified_runtime_mutation_candidates"] = bind_runtime_mutation_catalog(
            api, task, frame)
        frame["host_runtime_mutation_receipts"] = receipts
        placed = frame.get("host_placed_instance")
        if placed is not None and (placed["mode"] in {"create", "remove"}
                                   or (placed["mode"] == "after_remove" and placed.get("restore_substrate"))):
            from .host_verified_callback_ops import _callback_parameters
            from .placed_instance_dispatch import native_block_candidates
            runtime_names = {r["name"] for r in frame.get("host_runtime_value_inputs", ())}
            inputs = [(kind, name) for kind, name in _callback_parameters(frame)
                      if name not in runtime_names]
            frame["host_placed_native_candidates"] = native_block_candidates(api, inputs, placed)
    return receipts


def _publish_native_repair(revised, selected, receipts, bindings, predicate):
    if predicate or not selected.get("runtime_state_writes"):
        return
    from .runtime_mutation_author import verify_native_runtime_mutation_coverage
    verify_native_runtime_mutation_coverage(
        "class MmmRepairedCallback {" + revised + "}", [selected], receipts)
    collector = getattr(bindings, "mutation_receipts", None)
    if collector is not None:
        identity = str(selected["behavior_id"])
        collector[:] = [row for row in collector
                        if str(row.get("behavior_id") or "") != identity] + receipts


def repair_callback_body(router, *, raw, node, original, frame, diagnostic,
                         target_path, symbols, behaviors, api_evidence,
                         prerequisite_api, neighbor_signatures, attempt,
                         runtime_state_bindings=(), source_platform_records="[]",
                         owned_runtime_records="[]",
                         runtime_value_producer_plans=None,
                         outer_owner="", source_api_context=None, registry_collection_writes=None):
    """Return an operation-compiled replacement or None for other members."""
    name = _text(raw, node.child_by_field_name("name"))
    selected = None
    for behavior in behaviors:
        suffix = hashlib.sha256(str(behavior["behavior_id"]).encode()).hexdigest()[:20]
        if name in {"handleBehavior" + suffix, "registerBehavior" + suffix}:
            error = ValueError(
                "JAVA_HOST_OWNED_CALLBACK: compiler rejected host dispatch/registration; "
                "do not replace it with an AI-authored stub; " + diagnostic)
            error.failed_source = original
            raise error
        if name == "matchesBehavior" + suffix and (
                "this.__mmmSampleHistory" + suffix in original):
            raise ValueError(
                "JAVA_HOST_OWNED_VALUE_TRANSITION: compiler rejected "
                "host-owned comparison; do not replace it with an AI predicate")
        if name in {"matchesBehavior" + suffix, "applyBehavior" + suffix}:
            selected = behavior
            break
    from .feature_source_work_graph import source_observer_for_method
    observation = source_observer_for_method(behaviors, name) if selected is None else None
    value_producer = observation is not None and name.startswith("produceRuntime")
    if observation is not None:
        selected, observed_source, observer_task_id = observation
        if not value_producer:
            frame["host_observed_source_name"] = observed_source
    elif selected is None:
        import re
        if re.fullmatch(r"(?:observeRuntime|produceRuntime)[a-f0-9]{16}", name):
            # These identities are exclusively host-generated. Missing provenance
            # is a broken recovery contract, not authorization for free-form
            # source rewriting into a false-success boolean.
            raise ValueError("SOURCE_OBSERVER_REPAIR_PROVENANCE_REQUIRED: " + name)
        return None
    predicate = name.startswith(("matchesBehavior", "observeRuntime"))
    frame["host_behavior_contract"] = selected
    parameters = []
    for parameter in node.child_by_field_name("parameters").named_children:
        if parameter.type == "formal_parameter":
            parameters.append((
                _text(raw, parameter.child_by_field_name("type")),
                _text(raw, parameter.child_by_field_name("name")),
            ))
    if value_producer:
        from .source_runtime_values import plan_runtime_value
        from .construction_source_repair import validate_generated_java_source

        callback_params = [{"type": kind, "name": param_name}
                           for kind, param_name in parameters]
        required_type = _text(raw, node.child_by_field_name("type"))
        prior = (runtime_value_producer_plans or {}).get(
            str(selected["behavior_id"]), {}).get(observed_source)
        if not isinstance(prior, dict):
            raise ValueError(
                "SOURCE_RUNTIME_VALUE_REPAIR_ORIGINAL_PLAN_REQUIRED: "
                + observed_source)
        planned = plan_runtime_value(
            router, behavior=selected, source_name=observed_source,
            callback_params=callback_params,
            binding=dict(runtime_state_bindings).get(observed_source),
            source_records=[
                *(json.loads(source_platform_records)
                  if isinstance(source_platform_records, str)
                  else source_platform_records),
                *(json.loads(owned_runtime_records)
                  if isinstance(owned_runtime_records, str)
                  else owned_runtime_records),
            ],
            compiler_diagnostic=diagnostic,
            required_java_type=required_type,
            symbols=symbols, prior_plan=prior, strict_source=True,
            verified_state_access=frame.get("host_state_access") or (),
            allow_source_authoring=True,
        )
        revised = frame["prefix"] + "return " + planned["expression"] + ";" + frame["suffix"]
        if revised == original:
            raise ValueError("SOURCE_RUNTIME_VALUE_REPAIR_NO_PROGRESS")
        validated = validate_generated_java_source(
            revised, frame, frame["prefix"], frame["suffix"])
        # The compiler may require a different, still-inspected getter with
        # the same exact source concept. Publish its new checked plan only
        # after validating this host-owned member, so the final source proof
        # checks the actual repaired expression rather than stale metadata.
        if planned != prior:
            runtime_value_producer_plans[
                str(selected["behavior_id"])][observed_source] = planned
        return validated
    from .host_source_callback_values import callback_repair_inputs, verify_repaired_callback_values
    runtime_inputs = callback_repair_inputs(selected, parameters, raw.decode("utf-8"))
    # Preserve the original authored collection key/type catalogue after a
    # compiler diagnostic. Reconstruct it from host-owned checkpoint state,
    # never from model guessing or an unrelated map name.
    plans = ((runtime_value_producer_plans or {}).get(
        str(selected["behavior_id"])) or {})
    for value in runtime_inputs:
        producer_plan = plans.get(value["observation"]) or {}
        if value["name"].startswith("__mmmRuntimeValue"):
            for field in ("key_types", "item_types", "source_contract"):
                if field in producer_plan:
                    value[field] = producer_plan[field]
    frame["host_runtime_value_inputs"] = runtime_inputs
    if registry_collection_writes and not predicate:
        from .registry_collection_state import projected_writes
        frame["host_projected_state_writes"] = projected_writes(
            registry_collection_writes, selected["behavior_id"], runtime_inputs, plans, prerequisite_api)
    types = [kind for kind, _ in parameters]
    from .construction_file_api_evidence import FileAPIEvidence
    api = FileAPIEvidence(symbols, target_path=target_path, owner="")
    _restore_transaction_frame(frame, runtime_state_bindings, behaviors, prerequisite_api)
    if selected.get("state_reads") or not predicate and selected.get("state_writes"):
        from .host_callback_state_context import bind_callback_state_context
        bind_callback_state_context(frame, api)
    intent = selected.get("trigger") if predicate else selected.get("effects")
    runtime_names = {*selected.get("runtime_state_reads", ()), *selected.get("runtime_state_writes", ())}
    task = {
        "target_path": target_path, "diagnostic": diagnostic,
        "previous_implementation": original, "response_source_frame": frame,
        "assigned_behavior": selected,
        "current_unit_purpose": intent,
        "member_role": "test_callback_condition" if predicate else "implement_callback_effects",
        "verified_event_callback": {
            # These are the actual parsed helper inputs. No new listener or
            # external callback ABI is inferred during compiler repair.
            "parameters": types,
            "return_type": _text(raw, node.child_by_field_name("type")),
        },
        "callback_input_api": api.callback_member_records(
            types, intent=intent or "", predicate=predicate),
        "bound_runtime_values": runtime_inputs,
        "declared_member_api": [{"signature": s} for s in neighbor_signatures],
        "inspected_target_api": api_evidence,
        "materialized_prerequisite_api": list(prerequisite_api),
        "runtime_state_observations": {k: v for k, v in dict(runtime_state_bindings).items()
                                       if k in runtime_names},
    }
    if observation is not None:
        task["declaration_metadata"] = {"parameters": [
            {"type": kind, "name": param_name} for kind, param_name in parameters]}
        task["observed_source_name"] = observed_source
        task["current_unit_purpose"] = "Observe exactly " + observed_source
        task["source_owned_work"] = {
            "schema": "mmm/member-source-work-v1",
            "behavior_id": selected["behavior_id"],
            "source_tasks": [{
                "task_id": observer_task_id, "kind": "runtime_producer",
                "name": observed_source, "status": "pending",
            }],
            "require_real_observer_and_registration": True,
        }
    messages = [{"role": "user", "content": json.dumps(task)}]
    if predicate and runtime_inputs:
        frame["host_callback_api"] = api
    revised_receipts = _prepare_native_repair(api, task, frame, predicate)
    from .host_typed_member_author import HostTypedMemberCompiler, parsed_member_inventory
    from .host_typed_callback import CallbackTypedBackend
    from .java_region_parser import _name
    declarations, headers = parsed_member_inventory(raw.decode("utf-8"))
    compiler = HostTypedMemberCompiler(symbols, outer_owner=outer_owner, target_path=target_path,
        prerequisites=prerequisite_api, state_contracts=frame.get("host_state_access", ()),
        authoring_contract=(source_api_context or {}).get("authoring_contract", {}))
    typed_backend = CallbackTypedBackend(compiler, owner=_name(node.parent.parent, raw),
                                         declarations=declarations, class_headers=headers)
    revised = author_callback_body(router, messages,
                                   data_name=f"repair_callback_{attempt}_{name}",
                                   frame=frame, predicate=predicate, effect_receipt=not predicate,
                                   rejected_compiler_member=original,
                                   compiler_diagnostic=diagnostic, typed_backend=typed_backend)
    if revised == original:
        raise ValueError("JAVA_HOST_REPAIR_NO_MEMBER_PROGRESS")
    if runtime_inputs:
        updated = (raw[:node.start_byte] + revised.encode("utf-8") + raw[node.end_byte:]).decode("utf-8")
        verify_repaired_callback_values(selected, runtime_inputs, updated)
    _publish_native_repair(revised, selected, revised_receipts, runtime_state_bindings, predicate)
    return revised
