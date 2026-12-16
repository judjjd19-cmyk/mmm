"""Resolve one finite derived clock value before consumer or Java authoring.

This module records exact worksheet identities, not prompt vocabulary. A
candidate is not a clock decision. The clock backend must still adjudicate
the original source, all draft writers and its inspected native ABI.
"""
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
import re
from collections.abc import Mapping

REVIEW = "clock_source_reviews"
KIND = "finite_clock_source_candidate"

# Each record is an approved source address. Never collect generated Java,
# behavior prose or draft state assignments as independent producer evidence.
_CONCERNS = (
    ("persistence", ("stored_state", "load_behavior")),
    ("algorithm", ("steps", "formulae")),
    ("integration", ("responsibilities", "module_interfaces", "entry_points")),
    ("behavior_contract", ("ordering_and_timing",)),
)
_SCOPE_OWNERS = {"world", "server", "global", "system", "player"}


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":")).encode()).hexdigest()


def candidate_evidence(sections, variable):
    from .structured_state_runtime import finite_state_values
    name = variable.get("name")
    values = finite_state_values(variable)
    if (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", name)
            or variable.get("owner") not in _SCOPE_OWNERS
            or not 2 <= len(values) <= 128 or variable.get("default") != values[0]):
        return None
    # A use of the name is only evidence to review the exact owner, never
    # an assertion that this variable is time-derived.
    pattern = re.compile(r"(?<![A-Za-z0-9_])" + re.escape(name) + r"(?![A-Za-z0-9_])")
    records = {}
    exact = []
    for section, concerns in _CONCERNS:
        specification = sections.get(section, {}).get("specification", {})
        for concern in concerns:
            for i, record in enumerate(specification.get(concern, ())):
                if not isinstance(record, Mapping) or not record.get("source_requirement_id"):
                    continue
                ref = f"{section}.{concern}[{i}]"
                records[ref] = deepcopy(record)
                if pattern.search(json.dumps(record, ensure_ascii=False)):
                    exact.append(ref)
    if not exact:
        return None
    owners = {records[ref]["source_requirement_id"] for ref in exact}
    relevant = {ref: row for ref, row in records.items()
                if row["source_requirement_id"] in owners}
    from .compound_runtime_interactions import project_runtime_interactions, sampled_clock_trigger
    interactions = sections.get("resources_and_ui", {}).get("specification", {}).get("interactions", ())
    # Use stable occurrence identity, not the mutable typed action body.
    occurrences = [{"source_requirement_id": row["source_requirement_id"],
                    "trigger": row["trigger"]}
                   for row in project_runtime_interactions(interactions)
                   if row.get("source_requirement_id") in owners
                   and sampled_clock_trigger(row.get("trigger"))]
    return {"kind": KIND, "records": relevant, "named_refs": exact,
            "clock_occurrences": occurrences}


def valid_witness(evidence, reference):
    return (isinstance(reference, str)
            and reference in evidence.get("records", {})
            and reference in evidence.get("named_refs", ()))


def review_identity(variable, evidence, sections):
    # A keep-existing decision must expire if its actual write program
    # changes, even when the producer evidence remains identical.
    state = sections.get("state_model", {}).get("specification", {})
    name = variable["name"]
    writers = []
    for concern, field in (("updates", "mutation"), ("transitions", "mutation"),
                           ("initialization", "initial_state"), ("cleanup", "action")):
        for i, row in enumerate(state.get(concern, ())):
            writes = list(row.get(field) or ())
            marker = row.get("source_execution_required")
            if isinstance(marker, Mapping):
                writes.extend(marker.get("rejected_mutation") or ())
            if any(isinstance(write, Mapping) and write.get("target") == name
                   for write in writes):
                writers.append([concern, i, row])
    return digest([variable, evidence, writers])


def needs_source_review(sections, scope):
    """Only unreviewed candidates require a new early producer decision."""
    variables = sections.get("state_model", {}).get("specification", {}).get("variables", ())
    policies = scope.get("clock_owned_state_policies", {})
    from .source_state_producer_authority import KEY as PRODUCER_OWNERS
    reviews = scope.get(REVIEW, {})
    for variable in variables:
        if variable.get("name") in policies or variable.get("name") in scope.get(PRODUCER_OWNERS, {}):
            continue
        evidence = candidate_evidence(sections, variable)
        if evidence is not None and reviews.get(variable["name"]) != review_identity(variable, evidence, sections):
            return True
    return False


def invalidate_behavior_projection(plan):
    """Retain reviewed requirements/worksheet; retire dependent behavior ABI.

    Block aliases themselves are behavior-bound; restore their declarations
    before removing the owner receipts. A recompiled plan derives every
    consumer and callback from the new authority instead of reusing an old
    write permission.
    """
    from .block_state_identity import restore_block_state_declarations_for_replanning
    plan = restore_block_state_declarations_for_replanning(plan)
    scope = deepcopy(plan.request_scope)
    for key in (
        "approved_worksheet_occurrences", "approved_state_access_contract",
        "behavior_requirements", "behavior_state_bindings", "source_ui_behavior_plan",
        "scoped_state_owner_resolutions",
        "source_opening_stage_projections",
        "behavior_source_remainders", "behavior_owned_source_remainders",
        "behavior_state_scope_joins", "behavior_source_reauthoring",
        "behavior_execution_owners", "block_instance_sampling",
        "placed_instance_state_contracts", "native_inventory_transaction_contracts",
        "clock_behavior_delegations", "clock_consumer_projections",
        "autonomous_native_partitions", "source_operation_graph_decisions", "ordered_behavior_sequence_owners",
        "cross_scope_dataflow_decisions", "cross_scope_dataflow_owners",
        "callback_state_owner_rebindings", "conversion_player_effect_contracts",
    ):
        scope.pop(key, None)
    return replace(plan, request_scope=scope, typed_plan_ir={})
