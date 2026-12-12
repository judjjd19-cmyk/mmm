"""Verified dependency ledger for authored gameplay.

An AI-authored state label is never proof of a runtime producer. The compiler
cannot certify behavior whose callback, observation, or effects were never
installed. The graph preserves missing work without substituting a trigger.
"""
from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from typing import Any


def _id(kind: str, owner: str, name: str = "") -> str:
    digest = hashlib.sha256((owner + "\0" + name).encode()).hexdigest()[:16]
    return kind + ":" + digest


def build_source_work_graph(
    behaviors: Sequence[Mapping[str, Any]],
    *,
    producer_obligations: Sequence[Mapping[str, Any]],
    inspected_hooks: Sequence[Mapping[str, Any]],
    verified_behavior_ids: Sequence[str] = (),
) -> dict[str, Any]:
    """Order actual work, without inventing a producer or assuming any hook.

    The inspected Fabric event ABI is an available API, not evidence that an
    occurrence matches the original gameplay requirement.
    """
    by_behavior: dict[str, list[dict[str, Any]]] = {}
    for obligation in producer_obligations:
        owner = str(obligation.get("behavior_id") or "")
        if not owner:
            raise ValueError("FEATURE_WORK_OBLIGATION_OWNER_REQUIRED")
        by_behavior.setdefault(owner, []).append(dict(obligation))
    available_ids = sorted({str(row.get("event_id") or "") for row in inspected_hooks
                            if str(row.get("event_id") or "")})
    verified = set(verified_behavior_ids)
    tasks = []
    seen = set()

    def task(kind, owner, *, name="", depends=(), status="pending", evidence=None):
        identity = _id(kind, owner, name)
        if identity in seen:
            raise ValueError("FEATURE_WORK_DUPLICATE_TASK: " + identity)
        seen.add(identity)
        record = {
            "task_id": identity, "kind": kind, "behavior_id": owner,
            "name": name, "depends_on": list(dict.fromkeys(depends)),
            "status": status,
        }
        if evidence is not None:
            record["evidence"] = evidence
        tasks.append(record)
        return identity

    behavior_ids = set()
    for behavior in behaviors:
        owner = str(behavior.get("behavior_id") or "")
        if not owner or owner in behavior_ids:
            raise ValueError("FEATURE_WORK_BEHAVIOR_ID_REQUIRED_OR_DUPLICATE")
        behavior_ids.add(owner)
        explicit = str(behavior.get("event_binding") or "")
        if explicit and explicit not in available_ids:
            raise ValueError("FEATURE_WORK_EXPLICIT_HOOK_NOT_INSPECTED: " + explicit)
        # A missing occurrence source is a *producer job*, not a reason
        # to pick an unrelated callback. It must exist before its listener.
        owner_obligations = by_behavior.get(owner, ())
        missing_occurrence = [row for row in owner_obligations if row.get("reason") in {
            "occurrence_hook_not_owned", "no_inspected_callback",
        }]
        source_dep = ()
        if missing_occurrence:
            source_id = task("custom_event_source", owner, evidence={
                "trigger": str(behavior.get("trigger") or ""),
                "source_quote": str(behavior.get("source_quote") or ""),
                "required_action": "implement an inspected source-site event or explicit typed UI action",
                "reasons": sorted({str(row["reason"]) for row in missing_occurrence}),
            })
            source_dep = (source_id,)
        # An absent observation is a separate data-production task. The
        # occurrence hook establishes typed receivers before producing data.
        hook = task("occurrence_hook", owner,
                    depends=source_dep,
                    status="verified" if owner in verified and explicit and not source_dep else "pending",
                    evidence={"event_binding": explicit or None,
                              "original_occurrence_trigger": str(behavior.get("trigger") or ""),
                              "available_inspected_event_ids": available_ids})
        producers = []
        for row in owner_obligations:
            if row.get("reason") in {
                "occurrence_hook_not_owned", "no_inspected_callback",
                "runtime_mutation_requires_verified_effect",
            }:
                continue
            name = row.get("name")
            if not isinstance(name, str) or not name.strip():
                raise ValueError("FEATURE_WORK_PRODUCER_OBLIGATION_UNNAMED")
            producers.append(task("runtime_producer", owner, name=name,
                                  depends=(hook,), evidence={
                                      "reason": row.get("reason"),
                                      "required_action": row.get("required_action"),
                                      "source_order": "after_occurrence_hook_before_effect",
                                  }))
        # Mutations are not runtime *observers*: they must execute in the
        # effect phase, after occurrence/guard evaluation, on a checked
        # Minecraft runtime owner. Assign a separate obligation per target
        # rather than letting a generic successful method call cover all.
        mutations = []
        declared_writes = tuple(dict.fromkeys(behavior.get("runtime_state_writes") or ()))
        for state_name in declared_writes:
            if not isinstance(state_name, str) or not state_name.strip():
                raise ValueError("FEATURE_WORK_RUNTIME_MUTATION_NAME_INVALID")
            obligation = next((
                row for row in owner_obligations
                if row.get("reason") == "runtime_mutation_requires_verified_effect"
                and row.get("name") == state_name
            ), None)
            if obligation is None:
                raise ValueError("FEATURE_WORK_RUNTIME_MUTATION_UNROUTED: " + state_name)
            mutations.append(task("runtime_mutation", owner, name=state_name,
                                  depends=(hook, *producers), evidence={
                                      "state_name": state_name,
                                      "reason": obligation["reason"],
                                      "required_action": obligation["required_action"],
                                      "runtime_verified": False,
                                  }))
        effect = task("gameplay_effect", owner, depends=(hook, *producers, *mutations), evidence={
            "intent": str(behavior.get("intent") or ""),
            "effects": str(behavior.get("effects") or ""),
            "source_quote": str(behavior.get("source_quote") or ""),
            "required_runtime_mutations": list(declared_writes),
        })
        task("event_registration", owner, depends=(hook, effect))
    unknown = set(by_behavior) - behavior_ids
    if unknown:
        raise ValueError("FEATURE_WORK_OBLIGATION_UNKNOWN_BEHAVIOR: " + ",".join(sorted(unknown)))
    compile_id = task("target_compile", "__feature__", depends=(
        row["task_id"] for row in tasks if row["kind"] == "event_registration"))
    task("runtime_playtest", "__feature__", depends=(compile_id,))
    positions = {row["task_id"]: i for i, row in enumerate(tasks)}
    for i, row in enumerate(tasks):
        if any(dep not in positions or positions[dep] >= i for dep in row["depends_on"]):
            raise ValueError("FEATURE_WORK_DEPENDENCY_CYCLE_OR_UNBOUND")
    return {
        "schema": "mmm/source-feature-work-v1",
        "tasks": tasks,
        "unverified_obligations": sum(row["status"] != "verified" for row in tasks),
        "completion_verified": False,
    }


def extend_planned_ui_work(graph, behaviors, events):
    """Include supplementary actions in the original compile dependency graph."""
    from copy import deepcopy

    amended = deepcopy(dict(graph))
    if not behaviors:
        return amended
    rows = amended["tasks"]
    owners = {row["behavior_id"] for row in rows}
    ids = [row.get("behavior_id") for row in behaviors]
    if (not all(isinstance(owner, str) and owner for owner in ids)
            or len(set(ids)) != len(ids) or set(ids) & owners
            or set(events) != set(ids)):
        raise ValueError("FEATURE_WORK_UI_OWNER_COLLISION_OR_UNBOUND")
    obligations = []
    for behavior in behaviors:
        owner = behavior["behavior_id"]
        callback = events[owner]
        if (callback.get("provenance") != "host_source_ui_action"
                or callback.get("source_requirement_id") != behavior.get("requirement_id")
                or not behavior.get("requirement_id")
                or not isinstance(callback.get("event_owner"), str)
                or not callback.get("event_id")):
            raise ValueError("FEATURE_WORK_UI_SOURCE_ABI_INVALID")
        for name in dict.fromkeys(behavior.get("runtime_state_writes") or ()):
            obligations.append({"behavior_id": owner, "name": name,
                "reason": "runtime_mutation_requires_verified_effect",
                "required_action": "Execute the verified mutation on the actual runtime owner."})
    extra = build_source_work_graph(
        behaviors, producer_obligations=obligations, inspected_hooks=list(events.values()))
    for owner in ids:
        event = events[owner]
        extra = bind_planned_ui_occurrence(extra, owner, {
            "callback": event,
            "files": ["src/main/java/" + event["event_owner"].replace(".", "/") + ".java"],
        })
    added = [row for row in extra["tasks"] if row["behavior_id"] != "__feature__"]
    targets = [row for row in rows if row["kind"] == "target_compile"]
    if len(targets) != 1:
        raise ValueError("FEATURE_WORK_UI_COMPILE_BOUNDARY_INVALID")
    target = targets[0]
    rows[rows.index(target):rows.index(target)] = added
    target["depends_on"] = list(dict.fromkeys([*target["depends_on"],
        *(row["task_id"] for row in added if row["kind"] == "event_registration")]))
    positions = {row["task_id"]: i for i, row in enumerate(rows)}
    if len(positions) != len(rows) or any(
            dep not in positions or positions[dep] >= i
            for i, row in enumerate(rows) for dep in row["depends_on"]):
        raise ValueError("FEATURE_WORK_DEPENDENCY_CYCLE_OR_UNBOUND")
    amended["unverified_obligations"] = sum(row["status"] != "verified" for row in rows)
    amended["completion_verified"] = False
    return amended


def bind_selected_hooks(
    graph: Mapping[str, Any], selected: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Record inspected hook selection, without certifying runtime behavior.

    An inspected Fabric callback was CHOSEN, not yet proven to produce the
    original observation; dependent work must remain pending.
    """
    from copy import deepcopy

    amended = deepcopy(dict(graph))
    registered = set()
    for row in amended.get("tasks", ()):
        if row.get("kind") != "occurrence_hook":
            continue
        owner = row.get("behavior_id")
        if owner not in selected:
            continue
        event = selected[owner]
        selected_id = event.get("event_id")
        if not isinstance(selected_id, str) or not selected_id:
            raise ValueError("FEATURE_WORK_SELECTED_EVENT_ID_REQUIRED")
        offered = set(row.get("evidence", {}).get("available_inspected_event_ids") or ())
        materialized = set(row.get("evidence", {}).get("materialized_custom_event_ids") or ())
        if selected_id not in offered and selected_id not in materialized:
            raise ValueError("FEATURE_WORK_SELECTED_HOOK_NOT_INSPECTED: " + selected_id)
        from .source_occurrence_integrity import occurrence_family, reject_ui_occurrence_substitution
        original = {"behavior_id": owner, "trigger": row.get("evidence", {}).get("original_occurrence_trigger") or ""}
        if (occurrence_family(original)
                and (event.get("provenance") == "host_typed_ui_action"
                     or "AuthoredSourceActions#" in selected_id)):
            reject_ui_occurrence_substitution(original, event)
        row["evidence"]["event_binding"] = selected_id
        if selected_id in materialized:
            row["evidence"]["source_kind"] = (
                event["provenance"] if event.get("provenance") in {
                    "host_typed_ui_action", "host_source_ui_action", "host_timed_block_operation", "host_block_instance_tick"
                }
                else "materialized_custom_mixin")
        if row.get("status") != "verified":
            row["status"] = "source_selected"
        registered.add(owner)
    if set(selected) - registered:
        raise ValueError("FEATURE_WORK_SELECTED_HOOK_OWNER_UNKNOWN")
    amended["unverified_obligations"] = sum(
        row.get("status") != "verified" for row in amended.get("tasks", ()))
    amended["completion_verified"] = False
    return amended


def bind_planned_ui_occurrence(graph, behavior_id, produced):
    """A planned real producer supplies an ABI, never verified gameplay."""
    from copy import deepcopy

    amended = deepcopy(dict(graph))
    rows = amended["tasks"]
    hook = next(row for row in rows if row.get("kind") == "occurrence_hook"
                and row.get("behavior_id") == behavior_id)
    source = next((row for row in rows if row.get("kind") == "custom_event_source"
                   and row.get("behavior_id") == behavior_id), None)
    if source is None:
        identity = _id("custom_event_source", behavior_id)
        source = {"task_id": identity, "kind": "custom_event_source",
                  "behavior_id": behavior_id, "name": "", "depends_on": [],
                  "status": "planned", "evidence": {}}
        rows.insert(rows.index(hook), source)
        hook["depends_on"] = [identity, *hook["depends_on"]]
    source["status"] = "planned"
    source["evidence"].update({"source_kind": produced["callback"].get("provenance", "host_typed_ui_action"),
        "planned_paths": sorted(produced["files"]), "runtime_verified": False})
    hook["evidence"].setdefault("materialized_custom_event_ids", []).append(
        produced["callback"]["event_id"])
    amended["completion_verified"] = False
    return amended


def member_source_work(graph: Mapping[str, Any], behavior_id: str, *, member_role: str) -> dict[str, Any]:
    """Provide just this member's hook/producer/effect ownership chain."""
    rows = [dict(row) for row in graph.get("tasks", ())
            if row.get("behavior_id") == behavior_id]
    role = str(member_role)
    if role == "register_callback":
        active = {"custom_event_source", "occurrence_hook", "event_registration"}
    elif role in {"implement_callback_effects", "test_callback_condition"}:
        active = {"custom_event_source", "occurrence_hook", "runtime_producer", "runtime_mutation", "gameplay_effect"}
    else:
        active = {"custom_event_source", "occurrence_hook", "runtime_producer",
                  "runtime_mutation", "gameplay_effect", "event_registration"}
    return {
        "schema": "mmm/member-source-work-v1",
        "behavior_id": behavior_id,
        "source_tasks": [row for row in rows if row.get("kind") in active],
        "require_real_observer_and_registration": True,
    }


def requires_original_occurrence_site(graph: Mapping[str, Any], behavior_id: str) -> bool:
    """Do not confuse missing runtime *data* with a missing occurrence *event*.

    A runtime producer derives data (e.g. visible planets, prerequisites)
    from a real receiver after an occurrence hook has been selected. A
    custom Mixin is mandatory only when the occurrence itself has no
    observed source. Otherwise demanding an arbitrary source-site method
    conflates two different dependencies and hides legitimate Fabric event
    receiver types from the author.
    """
    return any(
        task.get("kind") == "custom_event_source"
        and task.get("behavior_id") == behavior_id
        and task.get("status") != "verified"
        for task in graph.get("tasks", ())
    )


def runtime_observer_methods(graph: Mapping[str, Any], behavior_id: str) -> list[dict]:
    """Host-owned independent predicates for every missing runtime value.

    These methods use the verified occurrence callback's parameter ABI.
    Returning true from the main behavior condition is insufficient when a
    separate required world/UI source has never been implemented. The
    builder creates one *compilable method slot per missing value*; the
    author must implement it against inspected APIs, and the host dispatches
    through all slots before applying gameplay effects.
    """
    result = []
    for row in graph.get("tasks", ()):
        if (row.get("kind") != "runtime_producer"
                or row.get("behavior_id") != behavior_id
                or row.get("status") in {"verified", "inspected_input_bound"}):
            continue
        task_id = str(row.get("task_id") or "")
        if not task_id.startswith("runtime_producer:"):
            raise ValueError("FEATURE_WORK_PRODUCER_ID_INVALID")
        result.append({
            "name": "observeRuntime" + task_id.partition(":")[2],
            "task_id": task_id,
            "source_name": str(row.get("name") or ""),
            "required_action": str(row.get("evidence", {}).get("required_action") or ""),
        })
    return result


def bind_available_callback_inputs(graph, behavior_id, available, *, event_id):
    """Reconcile provisional producer duties with the selected inspected ABI.

    Preserve task identity and dependencies for replay, but never open a new
    producer body for a value already supplied by the selected receiver.
    This records source planning evidence, not gameplay verification.
    """
    from copy import deepcopy
    amended = deepcopy(dict(graph))
    names = set(available)
    for row in amended["tasks"]:
        if (row.get("kind") == "runtime_producer"
                and row.get("behavior_id") == behavior_id
                and row.get("name") in names
                and row.get("status") != "verified"):
            row["status"] = "inspected_input_bound"
            row.setdefault("evidence", {}).update({
                "selected_callback_event_id": event_id,
                "runtime_verified": False,
            })
    amended["unverified_obligations"] = sum(
        row.get("status") != "verified" for row in amended["tasks"])
    return amended


def require_runtime_observers(graph, behavior, missing):
    """Bind missing reads only to pending source work for the selected behavior."""
    from .host_rule_provenance import RuleMissingRuntimeProducer

    owner = str(behavior.get("behavior_id") or "")
    requested = tuple(dict.fromkeys(behavior.get("runtime_state_reads") or ()))
    failures = {str(row.get("name") or ""): dict(row) for row in missing}
    slots = {row["source_name"]: row for row in runtime_observer_methods(graph, owner)}
    if (not failures or not set(failures) <= set(requested)
            or not set(failures) <= set(slots)
            or any(row.get("reason") != "no_inspected_semantic_source"
                   for row in failures.values())):
        raise RuleMissingRuntimeProducer(owner, list(missing))
    return [slots[name] for name in requested if name in failures]


def require_selected_callback_runtime_producers(
    graph: Mapping[str, Any], behavior_id: str, missing_names: Sequence[str],
) -> dict[str, Any]:
    """Reconcile late source duties after selecting a concrete callback.

    A graph planned against a family of possible events can miss producers
    required by the event that was actually selected. Register them as new,
    ordered source work instead of pretending a planned getter exists.
    """
    from copy import deepcopy

    amended = deepcopy(dict(graph))
    tasks = amended["tasks"]
    hook = next((row for row in tasks
                 if row["kind"] == "occurrence_hook"
                 and row["behavior_id"] == behavior_id), None)
    if hook is None:
        raise ValueError("FEATURE_WORK_SELECTED_CALLBACK_HOOK_REQUIRED")
    existing = {row.get("name"): row for row in tasks
                if row["kind"] == "runtime_producer"
                and row["behavior_id"] == behavior_id}
    for name in dict.fromkeys(missing_names):
        if not isinstance(name, str) or not name.strip():
            raise ValueError("FEATURE_WORK_RUNTIME_PRODUCER_NAME_INVALID")
        previous = existing.get(name)
        if previous is not None:
            if previous.get("status") == "verified":
                raise ValueError("FEATURE_WORK_VERIFIED_PRODUCER_UNREACHABLE: " + name)
            continue
        identifier = _id("runtime_producer", behavior_id, name)
        if any(row["task_id"] == identifier for row in tasks):
            raise ValueError("FEATURE_WORK_RUNTIME_PRODUCER_ID_COLLISION")
        insert_at = next((i for i, row in enumerate(tasks)
                          if row["behavior_id"] == behavior_id
                          and row["kind"] in {
                              "runtime_mutation", "gameplay_effect", "event_registration",
                          }), None)
        if insert_at is None:
            raise ValueError("FEATURE_WORK_RUNTIME_PRODUCER_EFFECT_REQUIRED")
        tasks.insert(insert_at, {
            "task_id": identifier, "kind": "runtime_producer",
            "behavior_id": behavior_id, "name": name,
            "depends_on": [hook["task_id"]], "status": "pending",
            "evidence": {
                "reason": "selected_callback_has_no_inspected_semantic_source",
                "required_action": (
                    "Implement an actual source on the selected callback receiver "
                    "or materialize its independent data owner before effects"),
                "source_order": "after_occurrence_hook_before_effect",
                "runtime_verified": False,
            },
        })
        existing[name] = tasks[insert_at]
        for row in tasks:
            if row["behavior_id"] == behavior_id and row["kind"] in {
                    "runtime_mutation", "gameplay_effect"}:
                row["depends_on"] = list(dict.fromkeys(
                    [*row["depends_on"], identifier]))
    indices = {row["task_id"]: i for i, row in enumerate(tasks)}
    if any(any(indices.get(dep, -1) >= i or dep not in indices
               for dep in row["depends_on"])
           for i, row in enumerate(tasks)):
        raise ValueError("FEATURE_WORK_DEPENDENCY_CYCLE_OR_UNBOUND")
    amended["unverified_obligations"] = sum(
        row.get("status") != "verified" for row in tasks)
    amended["completion_verified"] = False
    return amended


def source_observer_for_method(behaviors, method_name: str):
    """Recover a host-owned observer's exact immutable source obligation.

    Compiler recovery has only the javac member and original behaviors, not
    the transient selected-event work graph. Never guess semantic ownership
    from a method prefix, and never fall back to arbitrary Java for a reserved
    observer whose source obligation cannot be recovered.
    """
    matches = []
    for behavior in behaviors:
        behavior_id = str(behavior.get("behavior_id") or "")
        if not behavior_id:
            continue
        for source_name in dict.fromkeys(behavior.get("runtime_state_reads") or ()):
            task_id = _id("runtime_producer", behavior_id, source_name)
            if method_name in {
                "observeRuntime" + task_id.partition(":")[2],
                "produceRuntime" + task_id.partition(":")[2],
            }:
                matches.append((behavior, source_name, task_id))
    if len(matches) > 1:
        raise ValueError("SOURCE_OBSERVER_AMBIGUOUS_OWNER")
    return matches[0] if matches else None


def materialize_source_work_evidence(graph, proof, *, source_sha256):
    """Promote a planned data producer only to SOURCE-MATERIALIZED, not verified.

    A producer DAG is a work-order, not execution evidence. Registered Java
    methods and successful javac may annotate the source layer, but completion
    requires independent original-trigger/real-effect runtime evidence.
    """
    from copy import deepcopy
    if (not isinstance(proof, Mapping)
            or proof.get("schema") != "mmm/source-runtime-value-materialization-v1"
            or proof.get("source_sha256") != source_sha256
            or proof.get("compilation_verified") is not True
            or proof.get("runtime_verified") is not False):
        raise ValueError("FEATURE_WORK_SOURCE_RECEIPT_UNVERIFIED")
    amended = deepcopy(dict(graph))
    tasks = amended.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        raise ValueError("FEATURE_WORK_GRAPH_TASKS_REQUIRED")
    by_key = {}
    for row in tasks:
        key = (row.get("behavior_id"), row.get("name"))
        if row.get("kind") == "runtime_producer":
            if key in by_key:
                raise ValueError("FEATURE_WORK_DUPLICATE_PRODUCER")
            by_key[key] = row
    seen = set()
    for produced in proof.get("producers") or ():
        if (not isinstance(produced, Mapping)
                or produced.get("runtime_verified") is not False
                or produced.get("status") != "source_materialized"):
            raise ValueError("FEATURE_WORK_SOURCE_PRODUCER_RECEIPT_INVALID")
        key = (produced.get("behavior_id"), produced.get("source_name"))
        row = by_key.get(key)
        if row is None or key in seen:
            raise ValueError("FEATURE_WORK_SOURCE_PRODUCER_NOT_PLANNED")
        seen.add(key)
        from .source_runtime_values import runtime_value_method
        if produced.get("method") != runtime_value_method(*key):
            raise ValueError("FEATURE_WORK_SOURCE_PRODUCER_IDENTITY_MISMATCH")
        row["status"] = "source_materialized"
        row.setdefault("evidence", {})["source_sha256"] = source_sha256
        row["evidence"]["runtime_verified"] = False
    required = proof.get("required_manifest")
    pending = {key for key, row in by_key.items()
               if row.get("status") not in {"verified", "inspected_input_bound"}}
    # A graph may contain provisional reads already bound to a selected
    # callback, but every remaining independent producer must have a receipt.
    if not isinstance(required, Mapping):
        raise ValueError("FEATURE_WORK_SOURCE_PRODUCER_MANIFEST_REQUIRED")
    named = {(behavior_id, name) for behavior_id, names in required.items()
             for name in names}
    if seen != named or seen != pending:
        raise ValueError("FEATURE_WORK_SOURCE_PRODUCER_COVERAGE_MISSING")
    for row in tasks:
        if row.get("kind") == "target_compile":
            row["status"] = "source_compiled"
            row.setdefault("evidence", {})["source_sha256"] = source_sha256
    amended["unverified_obligations"] = sum(
        row.get("status") != "verified" for row in tasks)
    amended["completion_verified"] = False
    amended["runtime_verified"] = False
    return amended
