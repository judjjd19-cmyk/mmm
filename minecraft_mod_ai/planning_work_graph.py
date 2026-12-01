"""Finite capability-work graph for source-scoped feature authoring.

A small model must not allocate every possible worksheet concern: the old
65-element 'additional_concerns' picker made it legal to eagerly author all
nine sections/73 concerns before compiling one line of Java (trace 37).
Instead it decides which implementation surfaces the source feature requires,
and the host expands each selected surface to a SMALL canonical seed contract.
The original source ledger remains authoritative for additional work.
"""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from jsonschema import Draft202012Validator

from .planning_detail_slots import DETAIL_RECORDS
from .planning_detail_template import (
    WORKSHEET_SECTIONS,
    CORE_REQUIRED_CONCERNS,
)

_BASE_REQUIRED = CORE_REQUIRED_CONCERNS
_ROLE_REQUIRED: dict[str, dict[str, tuple[str, ...]]] = {
    "gameplay": {"algorithm": ("steps",)},
    "infrastructure": {"algorithm": ("steps",)},
    "interface": {"resources_and_ui": ("interactions",)},
}

# Engineering concern *seeds*, not a list of all possible subconcerns.
# Granular optional checks remain executable requirements of the production
# verifier, never mandatory 9B prose documents during initial planning.
# All references are checked against the canonical worksheet registry.
_WORK_SURFACE_CONCERNS: dict[str, tuple[str, ...]] = {
    "state": (
        "state_model.variables", "state_model.updates",
    ),
    "state_transitions": (
        "state_model.transitions",
    ),
    "content": (
        "resources_and_ui.registries", "resources_and_ui.data_resources",
    ),
    "interaction": (
        "resources_and_ui.interactions",
    ),
    "persistence": (
        "persistence.stored_state", "persistence.save_triggers",
        "persistence.load_behavior",
    ),
    # Server authority does not imply a separate replicated value.
    "network": ("authority_and_network.decisions",),
    "state_delivery": ("authority_and_network.synchronization",),
    "branching": (
        "algorithm.branches",
    ),
    "randomness": (
        "algorithm.randomness",
    ),
    "timing": (
        "behavior_contract.ordering_and_timing",
    ),
    "failure": (
        "failure_and_limits.invalid_inputs",
    ),
    "assets": (
        "resources_and_ui.assets",
    ),
    "verification_detail": (
        "verification.failure_cases",
    ),
}
_GRAPH_REVISION = "source_scoped_capability_work_graph_v3"


def mandatory_concerns(role: str) -> frozenset[str]:
    refs = {
        f"{section}.{concern}"
        for section, concerns in _BASE_REQUIRED.items()
        for concern in concerns
    }
    for section, concerns in _ROLE_REQUIRED.get(role, {}).items():
        refs.update(f"{section}.{concern}" for concern in concerns)
    return frozenset(refs)


def eligible_concerns() -> tuple[str, ...]:
    """Expose canonical worksheet refs for external consumers and validation."""
    from .task_template_catalog import evidence_bound_worksheet_concerns

    result: list[str] = []
    for section in WORKSHEET_SECTIONS:
        forbidden = evidence_bound_worksheet_concerns(
            section, DETAIL_RECORDS[section],
        )
        result.extend(
            section + "." + concern for concern in DETAIL_RECORDS[section]
            if concern not in forbidden
        )
    return tuple(result)


def _selected_graph(
    selected: Sequence[str], *,
    shared_state_variables: Sequence[Mapping[str, Any]] = (),
) -> dict[str, dict[str, int]]:
    chosen = set(selected)
    graph = {
        section: {
            concern: int(f"{section}.{concern}" in chosen)
            for concern in DETAIL_RECORDS[section]
        }
        for section in WORKSHEET_SECTIONS
    }
    if any(graph["state_model"].values()):
        # The first stateful feature declares its storage. Other features
        # reuse the accepted state ledger instead of duplicating definitions.
        # Newly required symbols are reconciled at construction boundaries.
        graph["state_model"]["variables"] = int(not bool(shared_state_variables))
    return graph


def _schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "work_surfaces": {
                "type": "array",
                "minItems": 0,
                "maxItems": len(_WORK_SURFACE_CONCERNS),
                "items": {
                    "type": "string",
                    "enum": list(_WORK_SURFACE_CONCERNS),
                },
            },
        },
        "required": ["work_surfaces"],
        "additionalProperties": False,
    }


def author_feature_work_graph(
    router: Any,
    prompt: str,
    *,
    feature: Mapping[str, Any],
    shared_state_variables: Sequence[Mapping[str, Any]] = (),
    budget: Any = None,
    checkpoint: Any = None,
) -> dict[str, dict[str, int]]:
    """Model chooses broad work surfaces; host owns all concern cardinality.

    This is not a production-success receipt. The original request + source
    decomposition still supply every implementable obligation to construction.
    """
    source_span = feature.get("source_span")
    source = (
        str(source_span.get("text") or "").strip()
        if isinstance(source_span, Mapping)
        else ""
    ) or str(feature.get("statement") or prompt).strip()
    if not source:
        raise ValueError("PLANNING_WORK_GRAPH_ORIGINAL_SOURCE_REQUIRED")

    role = str(feature.get("implementation_role") or "").strip()
    allowed = set(eligible_concerns())
    required = mandatory_concerns(role)
    if not required <= allowed:
        raise ValueError("PLANNING_WORK_GRAPH_CORE_SCHEMA_DRIFT")
    unknown = {
        ref for refs in _WORK_SURFACE_CONCERNS.values()
        for ref in refs if ref not in allowed
    }
    if unknown:
        raise ValueError("PLANNING_WORK_SURFACE_SCHEMA_DRIFT: " + repr(sorted(unknown)))
    schema = _schema()
    evidence = {
        "original_request": prompt,
        "active_source_span": source,
        "active_feature": {
            "requirement_id": feature.get("requirement_id"),
            "statement": feature.get("statement"),
            "source_span": source,
        },
        "implementation_role": role,
        "previously_declared_state": list(shared_state_variables),
        "host_required_concerns": sorted(required),
        "work_surfaces": {
            surface: list(refs)
            for surface, refs in _WORK_SURFACE_CONCERNS.items()
        },
    }
    stage = "planning::source-scoped-work-graph-v3"
    cached = (
        checkpoint.load_request_design_stage(
            feature, shared_state_variables, stage, evidence,
        )
        if checkpoint is not None else None
    )
    if (isinstance(cached, Mapping)
            and cached.get("revision") == _GRAPH_REVISION
            and Draft202012Validator(schema).is_valid({
                "work_surfaces": cached.get("work_surfaces"),
            })):
        work_surfaces = list(dict.fromkeys(cached["work_surfaces"]))
    else:
        from .fixed_template_generation import generate_fixed_template_value
        if budget is not None:
            budget.consume("structured.source_scoped_work_graph")
        response = generate_fixed_template_value(
            router, "planner", (
                {"role": "system", "content": (
                    "Identify only the IMPLEMENTATION SURFACES materially needed "
                    "for the active original source feature, not worksheet fields. "
                    "Common behavior, entry points, algorithms and success tests "
                    "are already host-owned. State is for persistent or changing "
                    "state_transitions for temporal/conditional state transitions; " 
                    "content for registries and data; interaction "
                    "for player UI/actions; persistence for saved data; network "
                    "for explicit authority or multiplayer transport policy; state_delivery "
                    "only for a concrete new value that must reach a distinct state owner "
                    "or presentation and is not already delivered by native game behavior. "
                    "An ordinary server-side mutation or registry operation is not a "
                    "separate delivery requirement. Select state_delivery for genuine "
                    "custom synchronization even if network policy is otherwise unnecessary; branching for "
                    "conditional logic; randomness for random rules; timing for "
                    "specified timing; failure for explicit failure policy; "
                    "assets for requested visual/audio resources; verification_detail "
                    "for explicit negative tests. A surface is not necessary "
                    "just because the system supports it. Do not invent "
                    "requirements. Every source action remains preserved in the "
                    "original request ledger and verified during production."
                )},
                {"role": "user", "content": json.dumps(
                    evidence, ensure_ascii=False, sort_keys=True, default=str,
                )},
            ), response_schema=schema, enable_tools=False,
            description="Select source-relevant implementation capabilities.",
        )
        Draft202012Validator(schema).validate(response)
        work_surfaces = list(dict.fromkeys(response["work_surfaces"]))
        if checkpoint is not None:
            checkpoint.save_request_design_stage(
                feature, shared_state_variables, stage, evidence, {
                    "revision": _GRAPH_REVISION,
                    "work_surfaces": work_surfaces,
                },
            )
    selected = set(required)
    for surface in work_surfaces:
        selected.update(_WORK_SURFACE_CONCERNS[surface])
    graph = _selected_graph(
        tuple(selected), shared_state_variables=shared_state_variables,
    )
    if not all(
        graph[section][concern] == 1
        for section, concerns in _BASE_REQUIRED.items()
        for concern in concerns
    ):
        raise ValueError("PLANNING_WORK_GRAPH_CORE_LOST")
    return graph


__all__ = [
    "mandatory_concerns", "eligible_concerns", "author_feature_work_graph",
]
