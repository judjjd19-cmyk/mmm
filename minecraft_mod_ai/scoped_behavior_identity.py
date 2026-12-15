"""Separate logical owner-qualified fields from globally unique storage symbols.

A source-approved common identity may retire conflicting provisional owner
spellings before scalar declaration. Equal spelling alone never merges state.
"""
from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy

from .source_operation_graph import digest as _digest

KEY = "scoped_state_owner_resolutions"


def field_parts(value):
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(value))
    return tuple(re.findall(r"[^\W_]+", spaced.casefold()))


def scoped_state_name(owner, field):
    parts = field_parts(field)
    seed = json.dumps([owner, parts], ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(seed.encode()).hexdigest()[:32]
    prefix = re.sub(r"[^a-zA-Z0-9_]", "_", str(owner))[:20]
    leaf = re.sub(r"[^a-zA-Z0-9_]", "_", "_".join(parts))[:36]
    return "mmm_scope_" + prefix + "_" + leaf + "_" + digest


def storage_name_matches(name, owner, field):
    return name == field or name == scoped_state_name(owner, field)


def conflicting_fields(references, identity):
    owners = {}
    for reference in references:
        qualified = identity(reference)
        if qualified is not None:
            owner, field = qualified
            owners.setdefault(field_parts(field), set()).add(owner)
    return frozenset(field for field, scopes in owners.items() if len(scopes) > 1)


def allocate_qualified_name(qualified, variables, conflicts=()):
    owner, field = qualified
    occupied = {row["name"] for row in variables}
    if field_parts(field) in conflicts or field in occupied:
        return scoped_state_name(owner, field)
    return field


def _matches_logical_field(row, reference, parts, qualified):
    name = field_parts(row["name"])
    owner = row.get("owner", "")
    if qualified:
        return owner == qualified[0] and (
            name == field_parts(qualified[1]) or row["name"] == scoped_state_name(*qualified))
    return (parts == name or parts == field_parts(owner) + name
            or (bool(owner) and row["name"] == scoped_state_name(owner, reference)))


def canonical_targets(reference, variables, identity):
    parts = field_parts(reference)
    if not parts:
        return ()
    qualified = identity(reference)
    return tuple(sorted({row["name"] for row in variables
                         if _matches_logical_field(row, reference, parts, qualified)}))


def logical_field_name(row, reference):
    if row["name"] == scoped_state_name(row.get("owner", ""), reference):
        return reference
    return row["name"]


def allocate_scalar_symbol(name, qualified, variables, conflicts, canonical_targets):
    if qualified is not None:
        if canonical_targets(name, variables):
            raise ValueError("BEHAVIOR_STATE_IDENTIFIER_COLLISION: " + name)
        target = allocate_qualified_name(qualified, variables, conflicts)
    elif re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", name):
        target = name
    else:
        target = "state_" + hashlib.sha256(name.encode()).hexdigest()[:20]
    if target in {row["name"] for row in variables}:
        raise ValueError("BEHAVIOR_STATE_IDENTIFIER_COLLISION: " + name)
    return target


def _source_records(sections, parent, fields):
    result = {}
    pattern = re.compile(r"(?<![A-Za-z0-9_])(?:" +
                         "|".join(re.escape(field) for field in sorted(fields)) +
                         r")(?![A-Za-z0-9_])")
    for section, value in sections.items():
        if not isinstance(value, dict) or not isinstance(value.get("specification"), dict):
            continue
        for concern, rows in value["specification"].items():
            if not isinstance(rows, list):
                continue
            for index, row in enumerate(rows):
                if (isinstance(row, dict) and row.get("source_requirement_id") == parent
                        and pattern.search(json.dumps(row, ensure_ascii=False))):
                    result[f"{section}.{concern}[{index}]"] = deepcopy(row)
    return result


def _use(row, access, reference):
    return {key: deepcopy(row.get(key, "")) for key in
            ("behavior_id", "requirement_id", "intent", "source_quote", "trigger", "effects")} | {
                "access": access, "reference": reference}


def _provisional_accesses(scope, variables, identity, native_reference):
    fields = {}
    for row in scope.get("behavior_requirements", ()):
        if (row.get("source_status", "grounded") != "grounded" or row.get("source_site_ref")):
            continue
        for access in ("state_reads", "state_writes"):
            for reference in row.get(access, ()):
                qualified = identity(reference)
                if qualified is None or native_reference(reference, variables):
                    continue
                fields.setdefault(field_parts(qualified[1]), {}).setdefault(reference, []).append(
                    _use(row, access, reference))
    return fields


def _source_conflict_group(members, requirements, prior, sections, variables,
                           identity, canonical_targets):
    refs = sorted(members)
    if len({identity(ref)[0] for ref in refs}) < 2:
        return None
    if any(ref in prior or canonical_targets(ref, variables) for ref in refs):
        return None
    if not all(any(use["access"] == "state_writes" for use in members[ref]) for ref in refs):
        return None
    parents = {use["requirement_id"] for uses in members.values() for use in uses}
    if len(parents) != 1 or not parents <= requirements.keys():
        return None
    parent = next(iter(parents))
    witnesses = _source_records(sections, parent, {identity(ref)[1] for ref in refs})
    if not witnesses:
        return None
    return {"requirement": deepcopy(requirements[parent]), "members": members,
            "witnesses": witnesses}


def conflict_groups(scope, sections, variables, *, identity, canonical_targets, native_reference):
    """Only provisional fields with one original source may share an owner."""
    prior = scope.get("behavior_state_bindings", {})
    requirements = {row["requirement_id"]: row for row in scope.get("requirements", ())}
    fields = _provisional_accesses(scope, variables, identity, native_reference)
    result = {}
    for members in fields.values():
        group = _source_conflict_group(members, requirements, prior, sections, variables,
                                       identity, canonical_targets)
        if group is not None:
            result[_digest(group)] = group
    return result


def decision_schema(group):
    return {"type": "object", "properties": {
        "resolution": {"type": "string", "enum": [
            "distinct", "source_required", *["share:" + ref for ref in sorted(group["members"])]]},
        "witness": {"type": "string", "enum": sorted(group["witnesses"])},
    }, "required": ["resolution", "witness"], "additionalProperties": False}


def validate_decision(group, decision):
    from jsonschema import Draft202012Validator
    Draft202012Validator(decision_schema(group)).validate(decision)
    if decision["resolution"] == "source_required":
        raise ValueError("BEHAVIOR_STATE_SCOPE_SOURCE_REQUIRED: " + ", ".join(sorted(group["members"])))


def apply_decision(scope, group, decision):
    """Normalize only the original provisional access ports, not effect prose."""
    validate_decision(group, decision)
    if decision["resolution"] == "distinct":
        return False
    target = decision["resolution"].removeprefix("share:")
    rows = {row["behavior_id"]: row for row in scope.get("behavior_requirements", ())}
    changed = False
    for reference, uses in group["members"].items():
        if reference == target:
            continue
        for use in uses:
            row = rows.get(use["behavior_id"])
            access = use["access"]
            if row is None or reference not in row.get(access, ()):
                continue
            if _use(row, access, reference) != use:
                raise ValueError("BEHAVIOR_STATE_SCOPE_ACCESS_DRIFT: " + reference)
            row[access] = list(dict.fromkeys(
                target if value == reference else value for value in row[access]))
            changed = True
    return changed


def _receipt_accesses_valid(members, parent):
    for ref, uses in members.items():
        if not isinstance(uses, list) or not uses:
            return False
        if any(use.get("reference") != ref or use.get("requirement_id") != parent
               or use.get("access") not in {"state_reads", "state_writes"} for use in uses):
            return False
        if not any(use["access"] == "state_writes" for use in uses):
            return False
    return True


def _receipt_group(digest, receipt, scope, sections, identity):
    if not isinstance(receipt, dict) or set(receipt) != {"group", "decision"}:
        raise ValueError("BEHAVIOR_STATE_SCOPE_RECEIPT_INVALID")
    group, decision = receipt["group"], receipt["decision"]
    if not isinstance(group, dict) or set(group) != {"requirement", "members", "witnesses"}:
        raise ValueError("BEHAVIOR_STATE_SCOPE_RECEIPT_INVALID")
    if digest != _digest(group):
        raise ValueError("BEHAVIOR_STATE_SCOPE_RECEIPT_DRIFT")
    identities = [identity(ref) for ref in group["members"]]
    _validate_group_identities(identities)
    validate_decision(group, decision)
    parent = group["requirement"]["requirement_id"]
    if not _receipt_accesses_valid(group["members"], parent):
        raise ValueError("BEHAVIOR_STATE_SCOPE_RECEIPT_ACCESS_INVALID")
    if group["requirement"] not in scope.get("requirements", ()):
        raise ValueError("BEHAVIOR_STATE_SCOPE_REQUIREMENT_DRIFT")
    live = _source_records(sections, parent, {value[1] for value in identities})
    if live.get(decision["witness"]) != group["witnesses"][decision["witness"]]:
        raise ValueError("BEHAVIOR_STATE_SCOPE_WITNESS_DRIFT")
    return group, decision


def _validate_group_identities(identities):
    if (any(value is None for value in identities)
            or len({field_parts(value[1]) for value in identities}) != 1
            or len({value[0] for value in identities}) < 2):
        raise ValueError("BEHAVIOR_STATE_SCOPE_RECEIPT_IDENTITY_DRIFT")


def replay_decisions(scope, sections, identity):
    receipts = scope.get(KEY, {})
    if not isinstance(receipts, dict):
        raise ValueError("BEHAVIOR_STATE_SCOPE_RECEIPT_INVALID")
    changed = False
    for digest, receipt in sorted(receipts.items()):
        group, decision = _receipt_group(digest, receipt, scope, sections, identity)
        changed = apply_decision(scope, group, decision) or changed
    return changed


def _resolve_scope_decision(router, checkpoint, group):
    from .construction_direct_writer import _digest as checkpoint_digest, _read_checkpoint, _save_checkpoint

    identity = checkpoint_digest({"schema": "mmm/scoped-field-resolution-v1", "group": group})
    path = checkpoint.root / "scope-field-decisions" / (identity + ".json") if checkpoint.enabled else None
    cached = _read_checkpoint(path, identity) if path is not None else {}
    if cached:
        answer = json.loads(cached["decision"])
    else:
        answer = router.generate_structured_data(
            "planner", [
                {"role": "system", "content": (
                    "Resolve the ownership of the listed provisional state accesses using the "
                    "exact original requirement and approved source records. Equal names alone "
                    "are not evidence of identity. Select share:<reference> only if every "
                    "listed access refers to one logical value and the chosen owner is "
                    "supported by the selected source witness. Select distinct when the "
                    "source defines independent values on the different scopes. If the "
                    "source does not establish either, select source_required. Never change "
                    "the action, value type, effects or an already-declared variable.")},
                {"role": "user", "content": json.dumps(group, ensure_ascii=False)},
            ], data_name="resolve_scoped_state_identity", parameters=decision_schema(group))
    validate_decision(group, answer)
    if path is not None and not cached:
        _save_checkpoint(path, identity, {"decision": json.dumps(answer, sort_keys=True)})
    return answer


def reconcile_scoped_drafts(router, scope, sections, variables, *,
                            identity, canonical_targets, native_reference):
    """Admit disjoint logical owner groups before allocating provisional state."""
    from .construction_behavior_checkpoint import BehaviorPlanningCheckpoint
    from .construction_journal import JournaledConstructionRouter
    from .parallel_model_tasks import deterministic_model_map

    changed = replay_decisions(scope, sections, identity)
    groups = conflict_groups(scope, sections, variables, identity=identity,
                             canonical_targets=canonical_targets, native_reference=native_reference)
    groups = {key: value for key, value in groups.items() if key not in scope.get(KEY, {})}
    if not groups:
        return changed
    checkpoint = BehaviorPlanningCheckpoint(scope, router)
    decision_router = router.router if isinstance(router, JournaledConstructionRouter) else router
    # Groups contain disjoint fields. Resolve all choices from the immutable
    # source snapshot on measured native slots, then apply the admitted set.
    with checkpoint.claim():
        answers = deterministic_model_map(
            decision_router, tuple(groups.values()),
            lambda group: _resolve_scope_decision(decision_router, checkpoint, group),
            role="planner", thread_name_prefix="scoped-state-identity")
    for (key, group), answer in zip(groups.items(), answers, strict=True):
        apply_decision(scope, group, answer)
        scope.setdefault(KEY, {})[key] = {"group": group, "decision": answer}
    return True
