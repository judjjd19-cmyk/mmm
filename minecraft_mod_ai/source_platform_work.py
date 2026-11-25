"""Assign source-owned worksheet records to registered construction jobs."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import json
import re

from .authored_structured_design import active_concern_records
from .platform_backend_contract import (
    deterministic_backend_capabilities,
    production_backend_is_supported,
)
from .registered_leaf_binding import is_registered_candidate_artifact, require_registered_leaf_binding
from .resolved_version_context import VersionContextError
from .typed_platform_ir import PLATFORM_KINDS, platform_coverable_refs


COMMON_LEAF = "minecraft/event/callback"
PRESENTATION_LEAF = "minecraft/screen/registration"
RECORD_BINDING = "source_platform_records_json"


@dataclass(frozen=True)
class SourcePlatformRecord:
    record_ref: str
    requirement_id: str
    side: str
    record: dict

    @property
    def concern_ref(self) -> str:
        return self.record_ref.partition("[")[0]

    def binding(self) -> dict:
        return {"record_ref": self.record_ref, "record": self.record}


def _registered_source_job(context, leaf: str) -> bool:
    try:
        binding = require_registered_leaf_binding(context, leaf)
    except VersionContextError as exc:
        if exc.diagnostic.get("code") in {"UNSUPPORTED_LEAF", "HOST_FACT_UNAVAILABLE"}:
            return False
        raise
    return (
        binding["implementation"]["implementation_id"] == "python_generator:" + leaf
        and (binding["state"] == "admitted" or is_registered_candidate_artifact(binding))
    )


def _source_feature_ids(plan) -> set[str]:
    """Use only host-stamped worksheet owners backed by an original source span."""
    ids = set()
    for feature in plan.request_scope.get("requirements", ()):
        span = feature.get("source_span") or {}
        start, end = span.get("start"), span.get("end")
        if (
            type(start) is int and type(end) is int
            and 0 <= start < end <= len(plan.requested_prompt)
            and span.get("text") == plan.requested_prompt[start:end]
        ):
            ids.add(feature["requirement_id"])
    return ids


def _source_side(concern: str, row: Mapping) -> str | None:
    # A data obligation is classified by the canonical worksheet concern,
    # never by a free-text kind supplied by a small model.
    if concern == "data_resources":
        return "COMMON"
    if concern == "registries":
        return "COMMON"
    if concern == "displayed_state":
        return "CLIENT"
    # Older worksheets put code-owned data and UI contracts in the asset list.
    # Dispatch only these declared kinds. A texture, model, sound, recipe or tag
    # still needs its own resource producer and cannot be covered by Java glue.
    kind = re.sub(r"[^a-z0-9]+", "_", row["kind"].casefold()).strip("_")
    if kind in {"ui", "ui_contract", "screen_contract"}:
        return "CLIENT"
    if kind in {"registry", "data"} or kind.endswith("_registry"):
        return "COMMON"
    return None


def source_platform_work(plan, adapter, *, deterministic_kinds=None) -> tuple[SourcePlatformRecord, ...]:
    context = getattr(adapter, "version_context", None)
    if context is None or not plan.request_scope.get("requirements"):
        return ()
    rows = active_concern_records(plan.structured_sections, "resources_and_ui")
    covered = {
        ref for module in plan.typed_plan_ir.get("platform_modules", ())
        for ref in module.get("covers", ())
    }
    eligible = _source_feature_ids(plan)
    if not eligible:
        return ()
    kinds = deterministic_backend_capabilities(adapter) if deterministic_kinds is None else deterministic_kinds
    from .authored_content_contract import materialized_data_resource_indices
    # Do not duplicate a source-hash-bound artifact that already owns this row.
    proven_data = materialized_data_resource_indices(
        rows.get("data_resources", []),
        plan.content_design if isinstance(plan.content_design, Mapping) else {},
    )
    source_jobs = {}
    work = []
    for concern in ("assets", "data_resources", "displayed_state", "registries"):
        ref = "resources_and_ui." + concern
        if not rows.get(concern):
            continue
        # A typed module's concern-wide "covers" declaration is NOT proof
        # that *each* data resource's value, bytes and source identity were
        # materialized. One item/registry generator may discharge exactly one
        # row while leaving another completely unimplemented. Inspect the
        # per-row content fact receipt before suppressing independent work.
        if concern == "data_resources":
            if len(proven_data) == len(rows[concern]):
                continue
        elif concern == "registries" and (ref in covered or any(
            production_backend_is_supported(kinds, kind)
            and platform_coverable_refs(kind, (ref,))
            for kind in PLATFORM_KINDS
        )):
            continue
        # Code-owned asset and live display records need an exact executable
        # source job even if an item/GUI backend exists. A generic capability
        # or concern-wide covers claim cannot discharge their original duty.
        # Non-code assets remain assigned to independent resource producers
        # by the existing asset feasibility gate, never to Java glue.
        for index, row in enumerate(rows[concern]):
            if concern == "data_resources" and index in proven_data:
                continue
            owner = row.get("source_requirement_id")
            side = _source_side(concern, row)
            if owner not in eligible or side is None:
                continue
            if side not in source_jobs:
                leaf = COMMON_LEAF if side == "COMMON" else PRESENTATION_LEAF
                source_jobs[side] = _registered_source_job(context, leaf)
            if source_jobs[side]:
                work.append(SourcePlatformRecord(f"{ref}[{index}]", owner, side, row))
    # A synchronization worksheet row is not itself a packet capability.
    # Only a typed-state/recipient policy with verified ownership is handled
    # by the host packet backend. Every other row remains an executable
    # source/API producer obligation, not a silent omission.
    from .typed_plan_production import _typed_sync_recipient_scope
    sync_rows = active_concern_records(
        plan.structured_sections, "authority_and_network",
    ).get("synchronization", ())
    state_rows = active_concern_records(
        plan.structured_sections, "state_model",
    ).get("variables", ())
    declared = {
        str(row["name"]).strip(): row for row in state_rows
        if isinstance(row, Mapping) and row.get("name")
    }
    for index, row in enumerate(sync_rows):
        if _typed_sync_recipient_scope(row, declared) is not None:
            continue
        owner = row.get("source_requirement_id")
        if owner not in eligible:
            # A descriptive worksheet row that cannot be compiled as an
            # authorized packet needs a *real* owner. Dropping it would
            # certify a false network implementation without any source work.
            raise ValueError(
                "SOURCE_NETWORK_SYNC_REQUIREMENT_OWNER_UNVERIFIED: "
                + f"authority_and_network.synchronization[{index}]"
            )
        if "COMMON" not in source_jobs:
            source_jobs["COMMON"] = _registered_source_job(context, COMMON_LEAF)
        if not source_jobs["COMMON"]:
            raise ValueError(
                "SOURCE_NETWORK_SYNC_PRODUCER_BACKEND_UNAVAILABLE: "
                + f"authority_and_network.synchronization[{index}]"
            )
        work.append(SourcePlatformRecord(
            f"authority_and_network.synchronization[{index}]",
            owner, "COMMON", row,
        ))
    return tuple(work)


def fully_routed_source_platform_refs(plan, work) -> frozenset[str]:
    """Exclude a concern from Typed IR only when every row has a producer."""
    from .authored_content_contract import materialized_data_resource_indices

    rows = active_concern_records(plan.structured_sections, "resources_and_ui")
    routed = {row.record_ref for row in work}
    proven = materialized_data_resource_indices(
        rows.get("data_resources", []),
        plan.content_design if isinstance(plan.content_design, Mapping) else {},
    )
    routed.update(f"resources_and_ui.data_resources[{i}]" for i in proven)
    candidates = {row.concern_ref for row in work
                  if row.concern_ref.startswith("resources_and_ui.")}
    if rows.get("data_resources") and proven:
        candidates.add("resources_and_ui.data_resources")
    fully_routed = {
        ref for ref in candidates
        if all(f"{ref}[{index}]" in routed
               for index in range(len(rows[ref.partition(".")[2]])))
    }

    # A whole synchronization concern may be externally owned only when
    # every row has an actual source-job owner. Mixed packet/source concerns
    # still need the typed network module for their explicitly authorized
    # fields; the independently bound source rows remain separate jobs.
    sync_rows = active_concern_records(
        plan.structured_sections, "authority_and_network",
    ).get("synchronization", ())
    sync_ref = "authority_and_network.synchronization"
    if sync_rows and all(
        f"{sync_ref}[{index}]" in routed
        for index in range(len(sync_rows))
    ):
        fully_routed.add(sync_ref)
    return frozenset(fully_routed)


def bind_source_platform_records(bindings: dict, records) -> None:
    if records:
        bindings[RECORD_BINDING] = json.dumps(
            [row.binding() for row in records], ensure_ascii=False, separators=(",", ":"),
        )


def validate_source_platform_jobs(records, jobs) -> None:
    """Require the same complete records on the exact jobs sent to construction."""
    from .task_template_catalog import canonical_specification_input

    remaining = {row.record_ref: row for row in records}
    for job in jobs:
        spec = canonical_specification_input(job.canonical_leaf, job.deterministic_inputs["_canonical_inputs"])
        bindings = spec["bindings"]
        owners = (json.loads(bindings.get("source_presentation_requirements_json", "[]"))
                  if spec["side"] == "CLIENT" else (bindings.get("parent_requirement_id"),))
        for item in json.loads(bindings.get(RECORD_BINDING, "[]")):
            row = remaining.pop(item["record_ref"], None)
            if (
                row is None or item != row.binding() or spec["side"] != row.side
                or job.canonical_leaf != (COMMON_LEAF if row.side == "COMMON" else PRESENTATION_LEAF)
                or row.requirement_id not in owners
            ):
                raise ValueError(f"SOURCE_PLATFORM_JOB_BINDING_MISMATCH: {item['record_ref']}")
    if remaining:
        raise ValueError(f"SOURCE_PLATFORM_JOB_MISSING: {sorted(remaining)}")
