from __future__ import annotations

"""Shared ownership contract for authored resource/UI content lowering.

Each active resource/UI concern remains an owned coverage obligation with its original
gameplay context. Concrete-content concerns may require an entity binding, while
engineering-only registry/data-resource concerns may contribute zero content identities
and remain host/content-graph constraints rather than forcing a synthetic Typed PlatformIR
module. Path rows likewise constrain deterministic artifact placement and never force the
model to invent an otherwise nonexistent Minecraft content entity.
"""

import hashlib
import json
from collections import defaultdict
from collections.abc import Mapping
from copy import deepcopy
from typing import Any

from .authored_structured_design import active_concern_records
from .content_design_contract import CONTENT_CONCERN_KINDS, CONTENT_KIND_TO_FACT_TYPE
from .request_record_ownership import SOURCE_REQUIREMENT


# Gameplay records are also content discovery inputs. They must never be
# replaced by a UI-only description merely because the resources worksheet
# happens to have three driver concerns.
GAMEPLAY_CONTENT_DRIVER_CONCERNS: dict[str, tuple[str, ...]] = {
    # One small task per playable entry and per ordered gameplay step.
    # Actors, limits and postconditions are context, not independent item
    # identities. Asking for entities for all of those was a call explosion.
    "integration": ("entry_points",),
    # A step can be a mere predicate ("is launch ready?"). The actual
    # resource spending, assembly and combat state writers live in
    # atomic_mutations. Dropping them produced four display-only GUIs for
    # an authored space progression mod despite its transaction contract.
    "algorithm": ("steps", "atomic_mutations"),
    # Only used when neither explicit entries nor steps were authored.
    "behavior_contract": ("outputs",),
}


def gameplay_record_requirement(record, section, concern, ordinal, requested_prompt):
    """One stable source identity shared by discovery and replay checks."""
    statement = json.dumps(record, ensure_ascii=False, sort_keys=True)
    label = f"{section}.{concern}[{ordinal}]"
    digest = hashlib.sha256(
        (requested_prompt + "\n" + label + "\n" + statement).encode("utf-8")
    ).hexdigest()[:16]
    return {
        "requirement_id": f"gameplay_{digest}",
        "statement": f"Implement gameplay obligation {label}: {statement}",
        "source_span": {"text": statement},
        "design_context": {
            "requested_prompt": requested_prompt,
            "source_section": section,
            "source_concern": concern,
            "source_index": ordinal,
            "gameplay_record": deepcopy(record),
        },
    }


def _gameplay_content_requirements(
    structured_sections: Mapping[str, Any],
    *,
    requested_prompt: str,
) -> list[dict[str, Any]]:
    """Preserve every authored gameplay record as one small content-discovery task.

    Unknown concern names are retained. Grouping per concern avoids asking the
    local model to reprocess the entire feature specification as one huge prompt.
    These are discovery requirements, not proof of successful implementation.
    """
    requirements: list[dict[str, Any]] = []
    explicit = any(
        active_concern_records(structured_sections, section).get(concern)
        for section in ("integration", "algorithm")
        for concern in GAMEPLAY_CONTENT_DRIVER_CONCERNS[section]
    )
    for section, concerns in GAMEPLAY_CONTENT_DRIVER_CONCERNS.items():
        if section == "behavior_contract" and explicit:
            continue
        available = active_concern_records(structured_sections, section)
        for concern in concerns:
            for ordinal, record in enumerate(available.get(concern, ())):
                requirements.append(gameplay_record_requirement(
                    record, section, concern, ordinal, requested_prompt))
    return requirements


def runtime_owned_atomic_discovery(rows, request_scope):
    """Find worksheet transactions whose explicit source already owns execution."""
    gameplay_ids = {row["requirement_id"] for row in request_scope.get("requirements", ())
                    if row.get("implementation_role", "gameplay") == "gameplay"}
    return {
        row["requirement_id"]: row for row in rows
        if row["design_context"]["source_concern"] == "atomic_mutations"
        and row["design_context"]["gameplay_record"].get(SOURCE_REQUIREMENT) in gameplay_ids
    }


def _unique_content_requirements(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Preserve every source obligation even if two features share a source ID.

    The request-scope extractor may legitimately quote overlapping source
    passages. Historical checkpoints can therefore contain the same source
    ID for different obligations. Only the content-graph ownership key needs
    disambiguation; retain the original source ID for traceability.
    """
    seen: set[str] = set()
    first_by_id: dict[str, tuple[int, dict[str, Any]]] = {}
    result: list[dict[str, Any]] = []
    for position, original in enumerate(rows):
        row = deepcopy(original)
        rid = row.get("requirement_id")
        if not isinstance(rid, str) or not rid.strip():
            print(
                "CONTENT_REQUIREMENT_DIAGNOSTIC: "
                + json.dumps({
                    "reason": "catalog_missing_id", "index": position,
                    "requirement": row,
                }, ensure_ascii=False, sort_keys=True, default=str),
                flush=True,
            )
            raise ValueError(
                f"CONTENT_REQUIREMENT_ID_MISSING: catalog entry {position}"
            )
        if rid in seen:
            identity = json.dumps(
                {
                    "original_id": rid,
                    "entry": position,
                    "statement": row.get("statement"),
                    "source_span": row.get("source_span"),
                },
                ensure_ascii=False, sort_keys=True, default=str,
            )
            digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
            candidate = "content_req_" + digest[:20]
            suffix = 20
            while candidate in seen:
                suffix += 2
                candidate = "content_req_" + digest[:suffix]
            first_index, first_requirement = first_by_id[rid]
            print(
                "CONTENT_REQUIREMENT_ID_COLLISION: "
                + json.dumps({
                    "reason": "duplicate_catalog_id",
                    "original_id": rid,
                    "first_index": first_index,
                    "first_requirement": first_requirement,
                    "duplicate_index": position,
                    "duplicate_requirement": original,
                    "assigned_content_id": candidate,
                }, ensure_ascii=False, sort_keys=True, default=str),
                flush=True,
            )
            row["source_requirement_id"] = rid
            row["requirement_id"] = candidate
        else:
            first_by_id[rid] = (position, deepcopy(row))
        # A future source ID may equal a previously generated content ID.
        # Preserve provenance for those collisions as well.
        first_by_id.setdefault(row["requirement_id"], (position, deepcopy(row)))
        seen.add(row["requirement_id"])
        result.append(row)
    return result


CONTENT_GRAPH_DRIVER_CONCERNS = (
    # Only concerns that can identify player-facing content are model-authored
    # requirements. Engineering-only rows are host constraints and never become
    # independent semantic requirements or decision-authoring calls.
    "assets",
    "interactions",
    "displayed_state",
)

CONTENT_GRAPH_HOST_CONSTRAINT_CONCERNS = frozenset({
    "paths",
    "registries",
    "data_resources",
})

CONTENT_GRAPH_CONTEXT_CONCERNS = (
    *CONTENT_GRAPH_DRIVER_CONCERNS,
    *tuple(sorted(CONTENT_GRAPH_HOST_CONSTRAINT_CONCERNS)),
)

# A source-owned resource/UI concern is an IMPLEMENTATION obligation, never
# proof that a *new* Minecraft content identity must be generated. It can be
# implemented by existing content, a bound runtime function, or a deterministic
# platform backend. The content-graph may discover zero new identities; later
# content_owned_refs and the Typed PlanIR host-support gate must still prove
# executable coverage of the original concern. This rule is identical for
# every concern and does not depend on prompt vocabulary.
CONTENT_CONCERN_MINIMUM_ENTITY_COUNT = {
    concern: 0 for concern in CONTENT_CONCERN_KINDS
}


# Cross-stage ownership for resources_and_ui.  These sets are the authority used by
# planning coverage, Typed PlatformIR and production lowering.  Do not duplicate
# concern-name lists in downstream stages.
RESOURCE_POLICY_CONCERNS = frozenset({
    "missing_resources",
    "accessibility",
})

RESOURCES_AND_UI_OWNED_CONCERNS = frozenset({
    *CONTENT_GRAPH_CONTEXT_CONCERNS,
    *RESOURCE_POLICY_CONCERNS,
})


def physical_instance_obligations(sections, requirement_ids):
    """Project actual native block/clock endpoints from approved worksheets.

    This is not a second discovery of every content kind. A feature that
    combines native block actions and autonomous clock operations needs its
    physical lifetime resolved separately from its inventory-item catalogue.
    Vanilla-only interactions may return no NEW block.
    """
    from .source_ui_actions import native_interactions
    from .compound_runtime_interactions import runtime_occurrence_family
    grouped = {}
    for row in native_interactions(sections, requirement_ids=requirement_ids):
        parent = row.get(SOURCE_REQUIREMENT)
        family = runtime_occurrence_family(row)
        if family in {"block_use", "block_attack", "block_break", "sampled_world_clock"}:
            grouped.setdefault(parent, {}).setdefault(family, []).append(row)
    # A typed lifecycle entry is also an approved recurring activation.
    # Preserve it under its own family: a server tick is not necessarily a
    # sampled world-clock transition. Join only on the exact source owner.
    entry_points = active_concern_records(sections, "integration").get("entry_points", ())
    for row in entry_points:
        parent = row.get(SOURCE_REQUIREMENT) if isinstance(row, Mapping) else None
        if parent in grouped and row.get("trigger") == "server_tick":
            grouped[parent].setdefault("server_tick", []).append(deepcopy(row))
    result = {}
    for parent, groups in grouped.items():
        if (not {"sampled_world_clock", "server_tick"}.intersection(groups)
                or not {"block_use", "block_attack", "block_break"}.intersection(groups)):
            continue
        related = []
        for section, concerns in {
            "persistence": ("stored_state", "load_behavior"),
            "algorithm": ("steps", "branches", "atomic_mutations"),
            "behavior_contract": ("entry_conditions", "outputs", "ordering_and_timing"),
            "resources_and_ui": ("registries", "data_resources", "assets"),
        }.items():
            available = active_concern_records(sections, section)
            for concern in concerns:
                related.extend({"record_ref": f"{section}.{concern}[{i}]", "record": deepcopy(row)}
                               for i, row in enumerate(available.get(concern, ()))
                               if isinstance(row, Mapping) and row.get(SOURCE_REQUIREMENT) == parent)
        result[parent] = {"occurrences": groups, "source_records": related}
    return result


def content_request_catalog(
    structured_sections: Mapping[str, Any],
    *,
    requested_prompt: str = "",
    request_scope: Mapping[str, Any] | None = None,
    source_platform_refs: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Bind resource/UI constraints to the gameplay requirement they implement."""

    records = active_concern_records(
        structured_sections,
        "resources_and_ui",
    )
    host_constraints = {
        concern: deepcopy(records.get(concern, []))
        for concern in CONTENT_GRAPH_HOST_CONSTRAINT_CONCERNS
        if records.get(concern)
    }
    # Preserve the execution owner when deciding whether a resource can be
    # lowered to an unconditional native recipe. Content discovery remains
    # concern-scoped; only the resource producer receives this evidence.
    # The scope only carries feature statements; actual action conditions
    # are authored in the structured worksheet before content production.
    # Keep those records intact, keyed to their exact original requirement.
    owner_rows = []
    for section, concerns in {
        "behavior_contract": ("entry_conditions", "outputs", "success_postconditions", "ordering_and_timing"),
        "state_model": ("transitions", "updates"),
        "algorithm": ("steps", "branches", "atomic_mutations"),
        "integration": ("entry_points", "responsibilities"),
        "authority_and_network": ("decisions",),
        "resources_and_ui": ("interactions",),
        "failure_and_limits": ("invalid_inputs",),
    }.items():
        section_records = records if section == "resources_and_ui" else active_concern_records(
            structured_sections, section)
        for concern in concerns:
            for record in section_records.get(concern, ()):
                if isinstance(record, Mapping) and record.get("source_requirement_id"):
                    owner_rows.append({"requirement_id": record["source_requirement_id"],
                                       "source_section": section, "source_concern": concern,
                                       "record": deepcopy(record)})
    if owner_rows:
        host_constraints["resource_execution_behaviors"] = owner_rows
    if request_scope and request_scope.get("requirements"):
        identifiers = {r["requirement_id"] for r in request_scope["requirements"]}
        physical = physical_instance_obligations(structured_sections, identifiers)
        if physical:
            host_constraints["physical_instance_obligations"] = physical
    gameplay_requirements = _gameplay_content_requirements(
        structured_sections, requested_prompt=requested_prompt,
    )
    if request_scope and request_scope.get("requirements"):
        # Source-owned features execute actions; the content catalogue owns
        # actual material identities, not duplicate action-shaped registries.
        if any(row.get("implementation_role", "gameplay") == "gameplay"
               for row in request_scope["requirements"]):
            host_constraints["content_identity_policy"] = "material_and_runtime_separate_v1"
        owned = runtime_owned_atomic_discovery(gameplay_requirements, request_scope)
        from .content_state_access import CONSTRAINT, lookup_owners
        lookups = lookup_owners(structured_sections, request_scope, gameplay_requirements)
        if lookups:
            host_constraints[CONSTRAINT] = lookups
        # An original feature names the desired outcome; its authored
        # integration entry points and ordered algorithm steps independently
        # specify the executable owners/actions needed to reach that outcome.
        # Replacing this graph with the coarse request list discarded every
        # step when request_scope was present (e.g. crop growth and harvesting),
        # then content discovery produced only passive items. Only an atomic
        # mutation already owned by a source-runtime transaction is omitted.
        unresolved_gameplay = [
            row for row in gameplay_requirements
            if row["requirement_id"] not in owned
            and row["requirement_id"] not in lookups
        ]
        request_features = [{
            "requirement_id": row["requirement_id"], "statement": row["statement"],
            "source_span": deepcopy(row.get("source_span", {})),
            "design_context": {
                "source_section": "request_scope",
                "source_concern": "features", "source_feature": {
                    key: deepcopy(row[key]) for key in (
                        "requirement_id", "statement", "search_query", "source_span",
                        "implementation_role",
                    ) if key in row
                },
                "scope_policy": "Implement this original feature; supporting worksheet rows cannot narrow it.",
            },
        } for row in request_scope["requirements"]]
        gameplay_requirements = [*request_features, *unresolved_gameplay]
    # The completed structured_sections remain the canonical authority for
    # every prerequisite and resource constraint. Content discovery must receive
    # only its owned concern: the prior implementation embedded the entire
    # upstream design and every resource concern in EACH requirement, then
    # duplicated the focused rows in requirement and source_records. This grows
    # prompts with unrelated worksheet work and can overflow before generation.
    requirements = []
    for concern in CONTENT_GRAPH_DRIVER_CONCERNS:
        rows = records.get(concern)
        coverage_ref = f"resources_and_ui.{concern}"
        if not rows:
            continue
        # Source-platform routing proves an owner was ASSIGNED, not that
        # any asset/data/UI producer was actually materialized. Suppressing
        # content discovery here left a one-method bridge responsible for
        # producing every missing piece of a composite source requirement.
        # Keep independent content discovery for all content-driver concerns;
        # the normal source/identity receipts own downstream deduplication.
        # A concern's checkpoint identity must not change because an unrelated
        # concern or upstream rendering detail changed.
        canonical_rows = json.dumps(
            rows, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        )
        digest = hashlib.sha256(
            (requested_prompt + "\n" + coverage_ref + "\n" + canonical_rows).encode("utf-8")
        ).hexdigest()[:16]
        requirement_id = f"content_{concern}_{digest}"
        focused_statement = (
            f"Implement the declared {coverage_ref} obligation from the "
            "authoritative source_records supplied with this requirement."
        )
        requirements.append({
            "requirement_id": requirement_id,
            "statement": focused_statement,
            "source_span": {"text": canonical_rows},
            "design_context": {
                "requested_prompt": requested_prompt,
                "source_section": "resources_and_ui",
                "source_concern": concern,
            },
            "coverage_ref": coverage_ref,
            "source_records": deepcopy(rows),
            "allowed_content_kinds": list(CONTENT_CONCERN_KINDS[concern]),
            "minimum_entity_count": CONTENT_CONCERN_MINIMUM_ENTITY_COUNT[concern],
        })

    return {
        "requirements": _unique_content_requirements([*gameplay_requirements, *requirements]),
        "host_constraints": host_constraints,
    }


def data_resource_source_json(row: Mapping[str, Any]) -> str:
    return json.dumps(
        dict(row), ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str,
    )


def materialized_data_resource_indices(
    source_rows: list[dict[str, Any]],
    design: Mapping[str, Any],
) -> frozenset[int]:
    """Match source row indices to distinct resource facts and their producers."""
    from .content_design_contract import resource_definition_kind_for_data_resource

    modules = {
        row.get("module_id"): row
        for row in design.get("modules", ())
        if isinstance(row, Mapping)
    }
    facts = {
        (row.get("subject"), row.get("fact_type")): row
        for row in design.get("_implementation_facts", ())
        if isinstance(row, Mapping)
    }
    candidates = defaultdict(list)
    for node in design.get("_content_entities", ()):
        if not isinstance(node, Mapping) or node.get("host_derived_resource_definition") is not True:
            continue
        index = node.get("source_resource_record_index")
        digest = node.get("source_resource_record_sha256")
        if type(index) is int and isinstance(digest, str):
            candidates[index, digest].append(node)

    used_subjects: set[str] = set()
    proven = set()
    for index, row in enumerate(source_rows):
        kind = resource_definition_kind_for_data_resource(row.get("kind", ""))
        purpose = str(row.get("purpose") or "").strip()[:128]
        if not purpose:
            continue
        source_id = row.get("source_requirement_id")
        source_clause = data_resource_source_json(row)
        digest = hashlib.sha256(source_clause.encode("utf-8")).hexdigest()
        nodes = candidates[index, digest]
        collection = [node for node in nodes if "recipe_collection_size" in node]
        if collection:
            # Match the whole source-owned recipe set. A partial set must
            # still reach the source planner rather than losing its owner.
            subjects = {node["entity_id"] for node in collection
                        if isinstance(node.get("entity_id"), str)}
            if (len(subjects) == len(collection)
                    and not subjects.intersection(used_subjects)
                    and all(node["recipe_collection_size"] == len(collection)
                            and source_id and source_id in node.get("requirement_refs", ())
                            and node.get("kind") in {"crafting_recipe", "smelting_recipe"}
                            and _materialized_resource_fact(
                                node, source_id, source_clause, modules, facts, design,
                            ) for node in collection)):
                used_subjects.update(subjects)
                proven.add(index)
            continue
        if kind is None and isinstance(source_id, str) and source_id:
            # The original model's 'registry' descriptor did not identify
            # a specific producer. A legacy inferred tag cannot own a
            # generic lookup/conversion record. Keep the source row active.
            typed = {
                node.get("typed_resource_selection_v1")
                for node in nodes
                if node.get("typed_resource_selection_v1") in {
                    "crafting_recipe", "smelting_recipe",
                }
                and node.get("typed_resource_selection_v1") == node.get("kind")
                and source_id in node.get("requirement_refs", ())
            }
            if len(typed) == 1:
                kind = next(iter(typed))
        if kind is None:
            continue
        matches = []
        for node in nodes:
            entity_id = node.get("entity_id")
            if (
                not isinstance(entity_id, str)
                or entity_id in used_subjects
                or node.get("kind") != kind
                or node.get("role") != purpose
            ):
                continue
            if _materialized_resource_fact(node, source_id, source_clause, modules, facts, design):
                matches.append(entity_id)
        if len(matches) == 1:
            used_subjects.add(matches[0])
            proven.add(index)
    return frozenset(proven)


def _materialized_resource_fact(node, source_id, source_clause, modules, facts, design):
    from .content_design_contract import CONTENT_FACT_TO_PRODUCTION_KIND
    from .implementation_fact import ImplementationFact
    from .resource_fact_inputs import resource_inputs

    entity_id = node.get("entity_id")
    if not isinstance(entity_id, str):
        return False
    fact_type = CONTENT_KIND_TO_FACT_TYPE[node["kind"]]
    module = modules.get(entity_id, {})
    fact = facts.get((entity_id, fact_type.value), {})
    config = module.get("config")
    parent = fact.get("parent_requirement")
    if (module.get("kind") != CONTENT_FACT_TO_PRODUCTION_KIND[fact_type]
            or not isinstance(config, Mapping)
            or not parent or parent not in node.get("requirement_refs", ())
            or parent not in config.get("requirement_refs", ())
            or (source_id and (parent != source_id or fact.get("source_clause") != source_clause))):
        return False
    try:
        resource_inputs(ImplementationFact.from_dict(dict(fact)), str(design.get("_mod_id") or ""))
    except (KeyError, TypeError, ValueError):
        return False
    return True


def content_owned_refs(
    structured_sections: Mapping[str, Any],
    content_design: Mapping[str, Any] | None,
) -> frozenset[str]:
    """Return only externally implemented resource/UI coverage refs.

    Host-created file-path placement is owned by artifact production. A design
    instruction to create a registry, data file, GUI or interaction is NOT
    implementation evidence: it remains required by Typed PlanIR unless
    source-bound content facts with the correct semantics prove otherwise.
    """

    records = active_concern_records(
        structured_sections,
        "resources_and_ui",
    )
    # Paths are host-owned artifact placement constraints. Merely having a
    # registry or data-resource *description*, however, does not prove that
    # a registry binding, tag or recipe file was generated. Those active
    # concerns must remain for a real Typed PlanIR/platform implementation
    # unless a separately verified implementation receipt is available.
    owned = (
        {"resources_and_ui.paths"}
        if records.get("paths") else set()
    )

    design = content_design if isinstance(content_design, Mapping) else {}
    # Real host-derived resource definitions are valid implementation evidence.
    # Match all source rows to distinct proven facts, never a partial subset.
    data_rows = records.get("data_resources", [])
    if data_rows and len(materialized_data_resource_indices(data_rows, design)) == len(data_rows):
        owned.add("resources_and_ui.data_resources")
    if "_content_requirements" in design:
        requirements = design["_content_requirements"]
        if not isinstance(requirements, list):
            raise ValueError("CONTENT_REQUIREMENT_BINDINGS_INVALID")
        modules = {
            row.get("module_id")
            for row in design.get("modules", ())
            if isinstance(row, Mapping)
        }
        facts = {
            (row.get("subject"), row.get("fact_type"))
            for row in design.get("_implementation_facts", ())
            if isinstance(row, Mapping)
        }
        seen = set()
        for requirement in requirements:
            if not isinstance(requirement, Mapping):
                raise ValueError("CONTENT_REQUIREMENT_BINDINGS_INVALID")
            ref = requirement.get("coverage_ref")
            if not isinstance(ref, str) or ref in seen:
                raise ValueError("CONTENT_REQUIREMENT_BINDINGS_INVALID")
            seen.add(ref)
            section, _, concern = ref.partition(".")
            if (
                section != "resources_and_ui"
                or concern not in CONTENT_CONCERN_KINDS
                or requirement.get("source_records") != records.get(concern)
            ):
                raise ValueError(f"CONTENT_REQUIREMENT_SOURCE_MISMATCH: {ref}")
            rid = requirement.get("requirement_id")
            if concern in {"assets", "displayed_state", "data_resources", "registries"}:
                # Entity existence cannot prove a texture/model producer, a
                # live display, the exact contents of a data resource, or a
                # source-specific registry binding.
                # Data-resource ownership was already resolved per row above;
                # never restore concern-wide coverage from one unrelated fact.
                continue
            for entity in design.get("_content_entities", ()):
                if not isinstance(entity, Mapping):
                    continue
                kind = entity.get("kind")
                entity_id = entity.get("entity_id")
                if kind not in CONTENT_CONCERN_KINDS[concern]:
                    continue
                # An ITEM_EXISTS or GUI_EXISTS fact proves registration of
                # content, not that a UI callback updates state or that a
                # screen displays the required dynamic value. Do not waive
                # these source-owned runtime obligations merely because some
                # passive content with the same requirement ref exists.
                if concern == "interactions" and kind not in {
                    "custom_item_behavior", "custom_block_behavior",
                }:
                    continue
                if (
                    rid in entity.get("requirement_refs", ())
                    and entity_id in modules
                    and (entity_id, CONTENT_KIND_TO_FACT_TYPE[kind].value) in facts
                ):
                    owned.add(ref)
                    break
        return frozenset(owned)
    # Old/partial graphs without an ownership ledger cannot justify ANY
    # driver-concern coverage. A prior fallback treated one unrelated fact
    # as proof of *all* active resource/UI concerns.
    return frozenset(owned)


__all__ = [
    "CONTENT_GRAPH_CONTEXT_CONCERNS",
    "CONTENT_GRAPH_DRIVER_CONCERNS",
    "CONTENT_GRAPH_HOST_CONSTRAINT_CONCERNS",
    "CONTENT_CONCERN_MINIMUM_ENTITY_COUNT",
    "RESOURCE_POLICY_CONCERNS",
    "RESOURCES_AND_UI_OWNED_CONCERNS",
    "content_owned_refs",
    "content_request_catalog",
    "data_resource_source_json",
    "materialized_data_resource_indices",
]
