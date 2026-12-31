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
_CODE_ROUTES = {"COMMON": ("COMMON",), "CLIENT": ("CLIENT",),
                "COMMON_CLIENT": ("COMMON", "CLIENT")}
# A real resource obligation is not a Java implementation side. Preserve it
# (and uncertainty) explicitly instead of pretending the other clauses cover it.
_ROUTES = {**_CODE_ROUTES, "INDEPENDENT_ASSET": (), "UNRESOLVED": ()}
_AUTHORITY_VERSION = "source-asset-execution-routes-v3"
_SOURCE_GUARDS = frozenset({"source_clear", "source_requires_asset", "media_unreviewed",
                            "not_code_owned", "immutable_value"})


def partition_is_code_owned(partition):
    return bool(partition.get("routes")) and all(
        route in _CODE_ROUTES for route in partition["routes"])


def _explicit_independent_asset(record):
    # Existing canonical standalone artifact types retain their own producer
    # authority. This is not a classifier for arbitrary model-authored names.
    from .source_presentation_kinds import normalized_kind
    return normalized_kind(record) in {
        "texture", "image", "model", "sound", "animation", "resource_pack",
        "sprite", "icon", "audio", "recipe", "tag",
    }


def record_digest(record):
    return hashlib.sha256(json.dumps(
        record, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False).encode("utf-8")).hexdigest()


def _authority_context(plan):
    from .planner_checkpoint import _media_identity
    try:
        media = _media_identity(getattr(plan, "media_paths", ()))
    except (OSError, ValueError) as exc:
        raise ValueError("SOURCE_PLATFORM_PARTITION_MEDIA_IDENTITY_REQUIRED") from exc
    return {"contract": _AUTHORITY_VERSION,
            "request_sha256": hashlib.sha256(plan.requested_prompt.encode("utf-8")).hexdigest(),
            "media": media}


def _source_authority(context, feature, record):
    return record_digest({"context": context, "requirement_id": feature["requirement_id"],
                          "statement": feature.get("statement"), "source_span": feature.get("source_span"),
                          "record_sha256": record_digest(record)})


def validate_partition(record, partition):
    from .source_platform_member_units import _atomic_source_spans
    if (not isinstance(partition, Mapping)
            or not {"record_sha256", "routes"} <= set(partition)
            or set(partition) - {"record_sha256", "routes", "read_bindings",
                                 "source_authority_sha256", "source_asset_guard"}
            or partition["record_sha256"] != record_digest(record)
            or not isinstance(partition["routes"], list)
            or len(partition["routes"]) != len(_atomic_source_spans(record))
            or any(not isinstance(route, str) or route not in _ROUTES
                   for route in partition["routes"])):
        raise ValueError("SOURCE_PLATFORM_PARTITION_INVALID")
    code_owned = partition_is_code_owned(partition)
    authority = partition.get("source_authority_sha256")
    guard = partition.get("source_asset_guard")
    if authority is not None or guard is not None:
        if (not isinstance(authority, str) or len(authority) != 64
                or any(ch not in "0123456789abcdef" for ch in authority)
                or not isinstance(guard, str) or guard not in _SOURCE_GUARDS
                or (code_owned and guard not in {"source_clear", "immutable_value"})):
            raise ValueError("SOURCE_PLATFORM_PARTITION_SOURCE_AUTHORITY_INVALID")
    elif code_owned and "source_value" not in record:
        # Legacy known-side records existed before the authority proof. An
        # arbitrary previously unrecognized type has no such legacy contract.
        from .source_platform_work import _source_side
        if _source_side("assets", record) is None:
            raise ValueError("SOURCE_PLATFORM_PARTITION_SOURCE_AUTHORITY_REQUIRED")
    if _explicit_independent_asset(record) and "source_value" not in record and code_owned:
        raise ValueError("SOURCE_PLATFORM_INDEPENDENT_ASSET_CANNOT_BE_CODE_OWNED")
    if "read_bindings" in partition:
        if not code_owned:
            raise ValueError("SOURCE_PLATFORM_UNRESOLVED_PARTITION_READ_BINDING")
        from .source_cross_side_reads import validate_read_bindings
        validate_read_bindings(record, partition)
    from .source_presentation_kinds import is_hud_record
    if code_owned and is_hud_record(record) and "CLIENT" not in partition_sides(partition):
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
    if not partition_is_code_owned(plan):
        raise ValueError("SOURCE_PLATFORM_UNRESOLVED_PARTITION_CANNOT_EXECUTE")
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
    from .source_platform_work import _source_feature_ids
    eligible = _source_feature_ids(plan)
    rows = active_concern_records(plan.structured_sections, "resources_and_ui").get("assets", ())
    # Candidate eligibility is owned by a verified original source span, not
    # a model-invented kind string. The constrained per-clause decision below
    # determines code ownership and preserves independent artifacts/unresolved.
    return {f"resources_and_ui.assets[{i}]": row for i, row in enumerate(rows)
            if row.get("source_requirement_id") in eligible}


def validate_asset_partitions(plan, partitions):
    if not isinstance(partitions, Mapping):
        raise ValueError("SOURCE_PLATFORM_PARTITION_MANIFEST_INVALID")
    assets = asset_records(plan)
    features = {row["requirement_id"]: row for row in plan.request_scope.get("requirements", ())}
    authority_context = None
    for ref, partition in partitions.items():
        if ref not in assets:
            raise ValueError("SOURCE_PLATFORM_PARTITION_RECORD_MISSING: " + ref)
        record = assets[ref]
        validate_partition(record, partition)
        if partition.get("source_authority_sha256") is not None:
            if authority_context is None:
                authority_context = _authority_context(plan)
            expected = _source_authority(authority_context, features[record["source_requirement_id"]], record)
            if partition["source_authority_sha256"] != expected:
                raise ValueError("SOURCE_PLATFORM_PARTITION_SOURCE_AUTHORITY_DRIFT: " + ref)
    return dict(partitions)


def author_asset_partitions(router, plan, *, prior=None, budget=None, checkpoint=None):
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
    authority_context = _authority_context(plan) if assets else {}
    source_intents = {}
    from .source_platform_work import _source_side
    for ref, record in assets.items():
        digest = record_digest(record)
        feature = features[record["source_requirement_id"]]
        authority = _source_authority(authority_context, feature, record)
        stage = _AUTHORITY_VERSION + ":" + ref
        inputs = {"source_authority_sha256": authority}
        saved = prior.get(ref)
        def current(saved):
            return (isinstance(saved, Mapping) and saved.get("record_sha256") == digest
                    and saved.get("source_authority_sha256") == authority)
        if not current(saved):
            # Old known-side offline plans may still be inspected, but real
            # production must re-author old routes under the new authority.
            if (not has_author and isinstance(saved, Mapping) and saved.get("record_sha256") == digest
                    and saved.get("source_authority_sha256") is None
                    and _source_side("assets", record) is not None):
                result[ref] = validate_partition(record, saved)
                continue
            saved = (checkpoint.load_request_design_stage(feature, (), stage, inputs)
                     if checkpoint is not None else None)
        if current(saved):
            result[ref] = validate_partition(record, saved)
            continue
        def receipt(routes, guard):
            return validate_partition(record, {"record_sha256": digest, "routes": routes,
                "source_authority_sha256": authority, "source_asset_guard": guard})
        spans = _atomic_source_spans(record)
        purpose = str(record.get("purpose") or "")
        if "source_value" in record:
            result[ref] = receipt(["COMMON"], "immutable_value")
            continue
        if _explicit_independent_asset(record):
            result[ref] = receipt(["INDEPENDENT_ASSET"] * len(spans), "not_code_owned")
            continue
        # Legacy offline callers cannot invent a new semantic route. Preserve
        # their old deterministic known-side fallback; unknown rows stay pending.
        if not has_author:
            stale = prior.get(ref)
            if isinstance(stale, Mapping) and stale.get("source_authority_sha256") is not None:
                # Offline recovery cannot reinterpret a stale admitted route
                # as the legacy default. It must remain unresolved.
                result[ref] = receipt(["UNRESOLVED"] * len(spans), "not_code_owned")
            continue
        if not purpose.strip():
            result[ref] = receipt(["UNRESOLVED"] * len(spans), "not_code_owned")
            continue
        task = {"record_ref": ref, "original_record": record,
                "original_requirement": feature.get("statement"),
                "original_source_span": feature.get("source_span"),
                "complete_original_request": plan.requested_prompt,
                "has_reference_media": bool(getattr(plan, "media_paths", ()))}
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
                    "Assign the executable ownership of each exact existing clause using its full original "
                    "user request, verified feature excerpt and record purpose. COMMON owns authoritative "
                    "state, registry, data and gameplay code. CLIENT owns functional client screens, "
                    "input and presentation code. COMMON_CLIENT is required for an indivisible code clause "
                    "needing BOTH a common producer and client consumer; they will be separate jobs. "
                    "INDEPENDENT_ASSET is required if any part of this clause needs its own concrete resource "
                    "output, such as custom art, sound, model, texture, resource pack, or standalone native "
                    "data file. Java glue, default references and content identity do not produce those assets. "
                    "If no exact executable responsibility can be established or the source is ambiguous, "
                    "choose UNRESOLVED, not a guessed code side. A free-form record kind is context, not a "
                    "route. Never remove or waive any clause, or invent data, transport or permissions."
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
        if (all(route in _CODE_ROUTES for route in routes) and is_hud_record(record)
                and not any("CLIENT" in _ROUTES[r] for r in routes)):
            # A HUD cannot be implemented solely in common code. Preserve
            # every selected common responsibility and add its mandatory
            # client counterpart rather than deleting a source clause.
            routes = ["COMMON_CLIENT" for _ in routes]
        guard = "not_code_owned"
        if all(route in _CODE_ROUTES for route in routes):
            owner = record["source_requirement_id"]
            if owner not in source_intents:
                # Independently adjudicate the ORIGINAL source, with no model
                # asset row or prior route in this request. A code route cannot
                # erase an explicit independent resource demanded by the source.
                from .asset_requirement_semantics import _source_requires_independent_asset_producer
                intent_stage = "source_independent_asset_intent_v1"
                intent_inputs = {"context": authority_context}
                prior_intent = (checkpoint.load_request_design_stage(feature, (), intent_stage, intent_inputs)
                                if checkpoint is not None else None)
                if type(prior_intent) is bool:
                    source_intents[owner] = prior_intent
                else:
                    if budget is not None:
                        budget.consume("source_platform.independent_asset_source_intent")
                    source_intents[owner] = _source_requires_independent_asset_producer(
                        router, feature["source_span"]["text"], plan.requested_prompt)
                    if checkpoint is not None:
                        checkpoint.save_request_design_stage(feature, (), intent_stage, intent_inputs, source_intents[owner])
            if source_intents[owner]:
                routes = ["UNRESOLVED"] * len(routes)
                guard = "source_requires_asset"
            elif authority_context["media"] and _source_side("assets", record) is None:
                # The source-only decision did not inspect referenced media.
                # Ambiguous new compound assets cannot waive that evidence.
                routes = ["UNRESOLVED"] * len(routes)
                guard = "media_unreviewed"
            else:
                guard = "source_clear"
        result[ref] = receipt(routes, guard)
        if checkpoint is not None:
            checkpoint.save_request_design_stage(feature, (), stage, inputs, result[ref])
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
