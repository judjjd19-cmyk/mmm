"""Source-scoped work graph for the production worksheet planner.

The former planner unconditionally launched every concern in nine engineering
sections for EVERY decomposed feature, then let each concern request arbitrary
extra rows. Those model-generated notes were a mandatory gate before even
one production source file could be attempted.

This graph makes the FIRST transport page sparse and source-scoped. The fixed
core remains host-owned; the model chooses additional *types of work*, never
field values, API facts, or a gameplay-specific hardcoded recipe. Subsequent
record continuation remains separately source-audited in the existing ledger.

A selected work item is a pending implementation requirement, NOT proof that
it is implemented or that a real user action has passed GameTest.
"""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from jsonschema import Draft202012Validator

from .planning_detail_slots import DETAIL_RECORDS
from .planning_detail_template import WORKSHEET_SECTIONS
from .task_template_catalog import (
    evidence_bound_worksheet_concerns, load_record_template,
)

# Core behavioral obligations are owned by the canonical section ABI.
from .planning_detail_template import CORE_REQUIRED_CONCERNS as _BASE_REQUIRED

# These refer to source-decomposition *roles*, not words or specific game
# features. Every gameplay/infrastructure implementation needs an action step;
# every explicitly UI-focused requirement needs an interaction contract.
_ROLE_REQUIRED: dict[str, dict[str, tuple[str, ...]]] = {
    "gameplay": {"algorithm": ("steps",)},
    "infrastructure": {"algorithm": ("steps",)},
    "interface": {"resources_and_ui": ("interactions",)},
}

_GRAPH_REVISION = "source_scoped_concern_dag_v1"


def mandatory_concerns(role: str) -> frozenset[str]:
    selected = {
        f"{section}.{concern}"
        for section, concerns in _BASE_REQUIRED.items()
        for concern in concerns
    }
    for section, concerns in _ROLE_REQUIRED.get(role, {}).items():
        selected.update(f"{section}.{concern}" for concern in concerns)
    return frozenset(selected)


def eligible_concerns() -> tuple[str, ...]:
    """Use the canonical worksheet registry, not an independent prompt list."""
    result = []
    for section in WORKSHEET_SECTIONS:
        evidence_only = evidence_bound_worksheet_concerns(
            section, DETAIL_RECORDS[section],
        )
        for concern in DETAIL_RECORDS[section]:
            if concern not in evidence_only:
                result.append(section + "." + concern)
    return tuple(result)


def _selected_graph(
    selected: Sequence[str], *,
    shared_state_variables: Sequence[Mapping[str, Any]] = (),
) -> dict[str, dict[str, int]]:
    selected_set = set(selected)
    graph: dict[str, dict[str, int]] = {}
    for section in WORKSHEET_SECTIONS:
        graph[section] = {
            concern: int(f"{section}.{concern}" in selected_set)
            for concern in DETAIL_RECORDS[section]
        }
    if any(graph["state_model"].values()) and not shared_state_variables:
        # A first state transition needs declared symbols. When earlier
        # features already own shared variables, however, do NOT force a
        # redundant declaration for every later update. A newly required
        # variable must instead be selected explicitly by the planner.
        graph["state_model"]["variables"] = 1
    return graph


def author_feature_work_graph(
    router: Any,
    prompt: str,
    *,
    feature: Mapping[str, Any],
    shared_state_variables: Sequence[Mapping[str, Any]] = (),
    budget: Any = None,
    checkpoint: Any = None,
) -> dict[str, dict[str, int]]:
    """Select necessary concern nodes once, not one classifier per concern.

    This initial selection does not truncate requested actions. Host-required
    nodes are unioned in; all selected nodes are still subject to the same
    content/typed-plan source-coverage and runtime verification contracts.
    """
    source_span = feature.get("source_span")
    source = (
        str(source_span.get("text") or "").strip()
        if isinstance(source_span, Mapping)
        else ""
    )
    source = source or str(feature.get("statement") or prompt).strip()
    if not source:
        raise ValueError("PLANNING_WORK_GRAPH_ORIGINAL_SOURCE_REQUIRED")
    role = str(feature.get("implementation_role") or "").strip()
    eligible = eligible_concerns()
    required = mandatory_concerns(role)
    if not required <= set(eligible):
        raise ValueError("PLANNING_WORK_GRAPH_CORE_SCHEMA_DRIFT")
    # The model only selects which host-owned node types are applicable.
    # Array cardinality belongs to the host, and a source requirement may
    # generate additional records through the existing source-cited ledger.
    optional = tuple(ref for ref in eligible if ref not in required)
    schema = {
        "type": "object",
        "properties": {
            "additional_concerns": {
                "type": "array",
                "minItems": 0,
                "maxItems": len(optional),
                "items": {"type": "string", "enum": list(optional)},
            },
        },
        "required": ["additional_concerns"],
        "additionalProperties": False,
    }
    evidence = {
        "original_request": prompt,
        "active_source_span": source,
        "active_feature": {
            "requirement_id": feature.get("requirement_id"),
            "statement": feature.get("statement"),
            "source_span": source,
        },
        "active_feature_statement": feature.get("statement"),
        "implementation_role": role,
        "previously_declared_state": list(shared_state_variables),
        "fixed_core_concerns": sorted(required),
        "optional_concerns": [
            {
                "ref": ref,
                "task": load_record_template(
                    "feature/" + ref.replace(".", "/", 1)
                ).get("task", ""),
            }
            for ref in optional
        ],
    }
    stage = "planning::source-scoped-work-graph-v1"
    cached = (
        checkpoint.load_request_design_stage(
            feature, shared_state_variables, stage, evidence,
        )
        if checkpoint is not None
        else None
    )
    if (isinstance(cached, Mapping)
            and cached.get("revision") == _GRAPH_REVISION
            and isinstance(cached.get("additional_concerns"), list)
            and Draft202012Validator(schema).is_valid({
                "additional_concerns": cached["additional_concerns"],
            })):
        chosen = list(dict.fromkeys(cached["additional_concerns"]))
    else:
        from .fixed_template_generation import generate_fixed_template_value
        if budget is not None:
            budget.consume("structured.source_scoped_work_graph")
        from .model_output_atomicity_contract import (
            effective_structured_output_token_ceiling,
        )
        response = generate_fixed_template_value(
            router, "planner", (
                {"role": "system", "content": (
                    "Select ALL additional canonical engineering CONCERN TYPES "
                    "actually needed to implement the ACTIVE source feature. "
                    "This is a work-list routing decision, not design authoring. "
                    "Core behavior, entry, observable outcome and success "
                    "verification are already required by the host. "
                    "Select extra state, algorithms, assets/UI, persistence, "
                    "network/authority, and failure handling when their work "
                    "is necessary for the requested behavior. Do not select "
                    "all concerns indiscriminately and do not omit a required "
                    "feature just to shorten the response. "
                    "Do not invent user requirements, external APIs, or facts. "
                    "Each selected node still requires concrete source-owned "
                    "records and implementation verification later."
                )},
                {"role": "user", "content": json.dumps(
                    evidence, ensure_ascii=False, sort_keys=True,
                    default=str,
                )},
            ),
            response_schema=schema,
            enable_tools=False,
            description="Select source-scoped canonical implementation work.",
            output_token_ceiling=effective_structured_output_token_ceiling(
                schema, absolute_ceiling=None,
            ),
        )
        Draft202012Validator(schema).validate(response)
        # Duplicate work-type names are transport noise, not duplicate
        # gameplay work. Collapse them without adding or dropping any type.
        # Unknown names still fail the host enum above.
        chosen = list(dict.fromkeys(response["additional_concerns"]))
        if checkpoint is not None:
            checkpoint.save_request_design_stage(
                feature, shared_state_variables, stage, evidence,
                {"revision": _GRAPH_REVISION,
                 "additional_concerns": chosen},
            )
    graph = _selected_graph(
        tuple(required) + tuple(chosen),
        shared_state_variables=shared_state_variables,
    )
    if not all(
        graph[section][concern] == 1
        for section, concerns in _BASE_REQUIRED.items()
        for concern in concerns
    ):
        raise ValueError("PLANNING_WORK_GRAPH_CORE_LOST")
    return graph


__all__ = [
    "mandatory_concerns", "eligible_concerns",
    "author_feature_work_graph",
]
