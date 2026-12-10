"""Producer-first preflight for source-owned Java behavior authoring.

The selected callback fixes the real input ABI. Before any consumer Java
declaration is authored, collect ALL missing reads as explicit source work,
bind original ownership, then execute the existing checked producer backends.
A model's name, schema or success claim cannot stand in for a producer.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from copy import deepcopy
from typing import Any


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=False, sort_keys=True, default=str,
        separators=(",", ":"),
    ).encode("utf-8")).hexdigest()


def _preflight_input_digest(graph: Mapping[str, Any]) -> str:
    """Immutable request/receiver identity, independent of execution status."""
    return _digest({
        **{key: value for key, value in graph.items()
           if key not in {"input_sha256", "jobs", "derived_clock_jobs"}},
        "jobs": [
            {key: value for key, value in row.items()
             if key not in {
                 "status", "java_type", "expression_sha256", "provenance",
                 "blocking_reason", "plan_sha256",
             }} | {"status": "pending"}
            for row in graph["jobs"]
        ],
    })


def _checkpoint_snapshot(path, identity, graph, plans, resolved, derived):
    """Persist each committed planning step atomically, including blocked work."""
    if not path:
        return
    from pathlib import Path
    from .construction_direct_writer import _save_checkpoint
    payload = {
        "schema": "mmm/source-producer-progress-v1",
        "graph": graph,
        "plans": plans,
        "available_reads": resolved,
        "derived_clock_plans": derived,
        "runtime_verified": False,
    }
    _save_checkpoint(Path(path), identity, {
        "snapshot_json": json.dumps(
            payload, ensure_ascii=False, sort_keys=True, default=str),
    })


def _checkpoint_replay(path, identity, expected_graph):
    if not path:
        return {}
    from pathlib import Path
    from .construction_direct_writer import _read_checkpoint
    # A partial cache is never authoritative. Corruption, a torn prior run,
    # or an old format must force fresh authoring, not infinite replay of a
    # broken checkpoint. Only complete receipts verified by the live source
    # planner can be reused.
    try:
        saved = _read_checkpoint(Path(path), identity)
    except (ValueError, OSError):
        return {}
    if not saved or set(saved) != {"snapshot_json"}:
        return {}
    try:
        payload = json.loads(saved["snapshot_json"])
    except (TypeError, ValueError):
        return {}
    if (not isinstance(payload, Mapping)
            or payload.get("schema") != "mmm/source-producer-progress-v1"
            or payload.get("runtime_verified") is not False
            or not isinstance(payload.get("graph"), Mapping)):
        return {}
    try:
        saved_digest = _preflight_input_digest(payload["graph"])
    except (KeyError, TypeError, ValueError):
        return {}
    if payload["graph"].get("input_sha256") != saved_digest:
        return {}
    if saved_digest == expected_graph["input_sha256"]:
        return payload
    # A changed independent job is not a reason to discard all source
    # receipts. Only reuse exact producer input identities, including its
    # owner policy, callback, binding, records and inspected API catalogue.
    current = {row["producer_task_id"]: row for row in expected_graph["jobs"]}
    matches = [
        row for row in payload["graph"]["jobs"]
        if isinstance(row, Mapping) and row.get("producer_input_sha256")
        and current.get(row.get("producer_task_id"), {}).get("producer_input_sha256")
            == row["producer_input_sha256"]
    ]
    owners = {(row["consumer_behavior_id"], row["source_name"]) for row in matches}
    reused_ids = {row["producer_task_id"] for row in matches}
    plans = payload.get("plans") or {}
    if not isinstance(plans, Mapping):
        return {}
    selected_plans = {owner: {name: plan for name, plan in rows.items() if (owner, name) in owners}
                      for owner, rows in plans.items() if isinstance(rows, Mapping)}
    clocks = [row for row in payload["graph"].get("derived_clock_jobs", ())
              if isinstance(row, Mapping) and row.get("depends_on")
              and set(row["depends_on"]) <= reused_ids]
    clock_owners = {row["consumer_behavior_id"] for row in clocks}
    return {**payload, "plans": selected_plans,
            "graph": {**payload["graph"], "jobs": matches, "derived_clock_jobs": clocks},
            "derived_clock_plans": {owner: plan for owner, plan in
                (payload.get("derived_clock_plans") or {}).items() if owner in clock_owners}}


def _preflight_record_owner(
    behavior: Mapping[str, Any], name: str, binding: Mapping | None,
    source_records: Sequence[Mapping],
) -> Mapping | None:
    """Classify canonical data with the SAME source evidence as its compiler.

    The normal creative-data resolver requires an original quoted policy to
    admit newly *authored* design data. Existing approved typed values are
    different: the compiler can already reuse an exact, checksum-bound value
    even when the behavior has no quote. The DAG must bind that exact record
    before the producer runs, rather than discovering the owner after the fact.
    A native/writable/live value can never acquire static ownership here.
    """
    from .construction_behavior_state import _runtime_owned_state_reference
    from .runtime_source_authority import (
        original_source_mutates_named_value,
        resolve_owned_design_data_resource,
    )
    from .source_runtime_values import (
        _preexisting_source_value, requires_live_observer_binding,
    )

    if (name not in (behavior.get("runtime_state_writes") or ())
            and not _runtime_owned_state_reference(name)
            and not requires_live_observer_binding(binding)
            and not original_source_mutates_named_value(behavior, name)):
        canonical = _preexisting_source_value(
            behavior, name, source_records, None, strict_provenance=True,
        )
        if canonical is not None:
            ref = canonical["source_record_ref"]
            matches = [
                item for item in source_records
                if isinstance(item, Mapping) and item.get("record_ref") == ref
                and isinstance(item.get("record"), Mapping)
            ]
            if len(matches) != 1:
                raise ValueError("SOURCE_PREFLIGHT_CANONICAL_RECORD_OWNER_AMBIGUOUS")
            return matches[0]
    return resolve_owned_design_data_resource(
        behavior, name, binding, source_records,
    )


def _producer_identity(job):
    view = job.get("owned_data_view")
    refs = job.get("owned_data_resource_refs") or []
    if isinstance(view, str) and view and len(refs) == 1:
        return (job["original_requirement_id"], "record-view:" + refs[0] + ":" + view)
    return (job["original_requirement_id"], job["source_name"])


def _verify_producer_resource_owner(job: Mapping[str, Any], plan: Mapping[str, Any]) -> None:
    """Match the actual source receipt to the approved per-producer owner.

    A checked Java expression or design-value digest says nothing about which
    original worksheet record authorized it. This is a separate immutable
    ownership edge, checked during authoring AND compiler candidate replay.
    """
    declared = job.get("owned_data_resource_refs") or []
    if not isinstance(declared, list) or any(
            not isinstance(ref, str) or not ref for ref in declared):
        raise ValueError("SOURCE_PREFLIGHT_APPROVED_OWNER_INVALID")
    provenance = plan.get("provenance")
    if provenance == "bound_canonical_source_value_unverified":
        if len(declared) != 1 or plan.get("source_record_ref") != declared[0]:
            raise ValueError("SOURCE_PREFLIGHT_PRODUCER_OWNER_DRIFT")
    elif provenance == "host_authored_design_data_unverified":
        fact = plan.get("design_source_receipt")
        if (isinstance(fact, Mapping)
                and fact.get("schema") == "mmm/host-authored-design-data-v1"):
            if fact.get("source_requirement_id") != job.get("original_requirement_id"):
                raise ValueError("SOURCE_PREFLIGHT_DESIGN_OWNER_DRIFT")
            refs = fact.get("owned_source_refs")
            if (not isinstance(refs, list)
                    or not set(declared).issubset(set(refs))
                    or any(not isinstance(ref, str) or not ref for ref in refs)):
                raise ValueError("SOURCE_PREFLIGHT_PRODUCER_OWNER_DRIFT")


def preflight_source_runtime_producers(
    router: Any, *,
    behaviors: Sequence[Mapping[str, Any]],
    selected_events: Mapping[str, Mapping[str, Any]],
    symbols: Mapping[str, Any],
    runtime_bindings: Mapping[str, Any],
    source_records: Sequence[Mapping[str, Any]],
    verified_state_access: Sequence[Mapping[str, Any]],
    inspected_planner: Any,
    source_work_graph: Mapping[str, Any],
    incremental_state: dict[str, Any],
    materialized_prerequisite_api: Sequence[Mapping[str, Any]] = (),
    checkpoint_path: str = "",
    checkpoint_identity: str = "",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Execute all source producers before declaring their Java consumers.

    Checkpoint/debug state contains the full original producer/consumer graph
    even on a blocked node. A successful *plan* is explicitly not proof of
    compiled Java or runtime effects; those remain owned by the final verifier.
    """
    from .feature_source_work_graph import (
        require_selected_callback_runtime_producers,
        require_runtime_observers,
    )
    from .first_pass_java_declarations import callback_parameter_metadata
    from .host_source_callback_values import partition_callback_runtime_reads
    from .runtime_source_graph import RuntimeSourceWorkRequired
    from .source_runtime_values import plan_runtime_value, runtime_value_method

    if not isinstance(incremental_state, dict):
        raise ValueError("SOURCE_PREFLIGHT_STATE_OWNER_REQUIRED")
    if not isinstance(source_work_graph, Mapping):
        raise ValueError("SOURCE_PREFLIGHT_SOURCE_WORK_GRAPH_REQUIRED")
    if not isinstance(runtime_bindings, Mapping):
        raise ValueError("SOURCE_PREFLIGHT_BINDINGS_REQUIRED")
    amended = deepcopy(dict(source_work_graph))
    jobs: list[dict[str, Any]] = []
    plans: dict[str, dict[str, Any]] = {}
    resolved: dict[str, list[str]] = {}
    resource_names: dict[tuple[str, str], dict[str, str | None]] = {}
    rows_by_id: dict[str, Mapping] = {}
    callbacks: dict[str, list[Mapping]] = {}
    derived_clock_plans: dict[str, dict[str, Any]] = {}

    # Complete the graph FIRST. No 9B call may start before a consumer can
    # point to a specific producer obligation and original source owner.
    for behavior in behaviors:
        behavior_id = str(behavior.get("behavior_id") or "")
        if not behavior_id or behavior_id in rows_by_id:
            raise ValueError("SOURCE_PREFLIGHT_BEHAVIOR_ID_INVALID")
        rows_by_id[behavior_id] = behavior
        plans[behavior_id] = {}
        event = selected_events.get(behavior_id)
        if event is None:
            if behavior.get("runtime_state_reads"):
                raise ValueError(
                    "SOURCE_PREFLIGHT_CONSUMER_CALLBACK_MISSING: " + behavior_id
                )
            resolved[behavior_id] = []
            continue
        params = callback_parameter_metadata(event)
        callbacks[behavior_id] = params
        if not behavior.get("runtime_state_reads"):
            resolved[behavior_id] = []
            continue
        available, missing = partition_callback_runtime_reads(
            inspected_planner, event, behavior, params, runtime_bindings,
        )
        resolved[behavior_id] = list(available)
        if available:
            from .feature_source_work_graph import bind_available_callback_inputs
            amended = bind_available_callback_inputs(
                amended, behavior_id, available, event_id=event["event_id"])
        if not missing:
            continue
        amended = require_selected_callback_runtime_producers(
            amended, behavior_id, missing,
        )
        expected = require_runtime_observers(
            amended, behavior, [
                {"name": name, "reason": "no_inspected_semantic_source"}
                for name in missing
            ],
        )
        if set(slot["source_name"] for slot in expected) != set(missing):
            raise ValueError("SOURCE_PREFLIGHT_OBLIGATION_COVERAGE_DRIFT")
        hook = next((
            item for item in amended["tasks"]
            if item.get("kind") == "occurrence_hook"
            and item.get("behavior_id") == behavior_id
        ), None)
        if hook is None:
            raise ValueError("SOURCE_PREFLIGHT_OCCURRENCE_OWNER_REQUIRED")
        for slot in expected:
            name = slot["source_name"]
            binding = runtime_bindings.get(name)
            if binding is not None and not isinstance(binding, Mapping):
                raise ValueError("SOURCE_PREFLIGHT_RUNTIME_BINDING_INVALID")
            owner = str(behavior.get("requirement_id") or "")
            owned = _preflight_record_owner(
                behavior, name, binding, source_records,
            )
            source_ref = ([owned["record_ref"]] if owned is not None else [])
            readonly = owned is not None
            from .runtime_data_record_views import data_record_view
            view = data_record_view(name, owned["record"], owned["record_ref"]) if readonly else None
            if readonly:
                key = (owner, source_ref[0])
                previous = resource_names.setdefault(key, {})
                # Distinct, independently proven projections may share one
                # resource. Unknown synonyms still cannot acquire authority.
                for prior_name, prior_view in previous.items():
                    if prior_name != name and (prior_view is None or view is None):
                        raise ValueError(
                            "SOURCE_PREFLIGHT_CANONICAL_NAME_CONFLICT: "
                            + prior_name + " != " + name
                        )
                previous[name] = view
            producer_id = str(slot["task_id"])
            if any(job["producer_task_id"] == producer_id for job in jobs):
                raise ValueError("SOURCE_PREFLIGHT_DUPLICATE_PRODUCER_ID")
            jobs.append({
                "producer_task_id": producer_id,
                "consumer_behavior_id": behavior_id,
                "consumer_method": runtime_value_method(behavior_id, name),
                "source_name": name,
                "original_requirement_id": owner,
                "original_source_quote": behavior.get("source_quote"),
                "event_id": event.get("event_id"),
                "callback_parameters": deepcopy(params),
                "callback_inputs": deepcopy(event.get("inputs") or (event.get("action") or {}).get("inputs") or []),
                "selected_hook_task_id": hook["task_id"],
                "owned_data_resource_refs": source_ref,
                **({"owned_data_view": view} if view is not None else {}),
                "source_class": (
                    "owned_readonly_design_data" if readonly
                    else "checked_live_or_state_source"
                ),
                "binding": deepcopy(dict(binding)) if binding else None,
                "depends_on": [hook["task_id"]],
                "status": "pending",
                "runtime_verified": False,
            })

    graph = {
        "schema": "mmm/source-producer-preflight-v1",
        "jobs": jobs,
        "derived_clock_jobs": [],
        "consumer_edges": [{
            "producer_task_id": row["producer_task_id"],
            "consumer_behavior_id": row["consumer_behavior_id"],
            "consumer_method": row["consumer_method"],
        } for row in jobs],
        "selected_event_ids": {
            owner: selected_events[owner].get("event_id")
            for owner in rows_by_id if owner in selected_events
        },
        "original_source_sha256": _digest([
            {
                "behavior_id": owner,
                "requirement_id": behavior.get("requirement_id"),
                "source_quote": behavior.get("source_quote"),
                "trigger": behavior.get("trigger"),
                "intent": behavior.get("intent"),
                "effects": behavior.get("effects"),
                "runtime_state_reads": behavior.get("runtime_state_reads"),
                "runtime_state_writes": behavior.get("runtime_state_writes"),
            }
            for owner, behavior in rows_by_id.items()
        ]),
        "runtime_bindings_sha256": _digest(runtime_bindings),
        "source_records_sha256": _digest(source_records),
        # Saved inspected getter evidence is only reusable against this exact
        # symbol catalogue, not just the same feature and callback label.
        "symbols_sha256": _digest(symbols),
        "verified_state_access_sha256": _digest(verified_state_access),
        "materialized_prerequisite_api_sha256": _digest(
            materialized_prerequisite_api),
        "runtime_verified": False,
    }
    for job in jobs:
        owner = job["original_requirement_id"]
        # Include same-owner siblings because periodic/design policies may
        # be shared by an action whose own trigger does not mention them.
        job["producer_input_sha256"] = _digest({
            "job": job,
            "owner_behaviors": [row for row in rows_by_id.values()
                                if str(row.get("requirement_id") or "") == owner],
            "owner_records": [row for row in source_records
                              if isinstance(row, Mapping)
                              and isinstance(row.get("record"), Mapping)
                              and row["record"].get("source_requirement_id") in {None, owner}],
            "symbols_sha256": graph["symbols_sha256"],
            "verified_state_access_sha256": graph["verified_state_access_sha256"],
            "materialized_prerequisite_api_sha256": graph["materialized_prerequisite_api_sha256"],
        })
    graph["input_sha256"] = _preflight_input_digest(graph)
    prior = _checkpoint_replay(
        checkpoint_path, checkpoint_identity, graph,
    ) if checkpoint_path and checkpoint_identity else {}
    if bool(checkpoint_path) != bool(checkpoint_identity):
        raise ValueError("SOURCE_PREFLIGHT_CHECKPOINT_IDENTITY_REQUIRED")
    prior_plans = prior.get("plans") or {}
    if not isinstance(prior_plans, Mapping):
        prior_plans = {}
    saved_jobs = {row["producer_task_id"]: row
                  for row in (prior.get("graph") or {}).get("jobs", ())
                  if isinstance(row, Mapping) and isinstance(row.get("producer_task_id"), str)}
    # Derived dependencies have their own durable receipt. An interrupted
    # later producer must not force re-inspection of an already selected clock.
    prior_clock_plans = prior.get("derived_clock_plans") or {}
    prior_clock_jobs = (prior.get("graph") or {}).get("derived_clock_jobs") or []
    if not isinstance(prior_clock_plans, Mapping) or not isinstance(prior_clock_jobs, list):
        prior_clock_plans, prior_clock_jobs = {}, []
    incremental_state["runtime_producer_preflight"] = deepcopy(graph)
    types_by_source: dict[tuple[str, str], str] = {}
    readonly_values: dict[tuple[str, str], str] = {}
    shared_origins: dict[tuple[str, str], str] = {}
    shared_plans: dict[tuple[str, str], dict] = {}
    def persist():
        incremental_state["runtime_producer_preflight"] = deepcopy(graph)
        _checkpoint_snapshot(
            checkpoint_path, checkpoint_identity, graph,
            plans, resolved, derived_clock_plans,
        )
    blocked_sources = []
    producer_errors = []
    # A UI action is a reader of an existing feature value when both name
    # the same requirement and observation. Plan the feature source first.
    for job in sorted(jobs, key=lambda row: selected_events[
        row["consumer_behavior_id"]
    ].get("provenance") in {"host_source_ui_action", "host_typed_ui_action"}):
        owner = job["consumer_behavior_id"]
        behavior = dict(rows_by_id[owner])
        # A source policy is owned by the original feature; a UI consumer
        # merely samples it through its own inspected event receiver.
        behavior["_source_policy_behaviors"] = [
            candidate for candidate_id, candidate in rows_by_id.items()
            if candidate_id != owner
            and candidate.get("requirement_id") == behavior.get("requirement_id")
            and selected_events.get(candidate_id, {}).get("provenance")
                not in {"host_source_ui_action", "host_typed_ui_action"}
        ]
        event = selected_events[owner]
        if event.get("provenance") == "host_source_ui_action":
            behavior["_source_ui_inputs"] = event.get("inputs", ())
        elif event.get("provenance") == "host_typed_ui_action":
            behavior["_source_ui_inputs"] = (event.get("action") or {}).get("inputs", ())
        name = job["source_name"]
        try:
            identity = _producer_identity(job)
            saved_plan = (
                prior_plans.get(owner, {}).get(name)
                if isinstance(prior_plans.get(owner), Mapping) else None
            )
            # Only a complete, host-verifiable source DAG receipt is safe to
            # reuse; bare model claims and old Java expressions are reauthored.
            saved_job = saved_jobs.get(job["producer_task_id"], {})
            if (identity in shared_plans
                    or not isinstance(saved_plan, Mapping)
                    or not isinstance(saved_plan.get("source_work_receipt"), Mapping)
                    or saved_job.get("status") != "expression_authored_unverified"
                    or saved_job.get("plan_sha256") != _digest(saved_plan)
                    or saved_job.get("java_type") != saved_plan.get("java_type")
                    or saved_job.get("expression_sha256") != _digest(saved_plan.get("expression"))):
                saved_plan = None
            plan = plan_runtime_value(
                router, behavior=behavior, source_name=name,
                callback_params=callbacks[owner],
                binding=runtime_bindings.get(name),
                source_records=source_records, symbols=symbols,
                materialized_prerequisite_api=materialized_prerequisite_api,
                required_java_type=types_by_source.get(identity),
                strict_source=True, verified_state_access=verified_state_access,
                inspected_planner=inspected_planner,
                prior_plan=saved_plan,
                allow_source_authoring=True,
                shared_plan=shared_plans.get(identity),
            )
            if (not isinstance(plan, Mapping)
                    or not isinstance(plan.get("expression"), str)
                    or not plan["expression"].strip()
                    or not isinstance(plan.get("java_type"), str)
                    or not plan["java_type"].strip()):
                raise ValueError(
                    "SOURCE_PREFLIGHT_MATERIALIZED_EXPRESSION_OR_ABI_REQUIRED"
                )
            _verify_producer_resource_owner(job, plan)
            existing_type = types_by_source.get(identity, plan["java_type"])
            if existing_type != plan["java_type"]:
                raise ValueError(
                    "SOURCE_PREFLIGHT_SHARED_SOURCE_ABI_CONFLICT: " + name
                )
            # Design ownership is permission to create content, not proof
            # that an inspected getter does not exist. The actual validated
            # source provenance takes precedence when classifying its result.
            provenance = plan.get("provenance")
            is_design = provenance in {
                "host_authored_design_data_unverified",
                "bound_canonical_source_value_unverified",
            }
            origin = "design" if is_design else "inspected"
            previous_origin = shared_origins.get(identity, origin)
            if previous_origin != origin:
                raise ValueError(
                    "SOURCE_PREFLIGHT_SHARED_SOURCE_ORIGIN_CONFLICT: " + name
                )
            if job["source_class"] == "owned_readonly_design_data" and is_design:
                receipt = plan.get("design_source_receipt")
                digest = (receipt.get("source_value_sha256")
                          if isinstance(receipt, Mapping) else None)
                if not isinstance(digest, str) or not digest:
                    if provenance != "bound_canonical_source_value_unverified":
                        raise ValueError("SOURCE_PREFLIGHT_DESIGN_DATA_RECEIPT_REQUIRED")
                    digest = _digest([
                        plan.get("expression"), plan.get("source_record_ref"),
                    ])
                prev_value = readonly_values.get(identity, digest)
                if prev_value != digest:
                    raise ValueError(
                        "SOURCE_PREFLIGHT_SHARED_SOURCE_VALUE_CONFLICT: " + name
                    )
                readonly_values[identity] = digest
            types_by_source[identity] = plan["java_type"]
            shared_origins[identity] = origin
        except RuntimeSourceWorkRequired as exc:
            job["status"] = "blocked"
            job["blocking_reason"] = (
                exc.graph.get("blocking_reason") or "producer_not_materialized"
            )
            persist()
            pending = incremental_state.setdefault(
                "pending_runtime_source_work", {},
            )
            pending[job["producer_task_id"]] = deepcopy(exc.graph)
            # A missing source on this independent producer is not evidence
            # that other producer jobs are invalid. Keep collecting exact
            # failures and checkpoint successful siblings before failing the
            # preflight transaction. Consumers are still not emitted until
            # every required producer has a valid result.
            blocked_sources.append((job["producer_task_id"], exc))
            continue
        except (ValueError, RuntimeError) as exc:
            job["status"] = "blocked"
            job["blocking_reason"] = (
                type(exc).__name__ + ": " + str(exc)[:600]
            )
            producer_errors.append((job["producer_task_id"], exc))
            persist()
            continue
        plans[owner][name] = dict(plan)
        from .runtime_shared_level_source import is_shareable_level_source
        if ("design_source_receipt" in plan or "clock_registry_projection" in plan
                or is_shareable_level_source(plan)):
            shared_plans.setdefault(identity, {
                **plan,
                "policy_behavior": {key: behavior.get(key) for key in (
                    "requirement_id", "source_quote", "trigger", "intent", "effects")},
            })
        job["status"] = "expression_authored_unverified"
        job["java_type"] = plan["java_type"]
        job["expression_sha256"] = _digest(plan["expression"])
        job["plan_sha256"] = _digest(plan)
        job["provenance"] = plan.get("provenance")
        # Commit the completed source even if its subsequent dependent clock
        # cannot be found. Never repeat already verified inference after a
        # restart solely because a downstream producer was unavailable.
        persist()
        # A cyclic policy is a new static datum; it must have a separate,
        # actually inspected changing game-clock producer before its consumer.
        from .host_clock_schedule import CLOCK_SCHEDULE_CONTRACT
        if plan.get("source_contract") == CLOCK_SCHEDULE_CONTRACT:
            from .runtime_source_graph import (
                RuntimeSourceWorkRequired, pending_runtime_source_work,
            )
            from .runtime_registry_projection import resolve_inspected_clock
            from .source_runtime_values import runtime_value_method
            params = callbacks[owner]
            clock_name = "__mmmSampledClock"
            # All policies sharing a clock must retain their own dependency
            # edge. The first policy materializes it; later ones reuse that
            # exact checked producer, rather than re-inspecting or dropping
            # the additional consumers.
            if owner in derived_clock_plans:
                clock_job = next(row for row in graph["derived_clock_jobs"]
                                 if row["consumer_behavior_id"] == owner)
                clock_job["depends_on"].append(job["producer_task_id"])
                persist()
                continue
            failed_clock = next((row for row in graph["derived_clock_jobs"]
                                 if row.get("consumer_behavior_id") == owner
                                 and row.get("status") == "blocked"), None)
            if failed_clock is not None:
                if job["producer_task_id"] not in failed_clock["depends_on"]:
                    failed_clock["depends_on"].append(job["producer_task_id"])
                persist()
                continue
            saved_clock = prior_clock_plans.get(owner)
            saved_job = next((
                item for item in prior_clock_jobs
                if isinstance(item, Mapping)
                and item.get("consumer_behavior_id") == owner
                and item.get("source_name") == clock_name
                and job["producer_task_id"] in (item.get("depends_on") or ())
                and item.get("status") == "expression_authored_unverified"
                and item.get("runtime_verified") is False
            ), None)
            if (isinstance(saved_clock, Mapping) and saved_job is not None
                    and saved_clock.get("name") == runtime_value_method(owner, clock_name)
                    and saved_clock.get("source_name") == clock_name
                    and saved_clock.get("java_type") == "long"
                    and isinstance(saved_clock.get("expression"), str)
                    and bool(saved_clock["expression"].strip())
                    and saved_clock.get("runtime_verified") is False
                    and saved_job.get("expression_sha256")
                        == _digest(saved_clock["expression"])
                    and saved_job.get("plan_sha256") == _digest(saved_clock)):
                clock_plan = dict(saved_clock)
                clock_job = {**saved_job, "depends_on": [job["producer_task_id"]]}
            else:
                clock = resolve_inspected_clock(params, symbols, inspected_planner)
                if clock is None:
                    waiting = pending_runtime_source_work(
                        behavior, "game_time", required_java_type="long",
                        binding=None, inspected_callback=params,
                        source_record_refs=[],
                    )
                    clock_job = {
                        "producer_task_id": waiting["tasks"][1]["id"],
                        "consumer_behavior_id": owner,
                        "source_name": "game_time",
                        "depends_on": [job["producer_task_id"]],
                        "status": "blocked",
                        "runtime_verified": False,
                    }
                    existing = next((row for row in graph["derived_clock_jobs"]
                                     if row["producer_task_id"] == clock_job["producer_task_id"]), None)
                    if existing is None:
                        graph["derived_clock_jobs"].append(clock_job)
                        blocked_sources.append((clock_job["producer_task_id"],
                                                RuntimeSourceWorkRequired(waiting)))
                    elif job["producer_task_id"] not in existing["depends_on"]:
                        existing["depends_on"].append(job["producer_task_id"])
                    persist()
                    incremental_state.setdefault("pending_runtime_source_work", {})[
                        clock_job["producer_task_id"]] = waiting
                    continue
                clock_plan = {
                    **clock,
                    "name": runtime_value_method(owner, clock_name),
                    "source_name": clock_name,
                    "runtime_verified": False,
                }
                clock_job = {
                    "producer_task_id": "inspected-clock:" + _digest([
                        owner, clock.get("source_symbol_refs",
                                         clock.get("source_symbol_ref")),
                    ])[:20],
                    "consumer_behavior_id": owner,
                    "source_name": clock_name,
                    "depends_on": [job["producer_task_id"]],
                    "expression_sha256": _digest(clock_plan["expression"]),
                    "plan_sha256": _digest(clock_plan),
                    "status": "expression_authored_unverified",
                    "runtime_verified": False,
                }
            previous = derived_clock_plans.get(owner)
            if previous is not None and previous != clock_plan:
                raise ValueError("SOURCE_PREFLIGHT_CLOCK_ABI_CONFLICT")
            if previous is None:
                derived_clock_plans[owner] = clock_plan
                graph["derived_clock_jobs"].append(clock_job)
        persist()
    if producer_errors:
        incremental_state["runtime_producer_errors"] = {
            task_id: type(error).__name__ + ": " + str(error)
            for task_id, error in producer_errors
        }
        raise producer_errors[0][1]
    if blocked_sources:
        first_id, first_error = blocked_sources[0]
        raise RuntimeSourceWorkRequired({
            **first_error.graph, "producer_preflight": deepcopy(graph),
            "blocked_producer_task_ids": [task_id for task_id, _ in blocked_sources],
            "blocked_producer_work": {task_id: deepcopy(error.graph)
                                      for task_id, error in blocked_sources},
        }) from first_error
    return amended, {
        "schema": graph["schema"],
        "graph": deepcopy(graph),
        "plans": plans,
        "available_reads": resolved,
        "derived_clock_plans": derived_clock_plans,
        "runtime_verified": False,
    }


def require_preflight_source(
    preflight: Mapping[str, Any] | None,
    behavior_id: str, source_name: str,
) -> dict[str, Any]:
    if not isinstance(preflight, Mapping):
        raise ValueError("SOURCE_PREFLIGHT_REQUIRED")
    row = preflight.get("plans", {}).get(behavior_id, {}).get(source_name)
    if (not isinstance(row, Mapping)
            or not row.get("expression") or not row.get("java_type")):
        raise ValueError(
            "SOURCE_PREFLIGHT_CONSUMER_WITHOUT_PRODUCER: "
            + behavior_id + "." + source_name
        )
    return dict(row)


def verify_producer_preflight(
    graph: Mapping[str, Any], plans: Mapping[str, Mapping[str, Mapping]],
    *, derived_plans: Mapping[str, Mapping] | None = None,
) -> None:
    """Replay-only check that each consumed producer came from this input DAG.

    The final Java/source-wire verifier is independent and still mandatory.
    This check prevents a saved compiler candidate from silently omitting or
    replacing a source plan after its preflight has been accepted.
    """
    if (not isinstance(graph, Mapping)
            or graph.get("schema") != "mmm/source-producer-preflight-v1"
            or graph.get("runtime_verified") is not False
            or not isinstance(graph.get("jobs"), list)
            or not isinstance(graph.get("consumer_edges"), list)
            or not isinstance(graph.get("input_sha256"), str)):
        raise ValueError("SOURCE_PREFLIGHT_RECEIPT_INVALID")
    expected = {
        (row["producer_task_id"], row["consumer_behavior_id"],
         row["consumer_method"])
        for row in graph["jobs"]
    }
    actual = {
        (row.get("producer_task_id"), row.get("consumer_behavior_id"),
         row.get("consumer_method"))
        for row in graph["consumer_edges"]
        if isinstance(row, Mapping)
    }
    if (expected != actual or len(expected) != len(graph["jobs"])
            or len(actual) != len(graph["consumer_edges"])):
        raise ValueError("SOURCE_PREFLIGHT_CONSUMER_EDGE_DRIFT")
    if graph["input_sha256"] != _preflight_input_digest(graph):
        raise ValueError("SOURCE_PREFLIGHT_SOURCE_IDENTITY_DRIFT")
    shared_types = {}
    shared_design_values = {}
    shared_origins = {}
    required_clock_parents = {}
    expected_values = {(row["consumer_behavior_id"], row["source_name"])
                       for row in graph["jobs"]}
    if (not isinstance(plans, Mapping)
            or any(not isinstance(row, Mapping) for row in plans.values())
            or {(owner, name) for owner, rows in plans.items() for name in rows}
               != expected_values
            or len(expected_values) != len(graph["jobs"])):
        raise ValueError("SOURCE_PREFLIGHT_PRODUCER_PLAN_DRIFT: PRODUCER_PLAN_COVERAGE_DRIFT")
    for job in graph["jobs"]:
        if (job.get("status") != "expression_authored_unverified"
                or job.get("runtime_verified") is not False):
            raise ValueError("SOURCE_PREFLIGHT_UNFINISHED_PRODUCER")
        plan = plans.get(job["consumer_behavior_id"], {}).get(
            job["source_name"]
        )
        if (not isinstance(plan, Mapping)
                or not isinstance(plan.get("expression"), str)
                or job.get("expression_sha256") != _digest(plan["expression"])
                or job.get("java_type") != plan.get("java_type")
                or job.get("provenance") != plan.get("provenance")):
            raise ValueError("SOURCE_PREFLIGHT_PRODUCER_PLAN_DRIFT")
        _verify_producer_resource_owner(job, plan)
        if job.get("plan_sha256") != _digest(plan):
            raise ValueError("SOURCE_PREFLIGHT_PRODUCER_PLAN_DRIFT")
        identity = _producer_identity(job)
        abi = shared_types.setdefault(identity, plan["java_type"])
        if abi != plan["java_type"]:
            raise ValueError("SOURCE_PREFLIGHT_SHARED_SOURCE_ABI_CONFLICT")
        is_design = plan.get("provenance") in {
            "host_authored_design_data_unverified",
            "bound_canonical_source_value_unverified",
        }
        origin = "design" if is_design else "inspected"
        prior_origin = shared_origins.setdefault(identity, origin)
        if prior_origin != origin:
            raise ValueError("SOURCE_PREFLIGHT_SHARED_SOURCE_ORIGIN_CONFLICT")
        if job.get("source_class") == "owned_readonly_design_data" and is_design:
            receipt = plan.get("design_source_receipt")
            value_hash = (receipt.get("source_value_sha256")
                          if isinstance(receipt, Mapping) else None)
            if not value_hash:
                if plan.get("provenance") != "bound_canonical_source_value_unverified":
                    raise ValueError("SOURCE_PREFLIGHT_DESIGN_DATA_RECEIPT_REQUIRED")
                value_hash = _digest([
                    plan.get("expression"), plan.get("source_record_ref"),
                ])
            prior_value = shared_design_values.setdefault(identity, value_hash)
            if prior_value != value_hash:
                raise ValueError("SOURCE_PREFLIGHT_SHARED_SOURCE_VALUE_CONFLICT")
        from .host_clock_schedule import CLOCK_SCHEDULE_CONTRACT
        if plan.get("source_contract") == CLOCK_SCHEDULE_CONTRACT:
            required_clock_parents.setdefault(job["consumer_behavior_id"], set()).add(
                job["producer_task_id"])

    derived = graph.get("derived_clock_jobs", [])
    if not isinstance(derived, list):
        raise ValueError("SOURCE_PREFLIGHT_DERIVED_DEPENDENCY_INVALID")
    checked_clock_owners = set()
    for job in derived:
        if (not isinstance(job, Mapping)
                or job.get("status") != "expression_authored_unverified"
                or job.get("runtime_verified") is not False
                or job.get("source_name") != "__mmmSampledClock"
                or not isinstance(job.get("depends_on"), list)
                or not job["depends_on"]):
            raise ValueError("SOURCE_PREFLIGHT_DERIVED_DEPENDENCY_INVALID")
        owner = job["consumer_behavior_id"]
        parents = job["depends_on"]
        if (owner not in required_clock_parents
                or len(set(parents)) != len(parents)
                or set(parents) != required_clock_parents[owner]):
            raise ValueError("SOURCE_PREFLIGHT_DERIVED_DEPENDENCY_INVALID")
        if owner in checked_clock_owners:
            raise ValueError("SOURCE_PREFLIGHT_DUPLICATE_DERIVED_CLOCK")
        checked_clock_owners.add(owner)
        value = (derived_plans or {}).get(owner, {}).get(job["source_name"])
        if (not isinstance(value, Mapping)
                or value.get("java_type") != "long"
                or value.get("expression") is None
                or job.get("expression_sha256") != _digest(value["expression"])
                or job.get("plan_sha256") != _digest(value)):
            raise ValueError("SOURCE_PREFLIGHT_DERIVED_CLOCK_PLAN_DRIFT")
    if checked_clock_owners != set(required_clock_parents):
        raise ValueError("SOURCE_PREFLIGHT_DERIVED_CLOCK_COVERAGE_MISSING")
    actual_derived = derived_plans or {}
    if (not isinstance(actual_derived, Mapping)
            or any(not isinstance(rows, Mapping) for rows in actual_derived.values())
            or {(owner, name) for owner, rows in actual_derived.items() for name in rows}
               != {(owner, "__mmmSampledClock") for owner in checked_clock_owners}):
        raise ValueError("SOURCE_PREFLIGHT_DERIVED_CLOCK_COVERAGE_DRIFT")
