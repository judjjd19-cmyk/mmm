"""Persistent source-owned storage contracts, independent of Java repair.

The plan binds the selected operands to the original atom. Host-lowered
writes are recompiled from that plan, never inferred from the repaired Java.
The final receipt proves source materialization, not gameplay semantics.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping


def storage_plan_writes(plan):
    from .source_producer_abi import (
        compile_registered_population, registered_population_candidates,
    )
    from .source_producer_values import compile_mixed_population

    registered = "registered_population" in plan
    mixed = "mixed_entries" in plan
    if registered and mixed:
        raise ValueError("SOURCE_STORAGE_PLAN_POPULATION_AMBIGUOUS")
    if not registered and not mixed:
        if any(key in plan for key in ("registered_inputs", "registered_writes",
                                       "mixed_inputs", "mixed_writes")):
            raise ValueError("SOURCE_STORAGE_PLAN_POPULATION_INCOMPLETE")
        return None
    inputs = plan["registered_inputs" if registered else "mixed_inputs"]
    by_ref = {}
    if not isinstance(inputs, list):
        raise ValueError("SOURCE_STORAGE_PLAN_INPUTS_INVALID")
    for page in inputs:
        if not isinstance(page, list):
            raise ValueError("SOURCE_STORAGE_PLAN_INPUTS_INVALID")
        for row in page:
            if not isinstance(row, Mapping) or not isinstance(row.get("ref"), str):
                raise ValueError("SOURCE_STORAGE_PLAN_INPUTS_INVALID")
            if by_ref.setdefault(row["ref"], row) != row:
                raise ValueError("SOURCE_STORAGE_PLAN_INPUT_IDENTITY_DRIFT")
    if registered_population_candidates(plan, list(by_ref.values())) != inputs:
        raise ValueError("SOURCE_STORAGE_PLAN_INPUT_CATALOGUE_DRIFT")
    if registered:
        writes = compile_registered_population(plan, inputs, plan["registered_population"])
        expected = plan.get("registered_writes")
    else:
        writes = compile_mixed_population(plan, inputs, plan["mixed_entries"])
        expected = plan.get("mixed_writes")
    if writes != expected:
        raise ValueError("SOURCE_STORAGE_PLAN_WRITE_DRIFT")
    return writes


def verify_storage_prerequisite_inputs(plans, declarations):
    """Rebind persisted registered inputs to actual materialized declarations.

    Matching a receipt to itself does not prove the referenced owner still
    exists or has the same registered field. A previously selected operand
    must match the live owner, field, type, and original source bytes.
    """
    from .runtime_registry_projection import _fields
    if not isinstance(plans, Mapping):
        raise ValueError("SOURCE_STORAGE_MANIFEST_INVALID")
    required = {}
    for entry in plans.values():
        plan = entry["plan"]
        storage_plan_writes(plan)
        # The offered catalogue is not the dependency set. Revalidate only
        # operands actually selected and emitted by the deterministic backend.
        if "registered_population" in plan:
            selected = [plan["registered_inputs"][slot][index]
                        for entry in plan["registered_population"]
                        for slot, index in enumerate(entry)]
        elif "mixed_entries" in plan:
            selected = [plan["mixed_inputs"][slot][operand["index"]]
                        for entry in plan["mixed_entries"]
                        for slot, operand in enumerate(entry)
                        if operand["origin"] == "registered"]
        else:
            selected = []
        for row in selected:
            ref = row["ref"]
            if ref in required and required[ref] != row:
                raise ValueError("SOURCE_STORAGE_PLAN_INPUT_IDENTITY_DRIFT")
            required[ref] = row
    if required:
        live = {row["ref"]: row for row in _fields(declarations)}
        for ref, row in required.items():
            if live.get(ref) != row:
                raise ValueError("SOURCE_STORAGE_PREREQUISITE_DRIFT: " + ref)


def verify_storage_plan(raw, method, actual, entry, *, owner):
    from .java_region_parser import _text, class_body_token_identity

    if not isinstance(entry, Mapping) or entry.get("owner") != owner:
        raise ValueError("SOURCE_STORAGE_PLAN_OWNER_DRIFT")
    plan = entry.get("plan")
    if not isinstance(plan, Mapping) or any(plan.get(key) != value for key, value in actual.items()):
        raise ValueError("SOURCE_STORAGE_PLAN_ABI_DRIFT")
    writes = storage_plan_writes(plan)
    if writes is not None:
        body = method.child_by_field_name("body")
        if body is None or class_body_token_identity("void f()" + _text(raw, body)) != (
                class_body_token_identity("void f() {" + "\n".join(writes) + "}")):
            raise ValueError("SOURCE_STORAGE_PLAN_MATERIALIZED_WRITE_DRIFT: " + actual["atomic_ref"])
    return hashlib.sha256(json.dumps(
        entry, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()).hexdigest()


def storage_evidence_path(project_root, target_path):
    from .construction_coverage import _safe_source_evidence_path
    return _safe_source_evidence_path(project_root, "construction_source_storage", target_path)


def _identity(target_path, source):
    return hashlib.sha256((target_path + "\0" + hashlib.sha256(
        source.encode()).hexdigest()).encode()).hexdigest()


def save_source_storage_evidence(project_root, target_path, source, plans):
    from .construction_direct_writer import _save_checkpoint
    if not isinstance(plans, dict):
        raise ValueError("SOURCE_STORAGE_MANIFEST_INVALID")
    _save_checkpoint(storage_evidence_path(project_root, target_path),
                     _identity(target_path, source), {
                         "plans_json": json.dumps(plans, ensure_ascii=False, sort_keys=True),
                     })


def read_source_storage_evidence(project_root, target_path, source):
    from .construction_direct_writer import _read_checkpoint
    evidence = _read_checkpoint(storage_evidence_path(project_root, target_path),
                                _identity(target_path, source))
    if set(evidence) != {"plans_json"}:
        raise ValueError("SOURCE_STORAGE_FINAL_EVIDENCE_REQUIRED")
    plans = json.loads(evidence["plans_json"])
    if not isinstance(plans, dict):
        raise ValueError("SOURCE_STORAGE_MANIFEST_INVALID")
    return plans
