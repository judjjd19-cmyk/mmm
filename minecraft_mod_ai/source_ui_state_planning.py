"""Plan source-owned UI data dependencies before freezing the state and job ABI.

An action receipt identifies an actual source UI record, not a new event or a
Java getter. Canonical selections use existing declaration IDs; unresolved
source phrases enter the ordinary state reconciliation/producer pipeline.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from copy import deepcopy
from dataclasses import replace

from .construction_direct_writer import _digest
from .fixed_template_generation import _validate_native_arguments
from .request_record_ownership import same_action_source, source_trigger_identity
from .source_ui_actions import action_record_identity, source_ui_callback

PLAN_KEY = "source_ui_behavior_plan"
BINDING_KEY = "source_ui_behavior_plan_json"
_FIELDS = ("state_reads", "state_writes", "runtime_state_reads", "runtime_state_writes")
_ACCESS = ("read", "write", "read_write")


def _records(plan):
    from .source_ui_planning import validated_deferred_ui_interactions
    result = {}
    for row in validated_deferred_ui_interactions(plan.structured_sections, plan.request_scope):
        if not isinstance(row.get("server_action"), dict):
            raise ValueError("SOURCE_UI_STATE_ACTION_METADATA_REQUIRED")
        key = action_record_identity(row)
        if key in result:
            raise ValueError("SOURCE_UI_STATE_ACTION_DUPLICATE: " + key)
        result[key] = row
    return result


def _variables(sections):
    rows = sections.get("state_model", {}).get("specification", {}).get("variables", ())
    result = {row["name"]: row for row in rows}
    if len(result) != len(rows):
        raise ValueError("SOURCE_UI_STATE_DECLARATION_AMBIGUOUS")
    return result


def _state_catalogue(plan, behavior_rows, record):
    from .construction_behavior_state import _identifier_parts
    variables = _variables(plan.structured_sections)
    bindings = plan.request_scope.get("behavior_state_bindings", {})
    rid = record["source_requirement_id"]
    text = record["trigger"] + " " + record["server_action"]["intent"]
    words = _identifier_parts(text)

    def explicitly_named(name):
        parts = _identifier_parts(name)
        return bool(parts) and any(words[i:i+len(parts)] == parts for i in range(len(words)))

    def uses(name, fields):
        return [{k: row[k] for k in ("behavior_id", "requirement_id", "source_quote",
                    "trigger", "effects") if k in row} | {
                    "access": [field for field in fields if name in row.get(field, ())]}
                for row in behavior_rows if any(name in row.get(field, ()) for field in fields)]

    state = plan.structured_sections.get("state_model", {}).get("specification", {})
    rows = []
    for name, variable in sorted(variables.items()):
        aliases = sorted({name, *(key for key, value in bindings.items()
                   if value.get("state_name") == name)})
        owners = uses(name, _FIELDS[:2])
        producers = [{"concern": concern, "index": i,
                      "source_requirement_id": change.get("source_requirement_id"),
                      "trigger": change.get("trigger"), "mutation": mutations}
                     for concern in ("updates", "transitions")
                     for i, change in enumerate(state.get(concern, ()))
                     if (mutations := [m for m in (change.get("mutation") or ())
                                       if m.get("target") == name])]
        # A machine-generated opaque identifier must have source provenance.
        # A similarly typed state from an unrelated feature is not a candidate.
        if re.fullmatch(r"state_[0-9a-f]{20}", name) and not any(
                row.get("requirement_id") == rid for row in owners) and not any(
                row.get("source_requirement_id") == rid for row in producers) and not any(
                explicitly_named(alias) for alias in aliases):
            continue
        rows.append({"kind": "canonical", "name": name, "declaration": variable,
                     "original_names": aliases, "behavior_uses": owners,
                     "declared_mutations": producers})
    runtime = sorted({name for row in behavior_rows for field in _FIELDS[2:]
                      for name in row.get(field, ())})
    for name in runtime:
        owners = uses(name, _FIELDS[2:])
        if not any(row.get("requirement_id") == rid for row in owners) and not explicitly_named(name):
            continue
        rows.append({"kind": "runtime", "name": name,
                     "binding": bindings.get(name), "behavior_uses": owners})
    return rows


def _ask(router, context, choices, *, name):
    schema = {"type": "object", "properties": {
        "choice": {"type": "string", "enum": choices},
        "source_quote": {"type": "string", "maxLength": 240},
    }, "required": ["choice", "source_quote"], "additionalProperties": False}
    answer = router.generate_structured_data(
        "planner", [{"role": "system", "content": (
            "Plan the actual data dependencies of this exact UI action, not a Java implementation. "
            "Select one existing source identity and access mode only if the action really needs it. "
            "Use the supplied declaration, original names, owner, type, source uses and writer records; "
            "never select an unrelated state just because its type matches. A view reads data; a write "
            "requires an explicit mutation in this action, not a button displayed on the screen. "
            "Do not inherit another occurrence's writes. For a selected dependency quote a nonempty exact "
            "substring of the action trigger or action intent that requires that value. "
            "For a missing logical dependency, quote the exact value/target phrase, not an invented state ID. "
            "The host resolves missing references through the normal canonical/runtime producer planning. "
            "Choose done with an empty quote only when this page has no additional dependencies. "
            "A decision is unverified planning, never producer or gameplay proof.")},
        {"role": "user", "content": json.dumps(context, ensure_ascii=False)}],
        data_name=name, parameters=schema)
    value = _validate_native_arguments(answer, schema)
    quote = value["source_quote"]
    if value["choice"] == "done":
        if quote:
            raise ValueError("SOURCE_UI_STATE_DONE_QUOTE_INVALID")
    elif not quote.strip() or not any(quote in text for text in context["source_clauses"]):
        raise ValueError("SOURCE_UI_STATE_DEPENDENCY_QUOTE_UNGROUNDED")
    return value


def _append_access(row, kind, name, access):
    prefix = "runtime_" if kind == "runtime" else ""
    for mode in ("read", "write"):
        if access in (mode, "read_write"):
            field = prefix + "state_" + mode + "s"
            row[field] = list(dict.fromkeys([*row.get(field, ()), name]))


def _plan_action(router, plan, record, behavior_rows, row):
    from .construction_behavior_state import _identifier_parts
    clauses = [record["trigger"], record["server_action"]["intent"]]
    requirement = next(r for r in plan.request_scope["requirements"]
                       if r["requirement_id"] == record["source_requirement_id"])
    task = {"action": record, "source_clauses": clauses,
            "original_requirement": requirement, "assigned_behavior": row}
    catalogue = _state_catalogue(plan, behavior_rows, record)
    decisions = []
    # Page over the entire eligible catalogue; no top-k truncation of actual
    # canonical state. Each selected identity is removed from its page.
    for offset in range(0, len(catalogue), 12):
        remaining = {str(offset+i): value for i, value in enumerate(catalogue[offset:offset+12])}
        while remaining:
            options = {key + ":" + access: (key, access)
                       for key in remaining for access in _ACCESS}
            choice = _ask(router, {**task, "candidates": remaining,
                          "selected_dependencies": decisions},
                          ["done", *options], name="source_ui_state_dependency")
            if choice["choice"] == "done":
                break
            key, access = options[choice["choice"]]
            item = remaining.pop(key)
            _append_access(row, item["kind"], item["name"], access)
            decisions.append({"kind": item["kind"], "name": item["name"], "access": access,
                              "source_quote": choice["source_quote"]})
    # Unlisted logical reads are observations, not freshly initialized
    # storage. Reuse the existing reconciliation for both reads and writes.
    # An explicit write may require a real new canonical declaration; native
    # state remains owned by its actual world/entity/input producer.
    seen = {_identifier_parts(n) for field in _FIELDS for n in row.get(field, ())}
    aliases = {}
    for item in catalogue:
        for alias in item.get("original_names", [item["name"]]):
            aliases.setdefault(_identifier_parts(alias), []).append(item)
    for _ in range(max(1, sum(len(text.split()) for text in clauses))):
        choice = _ask(router, {**task, "selected_dependencies": decisions,
                      "existing_data": [{"kind": item["kind"], "name": item["name"],
                          "original_names": item.get("original_names", [item["name"]])}
                          for item in catalogue],
                      "phase": "missing_logical_dependency"},
                      ["done", *_ACCESS], name="source_ui_missing_state_dependency")
        access = choice["choice"]
        if access == "done":
            return decisions
        quote = choice["source_quote"]
        key = _identifier_parts(quote)
        if not key or key in seen:
            raise ValueError("SOURCE_UI_STATE_DEPENDENCY_NO_PROGRESS")
        seen.add(key)
        matches = {(item["kind"], item["name"]) for item in aliases.get(key, ())}
        if len(matches) > 1:
            raise ValueError("SOURCE_UI_STATE_DEPENDENCY_AMBIGUOUS: " + quote)
        kind, name = next(iter(matches)) if matches else ("logical", quote)
        if _identifier_parts(name) in seen and _identifier_parts(name) != key:
            raise ValueError("SOURCE_UI_STATE_DEPENDENCY_NO_PROGRESS")
        seen.add(_identifier_parts(name))
        _append_access(row, kind, name, access)
        decisions.append({"kind": kind, "name": name, "access": access, "source_quote": quote})
    raise ValueError("SOURCE_UI_STATE_DEPENDENCY_BUDGET_EXHAUSTED")


def _validate_plan_identity(scope, records, *, package):
    plans = scope.get(PLAN_KEY)
    if not isinstance(plans, dict) or set(plans) != set(records):
        raise ValueError("SOURCE_UI_STATE_PLAN_ACTION_COVERAGE_DRIFT")
    rows = {row["behavior_id"]: row for row in scope.get("behavior_requirements", ())}
    seen = set()
    for key, record in records.items():
        receipt = plans[key]
        owner = receipt.get("behavior_id")
        if (receipt.get("record_sha256") != _digest(record)
                or receipt.get("event") != source_ui_callback(record, package=package)
                or owner in seen or owner not in rows
                or rows[owner]["requirement_id"] != record["source_requirement_id"]):
            raise ValueError("SOURCE_UI_STATE_PLAN_IDENTITY_DRIFT: " + key)
        decisions = receipt.get("decisions")
        if not isinstance(decisions, list):
            raise ValueError("SOURCE_UI_STATE_PLAN_DECISIONS_INVALID: " + key)
        clauses = (record["trigger"], record["server_action"]["intent"])
        identities = set()
        for decision in decisions:
            if (not isinstance(decision, dict)
                    or decision.get("kind") not in {"canonical", "runtime", "logical"}
                    or decision.get("access") not in _ACCESS
                    or not isinstance(decision.get("name"), str)
                    or not decision["name"].strip()
                    or not isinstance(decision.get("source_quote"), str)
                    or not decision["source_quote"].strip()
                    or not any(decision["source_quote"] in clause for clause in clauses)):
                raise ValueError("SOURCE_UI_STATE_PLAN_DECISIONS_INVALID: " + key)
            identity = (decision["kind"], decision["name"])
            if identity in identities:
                raise ValueError("SOURCE_UI_STATE_PLAN_DECISIONS_DUPLICATE: " + key)
            identities.add(identity)
        seen.add(owner)
    return plans, rows


def bind_source_ui_behavior_scope(router, plan, *, package):
    """Insert missing UI behaviors BEFORE canonical reconciliation and jobs."""
    from .source_ui_callback_authoring import _independent_occurrence
    records = _records(plan)
    if PLAN_KEY in plan.request_scope:
        _validate_plan_identity(plan.request_scope, records, package=package)
        return plan
    if not records:
        return plan
    scope = deepcopy(plan.request_scope)
    rows = scope["behavior_requirements"]
    original = deepcopy(rows)
    counts = Counter(source_trigger_identity(row) for row in records.values())
    plans = {}
    claimed = set()
    for key, record in records.items():
        event = source_ui_callback(record, package=package)
        candidates = [row for row in rows if row["behavior_id"] not in claimed
            and not _independent_occurrence(row, {**event, "source_ui_record": record})
            and same_action_source({**row, "source_requirement_id": row["requirement_id"]}, record)]
        if len(candidates) == 1 and counts[source_trigger_identity(record)] == 1:
            row = candidates[0]
        else:
            row = {"behavior_id": "source_ui." + key, "requirement_id": record["source_requirement_id"],
                   "intent": record["server_action"]["intent"], "source_quote": record["trigger"],
                   "trigger": record["trigger"], "effects": record["server_action"]["intent"],
                   "state_reads": [], "state_writes": [], "source_status": "grounded"}
            if any(item["behavior_id"] == row["behavior_id"] for item in rows):
                raise ValueError("SOURCE_UI_STATE_BEHAVIOR_ID_COLLISION")
            rows.append(row)
        claimed.add(row["behavior_id"])
        # Only the exact action occurrence owns this selection. The native
        # occurrence picker must not replace it with an unrelated Fabric hook.
        row.pop("event_binding", None)
        decisions = _plan_action(router, plan, record, original, row)
        plans[key] = {"record_sha256": _digest(record), "event": event,
                      "behavior_id": row["behavior_id"], "decisions": decisions,
                      "semantic_status": "model_authored_unverified"}
    scope[PLAN_KEY] = plans
    _validate_plan_identity(scope, records, package=package)
    return replace(plan, request_scope=scope)


def planned_ui_events(scope):
    return {row["behavior_id"]: row["event"] for row in scope.get(PLAN_KEY, {}).values()}


def finalize_source_ui_behavior_scope(plan, *, package):
    """Freeze the reconciled IDs, real state types/owners and runtime obligations."""
    if PLAN_KEY not in plan.request_scope:
        return plan
    scope = deepcopy(plan.request_scope)
    plans, rows = _validate_plan_identity(scope, _records(plan), package=package)
    variables = _variables(plan.structured_sections)
    for receipt in plans.values():
        row = rows[receipt["behavior_id"]]
        selected = {field: list(row.get(field, ())) for field in _FIELDS}
        names = set(selected["state_reads"]) | set(selected["state_writes"])
        if not names <= variables.keys():
            raise ValueError("SOURCE_UI_STATE_CANONICAL_DECLARATION_MISSING")
        bindings = scope.get("behavior_state_bindings", {})
        for decision in receipt["decisions"]:
            name, kind = decision["name"], decision["kind"]
            binding = bindings.get(name, {})
            if kind != "runtime":
                if binding.get("binding") == "world_state":
                    kind = "runtime"
                elif binding.get("state_name"):
                    name = binding["state_name"]
            prefix = "runtime_" if kind == "runtime" else ""
            for mode in ("read", "write"):
                if decision["access"] in (mode, "read_write"):
                    if name not in selected[prefix + "state_" + mode + "s"]:
                        raise ValueError("SOURCE_UI_STATE_PLAN_DEPENDENCY_LOST: " + decision["name"])
        receipt["resolved"] = selected
        receipt["state_declarations"] = {name: _digest(variables[name]) for name in sorted(names)}
        receipt["runtime_verified"] = False
    return replace(plan, request_scope=scope)


def feature_ui_plan_bindings(plan, callbacks):
    plans = plan.request_scope.get(PLAN_KEY)
    if plans is None:
        return None
    selected = {}
    for callback in callbacks:
        key = callback["action_id"]
        receipt = plans.get(key)
        if not receipt or "resolved" not in receipt:
            raise ValueError("SOURCE_UI_STATE_PLAN_NOT_FINALIZED: " + key)
        selected[key] = receipt
    return selected


def validated_ui_plan_rows(bindings, callbacks, behaviors):
    if BINDING_KEY not in bindings:
        return None
    plans = json.loads(bindings[BINDING_KEY])
    if not isinstance(plans, dict) or set(plans) != {row["action_id"] for row in callbacks}:
        raise ValueError("SOURCE_UI_STATE_PLAN_ACTION_COVERAGE_DRIFT")
    state = _variables({"state_model": json.loads(bindings.get("shared_state_contract_json") or "{}")})
    rows = {row["behavior_id"]: row for row in behaviors}
    result = {}
    claimed = set()
    for callback in callbacks:
        key = callback["action_id"]
        receipt = plans[key]
        owner = receipt.get("behavior_id")
        row = rows.get(owner)
        exact_event = {k: v for k, v in callback.items()
                       if k not in {"source_ui_record", "parent_requirement_id"}}
        if (row is None or owner in claimed
                or row.get("requirement_id") != callback["source_requirement_id"]
                or receipt.get("record_sha256") != _digest(callback["source_ui_record"])
                or receipt.get("event") != exact_event
                or receipt.get("resolved") != {field: list(row.get(field, ())) for field in _FIELDS}):
            raise ValueError("SOURCE_UI_STATE_PLAN_BEHAVIOR_DRIFT: " + key)
        names = set(row.get("state_reads", ())) | set(row.get("state_writes", ()))
        if (not names <= state.keys() or receipt.get("state_declarations") !=
                {name: _digest(state[name]) for name in sorted(names)}):
            raise ValueError("SOURCE_UI_STATE_PLAN_DECLARATION_DRIFT: " + key)
        claimed.add(owner)
        result[key] = row
    return result
