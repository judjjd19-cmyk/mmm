"""Source-span based execution ownership for code-owned asset obligations.

The record's kind is not an execution-side contract. Each existing source
clause gets an explicit closed routing decision, bound to the original record
bytes. A genuinely cross-side clause has two complementary responsibilities,
never two copies of the complete feature or permission to broadcast state.
"""
from __future__ import annotations

from collections.abc import Mapping
import hashlib
import json

PARTITION_KEY = "_source_platform_asset_partitions"
_ROUTES = {"COMMON": ("COMMON",), "CLIENT": ("CLIENT",),
           "COMMON_CLIENT": ("COMMON", "CLIENT")}


def record_digest(record):
    return hashlib.sha256(json.dumps(
        record, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False).encode("utf-8")).hexdigest()


def validate_partition(record, partition):
    from .source_platform_member_units import _atomic_source_spans
    if (not isinstance(partition, Mapping)
            or not {"record_sha256", "routes"} <= set(partition)
            or set(partition) - {"record_sha256", "routes", "read_bindings"}
            or partition["record_sha256"] != record_digest(record)
            or not isinstance(partition["routes"], list)
            or len(partition["routes"]) != len(_atomic_source_spans(record))
            or any(not isinstance(route, str) or route not in _ROUTES
                   for route in partition["routes"])):
        raise ValueError("SOURCE_PLATFORM_PARTITION_INVALID")
    if "read_bindings" in partition:
        from .source_cross_side_reads import validate_read_bindings
        validate_read_bindings(record, partition)
    from .source_presentation_kinds import is_hud_record
    if is_hud_record(record) and "CLIENT" not in partition_sides(partition):
        raise ValueError("SOURCE_HUD_CLIENT_PARTITION_REQUIRED")
    if "source_value" in record and partition["routes"] != ["COMMON"]:
        raise ValueError("SOURCE_PLATFORM_IMMUTABLE_DATA_SIDE_INVALID")
    return partition


def partition_sides(partition):
    return tuple(side for side in ("COMMON", "CLIENT")
                 if any(side in _ROUTES[route] for route in partition["routes"]))


def assigned_part_indices(record, partition, *, side):
    if not isinstance(partition, Mapping) or partition.get("side") != str(side).upper():
        raise ValueError("SOURCE_PLATFORM_PARTITION_SIDE_MISMATCH")
    plan = {key: value for key, value in partition.items() if key != "side"}
    validate_partition(record, plan)
    assigned = tuple(index for index, route in enumerate(plan["routes"])
                     if str(side).upper() in _ROUTES[route])
    if not assigned:
        raise ValueError("SOURCE_PLATFORM_PARTITION_EMPTY_SIDE")
    return assigned


def scoped_responsibility(text, route, side):
    if side not in _ROUTES[route]:
        raise ValueError("SOURCE_PLATFORM_PARTITION_SIDE_MISMATCH")
    scope = ("Implement the authoritative/common producer, state and data connections. "
             "Do not implement client screens, rendering or client-only APIs."
             if side == "COMMON" else
             "Implement only the client presentation/input or client-observable data connection. "
             "Use materialized producers and authorized client snapshots; do not perform server mutations "
             "or invent network recipients.")
    if route == "COMMON_CLIENT":
        scope += " The complementary execution-side obligation is independently owned."
    return text + "\nEXECUTION SIDE: " + side + ". " + scope


def asset_records(plan):
    from .authored_structured_design import active_concern_records
    from .source_platform_work import _source_feature_ids, _source_side
    eligible = _source_feature_ids(plan)
    rows = active_concern_records(plan.structured_sections, "resources_and_ui").get("assets", ())
    return {f"resources_and_ui.assets[{i}]": row for i, row in enumerate(rows)
            if row.get("source_requirement_id") in eligible
            and _source_side("assets", row) is not None}


def validate_asset_partitions(plan, partitions):
    if not isinstance(partitions, Mapping):
        raise ValueError("SOURCE_PLATFORM_PARTITION_MANIFEST_INVALID")
    assets = asset_records(plan)
    for ref, partition in partitions.items():
        if ref not in assets:
            raise ValueError("SOURCE_PLATFORM_PARTITION_RECORD_MISSING: " + ref)
        validate_partition(assets[ref], partition)
    return dict(partitions)


def author_asset_partitions(router, plan, *, prior=None, budget=None):
    """Plan generic execution ownership from exact approved record clauses.

    The host supplies all source spans, exact record identity and closed choices.
    The model cannot add or remove clauses, declare a new state, choose an
    arbitrary recipient or alter the original worksheet record. Saved valid
    decisions replay without inference; a changed row is planned anew.
    """
    from .source_platform_member_units import _atomic_source_spans
    from .fixed_template_generation import generate_fixed_template_value
    assets = asset_records(plan)
    prior = prior or {}
    if not isinstance(prior, Mapping):
        raise ValueError("SOURCE_PLATFORM_PARTITION_MANIFEST_INVALID")
    result = {}
    features = {row["requirement_id"]: row for row in plan.request_scope.get("requirements", ())}
    has_author = callable(getattr(router, "generate_text", None)) or callable(
        getattr(router, "generate_tool_decision", None))
    for ref, record in assets.items():
        saved = prior.get(ref)
        if isinstance(saved, Mapping) and saved.get("record_sha256") == record_digest(record):
            result[ref] = validate_partition(record, saved)
            continue
        if "source_value" in record:
            result[ref] = {"record_sha256": record_digest(record), "routes": ["COMMON"]}
            continue
        # Legacy offline callers can inspect pre-existing plans without making
        # new semantic decisions. The production planner has a real router.
        if not has_author:
            continue
        spans = _atomic_source_spans(record)
        purpose = str(record.get("purpose") or "")
        feature = features[record["source_requirement_id"]]
        task = {"record_ref": ref, "original_record": record,
                "original_requirement": feature.get("statement"),
                "original_source_span": feature.get("source_span")}
        routes = []
        for offset in range(0, len(spans), 4):
            page = spans[offset:offset + 4]
            keys = ["part" + str(offset + i) for i in range(len(page))]
            schema = {"type": "object", "properties": {
                key: {"type": "string", "enum": list(_ROUTES)} for key in keys},
                "required": keys, "additionalProperties": False}
            if budget is not None:
                budget.consume("source_platform.asset_execution_side")
            response = generate_fixed_template_value(router, "planner", (
                {"role": "system", "content": (
                    "Assign the execution side of each existing source clause. COMMON owns authoritative "
                    "state, registry, data and gameplay operations. CLIENT owns client screens, rendering, "
                    "input and client presentation. COMMON_CLIENT is required when this indivisible clause "
                    "needs BOTH the common producer and client consumer; their responsibilities will be "
                    "separate jobs. A record kind is only context, not proof that every clause shares a "
                    "side. Do not remove any clause or choose new data, transport or recipient permissions."
                )},
                {"role": "user", "content": json.dumps({
                    **task, "clauses": [{"key": key, "start": start, "end": end,
                                         "source_text": purpose[start:end]}
                                        for key, (start, end) in zip(keys, page)]},
                    ensure_ascii=False, separators=(",", ":"))},
            ), response_schema=schema, enable_tools=False)
            if (not isinstance(response, Mapping) or set(response) != set(keys)
                    or any(response[key] not in _ROUTES for key in keys)):
                raise ValueError("SOURCE_PLATFORM_PARTITION_DECISION_INVALID: " + ref)
            routes.extend(response[key] for key in keys)
        from .source_presentation_kinds import is_hud_record
        if is_hud_record(record) and not any("CLIENT" in _ROUTES[r] for r in routes):
            # A HUD cannot be implemented solely in common code. Preserve
            # every selected common responsibility and add its mandatory
            # client counterpart rather than deleting a source clause.
            routes = ["COMMON_CLIENT" for _ in routes]
        result[ref] = validate_partition(record, {
            "record_sha256": record_digest(record), "routes": routes})
    return result

def source_partition_prompt_rows(records, *, side):
    """Give the author only its executable spans, not the other side's duties."""
    from .source_platform_member_units import source_platform_units
    result = []
    for row in records:
        if not row.get("source_partition"):
            result.append(row)
            continue
        units = source_platform_units([row], side=side)
        record = dict(row["record"])
        record["purpose"] = "\n".join(unit["source_platform_atomic"]["responsibility"]
                                         for unit in units)
        result.append({"record_ref": row["record_ref"], "record": record,
                       "source_partition": row["source_partition"],
                       "assigned_source_units": [unit["source_platform_atomic"] for unit in units]})
    return result
