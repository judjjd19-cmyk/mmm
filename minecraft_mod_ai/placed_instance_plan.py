"""Close physical state ownership across all consumers of one placed-instance family.

Planning supplies bounded roles, coordinate relations and local access edges. The
host verifies the complete field/consumer closure and derives storage from the
existing sampled owner receipt. There are no feature names or prompt templates.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import replace

from jsonschema import Draft202012Validator

from .block_instance_sampling_plan import checked_sampling_plan, receipt_blocks
from .placed_instance_state_runtime import validate_fields
from .source_occurrence_integrity import occurrence_family
from .source_behavior_presentation import presentation_behavior_ids

KEY = "placed_instance_state_contracts"
BINDING = KEY + "_json"
MODES = ("update", "create", "remove", "after_remove")
POSITIONS = ("callback_block", "above_callback_block", "hit_face_adjacent")


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _source(row):
    return {key: row.get(key, "") for key in ("behavior_id", "requirement_id",
                "source_quote", "intent", "trigger", "effects")}


def _variables(plan):
    return plan.structured_sections.get("state_model", {}).get("specification", {}).get("variables", ())


def _state_names(row):
    return set(row.get("state_reads", ())) | set(row.get("state_writes", ()))


def _mentions(value, names):
    if isinstance(value, Mapping):
        return any(_mentions(k, names) or _mentions(v, names) for k, v in value.items())
    if isinstance(value, (tuple, list)):
        return any(_mentions(v, names) for v in value)
    return isinstance(value, str) and value in names


def _typed_worksheet_mentions(value, names):
    """A transition's symbolic from/to label is not a state storage reference."""
    if isinstance(value, Mapping):
        if value.get("kind") == "state_ref" and value.get("name") in names:
            return True
        if "operator" in value and value.get("target") in names:
            return True
        return any(_typed_worksheet_mentions(v, names) for v in value.values())
    if isinstance(value, (tuple, list)):
        return any(_typed_worksheet_mentions(v, names) for v in value)
    return False


def _family_fields(rows, candidates, block_fields):
    """Shared inputs stay in their existing store. Shared writes require one owner."""
    required = set().union(*(_state_names(r) for r in candidates)) & block_fields
    external = set().union(*(_state_names(r) for r in rows if r not in candidates))
    written = {name for row in rows for name in row.get("state_writes", ())}
    return set() if required & external & written else required - external


def _groups(plan):
    selected = checked_sampling_plan(plan)
    if not selected:
        return []
    rows = plan.request_scope.get("behavior_requirements", ())
    variables = _variables(plan)
    declarations = {v["name"]: v for v in variables}
    block_fields = {v["name"] for v in variables if v.get("owner") == "block"}
    by_requirement = {}
    for bid, receipt in selected.items():
        rid = receipt["requirement_id"]
        by_requirement.setdefault(rid, {}).setdefault(receipt_blocks(receipt), []).append(bid)
    result = []
    used = set()
    for rid, families in sorted(by_requirement.items()):
        # Multiple different owner sets are not automatically the same state.
        # Keep the old backend unless the graph has one unambiguous family.
        if len(families) != 1:
            continue
        blocks, sampled = next(iter(families.items()))
        candidates = [r for r in rows if r.get("requirement_id") == rid
                      and r.get("source_status", "grounded") == "grounded"]
        required = _family_fields(rows, candidates, block_fields)
        if not required:
            continue
        if required & used:
            raise ValueError("PLACED_STATE_MULTIPLE_OWNER_FAMILIES")
        # Typed host functions, state worksheets and client projection may
        # bypass feature callbacks. Do not silently migrate their storage.
        names = required | {"block." + n for n in required} | {"block:" + n for n in required}
        if _mentions(plan.typed_plan_ir.get("functions", ()), names):
            continue
        spec = plan.structured_sections["state_model"]["specification"]
        if _typed_worksheet_mentions({k: v for k, v in spec.items()
                                      if k not in {"variables", "inapplicable_concerns"}}, names):
            continue
        if getattr(plan, "existing_input_sha256", ""):
            # Existing published state needs an explicit save migration.
            continue
        from .placed_instance_state_runtime import TYPES
        if any(declarations[n].get("type") not in TYPES for n in required):
            continue  # collections need an independently checked codec
        fields = validate_fields(sorted(required), variables)
        used.update(fields)
        result.append({"requirement_id": rid, "blocks": list(blocks),
                       "sampled": sorted(sampled), "fields": list(fields),
                       "declarations": [deepcopy(declarations[n]) for n in fields],
                       "rows": candidates})
    return result


def _eligible(row, group, plan):
    bid = row["behavior_id"]
    if bid in group["sampled"]:
        return ("update",)
    if bid in presentation_behavior_ids(plan.request_scope) or row.get("source_site_ref"):
        return ()
    # Physical action vs arbitrary GUI/command is a semantic source property.
    from .autonomous_native_partition import break_owner
    if break_owner(plan.request_scope, bid) is not None:
        return ("after_remove",)
    if occurrence_family(row) in {"block_use", "block_attack", "block_break"}:
        return ("update", "create", "remove")
    return ()


def _validate_decision(row, group, decision, plan):
    modes = _eligible(row, group, plan)
    mode, pos = decision["mode"], decision["position"]
    reads = decision["reads"]
    accessed = _state_names(row) & set(group["fields"])
    if (not isinstance(reads, list) or reads != sorted(set(reads))
            or not set(reads) <= set(group["fields"])):
        raise ValueError("PLACED_STATE_READ_EDGE_INVALID")
    if mode == "outside":
        if accessed or reads or pos != "callback_block" or row["behavior_id"] in group["sampled"]:
            raise ValueError("PLACED_STATE_CONSUMER_UNBOUND")
        return
    if (mode not in modes or pos not in POSITIONS
            or (mode != "create" and pos != "callback_block")):
        raise ValueError("PLACED_STATE_OCCURRENCE_MODE_INVALID")


def _sampled_access(router, plan, group, row):
    """Complete access to fields introduced after the original access catalog."""
    from .model_finite_selection import membership_schema, selected_members
    fields = set(group["fields"])
    ports = {"reads": sorted(fields - set(row.get("state_reads", ())))}
    catalog = plan.request_scope.get("approved_state_access_contract")
    if catalog and "variables" in catalog:
        known = {v["name"] for v in catalog["variables"]}
        ports["writes"] = sorted(fields - known - set(row.get("state_writes", ())))
    properties = {key: membership_schema(names) for key, names in ports.items() if names}
    decision = {"mode": "update", "position": "callback_block", "reads": []}
    if properties:
        answer = router.generate_structured_data("planner", [
            {"role": "system", "content": (
                "Complete the approved recurring operation on this same instance. "
                "Select reads for guards and computations, including the old value of "
                "relative updates. Write ports are fields unavailable in the original "
                "catalog. Select only mutations explicitly required by this operation's "
                "effects. Never copy a sibling's writes or invent new effects.")},
            {"role": "user", "content": json.dumps({
                "behavior": row, "fields": group["declarations"],
                "same_instance_lifecycle": group["rows"]}, ensure_ascii=False)}],
            data_name="select_placed_sampled_reads_" + row["behavior_id"],
            parameters={"type": "object", "properties": properties,
                        "required": list(properties), "additionalProperties": False})
        for key in properties:
            decision[key] = selected_members(ports[key], answer[key])
    return decision


def _choose(router, plan, group, row):
    modes = _eligible(row, group, plan)
    if modes == ("after_remove",):
        return {"mode": "after_remove", "position": "callback_block",
                "reads": sorted(set(group["fields"]) - set(row.get("state_reads", ())))}
    if row["behavior_id"] in group["sampled"]:
        return _sampled_access(router, plan, group, row)
    if not modes:
        if _state_names(row) & set(group["fields"]):
            raise ValueError("PLACED_STATE_CONSUMER_SOURCE_REQUIRED: " + row["behavior_id"])
        return {"mode": "outside", "position": "callback_block", "reads": []}
    choices = list(modes)
    if not (_state_names(row) & set(group["fields"])):
        choices.append("outside")
    from .model_finite_selection import membership_schema, selected_members
    fields = sorted(group["fields"])
    branches = []
    for mode in choices:
        properties = {"mode": {"type": "string", "enum": [mode]}}
        if mode == "create":
            properties["position"] = {"type": "string", "enum": list(POSITIONS)}
        if mode != "outside":
            properties["reads"] = membership_schema(fields)
        branches.append({"type": "object", "properties": properties,
                         "required": list(properties), "additionalProperties": False})
    schema = {"anyOf": branches}
    answer = router.generate_structured_data("planner", [
        {"role": "system", "content": (
            "Assign the physical lifetime of the approved placed instance, not a gameplay "
            "theme. create means the action must produce a NEW instance at the specified "
            "position; remove means the action must actually remove that instance; update "
            "means it must retain the same physical owner. outside means this action does "
            "not access, create, or remove this family. For create distinguish the clicked "
            "block from its actual placed position (same, above, or clicked face adjacent). "
            "Set a field read port true ONLY for an additional canonical field read "
            "explicitly needed by the original condition/effect, e.g. a prerequisite "
            "that must observe the same instance. Set all other ports false. "
            "Do not invent a new field, operation, block or Java. A standalone block "
            "interaction with an unrelated target must be outside. Preserve all prior reads/writes.")},
        {"role": "user", "content": json.dumps({
            "behavior": row, "approved_block_family": group["blocks"],
            "canonical_fields": group["declarations"], "other_behaviors": group["rows"],
            "approved_content": [r for r in plan.content_design.get("_content_entities", ())
                                 if r.get("entity_id") in group["blocks"]]}, ensure_ascii=False)}],
        data_name="select_placed_instance_lifetime_" + row["behavior_id"], parameters=schema)
    Draft202012Validator(schema).validate(answer)
    mode = answer["mode"]
    answer = {"mode": mode, "position": answer.get("position", "callback_block"),
              "reads": selected_members(fields, answer["reads"]) if mode != "outside" else []}
    return answer


def _receipt(group, rows, decisions):
    return {"schema": "mmm/placed-instance-state-v1", "requirement_id": group["requirement_id"],
            "blocks": group["blocks"], "fields": group["fields"],
            "declarations_sha256": _digest(group["declarations"]),
            "sampled": group["sampled"],
            "behaviors": {r["behavior_id"]: {"source_sha256": _digest(_source(r)),
                          "accesses": sorted(_state_names(r) & set(group["fields"])),
                          **decisions[r["behavior_id"]]} for r in rows}}


def _restore_actor_link(item, decision):
    from .placed_actor_identity import LINK
    if LINK in item:
        decision[LINK] = item[LINK]


def _check_actor_links(group, entries, plan):
    from .placed_actor_identity import verified_links
    rows = {row["behavior_id"]: row for row in group["rows"]}
    scoped = {bid: {**entry, "blocks": group["blocks"]} for bid, entry in entries.items()}
    verified_links(rows, scoped, _variables(plan), group["sampled"])


def _actor_creator_ids(receipt):
    from .placed_actor_identity import LINK
    return {creator for item in receipt["behaviors"].values()
            for creator in item.get(LINK, {}).get("creates", ())}


def sampled_actor_reads(plan):
    from .placed_actor_identity import LINK
    return {bid: item[LINK]["reads"] for receipt in _validate_receipts(plan).values()
            for bid, item in receipt["behaviors"].items() if LINK in item}


def _actor_capture(receipt, bid):
    from .placed_actor_identity import CAPTURE
    return {CAPTURE: True} if bid in _actor_creator_ids(receipt) else {}


def _validate_receipts(plan):
    saved = getattr(plan, "request_scope", {}).get(KEY, {})
    if not isinstance(saved, dict):
        raise ValueError("PLACED_STATE_CONTRACT_LEDGER_INVALID")
    if not saved:
        return {}
    groups = {g["requirement_id"]: g for g in _groups(plan)}
    if set(saved) - groups.keys():
        raise ValueError("PLACED_STATE_OWNER_FAMILY_DRIFT")
    for rid, receipt in saved.items():
        group = groups[rid]
        rows = group["rows"]
        entries = receipt.get("behaviors", {})
        if set(entries) != {r["behavior_id"] for r in rows}:
            raise ValueError("PLACED_STATE_CONSUMER_GRAPH_DRIFT")
        decisions = {}
        for row in rows:
            item = entries[row["behavior_id"]]
            decision = {k: item[k] for k in ("mode", "position", "reads")}
            _validate_decision(row, group, decision, plan)
            if not set(decision["reads"]) <= set(row.get("state_reads", ())):
                raise ValueError("PLACED_STATE_READ_EDGE_LOST")
            if decision["mode"] in {"create", "remove"} and "block.state" not in row.get("runtime_state_writes", ()):
                raise ValueError("PLACED_STATE_NATIVE_TRANSITION_REQUIRED")
            _restore_actor_link(item, decision)
            decisions[row["behavior_id"]] = decision
        _check_actor_links(group, entries, plan)
        if any(item["mode"] == "after_remove" and "block.state" in
               next(r for r in rows if r["behavior_id"] == bid).get("runtime_state_writes", ())
               for bid, item in decisions.items()):
            creates = [item["position"] for item in decisions.values() if item["mode"] == "create"]
            if not creates or set(creates) != {"above_callback_block"}:
                raise ValueError("PLACED_STATE_SUBSTRATE_INVERSE_UNAVAILABLE")
        if receipt != _receipt(group, rows, decisions):
            raise ValueError("PLACED_STATE_CONTRACT_EVIDENCE_DRIFT")
    return saved


def bind_placed_instance_state(router, plan):
    previous = _validate_receipts(plan)
    groups = [g for g in _groups(plan) if g["requirement_id"] not in previous]
    if not groups or router is None:
        return plan
    scope = deepcopy(plan.request_scope)
    receipts = deepcopy(previous)
    rows = {r["behavior_id"]: r for r in scope["behavior_requirements"]}
    from .block_instance_sampling_plan import KEY as SAMPLING_KEY, bind_sampled_access
    for group in groups:
        decisions = {}
        for row in group["rows"]:
            decision = _choose(router, plan, group, row)
            target = rows[row["behavior_id"]]
            if row["behavior_id"] in group["sampled"]:
                sampled = scope[SAMPLING_KEY]
                sampled[row["behavior_id"]] = bind_sampled_access(
                    target, sampled[row["behavior_id"]], decision["reads"], decision.pop("writes", []))
            elif decision["reads"]:
                target["state_reads"] = list(dict.fromkeys([*target.get("state_reads", ()), *decision["reads"]]))
            if decision["mode"] in {"create", "remove"}:
                # Perform the checked physical mutation before any other
                # declared native effect (e.g. input/output item transfer).
                target["runtime_state_writes"] = list(dict.fromkeys([
                    "block.state", *target.get("runtime_state_writes", ())]))
            decisions[row["behavior_id"]] = decision
        from .placed_actor_identity import bind_actor_reads
        bind_actor_reads(router, group, rows, decisions, _variables(plan))
        receipts[group["requirement_id"]] = _receipt(
            group, [rows[r["behavior_id"]] for r in group["rows"]], decisions)
    scope[KEY] = receipts
    updated = replace(plan, request_scope=scope)
    _validate_receipts(updated)
    return updated


def placed_fields(plan):
    return sorted({name for r in _validate_receipts(plan).values() for name in r["fields"]})


def feature_placed_bindings(plan, requirements):
    receipts = _validate_receipts(plan)
    rows = {row["behavior_id"]: row for row in plan.request_scope.get("behavior_requirements", ())}
    return {bid: {"requirement_id": rid, "blocks": receipt["blocks"],
                  "fields": receipt["fields"], **item, **_actor_capture(receipt, bid),
                  **({"restore_substrate": "block.state" in rows[bid].get("runtime_state_writes", ())}
                     if item["mode"] == "after_remove" else {})}
            for rid, receipt in receipts.items() if rid in requirements
            for bid, item in receipt["behaviors"].items() if item["mode"] != "outside"}
