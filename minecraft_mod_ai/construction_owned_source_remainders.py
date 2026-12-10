"""Reconcile shared original-source envelopes against approved late owners.

The user quote is provenance for the approved requirement, not a second
independent gameplay specification for each decomposed feature. UI/state
planning can bind a real requirement owner after the raw behavior planner
was unable to name one. Keep the original unresolved row as an auditable
envelope; never replace an independent missing mechanic with a fake event.

These are semantic planning receipts, not Java or gameplay PASS receipts.
"""
from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import replace

from .construction_direct_writer import _digest
from .construction_source_remainders import _anchor, _eligible_remainder
from .construction_task import BehaviorRequirement
from .fixed_template_generation import _validate_native_arguments


KEY = "behavior_owned_source_remainders"
_STATUS = "model_adjudicated_runtime_unverified"


def restore_owned_source_remainders(scope):
    """Restore the original evidence before rebuilding/recovering action owners.

    The old receipt may be reused only if its exact semantic input is unchanged.
    A removed action must not leave its requirement absent from the ledger.
    """
    if KEY not in scope:
        return scope
    result = deepcopy(scope)
    receipts = result[KEY]
    if not isinstance(receipts, dict):
        raise ValueError("CONSTRUCTION_OWNED_REMAINDER_LEDGER_INVALID")
    rows = result.get("behavior_requirements")
    if not isinstance(rows, list):
        raise ValueError("CONSTRUCTION_OWNED_REMAINDER_BEHAVIORS_MISSING")
    by_id = {row["behavior_id"]: row for row in rows}
    if len(by_id) != len(rows):
        raise ValueError("CONSTRUCTION_OWNED_REMAINDER_DUPLICATE_BEHAVIOR")
    for bid, receipt in receipts.items():
        raw = receipt.get("source_behavior") if isinstance(receipt, dict) else None
        if (not isinstance(raw, dict) or raw.get("behavior_id") != bid
                or not _eligible_remainder(BehaviorRequirement(**raw))
                or receipt.get("semantic_status") != _STATUS):
            raise ValueError("CONSTRUCTION_OWNED_REMAINDER_RECEIPT_INVALID: " + bid)
        if bid in by_id:
            if by_id[bid] != raw:
                raise ValueError("CONSTRUCTION_OWNED_REMAINDER_SOURCE_DRIFT: " + bid)
        else:
            rows.append(deepcopy(raw))
    return result


def _approved_requirement(row):
    return {
        "requirement_id": row["requirement_id"],
        "statement": row["statement"],
        "implementation_role": row.get("implementation_role"),
        "source_span": row.get("source_span"),
    }


def _validated_action_owners(plan, package):
    from .source_ui_state_planning import (
        PLAN_KEY, _FIELDS, _records, _validate_plan_identity, _variables,
    )

    scope = plan.request_scope
    if not scope.get(PLAN_KEY):
        return {}
    records = _records(plan)
    plans, rows = _validate_plan_identity(scope, records, package=package)
    variables = _variables(plan.structured_sections)
    result = {}
    for key, receipt in plans.items():
        # This stage runs only after the action ABI/state access contract
        # has been finalized. Do not certify a loose UI label or invented ID.
        bid = receipt["behavior_id"]
        row = rows[bid]
        record = records[key]
        if (row.get("source_status", "grounded") != "grounded"
                or "resolved" not in receipt
                or receipt.get("runtime_verified") is not False):
            continue
        resolved = {field: list(row.get(field, ())) for field in _FIELDS}
        names = set(resolved["state_reads"]) | set(resolved["state_writes"])
        if (receipt["resolved"] != resolved or not names <= variables.keys()
                or receipt.get("state_declarations") !=
                    {name: _digest(variables[name]) for name in sorted(names)}):
            raise ValueError("CONSTRUCTION_OWNED_REMAINDER_FINALIZED_OWNER_DRIFT: " + key)
        result.setdefault(row["requirement_id"], []).append({
            "behavior_id": bid,
            "behavior": deepcopy(row),
            "action_id": key,
            "source_action_record": deepcopy(record),
            "record_sha256": receipt["record_sha256"],
            "event": deepcopy(receipt.get("event", receipt.get("occurrence"))),
            "resolved": deepcopy(receipt["resolved"]),
            "state_declarations": deepcopy(receipt.get("state_declarations", {})),
        })
    return result


def _grounded_current_rows(scope, parent, raw):
    """Only genuinely anchored, independent active work can cover this parent.

    Late UI records have their own validated action provenance; a raw
    placeholder, or another requirement's owner, is not sufficient.
    """
    result = []
    for behavior in scope.get("behavior_requirements", ()):
        if (behavior.get("behavior_id") == raw["behavior_id"]
                or behavior.get("requirement_id") != parent["requirement_id"]
                or behavior.get("source_status") != "grounded"
                or not str(behavior.get("trigger") or "").strip()
                or not str(behavior.get("effects") or "").strip()):
            continue
        bounds = _anchor(scope, parent, behavior.get("source_quote", ""))
        if bounds is not None:
            result.append({"behavior": deepcopy(behavior),
                           "source_start": bounds[0], "source_end": bounds[1]})
    return sorted(result, key=lambda item: item["behavior"]["behavior_id"])


def _evidence(scope, raw, owners):
    """Recheck unresolved shared provenance after finalizing action owners.

    Whole envelopes require a same-parent finalized owner. A partial
    remainder may contain a different approved sibling's operations, but
    only if the current parent still has genuine anchored work and the
    overlapping sibling has an independently validated late action owner.
    Semantic adjudication, not character overlap, decides coverage.
    """
    row = BehaviorRequirement(**raw)
    if not _eligible_remainder(row):
        return None
    requirements = {r["requirement_id"]: r for r in scope.get("requirements", ())}
    parent = requirements.get(row.requirement_id)
    if parent is None or parent.get("source_recovery"):
        return None
    span = parent.get("source_span") or {}
    anchor = _anchor(scope, parent, row.source_quote)
    if anchor is None:
        return None
    complete_envelope = row.source_quote.strip() == str(span.get("text") or "").strip()
    siblings = [r for r in requirements.values()
                if r["requirement_id"] != row.requirement_id
                and not r.get("source_recovery")
                and r.get("source_span") == span]
    if not siblings:
        return None
    own = owners.get(row.requirement_id, [])
    if complete_envelope and not own:
        return None
    extra = {}
    if not complete_envelope:
        grounded = _grounded_current_rows(scope, parent, raw)
        # Re-run this decision only after a sibling's late action has been
        # finalized. Earlier reconciliation could not see these real owners.
        sibling_owners = [
            {"approved_requirement": _approved_requirement(sibling),
             "finalized_owners": sorted(owners[sibling["requirement_id"]],
                                        key=lambda item: item["behavior_id"])}
            for sibling in sorted(siblings, key=lambda item: item["requirement_id"])
            if owners.get(sibling["requirement_id"])
        ]
        if not grounded or not sibling_owners:
            return None
        extra = {"coverage_kind": "partial_shared_source_v1",
                 "grounded_current_behaviors": grounded,
                 "finalized_sibling_owners": sibling_owners}
    return {
        **extra,
        "source_behavior": deepcopy(raw),
        "original_request": scope["requested_prompt"],
        "source_start": anchor[0],
        "source_end": anchor[1],
        "approved_requirement": _approved_requirement(parent),
        "other_approved_requirements": [
            _approved_requirement(r) for r in sorted(siblings, key=lambda r: r["requirement_id"])
        ],
        "finalized_requirement_owners": sorted(own, key=lambda item: item["behavior_id"]),
    }


def _receipt(evidence):
    return {
        "source_behavior": deepcopy(evidence["source_behavior"]),
        "source_start": evidence["source_start"],
        "source_end": evidence["source_end"],
        "owner_requirement_id": evidence["approved_requirement"]["requirement_id"],
        "owner_behavior_ids": [row["behavior_id"] for row in evidence["finalized_requirement_owners"]],
        **({"coverage_kind": evidence["coverage_kind"],
            "grounded_current_behavior_ids": [
                item["behavior"]["behavior_id"] for item in evidence["grounded_current_behaviors"]],
            "sibling_owner_behavior_ids": [
                owner["behavior_id"] for item in evidence["finalized_sibling_owners"]
                for owner in item["finalized_owners"]]}
           if evidence.get("coverage_kind") else {}),
        "evidence_sha256": _digest(evidence),
        "semantic_status": _STATUS,
    }


def reconcile_owned_source_remainders(router, plan, *, package):
    """Adjudicate original source against real, finalized requirement owners."""
    restored = restore_owned_source_remainders(plan.request_scope)
    if restored is not plan.request_scope:
        plan = replace(plan, request_scope=restored)
    scope = plan.request_scope
    rows = scope.get("behavior_requirements", ())
    prior = scope.get(KEY, {})
    raw_rows = [row for row in rows if row.get("source_status") == "source_preserved_unresolved"]
    if not raw_rows and not prior:
        return plan
    if not isinstance(prior, dict):
        raise ValueError("CONSTRUCTION_OWNED_REMAINDER_LEDGER_INVALID")
    owners = _validated_action_owners(plan, package)
    accepted = {}
    remaining = []
    for raw in rows:
        if raw.get("source_status") != "source_preserved_unresolved":
            remaining.append(raw)
            continue
        evidence = _evidence(scope, raw, owners)
        if evidence is None:
            remaining.append(raw)
            continue
        bid = raw["behavior_id"]
        proof = _receipt(evidence)
        if prior.get(bid) != proof:
            schema = {"type": "object", "properties": {
                "decision": {"type": "string", "enum": ["SOURCE_REQUIRED", "OWNED"]},
            }, "required": ["decision"], "additionalProperties": False}
            if router is None:
                remaining.append(raw)
                continue
            partial = evidence.get("coverage_kind") == "partial_shared_source_v1"
            response = router.generate_structured_data("planner", [
                {"role": "system", "content": (
                    "Reconcile a partial original-language residual after actual action owners "
                    "were finalized. The same original source span anchors separate approved "
                    "requirements. OWNED requires BOTH: the current requirement's grounded "
                    "behaviors and finalized owners collectively cover its full operations, "
                    "conditions, and results; AND every obligation in the exact residual is "
                    "either covered by those current behaviors, covered by a listed finalized "
                    "sibling owner belonging to its own approved requirement, or non-executable "
                    "request framing. A sibling cannot substitute for missing current work. "
                    "An overlapping source span, similar intent, or interface display is not "
                    "coverage by itself. Any new obligation, missing behavior, or uncertainty "
                    "means SOURCE_REQUIRED. Do not invent code, events or runtime success."
                    if partial else
                    "The original user quote is shared provenance for distinct approved "
                    "requirements. Judge the CURRENT approved requirement, not whether "
                    "one action implements the entire user prompt. The listed finalized "
                    "same-requirement owners are the ONLY possible owners for this decision. "
                    "Choose OWNED only if together their exact triggers and effects cover "
                    "every operation, condition and result of the current requirement, and "
                    "the original shared quote adds no independent obligation absent from "
                    "the current and other approved requirements. Do not count an owner "
                    "from another requirement. If any current operation is missing, the "
                    "owners merely display it, or the original source adds a distinct "
                    "unassigned obligation, choose SOURCE_REQUIRED. Do not invent a new "
                    "event, claim runtime success, or waive an incomplete requirement."
                )},
                {"role": "user", "content": json.dumps(evidence, ensure_ascii=False)},
            ], data_name=("construction_late_source_remainder_coverage" if partial else
                          "construction_owned_source_remainder"), parameters=schema)
            if _validate_native_arguments(response, schema)["decision"] != "OWNED":
                remaining.append(raw)
                continue
        accepted[bid] = proof
        print("CONSTRUCTION_OWNED_SOURCE_REMAINDER: " + json.dumps({
            "behavior_id": bid, "requirement_id": raw["requirement_id"],
            "owner_behavior_ids": proof["owner_behavior_ids"],
        }, ensure_ascii=False), flush=True)
    if remaining == list(rows) and accepted == prior:
        return plan
    updated = deepcopy(scope)
    updated["behavior_requirements"] = remaining
    if accepted:
        updated[KEY] = accepted
    else:
        updated.pop(KEY, None)
    return replace(plan, request_scope=updated)


def validate_owned_source_remainders(plan, *, package):
    """Reject stale delegation at the executable graph boundary, including replay."""
    scope = plan.request_scope
    receipts = scope.get(KEY)
    if receipts is None:
        return
    if not isinstance(receipts, dict):
        raise ValueError("CONSTRUCTION_OWNED_REMAINDER_LEDGER_INVALID")
    owners = _validated_action_owners(plan, package)
    active = {row["behavior_id"] for row in scope.get("behavior_requirements", ())}
    for bid, receipt in receipts.items():
        raw = receipt.get("source_behavior") if isinstance(receipt, dict) else None
        evidence = _evidence(scope, raw, owners) if isinstance(raw, dict) else None
        if (evidence is None or bid in active or bid != raw.get("behavior_id")
                or receipt != _receipt(evidence)):
            raise ValueError("CONSTRUCTION_OWNED_REMAINDER_OWNER_DRIFT: " + bid)
