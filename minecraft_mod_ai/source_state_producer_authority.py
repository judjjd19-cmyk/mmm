"""Resolve canonical state identity from the typed producer and its store."""
from __future__ import annotations

import re
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import replace

KEY = "source_state_producer_owners"
_WORLD_SCOPE = re.compile(
    r"^\s*per[- ](?:server[- ])?(?:world|dimension)(?:[- ]instance)?\b", re.I)


def _rows(sections, section, concern):
    return sections.get(section, {}).get("specification", {}).get(concern, ())


def _named(name, text):
    return bool(re.search(r"(?<![A-Za-z0-9_])" + re.escape(name)
                          + r"(?![A-Za-z0-9_])", str(text or "")))


def _proof(sections, variable, scope):
    name = variable.get("name")
    if variable.get("owner") != "player" or not isinstance(name, str) or not name:
        return None
    if scope.get("clock_owned_state_policies", {}).get(name):
        return None
    # Exactly one typed writer; independent initialization/cleanup/transfer
    # or player writes must not be treated as a read-only consumer.
    writes = []
    for concern, field in (("updates", "mutation"), ("transitions", "mutation"),
                           ("initialization", "initial_state"), ("cleanup", "action")):
        for i, row in enumerate(_rows(sections, "state_model", concern)):
            mutations = list(row.get(field) or ())
            marker = row.get("source_execution_required")
            if isinstance(marker, Mapping):
                mutations.extend(marker.get("rejected_mutation") or ())
            if any(isinstance(m, Mapping) and m.get("target") == name for m in mutations):
                writes.append({"ref": f"state_model.{concern}[{i}]", "record": deepcopy(row)})
    if len(writes) != 1 or not writes[0]["ref"].startswith("state_model.updates["):
        return None
    writer = writes[0]["record"]
    producer = writer.get("source_requirement_id")
    owner = writer.get("owner")
    if not producer or not owner or owner == "player":
        return None
    # A store must name the same variable, requirement and producer module.
    # Merely mentioning a world in prose does not establish world ownership.
    stores = [{"ref": f"persistence.stored_state[{i}]", "record": deepcopy(row)}
              for i, row in enumerate(_rows(sections, "persistence", "stored_state"))
              if _named(name, row.get("state"))]
    own = [r for r in stores if r["record"].get("source_requirement_id") == producer]
    if len(own) != 1 or own[0]["record"].get("owner") != owner or not _WORLD_SCOPE.match(
            str(own[0]["record"].get("scope") or "")):
        return None
    conflicting = [r for r in stores if r not in own]
    if not conflicting or any(r["record"].get("state") != name
                              or r["record"].get("owner") != "player"
                              or not r["record"].get("source_requirement_id")
                              for r in conflicting):
        return None
    consumers = {r["record"]["source_requirement_id"] for r in conflicting}
    dependencies = []
    for i, row in enumerate(_rows(sections, "integration", "entry_points")):
        boundary = str(row.get("boundary") or "")
        if (row.get("source_requirement_id") in consumers and _named(name, boundary)
                and re.search(r"\bdepends\s+on\b", boundary, re.I)
                and re.search(r"\bno\s+reverse\s+dependency\b", boundary, re.I)):
            dependencies.append({"ref": f"integration.entry_points[{i}]", "record": deepcopy(row)})
    if {r["record"]["source_requirement_id"] for r in dependencies} != consumers:
        return None
    requirements = {r.get("requirement_id") for r in scope.get("requirements", ())}
    if not {producer, *consumers} <= requirements:
        return None
    if any(_named(name, row) for row in _rows(sections, "persistence", "transfers")):
        return None
    for row in scope.get("behavior_requirements", ()):
        targets = {*row.get("state_writes", ()), *row.get("runtime_state_writes", ())}
        if (row.get("requirement_id") != producer
                and any(_named(name, target) for target in targets)):
            return None
    return {"original_variable": deepcopy(variable), "resolved_owner": "world",
            "typed_writer": writes[0], "producer_store": own[0],
            "consumer_store_drafts": conflicting, "consumer_dependencies": dependencies}


def validate_source_state_producer_owners(plan):
    variables = {v["name"]: v for v in _rows(plan.structured_sections, "state_model", "variables")}
    for name, receipt in plan.request_scope.get(KEY, {}).items():
        original = receipt.get("original_variable")
        if not isinstance(original, dict) or original.get("name") != name:
            raise ValueError("SOURCE_STATE_PRODUCER_OWNER_RECEIPT_INVALID: " + name)
        if variables.get(name) != {**original, "owner": receipt.get("resolved_owner")}:
            raise ValueError("SOURCE_STATE_PRODUCER_OWNER_DECLARATION_DRIFT: " + name)
        if _proof(plan.structured_sections, original, plan.request_scope) != receipt:
            raise ValueError("SOURCE_STATE_PRODUCER_OWNER_EVIDENCE_DRIFT: " + name)


def reconcile_source_state_producer_owners(plan):
    """Rebuild the dependent IR before publishing a different owner ABI.

    Source descriptions remain intact as provenance, not a second physical
    store. The canonical state schema has one field and one owner.
    """
    validate_source_state_producer_owners(plan)
    existing = plan.request_scope.get(KEY, {})
    candidates = {v["name"]: proof
                  for v in _rows(plan.structured_sections, "state_model", "variables")
                  if v["name"] not in existing
                  and (proof := _proof(plan.structured_sections, v, plan.request_scope)) is not None}
    if not candidates:
        return plan
    from .source_phase_authority import invalidate_behavior_projection

    result = invalidate_behavior_projection(plan)
    sections = deepcopy(result.structured_sections)
    for row in _rows(sections, "state_model", "variables"):
        if row["name"] in candidates:
            row["owner"] = candidates[row["name"]]["resolved_owner"]
    scope = deepcopy(result.request_scope)
    scope[KEY] = {**existing, **candidates}
    content = deepcopy(result.content_design)
    content.pop("_request_runtime_owners", None)
    result = replace(result, structured_sections=sections, request_scope=scope,
                     content_design=content, typed_plan_ir={})
    validate_source_state_producer_owners(result)
    return result


def project_retired_player_alias_reads(plan):
    """Resolve exact retired owner spellings on reads, never on writes."""
    if not plan.request_scope.get(KEY):
        return plan
    validate_source_state_producer_owners(plan)
    scope = deepcopy(plan.request_scope)
    aliases = {alias: name for name in scope[KEY]
               for alias in ("player." + name, "player:" + name)}
    changed = False
    for row in scope.get("behavior_requirements", ()):
        if any(alias in aliases for field in ("state_writes", "runtime_state_writes")
               for alias in row.get(field, ())):
            raise ValueError("SOURCE_STATE_RETIRED_PLAYER_WRITE: " + row["behavior_id"])
        for field in ("state_reads", "runtime_state_reads"):
            existing = list(row.get(field, ()))
            resolved = [aliases[name] for name in existing if name in aliases]
            if not resolved:
                continue
            row[field] = [name for name in existing if name not in aliases]
            row["state_reads"] = list(dict.fromkeys([*row.get("state_reads", ()), *resolved]))
            changed = True
    return replace(plan, request_scope=scope) if changed else plan
