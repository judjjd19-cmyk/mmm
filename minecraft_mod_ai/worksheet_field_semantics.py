"""Declarative, feature-independent worksheet field roles.

A JSON string is not automatically natural-language prose. Many canonical
worksheet columns contain exact Java symbols, source identifiers, state keys,
expression syntax, paths, or other machine-owned literals. Replacing a clipped
symbol with a nice-sounding sentence silently destroys an otherwise valid IR.

Only the *explicitly reviewed semantic-prose columns* may use model-authored
short propositions. Unknown/new columns default to literal ownership and fail
closed on transport saturation until given their own typed repair contract.
This registry is a field/ABI rule, never a user prompt or mod-feature rule.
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


# Format: section -> concern -> field names with a reviewed semantic role.
# Unknown fields remain literal and fail closed; these are schema roles, not
# individual game mechanics or prompt-dependent special cases.
_SYMBOLIC: dict[str, dict[str, str]] = {}
_PROSE: dict[str, dict[str, str]] = {
    "behavior_contract": {
        "entry_conditions": "trigger",
        "preconditions": "condition rejection",
        "outputs": "side_effect",
        "success_postconditions": "condition observation",
        "rejection_postconditions": "condition preserved_state observation",
        "boundaries": "limit non_goal",
    },
    "algorithm": {
        "formulae": "rounding clamping",
        "branches": "on_true on_false",
        "iterations": "termination work_bound",
        "randomness": "source determinism",
        "edge_cases": "condition result",
        "atomic_mutations": "mutations commit rollback",
    },
    "integration": {
        "responsibilities": "contract",
        "module_interfaces": "input output",
        "side_placement": "restriction",
        "compatibility": "assumption",
        "missing_hooks": "condition fallback",
    },
    "authority_and_network": {
        "decisions": "decision",
        "client_boundaries": "presentation prediction reconciliation",
        "packets": "purpose",
        "payloads": "validation trust_boundary",
        "security_checks": "condition rejection",
        "reconnection": "resync_action",
        "invalid_packets": "condition action preserved_state",
    },
    "persistence": {
        "serialization": "binding_requirement",
        "save_triggers": "dirty_rule action",
        "load_behavior": "action",
        "malformed_data": "condition recovery preserved_state",
        "transfers": "copy_rule ownership",
    },
    "resources_and_ui": {
        "registries": "purpose binding_requirement",
        "data_resources": "purpose",
        "assets": "purpose",
        "interactions": "client_feedback",
        "displayed_state": "authority synchronization",
        "paths": "path_binding_requirement",
        "missing_resources": "condition fallback validation",
        "accessibility": "observation localization feedback",
    },
    "failure_and_limits": {
        "invalid_inputs": "condition rejection preserved_state",
        "missing_dependencies": "detection action",
        "repeated_calls": "condition deduplication result",
        "partial_failures": "failure rollback cleanup",
        "interruptions": "recovery retained_state",
        "concurrency_hazards": "hazard prevention",
        "bounds": "enforcement",
        "diagnostics": "failure context",
        "fail_closed": "condition stop_reason",
    },
    "verification": {
        "success_cases": "given when then measurement",
        "failure_cases": "given when then measurement",
        "boundary_cases": "given when then measurement",
        "invariant_cases": "invariant given when then measurement",
        "persistence_cases": "given when then measurement",
        "multiplayer_cases": "given when then measurement",
        "resource_cases": "given when then measurement",
        "static_gates": "expected_result",
        "coverage": "behavior_invariant check",
    },
}


def semantic_field_kind(section: str, concern: str, field: str) -> str:
    """Return prose / symbolic / literal / typed from host field contracts.

    Literal does not mean 'source-proven'; it only means converting an exact
    data value into a generic English/Korean sentence is disallowed.
    """
    if section == "state_model":
        return "typed"
    if section not in DETAIL_RECORDS or concern not in DETAIL_RECORDS[section]:
        raise ValueError(
            "WORKSHEET_FIELD_ROLE_UNKNOWN_CONCERN: " + section + "." + concern
        )
    if field not in DETAIL_RECORDS[section][concern].split():
        raise ValueError(
            "WORKSHEET_FIELD_ROLE_UNKNOWN_FIELD: " + section + "." + concern
            + "." + field
        )
    from .planning_detail_slots import record_field_schema
    contract = record_field_schema(section, concern, field)
    if (contract.get("type") != "string"
            or "enum" in contract or "const" in contract
            or "pattern" in contract):
        return "typed"
    # Symbolic expressions are neither narrative prose nor short ABI names.
    # Preserve their exact syntax while granting enough decoder capacity for
    # a bounded formula, then repair under a typed expression contract.
    # This classification is derived from the canonical field role, never
    # the text of a particular prompt or game feature.
    explicit = _template_field_role(section, concern, field)
    if explicit is not None:
        return explicit
    if field == "expression" or field in _SYMBOLIC.get(section, {}).get(concern, "").split():
        return "symbolic"
    return (
        "prose" if field in _PROSE.get(section, {}).get(concern, "").split()
        else "literal"
    )


def verify_field_role_manifest() -> int:
    """Validate role ownership and disjointness against canonical worksheet fields."""
    examined = 0
    for section, concerns in _PROSE.items():
        for concern, text in concerns.items():
            if (section not in DETAIL_RECORDS
                    or concern not in DETAIL_RECORDS[section]):
                raise ValueError(
                    "WORKSHEET_FIELD_ROLE_UNKNOWN_CONCERN: "
                    + section + "." + concern
                )
            declared = text.split()
            if len(declared) != len(set(declared)):
                raise ValueError(
                    "WORKSHEET_FIELD_ROLE_DUPLICATE: " + section + "." + concern
                )
            real = set(DETAIL_RECORDS[section][concern].split())
            if not set(declared) <= real:
                raise ValueError(
                    "WORKSHEET_FIELD_ROLE_MISMATCH: "
                    + section + "." + concern
                )
            examined += len(declared)
    for section, concerns in _SYMBOLIC.items():
        for concern, text in concerns.items():
            if section not in DETAIL_RECORDS or concern not in DETAIL_RECORDS[section]:
                raise ValueError("WORKSHEET_SYMBOLIC_ROLE_UNKNOWN_CONCERN: " + section + "." + concern)
            fields = text.split()
            canonical = set(DETAIL_RECORDS[section][concern].split())
            if len(fields) != len(set(fields)) or not set(fields) <= canonical:
                raise ValueError("WORKSHEET_SYMBOLIC_ROLE_MISMATCH: " + section + "." + concern)
            if set(fields) & set(_PROSE.get(section, {}).get(concern, "").split()):
                raise ValueError("WORKSHEET_FIELD_ROLE_OVERLAP: " + section + "." + concern)
    return examined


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
