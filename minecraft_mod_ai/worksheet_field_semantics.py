"""Declarative, feature-independent worksheet field roles.

A JSON string is not automatically natural-language prose. Many canonical
worksheet columns contain exact Java symbols, source identifiers, state keys,
expression syntax, paths, or other machine-owned literals. Replacing a clipped
symbol with a nice-sounding sentence silently destroys an otherwise valid IR.

Every unconstrained string declares a role in its record template or in the
worksheet contract below. That role drives transport capacity and repair for
the same field throughout the planner.
"""
from __future__ import annotations

from functools import lru_cache

from .planning_detail_slots import DETAIL_RECORDS

@lru_cache(maxsize=None)
def _template_field_role(section: str, concern: str, field: str) -> str | None:
    """Let each canonical concern declare its own semantic scalar contract."""
    from .task_template_catalog import load_record_template
    record = load_record_template(f"feature/{section}/{concern}")["record_schema"]
    role = record.get("properties", {}).get(field, {}).get("x-mmm-semantic-role")
    if role is not None and role not in {"prose", "symbolic", "literal"}:
        raise ValueError(
            "WORKSHEET_FIELD_ROLE_INVALID_TEMPLATE: "
            + section + "." + concern + "." + field
        )
    return role


# Each row declares exact strings (identities, references or scalar values)
# and prose fields, respectively. Source templates can own field-specific
# roles instead. Native structured fields are classified by their schema.
_STRING_FIELD_ROLES: dict[str, dict[str, tuple[str, str]]] = {
    "behavior_contract": {
        "entry_conditions": ("owner", "trigger"),
        "preconditions": ("", "condition rejection"),
        "inputs": ("name type unit range source", ""),
        "outputs": ("name type visibility", "side_effect"),
        "success_postconditions": ("", "condition observation"),
        "rejection_postconditions": ("", "condition preserved_state observation"),
        "ordering_and_timing": ("event order frequency", ""),
        "boundaries": ("", "limit non_goal"),
    },
    "algorithm": {
        "steps": ("operation input output next_step", ""),
        "branches": ("predicate", "on_true on_false"),
        "iterations": ("order", "termination work_bound"),
        "randomness": ("seed_owner", "source determinism"),
        "edge_cases": ("", "condition result"),
        "atomic_mutations": ("", "commit rollback"),
        "cost_bounds": ("operation time_bound memory_bound", ""),
    },
    "integration": {
        "entry_points": ("boundary trigger owner", ""),
        "responsibilities": ("caller callee", "contract"),
        "target_bindings": ("requirement verified_symbol evidence_ref", ""),
        "initialization_order": ("component order", ""),
        "module_interfaces": ("producer consumer", "input output"),
        "side_placement": ("component logical_side", "restriction"),
        "compatibility": ("extension_point", "assumption"),
        "missing_hooks": ("", "condition fallback"),
    },
    "authority_and_network": {
        "decisions": ("authoritative_side", "decision"),
        "client_boundaries": ("", "presentation prediction reconciliation"),
        "packets": ("direction", "purpose"),
        "payloads": ("field type", "validation trust_boundary"),
        "security_checks": ("", "condition rejection"),
        "synchronization": ("state trigger", ""),
        "reconnection": ("event", "resync_action"),
        "invalid_packets": ("", "condition action preserved_state"),
    },
    "persistence": {
        "stored_state": ("state owner scope", ""),
        "serialization": ("key type", "binding_requirement"),
        "missing_defaults": ("field", ""),
        "save_triggers": ("trigger", "dirty_rule action"),
        "load_behavior": ("event", "action"),
        "migration": ("source_version", ""),
        "malformed_data": ("", "condition recovery preserved_state"),
        "transfers": ("event", "copy_rule ownership"),
    },
    "resources_and_ui": {
        "registries": ("identifier", "purpose binding_requirement"),
        "data_resources": ("kind owner", "purpose"),
        "assets": ("kind production_owner", "purpose"),
        "interactions": ("trigger", "client_feedback"),
        "displayed_state": ("state", "authority synchronization"),
        "paths": ("resource", "path_binding_requirement"),
        "missing_resources": ("", "condition fallback validation"),
        "accessibility": ("", "observation localization feedback"),
    },
    "failure_and_limits": {
        "invalid_inputs": ("", "condition rejection preserved_state"),
        "missing_dependencies": ("dependency", "detection action"),
        "repeated_calls": ("", "condition deduplication result"),
        "partial_failures": ("", "failure rollback cleanup"),
        "interruptions": ("event", "recovery retained_state"),
        "concurrency_hazards": ("", "hazard prevention"),
        "bounds": ("resource limit unit", "enforcement"),
        "diagnostics": ("signal", "failure context"),
        "fail_closed": ("", "condition stop_reason"),
    },
    "verification": {
        "success_cases": ("", "given when then measurement"),
        "failure_cases": ("", "given when then measurement"),
        "boundary_cases": ("", "given when then measurement"),
        "invariant_cases": ("", "invariant given when then measurement"),
        "persistence_cases": ("", "given when then measurement"),
        "multiplayer_cases": ("", "given when then measurement"),
        "resource_cases": ("", "given when then measurement"),
        "static_gates": ("gate", "expected_result"),
        "coverage": ("", "behavior_invariant check"),
    },
}


def semantic_field_kind(section: str, concern: str, field: str) -> str:
    """Resolve an explicit field contract before choosing a planner transport."""
    if section == "state_model":
        return "typed"
    if section not in DETAIL_RECORDS or concern not in DETAIL_RECORDS[section]:
        raise ValueError(
            "WORKSHEET_FIELD_ROLE_UNKNOWN_CONCERN: " + section + "." + concern
        )
    target = f"{section}.{concern}.{field}"
    if field not in DETAIL_RECORDS[section][concern].split():
        raise ValueError("WORKSHEET_FIELD_ROLE_UNKNOWN_FIELD: " + target)
    from .planning_detail_slots import record_field_schema

    contract = record_field_schema(section, concern, field)
    if (contract.get("type") != "string"
            or any(key in contract for key in ("enum", "const", "pattern"))):
        return "typed"
    exact, prose = _STRING_FIELD_ROLES.get(section, {}).get(concern, ("", ""))
    declared = [kind for kind, fields in (("literal", exact), ("prose", prose))
                if field in fields.split()]
    template_role = _template_field_role(section, concern, field)
    if template_role is not None:
        declared.append(template_role)
    if len(declared) != 1:
        raise ValueError("WORKSHEET_FIELD_ROLE_REQUIRES_ONE_DECLARATION: " + target)
    return declared[0]


def verify_field_role_manifest() -> int:
    """Check every canonical field and detect missing, stale or overlapping roles."""
    for section, concerns in _STRING_FIELD_ROLES.items():
        for concern, (exact, prose) in concerns.items():
            target = f"{section}.{concern}"
            fields = exact.split() + prose.split()
            canonical = DETAIL_RECORDS.get(section, {}).get(concern, "").split()
            if not fields or not set(fields) <= set(canonical):
                raise ValueError("WORKSHEET_FIELD_ROLE_MISMATCH: " + target)
            if len(fields) != len(set(fields)):
                raise ValueError("WORKSHEET_FIELD_ROLE_DUPLICATE: " + target)
            if any(semantic_field_kind(section, concern, field) == "typed" for field in fields):
                raise ValueError("WORKSHEET_FIELD_ROLE_TYPED_OVERLAP: " + target)
    return sum(
        semantic_field_kind(section, concern, field) != "typed"
        for section, concerns in DETAIL_RECORDS.items()
        for concern, fields in concerns.items()
        for field in fields.split()
    )


# Semantic field intent is a relation between canonical columns, not a
# classification of user prompts or particular game mechanics. A consequence
# field must describe the effects of its existing guard rather than repeat the
# guard as a new free-form subject. Unknown relationships fall back to the
# ordinary proposition pathway; executable literals remain excluded there.
_CONSEQUENCE_FIELDS = frozenset({
    "result", "rejection", "rollback", "on_true", "on_false",
    "observation", "recovery", "action",
})
_GUARD_FIELDS = ("condition", "predicate", "guard", "failure", "hazard", "given")


def semantic_consequence_anchor(
    section: str, concern: str, field: str,
    stable_siblings: dict[str, object],
) -> str | None:
    """Return a trusted existing guard identity, not a generated condition."""
    if (field not in _CONSEQUENCE_FIELDS
            or semantic_field_kind(section, concern, field) != "prose"):
        return None
    for guard in _GUARD_FIELDS:
        value = stable_siblings.get(guard)
        if isinstance(value, str) and value.strip():
            return guard
    return None



def semantic_origin_anchor(
    section: str, concern: str, field: str,
    stable_siblings: dict[str, object],
) -> str | None:
    """Recognize a source-of-value field, not a repetition of its owner.

    The source of randomness or a derived value is distinct from the owner
    of the seed. This is a canonical field relation, not a prompt-specific
    instruction.
    """
    if field != "source" or semantic_field_kind(section, concern, field) != "prose":
        return None
    for owner in ("seed_owner", "owner", "producer"):
        value = stable_siblings.get(owner)
        if isinstance(value, str) and value.strip():
            return owner
    return None


__all__ = ["semantic_field_kind", "verify_field_role_manifest", "semantic_consequence_anchor", "semantic_origin_anchor"]
