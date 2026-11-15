"""Host-owned work decomposition for small-model incremental Java authoring.

Use the existing source-feature dependency graph and exact indexed callback
signatures instead of repeatedly asking the model to invent event registration.
This module does NOT claim that registration alone implements gameplay effects.
"""
from __future__ import annotations

from copy import deepcopy


def _has_inspected_platform_inventory(symbols):
    """Distinguish actual Minecraft/Fabric bytecode symbols from test stubs.

    A model-created or isolated Java class name is not an authoritative API
    inventory from which to infer original event/source ownership.
    """
    return any(
        (str(key).startswith("net.minecraft.")
         or str(key).startswith("net.fabricmc.fabric.api."))
        and isinstance(value, dict)
        and value.get("provenance") != "construction_plan"
        for key, value in symbols.items()
    )


def build_incremental_work_graph(api, behaviors):
    """Derive per-behavior source duties without asking a coding model."""
    if not (callable(getattr(api, "callbacks", None))
            and hasattr(api, "symbols") and hasattr(api, "bindings")):
        return None  # Compiler-repair fixtures may supply a minimal API.
    from .feature_execution_route import select_feature_execution_route
    from .feature_source_work_graph import build_source_work_graph

    if not _has_inspected_platform_inventory(api.symbols):
        return None
    callbacks = api.callbacks()
    route = select_feature_execution_route(
        behaviors, api.bindings, api.symbols, callbacks,
    )
    return build_source_work_graph(
        behaviors,
        producer_obligations=route["producer_obligations"],
        inspected_hooks=callbacks,
        verified_behavior_ids=route["verified_behavior_ids"],
    )


def member_work_summary(graph, member):
    """Give the model only the missing responsibilities of this method."""
    from .feature_source_work_graph import member_source_work

    behavior = member.get("behavior") or {}
    behavior_id = str(behavior.get("behavior_id") or
                      behavior.get("parent_behavior_id") or "")
    if not behavior_id:
        return []
    role = ("register_callback" if member.get("registrar") else
            "implement_callback_effects" if member.get("event") else
            "implement_callback_effects")
    scoped = member_source_work(graph, behavior_id, member_role=role)
    return [
        {
            "task_id": row["task_id"],
            "kind": row["kind"],
            "name": row.get("name") or "",
            "depends_on": row.get("depends_on") or [],
            "required_action": (row.get("evidence") or {}).get("required_action") or "",
            "original_trigger": (row.get("evidence") or {}).get("original_occurrence_trigger") or "",
        }
        for row in scoped["source_tasks"]
        if row["kind"] not in {"target_compile", "runtime_playtest"}
    ]


def _unique_grounded_native_event(behavior, callbacks):
    """Only use explicit or independently recognized original occurrences.

    A single arbitrary callback is not evidence that it observes the request.
    Unknown occurrences continue to the author/source-site path unchanged.
    """
    from .source_occurrence_integrity import occurrence_family
    from .source_owned_hook import _event_candidates_for_occurrence

    explicit = str(behavior.get("event_binding") or "")
    if not explicit and occurrence_family(behavior) is None:
        return None
    if explicit:
        matched = [event for event in callbacks if event.get("event_id") == explicit]
        if not matched:
            raise ValueError("JAVA_GROUNDED_EVENT_NOT_IN_INSPECTED_ABI: " + explicit)
        relevant = _event_candidates_for_occurrence(behavior, matched)
    else:
        relevant = _event_candidates_for_occurrence(behavior, callbacks)
    return deepcopy(relevant[0]) if len(relevant) == 1 else None


def seed_unambiguous_native_registrations(builder):
    """Install a known Fabric registration, leaving ONLY its effects to the AI.

    This is deliberately not a general fallback to a tick/player-join event.
    It cannot replace missing original custom occurrence source.
    """
    from .first_pass_java_declarations import callback_parameter_metadata
    from .incremental_java_model import method_metadata

    if getattr(builder.api, "source_platform_records", ()):
        return False  # These records also require authored producer work.
    callbacks = builder.api.callbacks()
    installed = False
    for registrar in tuple(builder.program["members"]):
        if not registrar.get("registrar") or registrar.get("body"):
            continue  # A pre-seeded UI listener already owns this slot.
        event = _unique_grounded_native_event(registrar.get("behavior") or {}, callbacks)
        if event is None:
            continue
        metadata = method_metadata(
            event["return_type"], callback_parameter_metadata(event),
        )
        metadata["throws"] = event.get("throws", [])
        metadata["type_parameters"] = ", ".join(event.get("type_parameters", []))
        listener = builder.new_method(
            owner=registrar["owner"],
            purpose="Implement the original trigger conditions and gameplay effects in this verified callback.",
            behavior=deepcopy(registrar["behavior"]),
            metadata=metadata, reuse=False,
        )
        listener["event"] = event
        node = {
            "id": builder.allocate("n"), "op": "register",
            "event_owner": event["event_owner"],
            "event_field": event["event_field"],
            "handler": listener["name"],
        }
        registrar.setdefault("body", []).append(node)
        builder.history[node["id"]] = node
        # The host has completed the *registration* work, not the listener.
        # The listener is still pending and must implement the effect.
        registrar["implementation_status"] = "complete"
        builder.pending.remove(registrar)
        installed = True
    return installed


def host_member_route_for_missing_producers(
    behaviors, runtime_bindings, symbols, callbacks, *,
    source_platform_records=(),
):
    """Route real dependent source work to the existing multi-unit compiler.

    The runtime API inventory must come from inspected symbols. A missing
    source-site event or observer is never replaced by a fabricated scalar or
    an unrelated player-join/tick hook. This selects an *authoring* mechanism,
    not an implementation success status.
    """
    from .feature_source_work_graph import build_source_work_graph

    if not symbols or not _has_inspected_platform_inventory(symbols):
        if not source_platform_records:
            return None
        # Missing API inventory cannot certify that the feature is unsupported.
        # Source-owned records are independent obligations, even if the model
        # has not yet materialized a callable owner or observer.
        return build_source_work_graph(
            behaviors, producer_obligations=[], inspected_hooks=callbacks,
            verified_behavior_ids=[],
        )
    from .feature_execution_route import select_feature_execution_route

    route = select_feature_execution_route(
        behaviors, runtime_bindings, symbols, callbacks,
    )
    graph = build_source_work_graph(
        behaviors,
        producer_obligations=route["producer_obligations"],
        inspected_hooks=callbacks,
        verified_behavior_ids=route["verified_behavior_ids"],
    )
    kinds = {"custom_event_source", "runtime_producer", "runtime_mutation"}
    return graph if (source_platform_records or any(
        row["kind"] in kinds for row in graph["tasks"]
    )) else None


def native_mutation_receipts_required(direct_feature, behaviors, symbols):
    """Require source proof for native writes routed to host-owned units.

    The proof uses exact inspected native signatures plus the generated
    applyBehavior method, not an LLM-declared success. Existing non-direct
    routes always require it. Direct source routes require it whenever their
    inspected target inventory makes the host-member implementation available.
    """
    has_writes = any(row.get("runtime_state_writes") for row in behaviors)
    return bool(has_writes and (
        not direct_feature or _has_inspected_platform_inventory(symbols or {})
    ))


def build_host_member_source_graph(
    behaviors, runtime_bindings, symbols, callbacks, *, source_platform_records=(),
):
    """Recover the exact host-owned authoring route on resume."""
    if not symbols or not _has_inspected_platform_inventory(symbols):
        if not source_platform_records:
            return None
        from .feature_source_work_graph import build_source_work_graph
        return build_source_work_graph(
            behaviors, producer_obligations=[], inspected_hooks=callbacks,
            verified_behavior_ids=[],
        )
    from .feature_execution_route import select_feature_execution_route
    from .feature_source_work_graph import build_source_work_graph

    route = select_feature_execution_route(
        behaviors, runtime_bindings, symbols, callbacks,
    )
    return build_source_work_graph(
        behaviors, producer_obligations=route["producer_obligations"],
        inspected_hooks=callbacks,
        verified_behavior_ids=route["verified_behavior_ids"],
    )
