"""Assign source-owned worksheet records to registered construction jobs."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import json
import re

from .authored_structured_design import active_concern_records
from .registered_leaf_binding import is_registered_candidate_artifact, require_registered_leaf_binding
from .resolved_version_context import VersionContextError


COMMON_LEAF = "minecraft/event/callback"
PRESENTATION_LEAF = "minecraft/screen/registration"
RECORD_BINDING = "source_platform_records_json"


@dataclass(frozen=True)
class SourcePlatformRecord:
    record_ref: str
    requirement_id: str
    side: str
    record: dict
    partition: dict | None = None

    @property
    def concern_ref(self) -> str:
        return self.record_ref.partition("[")[0]

    def binding(self) -> dict:
        return {"record_ref": self.record_ref, "record": self.record,
                **({"source_partition": {**self.partition, "side": self.side}}
                   if self.partition is not None else {})}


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
    kind = re.sub(r"[^a-z0-9]+", "_", str(row.get("kind") or "").casefold()).strip("_")
    from .source_presentation_kinds import PRESENTATION_KINDS
    if kind in PRESENTATION_KINDS:
        return "CLIENT"
    if kind in {"registry", "data"} or kind.endswith("_registry"):
        return "COMMON"
    return None


_DATA_CONCERN = "resources_and_ui.data_resources"


def _omitted_data_refs(plan, rows):
    from .authoring_omissions import omitted_data_resource_refs

    omitted = frozenset(omitted_data_resource_refs(plan))
    active = {f"{_DATA_CONCERN}[{i}]" for i in range(len(rows.get("data_resources", ())))}
    if omitted - active:
        raise ValueError("SOURCE_PLATFORM_OMISSION_UNKNOWN: " + ", ".join(sorted(omitted - active)))
    return omitted


def source_platform_work(plan, adapter, *, deterministic_kinds=None) -> tuple[SourcePlatformRecord, ...]:
    rows = active_concern_records(plan.structured_sections, "resources_and_ui")
    omitted = _omitted_data_refs(plan, rows)
    context = getattr(adapter, "version_context", None)
    if context is None or not plan.request_scope.get("requirements"):
        return ()
    eligible = _source_feature_ids(plan)
    if not eligible:
        return ()
    from .authored_content_contract import materialized_data_resource_indices
    # Do not duplicate a source-hash-bound artifact that already owns this row.
    proven_data = materialized_data_resource_indices(
        rows.get("data_resources", []),
        plan.content_design if isinstance(plan.content_design, Mapping) else {},
    )
    if omitted & {f"{_DATA_CONCERN}[{i}]" for i in proven_data}:
        raise ValueError("SOURCE_PLATFORM_OMISSION_MATERIALIZED_CONFLICT")
    from .source_platform_partitions import (
        PARTITION_KEY, partition_is_code_owned, partition_sides, validate_asset_partitions,
    )
    partitions = validate_asset_partitions(
        plan, plan.content_design.get(PARTITION_KEY, {}))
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
        # A backend can supply registered objects without implementing the
        # worksheet's lookup, binding, or registry initialization contract.
        # Preserve each source-owned registry obligation even if typed IR
        # already creates those objects; the source job receives their actual
        # declarations and must connect rather than duplicate registration.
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
            record_ref = f"{ref}[{index}]"
            if record_ref in omitted:
                # This is explicitly NOT a source-platform producer. Do not
                # create a replacement generic job for a rejected resource.
                continue
            partition = partitions.get(record_ref)
            if owner not in eligible:
                continue
            if partition is not None:
                # A complete source-bound semantic decision supersedes the
                # legacy kind fallback. Any independent or unresolved atom
                # leaves the whole asset obligation pending for preflight.
                if not partition_is_code_owned(partition):
                    continue
            elif side is None:
                continue
            if concern == "data_resources":
                from .source_recipe_collection import runtime_conversion_record
                row = runtime_conversion_record(row, index, plan.content_design)
            sides = partition_sides(partition) if partition is not None else (side,)
            for assigned_side in sides:
                if assigned_side not in source_jobs:
                    leaf = COMMON_LEAF if assigned_side == "COMMON" else PRESENTATION_LEAF
                    source_jobs[assigned_side] = _registered_source_job(context, leaf)
            # A split record is one complete obligation. Never silently keep
            # just the common half when its independently required client
            # producer has no admitted backend (or the reverse).
            if all(source_jobs[assigned_side] for assigned_side in sides):
                work.extend(SourcePlatformRecord(
                    record_ref, owner, assigned_side, row, partition)
                    for assigned_side in sides)
            elif partition is not None:
                raise ValueError("SOURCE_PLATFORM_PARTITION_BACKEND_UNAVAILABLE: " + record_ref)
    from .source_behavior_presentation import presentation_records
    for item in presentation_records(plan):
        row = item["record"]
        if _registered_source_job(context, PRESENTATION_LEAF):
            work.append(SourcePlatformRecord(item["record_ref"],
                row["source_requirement_id"], "CLIENT", row))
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
    from .source_ui_delivery import plan_ui_delivery_contracts
    ui_deliveries = plan_ui_delivery_contracts(plan, minecraft_version=adapter.minecraft_version)
    for index, row in enumerate(sync_rows):
        delivery = ui_deliveries.get(f"authority_and_network.synchronization[{index}]")
        if delivery is not None:
            expected = {r["presentation_ref"] for r in delivery["recipients"]}
            actual = {r.record_ref for r in work if r.side == "CLIENT"
                      and r.requirement_id in eligible}
            if not expected <= actual or delivery["requirement_id"] not in eligible:
                raise ValueError("SOURCE_UI_DELIVERY_PRESENTATION_OWNER_REQUIRED: " + delivery["record_ref"])
        if delivery is not None and not delivery["common_recipients"] and not delivery.get("runtime_provider"):
            # Host transport owns the complete synchronization row. The
            # existing client presentation jobs own each named endpoint.
            continue
        if _typed_sync_recipient_scope(
                row, declared, state_bindings=plan.request_scope.get("behavior_state_bindings", {})) is not None:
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


def complete_source_record_refs(work) -> set[str]:
    """A concern is routed only if every required side of each row is present."""
    from .source_platform_partitions import partition_is_code_owned, partition_sides, validate_partition
    groups = {}
    for row in work:
        groups.setdefault(row.record_ref, []).append(row)
    complete = set()
    for ref, rows in groups.items():
        sides = [row.side for row in rows]
        first = rows[0]
        if len(set(sides)) != len(sides) or any(
                row.record != first.record or row.partition != first.partition
                or row.requirement_id != first.requirement_id for row in rows):
            raise ValueError("SOURCE_PLATFORM_PARTITION_OWNER_DRIFT: " + ref)
        if first.partition is None:
            if len(sides) != 1:
                raise ValueError("SOURCE_PLATFORM_UNPARTITIONED_DUPLICATE: " + ref)
            complete.add(ref)
            continue
        validate_partition(first.record, first.partition)
        if partition_is_code_owned(first.partition) and set(sides) == set(partition_sides(first.partition)):
            complete.add(ref)
    return complete


def fully_routed_source_platform_refs(plan, work) -> frozenset[str]:
    """Exclude a concern from Typed IR only when every row has a producer."""
    from .authored_content_contract import materialized_data_resource_indices

    rows = active_concern_records(plan.structured_sections, "resources_and_ui")
    routed = complete_source_record_refs(work)
    proven = materialized_data_resource_indices(
        rows.get("data_resources", []),
        plan.content_design if isinstance(plan.content_design, Mapping) else {},
    )
    routed.update(f"{_DATA_CONCERN}[{i}]" for i in proven)
    omitted = _omitted_data_refs(plan, rows)
    if routed & omitted:
        raise ValueError("SOURCE_PLATFORM_OMISSION_ROUTED_CONFLICT")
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


def unresolved_authoring_concern_refs(plan, work) -> frozenset[str]:
    """Gate exception, not coverage: all remaining source rows are accounted for.

    A concern with an exact verified omission cannot be fully implemented.
    Other rows still must have genuinely materialized resource receipts or
    complete source-platform producers before skipping redundant Typed IR.
    """
    from .authored_content_contract import materialized_data_resource_indices

    rows = active_concern_records(plan.structured_sections, "resources_and_ui")
    omitted = _omitted_data_refs(plan, rows)
    if not omitted:
        return frozenset()
    routed = complete_source_record_refs(work)
    proven = materialized_data_resource_indices(
        rows.get("data_resources", []),
        plan.content_design if isinstance(plan.content_design, Mapping) else {},
    )
    routed.update(f"{_DATA_CONCERN}[{i}]" for i in proven)
    if routed & omitted:
        raise ValueError("SOURCE_PLATFORM_OMISSION_ROUTED_CONFLICT")
    required = {f"{_DATA_CONCERN}[{i}]" for i in range(len(rows.get("data_resources", ())))}
    if required <= routed | omitted:
        return frozenset({_DATA_CONCERN})
    return frozenset()


def bind_source_platform_records(bindings: dict, records) -> None:
    if records:
        bindings[RECORD_BINDING] = json.dumps(
            [row.binding() for row in records], ensure_ascii=False, separators=(",", ":"),
        )


def validate_source_platform_jobs(records, jobs) -> None:
    """Require the same complete records on the exact jobs sent to construction."""
    from .task_template_catalog import canonical_specification_input

    rows = tuple(records)
    remaining = {(row.record_ref, row.side): row for row in rows}
    if len(remaining) != len(rows) or complete_source_record_refs(rows) != {row.record_ref for row in rows}:
        raise ValueError("SOURCE_PLATFORM_PARTITION_COVERAGE_INVALID")
    for job in jobs:
        spec = canonical_specification_input(job.canonical_leaf, job.deterministic_inputs["_canonical_inputs"])
        bindings = spec["bindings"]
        owners = (json.loads(bindings.get("source_presentation_requirements_json", "[]"))
                  if spec["side"] == "CLIENT" else
                  (json.loads(bindings.get("source_group_requirements_json") or "[]")
                   or [bindings.get("parent_requirement_id")]))
        for item in json.loads(bindings.get(RECORD_BINDING, "[]")):
            row = remaining.pop((item["record_ref"], spec["side"]), None)
            if (
                row is None or item != row.binding() or spec["side"] != row.side
                or job.canonical_leaf != (COMMON_LEAF if row.side == "COMMON" else PRESENTATION_LEAF)
                or row.requirement_id not in owners
            ):
                raise ValueError(f"SOURCE_PLATFORM_JOB_BINDING_MISMATCH: {item['record_ref']}")
    if remaining:
        raise ValueError(f"SOURCE_PLATFORM_JOB_MISSING: {sorted(remaining)}")
