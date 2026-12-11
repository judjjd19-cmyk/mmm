"""Assign existing read-only behaviors to their actual execution side.

The model decides an execution property of a source-bound obligation, never
new identifiers, events, resources or game mechanics. An independent client
view is not a server callback and must have an actual client construction job.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
import json

from .json_stream import canonical_json_hex_digest as _digest

KEY = "behavior_execution_owners"
COMMON = "COMMON"
CLIENT = "CLIENT_PRESENTATION"


def _semantic_identity(row):
    return _digest({key: row.get(key) for key in (
        "behavior_id", "requirement_id", "source_quote", "intent", "trigger", "effects")})


def _candidates(scope):
    anchored = {row["requirement_id"] for row in scope.get("requirements", ())
                if isinstance(row.get("source_span"), Mapping)}
    attached = {row.get("behavior_id")
                for row in scope.get("source_ui_behavior_plan", {}).values()}
    return {row["behavior_id"]: row for row in scope.get("behavior_requirements", ())
            if row.get("requirement_id") in anchored
            and row.get("source_status", "grounded") == "grounded"
            and row["behavior_id"] not in attached
            and not row.get("event_binding") and not row.get("source_site_ref")
            and not row.get("state_writes") and not row.get("runtime_state_writes")}


def _saved_side(row, decisions):
    saved = decisions.get(row["behavior_id"])
    if (isinstance(saved, Mapping) and saved.get("source_sha256") == _semantic_identity(row)
            and saved.get("side") in (COMMON, CLIENT)):
        return saved["side"]
    return None


def needs_behavior_side_authoring(authored):
    scope = authored.get("request_scope", {}) if isinstance(authored, Mapping) else {}
    decisions = scope.get(KEY, {})
    return any(_saved_side(row, decisions) is None for row in _candidates(scope).values())


def presentation_behavior_ids(scope):
    decisions = scope.get(KEY, {})
    return {bid for bid, row in _candidates(scope).items()
            if _saved_side(row, decisions) == CLIENT}


def author_behavior_execution_owners(router, plan, *, adapter):
    from .source_platform_work import _registered_source_job, _source_feature_ids, PRESENTATION_LEAF
    from .fixed_template_generation import generate_fixed_template_value

    scope = plan.request_scope
    candidates = _candidates(scope)
    eligible = _source_feature_ids(plan)
    previous = scope.get(KEY, {})
    decisions = {}
    can_author = (getattr(adapter, "version_context", None) is not None
                  and _registered_source_job(adapter.version_context, PRESENTATION_LEAF)
                  and (callable(getattr(router, "generate_text", None))
                       or callable(getattr(router, "generate_tool_decision", None))))
    pending = []
    for bid, row in candidates.items():
        side = _saved_side(row, previous)
        if side is not None:
            decisions[bid] = {"source_sha256": _semantic_identity(row), "side": side}
        elif can_author and row["requirement_id"] in eligible:
            pending.append(row)
        elif getattr(adapter, "version_context", None) is not None and not _registered_source_job(
                adapter.version_context, PRESENTATION_LEAF):
            decisions[bid] = {"source_sha256": _semantic_identity(row), "side": COMMON}
    for start in range(0, len(pending), 5):
        batch = pending[start:start+5]
        keys = ["b" + str(i) for i in range(len(batch))]
        schema = {"type": "object", "properties": {
            key: {"type": "string", "enum": [COMMON, CLIENT]} for key in keys},
            "required": keys, "additionalProperties": False}
        answer = generate_fixed_template_value(router, "planner", (
            {"role": "system", "content": (
                "Classify each existing behavior by its complete original activation and effects. "
                "CLIENT_PRESENTATION means independent client-only read/visual presentation, "
                "including in-world rendering, overlays or item presentation. It must not change "
                "authoritative gameplay, perform a server transaction, create a server resource, "
                "or merely be the client half of a server action. COMMON owns every authoritative "
                "operation, mixed behavior or uncertain case. A client view is a real client "
                "implementation obligation, not an invented server event. Preserve every behavior. "
                "Return only the execution-side choices for the supplied keys.")},
            {"role": "user", "content": json.dumps(dict(zip(keys, batch)), ensure_ascii=False)},
        ), response_schema=schema, enable_tools=False)
        # A malformed semantic choice cannot erase a behavior. Preserve the
        # existing common owner rather than introduce another generation gate.
        for key, row in zip(keys, batch):
            side = answer.get(key) if isinstance(answer, Mapping) else None
            decisions[row["behavior_id"]] = {
                "source_sha256": _semantic_identity(row),
                "side": side if side in (COMMON, CLIENT) else COMMON}
    if decisions == previous:
        return plan
    return replace(plan, request_scope={**scope, KEY: decisions})


def presentation_records(plan):
    from .source_platform_work import _source_feature_ids
    ids = presentation_behavior_ids(plan.request_scope)
    eligible = _source_feature_ids(plan)
    return [{"record_ref": "request_scope.behavior_requirements[" + str(index) + "]",
             "record": {"kind": "client_presentation",
                        "source_requirement_id": row["requirement_id"],
                        "purpose": row["effects"],
                        "source_behavior": dict(row)}}
            for index, row in enumerate(plan.request_scope.get("behavior_requirements", ()))
            if row["behavior_id"] in ids and row["requirement_id"] in eligible]


def snapshot_routes(sections, records, *, state_bindings=None):
    """Bind real state reads using the existing membership/public policy."""
    if not records:
        return {}
    from .source_cross_side_reads import _catalogue
    catalogue = _catalogue(sections, state_bindings=state_bindings)
    result = {}
    for item in records:
        ref, record = item["record_ref"], item["record"]
        behavior = record["source_behavior"]
        fields = {name: {"type": catalogue[name]["type"], "scope": catalogue[name]["owner"]}
                  for name in behavior.get("state_reads", ()) if name in catalogue}
        if not fields:
            continue
        recipient = behavior["behavior_id"]
        route_id = _digest({"record": record, "ref": ref, "fields": fields})
        result["behavior_view:" + route_id[:24]] = {
            "record_ref": ref, "record_sha256": _digest(record), "route_id": route_id,
            "requirement_id": record["source_requirement_id"], "fields": fields,
            "trigger_state": "", "trigger": "change", "common_recipients": [],
            "recipients": [{"recipient": recipient, "presentation_ref": ref,
                "presentation_sha256": _digest(record),
                "class_name": "MmmUiRecipient" + _digest({"recipient": recipient, "ref": ref})[:24],
                "getters": {name: "readUi_" + _digest({"route": route_id, "state": name})[:24]
                            for name in fields}}]}
    return result
