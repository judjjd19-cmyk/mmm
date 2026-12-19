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


def _is_autonomous_block_behavior(behavior):
    """True for a recurring/autonomous block write lacking a live player receiver."""
    from .host_action_occurrence import select_original_player_action
    from .source_occurrence_integrity import occurrence_family

    return (
        not behavior.get("source_site_ref")
        and occurrence_family(behavior) is None
        and select_original_player_action(behavior) is None
    )


def _shared_write_destination(behavior, owner):
    if owner in {"world", "dimension"}:
        return owner
    if owner == "block" and _is_autonomous_block_behavior(behavior):
        return "world"
    return None


def _has_pinned_writer(pinned):
    return any(use["write"] for use in pinned)


def alias_is_valid(reference, binding, variables):
    """Validate an owner-qualified alias migrated by a verified cross-scope join."""
    decision = binding.get("cross_scope_owner_decision")
    name = binding.get("state_name")
    if (not isinstance(decision, dict) or not isinstance(name, str) or not name
            or decision.get("source_name") != name
            or decision.get("original_owner") != "player"
            or decision.get("resolution") != "same_shared_scope"
            or reference not in {"player." + name, "player:" + name}):
        return False
    matches = [row for row in variables if isinstance(row, dict) and row.get("name") == name]
    if len(matches) != 1:
        return False
    policy = binding.get("clock_owner_policy")
    if policy is not None:
        from .clock_owned_state import _policy_shape
        try:
            original = _policy_shape(policy, matches[0])
        except ValueError:
            return False
        return original.get("owner") == decision.get("destination_owner")
    return matches[0].get("owner") == decision.get("destination_owner")


def _migrate_saved_bindings(scope, changed, existing):
    bindings = scope.get("behavior_state_bindings") or {}
    for reference, binding in bindings.items():
        if not isinstance(binding, dict):
            continue
        state_name = binding.get("state_name")
        if state_name not in changed:
            continue
        if binding.get("binding") == "new_scalar_state" and isinstance(binding.get("variable"), dict):
            binding["variable"]["owner"] = changed[state_name]
        elif (binding.get("binding") == "canonical_state"
                and reference in {"player." + state_name, "player:" + state_name}):
            binding["cross_scope_owner_decision"] = deepcopy(existing[state_name])


def _incompatible_edges(behaviors, variables):
    owners = {row["name"]: row["owner"] for row in variables
              if isinstance(row, dict) and row.get("name")}
    edges = {}
    for behavior in behaviors:
        if not isinstance(behavior, dict):
            continue
        writes = [(name, dest) for name in behavior.get("state_writes") or ()
                  if (dest := _shared_write_destination(behavior, owners.get(name))) is not None]
        reads = [name for name in behavior.get("state_reads") or ()
                 if owners.get(name) == "player"]
        for source in reads:
            for target, destination in writes:
                if source == target:
                    continue
                edges.setdefault(source, []).append({
                    "behavior_id": behavior.get("behavior_id"),
                    "reader": source,
                    "reader_owner": "player",
                    "writer": target,
                    "writer_owner": destination,
                    "trigger": behavior.get("trigger", ""),
                    "effects": behavior.get("effects", ""),
                    "source_quote": behavior.get("source_quote", ""),
                })
    return edges


def _decide_shared_owner(router, plan, row, dependency, relevant_uses, destination):
    """One small, source-grounded decision; never a compiler-success heuristic."""
    from .fixed_template_generation import _validate_native_arguments
    import json

    context = {
        "original_user_request": plan.requested_prompt,
        "source_state": row,
        "dependent_world_writes": dependency,
        "all_uses_of_source_state": relevant_uses,
        "potential_shared_scope": destination,
        "identity_constraint": (
            "A single world/dimension value cannot use an arbitrary player's "
            "state. Preserve per-player identity unless source requirements "
            "actually define the value as shared by the destination."
        ),
    }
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
    response = router.generate_structured_data(
        "planner", [
            {"role": "system", "content": (
                "Resolve exactly ONE state-ownership dependency using the "
                "ORIGINAL user request and every listed consumer. "
                "same_shared_scope is correct ONLY if the source state has "
                "one common value for all players in the same world/dimension "
                "and has NO independently player-specific writer. "
                "independent_player_scope is required if the value can vary "
                "by player, another behavior changes it for an individual "
                "player, or the source does not establish shared semantics. "
                "Never select solely to make the code compile. "
                "No Java code and no invented aggregation policy."
            )},
            {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
        ],
        data_name="resolve_cross_scope_dataflow",
        parameters=schema,
    )
    choice = _validate_native_arguments(response, schema)["resolution"]
    return {
        "original_owner": "player",
        "source_name": row["name"],
        "destination_owner": destination,
        "resolution": choice,
        "semantic_status": "model_authored_scope_join_unverified",
    }


def _verified_shared_world_writers(router, source, behaviors, inventory, ui_events):
    """Prove a world-scoped producer from the ORIGINAL trigger and actual ABI.

    This does not infer owner scope from names or a model-selected state label.
    It only returns a plan when EVERY writer of the queried state can be
    observed from the actual inspected per-world tick and no writer requires
    a player-specific/physical occurrence. An unresolved player source must
    not be silently read from a MinecraftServer callback.
    """
    if not isinstance(inventory, dict):
        return {}
    events = inventory.get("events") or ()
    if not events:
        return {}
    from .host_rule_observation import (
        inspected_state_ticks, inspected_world_clock_event, select_source_observation,
    )
    from .source_occurrence_integrity import occurrence_family
    from .host_action_occurrence import select_original_player_action
    from .registry_projection_contract import clock_boundary_trigger
    from .host_rule_provenance import observation_words

    tick = inspected_state_ticks(events).get("world_state")
    if tick is None:
        return {}
    writers = [
        b for b in behaviors
        if isinstance(b, dict) and source in (b.get("state_writes") or ())
    ]
    if not writers:
        return {}
    result = {}
    for behavior in writers:
        behavior_id = str(behavior.get("behavior_id") or "")
        if (not behavior_id or behavior_id in ui_events or behavior.get("source_site_ref")
                or behavior.get("source_status") == "source_preserved_unresolved"
                or occurrence_family(behavior) is not None
                or select_original_player_action(behavior) is not None):
            return {}
        explicit = str(behavior.get("event_binding") or "")
        if explicit:
            if explicit != tick["event_id"]:
                return {}
        elif not (clock_boundary_trigger(behavior.get("trigger"))
                  and any(observation_words(name) == {"game", "time"}
                          for name in behavior.get("runtime_state_reads") or ())
                  and not behavior.get("runtime_state_writes")
                  and inspected_world_clock_event([tick], inventory.get("symbols"))):
            # The observation kind is an explicit small, source-grounded
            # decision against the FULL inspected callback inventory, not
            # a list already filtered by the erroneous state owner.
            selected = select_source_observation(router, behavior, events)
            if (selected.get("mode") != "world_state"
                    or (selected.get("event") or {}).get("event_id") != tick["event_id"]):
                return {}
        result[behavior_id] = tick["event_id"]
    return result


def _pinned_readers_share_scope(uses, destination, inventory, ui_events):
    """An already-bound reader may read a shared value through its own world."""
    if not uses:
        return True
    if not isinstance(inventory, dict) or not inventory.get("symbols"):
        return False
    from .construction_behavior_state import _verified_callback_owner_scopes
    from .construction_file_api_evidence import FileAPIEvidence

    api = FileAPIEvidence(inventory["symbols"],
                          target_path="src/main/java/mmm/preflight/OwnerProbe.java",
                          owner="mmm.preflight.OwnerProbe")
    return all(destination in (_verified_callback_owner_scopes(
        row, inventory, api, planned_event=ui_events.get(row["behavior_id"])) or ())
        for row in uses)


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
    from .source_ui_state_planning import planned_ui_events
    ui_events = planned_ui_events(scope)
    if not behaviors:
        return plan
    edges = _incompatible_edges(behaviors, variables)
    if not edges:
        return plan
    variable_by_name = {row["name"]: row for row in variables
                        if isinstance(row, dict) and row.get("name")}
    # An absent decision ledger and an empty ledger are the same UNCHANGED
    # state. Never materialize an empty metadata key merely because potential
    # cross-owner edges were inspected: doing so changes the plan hash and
    # breaks checkpoint/idempotency guarantees on protected player state.
    prior_decisions = scope.get("cross_scope_dataflow_decisions")
    if prior_decisions is None:
        existing = {}
    elif isinstance(prior_decisions, dict):
        existing = dict(prior_decisions)
    else:
        raise ValueError("CROSS_SCOPE_DATAFLOW_DECISIONS_INVALID")
    changed = {}
    verified_writer_hooks = {}
    inventory = getattr(router, "_mmm_callback_abi_preflight", None)
    from .construction_behavior_state import (
        _rebind_state_stores, _audit_saved_bindings,
        _respawn_transfer_state_names,
    )
    from .structured_state_runtime import validate_structured_state_section

    respawn_transfers = _respawn_transfer_state_names(sections)
    for source in sorted(edges):
        if source in respawn_transfers:
            continue
        # An exact planned UI callback already names its actor and active
        # world. Preserve its player identity rather than guessing a global
        # value from a world write. The callback owner preflight must prove
        # both identities; this is not permission to synthesize either.
        dependency = [row for row in edges[source]
                      if row["behavior_id"] not in ui_events]
        if not dependency:
            continue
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
        row = variable_by_name[source]
        if row.get("owner") != "player":
            continue
        pinned = [use for use in relevant_uses if use["event_binding"]
                  or use["behavior_id"] in ui_events]
        pinned_readers = [use for use in pinned if not use["write"]]
        world_event = None
        if pinned and isinstance(inventory, dict):
            from .host_rule_observation import inspected_state_ticks

            world_event = inspected_state_ticks(inventory.get("events") or ()).get("world_state")
        # An existing player writer is authoritative. A read-only UI action
        # that can identify its active world does not own the shared state.
        if (any(use["write"] and (use["behavior_id"] in ui_events or world_event is None
                                 or use["event_binding"] != world_event["event_id"])
                for use in pinned)
                or not _pinned_readers_share_scope(pinned_readers, destination, inventory, ui_events)):
            continue
        # Verify the actual producer FIRST. A world tick has no player
        # identity. If every writer of this candidate state really belongs
        # to that per-world observation, a player-scoped storage label is
        # impossible to execute there. The event ABI is stronger evidence
        # than a previous unverified model guess about owner scope.
        writer_hooks = (
            _verified_shared_world_writers(router, source, behaviors, inventory, ui_events)
            if destination == "world" else {}
        )
        if _has_pinned_writer(pinned) and not writer_hooks:
            continue
        decision = existing.get(source)
        if writer_hooks:
            decision = {
                "original_owner": "player",
                "source_name": source,
                "destination_owner": destination,
                "resolution": "same_shared_scope",
                "semantic_status": "inspected_world_occurrence_owner_proof",
                "writer_event_bindings": writer_hooks,
            }
            existing[source] = decision
            verified_writer_hooks.update(writer_hooks)
        if decision is None:
            # Save each cross-owner decision with the exact source, consumer
            # graph and target. A restart must not spend model calls repeating
            # an accepted choice or replay a stale owner decision.
            from .construction_behavior_checkpoint import BehaviorPlanningCheckpoint
            from .construction_direct_writer import (
                _digest, _read_checkpoint, _save_checkpoint,
            )
            import json

            checkpoint = BehaviorPlanningCheckpoint(scope, router)
            identity = _digest({
                "schema": "mmm/cross-scope-dataflow-v1",
                "request": plan.requested_prompt,
                "variable": row,
                "dependencies": dependency,
                "all_uses": relevant_uses,
                "destination": destination,
            })
            path = (checkpoint.root / "cross-scope-dataflow" / (identity + ".json")
                    if checkpoint.enabled else None)
            with checkpoint.claim():
                stored = _read_checkpoint(path, identity) if path is not None else {}
                decision = json.loads(stored["decision"]) if "decision" in stored else None
                if decision is None:
                    decision = _decide_shared_owner(
                        router, plan, row, dependency, relevant_uses, destination)
                    if path is not None:
                        _save_checkpoint(path, identity, {
                            "decision": json.dumps(decision, ensure_ascii=False, sort_keys=True),
                        })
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
        # Only a genuinely new nonempty decision changes the plan. In
        # particular respawn-protected or already-bound player identities
        # must return the exact original object, not an otherwise identical
        # plan containing a newly injected empty dictionary.
        if existing and existing != (prior_decisions or {}):
            scope["cross_scope_dataflow_decisions"] = existing
            return replace(plan, request_scope=scope)
        return plan

    # Transaction: preserve exact names, types, defaults and canonical
    # behavior references. Only scope authority changes; the state schema,
    # derived storage ABI and saved scalar bindings move together.
    if verified_writer_hooks:
        # Persist the verified occurrence alongside the owner correction.
        # The lower-level Java author must not ask a second model to choose
        # an unrelated event after this state store has been frozen.
        scope["behavior_requirements"] = [
            {
                **behavior,
                "event_binding": verified_writer_hooks[behavior["behavior_id"]],
            }
            if (isinstance(behavior, dict)
                and behavior.get("behavior_id") in verified_writer_hooks)
            else behavior
            for behavior in behaviors
        ]
    for name, destination in changed.items():
        variable_by_name[name]["owner"] = destination
    _migrate_saved_bindings(scope, changed, existing)
    validate_structured_state_section(state)
    _audit_saved_bindings(scope, variables)
    scope["cross_scope_dataflow_decisions"] = existing
    scope["cross_scope_dataflow_owners"] = {
        **(scope.get("cross_scope_dataflow_owners") or {}), **changed,
    }
    return replace(plan, structured_sections=sections, request_scope=scope,
                   typed_plan_ir=_rebind_state_stores(plan, sections))
