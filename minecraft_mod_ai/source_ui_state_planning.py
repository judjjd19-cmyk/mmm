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
from .source_ui_actions import (
    action_record_identity, source_ui_callback, is_native_interaction,
    native_interactions, native_action_contract,
)

PLAN_KEY = "source_ui_behavior_plan"
BINDING_KEY = "source_ui_behavior_plan_json"
_FIELDS = ("state_reads", "state_writes", "runtime_state_reads", "runtime_state_writes")
_ACCESS = ("read", "write", "read_write")
_DEPENDENCY_SCHEMA = "mmm/ui-state-source-clause-v5"
_LEGACY_DEPENDENCY_SCHEMA = "mmm/ui-state-atomic-v4"
_DEPENDENCY_SCHEMAS = {_DEPENDENCY_SCHEMA, _LEGACY_DEPENDENCY_SCHEMA}


def _records(plan):
    from .source_ui_actions import executable_interactions
    result = {}
    ids = {r["requirement_id"] for r in plan.request_scope.get("requirements", ())}
    for row in executable_interactions(plan.structured_sections, requirement_ids=ids):
        if is_native_interaction(row) and isinstance(row.get("server_action"), str):
            row = {**row, "server_action": {"intent": row["server_action"], "inputs": []}}
        if not isinstance(row.get("server_action"), dict):
            raise ValueError("SOURCE_UI_STATE_ACTION_METADATA_REQUIRED")
        key = action_record_identity(row)
        if key in result:
            raise ValueError("SOURCE_UI_STATE_ACTION_DUPLICATE: " + key)
        result[key] = row
    return result


def _worksheet_plan(record, event, native, row):
    # This row already went through canonical state reconciliation. No
    # second dependency discovery or independent synthetic handler.
    return {"record_sha256": _digest(record), ("occurrence" if native else "event"): event,
            "dependency_schema": _DEPENDENCY_SCHEMA, "behavior_id": row["behavior_id"],
            "baseline_behavior": deepcopy(row), "baseline_sha256": _digest(row),
            "decisions": [], "semantic_status": "model_authored_unverified"}


def _variables(sections):
    rows = sections.get("state_model", {}).get("specification", {}).get("variables", ())
    result = {row["name"]: row for row in rows}
    if len(result) != len(rows):
        raise ValueError("SOURCE_UI_STATE_DECLARATION_AMBIGUOUS")
    return result


def declared_trigger_reads(trigger, variables):
    """Keep canonical values explicitly named in the source action trigger."""
    from .construction_behavior_state import _identifier_parts

    words = _identifier_parts(trigger)
    names = []
    for name in variables:
        parts = _identifier_parts(name)
        if parts and any(words[start:start + len(parts)] == parts
                         for start in range(len(words) - len(parts) + 1)):
            names.append(name)
    return sorted(names)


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
    # The approved worksheet is the producer catalogue. Expose its exact
    # resource identities alongside canonical state, instead of requiring a
    # model to redescribe a resource as a new unbound runtime observation.
    resources = _resource_dependencies(plan, rid)
    rows.extend(resources.values())
    runtime = sorted({name for row in behavior_rows for field in _FIELDS[2:]
                      for name in row.get(field, ())})
    for name in runtime:
        if name in resources:
            continue
        owners = uses(name, _FIELDS[2:])
        if not any(row.get("requirement_id") == rid for row in owners) and not explicitly_named(name):
            continue
        rows.append({"kind": "runtime", "name": name,
                     "binding": bindings.get(name), "behavior_uses": owners})
    return rows


def _resource_dependencies(plan, requirement_id):
    records = plan.structured_sections.get("resources_and_ui", {}).get(
        "specification", {}).get("data_resources", ())
    result = {}
    for index, record in enumerate(records):
        if not isinstance(record, dict) or record.get("source_requirement_id") != requirement_id:
            continue
        ref = f"resources_and_ui.data_resources[{index}]"
        result[ref] = {"kind": "runtime", "name": ref,
                       "record_ref": ref, "declaration": record,
                       "original_names": [ref]}
    return result


def _canonical_resource_selection(selected, name, resources):
    """The host, not the generated display label, owns resource identity.

    Legacy aliases are migrated only for an exact full-record view. A
    projection, ambiguous reference or foreign owner remains independent
    source work; it cannot borrow an approved producer.
    """
    from .runtime_data_record_views import (
        direct_record_view, record_reference_from_name,
    )
    if selected is not None and selected.get("record_ref") in resources:
        return resources[selected["record_ref"]]
    if selected is not None and selected.get("kind") != "runtime":
        return selected
    candidate = selected["name"] if selected is not None else name
    ref = record_reference_from_name(candidate)
    resource = resources.get(ref)
    if resource is not None and direct_record_view(
            candidate, resource["declaration"], ref) is not None:
        return resource
    return selected


def _select(router, context, choices, *, name, instruction):
    """One finite selection. The model cannot manufacture a source span or ID."""
    schema = {"type": "object", "properties": {
        "choice": {"type": "string", "enum": list(choices)},
    }, "required": ["choice"], "additionalProperties": False}
    answer = router.generate_structured_data(
        "planner", [{"role": "system", "content": instruction},
                    {"role": "user", "content": json.dumps(context, ensure_ascii=False)}],
        data_name=name, parameters=schema)
    selected = _validate_native_arguments(answer, schema)["choice"]
    if selected not in choices:
        raise ValueError("SOURCE_UI_STATE_SELECTION_OUTSIDE_FRONTIER")
    return selected


def _atomic_source_pages(clauses):
    """Exact, finite word spans, with punctuation/coordination boundaries.

    Evidence may describe many values; it is not itself a data identity.
    Never expose a whole multi-value sentence as a missing-state choice.
    All languages retain their original text; no feature keywords or
    inferred source names enter the frontier.
    """
    from .construction_behavior_state import _identifier_parts
    for clause_index, text in enumerate(clauses):
        # Split on punctuation and coordinating conjunctions, not on gameplay
        # vocabulary. A hyphen or apostrophe inside a word stays intact.
        delimiters = re.compile(r"[,;:!?。！？；、，\n]+|\b(?:and|or)\b", re.IGNORECASE)
        bounds = []
        cursor = 0
        for separator in delimiters.finditer(text):
            bounds.append((cursor, separator.start()))
            cursor = separator.end()
        bounds.append((cursor, len(text)))
        for offset, end in bounds:
            group = text[offset:end]
            if not group.strip():
                continue
            words = list(re.finditer(r"[\w$]+(?:[-'’][\w$]+)*", group))
            # Each start position is visited once. Long input is paged,
            # not truncated; a phrase can extend over a page boundary.
            for first in range(0, len(words), 8):
                spans = {}
                for i in range(first, min(first + 8, len(words))):
                    for j in range(i, min(i + 6, len(words))):
                        a, b = words[i].start(), words[j].end()
                        quote = group[a:b]
                        if len(quote) > 120 or not _identifier_parts(quote):
                            continue
                        # Exclude spans across sentence/member-expression
                        # punctuation even when the regex tokenizes both.
                        if any(group[words[k].end():words[k+1].start()].strip()
                               for k in range(i, j)):
                            continue
                        spans[str(len(spans))] = {"quote": quote,
                            "clause": clause_index, "start": offset+a, "end": offset+b}
                if spans:
                    yield spans


def _append_access(row, kind, name, access):
    prefix = "runtime_" if kind == "runtime" else ""
    for mode in ("read", "write"):
        if access in (mode, "read_write"):
            field = prefix + "state_" + mode + "s"
            row[field] = list(dict.fromkeys([*row.get(field, ()), name]))


def _merge_decision(decisions, kind, name, access, quote):
    existing = next((d for d in decisions if d["kind"] == kind and d["name"] == name), None)
    if existing is None:
        decisions.append({"kind": kind, "name": name, "access": access, "source_quote": quote})
    else:
        if existing["access"] != access:
            existing["access"] = "read_write"
        quotes = existing.setdefault("source_quotes", [existing["source_quote"]])
        if quote not in quotes:
            quotes.append(quote)


def _action_io_contract(plan, record):
    contract = plan.structured_sections.get("behavior_contract", {}).get("specification", {})
    return {direction: [entry for entry in contract.get(direction, ())
                        if entry.get("source_requirement_id") == record["source_requirement_id"]]
            for direction in ("inputs", "outputs")}


def _output_only_names(io_records):
    from .construction_behavior_state import _identifier_parts
    inputs = {_identifier_parts((entry.get("identity") or {}).get("name", ""))
              for entry in io_records["inputs"]}
    outputs = {_identifier_parts(entry.get("name", "")) for entry in io_records["outputs"]}
    return (outputs - inputs) - {()}


def _plan_action(router, plan, record, behavior_rows, row):
    """Select the actual dependencies and their bindings together.

    Word spans are source evidence, not independent work items. Sending
    every span page through a discovery loop used dozens of requests per
    action, even when only one or two values were actually needed.
    """
    from .construction_behavior_state import _identifier_parts
    clauses = [record["trigger"], record["server_action"]["intent"]]
    requirement = next(r for r in plan.request_scope["requirements"]
                       if r["requirement_id"] == record["source_requirement_id"])
    io_records = _action_io_contract(plan, record)
    input_names = {_identifier_parts((entry.get("identity") or {}).get("name", ""))
                   for entry in io_records["inputs"]}
    output_names = {_identifier_parts(entry.get("name", ""))
                    for entry in io_records["outputs"]} - input_names
    catalogue = _state_catalogue(plan, behavior_rows, record)
    resources = _resource_dependencies(plan, record["source_requirement_id"])
    # Existing producer identities are finite, including their aliases and
    # provenance. The host still owns all exact state names.
    by_id = {"d" + str(i): item for i, item in enumerate(catalogue)}
    decisions = []
    from .token_budgeted_text import token_budgeted_array, token_budgeted_text

    # A semantic name is not a verbatim quotation. The original complete
    # clause is retained by the host, so there is no quadratic span enum,
    # word-length cap or second lexical judgment of an existing binding.
    for clause_index, clause in enumerate(clauses):
        if not clause.strip():
            continue
        schema = {"type": "object", "properties": {"dependencies":
            token_budgeted_array({
                "type": "object", "properties": {
                    "name": token_budgeted_text({"type": "string", "minLength": 1}),
                    "access": {"type": "string", "enum": list(_ACCESS)},
                    "binding": {"type": "string", "enum": [*by_id, "new_data", "action_local"]},
                }, "required": ["name", "access", "binding"],
                "additionalProperties": False})},
            "required": ["dependencies"], "additionalProperties": False}
        context = {"action": record, "source_clause": clause,
                   "source_clause_index": clause_index,
                   "original_requirement": requirement, "assigned_behavior": row,
                   "behavior_value_contract": io_records,
                   "existing_data": by_id, "selected_dependencies": decisions}
        answer = router.generate_structured_data(
            "planner", [{"role": "system", "content": (
                "Identify only data actually consumed or mutated by this action in the "
                "current source clause. Author a meaningful single-value name; it need "
                "not repeat the source wording. Bind to an existing supplied ID when "
                "it has compatible meaning, type and owner, even if its name is a synonym. "
                "For a declared resource, select its supplied existing_data ID, not new_data "
                "or a rewritten resource name. Preserve read versus write access. "
                "Use action_local for results and temporary values computed within the "
                "action, including local writes. Use new_data only for a genuinely "
                "missing external input or mutation target. Do not turn outputs into "
                "inputs merely because they are mentioned in the intent. Do not invent "
                "unrequested mechanics or split one value into multiple names. The "
                "host retains this exact source clause as provenance. Return an empty "
                "array if no additional external data is needed.")},
                {"role": "user", "content": json.dumps(context, ensure_ascii=False,
                                                       separators=(",", ":"))}],
            data_name="source_ui_clause_dependencies", parameters=schema)
        answer = _validate_native_arguments(answer, schema)
        for dependency in answer["dependencies"]:
            if dependency["binding"] == "action_local":
                continue
            name, access = dependency["name"].strip(), dependency["access"]
            key = _identifier_parts(name)
            selected = _canonical_resource_selection(
                by_id.get(dependency["binding"]), name, resources)
            aliases = {
                _identifier_parts(alias) for alias in
                selected.get("original_names", [selected["name"]])
            } if selected else set()
            # An action's own result should not become a fictitious external
            # read. Keep a genuinely external producer or verified native
            # observation, including one chosen by an explicit semantic ID.
            external_producer = bool(selected and (
                selected.get("record_ref")
                or selected.get("declared_mutations")
                or (selected.get("binding") or {}).get("verified_symbol_ref")
                or any(use.get("behavior_id") != row.get("behavior_id")
                       and any(field in ("state_writes", "runtime_state_writes")
                               for field in use.get("access", ()))
                       for use in selected.get("behavior_uses", ()))
            ))
            if (access == "read" and clause_index != 0
                    and (key in output_names or aliases & output_names)
                    and not external_producer):
                continue
            if selected is None:
                exact = [item for item in by_id.values()
                         if key in {_identifier_parts(alias) for alias in
                                    item.get("original_names", [item["name"]])}]
                if len(exact) == 1:
                    selected = exact[0]
                else:
                    selected = {"kind": "logical", "name": name,
                                "original_names": [name], "source_quote": clause}
                    by_id["d" + str(len(by_id))] = selected
            selected = _canonical_resource_selection(selected, name, resources)
            kind, name = selected["kind"], selected["name"]
            _append_access(row, kind, name, access)
            _merge_decision(decisions, kind, name, access, clause)
    return decisions


def _validate_plan_identity(scope, records, *, package):
    plans = scope.get(PLAN_KEY)
    if not isinstance(plans, dict) or set(plans) != set(records):
        raise ValueError("SOURCE_UI_STATE_PLAN_ACTION_COVERAGE_DRIFT")
    rows = {row["behavior_id"]: row for row in scope.get("behavior_requirements", ())}
    seen = set()
    for key, record in records.items():
        receipt = plans[key]
        owner = receipt.get("behavior_id")
        native = is_native_interaction(record)
        expected = native_action_contract(record) if native else source_ui_callback(record, package=package)
        if (receipt.get("record_sha256") != _digest(record)
                or receipt.get("dependency_schema") not in _DEPENDENCY_SCHEMAS
                or receipt.get("occurrence" if native else "event") != expected
                or ("event" in receipt if native else "occurrence" in receipt)
                or owner in seen or owner not in rows
                or rows[owner]["requirement_id"] != record["source_requirement_id"]):
            raise ValueError("SOURCE_UI_STATE_PLAN_IDENTITY_DRIFT: " + key)
        decisions = receipt.get("decisions")
        if not isinstance(decisions, list):
            raise ValueError("SOURCE_UI_STATE_PLAN_DECISIONS_INVALID: " + key)
        clauses = (record["trigger"], record["server_action"]["intent"])
        # Old receipts keep their historical atomic evidence contract.
        # New receipts bind exact host-owned clauses instead.
        atomic_quotes = (set(clauses) if receipt["dependency_schema"] == _DEPENDENCY_SCHEMA
                         else {span["quote"] for page in _atomic_source_pages(clauses)
                               for span in page.values()})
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
            quotes = decision.get("source_quotes", [decision["source_quote"]])
            if (not isinstance(quotes, list) or decision["source_quote"] not in quotes
                    or any(not isinstance(quote, str) or not quote.strip()
                           or quote not in atomic_quotes for quote in quotes)):
                raise ValueError("SOURCE_UI_STATE_PLAN_EVIDENCE_DRIFT: " + key)
            identity = (decision["kind"], decision["name"])
            if identity in identities:
                raise ValueError("SOURCE_UI_STATE_PLAN_DECISIONS_DUPLICATE: " + key)
            identities.add(identity)
        seen.add(owner)
    return plans, rows


def recover_source_ui_behavior_scope(router, plan, *, package):
    """Roll back only stale action overlays, before state reconciliation.

    Older receipts without a pre-overlay snapshot restore the exact original
    behavior from the original-source requirement checkpoint. Never guess a
    baseline by subtracting names from a final (possibly reconciled) row.
    """
    if PLAN_KEY not in plan.request_scope:
        return plan
    scope = deepcopy(plan.request_scope)
    records = _records(plan)
    plans = scope[PLAN_KEY]
    if not isinstance(plans, dict):
        raise ValueError("SOURCE_UI_STATE_PLAN_CORRUPT")
    rows = scope.get("behavior_requirements", [])
    by_id = {row["behavior_id"]: row for row in rows}
    requirements = {row["requirement_id"]: row for row in scope.get("requirements", ())}
    if len(by_id) != len(rows):
        raise ValueError("SOURCE_UI_STATE_BEHAVIOR_ID_COLLISION")
    owners = set()
    stale = {}
    for key, receipt in plans.items():
        if not isinstance(receipt, dict):
            raise ValueError("SOURCE_UI_STATE_PLAN_CORRUPT: " + key)
        event = receipt.get("occurrence", receipt.get("event"))
        if not isinstance(event, dict):
            raise ValueError("SOURCE_UI_STATE_PLAN_CORRUPT: " + key)
        owner = receipt.get("behavior_id")
        parent = event.get("source_requirement_id")
        if (event.get("action_id") != key or parent not in requirements
                or not isinstance(owner, str) or owner in owners
                or (owner in by_id and by_id[owner]["requirement_id"] != parent)):
            raise ValueError("SOURCE_UI_STATE_PLAN_RECOVERY_OWNER_UNPROVEN: " + key)
        owners.add(owner)
        record = records.get(key)
        if record is not None:
            try:
                _validate_plan_identity({**scope, PLAN_KEY: {key: receipt}},
                                        {key: record}, package=package)
            except (ValueError, KeyError, TypeError):
                pass
            else:
                # A finalized checkpoint is reusable only when its exact
                # permissions and declaration bytes still match.
                if "resolved" not in receipt:
                    continue
                selected = {field: list(by_id[owner].get(field, ())) for field in _FIELDS}
                variables = _variables(plan.structured_sections)
                names = set(selected["state_reads"]) | set(selected["state_writes"])
                if (receipt["resolved"] == selected and names <= variables.keys()
                        and receipt.get("state_declarations") ==
                            {name: _digest(variables[name]) for name in sorted(names)}):
                    continue
        stale[key] = receipt
    if not stale:
        return plan

    # The original behavior is independent of the UI action's derived
    # identity. Restore only attached owners; synthetic owners have no
    # original row and can be removed by their exact receipt identity.
    attached = {}
    replacements = {}
    for key, receipt in stale.items():
        owner = receipt["behavior_id"]
        if owner in {"source_ui." + key, "source_native." + key}:
            replacements[owner] = None
            continue
        parent = receipt.get("occurrence", receipt.get("event"))["source_requirement_id"]
        baseline = receipt.get("baseline_behavior")
        if (isinstance(baseline, dict) and receipt.get("baseline_sha256") == _digest(baseline)
                and baseline.get("behavior_id") == owner
                and baseline.get("requirement_id") == parent):
            replacements[owner] = deepcopy(baseline)
        else:
            attached.setdefault(parent, set()).add(owner)
    if attached:
        from .construction_behavior_checkpoint import BehaviorPlanningCheckpoint
        from .construction_planner import (
            author_behavior_requirements, WORKSHEET_OCCURRENCES,
            WORKSHEET_STATE_AUTHORITY,
        )
        checkpoint = BehaviorPlanningCheckpoint(scope, router)
        with checkpoint.claim():
            for parent, wanted in attached.items():
                requirement = requirements[parent]
                baseline = checkpoint.load(requirement)
                if baseline is None:
                    # No cached original exists. Re-author only this original
                    # requirement; do not offer the stale UI graph as evidence.
                    # The checkpoint may be absent after a source-provenance
                    # upgrade. Keep the same approved authority when restoring
                    # one owner; otherwise a legitimate worksheet quote can
                    # be rejected again as foreign to the original language.
                    local = {
                        key: deepcopy(scope[key]) for key in (
                            "requested_prompt", WORKSHEET_OCCURRENCES,
                            WORKSHEET_STATE_AUTHORITY,
                        ) if key in scope
                    }
                    local["requirements"] = [requirement]
                    baseline = author_behavior_requirements(local, router, checkpoint=checkpoint)
                original = {row.behavior_id: row.to_dict() for row in baseline}
                if not wanted <= original.keys():
                    raise ValueError("SOURCE_UI_STATE_ORIGINAL_OWNER_UNRESOLVED: " + parent)
                replacements.update({owner: original[owner] for owner in wanted})

    # Original per-requirement checkpoints precede state reconciliation.
    # Restore their exact previously resolved producer identities before the
    # registry projection gate inspects them; do not reallocate a collection
    # or copy permissions from the discarded UI overlay.
    bindings = scope.get("behavior_state_bindings", {})
    for owner, row in replacements.items():
        if row is None:
            continue
        for field, runtime in (("state_reads", "runtime_state_reads"),
                               ("state_writes", "runtime_state_writes")):
            canonical = []
            observations = list(row.get(runtime, ()))
            for name in row.get(field, ()):
                binding = bindings.get(name)
                if not binding:
                    canonical.append(name)
                elif binding.get("binding") == "world_state":
                    observations.append(name)
                elif binding.get("binding") == "registry_collection":
                    producer = binding.get("producer") or {}
                    target = binding["state_name"]
                    if field == "state_writes" and producer.get("behavior_id") != owner:
                        # The prior projection collapsed non-producing aliases
                        # to reads. Reconfirm the original occurrence's source
                        # has not actually requested a mutation.
                        from .runtime_source_authority import original_source_mutates_named_value
                        if original_source_mutates_named_value(row, name):
                            raise ValueError("SOURCE_UI_STATE_REGISTRY_MUTATION_REQUIRES_PRODUCER: " + name)
                        row["state_reads"] = list(dict.fromkeys([*row.get("state_reads", ()), target]))
                    else:
                        canonical.append(target)
                else:
                    canonical.append(binding["state_name"])
            row[field] = list(dict.fromkeys(canonical))
            if observations:
                row[runtime] = list(dict.fromkeys(observations))
    restored = []
    for row in rows:
        replacement = replacements.get(row["behavior_id"], row)
        if replacement is not None:
            restored.append(replacement)
    for owner, replacement in replacements.items():
        if owner not in by_id and replacement is not None:
            restored.append(replacement)
    scope["behavior_requirements"] = restored
    scope[PLAN_KEY] = {key: receipt for key, receipt in plans.items() if key not in stale}
    # Do not remove shared state declarations, stores or producer bindings:
    # other verified behaviors may still own or consume them. The recovered
    # action gets only its original baseline plus new dependency decisions.
    return replace(plan, request_scope=scope)


def _reuse_planned_ui_occurrences(router, scope, records, plans, variables, *, plan):
    """Give an equivalent action one dispatcher and its planned input contract."""
    from .host_action_occurrence import select_original_player_action
    from .player_action_modality import _forms
    def activation_verbs(behavior):
        action = select_original_player_action(behavior)
        if action is None or action["request_field"] != "trigger":
            return set()
        return _forms(action["activation_scope"]["action_anchor"])

    rows = scope["behavior_requirements"]
    by_id = {row["behavior_id"]: row for row in rows}
    claimed = {receipt["behavior_id"] for receipt in plans.values()}
    bindings = scope.get("behavior_state_bindings", {})
    changed = False
    for key, record in records.items():
        receipt = plans[key]
        ui_id = receipt["behavior_id"]
        if "occurrence" in receipt or ui_id != "source_ui." + key:
            continue
        verbs = activation_verbs({"trigger": record["trigger"]})
        from .source_interaction_partition import PARTITION, validate_partition_rows
        partition = record.get(PARTITION)
        explicit_submission = isinstance(partition, dict) and partition.get("part") == "submit"
        if explicit_submission:
            # The receipt proves the trigger existed in the approved worksheet.
            # Provenance pruning can leave the corresponding behavior trigger
            # empty; this is not permission to invent a UI action for a tick.
            validate_partition_rows([record], require_pair=False)
        candidates = {
            owner: row for owner, row in by_id.items()
            if owner not in claimed
            and row["requirement_id"] == record["source_requirement_id"]
            and not row.get("event_binding")
            and row.get("source_status") != "source_preserved_unresolved"
            and (bool(verbs & activation_verbs(row))
                 or (explicit_submission and not str(row.get("trigger") or "").strip()
                     and not row.get("source_site_ref")))
        }
        if not candidates:
            continue
        fingerprint = _digest(candidates)
        if receipt.get("distinct_occurrences_sha256") == fingerprint:
            continue
        owner = _select(router, {"ui_action": record, "original_behaviors": candidates},
            ["separate_action", *candidates], name="source_ui_occurrence_owner",
            instruction=("Select the original behavior already implemented by this exact UI action, "
                         "or separate_action. Match the actual occurrence, target, preconditions "
                         "and effects, even if the descriptions use different words. An action "
                         "that adds or omits a distinct operation cannot replace the original. "
                         "Choose only a supplied behavior ID."))
        changed = True
        if owner == "separate_action":
            receipt["distinct_occurrences_sha256"] = fingerprint
            continue

        baseline = by_id[owner]
        action = by_id.pop(ui_id)
        merged = {**action, "behavior_id": owner, "source_quote": baseline["source_quote"]}
        # Keep actual declared state and native effects from the original action.
        # Read-only descriptions without a producer are planned from the UI action.
        _retain_original_action_dependencies(merged, baseline, variables, bindings,
                                             output_names=_output_only_names(_action_io_contract(plan, record)))
        by_id[owner] = merged
        claimed.add(owner)
        receipt.update(behavior_id=owner, baseline_behavior=baseline,
                       baseline_sha256=_digest(baseline))
        receipt.pop("resolved", None)
        receipt.pop("distinct_occurrences_sha256", None)
    if changed:
        rows[:] = [by_id[row["behavior_id"]] for row in rows if row["behavior_id"] in by_id]
    return changed


def _retain_original_action_dependencies(row, baseline, variables, bindings, *, output_names=()):
    from .source_runtime_values import required_live_runtime_reads
    from .construction_behavior_state import _identifier_parts

    # An output of this action is not an external read merely because the
    # original behavior planner assigned it to a state-read slot. Preserve
    # actual trigger inputs, declared mutations, and pinned native reads.
    written = set(baseline.get("state_writes", ())) | set(baseline.get("runtime_state_writes", ()))
    trigger = _identifier_parts(row.get("trigger", ""))
    def external(name):
        binding = bindings.get(name) or {}
        aliases = {_identifier_parts(name)}
        for alias in (binding.get("original_name"), binding.get("observation")):
            if isinstance(alias, str):
                aliases.add(_identifier_parts(alias))
        if name in written or binding.get("verified_symbol_ref"):
            return True
        if any(parts and any(trigger[i:i+len(parts)] == parts
                            for i in range(len(trigger) - len(parts) + 1)) for parts in aliases):
            return True
        return not (aliases & set(output_names))

    for field, inherited in (
        ("state_reads", [name for name in baseline.get("state_reads", ()) if name in variables and external(name)]),
        ("state_writes", baseline.get("state_writes", ())),
        ("runtime_state_reads", [name for name in required_live_runtime_reads(baseline, bindings) if external(name)]),
        ("runtime_state_writes", baseline.get("runtime_state_writes", ())),
    ):
        row[field] = list(dict.fromkeys([*row.get(field, ()), *inherited]))


def _merge_native_effects(baseline, record):
    approved = record["server_action"]["intent"]
    if baseline["effects"] == approved:
        return approved
    return baseline["effects"] + "\nApproved interaction effects: " + approved


def _native_behavior_candidates(router, rows, claimed, record, event):
    from .compound_runtime_interactions import (
        compatible_runtime_behavior, runtime_interaction_event_matches, runtime_occurrence_family,
    )
    from .source_interaction_partition import PARTITION
    partition = record.get(PARTITION)
    exact_open = isinstance(partition, dict) and partition.get("part") == "open"
    candidates = [row for row in rows if row["behavior_id"] not in claimed
                  and row["requirement_id"] == record["source_requirement_id"]
                  and row.get("source_status", "grounded") == "grounded"
                  and compatible_runtime_behavior(row, event["family"])
                  and (not exact_open or runtime_occurrence_family(row) == event["family"])
                  and (not row.get("event_binding") or
                       runtime_interaction_event_matches(record, row["event_binding"]))]
    # Reuse a single original occurrence only when the exact record
    # includes its complete semantic transaction. Never replace an
    # unrelated tick, precondition, or separate operation.
    return _select_native_behavior(router, candidates, record)


def _select_native_behavior(router, candidates, record):
    matching = {r["behavior_id"]: r for r in candidates}
    exact = [r["behavior_id"] for r in candidates
             if r.get("trigger") == record["trigger"]
             and r.get("effects") == record["server_action"]["intent"]]
    chosen = exact[0] if len(exact) == 1 else _select(router, {"native_occurrence": record, "original_behaviors": matching},
        ["separate_action", *matching], name="native_interaction_occurrence_owner",
        instruction=("Select the existing same-requirement behavior only if this exact "
                     "native trigger and server effect cover its entire operation, including "
                     "guards and effects. They must be the same physical activation, not "
                     "merely the same gameplay feature. If separate, select separate_action. "
                     "No UI command or unrelated tick may replace a physical interaction.")) if matching else "separate_action"
    return [matching[chosen]] if chosen != "separate_action" else []


def _refresh_action(row, receipt, record, trigger_reads, key):
    changed = False
    if "event" in receipt and row.get("trigger") != record["trigger"]:
        if (str(row.get("trigger") or "").strip()
                and source_trigger_identity(row) != source_trigger_identity(record)):
            raise ValueError("SOURCE_UI_STATE_PLAN_TRIGGER_DRIFT: " + key)
        row["trigger"] = record["trigger"]
        changed = True
    reads = list(dict.fromkeys([*row.get("state_reads", ()), *trigger_reads]))
    if reads != list(row.get("state_reads", ())):
        row["state_reads"] = reads
        changed = True
    if changed:
        receipt.pop("resolved", None)
    return changed


def bind_source_ui_behavior_scope(router, plan, *, package, prepared=False):
    """Insert missing UI behaviors BEFORE canonical reconciliation and jobs."""
    from .construction_planner import worksheet_behavior_id
    from .source_ui_callback_authoring import _independent_occurrence
    if not prepared:
        plan = recover_source_ui_behavior_scope(router, plan, package=package)
    records = _records(plan)
    existing = plan.request_scope.get(PLAN_KEY, {})
    if not records and not existing:
        return plan
    scope = deepcopy(plan.request_scope)
    rows = scope["behavior_requirements"]
    original = deepcopy(rows)
    # A new source split invalidates prior owner receipts. Remove proven
    # copied submit tails before a native baseline can be selected again.
    if not existing:
        from .source_opening_stage_projection import project_opening_behavior_stages
        project_opening_behavior_stages(scope, records)
    counts = Counter(source_trigger_identity(row) for row in records.values())
    plans = deepcopy(existing)
    if plans:
        _validate_plan_identity(scope, {key: records[key] for key in plans}, package=package)
    claimed = {receipt["behavior_id"] for receipt in plans.values()}
    by_id = {row["behavior_id"]: row for row in rows}
    variables = _variables(plan.structured_sections)
    changed = False
    for key, record in records.items():
        trigger_reads = declared_trigger_reads(record["trigger"], variables)
        if key in plans:
            # Old action pages could choose done before selecting these
            # reads. Restore them from the existing trigger and state ABI.
            receipt = plans[key]
            row = by_id[receipt["behavior_id"]]
            changed = _refresh_action(row, receipt, record, trigger_reads, key) or changed
            continue
        native = is_native_interaction(record)
        event = native_action_contract(record) if native else source_ui_callback(record, package=package)
        owner = by_id.get(worksheet_behavior_id(key))
        if owner is not None:
            owner["trigger"] = record["trigger"]
            owner["state_reads"] = list(dict.fromkeys([*owner.get("state_reads", ()), *trigger_reads]))
            plans[key] = _worksheet_plan(record, event, native, owner)
            claimed.add(owner["behavior_id"])
            changed = True
            continue
        if native:
            candidates = _native_behavior_candidates(router, rows, claimed, record, event)
        else:
            candidates = [row for row in rows if row["behavior_id"] not in claimed
                and not _independent_occurrence(row, {**event, "source_ui_record": record})
                and same_action_source({**row, "source_requirement_id": row["requirement_id"]}, record)]
        baseline = None
        if len(candidates) == 1 and (native or counts[source_trigger_identity(record)] == 1):
            row = candidates[0]
            baseline = deepcopy(row)
            if native:
                row.update(trigger=record["trigger"],
                           intent=record["server_action"]["intent"],
                           effects=_merge_native_effects(baseline, record))
        else:
            row = {"behavior_id": ("source_native." if native else "source_ui.") + key, "requirement_id": record["source_requirement_id"],
                   "intent": record["server_action"]["intent"], "source_quote": record["trigger"],
                   "trigger": record["trigger"], "effects": record["server_action"]["intent"],
                   "state_reads": [], "state_writes": [], "source_status": "grounded"}
            if native:
                parent = next(r for r in scope["requirements"]
                              if r["requirement_id"] == row["requirement_id"])
                row["source_quote"] = (parent.get("source_span") or {}).get("text") or parent["statement"]
            if any(item["behavior_id"] == row["behavior_id"] for item in rows):
                raise ValueError("SOURCE_UI_STATE_BEHAVIOR_ID_COLLISION")
            rows.append(row)
        claimed.add(row["behavior_id"])
        # UI actions have a separate producer. A native action has no
        # invented event: retain a compatible inspected binding, if present,
        # otherwise let the regular native source planner choose the hook.
        if not native:
            row.pop("event_binding", None)
            row["trigger"] = record["trigger"]
        if baseline is not None:
            row.update({field: [] for field in _FIELDS})
            _retain_original_action_dependencies(
                row, baseline, variables, scope.get("behavior_state_bindings", {}),
                output_names=_output_only_names(_action_io_contract(plan, record)))
        row["state_reads"] = list(dict.fromkeys([*row.get("state_reads", ()), *trigger_reads]))
        decisions = _plan_action(router, plan, record, original, row)
        plans[key] = {"record_sha256": _digest(record), ("occurrence" if native else "event"): event,
                      "dependency_schema": _DEPENDENCY_SCHEMA,
                      "behavior_id": row["behavior_id"], "decisions": decisions,
                      "semantic_status": "model_authored_unverified"}
        if baseline is not None:
            plans[key]["baseline_behavior"] = baseline
            plans[key]["baseline_sha256"] = _digest(baseline)
        changed = True
    changed = _reuse_planned_ui_occurrences(router, scope, records, plans, variables, plan=plan) or changed
    if not changed:
        return plan
    scope[PLAN_KEY] = plans
    _validate_plan_identity(scope, records, package=package)
    return replace(plan, request_scope=scope)


def planned_ui_events(scope):
    return {row["behavior_id"]: row["event"] for row in scope.get(PLAN_KEY, {}).values()
            if "event" in row and "occurrence" not in row}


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
            if binding.get("binding") in {"new_scalar_state", "canonical_state"}:
                # A previously unbound observation may have acquired an exact
                # canonical producer. Validate that binding, including native
                # ownership and the declared scope, before translating the
                # old decision's reference. Keep its original quote and access.
                from .construction_behavior_state import _validate_replayed_binding
                _validate_replayed_binding(name, binding, list(variables.values()))
                name, kind = binding["state_name"], "canonical"
                if name not in variables:
                    raise ValueError("SOURCE_UI_STATE_CANONICAL_DECLARATION_MISSING: " + name)
            elif kind != "runtime":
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


def validate_native_interaction_owners(plan, *, package):
    if not native_interactions(plan.structured_sections):
        return
    records = _records(plan)
    native = {key: record for key, record in records.items() if is_native_interaction(record)}
    plans, rows = _validate_plan_identity(plan.request_scope, records, package=package)
    from .compound_runtime_interactions import runtime_interaction_event_matches
    variables = _variables(plan.structured_sections)
    for key, record in native.items():
        receipt = plans[key]
        row = rows[receipt["behavior_id"]]
        names = set(row.get("state_reads", ())) | set(row.get("state_writes", ()))
        if (row.get("trigger") != record["trigger"]
                or row.get("source_status", "grounded") != "grounded"
                or not names <= variables.keys()
                or receipt.get("state_declarations") != {name: _digest(variables[name]) for name in sorted(names)}
                or receipt.get("runtime_verified") is not False
                or record["server_action"]["intent"] not in row.get("effects", "")
                or "resolved" not in receipt
                or receipt.get("resolved") != {field: list(row.get(field, ())) for field in _FIELDS}
                or (row.get("event_binding") and
                    not runtime_interaction_event_matches(record, row["event_binding"]))):
            raise ValueError("NATIVE_INTERACTION_OWNER_DRIFT: " + key)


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
                or row.get("trigger") != callback["trigger"]
                or receipt.get("dependency_schema") not in _DEPENDENCY_SCHEMAS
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
