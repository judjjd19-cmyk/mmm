"""Separate source-owned action execution from material content identities.

The migration changes derived graph facts only. User text, worksheet rows,
accepted behaviors, and native occurrence receipts remain unchanged.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping

from .prompt_fact_types import FactType
from .implementation_fact import FactProvenance

_MATERIAL = {
    FactType.CUSTOM_ITEM_BEHAVIOR: FactType.ITEM_EXISTS,
    FactType.CUSTOM_BLOCK_BEHAVIOR: FactType.BLOCK_EXISTS,
}
_ACTION_RELATIONS = frozenset({"opens", "controls", "spawns", "transports_to", "synchronizes"})
_NATIVE_GROUP = "resources_and_ui.interactions"


def _grouped_native_owners(plan, owner_by_ref, gameplay):
    """Account for every original interaction row, not just a convenient subset."""
    from .source_ui_actions import native_action_contract, native_interaction_coverage_refs
    from .construction_direct_writer import _digest
    from .source_ui_state_planning import PLAN_KEY

    design = plan.content_design
    owners = design.get("_request_runtime_owners", ())
    if _NATIVE_GROUP not in native_interaction_coverage_refs(plan.structured_sections, owners):
        return {}
    rows = plan.structured_sections["resources_and_ui"]["specification"]["interactions"]
    scope = plan.request_scope
    receipts = scope.get(PLAN_KEY) or {}
    behaviors = {row["behavior_id"]: row for row in scope.get("behavior_requirements", ())}
    modules, features = [], []
    for i, record in enumerate(rows):
        native = native_action_contract(record)
        feature = record["source_requirement_id"]
        owner = owner_by_ref.get((feature, f"{_NATIVE_GROUP}[{i}]"))
        receipt = receipts.get(native["action_id"]) or {}
        behavior = behaviors.get(receipt.get("behavior_id")) or {}
        action = record.get("server_action")
        effect = action.get("intent") if isinstance(action, Mapping) else action
        if (not owner or feature not in gameplay
                or receipt.get("record_sha256") != _digest(record)
                or receipt.get("occurrence") != native
                or "resolved" not in receipt
                or behavior.get("requirement_id") != feature
                or behavior.get("source_status", "grounded") != "grounded"
                or behavior.get("trigger") != record["trigger"]
                or not isinstance(effect, str) or not effect
                or effect not in str(behavior.get("effects") or "")):
            return {}
        modules.append(owner)
        features.append(feature)
    statement = ("Implement the declared resources_and_ui.interactions obligation from the "
                 "authoritative source_records supplied with this requirement.")
    clause = (statement + "\nAuthoritative authored source_records: "
              + json.dumps(rows, ensure_ascii=False, sort_keys=True))
    return {
        (requirement["requirement_id"], clause): (
            tuple(dict.fromkeys(modules)), tuple(dict.fromkeys(features)))
        for requirement in design.get("_content_requirements", ())
        if requirement.get("coverage_ref") == _NATIVE_GROUP
        and requirement.get("source_records") == rows
    }


def _owner_context(plan):
    owners = plan.content_design.get("_request_runtime_owners", ())
    gameplay = {row["requirement_id"]: row for row in plan.request_scope.get("requirements", ())
                if row.get("implementation_role", "gameplay") == "gameplay"}
    owner_by_ref = {(owner["feature_id"], ref): owner["owner_module"]
                    for owner in owners for ref in owner["worksheet_record_refs"]
                    if owner["feature_id"] in gameplay}
    return owners, gameplay, owner_by_ref


def interaction_fact_owners(plan, facts):
    """Map redundant action facts to the source-feature module tuples."""
    from .authored_content_contract import _gameplay_content_requirements
    from .request_record_ownership import SOURCE_REQUIREMENT

    owners, gameplay, owner_by_ref = _owner_context(plan)
    if not owners or not any(fact.fact_type in _MATERIAL for fact in facts):
        return {}
    clauses = {}
    for row in _gameplay_content_requirements(plan.structured_sections, requested_prompt=plan.requested_prompt):
        context = row["design_context"]
        ref = f"{context['source_section']}.{context['source_concern']}[{context['source_index']}]"
        feature = context["gameplay_record"].get(SOURCE_REQUIREMENT)
        owner = owner_by_ref.get((feature, ref))
        if owner:
            clauses[row["requirement_id"], row["statement"]] = (owner,)

    grounded = {row.get("requirement_id") for row in plan.request_scope.get("behavior_requirements", ())
                if row.get("source_status", "grounded") == "grounded"
                and row.get("trigger") and row.get("effects")}
    for owner in owners:
        feature = owner["feature_id"]
        if feature in gameplay and feature in grounded and owner["worksheet_record_refs"]:
            clauses[feature, gameplay[feature]["statement"]] = (owner["owner_module"],)

    grouped = _grouped_native_owners(plan, owner_by_ref, gameplay)
    clauses.update({key: value[0] for key, value in grouped.items()})
    identities = {(fact.subject, fact.fact_type) for fact in facts}
    return {
        fact.fact_id: clauses[fact.parent_requirement, fact.source_clause]
        for fact in facts if fact.fact_type in _MATERIAL and fact.provenance == FactProvenance.DESIGN
        and (fact.subject, _MATERIAL[fact.fact_type]) in identities
        and (fact.parent_requirement, fact.source_clause) in clauses
    }


def _references(value, identity):
    # Count namespace IDs and path segments as well as exact bare IDs.
    # Uncertainty preserves the potential material dependency.
    return bool(re.search(r"(?<![A-Za-z0-9_])" + re.escape(identity)
                          + r"(?![A-Za-z0-9_])",
                          json.dumps(value, ensure_ascii=False, default=str)))


def redundant_synthetic_material(plan, modules, facts, duplicates):
    """Retire only an unreferenced, automatically synthesized action-owner.

    All original native records must have finalized, matching feature owners.
    Every feature must retain independently authored material of the same
    kind. Independent facts or any external reference preserve the base.
    Outgoing action-only relations remain represented by the original
    worksheet and its runtime feature, not a second registered object.
    """
    _, gameplay, owner_by_ref = _owner_context(plan)
    grouped = _grouped_native_owners(plan, owner_by_ref, gameplay)
    entities = {row["entity_id"]: row for row in plan.content_design.get("_content_entities", ())}
    modules_by_id = {module.module_id: module for module in modules}
    facts_by_id = {fact.fact_id: fact for fact in facts}
    retired, removed_facts = set(), set()
    for fact_id in duplicates:
        action = facts_by_id[fact_id]
        subject = action.subject
        scope = grouped.get((action.parent_requirement, action.source_clause))
        entity = entities.get(subject)
        module = modules_by_id.get(subject)
        base = facts_by_id.get(subject + ".interaction_owner")
        if (not scope or entity is None or module is None or base is None
                or set(entity.get("requirement_refs", ())) != {action.parent_requirement}
                or set(module.config.get("requirement_refs", ())) != {action.parent_requirement}
                or entity.get("kind") != ("custom_block_behavior" if action.fact_type == FactType.CUSTOM_BLOCK_BEHAVIOR
                                           else "custom_item_behavior")
                or base.subject != subject or base.fact_type != _MATERIAL[action.fact_type]
                or base.provenance != FactProvenance.DESIGN
                or (base.parent_requirement, base.source_clause) !=
                    (action.parent_requirement, action.source_clause)):
            continue
        independent = {item.parent_requirement for item in facts
                       if item.fact_type == base.fact_type and item.subject != subject
                       and item.fact_id == item.subject + ".exists"
                       and item.subject in modules_by_id}
        if not set(scope[1]) <= independent:
            continue
        local = {action.fact_id, base.fact_id}
        for item in facts:
            if (item.subject == subject and item.fact_id in duplicates
                    and (item.parent_requirement, item.source_clause) ==
                        (action.parent_requirement, action.source_clause)):
                local.add(item.fact_id)
            if (item.subject == subject and item.fact_type == FactType.CONTENT_RELATION
                    and isinstance(item.value, Mapping)
                    and item.value.get("relation") in _ACTION_RELATIONS
                    and item.parent_requirement == action.parent_requirement
                    and item.object in modules_by_id):
                local.add(item.fact_id)
        if any(item.fact_id not in local and
               (item.subject == subject or _references(item.to_dict(), subject))
               for item in facts):
            continue
        if any(other.module_id != subject and
               _references({"config": other.config, "depends_on": other.depends_on}, subject)
               for other in modules):
            continue
        if any(_references(value, subject) for value in (
                plan.structured_sections, plan.request_scope, getattr(plan, "typed_plan_ir", {}),
                plan.content_design.get("assets", ()),
                plan.content_design.get("_runtime_item_conversions", {}))):
            continue
        retired.add(subject)
        removed_facts.update(local)
    return retired, removed_facts
