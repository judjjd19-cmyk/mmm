"""Source-scoped adjudication of proposed gameplay edges.

A type-compatible pair is not evidence of a gameplay relation. In particular,
a generated edge cannot authorize its own event classification or turn an
interaction/inventory output into unconditional destructive loot.
"""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy

RESOURCE_KINDS = frozenset({"crafting_recipe", "smelting_recipe", "registry_tag"})
from .physical_owner_recovery import RELATION_AUDIT_VERSION as AUDIT_VERSION


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                         separators=(",", ":")).encode("utf-8")).hexdigest()


def audit_identity(design):
    return _digest({"version": AUDIT_VERSION,
                    "physical_host_set_revision": 4,
                    "entities": design.get("_content_entities", []),
                    "relations": design.get("_content_relations", []),
                    "candidate_edges": design.get("_relation_candidates", []),
                    "physical_hosts": design.get("_physical_host_contracts", {})})


def _physical_host_edge(edge, entities):
    return (edge.get("relation_type") == "requires"
            and entities.get(edge.get("source_id"), {}).get("kind") == "block_entity"
            and entities.get(edge.get("target_id"), {}).get("kind") == "block")


def add_block_entity_host_candidates(candidates, entities):
    """Physical host recall is a typed prerequisite, not sparse model recall.

    Every possible existing block host is reviewed, but no association is
    accepted merely because of kind, name, or shared requirement membership.
    """
    result = list(candidates)
    existing = {(row["source_id"], row["target_id"], row["relation_type"])
                for row in result}
    for source, entity in entities.items():
        if entity.get("kind") != "block_entity":
            continue
        for target, block in entities.items():
            if block.get("kind") == "block" and (source, target, "requires") not in existing:
                result.append({"source_id": source, "target_id": target,
                               "relation_type": "requires"})
    return result


def _requires_relation_review(entities, candidates):
    return bool(candidates) or any(row.get("kind") == "block_entity" for row in entities.values())


def needs_relation_audit(design):
    if not isinstance(design, dict):
        return False
    entities = {e["entity_id"]: e for e in design.get("_content_entities", ())
                if isinstance(e, dict) and "entity_id" in e}
    ordinary = [e for e in design.get("_content_relations", ())
                if entities.get(e.get("source_id"), {}).get("kind") not in RESOURCE_KINDS]
    candidates = add_block_entity_host_candidates([*ordinary, *design.get("_relation_candidates", ())], entities)
    return _requires_relation_review(entities, candidates) and (
        design.get("_relation_audit") != audit_identity(design))


def _admitted_relation_edges(schema, result, choices, candidates, physical_host_page):
    # Validate against the actual schema even if a provider or replay adapter
    # bypasses constrained decoding.
    from jsonschema import Draft202012Validator
    Draft202012Validator(schema).validate(result)
    output = {}
    for i, original in enumerate(candidates):
        verdict = choices["c" + str(i)][result["c" + str(i)]]
        if verdict is None:
            continue
        event, witness = verdict
        edge = {k: deepcopy(v) for k, v in original.items()
                if k not in {"transfer_evidence", "relation_evidence"}}
        proof = {"requirement_id": witness["requirement_id"],
                 "source_clause": witness["text"]}
        if event not in {"accepted", "physical_attachment"}:
            edge["relation_type"] = "runtime_item_output" if event == "runtime_item_output" else "drops"
            edge["transfer_evidence"] = {"event": event, **proof}
        edge["relation_evidence"] = {"contract": AUDIT_VERSION, **proof}
        if event == "physical_attachment":
            edge["relation_evidence"]["attachment"] = "physical_block_entity_host"
        output[(edge["relation_type"], edge["source_id"], edge["target_id"])] = edge
    if physical_host_page and len(output) > 1 and not all(
            row["relation_evidence"].get("attachment") == "physical_block_entity_host"
            for row in output.values()):
        raise ValueError("BLOCK_ENTITY_ATTACHMENT_AMBIGUOUS: " + candidates[0]["source_id"])
    print("CONTENT_RELATION_ADJUDICATION:", "proposed=", len(candidates),
          "accepted=", len(output), flush=True)
    return list(output.values())


def _relation_page_requires_split(router, candidates, selector_context, schema):
    """Pack complete pair-local evidence within the actual planner slot.

    A fixed 16 kB character page duplicated nearly identical context once
    per edge in large catalogues. The model's effective context and the
    finite response schema jointly own the page size. No candidate or
    witness is pruned; typed context-pressure errors still bisect the page.
    """
    if len(candidates) <= 1:
        return False
    from .execution_contract_policy import PLANNER_RECORD_PAGE_OUTPUT_TOKEN_CEILING
    from .model_output_atomicity_contract import effective_structured_output_token_ceiling
    from .model_context_budget import effective_context_tokens

    output_tokens = effective_structured_output_token_ceiling(schema, absolute_ceiling=None)
    if output_tokens > PLANNER_RECORD_PAGE_OUTPUT_TOKEN_CEILING:
        return True
    try:
        config = router.registry.role(router.profile, "planner")
        context_tokens = effective_context_tokens(config)
        input_cap = int(getattr(config, "max_input_tokens", 0) or 0)
    except (AttributeError, KeyError, TypeError, ValueError):
        context_tokens, input_cap = 0, 0
    if context_tokens <= 0:
        # Offline fixtures or legacy callers with no inspected slot budget.
        return len(json.dumps(selector_context, ensure_ascii=False).encode("utf-8")) > 16000

    # Reserve the complete response plus room for instructions/chat framing.
    # Two bytes per estimated token is the existing conservative context
    # packing convention; actual runtime pressure remains authoritative.
    available = max(0, context_tokens - output_tokens - 2048)
    if input_cap > 0:
        available = min(available, input_cap)
    # Include schema bytes conservatively for non-native decoder adapters.
    wire_bytes = len(json.dumps({"context": selector_context, "schema": schema},
                                ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    return wire_bytes > 2 * available


def _split_relation_page(router, template, normalized, candidates, entities, pair_contexts, progress, checkpoint):
    mid = len(candidates) // 2
    return [edge for page in (candidates[:mid], candidates[mid:]) for edge in review_source_edges(
        router, template, normalized, page, entities=entities, pair_contexts=pair_contexts,
        progress=progress, checkpoint=checkpoint)]


def review_source_edges(router, template, normalized, candidates, *, entities, pair_contexts,
                        progress=None, checkpoint=None):
    """Independently adjudicate every proposed edge with a closed pair-local choice.

    All proposals are accounted for, including negative decisions. Resource
    definitions have a separate host-owned validation path. A rejected proposal
    is not a rejected user requirement: the original endpoint obligations remain
    in the graph for native behavior implementation.
    """
    from .design_record_runtime import _relation_selector, _item_transfer_evidence
    from .llama_finish_reason_contract import (
        CONTEXT_PRESSURE, OUTPUT_EXHAUSTED, completion_boundary_error,
    )
    if not candidates:
        return []
    # Evaluate physical host binding on its own focused page. A block
    # entity type can have multiple distinct registered host blocks.
    # Keep physical attachment separate from unrelated dependency edges.
    host_groups = {}
    ordinary = []
    for edge in candidates:
        if _physical_host_edge(edge, entities):
            host_groups.setdefault(edge["source_id"], []).append(edge)
        else:
            ordinary.append(edge)
    pages = ([ordinary] if ordinary else []) + list(host_groups.values())
    if len(pages) > 1:
        return [edge for page in pages for edge in review_source_edges(
            router, template, normalized, page, entities=entities,
            pair_contexts=pair_contexts, progress=progress, checkpoint=checkpoint)]
    physical_host_page = bool(host_groups)
    payload, properties, choices = [], {}, {}
    evidence_catalog = {}
    entity_catalog = {}
    context_catalog = {}
    # The checkpoint hashes the whole exact payload already. Sending a
    # repeated 64-character SHA for each witness/reference wastes the small
    # model's context. Compact IDs are page-local aliases, never evidence.
    evidence_ids = {}
    context_ids = {}
    for i, edge in enumerate(candidates):
        source, target = edge["source_id"], edge["target_id"]
        source_entity, target_entity = entities[source], entities[target]
        context = pair_contexts[(source, target)]
        # Only evidence admitted for this exact pair; never the union of every
        # target's source records on a multi-target authoring page.
        evidence = _item_transfer_evidence(normalized, context)
        # If a synthetic overall brief and owned clauses coexist, select only
        # owned records as witnesses. The brief is still visible as context.
        if any(row["requirement_id"] for row in evidence):
            evidence = [row for row in evidence if row["requirement_id"]]
        transfer = edge["relation_type"] in {"drops", "runtime_item_output"}
        native = {"block": "block_break", "entity": "entity_death"}.get(source_entity["kind"])
        events = ([native, "runtime_item_output"] if transfer and native
                  else [] if transfer else ["physical_attachment", "accepted"]
                  if physical_host_page else ["accepted"])
        selected = {"not_required": None}
        for row in evidence:
            identity = _digest({k: v for k, v in row.items() if k != "id"})
            alias = evidence_ids.setdefault(identity, "w" + str(len(evidence_ids)))
            evidence_catalog.setdefault(alias, {"requirement_id": row["requirement_id"], "text": row["text"]})
        for event in events:
            for row in evidence:
                selected[event + ":" + row["id"]] = (event, row)
        key = "c" + str(i)
        choices[key] = selected
        properties[key] = {"type": "string", "enum": list(selected)}
        # Do not show the first model's evidence/event as proof. The second
        # decision sees actual endpoint roles and original pair source only.
        for endpoint, entity in ((source, source_entity), (target, target_entity)):
            entity_catalog[endpoint] = {key: entity[key] for key in (
                "entity_id", "kind", "role", "implementation_obligations", "requirement_refs")
                if key in entity}
        contexts = [] if physical_host_page else context.get("design_contexts", [])
        context_hashes = []
        for item in contexts:
            identity = _digest(item)
            alias = context_ids.setdefault(identity, "d" + str(len(context_ids)))
            context_catalog[alias] = item
            context_hashes.append(alias)
        payload.append({
            "candidate_id": key,
            "source_id": source,
            "target_id": target,
            "relation_family": "item_transfer" if transfer else edge["relation_type"],
            "evidence": {row["id"]: evidence_ids[_digest({k: v for k, v in row.items() if k != "id"})]
                         for row in evidence},
            "design_context_refs": context_hashes,
        })
    if all(len(options) == 1 for options in choices.values()):
        return []
    schema = {"type": "object", "properties": properties,
              "required": list(properties), "additionalProperties": False}
    # Constrained output size is not an input-complexity bound. Keep the
    # second semantic review small even when a large enum can fit the model
    # context; no evidence is truncated or discarded by page splitting.
    selector_context = {"edge_adjudication": payload, "entities": entity_catalog,
                        "evidence_catalog": evidence_catalog, "design_context_catalog": context_catalog}
    if _relation_page_requires_split(router, candidates, selector_context, schema):
        return _split_relation_page(router, template, normalized, candidates, entities,
                                    pair_contexts, progress, checkpoint)
    try:
        result = _relation_selector(
            router, template, normalized, selector_id=AUDIT_VERSION,
            selector_context=selector_context,
            response_schema=schema,
            progress=progress, checkpoint=checkpoint,
            instruction=((
                "This page only resolves the existing physical host block of one block entity. "
                "Use the declared endpoint roles and original evidence. Choose physical_attachment "
                "for EACH existing block whose instances physically create this same block entity "
                "type. Multiple alternative block variants may share a type. Do not use accepted "
                "for a multi-host type. Reject incidental prerequisites and unrelated blocks. "
                "If no existing block is the physical host, reject every candidate. "
                if physical_host_page else "") + (
                "Independently evaluate each proposed directed relation against the exact "
                "two endpoint roles and its own evidence. Choose not_required when the "
                "source does not perform this specific action on or with the target. "
                "Shared feature membership, appearance together, or generic compatibility "
                "is not a causal or dependency edge. A destructive loot transfer requires "
                "evidence that destroying THIS source awards THIS target. An item consumed "
                "by the source is not an output; an output from an interaction, recipe, "
                "inventory transfer or overflow is runtime_item_output, not native loot. "
                "For requires, distinguish a true prerequisite from incidental use. "
                "For a block entity and block, the physical hosting relationship is a "
                "prerequisite; unrelated blocks are not hosts. A GUI opens only from "
                "its actual trigger; a target does not open its own observer merely "
                "because it is displayed. Reject every unsupported candidate. "
                "Resolve source_id and target_id from entities. The candidate evidence "
                "maps its local witness IDs to evidence_catalog entries; use only its "
                "local witness ID in the decision."
            )),
        )
    except Exception as exc:
        boundary = completion_boundary_error(exc)
        if (boundary is None or boundary.kind not in {CONTEXT_PRESSURE, OUTPUT_EXHAUSTED}
                or len(candidates) <= 1):
            raise
        return _split_relation_page(router, template, normalized, candidates, entities,
                                    pair_contexts, progress, checkpoint)
    return _admitted_relation_edges(schema, result, choices, candidates, physical_host_page)


def _source_host_evidence(normalized, source, blocks, entity, pair_contexts):
    from .design_record_runtime import _item_transfer_evidence

    refs = set(entity.get("requirement_refs", ()))
    pairs = [pair_contexts[source, target] for target in blocks]
    # An empty host catalogue still has an exact source requirement ledger.
    contexts = pairs or [{"requirements": normalized.get("requirements", ())}]
    evidence = {}
    for pair in contexts:
        for witness in _item_transfer_evidence(normalized, pair):
            rid = witness["requirement_id"]
            if rid in refs:
                evidence.setdefault((rid, witness["text"]), witness)
    return evidence


def _legacy_host_role_evidence(entity, evidence):
    refs = [rid for rid in entity.get("requirement_refs", ())
            if any(key[0] == rid for key in evidence)]
    for rid in refs:
        for value in [entity.get("role"), *entity.get("implementation_obligations", ())]:
            if isinstance(value, str) and value.strip():
                evidence.setdefault((rid, value), {"requirement_id": rid, "text": value})


def _physical_host_witnesses(normalized, source, blocks, entities, pair_contexts):
    entity = entities[source]
    evidence = _source_host_evidence(normalized, source, blocks, entity, pair_contexts)
    if not normalized.get("require_explicit_physical_hosts"):
        _legacy_host_role_evidence(entity, evidence)
    witnesses = {"w" + str(i): row for i, row in enumerate(evidence.values())}
    if not witnesses:
        raise ValueError("BLOCK_ENTITY_HOST_EVIDENCE_REQUIRED: " + source)
    return witnesses


def _existing_host_selection(router, template, normalized, source, ids, context, schema):
    from .design_record_runtime import _relation_selector
    from .model_finite_selection import selected_members
    from jsonschema import Draft202012Validator

    if not ids:
        return [], None
    selection = _relation_selector(router, template, normalized,
        selector_id=AUDIT_VERSION + ":physical-existing-hosts-v4:" + source,
        selector_context=context, response_schema=schema, progress=None, checkpoint=None,
        instruction=("Identify ALL existing registered blocks whose individual placed instances "
                     "physically own this block entity type. Set their selection ports true and "
                     "all unrelated ports false. Alternative block variants may share the type. "
                     "If no existing block is supported, set every port false. Choose a witness "
                     "from the original approved role or source obligation. No new block, Java, "
                     "or separate lifetime classification is part of this choice."))
    Draft202012Validator(schema).validate(selection)
    return selected_members(ids, selection["blocks"]), selection["witness"]


def _select_physical_host_set(router, template, normalized, source, blocks, entity, entities, witnesses, progress, checkpoint):
    """One authoritative set of existing hosts; only an empty set can request a new block.

    Persist the complete, semantically admitted decision, not the independent
    intermediate model answers. An unresolved decision must remain retryable.
    """
    from .design_record_runtime import _relation_selector
    from .model_finite_selection import membership_schema
    from .task_template_input import task_binding
    from jsonschema import Draft202012Validator

    ids = sorted(blocks)
    role_keys = ("entity_id", "kind", "role", "implementation_obligations", "requirement_refs")
    context = {"physical_host_selection": {"type": {k: entity[k] for k in role_keys if k in entity},
        "candidate_blocks": [{k: entities[target][k] for k in role_keys if k in entities[target]}
                             for target in ids], "witnesses": witnesses}}
    witness_schema = {"type": "string", "enum": list(witnesses)}
    schema = {"type": "object", "properties": {
        "blocks": membership_schema(ids), "witness": witness_schema},
        "required": ["blocks", "witness"], "additionalProperties": False}
    fallback_schema = {"type": "object", "properties": {
        "disposition": {"type": "string", "enum": ["owned_block", "unresolved"]},
        "witness": witness_schema}, "required": ["disposition", "witness"],
        "additionalProperties": False}
    binding = "physical-host-receipt-v4:" + task_binding(template, {
        "source": source, "context": context, "existing_schema": schema,
        "fallback_schema": fallback_schema}, ())
    saved = (progress or {}).get(binding)
    if saved is not None:
        if not isinstance(saved, dict) or set(saved) != {"mode", "blocks", "witness"}:
            raise ValueError("BLOCK_ENTITY_HOST_RECEIPT_INVALID: " + source)
        mode, hosts = saved["mode"], saved["blocks"]
        if (not isinstance(hosts, list) or any(not isinstance(x, str) for x in hosts)
                or hosts != sorted(set(hosts)) or not set(hosts) <= set(ids)
                or mode not in {"existing_blocks", "owned_block"}
                or (mode == "existing_blocks") != bool(hosts)
                or saved["witness"] not in witnesses):
            raise ValueError("BLOCK_ENTITY_HOST_RECEIPT_INVALID: " + source)
        return deepcopy(saved), mode, list(hosts)

    hosts, selected_witness = _existing_host_selection(
        router, template, normalized, source, ids, context, schema)
    if hosts:
        mode, witness = "existing_blocks", selected_witness
    else:
        # An empty set is NOT automatic authority to invent a new physical block.
        # Reevaluate that distinct question only when there is no selected host.
        fallback = _relation_selector(router, template, normalized,
            selector_id=AUDIT_VERSION + ":physical-no-existing-host-v4:" + source,
            selector_context={**context, "existing_host_selection": []},
            response_schema=fallback_schema, progress=None, checkpoint=None,
            instruction=("The existing registered host set was empty. Choose owned_block ONLY "
                         "when the approved role independently requires a separate physical "
                         "placeable block, rather than runtime state attached to a block. "
                         "If attachment evidence is missing or ambiguous, choose unresolved. "
                         "The witness must support the original physical block obligation. "
                         "Do not invent a block identifier or Java code."))
        Draft202012Validator(fallback_schema).validate(fallback)
        if fallback["disposition"] != "owned_block":
            from .physical_owner_recovery import PhysicalHostSetUnresolved
            raise PhysicalHostSetUnresolved(source)
        mode, witness = "owned_block", fallback["witness"]
    choice = {"mode": mode, "blocks": hosts, "witness": witness}
    if checkpoint is not None:
        checkpoint(binding, deepcopy(choice))
    return choice, mode, hosts


def _host_set_already_complete(blocks, selected):
    # A positive edge cannot rule out the other physical variants. A singleton
    # legacy selection is sufficient only when there was just one candidate.
    return {row["target_id"] for row in selected} == set(blocks) and bool(selected)


def _without_selected_hosts(result, selected):
    # Replace only the old physical projection; all unrelated edges survive.
    return [row for row in result if row not in selected]


def _physical_host_groups(entities, candidates):
    groups = {source: [] for source, entity in entities.items()
              if entity.get("kind") == "block_entity"}
    for edge in candidates:
        if _physical_host_edge(edge, entities):
            groups[edge["source_id"]].append(edge)
    return groups


def recover_missing_physical_hosts(router, template, normalized, accepted, candidates, *,
                                   entities, pair_contexts, progress=None, checkpoint=None):
    """Resolve an incomplete physical owner with a separate closed host-set decision.

    A negative generic relation audit is not authority to register a detached
    extra block. The host supplies real registry IDs and the approved roles,
    and preserves an exact owned witness for each accepted attachment. If no
    planned block is its host, the separate owned-block decision is explicit.
    """
    # Coverage is over declared types, including types without any candidates.
    groups = _physical_host_groups(entities, candidates)
    result = list(accepted)
    contracts = {}
    for source, edges in sorted(groups.items()):
        blocks = sorted({edge["target_id"] for edge in edges})
        selected = [row for row in result if row["source_id"] == source
                    and _physical_host_edge(row, entities)]
        if _host_set_already_complete(blocks, selected):
            contracts[source] = {"mode": "existing_blocks",
                                 "blocks": sorted(row["target_id"] for row in selected)}
            continue
        witnesses = _physical_host_witnesses(normalized, source, blocks, entities, pair_contexts)
        entity = entities[source]
        choice, mode, hosts = _select_physical_host_set(
            router, template, normalized, source, blocks, entity, entities, witnesses, progress, checkpoint)
        result = _without_selected_hosts(result, selected)
        witness = witnesses[choice["witness"]]
        proof = {"contract": AUDIT_VERSION, "requirement_id": witness["requirement_id"],
                 "source_clause": witness["text"], "attachment": "physical_block_entity_host"}
        contracts[source] = {"mode": mode, "blocks": hosts,
                             "requirement_id": proof["requirement_id"], "source_clause": proof["source_clause"]}
        for target in hosts:
            result.append({"source_id": source, "target_id": target, "relation_type": "requires",
                           "relation_evidence": deepcopy(proof)})
        print("CONTENT_PHYSICAL_HOST_SET_RECOVERED: " + source + " " + json.dumps(hosts), flush=True)
    return result, contracts


def _saved_relation_candidates(design, normalized, entities):
    from .design_record_runtime import _pair_relation_prompt_context
    resource, groups = [], {}
    pair_contexts = {}
    candidates_by_id = {(row["source_id"], row["target_id"], row["relation_type"]): row
                        for row in [*design.get("_relation_candidates", ()), *design["_content_relations"]]}
    candidates = add_block_entity_host_candidates(candidates_by_id.values(), entities)
    for edge in candidates:
        source, target = edge["source_id"], edge["target_id"]
        if entities[source]["kind"] in RESOURCE_KINDS:
            resource.append(edge)
            continue
        groups.setdefault(source, []).append(edge)
        pair_contexts[(source, target)] = _pair_relation_prompt_context(
            normalized, entities[source], entities[target], entities)

    return resource, groups, pair_contexts, candidates


def resolve_physical_relation_phase(router, template, normalized, entities, *, progress, checkpoint):
    """Close physical prerequisites before ordinary semantic edge discovery."""
    from .design_record_runtime import _pair_relation_prompt_context
    from .physical_owner_recovery import PhysicalHostSetUnresolved

    candidates = add_block_entity_host_candidates([], entities)
    pairs = {(row["source_id"], row["target_id"]): _pair_relation_prompt_context(
        normalized, entities[row["source_id"]], entities[row["target_id"]], entities)
        for row in candidates}
    resolution = recover_missing_physical_hosts(
        router, template, normalized, [], candidates, entities=entities,
        pair_contexts=pairs, progress=progress, checkpoint=checkpoint)
    if normalized.get("require_explicit_physical_hosts"):
        for source, contract in resolution[1].items():
            if contract["mode"] != "existing_blocks":
                raise PhysicalHostSetUnresolved(source, mode=contract["mode"])
    return resolution


def _ordinary_relation_candidates(proposals, entities):
    return [edge for edge in proposals if not _physical_host_edge(edge, entities)]


def adjudicate_relation_graph(router, template, normalized, proposals, *, entities, pair_contexts,
                              progress=None, checkpoint=None, physical_resolution=None):
    # The physical receiver is a prerequisite, not an ordinary semantic edge.
    # Discover it first; do not spend a relation pass on a known open graph.
    if physical_resolution is None:
        physical_resolution = recover_missing_physical_hosts(
            router, template, normalized, [], proposals, entities=entities,
            pair_contexts=pair_contexts, progress=progress, checkpoint=checkpoint)
    physical_edges, contracts = physical_resolution
    ordinary = _ordinary_relation_candidates(proposals, entities)
    audited = review_source_edges(router, template, normalized, ordinary, entities=entities,
                                 pair_contexts=pair_contexts, progress=progress, checkpoint=checkpoint)
    return [*audited, *physical_edges], {"_relation_candidates": list(proposals), "_physical_host_contracts": contracts}


def restore_saved_content_relations(router, plan):
    """Re-adjudicate only stale relationship projections, not entity discovery.

    The original authored entities, resource recipes, properties, behavior
    scope, typed state and approved source requirements are retained. A new
    compiled proposal must receive a new execution identity; stale Java/loot
    receipts cannot be published under a changed graph.
    """
    from dataclasses import replace
    from .content_design_graph import _lower_content_relations
    from .content_design_contract import fact_type_for_content_kind
    from .complete_spec import ProductionModule
    from .implementation_fact import ImplementationFact
    from .task_template_catalog import load_record_template
    from .parallel_model_tasks import deterministic_model_map

    old = plan.content_design
    if not needs_relation_audit(old):
        return plan
    design = deepcopy(old)
    entities = {row["entity_id"]: row for row in design["_content_entities"]}
    requirements = {}
    for row in [*plan.request_scope.get("requirements", ()), *design.get("_request_requirements", ())]:
        rid = row["requirement_id"]
        requirements[rid] = {"requirement_id": rid, "requirement": row.get("statement", ""),
                             "source_records": []}
    for row in design.get("_content_requirements", ()):
        rid = row["requirement_id"]
        requirements[rid] = {"requirement_id": rid, "requirement": "",
                             "source_records": deepcopy(row["source_records"])}
    for row in plan.request_scope.get("behavior_requirements", ()):
        rid = row.get("requirement_id")
        if rid in requirements:
            requirements[rid]["source_records"].append({
                key: row[key] for key in ("trigger", "intent", "effects") if key in row})
    # Old content IDs may refer to generated gameplay obligations; their exact
    # saved source clauses remain in the entity ledger, not in the user's text.
    for entity in entities.values():
        for rid in entity.get("requirement_refs", ()):
            if rid not in requirements:
                requirements[rid] = {"requirement_id": rid, "requirement": "",
                    "source_records": list(entity.get("source_clauses", ()))}
    normalized = {"requirement": plan.requested_prompt,
                  "requirements": list(requirements.values()), "design_contexts": []}
    resource, groups, pair_contexts, candidates = _saved_relation_candidates(design, normalized, entities)

    template = load_record_template("design/content_relation")
    progress = {}
    checkpoint = None
    profile = getattr(router, "profile", "")
    if profile:
        from .planner_checkpoint import PlannerCheckpoint
        from .root_cause_trace import repository_revision
        target = getattr(router, "_mmm_target_adapter", None)
        ledger = PlannerCheckpoint(
            prompt=plan.requested_prompt, media_paths=getattr(plan, "media_paths", ()),
            existing_input_sha256=getattr(plan, "existing_input_sha256", ""),
            model_id=str(profile) + ":relation-recovery-v2", target_version=str(getattr(target, "minecraft_version", "")),
            target_loader=str(getattr(target, "loader", "")),
            source_revision=str(repository_revision().get("git_commit", "")),
        )
        catalog = {"relation_recovery": audit_identity(old), "version": AUDIT_VERSION}
        progress = ledger.content_progress(catalog)
        def checkpoint(binding, value):
            progress[binding] = value
            ledger.save_content_record(binding, value)
    from .parallel_model_tasks import serialized_callback
    persist = serialized_callback(checkpoint)
    def audit(source):
        ordinary = [edge for edge in groups[source] if not _physical_host_edge(edge, entities)]
        return review_source_edges(router, template, normalized, ordinary,
                                   entities=entities, pair_contexts=pair_contexts,
                                   progress=progress, checkpoint=persist)
    accepted = [edge for page in deterministic_model_map(router, tuple(groups), audit,
                role="planner", thread_name_prefix="saved-relation-audit") for edge in page]

    accepted, contracts = recover_missing_physical_hosts(router, template, normalized,
        accepted, candidates, entities=entities, pair_contexts=pair_contexts,
        progress=progress, checkpoint=persist)
    design["_physical_host_contracts"] = contracts
    design["_relation_candidates"] = [deepcopy(row) for row in candidates
        if entities[row["source_id"]]["kind"] not in RESOURCE_KINDS]
    capabilities = {eid: fact_type_for_content_kind(row["kind"]) for eid, row in entities.items()}
    # Generate the old relation projection into clean dummy modules. Remove
    # precisely those fact IDs and config values; preserve any independent
    # property/config/recipe obligations on the real saved module.
    modules = [ProductionModule(**{**row, "depends_on": tuple(row.get("depends_on", ())),
                     "required_gates": tuple(row.get("required_gates", ()))})
               for row in design["modules"]]
    old_projection = [ProductionModule(m.module_id, m.kind, {}) for m in modules]
    old_facts = []
    _lower_content_relations(old_projection, old_facts, design["_content_relations"], capabilities)
    old_fact_ids = {f.fact_id for f in old_facts}
    for m, projected in zip(modules, old_projection, strict=True):
        for key, value in projected.config.items():
            if key not in m.config:
                continue
            if m.config[key] == value:
                del m.config[key]
            elif isinstance(m.config[key], list) and isinstance(value, list):
                m.config[key] = [v for v in m.config[key] if v not in value]
                if not m.config[key]:
                    del m.config[key]
            else:
                raise ValueError("CONTENT_RELATION_PROJECTION_DRIFT: " + m.module_id + "." + key)
    facts = [ImplementationFact.from_dict(f) for f in design["_implementation_facts"]
             if f.get("fact_id") not in old_fact_ids]
    for edge in accepted:
        proof = edge["relation_evidence"]
        parents = list(dict.fromkeys(entities[edge["source_id"]].get("requirement_refs", [])
                      + entities[edge["target_id"]].get("requirement_refs", [])))
        rid = proof["requirement_id"]
        if rid:
            if rid not in requirements:
                raise ValueError("CONTENT_RELATION_WITNESS_UNKNOWN")
            if rid not in parents:
                parents.append(rid)
            edge["parent_requirement"] = rid
        edge["requirement_refs"] = parents
    relations = resource + accepted
    _lower_content_relations(modules, facts, accepted, capabilities)
    design["modules"] = [
        {"module_id": m.module_id, "kind": m.kind, "config": deepcopy(m.config),
         "depends_on": list(m.depends_on), "required_gates": list(m.required_gates)}
        for m in modules
    ]
    design["_implementation_facts"] = [f.to_dict() for f in facts]
    design["_content_relations"] = relations
    design["_relation_audit"] = audit_identity(design)
    print("SAVED_CONTENT_RELATIONS_REPAIRED:", "old=", len(old["_content_relations"]),
          "new=", len(relations), "preserved_entities=", len(entities), flush=True)
    return replace(plan, content_design=design)
