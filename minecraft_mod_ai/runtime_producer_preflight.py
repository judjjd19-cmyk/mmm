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


def _owned_resource_refs(behavior: Mapping, source_name: str, records: Sequence[Mapping]) -> list[str]:
    """Identify exact named resource owners; same requirement alone is not proof."""
    from .runtime_source_authority import _owned_resource_names_value

    requirement = str(behavior.get("requirement_id") or "")
    matches: list[str] = []
    for item in records:
        if (not isinstance(item, Mapping)
                or not isinstance(item.get("record_ref"), str)
                or not item["record_ref"].startswith("resources_and_ui.data_resources[")
                or not isinstance(item.get("record"), Mapping)):
            continue
        row = item["record"]
        if row.get("source_requirement_id") != requirement:
            continue
        exact = row.get("source_value_name")
        if (exact == source_name or
                (not exact and _owned_resource_names_value(source_name, row))):
            matches.append(item["record_ref"])
    return sorted(set(matches))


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
    from .runtime_source_authority import explicitly_owned_design_data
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
    resource_names: dict[tuple[str, str], str] = {}
    rows_by_id: dict[str, Mapping] = {}
    callbacks: dict[str, list[Mapping]] = {}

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
            source_ref = _owned_resource_refs(behavior, name, source_records)
            readonly = explicitly_owned_design_data(
                behavior, name, binding, source_records,
            )
            # Multiple worksheet resources do not make an inspected live
            # getter ambiguous. Ownership cardinality is a requirement ONLY
            # when creating a brand-new immutable design datum.
            if readonly and len(source_ref) != 1:
                raise ValueError(
                    "SOURCE_PREFLIGHT_DESIGN_DATA_OWNER_AMBIGUOUS: " + name
                )
            if readonly:
                key = (owner, source_ref[0])
                previous = resource_names.setdefault(key, name)
                if previous != name:
                    # Two model-generated synonyms do not authorize two
                    # independently changing data sources from one artifact.
                    raise ValueError(
                        "SOURCE_PREFLIGHT_CANONICAL_NAME_CONFLICT: "
                        + previous + " != " + name
                    )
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
                "selected_hook_task_id": hook["task_id"],
                "owned_data_resource_refs": source_ref,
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
                "runtime_state_reads": behavior.get("runtime_state_reads"),
                "runtime_state_writes": behavior.get("runtime_state_writes"),
            }
            for owner, behavior in rows_by_id.items()
        ]),
        "runtime_bindings_sha256": _digest(runtime_bindings),
        "source_records_sha256": _digest(source_records),
        "verified_state_access_sha256": _digest(verified_state_access),
        "runtime_verified": False,
    }
    graph["input_sha256"] = _digest({
        k: v for k, v in graph.items() if k != "input_sha256"
    })
    incremental_state["runtime_producer_preflight"] = deepcopy(graph)
    types_by_source: dict[tuple[str, str], str] = {}
    for job in jobs:
        owner = job["consumer_behavior_id"]
        behavior = rows_by_id[owner]
        name = job["source_name"]
        try:
            identity = (job["original_requirement_id"], name)
            plan = plan_runtime_value(
                router, behavior=behavior, source_name=name,
                callback_params=callbacks[owner],
                binding=runtime_bindings.get(name),
                source_records=source_records, symbols=symbols,
                required_java_type=types_by_source.get(identity),
                strict_source=True, verified_state_access=verified_state_access,
                inspected_planner=inspected_planner,
                allow_source_authoring=True,
            )
            if (not isinstance(plan, Mapping)
                    or not isinstance(plan.get("expression"), str)
                    or not plan["expression"].strip()
                    or not isinstance(plan.get("java_type"), str)
                    or not plan["java_type"].strip()):
                raise ValueError(
                    "SOURCE_PREFLIGHT_MATERIALIZED_EXPRESSION_OR_ABI_REQUIRED"
                )
            existing_type = types_by_source.setdefault(identity, plan["java_type"])
            if existing_type != plan["java_type"]:
                raise ValueError(
                    "SOURCE_PREFLIGHT_SHARED_SOURCE_ABI_CONFLICT: " + name
                )
        except RuntimeSourceWorkRequired as exc:
            job["status"] = "blocked"
            job["blocking_reason"] = (
                exc.graph.get("blocking_reason") or "producer_not_materialized"
            )
            incremental_state["runtime_producer_preflight"] = deepcopy(graph)
            pending = incremental_state.setdefault(
                "pending_runtime_source_work", {},
            )
            pending[job["producer_task_id"]] = deepcopy(exc.graph)
            # The original actionable producer DAG is preserved together with
            # ALL other pending consumers, not replaced by a last exception.
            raise RuntimeSourceWorkRequired({
                **exc.graph, "producer_preflight": deepcopy(graph),
            }) from exc
        except (ValueError, RuntimeError) as exc:
            job["status"] = "blocked"
            job["blocking_reason"] = (
                type(exc).__name__ + ": " + str(exc)[:600]
            )
            incremental_state["runtime_producer_preflight"] = deepcopy(graph)
            raise
        plans[owner][name] = dict(plan)
        job["status"] = "expression_authored_unverified"
        job["java_type"] = plan["java_type"]
        job["expression_sha256"] = _digest(plan["expression"])
        job["provenance"] = plan.get("provenance")
        incremental_state["runtime_producer_preflight"] = deepcopy(graph)
    return amended, {
        "schema": graph["schema"],
        "graph": deepcopy(graph),
        "plans": plans,
        "available_reads": resolved,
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
    if graph["input_sha256"] != _digest({
            k: v for k, v in graph.items()
            if k not in ("input_sha256", "jobs")
        } | {"jobs": [
            {k: v for k, v in row.items() if k not in (
                "status", "java_type", "expression_sha256", "provenance",
                "blocking_reason",
            )} | {"status": "pending"}
            for row in graph["jobs"]
        ]}):
        raise ValueError("SOURCE_PREFLIGHT_SOURCE_IDENTITY_DRIFT")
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
    if expected != actual or len(expected) != len(graph["jobs"]):
        raise ValueError("SOURCE_PREFLIGHT_CONSUMER_EDGE_DRIFT")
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
