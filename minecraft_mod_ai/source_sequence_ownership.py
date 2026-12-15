"""Bind explicit source sequences to atomic event owners before Java work.

A sequential description is a dataflow obligation, not a third event. The
host owns source coordinates, access ports and identity; semantic selection
can only choose existing same-requirement occurrences. This is planning
evidence, never a compilation or gameplay-success receipt.
"""
from __future__ import annotations

import json
import re
from copy import deepcopy
from dataclasses import replace

from .compound_runtime_interactions import (
    clock_unit, ordered_trigger_sequence, runtime_occurrence_family, _source_anchors,
    _compound_native_activation,
)
from .construction_direct_writer import _digest
from .fixed_template_generation import _validate_native_arguments

KEY = "ordered_behavior_sequence_owners"
_STATUS = "source_sequence_bound_runtime_unverified"
_FIELDS = ("state_reads", "state_writes", "runtime_state_reads", "runtime_state_writes")
_EFFECT_CUT = re.compile(
    r"(?<=[.!?])\s+(?=(?:when|on|upon|after)\s+[^.;!?\n]{1,240}?"
    r"\b(?:then|subsequently|next)\b)", re.I)
_EFFECT_BODY = re.compile(r"^\s*(?:on|when|upon|after)\s+[^,;.!?\n]{1,280},\s*", re.I)
_COMMAND = re.compile(r"\bcommand\b", re.I)
_ALTERNATIVE = re.compile(r"\s+or\s+", re.I)
_OCCURRENCE_NOUN = re.compile(r"\b(?:interaction|command|click\w*|tick|button|event|submission)\b", re.I)


def sequence_parts(row):
    """Recognize two explicitly ordered activations with distinct effect text."""
    triggers = ordered_trigger_sequence(row.get("trigger"))
    if not triggers or not runtime_occurrence_family(triggers[0]):
        return None
    effect = str(row.get("effects") or "")
    cuts = list(_EFFECT_CUT.finditer(effect))
    if len(cuts) != 1:
        return None
    cut = cuts[0]
    effects = [effect[:cut.start()].strip(), effect[cut.end():].strip()]
    result = []
    for trigger, source_effect in zip(triggers, effects, strict=True):
        prefix = _EFFECT_BODY.match(source_effect)
        if prefix is None or not source_effect[prefix.end():].strip():
            return None
        result.append({"trigger": trigger, "source_effect": source_effect,
                       "body": source_effect[prefix.end():].strip()})
    return result


def _alternative_parts(trigger):
    parts = _ALTERNATIVE.split(trigger)
    return parts if len(parts) > 1 and all(_OCCURRENCE_NOUN.search(p) for p in parts) else [trigger]


def _alternative_count(trigger):
    return len(_alternative_parts(trigger))


def _ports(row):
    return {f"p{i}": {"field": field, "name": name}
            for i, (field, name) in enumerate(
                (field, name) for field in _FIELDS for name in dict.fromkeys(row.get(field, ())))}


def _peer_compatible(activation, peer):
    from .host_action_occurrence import select_original_player_action

    family = runtime_occurrence_family(activation)
    unit = clock_unit(activation)
    actual = runtime_occurrence_family(peer)
    trigger = peer["trigger"]
    if unit:
        return actual == family and clock_unit(trigger) == unit
    if _COMMAND.search(activation):
        return actual != "sampled_world_clock" and bool(_COMMAND.search(trigger))
    if family:
        return actual == family
    return (actual != "sampled_world_clock" and not _COMMAND.search(trigger)
            and (actual is not None or select_original_player_action(peer) is not None))


def _candidates(row, stages, rows):
    peers = [peer for peer in rows
             if peer["behavior_id"] != row["behavior_id"]
             and peer["requirement_id"] == row["requirement_id"]
             and peer.get("source_status", "grounded") == "grounded"
             and peer.get("trigger") and not ordered_trigger_sequence(peer["trigger"])
             and not _compound_native_activation(peer["trigger"])]
    result = []
    for stage in stages:
        alternatives = _alternative_parts(stage["trigger"])
        result.append({peer["behavior_id"]: peer for peer in peers
                       if any(_peer_compatible(part, peer) for part in alternatives)})
    return result


def _covers_alternatives(stage, owners):
    # Each independent activation needs a distinct compatible source port.
    # A bipartite matching checks the modality constraints without assigning
    # a gameplay meaning by textual similarity or duplicate owner count.
    alternatives = _alternative_parts(stage["trigger"])
    assigned = {}
    def match(index, seen):
        for bid, peer in owners.items():
            if bid in seen or not _peer_compatible(alternatives[index], peer):
                continue
            seen.add(bid)
            if bid not in assigned or match(assigned[bid], seen):
                assigned[bid] = index
                return True
        return False
    return all(match(i, set()) for i in range(len(alternatives)))


def _write_stage_authority(row, stages, ports, sections):
    """An exact declared mutation can restrict the stage that owns its write."""
    state = sections.get("state_model", {}).get("specification", {})
    updates = [record for key in ("updates", "transitions") for record in state.get(key, ())
               if record.get("source_requirement_id") == row["requirement_id"]]
    stage_words = [_source_anchors(stage["trigger"]) for stage in stages]
    required = {}
    for key, port in ports.items():
        if not port["field"].endswith("writes"):
            continue
        matches = set()
        for record in updates:
            if not any(change.get("target") == port["name"] for change in record.get("mutation", ())):
                continue
            words = _source_anchors(record.get("trigger"))
            matching = [i for i, available in enumerate(stage_words) if words and words <= available]
            matches.update(matching)
        if len(matches) == 1:
            required[key] = next(iter(matches))
    return required


def _schema(choices, ports):
    fields = {"decision": {"type": "string", "enum": ["bind", "retain"]}}
    port_items = {"type": "string", "enum": sorted(ports)} if ports else {"type": "string"}
    for i, owners in enumerate(choices):
        fields[f"stage{i}"] = {"type": "array", "minItems": 0, "maxItems": len(owners),
                                "items": {"type": "object", "properties": {
                                    "owner": {"type": "string", "enum": sorted(owners)},
                                    "ports": {"type": "array", "uniqueItems": True,
                                              "maxItems": len(ports), "items": port_items}
                                }, "required": ["owner", "ports"], "additionalProperties": False}}
    return {"type": "object", "properties": fields, "required": list(fields),
            "additionalProperties": False}


def _validate_allocation(stages, choices, ports, authority, decision):
    if decision["decision"] == "retain":
        if any(decision[f"stage{i}"] for i in range(len(stages))):
            raise ValueError("SOURCE_SEQUENCE_RETAIN_HAS_OWNERS")
        return None
    used, accesses, allocation = set(), {}, []
    for i, stage in enumerate(stages):
        selected = decision[f"stage{i}"]
        if len(selected) != _alternative_count(stage["trigger"]):
            raise ValueError("SOURCE_SEQUENCE_ACTIVATION_COVERAGE")
        selected_owners = {entry["owner"]: choices[i][entry["owner"]] for entry in selected
                           if entry["owner"] in choices[i]}
        if len(selected_owners) != len(selected) or not _covers_alternatives(stage, selected_owners):
            raise ValueError("SOURCE_SEQUENCE_ALTERNATIVE_OWNER_MISMATCH")
        # Every alternative runs the same source effect body. Its reads
        # must be available on every path, not merely somewhere in the
        # graph. A shared write needs a real common transaction producer;
        # assigning it to just one alternative silently drops the other.
        if len(selected) > 1:
            stage_ports = {key for entry in selected for key in entry["ports"]}
            for key in stage_ports:
                if key not in ports:
                    raise ValueError("SOURCE_SEQUENCE_PORT_UNKNOWN")
                if key in authority and authority[key] != i:
                    raise ValueError("SOURCE_SEQUENCE_WRITE_AUTHORITY_MISMATCH")
                if ports[key]["field"].endswith("writes"):
                    raise ValueError("SOURCE_SEQUENCE_SHARED_WRITE_REQUIRES_COMMON_OWNER")
                if any(key not in entry["ports"] for entry in selected):
                    raise ValueError("SOURCE_SEQUENCE_ALTERNATIVE_READ_MISSING")
        for entry in selected:
            owner = entry["owner"]
            if owner in used or owner not in choices[i]:
                raise ValueError("SOURCE_SEQUENCE_OWNER_NOT_DISTINCT")
            used.add(owner)
            for key in entry["ports"]:
                if key not in ports:
                    raise ValueError("SOURCE_SEQUENCE_PORT_UNKNOWN")
                if key in authority and authority[key] != i:
                    raise ValueError("SOURCE_SEQUENCE_WRITE_AUTHORITY_MISMATCH")
                accesses.setdefault(key, []).append((i, owner))
            allocation.append({"stage": i, "owner": owner, "ports": list(entry["ports"])})
    if set(accesses) != set(ports):
        raise ValueError("SOURCE_SEQUENCE_ACCESS_COVERAGE")
    if any(len(accesses[key]) != 1 for key, port in ports.items() if port["field"].endswith("writes")):
        raise ValueError("SOURCE_SEQUENCE_WRITE_OWNER_AMBIGUOUS")
    return allocation


def _receipt(row, stages, ports, allocation):
    payload = {"source_behavior": deepcopy(row), "stages": stages, "ports": ports,
               "allocation": allocation, "semantic_status": _STATUS}
    return {**payload, "sha256": _digest(payload)}


def validate_ordered_behavior_sequences(plan):
    """Recheck retained source and live owner coverage at the feature boundary."""
    scope = plan.request_scope
    receipts = scope.get(KEY, {})
    active = {row["behavior_id"]: row for row in scope.get("behavior_requirements", ())}
    if not isinstance(receipts, dict):
        raise ValueError("SOURCE_SEQUENCE_LEDGER_INVALID")
    variables = {row["name"] for row in plan.structured_sections.get("state_model", {})
                 .get("specification", {}).get("variables", ()) if "name" in row}
    for bid, receipt in receipts.items():
        raw = receipt.get("source_behavior", {})
        stages = sequence_parts(raw)
        if (bid in active or raw.get("behavior_id") != bid or stages is None
                or receipt != _receipt(raw, stages, _ports(raw), receipt.get("allocation"))):
            raise ValueError("SOURCE_SEQUENCE_RECEIPT_DRIFT: " + bid)
        allocated = receipt["allocation"]
        if not isinstance(allocated, list):
            raise ValueError("SOURCE_SEQUENCE_ALLOCATION_INVALID: " + bid)
        owners = set()
        for entry in allocated:
            owner = active.get(entry["owner"])
            stage = entry["stage"]
            if (type(stage) is not int or not 0 <= stage < len(stages)
                    or entry["owner"] in owners or owner is None
                    or owner["requirement_id"] != raw["requirement_id"]
                    or ordered_trigger_sequence(owner.get("trigger"))
                    or stages[stage]["body"] not in owner.get("effects", "")):
                raise ValueError("SOURCE_SEQUENCE_OWNER_DRIFT: " + bid)
            owners.add(entry["owner"])
            for key in entry["ports"]:
                port = receipt["ports"].get(key)
                if not isinstance(port, dict):
                    raise ValueError("SOURCE_SEQUENCE_PORT_UNKNOWN")
                field, name = port["field"], port["name"]
                if field not in {"state_reads", "state_writes"} or name not in variables:
                    continue
                if name in scope.get("clock_owned_state_policies", {}):
                    # Existing clock authority has its own delegated-writer
                    # verification at the downstream state boundary.
                    continue
                binding = scope.get("behavior_state_bindings", {}).get(name, {})
                targets = {name, binding.get("state_name", name)}
                if not targets.intersection(owner.get(field, ())):
                    raise ValueError("SOURCE_SEQUENCE_LIVE_STATE_PORT_LOST: " + bid + "/" + key)
        choices = _candidates(raw, stages, list(active.values()))
        decision = {"decision": "bind", **{
            f"stage{i}": [{"owner": item["owner"], "ports": item["ports"]}
                          for item in allocated if item["stage"] == i]
            for i in range(len(stages))}}
        _validate_allocation(stages, choices, receipt["ports"],
                             _write_stage_authority(raw, stages, receipt["ports"], plan.structured_sections),
                             decision)


def bind_ordered_behavior_sequences(router, plan):
    """Retire only a fully allocated multi-activation envelope.

    Declined/unsupported decisions keep the original behavior. The callback
    admission gate rejects it instead of inventing an unrelated source site.
    """
    validate_ordered_behavior_sequences(plan)
    if router is None:
        return plan
    scope = deepcopy(plan.request_scope)
    rows = scope.get("behavior_requirements", [])
    protected = {receipt.get("behavior_id") for receipt in scope.get("source_ui_behavior_plan", {}).values()}
    receipts = scope.get(KEY, {})
    changed = False
    for raw in list(rows):
        if (raw.get("source_status", "grounded") != "grounded"
                or raw["behavior_id"] in protected or raw.get("event_binding")
                or raw.get("source_site_ref")):
            continue
        stages = sequence_parts(raw)
        if stages is None:
            continue
        choices = _candidates(raw, stages, rows)
        if any(len(owners) < _alternative_count(stages[i]["trigger"])
               for i, owners in enumerate(choices)):
            continue
        ports = _ports(raw)
        authority = _write_stage_authority(raw, stages, ports, plan.structured_sections)
        schema = _schema(choices, ports)
        result = router.generate_structured_data("planner", [
            {"role": "system", "content": (
                "Allocate each indexed source activation to its existing atomic owner(s). "
                "The supplied stage effects are exact source intervals, not new operations. "
                "Choose bind only if each selected behavior implements that same activation "
                "and transaction, including its guards. Distinct explicit alternatives need "
                "distinct owners; assign every read/write port to its actual consumer/producer. "
                "A write has one stage owner. Respect the declared write-stage constraints. "
                "If any activation, guard, effect or access cannot be assigned, choose retain "
                "with empty stage arrays. Never invent an owner, code, state or event.")},
            {"role": "user", "content": json.dumps({"stages": stages, "candidates": choices,
                "ports": ports, "write_stage_authority": authority}, ensure_ascii=False)},
        ], data_name="source_sequence_owner_allocation", parameters=schema)
        allocation = _validate_allocation(stages, choices, ports, authority,
                                          _validate_native_arguments(result, schema))
        if allocation is None:
            continue
        owners = {row["behavior_id"]: row for row in rows}
        for entry in allocation:
            owner = owners[entry["owner"]]
            body = stages[entry["stage"]]["body"]
            if body not in owner["effects"]:
                owner["effects"] += "\nApproved obligation of this same occurrence (not an additional transaction):\n" + body
            for key in entry["ports"]:
                port = ports[key]
                field, name = port["field"], port["name"]
                owner[field] = list(dict.fromkeys([*owner.get(field, ()), name]))
        rows.remove(raw)
        receipts[raw["behavior_id"]] = _receipt(raw, stages, ports, allocation)
        changed = True
    if not changed:
        return plan
    scope[KEY] = receipts
    result = replace(plan, request_scope=scope)
    validate_ordered_behavior_sequences(result)
    return result
