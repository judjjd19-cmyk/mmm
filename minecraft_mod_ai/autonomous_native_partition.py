"""Project explicitly deferred physical effects onto their own native callback.

The approved algorithm must have a unique explicit break outcome. The
automatic operation and later break retain their exact effect slices,
original condition, and immutable source evidence. No entity or recipe
identity is part of this compiler.
"""
from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from dataclasses import replace

KEY = "autonomous_native_partitions"
_BREAK = re.compile(r"\b(?:on|upon|after)\s+(?:a\s+)?(?:block\s+)?break(?:ing)?\b", re.I)
_BROKEN = re.compile(r"\b(?:if|when|after)\b[^.;]{0,150}\b(?:broken|mined|harvested)\b", re.I)
_POSITIVE = re.compile(r"\b(?:a|the)\s+(?:harvest|break|mining|breaking)\s+action\b", re.I)
_NEGATIVE = re.compile(r"\s+and\s+(?=no\s+[^.;]{1,160}\b(?:on|upon|after)\s+(?:an?\s+)?(?:attempted\s+)?(?:harvest|break|mining)\b)", re.I)
_INVENTORY = re.compile(r"\bplayer(?:'s|’s)?\s+inventory\b", re.I)
_RESTORE = re.compile(r"\b(?:return|restore|reset|revert)\w*\s+(?:the\s+)?(?:underlying\s+)?(?:tile|substrate|ground|base)\b[^.;]{0,96}\bstate\b", re.I)


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    separators=(",", ":")).encode()).hexdigest()


def break_branch(branch):
    positive = str(branch.get("on_true") or "").rsplit(";", 1)[-1].strip()
    negative = str(branch.get("on_false") or "").rsplit(";", 1)[-1].strip()
    predicate = str(branch.get("predicate") or "").strip()
    if not predicate or not _BREAK.search(positive) or not _BROKEN.search(negative):
        return None
    return {"predicate": predicate, "positive": positive, "negative": negative}


def split_effects(text):
    """Move positive/negative physical effects, preserving their guards."""
    auto, action = [], []
    for part in re.split(r"(?<=[.!?])\s+|\n+", str(text or "").strip()):
        if _POSITIVE.search(part):
            action.append(part)
            continue
        negative = _NEGATIVE.search(part)
        if negative:
            head = part[:negative.start()].rstrip(" ,")
            condition = head.partition(",")[0]
            if not re.match(r"^\s*(?:if|when|unless)\b", condition, re.I) or condition == head:
                return None
            auto.append(head.rstrip(".") + ".")
            action.append(condition + ", " + part[negative.end():])
        else:
            auto.append(part)
    if len(action) != 2 or not auto or not _INVENTORY.search(action[0]):
        return None
    return " ".join(auto), " ".join(action)


def _projection(original, index, branch):
    parts, slices = break_branch(branch), split_effects(original.get("effects"))
    if parts is None or slices is None:
        return None
    auto, action = slices
    identity = "behavior_" + _digest([original["behavior_id"], index, parts, "native_break"])[:20]
    action += "\nApproved break predicate: " + parts["predicate"]
    action += "\nApproved positive break effect: " + parts["positive"]
    action += "\nApproved negative break effect: " + parts["negative"]
    restore = bool(_RESTORE.search(action))
    return auto, action, identity, restore


def validate_partitions(plan):
    scope = plan.request_scope
    rows = {r["behavior_id"]: r for r in scope.get("behavior_requirements", ())}
    branches = plan.structured_sections.get("algorithm", {}).get("specification", {}).get("branches", ())
    for bid, receipt in scope.get(KEY, {}).items():
        original = receipt["original_behavior"]
        index = receipt["source_branch_index"]
        if (original["behavior_id"] != bid or receipt["original_sha256"] != _digest(original)
                or not 0 <= index < len(branches) or _digest(branches[index]) != receipt["source_branch_sha256"]
                or branches[index].get("source_requirement_id") != original["requirement_id"]):
            raise ValueError("AUTONOMOUS_NATIVE_SOURCE_DRIFT: " + bid)
        projected = _projection(original, index, branches[index])
        if projected is None:
            raise ValueError("AUTONOMOUS_NATIVE_PROJECTION_DRIFT: " + bid)
        auto, action, identity, restore = projected
        current, native = rows.get(bid, {}), rows.get(identity, {})
        if (receipt["break_behavior_id"] != identity or receipt["restore_substrate"] != restore
                or current.get("intent") != auto or current.get("effects") != auto
                or native.get("intent") != action or native.get("effects") != action
                or native.get("trigger") != "Player breaks the placed block instance."
                or any(r.get("requirement_id") != original["requirement_id"]
                       or r.get("source_quote") != original["source_quote"] for r in (current, native))
                or native.get("state_writes")
                or not set(original.get("state_reads", ())) <= set(current.get("state_reads", ()))
                or not set(original.get("state_writes", ())) <= set(current.get("state_writes", ()))
                or not set(original.get("state_reads", ())).union(original.get("state_writes", ())) <= set(native.get("state_reads", ()))
                or set(native.get("runtime_state_writes", ())) !=
                    ({"player.inventory", "block.state"} if restore else {"player.inventory"})):
            raise ValueError("AUTONOMOUS_NATIVE_EXECUTION_DRIFT: " + bid)


def partition_autonomous_breaks(plan):
    from .block_instance_day_cadence import daily_evidence
    from .source_occurrence_integrity import occurrence_family

    validate_partitions(plan)
    scope = deepcopy(plan.request_scope)
    rows = scope.get("behavior_requirements", [])
    receipts = scope.setdefault(KEY, {})
    branches = plan.structured_sections.get("algorithm", {}).get("specification", {}).get("branches", ())
    variables = {v["name"]: v for v in plan.structured_sections.get("state_model", {}).get(
        "specification", {}).get("variables", ())}
    claimed = {r.get("behavior_id") for r in scope.get("source_ui_behavior_plan", {}).values()}
    affected, retired, additions = set(), set(), []
    for row in rows:
        bid, rid = row["behavior_id"], row["requirement_id"]
        if (bid in claimed or bid in receipts or not daily_evidence(row)
                or row.get("runtime_state_writes") or rid in affected):
            continue
        if any(other["requirement_id"] == rid and occurrence_family(other) == "block_break"
               for other in rows):
            continue
        witnesses = [(i, branch) for i, branch in enumerate(branches)
                     if branch.get("source_requirement_id") == rid and break_branch(branch)]
        if len(witnesses) != 1 or not any(variables.get(name, {}).get("owner") == "block"
                                        for name in row.get("state_writes", ())):
            continue
        index, branch = witnesses[0]
        projected = _projection(row, index, branch)
        if projected is None:
            continue
        auto, action, identity, restore = projected
        if any(other["behavior_id"] == identity for other in rows):
            raise ValueError("AUTONOMOUS_NATIVE_ID_COLLISION")
        original = deepcopy(row)
        row["intent"] = row["effects"] = auto
        # Only the activation's later physical effects changed. The exact
        # prior physical sampling family is still authoritative if its
        # old receipt matches the original operation bytes.
        from .block_instance_sampling_plan import receipt_matches, receipt_blocks, _group_receipt, _receipt
        sampling = scope.get("block_instance_sampling", {})
        prior = sampling.get(bid)
        if prior is not None:
            if receipt_matches(original, prior):
                sampling[bid] = (_group_receipt(row, receipt_blocks(prior)) if "blocks" in prior
                                 else _receipt(row, prior["block"]))
            else:
                sampling.pop(bid, None)
        reads = list(dict.fromkeys([*original.get("state_reads", ()),
                                    *original.get("state_writes", ())]))
        additions.append({
            "behavior_id": identity, "requirement_id": rid, "source_quote": original["source_quote"],
            "intent": action, "trigger": "Player breaks the placed block instance.",
            "effects": action, "source_status": "grounded",
            "state_reads": reads, "state_writes": [],
            "runtime_state_writes": ["player.inventory"] + (["block.state"] if restore else [])})
        receipts[bid] = {"original_behavior": original, "original_sha256": _digest(original),
                         "source_branch_index": index, "source_branch_sha256": _digest(branch),
                         "break_behavior_id": identity, "restore_substrate": restore}
        affected.add(rid)
        retired.add(bid)
    if not additions:
        return plan
    rows.extend(additions)
    for key in ("native_inventory_transaction_contracts",
                "behavior_execution_owners", "clock_behavior_delegations"):
        table = scope.get(key, {})
        if isinstance(table, dict):
            for identity in retired:
                table.pop(identity, None)
    for rid in affected:
        scope.get("placed_instance_state_contracts", {}).pop(rid, None)
    result = replace(plan, request_scope=scope)
    validate_partitions(result)
    return result


def break_owner(scope, behavior_id):
    return next((r for r in scope.get(KEY, {}).values() if r["break_behavior_id"] == behavior_id), None)
