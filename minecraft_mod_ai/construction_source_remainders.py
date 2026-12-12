"""Keep original-language request remainders out of the executable graph.

A feature's source span can legitimately be the same as another feature's
span (e.g. a single multilingual compound request). Unclaimed characters
are not by themselves evidence of a distinct runtime occurrence.
"""
from __future__ import annotations

import json
import re

from .fixed_template_generation import _validate_native_arguments


AUDIT_KEY = "behavior_source_remainders"


def _anchor(scope, requirement, quote):
    """Return an unambiguous absolute span in the original prompt."""
    prompt = scope.get("requested_prompt")
    span = requirement.get("source_span") or {}
    start, end, text = span.get("start"), span.get("end"), span.get("text")
    if (not isinstance(prompt, str) or not isinstance(text, str)
            or type(start) is not int or type(end) is not int
            or not 0 <= start < end <= len(prompt) or prompt[start:end] != text):
        return None
    words = quote.split()
    if not words:
        return None
    matches = list(re.finditer(r"\s+".join(re.escape(word) for word in words), text))
    if len(matches) != 1:
        return None
    match = matches[0]
    return start + match.start(), start + match.end()


def _overlaps(a, b):
    return a is not None and b is not None and max(a[0], b[0]) < min(a[1], b[1])


def _eligible_remainder(row):
    return (row.source_status == "source_preserved_unresolved"
            and not row.trigger.strip() and not row.event_binding
            and not (row.state_reads or row.state_writes
                     or row.runtime_state_reads or row.runtime_state_writes)
            and row.intent.strip() == row.source_quote.strip()
            and row.effects.strip() == row.source_quote.strip())


DELEGATED = "delegated_to_canonical_requirement"


def _reviewed_scope_anchors(scope):
    """Use only a prior reviewed canonical requirement ledger, not prose overlap.

    The coverage review precedes behavior authoring, so its unresolved digest
    may legitimately differ. The reviewed source and requirement identities
    must still match exactly. This delegates source responsibility, not proof
    of any implementation or semantic completeness of an individual callback.
    """
    from .request_scope_coverage import KEY, _canonical_scope, _receipt

    prompt = scope.get("requested_prompt")
    if not _canonical_scope(scope, prompt):
        return False
    saved = scope.get(KEY)
    if not isinstance(saved, dict):
        return False
    expected = _receipt(scope)
    return all(saved.get(key) == expected[key] for key in (
        "schema", "source_sha256", "requirements_sha256", "status"))


def _covers_source(prompt, interval, bounds):
    """Every substantive character needs an anchored owner."""
    return all(not prompt[i].isalnum() or any(left <= i < right for left, right in bounds)
               for i in range(*interval))


def _exact_requirement_delegation(scope, row, anchor, requirements, grounded, behaviors):
    """A raw remainder exactly owned by a narrower, independently reviewed feature.

    A broad quote by itself is never sufficient. Both requirements must have
    real grounded behavior, the narrower owner must have no unresolved rows,
    and the entire raw interval must be its canonical source anchor. Never
    erase an independent feature or choose arbitrarily among multiple owners.
    """
    if anchor is None or not _reviewed_scope_anchors(scope):
        return None
    parent_span = requirements[row.requirement_id]["source_span"]
    parent_bounds = (parent_span["start"], parent_span["end"])
    if anchor == parent_bounds or not (parent_bounds[0] <= anchor[0] < anchor[1] <= parent_bounds[1]):
        return None
    own = [(item, bounds) for item, bounds in grounded if item.requirement_id == row.requirement_id]
    if not own or any(_overlaps(anchor, bounds) for _, bounds in own):
        return None
    prompt = scope["requested_prompt"]
    if not _covers_source(prompt, parent_bounds, [anchor, *(bounds for _, bounds in own)]):
        return None
    owners = []
    for rid, requirement in requirements.items():
        if rid == row.requirement_id:
            continue
        span = requirement.get("source_span") or {}
        if (span.get("start"), span.get("end")) != anchor:
            continue
        if any(item.requirement_id == rid and item.source_status != "grounded" for item in behaviors):
            continue
        owned = [(item, bounds) for item, bounds in grounded if item.requirement_id == rid]
        if not owned or not any(item.trigger.strip() or item.event_binding for item, _ in owned):
            continue
        if not _covers_source(prompt, anchor, [bounds for _, bounds in owned]):
            continue
        owners.append((rid, owned))
    if len(owners) != 1:
        return None
    rid, owned = owners[0]
    return {
        "source_behavior": row.to_dict(),
        "source_start": anchor[0], "source_end": anchor[1],
        "disposition": DELEGATED,
        "owner_requirement_id": rid,
        "owner_behavior_ids": sorted(item.behavior_id for item, _ in owned),
        "owner_source_start": anchor[0], "owner_source_end": anchor[1],
        "semantic_status": "reviewed_requirement_ownership_runtime_unverified",
    }


def _restore_delegated_rows(scope, behaviors):
    """Recheck every delegated envelope on replay against current owners."""
    from .construction_task import BehaviorRequirement

    rows = list(behaviors)
    existing = {row.behavior_id: row for row in rows}
    audit = []
    for record in scope.get(AUDIT_KEY, ()):
        if record.get("disposition") != DELEGATED:
            audit.append(record)
            continue
        raw = BehaviorRequirement(**record["source_behavior"])
        if not _eligible_remainder(raw):
            raise ValueError("CONSTRUCTION_DELEGATED_SOURCE_INVALID: " + raw.behavior_id)
        if raw.behavior_id in existing:
            if existing[raw.behavior_id].to_dict() != raw.to_dict():
                raise ValueError("CONSTRUCTION_DELEGATED_SOURCE_DRIFT: " + raw.behavior_id)
        else:
            rows.append(raw)
            existing[raw.behavior_id] = raw
    return rows, audit


def reconcile_source_remainders(scope, behaviors, router):
    """Adjudicate only raw residual text using the full grounded owner ledger.

    Raw per-requirement checkpoints remain immutable. A derived planning audit
    preserves the exact original row and source interval. A semantic decision
    is not a runtime receipt; all real owners still need code and play tests.
    Uncertain or unanchored fragments stay unresolved, never get fake events.
    """
    behaviors, audit = _restore_delegated_rows(scope, behaviors)
    requirements = {r["requirement_id"]: r for r in scope.get("requirements", ())}
    grounded = []
    for row in behaviors:
        if row.source_status != "grounded" or row.requirement_id not in requirements:
            continue
        anchor = _anchor(scope, requirements[row.requirement_id], row.source_quote)
        if anchor is not None:
            grounded.append((row, anchor))
    result = []
    for row in behaviors:
        # A previously delegated complete envelope is restored before replay
        # and must be decided against the finalized owner, not an early quote.
        if (row.behavior_id in scope.get("behavior_owned_source_remainders", {})
                or not _eligible_remainder(row) or row.requirement_id not in requirements):
            result.append(row)
            continue
        parent = requirements[row.requirement_id]
        anchor = _anchor(scope, parent, row.source_quote)
        delegated = _exact_requirement_delegation(scope, row, anchor, requirements, grounded, behaviors)
        if delegated is not None:
            audit.append(delegated)
            print("CONSTRUCTION_SOURCE_REMAINDER_DELEGATED: " + json.dumps({
                "behavior_id": row.behavior_id,
                "owner_requirement_id": delegated["owner_requirement_id"],
                "owner_behavior_ids": delegated["owner_behavior_ids"],
            }), flush=True)
            continue
        if router is None:
            result.append(row)
            continue
        own = [(r, bounds) for r, bounds in grounded
               if r.requirement_id == row.requirement_id]
        # Never waive an entire independently requested feature just because
        # another feature quotes the same sentence.
        if anchor is None or not own:
            result.append(row)
            continue
        other = [(r, bounds) for r, bounds in grounded
                 if r.requirement_id != row.requirement_id and _overlaps(anchor, bounds)]
        choices = {"SOURCE_REQUIRED": None}
        if other:
            for owner, bounds in other:
                choices["COVERED_PLUS_CONTEXT:" + owner.behavior_id] = (
                    "covered_by_grounded_behavior", owner, bounds)
        else:
            for owner, bounds in own:
                choices["CONTEXT_ONLY:" + owner.behavior_id] = (
                    "non_executable_context", owner, bounds)
        schema = {"type": "object", "properties": {
            "decision": {"type": "string", "enum": list(choices)},
        }, "required": ["decision"], "additionalProperties": False}
        evidence = [
            {"behavior_id": r.behavior_id, "requirement_id": r.requirement_id,
             "requirement": requirements[r.requirement_id]["statement"],
             "source_quote": r.source_quote, "source_start": bounds[0],
             "source_end": bounds[1], "intent": r.intent, "effects": r.effects}
            for r, bounds in (*own, *other)
        ]
        response = router.generate_structured_data("planner", [
            {"role": "system", "content": (
                "Classify the entire exact source remainder, not merely its last words. "
                "The original request and separate canonical requirements are authoritative. "
                "CONTEXT_ONLY means the whole remainder is request framing, grammar or "
                "non-executable wording and adds NO gameplay obligation. "
                "COVERED_PLUS_CONTEXT means every gameplay obligation in the remainder "
                "is already explicitly owned by the selected overlapping grounded behavior; "
                "any uncovered words are only non-executable framing. An overlapping quote "
                "alone is not semantic coverage. Do not waive independent mechanics, "
                "constraints, conditions or outcomes. If any new obligation or uncertainty "
                "remains, select SOURCE_REQUIRED. Do not invent an event or code."
            )},
            {"role": "user", "content": json.dumps({
                "original_request": scope["requested_prompt"],
                "current_requirement": parent["statement"],
                "source_remainder": row.source_quote,
                "source_start": anchor[0], "source_end": anchor[1],
                "grounded_owner_candidates": evidence,
            }, ensure_ascii=False)},
        ], data_name="construction_source_remainder_disposition", parameters=schema)
        decision = _validate_native_arguments(response, schema)["decision"]
        selected = choices[decision]
        if selected is None:
            result.append(row)
            continue
        disposition, owner, bounds = selected
        audit.append({
            "source_behavior": row.to_dict(),
            "source_start": anchor[0], "source_end": anchor[1],
            "disposition": disposition, "owner_behavior_id": owner.behavior_id,
            "owner_requirement_id": owner.requirement_id,
            "owner_source_start": bounds[0], "owner_source_end": bounds[1],
            "semantic_status": "model_adjudicated_runtime_unverified",
        })
        print("CONSTRUCTION_SOURCE_REMAINDER: " + json.dumps({
            "behavior_id": row.behavior_id, "disposition": disposition,
            "owner_behavior_id": owner.behavior_id,
        }, ensure_ascii=False), flush=True)
    if audit:
        scope[AUDIT_KEY] = audit
    else:
        scope.pop(AUDIT_KEY, None)
    return tuple(result)

def needs_source_remainder_recompile(design):
    """Detect stale executable bindings in an archived CompleteProposal.

    Inspect canonical input bindings, not arbitrary occurrences of the status
    string in documentation or the preserved source audit. A saved execution
    graph bypasses behavior planning unless the API explicitly re-lowers it.
    """
    for job in design.get("_artifact_jobs") or ():
        canonical = (job.get("deterministic_inputs") or {}).get("_canonical_inputs") or {}
        for item in canonical.values():
            if not isinstance(item, dict):
                continue
            bindings = item.get("bindings") or {}
            raw = bindings.get("construction_behaviors_json")
            if raw is None:
                continue
            rows = json.loads(raw)
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise ValueError("CONSTRUCTION_BEHAVIOR_LEDGER_INVALID")
            if any(row.get("source_status") == "source_preserved_unresolved" for row in rows):
                return True
    return False
