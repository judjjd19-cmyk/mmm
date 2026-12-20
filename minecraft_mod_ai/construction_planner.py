"""Turn preserved requirements into small semantic work, not whole-class requests."""
from __future__ import annotations

import hashlib
import json
import re

from .construction_task import BehaviorRequirement, ConstructionTask, validate_task_graph
from .fixed_template_generation import _validate_native_arguments
from .construction_trigger_provenance import preserve_grounded_trigger
from .token_budgeted_text import token_budgeted_array, token_budgeted_text


_BEHAVIOR_ROW = {"type": "object", "properties": {
    "status": {"type": "string", "enum": ["behavior"]},
    "intent": token_budgeted_text({"type": "string"}),
    "source_quote": token_budgeted_text({"type": "string"}),
    "trigger": token_budgeted_text({"type": "string"}),
    "effects": token_budgeted_text({"type": "string"}),
    "state_reads": token_budgeted_array(token_budgeted_text()),
    "state_writes": token_budgeted_array(token_budgeted_text()),
}, "required": ["status", "intent", "source_quote", "trigger", "effects", "state_reads", "state_writes"],
    "additionalProperties": False}


# Constrain the decoder itself. A completion has no free text or state ports.
# Keep the discriminant first so the sampler commits to a single variant.
_TERMINAL_STATUS = {"type": "string", "enum": ["complete"]}
_BEHAVIOR_SCHEMA = {"anyOf": [
    _BEHAVIOR_ROW,
    {"type": "object", "properties": {"status": _TERMINAL_STATUS},
     "required": ["status"], "additionalProperties": False},
]}
_LEGACY_TERMINAL = {**_BEHAVIOR_ROW, "properties": {
    **_BEHAVIOR_ROW["properties"], "status": _TERMINAL_STATUS}}


def _behavior_page(candidate):
    # Older direct providers returned all six empty placeholders. Never strip
    # a substantive field, even when every source character was already used.
    if isinstance(candidate, dict) and candidate.get("status") == "complete" and len(candidate) > 1:
        row = _validate_native_arguments(candidate, _LEGACY_TERMINAL)
        if any(value for key, value in row.items() if key != "status"):
            raise _InvalidGroundedBehaviorDecision("nonempty_completion", row)
        return {"status": "complete"}
    return _validate_native_arguments(candidate, _BEHAVIOR_SCHEMA)


def _id(parent, intent, start, end):
    """Distinct grounded occurrences must not collapse on English paraphrases."""
    signature = chr(0).join((parent, f"{start}:{end}", intent.casefold()))
    return "behavior_" + hashlib.sha256(signature.encode()).hexdigest()[:20]


def _unclaimed_source(source_text, claimed):
    """Preserve *all* remaining user text without inventing new mechanics.

    Only exact anchored character intervals count as covered. Recovery spans
    retain the original source verbatim; none is certified as an interpreted
    behavior merely because the model stopped making progress.
    """
    covered = bytearray(len(source_text))
    for left, right in claimed:
        covered[left:right] = bytes([1]) * (right - left)
    offset = 0
    while offset < len(source_text):
        if covered[offset]:
            offset += 1
            continue
        right = offset + 1
        while right < len(source_text) and not covered[right]:
            right += 1
        # Whitespace and punctuation alone do not represent an omitted action.
        if any(c.isalnum() for c in source_text[offset:right]):
            from .request_scope import _request_chunks
            for base, part in _request_chunks(source_text[offset:right], limit=180):
                if not any(c.isalnum() for c in part):
                    continue
                yield offset + base, offset + base + len(part), part
        offset = right


def _next_source_quote_bounds(source, quote, claimed):
    """Prefer a not-yet-owned occurrence of a repeated verbatim phrase."""
    from .request_scope import _source_quote_bounds
    examined = 0
    fallback = None
    while examined < len(source):
        found = _source_quote_bounds(source[examined:], quote)
        if found is None:
            break
        bounds = (examined + found[0], examined + found[1])
        if fallback is None:
            fallback = bounds
        if bounds not in claimed:
            return bounds
        examined = bounds[0] + 1
    return fallback


def _bind_approved_source_quote(scope, requirement, source_text, row, claimed):
    """Resolve literal source, canonical statement, or owned worksheet evidence.

    The model authors semantics, not provenance. The exact current approved
    statement is an existing host-owned record, even when its translation is
    not literal user text. Map it (or an owned worksheet clause) back to the
    pinned original interval. Never accept a guessed paraphrase or sibling.
    """
    from .request_scope import _source_quote_bounds

    quote = row["source_quote"]
    if _next_source_quote_bounds(source_text, quote, claimed) is not None:
        return row
    parent = requirement["requirement_id"]
    span = requirement.get("source_span") or {}
    prompt = scope.get("requested_prompt")
    start, end = span.get("start"), span.get("end")
    if (not isinstance(prompt, str) or type(start) is not int
            or type(end) is not int or not 0 <= start < end <= len(prompt)
            or span.get("text") != source_text or prompt[start:end] != source_text
            or not isinstance(quote, str) or not any(c.isalnum() for c in quote)):
        return row

    statement = requirement.get("statement")
    if (isinstance(statement, str) and statement.strip()
            and " ".join(statement.split()) == " ".join(quote.split())):
        print("CONSTRUCTION_BEHAVIOR_CANONICAL_SOURCE_BOUND: " + json.dumps({
            "requirement_id": parent, "source_start": start, "source_end": end,
        }, ensure_ascii=False), flush=True)
        return {**row, "source_quote": source_text}

    def literal_fields(value):
        if isinstance(value, str):
            yield value
        elif isinstance(value, dict):
            for item in value.values():
                yield from literal_fields(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                yield from literal_fields(item)

    # Only the host's existing per-owner occurrence projection is authority.
    # Do not search the model's own proposed trigger/effect, other requirements,
    # retrieval snippets, or arbitrary narrative for a convenient match.
    matching = [entry["concern"] for entry in scope.get(
        WORKSHEET_OCCURRENCES, {}).get(parent, ())
        if isinstance(entry, dict) and isinstance(entry.get("concern"), str)
        and any(_source_quote_bounds(text, quote) is not None
                for text in literal_fields(entry.get("record")))]
    if not matching:
        return row
    print("CONSTRUCTION_BEHAVIOR_WORKSHEET_SOURCE_BOUND: " + json.dumps({
        "requirement_id": parent, "worksheet_concerns": matching,
        "source_start": start, "source_end": end, "worksheet_quote": quote,
    }, ensure_ascii=False), flush=True)
    return {**row, "source_quote": source_text}


class _InvalidGroundedBehaviorDecision(ValueError):
    """A syntactically valid model decision is NOT a publishable source fact."""

    def __init__(self, reason, result):
        super().__init__("CONSTRUCTION_BEHAVIOR_SOURCE_UNGROUNDED: " + reason)
        self.reason = reason
        self.result = dict(result)


WORKSHEET_OCCURRENCES = "approved_worksheet_occurrences"
WORKSHEET_STATE_AUTHORITY = "approved_state_access_contract"


_WORKSHEET_RESOURCE_REF = re.compile(r"resources_and_ui\.data_resources\[\d+\]")


def _owner_state_access_catalog(authority, owner):
    # A worksheet address is positional, not a globally importable program
    # value. Cross-feature reads use bound producer ports, not raw addresses.
    return {key: ([row for row in value if row.get("source_requirement_id") == owner]
                  if key in ("resources", "registered_item_indexes") else value)
            for key, value in authority.items()}


def _validate_owned_resource_reads(reads, authority, owner):
    catalog = _owner_state_access_catalog(authority, owner)
    visible = {row["record_ref"] for row in catalog.get("resources", ())}
    foreign_ports = {row["source_name"] for row in authority.get("registered_item_indexes", ())
                     if row.get("source_requirement_id") != owner}
    for name in reads:
        if (_WORKSHEET_RESOURCE_REF.fullmatch(name) and name not in visible
                or name in foreign_ports):
            raise ValueError("WORKSHEET_RESOURCE_READ_NOT_OWNED: " + name)


def _worksheet_state_authority(plan):
    """Project existing declared sources into a closed state-access vocabulary.

    This is a planning input, not an invented producer. Native observations
    stay separate from mod-owned fields and independently declared data.
    """
    from .structured_state_runtime import CALLBACK_STATE_SCOPE_CHOICES
    sections = plan.structured_sections
    variables = sections.get("state_model", {}).get("specification", {}).get("variables", ())
    clocks = plan.request_scope.get("clock_owned_state_policies", {})
    from .runtime_registry_tags import registered_tag_ports
    spec = sections.get("resources_and_ui", {}).get("specification", {})
    resources = spec.get("data_resources", ())
    ports = registered_tag_ports(spec)
    return {
        "schema": "mmm/behavior-state-access-v1",
        "registered_item_indexes": ports,
        "supported_owner_scopes": list(CALLBACK_STATE_SCOPE_CHOICES),
        "variables": [{**{key: row[key] for key in ("name", "owner", "type", "domain",
                                                 "source_requirement_id") if key in row},
                       **({"write_authority": "host_clock_only"} if row["name"] in clocks else {})}
                      for row in variables if isinstance(row, dict)],
        "resources": [{"record_ref": f"resources_and_ui.data_resources[{index}]",
                       **{key: row[key] for key in ("kind", "owner", "purpose", "source_requirement_id")
                          if key in row}}
                      for index, row in enumerate(resources) if isinstance(row, dict)],
    }


def _worksheet_occurrence_rows(plan, section, concern):
    rows = plan.structured_sections.get(section, {}).get("specification", {}).get(concern, ())
    if (section, concern) == ("resources_and_ui", "interactions"):
        from .compound_runtime_interactions import project_runtime_interactions
        return project_runtime_interactions(rows)
    return rows


def _worksheet_actions(sections):
    from .source_ui_actions import executable_interactions, action_record_identity, is_native_interaction
    from .source_interaction_partition import PARTITION
    return {action_record_identity(row): row.get(PARTITION, {}).get("part", "action")
            for row in executable_interactions(sections)
            if isinstance(row.get("server_action"), dict) or is_native_interaction(row)}


def worksheet_behavior_id(action_id):
    return "worksheet." + action_id


def _worksheet_entry(section, concern, selected, row, actions):
    from copy import deepcopy
    from .source_ui_actions import action_record_identity
    record = {key: deepcopy(value) for key, value in row.items()
              if key != "source_requirement_id" and (not selected or key in selected)}
    entry = {"concern": section + "." + concern, "record": record}
    if entry["concern"] == "resources_and_ui.interactions":
        key = action_record_identity(row)
        if key in actions:
            entry.update(action_id=key, stage=actions[key])
    if isinstance(record.get("server_action"), dict):
        record["server_action"] = record["server_action"]["intent"]
    return entry


def bind_worksheet_occurrence_contracts(plan):
    """Pin approved activation/effect records before deriving behavior owners.

    A scope-only checkpoint cannot establish that an automatic operation was
    approved when the worksheet actually requires a player's action.
    """
    from copy import deepcopy
    from dataclasses import replace

    scope = plan.request_scope
    owners = {r["requirement_id"] for r in scope.get("requirements", ())}
    contracts = {}
    fields = {
        ("resources_and_ui", "interactions"): ("trigger", "server_action"),
        ("integration", "entry_points"): ("trigger", "boundary"),
        ("behavior_contract", "entry_conditions"): (),
        ("behavior_contract", "ordering_and_timing"): (),
        ("behavior_contract", "outputs"): ("name", "side_effect"),
        ("state_model", "updates"): ("trigger",),
        ("state_model", "transitions"): ("trigger",),
    }
    actions = _worksheet_actions(plan.structured_sections)
    for (section, concern), selected in fields.items():
        for row in _worksheet_occurrence_rows(plan, section, concern):
            if not isinstance(row, dict) or row.get("source_requirement_id") not in owners:
                continue
            owner = row["source_requirement_id"]
            contracts.setdefault(owner, []).append(_worksheet_entry(section, concern, selected, row, actions))
    authority = _worksheet_state_authority(plan)
    occurrence_changed = scope.get(WORKSHEET_OCCURRENCES, {}) != contracts
    if not occurrence_changed:
        for behavior in scope.get("behavior_requirements", ()):
            try:
                _validate_owned_resource_reads(
                    [*behavior.get("state_reads", ()), *behavior.get("runtime_state_reads", ())],
                    authority, behavior["requirement_id"])
            except ValueError:
                occurrence_changed = True
                break
    if not occurrence_changed and scope.get(WORKSHEET_STATE_AUTHORITY) == authority:
        return plan
    if occurrence_changed:
        from .block_state_identity import restore_block_state_declarations_for_replanning
        plan = restore_block_state_declarations_for_replanning(plan)
        scope = plan.request_scope
        authority = _worksheet_state_authority(plan)
    updated = deepcopy(scope)
    # Preserve accepted activation/effect contracts when only state authority
    # changes; reconciliation can rebind exact stored identifiers without
    # destroying unrelated behavior work.
    if occurrence_changed:
        # Every receipt below names a behavior, its activation or its
        # resolved accesses. Retaining one after retiring the behavior
        # graph can feed a new callback an old owner or physical block set.
        # They are rebuilt by the existing source/instance/transaction
        # binders in authored_production, not accepted by loosening hashes.
        for key in ("behavior_requirements", "behavior_state_bindings",
                    "source_ui_behavior_plan", "behavior_source_remainders",
                    "behavior_owned_source_remainders", "behavior_state_scope_joins",
                    "behavior_source_reauthoring", "behavior_execution_owners",
                    "block_instance_sampling", "placed_instance_state_contracts",
                    "native_inventory_transaction_contracts",
                    "clock_behavior_delegations", "clock_consumer_projections", "autonomous_native_partitions",
                    "source_operation_graph_decisions", "ordered_behavior_sequence_owners",
                    "source_opening_stage_projections",
                    "cross_scope_dataflow_decisions",
                    "cross_scope_dataflow_owners", "callback_state_owner_rebindings"):
            updated.pop(key, None)
        updated[WORKSHEET_OCCURRENCES] = contracts
    updated[WORKSHEET_STATE_AUTHORITY] = authority
    return replace(plan, request_scope=updated)


def _behavior_messages(scope, requirement, source_text, remaining, prior):
    parent, statement = requirement['requirement_id'], requirement['statement']
    return [{"role": "system", "content": (
        "Implement the CURRENT approved canonical requirement (statement) as "
        "independently observable Minecraft behaviors. The original source_text "
        "is the provenance anchor; several requirements may share the same quote. "
        "Do not re-plan sibling requirements merely because their words occur in "
        "source_text. An approved requirement may specify a necessary behavior "
        "not named literally in the original language; quote its actual supporting "
        "source span and do not invent any further mechanics. Output one behavior "
        "at a time, or status=complete when the CURRENT requirement has no further "
        'independent behavior. To finish, return exactly {"status":"complete"} with no '
        "other fields or explanation. Only status=behavior carries intent, source_quote, "
        "trigger, effects, state_reads and state_writes. Never repeat prior work. "
        "Keep atomic transactions together, and do not invent mechanics. "
        "Use a contiguous quote from source_text, allowing different "
        "whitespace. Alternatively copy the complete CURRENT approved statement "
        "verbatim; the host resolves its pinned source interval. Never translate "
        "or paraphrase a quote yourself. Shared quotes are permitted for distinct actions. "
        "Use the approved statement and previous behaviors for semantic coverage; "
        "remaining_source_text is original provenance, not a new assigned feature. "
        "If there is no new action, return status=complete, not a duplicate. "
        "Use approved_worksheet_occurrences as the actual approved activation "
        "and effect contract. Do not change a player-activated operation into "
        "an automatic one, or a recurring lifecycle operation into a one-time "
        "interaction. Emit different physical activations as distinct behaviors. "
        "The concrete interaction trigger and effect or lifecycle boundary "
        "determine semantics; a coarse integration event label is not authority "
        "to introduce an unrelated event. Retain complete guards and effects. "
        "Worksheet actions already in previous_behaviors have their own executable "
        "owners. Only author independent actions still missing, including lifecycle work. "
        "Do not emit setup of that same event listener as a separate gameplay action. "
        "For each state_reads/state_writes entry use exactly one atomic value. "
        "For a matching registered_item_indexes lookup use the same requirement's "
        "exact source_name in state_reads only. Registration belongs to the host. "
        "For an existing mod-owned variable use its exact approved name, or "
        "owner.name from approved_state_access_contract; use the same identifier "
        "in all readers and writers. For a genuinely new mod-owned field with a real "
        "writer, qualify its name with an ACTUAL scope from supported_owner_scopes "
        "in the approved state access contract (for example block.progress). "
        "Never copy the contract key or a placeholder as an owner. Do not combine "
        "several fields in a sentence or classify a declared field as a native "
        "observation. Keep native observations and read-only resource references "
        "as separate atomic obligations. Do not invent source owners. "
        "Do not write code.")},
        {"role": "user", "content": json.dumps({
            "requirement_id": parent,
            "statement": statement,
            "source_text": source_text,
            "source_recovery": bool(requirement.get("source_recovery")),
            "approved_worksheet_occurrences": scope.get(WORKSHEET_OCCURRENCES, {}).get(parent, []),
            "approved_state_access_contract": _owner_state_access_catalog(
                scope.get(WORKSHEET_STATE_AUTHORITY, {}), parent),
            "remaining_source_text": [item[2] for item in remaining],
            # The host keeps the entire accepted requirement ledger.
            # Dropping entries after 16 made later decisions forget
            # already claimed source spans and rediscover old actions.
            "previous_behaviors": prior,
        }, ensure_ascii=False)}]


def _restore_worksheet_triggers(scope, parent, cached):
    # Checkpoints store the user quote separately from the approved
    # interaction. Recover the latter by identity before planning jobs.
    from dataclasses import replace
    triggers = {worksheet_behavior_id(entry["action_id"]): entry["record"]["trigger"]
                for entry in scope.get(WORKSHEET_OCCURRENCES, {}).get(parent, ())
                if "action_id" in entry}
    for row in cached:
        yield replace(row, trigger=triggers[row.behavior_id]) if row.behavior_id in triggers else row


def _worksheet_behaviors(scope, parent, source, router):
    """Bind data once for each executable action before discovering additional behavior."""
    authority = scope.get(WORKSHEET_STATE_AUTHORITY, {})
    for entry in scope.get(WORKSHEET_OCCURRENCES, {}).get(parent, ()):
        if "action_id" not in entry:
            continue
        record = entry["record"]
        access = _action_access(router, record, authority, entry["stage"], owner=parent)
        yield BehaviorRequirement(
            worksheet_behavior_id(entry["action_id"]), parent, record["server_action"],
            source, record["trigger"], record["server_action"],
            tuple(access["state_reads"]), tuple(access["state_writes"]))


def _write_target(authority):
    """A write references existing storage or declares an owner for a new mod field."""
    names = {v["name"] for v in authority.get("variables", ()) if not v.get("write_authority")}
    names.update(("block.state", "player.inventory"))
    return {"anyOf": [
        {"type": "string", "enum": sorted(names)},
        {"type": "object", "properties": {
            "owner": {"type": "string", "enum": authority["supported_owner_scopes"]},
            "field": {"type": "string", "pattern": "^[A-Za-z_][A-Za-z0-9_]*$", "maxLength": 128}},
         "required": ["owner", "field"], "additionalProperties": False}]}


def _action_access(router, record, authority, stage, *, owner):
    catalog = _owner_state_access_catalog(authority, owner)
    fields = {"state_reads": _BEHAVIOR_ROW["properties"]["state_reads"]}
    if stage != "open":
        fields["state_writes"] = token_budgeted_array(_write_target(authority))
    schema = {"type": "object", "properties": fields, "required": list(fields),
              "additionalProperties": False}
    messages = [
        {"role": "system", "content": (
            "The operation, trigger and server effects are fixed. Bind only external state "
            "read or changed by this operation. Use exact variable names and resource record_ref "
            "values from this requirement's catalog. A positional resource record is not a "
            "live observation. Use a named runtime value for changing state or a declared "
            "producer port for an inter-feature read, not a resource index from another owner. "
            "Qualify new persistent mod fields as owner.field using "
            "the supported scopes. For new writes supply owner and field separately. "
            "Never write a host clock. Callback operands, selected UI "
            "inputs, temporary results and inventory transfers belong to their own execution "
            "ports. Do not create duplicate storage for them. For a physical block placement, "
            "replacement or removal include block.state as its mutation target. "
            "Use empty arrays for operations with no external state.")},
        {"role": "user", "content": json.dumps({"operation": record, "stage": stage, "catalog": catalog},
                                                ensure_ascii=False)}]
    def validate(answer):
        value = _validate_native_arguments(answer, schema)
        _validate_owned_resource_reads(value["state_reads"], authority, owner)
        return value

    from .construction_journal import JournaledConstructionRouter
    if isinstance(router, JournaledConstructionRouter):
        access = router.generate_validated_structured_data(
            "planner", messages, data_name="worksheet_action_access",
            parameters=schema, validate=validate)
    else:
        access = validate(router.generate_structured_data(
            "planner", messages, data_name="worksheet_action_access", parameters=schema))
    access["state_writes"] = [v if isinstance(v, str) else v["owner"] + "." + v["field"]
                              for v in access.get("state_writes", ())]
    return access


def author_behavior_requirements(scope, router, *, checkpoint=None, prior_behaviors=(),
                                 require_complete=False):
    result = []
    saved = scope.get("behavior_requirements")
    if saved is not None:
        requirement_text = {
            item["requirement_id"]: str(
                item.get("source_span", {}).get("text") or item["statement"])
            for item in scope.get("requirements", ())
        }
        from .compound_runtime_interactions import runtime_occurrence_family
        native_contracts = {receipt["behavior_id"]: receipt["occurrence"]
                            for receipt in scope.get("source_ui_behavior_plan", {}).values()
                            if isinstance(receipt.get("occurrence"), dict)}
        ui_contracts = {receipt["behavior_id"]: receipt["event"]
                        for receipt in scope.get("source_ui_behavior_plan", {}).values()
                        if isinstance(receipt.get("event"), dict)
                        and "occurrence" not in receipt}
        for row in saved:
            row = dict(row)
            for name in ("state_reads", "state_writes", "runtime_state_reads", "runtime_state_writes"):
                row[name] = tuple(row.get(name, ()))
            native = native_contracts.get(row["behavior_id"], {})
            # A native trigger may come from an approved worksheet action
            # rather than a literal mouse instruction in the original user
            # language. Its exact source record is checked at plan admission.
            native_trigger = (native.get("source_requirement_id") == row["requirement_id"]
                              and native.get("trigger") == row.get("trigger")
                              and native.get("family") == runtime_occurrence_family(row)
                              and bool(native.get("family")))
            # The confirmed UI action is also an approved worksheet
            # occurrence, not an invented physical-input claim. Restore its
            # exact trigger only from a same-owner receipt AND its approved
            # worksheet source; a naked event name cannot authorize input.
            ui = ui_contracts.get(row["behavior_id"], {})
            ui_trigger = ui.get("trigger")
            approved_ui = (
                isinstance(ui_trigger, str) and bool(ui_trigger.strip())
                and ui.get("source_requirement_id") == row["requirement_id"]
                and (not row.get("trigger") or row.get("trigger") == ui_trigger)
                and any(entry.get("concern") == "resources_and_ui.interactions"
                        and entry.get("record", {}).get("trigger") == ui_trigger
                        for entry in scope.get(WORKSHEET_OCCURRENCES, {}).get(row["requirement_id"], ())))
            if approved_ui:
                row["trigger"] = ui_trigger
                diagnostic = None
            elif native_trigger:
                diagnostic = None
            else:
                row["trigger"], diagnostic = preserve_grounded_trigger(
                    row.get("trigger", ""), source_quote=row["source_quote"],
                    source_text=requirement_text.get(row["requirement_id"], row["source_quote"]))
            if diagnostic:
                print("CONSTRUCTION_TRIGGER_PROVENANCE: " +
                      json.dumps({"behavior_id": row["behavior_id"], **diagnostic},
                                 ensure_ascii=False), flush=True)
            result.append(BehaviorRequirement(**row))
        if {row.requirement_id for row in result} != {
            r["requirement_id"] for r in scope.get("requirements", ())
        }:
            raise ValueError("CONSTRUCTION_REQUIREMENT_UNRESOLVED: saved behavior coverage")
        return tuple(result)

    for requirement in scope.get("requirements", ()):
        if checkpoint is not None:
            cached = checkpoint.load(requirement)
            if cached is not None:
                result.extend(_restore_worksheet_triggers(scope, requirement["requirement_id"], cached))
                continue
        beginning = len(result)
        parent, statement = requirement["requirement_id"], requirement["statement"]
        source_text = str(requirement.get("source_span", {}).get("text") or statement)
        if not source_text.strip():
            raise ValueError("CONSTRUCTION_SOURCE_EMPTY: " + parent)
        if router is None:
            raise ValueError("CONSTRUCTION_PLANNER_REQUIRED")
        anchored = []
        seen = set()
        prior = []
        # Recovery can reuse already authored occurrence owners as context,
        # without allowing their broad source quotes to discharge missing work.
        for existing in prior_behaviors:
            if existing.requirement_id != parent or existing.source_status != "grounded":
                continue
            bounds = _next_source_quote_bounds(source_text, existing.source_quote, ())
            if bounds is None:
                raise ValueError("CONSTRUCTION_BEHAVIOR_REPAIR_SOURCE_DRIFT: " + existing.behavior_id)
            seen.add((*bounds, existing.intent.strip().casefold()))
            prior.append({"intent": existing.intent, "source_quote": existing.source_quote,
                          "trigger": existing.trigger, "effects": existing.effects,
                          "source_start": bounds[0], "source_end": bounds[1]})
        seeded = () if prior_behaviors else tuple(_worksheet_behaviors(scope, parent, source_text, router))
        for action in seeded:
            result.append(action)
            prior.append(action.to_dict())
            seen.add((0, len(source_text), action.intent.strip().casefold()))
        stop_reason = "source_exhausted"
        completion_repair = None
        # Source length does not bound the number of independently observable
        # actions. The model finishes explicitly; a duplicate or ungrounded
        # response terminates the existing recovery path. The actual runtime
        # context and execution budget, not a source-word formula, bound work.
        while True:
            remaining = list(_unclaimed_source(source_text, anchored))
            messages = _behavior_messages(scope, requirement, source_text, remaining, prior)
            if completion_repair is not None:
                feedback = json.loads(messages[-1]["content"])
                feedback.update({
                    "invalid_terminal": completion_repair,
                    "repair": ("A completion must have no intent, source quote, trigger, effects or state accesses. "
                               "If the rejected state accesses describe a missing occurrence, author "
                               "that occurrence with status=behavior and its real source. Otherwise "
                               'return exactly {"status":"complete"}. Do not discard requested work.'),
                })
                messages[-1] = {"role": "user", "content": json.dumps(feedback, ensure_ascii=False)}
            def validate_source_before_publication(candidate):
                row = _behavior_page(candidate)
                if row["status"] == "complete":
                    return row
                _validate_owned_resource_reads(
                    row["state_reads"], scope.get(WORKSHEET_STATE_AUTHORITY, {}), parent)
                row = _bind_approved_source_quote(
                    scope, requirement, source_text, row, anchored)
                intent, quote = row["intent"].strip(), row["source_quote"]
                bounds = _next_source_quote_bounds(source_text, quote, anchored)
                if not intent or not row["effects"].strip() or bounds is None:
                    raise _InvalidGroundedBehaviorDecision(
                        "ungrounded_model_response", row)
                if (bounds[0], bounds[1], intent.casefold()) in seen:
                    raise _InvalidGroundedBehaviorDecision(
                        "duplicate_source_behavior", row)
                return row

            from .construction_journal import JournaledConstructionRouter
            try:
                if isinstance(router, JournaledConstructionRouter):
                    # The source quote, behavior identity and declared effects
                    # must be accepted BEFORE durable model publication, not
                    # after a malformed row has poisoned the replay journal.
                    row = router.generate_validated_structured_data(
                        "planner", messages,
                        data_name="construction_behavior_next",
                        parameters=_BEHAVIOR_SCHEMA,
                        validate=validate_source_before_publication,
                    )
                else:
                    row = validate_source_before_publication(
                        router.generate_structured_data(
                            "planner", messages,
                            data_name="construction_behavior_next",
                            parameters=_BEHAVIOR_SCHEMA,
                        )
                    )
            except _InvalidGroundedBehaviorDecision as exc:
                if exc.reason == "nonempty_completion":
                    if completion_repair is None:
                        completion_repair = exc.result
                        print("CONSTRUCTION_BEHAVIOR_TERMINAL_REPAIR: " + parent, flush=True)
                        continue
                    # Full character coverage is not semantic completion. A
                    # second invalid terminal cannot publish a complete plan.
                    raise ValueError("CONSTRUCTION_BEHAVIOR_COMPLETION_INVALID: " + parent) from exc
                if completion_repair is not None:
                    raise ValueError("CONSTRUCTION_BEHAVIOR_COMPLETION_REPAIR_INVALID: " + parent) from exc
                stop_reason = exc.reason
                row = exc.result
                print("CONSTRUCTION_BEHAVIOR_SOURCE_RECOVERY: " +
                      json.dumps({
                          "requirement_id": parent,
                          "reason": stop_reason,
                          "source_text": source_text[:300],
                          "model_intent": str(row.get("intent") or "")[:160],
                          "model_quote": str(row.get("source_quote") or "")[:160],
                      }, ensure_ascii=False), flush=True)
                # Unclaimed source is emitted as explicit unresolved work.
                # Never journal the invalid semantic choice as successful.
                break
            completion_repair = None
            if row["status"] == "complete":
                stop_reason = "model_complete"
                break
            intent, quote = row["intent"].strip(), row["source_quote"]
            bounds = _next_source_quote_bounds(source_text, quote, anchored)
            left, right = bounds
            quote = source_text[left:right]
            identity = (left, right, intent.casefold())
            # Two actions may legitimately share the same English paraphrase,
            # provided their original source spans are different.
            seen.add(identity)
            anchored.append((left, right))
            prior.append({"intent": intent, "source_quote": quote,
                          "trigger": row["trigger"], "effects": row["effects"],
                          "source_start": left, "source_end": right})
            grounded_trigger, diagnostic = preserve_grounded_trigger(
                row["trigger"], source_quote=quote, source_text=source_text)
            if diagnostic:
                print("CONSTRUCTION_TRIGGER_PROVENANCE: " +
                      json.dumps({"requirement_id": parent, **diagnostic},
                                 ensure_ascii=False), flush=True)
            result.append(BehaviorRequirement(
                _id(parent, intent, left, right), parent, intent, quote,
                grounded_trigger, row["effects"], tuple(row["state_reads"]),
                tuple(row["state_writes"]),
            ))
        if require_complete and stop_reason != "model_complete":
            # A repaired envelope is transactional: a duplicate or rejected
            # decision cannot make a partially repaired requirement complete.
            raise _InvalidGroundedBehaviorDecision(stop_reason, row)
        # A worksheet is assigned to a requirement, not proof that all
        # other work in that requirement has already been discovered.
        if stop_reason == "model_complete" and seeded:
            anchored.append((0, len(source_text)))
        missing = list(_unclaimed_source(source_text, anchored))
        # If the model cannot interpret a remaining source excerpt, preserve
        # its *exact* text as an unresolved work obligation. No inferred event,
        # trigger, or gameplay effect is silently substituted.
        for left, right, original in missing:
            raw = original.strip()
            if not raw:
                continue
            result.append(BehaviorRequirement(
                _id(parent, raw, left, right), parent, raw, original, "",
                original, (), (), "source_preserved_unresolved",
            ))
        print("CONSTRUCTION_BEHAVIOR_COVERAGE: " + json.dumps({
            "requirement_id": parent,
            "source_excerpt": source_text[:240],
            "source_characters": len(source_text),
            "grounded_behaviors": len(prior),
            "unresolved_source_spans": len(missing),
            "stop_reason": stop_reason,
        }, ensure_ascii=False), flush=True)
        if checkpoint is not None:
            checkpoint.save(requirement, result[beginning:])
    return tuple(result)


def _repair_saved_whole_envelopes(scope, behaviors, router):
    """Re-author a previously rejected whole requirement, not its siblings.

    Late native/UI actions remain active context but are not proof that the
    independently requested output was planned. The standard author and
    source checks must produce new grounded work and explicitly finish.
    Failed recovery preserves the original raw envelope and the old plan.
    """
    from .construction_source_remainders import _eligible_remainder

    if router is None or "behavior_requirements" not in scope:
        return tuple(behaviors)
    result = list(behaviors)
    for requirement in scope.get("requirements", ()):
        rid = requirement["requirement_id"]
        source = (requirement.get("source_span") or {}).get("text")
        if (not isinstance(source, str) or not source.strip()
                or requirement.get("source_recovery")
                or not scope.get(WORKSHEET_OCCURRENCES, {}).get(rid)):
            continue
        owned = [row for row in result if row.requirement_id == rid]
        raw = [row for row in owned if row.source_status == "source_preserved_unresolved"]
        grounded = [row for row in owned if row.source_status == "grounded"]
        if (len(raw) != 1 or not _eligible_remainder(raw[0])
                or raw[0].source_quote.strip() != source.strip()
                or raw[0].behavior_id in scope.get("behavior_owned_source_remainders", {})
                or any(not row.behavior_id.startswith(("source_ui.", "source_native."))
                       for row in grounded)):
            continue
        local = {**scope, "requirements": [requirement]}
        local.pop("behavior_requirements", None)
        try:
            repaired = author_behavior_requirements(
                local, router, prior_behaviors=grounded, require_complete=True)
        except _InvalidGroundedBehaviorDecision:
            continue
        if (not repaired or any(row.source_status != "grounded" for row in repaired)
                or {row.behavior_id for row in repaired} & {row.behavior_id for row in result}):
            continue
        # The source is preserved verbatim in the original approved scope and
        # in this explicit recovery receipt. It is not a fabricated callback.
        receipt = {"source_behavior": raw[0].to_dict(),
                   "owner_behavior_ids": [row.behavior_id for row in repaired],
                   "status": "reauthored_runtime_unverified"}
        scope.setdefault("behavior_source_reauthoring", {})[raw[0].behavior_id] = receipt
        result = [row for row in result if row.behavior_id != raw[0].behavior_id]
        result.extend(repaired)
        print("CONSTRUCTION_WHOLE_SOURCE_REAUTHORED: " + json.dumps({
            "requirement_id": rid, "raw_behavior_id": raw[0].behavior_id,
            "new_behavior_ids": receipt["owner_behavior_ids"],
        }), flush=True)
    return tuple(result)


def _validate_reauthored_source_owners(scope, behaviors):
    """An archived repair cannot outlive the newly authored work it cites."""
    from .construction_source_remainders import _eligible_remainder, _anchor

    requirements = {r["requirement_id"]: r for r in scope.get("requirements", ())}
    active = {row.behavior_id: row for row in behaviors}
    receipts = scope.get("behavior_source_reauthoring", {})
    if not isinstance(receipts, dict):
        raise ValueError("CONSTRUCTION_SOURCE_REAUTHOR_LEDGER_INVALID")
    for bid, receipt in receipts.items():
        raw = BehaviorRequirement(**receipt["source_behavior"])
        if raw.requirement_id not in requirements:
            continue  # the graph lowerer may be scoped to a subset of features
        parent = requirements[raw.requirement_id]
        owners = receipt["owner_behavior_ids"]
        if (bid != raw.behavior_id or bid in active or not _eligible_remainder(raw)
                or receipt.get("status") != "reauthored_runtime_unverified"
                or _anchor(scope, parent, raw.source_quote) is None
                or not isinstance(owners, list) or not owners or len(set(owners)) != len(owners)
                or any(owner not in active or active[owner].requirement_id != raw.requirement_id
                       or active[owner].source_status != "grounded"
                       or _anchor(scope, parent, active[owner].source_quote) is None
                       for owner in owners)):
            raise ValueError("CONSTRUCTION_SOURCE_REVIEW_REQUIRED: " + bid)


def bind_behavior_scope(scope, router):
    """Bind the execution-only behavior ledger to the original source scope.

    Reuse saved exact child contracts during production retries. Never
    substitute a fake one-behavior result when model authoring fails.
    """
    from copy import deepcopy
    bounded = deepcopy(dict(scope))
    if not bounded.get("requirements"):
        bounded["behavior_requirements"] = []
        return bounded
    from .construction_behavior_checkpoint import BehaviorPlanningCheckpoint
    checkpoint = BehaviorPlanningCheckpoint(bounded, router)
    # Read -> model -> accept -> publish is one scope-owned transaction.
    # A second notebook waits and then restores accepted per-requirement
    # records instead of independently inferring and racing to overwrite.
    with checkpoint.claim():
        behaviors = author_behavior_requirements(bounded, router, checkpoint=checkpoint)
        _validate_reauthored_source_owners(bounded, behaviors)
        behaviors = _repair_saved_whole_envelopes(bounded, behaviors, router)
        from .construction_source_remainders import reconcile_source_remainders
        behaviors = reconcile_source_remainders(bounded, behaviors, router)
    bounded["behavior_requirements"] = [row.to_dict() for row in behaviors]
    return bounded


def plan_construction_tasks(scope, source_evidence, target_symbols, router):
    behaviors = author_behavior_requirements(scope, router)
    _validate_reauthored_source_owners(scope, behaviors)
    unresolved = [row.behavior_id for row in behaviors
                  if row.source_status == "source_preserved_unresolved"]
    if unresolved:
        # The source ledger is retained, but raw unresolved prose is not an
        # executable event. Stop before source generation or hook selection.
        raise ValueError("CONSTRUCTION_SOURCE_REVIEW_REQUIRED: " + ", ".join(unresolved))
    tasks = []
    for behavior in behaviors:
        parent = behavior.requirement_id
        key = behavior.behavior_id + ".logic"
        tasks.append(ConstructionTask(
            key, (parent,), "logic", behavior.intent,
            state_reads=behavior.state_reads, state_writes=behavior.state_writes,
            trigger=behavior.trigger, effects=behavior.effects,
            behavior_id=behavior.behavior_id,
            verification_ids=(key + ".compile", key + ".behavior"),
        ))
        tasks.append(ConstructionTask(
            behavior.behavior_id + ".verify", (parent,), "verify",
            "Verify " + behavior.intent, depends_on=(key,),
            verification_ids=(key + ".compile", key + ".behavior"),
            behavior_id=behavior.behavior_id,
        ))
    validate_task_graph(tasks)
    return tuple(tasks)
