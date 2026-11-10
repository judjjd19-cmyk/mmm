"""Executable-target preflight for source-owned content obligations.

A Minecraft/Fabric scaffold is not a content backend. Before invoking hundreds
of planner/model calls, test the pinned target's immutable execution receipt.
Only an admitted canonical artifact leaf or a reviewed deterministic backend
can satisfy new resource/UI content. Registered but unreviewed generators are
candidates, not approved execution evidence.

This is a feasibility gate, not a proof that a supported backend can implement
every individual requirement. The later artifact/host support gates must still
check exact source-to-output coverage.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .authored_structured_design import active_concern_records
from .platform_backend_contract import deterministic_backend_capabilities

# File placement and policy can be host-owned. Everything else in this
# section requires a real content, presentation, or interaction implementation.
_HOST_ONLY_CONCERNS = frozenset({"paths", "missing_resources", "accessibility"})


def resource_content_target_readiness(
    structured_sections: Mapping[str, Any],
    adapter: Any,
) -> dict[str, Any]:
    """Report target capability evidence without using gameplay vocabulary."""
    records = active_concern_records(structured_sections, "resources_and_ui")
    required = tuple(
        f"resources_and_ui.{concern}"
        for concern, values in records.items()
        if values and concern not in _HOST_ONLY_CONCERNS
        and concern != "inapplicable_concerns"
    )
    context = getattr(adapter, "version_context", None)
    facts = getattr(context, "facts", None)
    if not isinstance(facts, Mapping):
        raise ValueError(
            "PRODUCTION_TARGET_EXECUTION_RECEIPT_REQUIRED: no immutable host facts"
        )
    bindings = facts.get("leaf_bindings")
    if not isinstance(bindings, Mapping):
        raise ValueError(
            "PRODUCTION_TARGET_EXECUTION_RECEIPT_REQUIRED: no artifact bindings"
        )
    statuses: dict[str, int] = {}
    admitted = []
    candidates = []
    for leaf, raw in bindings.items():
        if not isinstance(raw, Mapping):
            raise ValueError(
                "PRODUCTION_TARGET_EXECUTION_RECEIPT_INVALID: malformed leaf binding"
            )
        status = raw.get("state")
        if status not in {"admitted", "unsupported", "not_reviewed"}:
            raise ValueError(
                "PRODUCTION_TARGET_EXECUTION_RECEIPT_INVALID: unknown leaf state"
            )
        statuses[status] = statuses.get(status, 0) + 1
        if status == "admitted":
            admitted.append(str(leaf))
        elif status == "not_reviewed":
            implementation = raw.get("implementation")
            if isinstance(implementation, Mapping):
                identity = str(implementation.get("implementation_id") or "")
                executor = str(implementation.get("executor_type") or "")
                # Only registered host candidate executors qualify. Mere
                # availability of API symbols, names or a template is not an
                # executable candidate. No candidate is marked 'admitted'.
                from .authored_production import _CANDIDATE_ARTIFACT_EXECUTOR_TYPES
                if (
                    identity.startswith("python_generator:")
                    or executor in _CANDIDATE_ARTIFACT_EXECUTOR_TYPES
                ):
                    candidates.append(str(leaf))
    available = tuple(sorted(deterministic_backend_capabilities(adapter)))
    return {
        "target": {
            "minecraft": str(getattr(adapter, "minecraft_version", "") or ""),
            "loader": str(getattr(adapter, "loader", "") or ""),
        },
        "resource_obligations": required,
        "reviewed_deterministic_capabilities": available,
        "admitted_artifact_leaves": tuple(sorted(admitted)),
        "registered_candidate_leaves": tuple(sorted(candidates)),
        "artifact_status_counts": statuses,
    }


def assert_resource_content_target_viable(
    structured_sections: Mapping[str, Any],
    adapter: Any,
) -> None:
    """Reject known-impossible resource compilation before costly inference.

    Do not fail for host-only resource policy/path work or for general feature
    Java candidate generation: those paths have independent authority checks.
    """
    report = resource_content_target_readiness(structured_sections, adapter)
    if (
        report["resource_obligations"]
        and not report["reviewed_deterministic_capabilities"]
        and not report["admitted_artifact_leaves"]
        and not report["registered_candidate_leaves"]
    ):
        raise ValueError(
            "PRODUCTION_TARGET_CONTENT_BACKEND_UNAVAILABLE: "
            "official scaffold/API symbols do not constitute a reviewed "
            "content generator; "
            f"target={report['target']!r}; "
            f"active_resource_obligations={list(report['resource_obligations'])!r}; "
            f"deterministic_backends=0; admitted_artifact_leaves=0; "
            f"registered_candidate_leaves=0; "
            f"leaf_status_counts={report['artifact_status_counts']!r}. "
            "No reviewed or registered candidate artifact route can execute "
            "the requested content obligations."
        )
