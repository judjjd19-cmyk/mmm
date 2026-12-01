"""Lower a gameplay trigger to an inspected hook, retaining its condition.

The hook supplies observable inputs; it need not be named after the gameplay
concept. A predicate and effects implement that concept separately. The host
retains the original trigger and never substitutes an arbitrary fallback event.
"""
from __future__ import annotations

import json


class HostEventBindingError(ValueError):
    def __init__(self, behavior, response):
        self.failed_response = json.dumps(response, ensure_ascii=False, default=str)
        super().__init__("JAVA_HOST_BEHAVIOR_EVENT_UNBOUND: "
                         + str(behavior.get("behavior_id"))
                         + "; trigger=" + str(behavior.get("trigger"))
                         + "; selection=" + self.failed_response)


_INSTRUCTION = (
    "Bind the original gameplay trigger to a verified Fabric execution hook or an actual host-owned successful-action event. "
    "The hook is an OBSERVATION POINT supplying typed inputs, not the complete "
    "gameplay condition. Do not require a Fabric event named after the gameplay "
    "concept: an alien encounter, spacecraft placement or a transaction is a "
    "domain condition, not a literal Fabric callback name. Prefer the specific "
    "interaction/entity/block event when its inputs allow checking that condition. "
    "For ongoing world conditions, a verified level/server tick may observe "
    "the condition; the host runs a separate boolean predicate before effects "
    "for every callback and separately compiles its result branches. Do not "
    "replace the original trigger with unconditional ticks or arbitrary interactions. "
    "Use UNBOUND only if no offered hook exposes inputs from which the original "
    "trigger can be implemented using verified APIs. Do not invent any event. "
    "Select only the requested identifier; no Java source."
)


def select_behavior_callback(router, behavior, candidates):
    by_event = {row["event_id"]: row for row in candidates}
    requested = str(behavior.get("event_binding") or "")
    if not requested and behavior.get("event_interface"):
        matches = [row["event_id"] for row in candidates
                   if row["event_interface"] == behavior["event_interface"]]
        if len(matches) == 1:
            requested = matches[0]
    if requested:
        if requested not in by_event:
            raise HostEventBindingError(behavior, {"event_binding": requested})
        return by_event[requested]

    context = {key: behavior.get(key) for key in (
        "behavior_id", "intent", "trigger", "effects", "state_reads", "state_writes")}
    # With exactly one inspected hook, there is no search or ranking problem.
    # Keep the established single-hook ABI (and one model decision) rather than
    # issuing a new global-index request that existing callers cannot fulfill.
    if len(by_event) == 1:
        only = next(iter(by_event))
        decision = _select(router, {**context, "verified_listeners": candidates},
                           "event_binding", [only], "select_verified_fabric_event")
        if decision.get("event_binding") != only:
            raise HostEventBindingError(behavior, decision)
        return by_event[only]

    # Select over the complete callable ABI, not an arbitrary holder group.
    ordered = sorted(by_event.values(), key=lambda row: row["event_id"])
    catalogue = [
        {"event_id": row["event_id"], "callback": row.get("method"),
         "inputs": row.get("parameters", ()), "result": row.get("return_type"),
         "listener": str(row.get("event_interface", "")).rsplit(".", 1)[-1],
         **({"completed_source_action": row.get("trigger"),
             "source_requirement_id": row.get("source_requirement_id"),
             "completed_effects": row.get("completed_effects")}
            if row.get("provenance") in {"host_source_ui_success", "host_behavior_success"} else {})}
        for row in ordered
    ]
    direct = _select(
        router, {**context, "verified_hook_index": catalogue},
        "event_binding", [row["event_id"] for row in ordered],
        "select_verified_fabric_event_index",
    )
    selected = direct.get("event_binding")
    if selected in by_event:
        return by_event[selected]
    if selected != "UNBOUND":
        raise HostEventBindingError(behavior, direct)

    # Reuse the alternative generation opportunity with the whole catalogue.
    # Do not narrow to unrelated lifecycle groups after an initial refusal.
    decision = _select(
        router, {**context, "verified_hook_index": catalogue,
                 "selection_task": (
                     "Identify the actual callable arguments needed by the original "
                     "occurrence and choose a callback that exposes them. A native "
                     "callback can report an interaction with a result, even when "
                     "its name differs from the domain action. If the action is "
                     "emitted by custom source, select its offered completed_source_action "
                     "only when that action is the original occurrence. If no offered "
                     "callback can observe it, return UNBOUND rather than a different occurrence."
                 )},
        "event_binding", [row["event_id"] for row in ordered],
        "select_verified_fabric_event_by_signature",
    )
    selected = decision.get("event_binding")
    if selected in by_event:
        return by_event[selected]
    raise HostEventBindingError(behavior, {
        "event_binding": selected,
        "inspected_callback_count": len(ordered),
        "source_occurrence_required": selected == "UNBOUND",
    })


def _select(router, payload, field, choices, action):
    return router.generate_structured_data(
        "coder", [{"role": "system", "content": _INSTRUCTION},
                  {"role": "user", "content": json.dumps(payload, ensure_ascii=False, default=str)}],
        data_name=action, parameters={"type": "object", "properties": {
            field: {"type": "string", "enum": ["UNBOUND", *choices]}},
            "required": [field], "additionalProperties": False})
