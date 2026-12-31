"""Executable-target preflight for source-owned content obligations.

A Minecraft/Fabric scaffold is not a content backend. Before invoking hundreds
of planner/model calls, test the pinned target's immutable execution receipt.
An admitted canonical artifact leaf or reviewed deterministic backend is
already authorized to produce an artifact. A structurally registered but
not_reviewed generator may produce a CANDIDATE, which still requires build,
artifact-validation and runtime evidence before declaring the feature complete.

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


def resource_content_obligations(
    structured_sections: Mapping[str, Any],
) -> tuple[str, ...]:
    """Identify only actual non-host content work before resolving a target."""
    records = active_concern_records(structured_sections, "resources_and_ui")
    return tuple(
        f"resources_and_ui.{concern}"
        for concern, values in records.items()
        if values and concern not in _HOST_ONLY_CONCERNS
        and concern != "inapplicable_concerns"
    )


def resource_content_target_readiness(
    structured_sections: Mapping[str, Any],
    adapter: Any,
) -> dict[str, Any]:
    """Report target capability evidence without using gameplay vocabulary."""
    required = resource_content_obligations(structured_sections)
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
    from .registered_leaf_binding import is_registered_candidate_artifact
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
            # Reuse the exact validator consumed by artifact lowering.
            # A bogus partial registration cannot pass only this preflight.
            if is_registered_candidate_artifact(raw):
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
    """Reject only targets lacking both reviewed and candidate execution routes.

    This is global feasibility, NOT concern-specific implementation proof.
    Host-only policy/path work and candidate Java generation must remain
    possible; downstream graph, build and runtime gates still own acceptance.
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


def assert_unassigned_asset_resources_have_backend(
    structured_sections: Mapping[str, Any],
    source_work: Any,
    *,
    deterministic_kinds: Any,
) -> None:
    """Fail before content discovery if a concrete asset has no producer.

    A generic asset bundle may be a model-added suggestion and is adjudicated
    separately against the source. Any surviving asset row is a requirement:
    never call it implemented because a content identity was discovered.
    """
    records = active_concern_records(structured_sections, "resources_and_ui")
    rows = records.get("assets", ())
    if not rows:
        return
    from .source_platform_work import complete_source_record_refs
    work = tuple(source_work)
    current = {f"resources_and_ui.assets[{index}]": row for index, row in enumerate(rows)}
    for item in work:
        row = current.get(item.record_ref)
        if row is not None and (item.record != row or item.requirement_id != row.get("source_requirement_id")):
            raise ValueError("SOURCE_RESOURCE_ASSET_PRODUCER_RECORD_DRIFT: " + item.record_ref)
    routed = complete_source_record_refs(work)
    pending = tuple(
        f"resources_and_ui.assets[{index}]"
        for index in range(len(rows))
        if f"resources_and_ui.assets[{index}]" not in routed
    )
    if not pending:
        return

    # Content backends such as item/block are NOT independent image/model
    # producers. They can register content with vanilla fallback art, but that
    # does not discharge an author-requested standalone asset. The earlier
    # typed-plan coverage relation must not be used as evidence here.
    kinds = frozenset(str(kind).strip() for kind in (deterministic_kinds or ()))
    unassigned_indices = tuple(
        index for index in range(len(rows))
        if f"resources_and_ui.assets[{index}]" not in routed
    )
    raise ValueError(
        "SOURCE_RESOURCE_ASSET_PRODUCER_UNAVAILABLE: active artifact "
        "requirements have no record-bound executable producer; "
        f"unassigned_records={list(pending)!r}; "
        f"asset_kinds={[str(rows[index].get('kind', '')) for index in unassigned_indices]!r}; "
        f"target_deterministic_kinds={sorted(kinds)!r}. "
        "An item/block content generator or a vanilla texture fallback is "
        "not proof of the required independent resource. Keep it unresolved "
        "until a real resource producer and artifact receipt are bound."
    )
