"""Reconcile state identities across a behavior's canonical read/write dataflow.

A world-scoped write depending on a player-scoped read is not executable
through a single world callback unless the read is actually world-shared or
an explicit aggregation exists. This is NOT solved by changing the callback
to an unrelated player event or by globalizing all state.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace

from .structured_state_runtime import CALLBACK_STATE_REACHABLE_SCOPES


def _incompatible_edges(behaviors, variables):
    owners = {row["name"]: row["owner"] for row in variables
              if isinstance(row, dict) and row.get("name")}
    edges = {}
    for behavior in behaviors:
        if not isinstance(behavior, dict):
            continue
        writes = [name for name in behavior.get("state_writes") or ()
                  if owners.get(name) in {"world", "dimension"}]
        reads = [name for name in behavior.get("state_reads") or ()
                 if owners.get(name) == "player"]
        for source in reads:
            for target in writes:
                if source == target:
                    continue
                edges.setdefault(source, []).append({
                    "behavior_id": behavior.get("behavior_id"),
                    "reader": source,
                    "reader_owner": "player",
                    "writer": target,
                    "writer_owner": owners[target],
                    "trigger": behavior.get("trigger", ""),
                    "effects": behavior.get("effects", ""),
                    "source_quote": behavior.get("source_quote", ""),
                })
    return edges


def reconcile_cross_scope_state_dependencies(router, plan):
    """Resolve *semantic* owner disagreement before event ABI selection.

    When one world/dimension write is fed by one player's state, no arbitrary
    player can represent the world. The original request and ALL references
    determine whether that read was actually world-shared. A real player-based
    causal effect keeps the player owner and must use an explicit verified
    player event or aggregation contract, not a fabricated global value.
    """
    sections = deepcopy(plan.structured_sections)
    state = (sections.get("state_model") or {}).get("specification") or {}
    variables = state.get("variables")
    if not isinstance(variables, list):
        return plan
    scope = deepcopy(plan.request_scope)
    behaviors = tuple(scope.get("behavior_requirements") or ())
    if not behaviors:
        return plan
    edges = _incompatible_edges(behaviors, variables)
    if not edges:
        return plan
    variable_by_name = {row["name"]: row for row in variables
                        if isinstance(row, dict) and row.get("name")}
    existing = dict(scope.get("cross_scope_dataflow_decisions") or {})
    changed = {}
    from .construction_behavior_state import (
        _rebind_state_stores, _audit_saved_bindings,
        _respawn_transfer_state_names,
    )
    from .structured_state_runtime import validate_structured_state_section

    respawn_transfers = _respawn_transfer_state_names(sections)
    for source in sorted(edges):
        if source in respawn_transfers:
            continue
        dependency = edges[source]
        destinations = {row["writer_owner"] for row in dependency}
        if len(destinations) != 1:
            # Multiple independent owner domains need a more expressive
            # source reducer; never guess one canonical owner.
            continue
        destination = next(iter(destinations))
        if destination not in CALLBACK_STATE_REACHABLE_SCOPES:
            continue
        relevant_uses = [
            {
                "behavior_id": b.get("behavior_id"),
                "trigger": b.get("trigger"),
                "effects": b.get("effects"),
                "source_quote": b.get("source_quote"),
                "read": source in (b.get("state_reads") or ()),
                "write": source in (b.get("state_writes") or ()),
                "event_binding": b.get("event_binding"),
            }
            for b in behaviors if isinstance(b, dict)
            and source in {*b.get("state_reads", ()), *b.get("state_writes", ())}
        ]
        # A canonical identity already attached to an actual inspected
        # player event is stronger evidence than another owner's write.
        if any(row["event_binding"] for row in relevant_uses):
            continue
        row = variable_by_name[source]
        if row.get("owner") != "player":
            continue
        decision = existing.get(source)
        if decision is None:
            context = {
                "original_user_request": plan.requested_prompt,
                "source_state": row,
                "dependent_world_writes": dependency,
                "all_uses_of_source_state": relevant_uses,
                "potential_shared_scope": destination,
                "identity_constraint": (
                    "A single world/dimension state cannot take an arbitrary "
                    "player's value. A player-specific requirement needs a real "
                    "player event or a source-defined aggregation, not a "
                    "silent scope conversion."
                ),
            }
            from .fixed_template_generation import _validate_native_arguments
            import json
            schema = {
                "type": "object",
                "properties": {
                    "resolution": {
                        "type": "string",
                        "enum": ["same_shared_scope", "independent_player_scope"],
                    },
                },
                "required": ["resolution"],
                "additionalProperties": False,
            }
            answer = router.generate_structured_data(
                "planner", [
                    {"role": "system", "content": (
                        "Resolve exactly ONE canonical state ownership dependency "
                        "using the ORIGINAL user request and every listed consumer. "
                        "Choose same_shared_scope ONLY when the source state's value "
                        "is common to that world/dimension, with no independent "
                        "per-player value required by any behavior; its owner can "
                        "then become potential_shared_scope without losing meaning. "
                        "Choose independent_player_scope when each player may have "
                        "a different value, any behavior requires that individual "
                        "identity, or evidence is insufficient. The latter requires "
                        "a real player occurrence or an explicitly designed "
                        "aggregation for a world write. NEVER choose merely to "
                        "silence a compiler error or minimize task count. "
                        "Do not author Java or fabricate a reducer."
                    )},
                    {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
                ],
                data_name="resolve_cross_scope_dataflow",
                parameters=schema,
            )
            resolution = _validate_native_arguments(answer, schema)["resolution"]
            decision = {
                "original_owner": "player",
                "source_name": source,
                "destination_owner": destination,
                "resolution": resolution,
                "semantic_status": "model_authored_scope_join_unverified",
            }
            existing[source] = decision
        if (not isinstance(decision, dict)
                or decision.get("source_name") != source
                or decision.get("original_owner") != "player"
                or decision.get("destination_owner") != destination
                or decision.get("resolution") not in {
                    "same_shared_scope", "independent_player_scope",
                }):
            raise ValueError("CROSS_SCOPE_DATAFLOW_REPLAY_DRIFT: " + source)
        if decision["resolution"] == "same_shared_scope":
            changed[source] = destination
        else:
            # Preserve the real per-player contract. A later source-owned
            # player occurrence/explicit reducer must satisfy this join.
            continue
    if not changed:
        if existing != scope.get("cross_scope_dataflow_decisions"):
            scope["cross_scope_dataflow_decisions"] = existing
            return replace(plan, request_scope=scope)
        return plan

    # Transaction: preserve exact names, types, defaults and canonical
    # behavior references. Only scope authority changes; the state schema,
    # derived storage ABI and saved scalar bindings move together.
    for name, destination in changed.items():
        variable_by_name[name]["owner"] = destination
    for binding in (scope.get("behavior_state_bindings") or {}).values():
        if (isinstance(binding, dict)
                and binding.get("binding") == "new_scalar_state"
                and binding.get("state_name") in changed
                and isinstance(binding.get("variable"), dict)):
            binding["variable"]["owner"] = changed[binding["state_name"]]
    validate_structured_state_section(state)
    _audit_saved_bindings(scope, variables)
    scope["cross_scope_dataflow_decisions"] = existing
    scope["cross_scope_dataflow_owners"] = {
        **(scope.get("cross_scope_dataflow_owners") or {}), **changed,
    }
    return replace(plan, structured_sections=sections, request_scope=scope,
                   typed_plan_ir=_rebind_state_stores(plan, sections))
