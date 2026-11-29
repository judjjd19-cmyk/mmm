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


def partition_spans(record, partition):
    """Validate semantic cuts without rewriting the approved record."""
    from .source_platform_member_units import _atomic_source_spans, _top_level_clause_boundaries

    original = _atomic_source_spans(record)
    if "spans" not in partition:
        return original
    saved = partition["spans"]
    purpose = str(record.get("purpose") or "")
    required_ends = {end for _, end in original}
    allowed_ends = required_ends | set(_top_level_clause_boundaries(purpose, separators=","))
    if "source_value" in record or not isinstance(saved, list) or not 1 <= len(saved) <= 32:
        raise ValueError("SOURCE_PLATFORM_PARTITION_INVALID")
    spans = []
    cursor = 0
    for row in saved:
        if (not isinstance(row, list) or len(row) != 2
                or any(type(value) is not int for value in row)
                or row[0] != cursor or row[1] not in allowed_ends or row[1] <= cursor
                or not purpose[cursor:row[1]].strip(" ,;\n\r\t")):
            raise ValueError("SOURCE_PLATFORM_PARTITION_INVALID")
        spans.append(tuple(row))
        cursor = row[1]
    if not required_ends <= {end for _, end in spans}:
        raise ValueError("SOURCE_PLATFORM_PARTITION_INVALID")
    return tuple(spans)


def validate_partition(record, partition):
    if (not isinstance(partition, Mapping)
            or not {"record_sha256", "routes"} <= set(partition)
            or set(partition) - {"record_sha256", "routes", "read_bindings", "spans"}
            or partition["record_sha256"] != record_digest(record)
            or not isinstance(partition["routes"], list)
            or len(partition["routes"]) != len(partition_spans(record, partition))
            or any(not isinstance(route, str) or route not in _ROUTES
                   for route in partition["routes"])):
        raise ValueError("SOURCE_PLATFORM_PARTITION_INVALID")
    if "read_bindings" in partition:
        from .source_cross_side_reads import validate_read_bindings
        validate_read_bindings(record, partition)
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
    """Assign each independent work unit without changing the original source."""
    from .source_platform_member_units import _atomic_source_spans, _top_level_clause_boundaries
    from .fixed_template_generation import generate_fixed_template_value, _validate_native_arguments

    prior = prior or {}
    if not isinstance(prior, Mapping):
        raise ValueError("SOURCE_PLATFORM_PARTITION_MANIFEST_INVALID")
    result = {}
    features = {row["requirement_id"]: row for row in plan.request_scope.get("requirements", ())}
    has_author = callable(getattr(router, "generate_text", None)) or callable(
        getattr(router, "generate_tool_decision", None))
    for ref, record in asset_records(plan).items():
        saved = prior.get(ref)
        if isinstance(saved, Mapping) and saved.get("record_sha256") == record_digest(record):
            saved = validate_partition(record, saved)
        else:
            saved = None
        if "source_value" in record:
            result[ref] = saved or {"record_sha256": record_digest(record), "routes": ["COMMON"]}
            continue
        if not has_author or (saved is not None and "spans" in saved):
            if saved is not None:
                result[ref] = saved
            continue

        spans = _atomic_source_spans(record)
        purpose = str(record.get("purpose") or "")
        boundaries = _top_level_clause_boundaries(purpose, separators=",")
        saved_routes = saved["routes"] if saved is not None else None
        cuts = [
            [point for point in boundaries if start < point < end]
            if saved_routes is None or saved_routes[i] == "COMMON" else []
            for i, (start, end) in enumerate(spans)
        ]
        if saved_routes is not None and not any(cuts):
            result[ref] = saved
            continue

        feature = features[record["source_requirement_id"]]
        task = {"record_ref": ref, "original_record": record,
                "original_requirement": feature.get("statement"),
                "original_source_span": feature.get("source_span")}
        routes, selected_spans, remapped_reads = [], [], {}
        for offset in range(0, len(spans), 4):
            properties, clauses = {}, []
            side = {"type": "string", "enum": list(_ROUTES)}
            for index, (start, end) in enumerate(spans[offset:offset + 4], offset):
                key = "part" + str(index)
                if saved_routes is not None and not cuts[index]:
                    continue
                clause = {"key": key, "start": start, "end": end,
                          "source_text": purpose[start:end]}
                properties[key] = side
                if cuts[index]:
                    clause["allowed_ends"] = [*cuts[index], end]
                    route = side if saved_routes is None else {"const": saved_routes[index]}
                    properties[key] = {
                        "type": "array", "minItems": 1,
                        "maxItems": min(len(cuts[index]) + 1, 33 - len(spans)),
                        "items": {"type": "object", "properties": {
                            "end": {"type": "integer", "enum": clause["allowed_ends"]},
                            "side": route},
                            "required": ["end", "side"], "additionalProperties": False},
                    }
                clauses.append(clause)
            response = {}
            if properties:
                schema = {"type": "object", "properties": properties,
                          "required": list(properties), "additionalProperties": False}
                if budget is not None:
                    budget.consume("source_platform.asset_execution_side")
                response = generate_fixed_template_value(router, "planner", (
                    {"role": "system", "content": (
                        "Assign the execution side of each work unit. COMMON owns authoritative "
                        "state, data and gameplay operations. CLIENT owns input and presentation. "
                        "Use COMMON_CLIENT when an indivisible unit needs both complementary sides. "
                        "When allowed_ends are offered, return ordered end and side pairs. Split "
                        "independent deliverables, such as a data definition and a world update. "
                        "Keep one output's inputs, lists and predicates together. The first unit "
                        "starts at start and each next unit starts at the preceding end. The last "
                        "end must equal the clause end. Preserve all text and existing recipient authority."
                    )},
                    {"role": "user", "content": json.dumps({
                        **task, "clauses": clauses}, ensure_ascii=False, separators=(",", ":"))},
                ), response_schema=schema, enable_tools=False)
                response = _validate_native_arguments(response, schema)
            for index, (start, end) in enumerate(spans[offset:offset + 4], offset):
                key = "part" + str(index)
                if key in response:
                    decision = response[key]
                else:
                    decision = saved_routes[index]
                if saved_routes is not None and saved_routes[index] == "COMMON_CLIENT":
                    remapped_reads[str(index)] = str(len(routes))
                units = decision if cuts[index] else [{"end": end, "side": decision}]
                for unit in units:
                    if unit["end"] <= start:
                        raise ValueError("SOURCE_PLATFORM_PARTITION_DECISION_INVALID: " + ref)
                    selected_spans.append([start, unit["end"]])
                    routes.append(unit["side"])
                    start = unit["end"]
                if start != end:
                    raise ValueError("SOURCE_PLATFORM_PARTITION_DECISION_INVALID: " + ref)
        partition = {"record_sha256": record_digest(record), "routes": routes}
        if any(cuts):
            partition["spans"] = selected_spans
        if saved is not None and "read_bindings" in saved:
            reads = saved["read_bindings"]
            partition["read_bindings"] = {
                "catalogue_sha256": reads["catalogue_sha256"],
                "atoms": {remapped_reads[index]: row for index, row in reads["atoms"].items()},
            }
        result[ref] = validate_partition(record, partition)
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
