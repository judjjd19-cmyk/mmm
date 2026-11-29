from copy import deepcopy
from dataclasses import replace

import pytest

from minecraft_mod_ai.authored_plan import AuthoredPlan
from minecraft_mod_ai.construction_behavior_state import reconcile_behavior_state
from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS
from minecraft_mod_ai.registry_collection_state import (
    collection_writes,
    projected_writes,
)
from minecraft_mod_ai.source_cross_side_reads import (
    _catalogue,
    _digest,
    cross_side_ui_routes,
)
from minecraft_mod_ai.source_platform_partitions import PARTITION_KEY, record_digest


def projection_plan():
    import hashlib

    original = "Offer different registered tokens during each game-time phase."
    first = "redeemable token set"
    second = "redeemable_tokens"
    source = "available token list"
    hidden = "state_" + hashlib.sha256(first.encode()).hexdigest()[:20]
    variables = [
        {"name": "phase", "owner": "world", "type": "int", "unit": "phase", "default": "0", "domain": "phase"},
        {"name": hidden, "owner": "world", "type": "int", "unit": "phase", "default": "0", "domain": "phase"},
        {"name": second, "owner": "world", "type": "string", "unit": "phase", "default": "start", "domain": "phase"},
    ]
    behavior = {"source_quote": original, "intent": original, "effects": "The phase changes token availability",
        "trigger": "The game-time phase changes", "state_reads": ["phase"], "runtime_state_writes": []}
    record = {"kind": "registry", "production_owner": "token_view", "source_requirement_id": "viewer",
              "purpose": "Show the redeemable tokens for the current game-time phase."}
    def section(name, **rows):
        return {"specification": {**{key: [] for key in DETAIL_RECORDS[name]}, **rows,
                                  "inapplicable_concerns": []}, "constraint_evidence_refs": []}

    sections = {
        "state_model": section("state_model", variables=variables),
        "resources_and_ui": section("resources_and_ui", assets=[record, {
            **record, "source_requirement_id": "owner",
            "purpose": "UI reads available tokens from the server registry.",
        }], registries=[
            {"identifier": "token_registry", "source_requirement_id": "owner",
             "binding_requirement": "owner",
             "purpose": "The registry defines redeemable tokens during each game-time phase."},
            {"identifier": "token_calendar", "source_requirement_id": "viewer",
             "binding_requirement": "viewer",
             "purpose": "The calendar shows redeemable tokens for each game-time phase."},
        ]),
    }
    catalogue = _catalogue(sections)
    partition = {"record_sha256": record_digest(record), "routes": ["COMMON_CLIENT"], "read_bindings": {
        "catalogue_sha256": _digest(catalogue), "atoms": {"0": {
            "source_sha256": _digest(record["purpose"]), "mode": "snapshot",
            "fields": [{"name": name, "sha256": _digest(catalogue[name])} for name in (second, hidden)],
        }},
    }}
    direct_read = sections["resources_and_ui"]["specification"]["assets"][1]
    operation = {"record_sha256": record_digest(direct_read), "routes": ["COMMON_CLIENT"], "read_bindings": {
        "catalogue_sha256": _digest(catalogue), "atoms": {"0": {
            "source_sha256": _digest(direct_read["purpose"]), "mode": "operation", "fields": [],
        }},
    }}
    return AuthoredPlan(requested_prompt=original, text=original, structured_sections=sections,
        content_design={PARTITION_KEY: {"resources_and_ui.assets[0]": partition,
                                       "resources_and_ui.assets[1]": operation}}, request_scope={
            "requirements": [{"requirement_id": name, "statement": original} for name in ("owner", "viewer")],
            "behavior_requirements": [
                {**behavior, "requirement_id": "owner", "behavior_id": "write-tokens",
                 "state_writes": [hidden], "runtime_state_reads": [source]},
                {**behavior, "requirement_id": "viewer", "behavior_id": "view-tokens",
                 "state_writes": ["phase", second], "runtime_state_reads": []},
            ], "behavior_state_bindings": {
                first: {"original_name": first, "binding": "new_scalar_state", "state_name": hidden,
                        "variable": deepcopy(variables[1]), "semantic_status": "model_authored_unverified"},
                second: {"original_name": second, "binding": "new_scalar_state", "state_name": second,
                         "variable": deepcopy(variables[2]), "semantic_status": "model_authored_unverified"},
                source: {"original_name": source, "binding": "world_state", "observation": source,
                         "semantic_status": "host_classified_unbound_read"},
            },
        })


def test_saved_registry_collection_reuses_one_world_slot_and_ui_field():
    plan = projection_plan()
    before = plan.to_dict()
    resolved = reconcile_behavior_state(object(), plan)
    variables = resolved.structured_sections["state_model"]["specification"]["variables"]
    assert [(row["name"], row["type"], row["owner"]) for row in variables] == [
        ("phase", "int", "world"), ("redeemable_tokens", "list", "world")]
    writer, viewer = resolved.request_scope["behavior_requirements"]
    assert writer["state_writes"] == ["redeemable_tokens"]
    assert writer["runtime_state_reads"] == ["available token list"]
    assert viewer["state_writes"] == ["phase"]
    assert viewer["state_reads"] == ["phase", "redeemable_tokens"]
    routes = cross_side_ui_routes(resolved.structured_sections,
        resolved.content_design[PARTITION_KEY], {}, {}).values()
    route, = routes
    assert route["record_ref"] == "resources_and_ui.assets[0]"
    assert route["fields"] == {"redeemable_tokens": {"type": "list", "scope": "world"}}
    other = resolved.content_design[PARTITION_KEY]["resources_and_ui.assets[1]"]["read_bindings"]["atoms"]["0"]
    assert other["mode"] == "operation"
    assert other["fields"] == []
    assert plan.to_dict() == before
    assert reconcile_behavior_state(object(), resolved).to_dict() == resolved.to_dict()


def test_fresh_collection_is_bound_to_an_existing_producer_before_scalar_authoring():
    plan = projection_plan()
    scope = plan.request_scope
    writer, viewer = scope["behavior_requirements"]
    writer["state_writes"] = ["redeemable token set"]
    writer["state_reads"].extend(writer["runtime_state_reads"])
    writer["runtime_state_reads"] = []
    scope.pop("behavior_state_bindings")
    variables = plan.structured_sections["state_model"]["specification"]["variables"]
    variables[:] = variables[:1]
    resolved = reconcile_behavior_state(object(), replace(plan, content_design={}))
    projections = collection_writes(resolved.request_scope, resolved.structured_sections)
    assert list(projections) == [viewer["state_writes"][-1]] == ["redeemable_tokens"]
    assert projections["redeemable_tokens"]["source_name"] == "available token list"


@pytest.mark.parametrize("ui_access", ["read", "write", "unreachable"])
def test_world_clock_projection_keeps_one_owner_with_a_pinned_ui_consumer(ui_access):
    from minecraft_mod_ai.construction_behavior_state import (
        bind_inspected_behavior_occurrences, rebind_unreachable_callback_state_owners,
    )
    from minecraft_mod_ai.construction_scope_join import reconcile_cross_scope_state_dependencies
    from minecraft_mod_ai.feature_execution_route import select_feature_execution_route
    from minecraft_mod_ai.source_ui_state_planning import PLAN_KEY

    level = "net.minecraft.server.level.ServerLevel"
    actor = "net.minecraft.server.level.ServerPlayer"
    key = "net.minecraft.resources.ResourceKey"
    identity = "net.minecraft.resources.Identifier"
    tick_owner = "net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents"
    tick = {"event_id": tick_owner + "#END_LEVEL_TICK", "event_owner": tick_owner,
            "event_field": "END_LEVEL_TICK", "parameters": [level], "return_type": "void"}
    symbols = {name: {"kind": "CLASS", "owner": name, "access": 1}
               for name in (level, actor, key, identity)}
    for owner, method, result in ((level, "getGameTime", "long"), (level, "dimension", key),
                                  (key, "identifier", identity), (actor, "level", level),
                                  (actor, "getUUID", "java.util.UUID")):
        if ui_access == "unreachable" and owner == actor and method == "level":
            continue
        symbols[owner + "#" + method] = {"kind": "METHOD", "owner": owner, "name": method,
                                          "access": 1, "parameters": [], "return_type": result}

    class EvidenceRouter:
        _mmm_callback_abi_preflight = {"events": [tick], "symbols": symbols}

        def generate_structured_data(self, *args, data_name, **kwargs):
            raise AssertionError(data_name)

    plan = reconcile_behavior_state(object(), projection_plan())
    plan.structured_sections["state_model"]["specification"]["variables"][0]["owner"] = "player"
    projection, clock = plan.request_scope["behavior_requirements"]
    projection["trigger"] = "Phase changes or player enters a new phase"
    clock.update(trigger="Game time reaches the start of a new phase.",
                 runtime_state_reads=["game_time"])
    ui_action = {"behavior_id": "ui-view", "trigger": "Player opens the display", "state_reads": ["phase"],
                 "state_writes": ["phase"] if ui_access == "write" else []}
    plan.request_scope["behavior_requirements"].append(ui_action)
    plan.request_scope[PLAN_KEY] = {"open": {"behavior_id": "ui-view", "event": {
        "event_id": "fixture.SourceActions#OPEN", "parameters": [actor], "return_type": "void",
        "provenance": "host_source_ui_action",
    }}}

    router = EvidenceRouter()
    before = plan.to_dict()
    corrected = reconcile_cross_scope_state_dependencies(router, plan)
    assert plan.to_dict() == before
    if ui_access != "read":
        assert corrected is plan
        return

    pinned = bind_inspected_behavior_occurrences(router, corrected)
    assert rebind_unreachable_callback_state_owners(router, pinned) is pinned
    shared = pinned.structured_sections["state_model"]["specification"]["variables"][0]
    assert shared["owner"] == "world"
    producer, calendar, ui = pinned.request_scope["behavior_requirements"]
    assert producer["event_binding"] == calendar["event_binding"] == tick["event_id"]
    assert producer["trigger"] == projection["trigger"]
    assert producer["runtime_state_reads"] == ["available token list"]
    assert ui == ui_action
    assert reconcile_cross_scope_state_dependencies(router, pinned) is pinned
    assert bind_inspected_behavior_occurrences(router, pinned) is pinned

    # The actor can supply a similarly named list. The pinned world listener
    # still needs the live projection on its own receiver.
    symbols[actor + "#getAvailableTokenList"] = {
        "kind": "METHOD", "owner": actor, "name": "getAvailableTokenList",
        "access": 1, "parameters": [], "return_type": "java.util.List",
    }
    route = select_feature_execution_route([producer], {}, symbols,
                                           [tick, plan.request_scope[PLAN_KEY]["open"]["event"]])
    assert route["route"] == "source_owned_java"
    assert [(row["name"], row["reason"]) for row in route["producer_obligations"]] == [
        ("available token list", "no_inspected_semantic_source"),
    ]


@pytest.mark.parametrize("trigger", [
    "Week changes or player places a block",
    "Week changes or player enters a dimension",
    "Week changes or weather changes in that week",
    "Week changes or player enters a new month",
])
def test_registry_clock_evidence_preserves_independent_occurrences(trigger):
    from minecraft_mod_ai.registry_projection_contract import clock_projection_trigger

    assert clock_projection_trigger("Week changes or player enters a new week", "week")
    assert not clock_projection_trigger(trigger, "week")


def test_projected_write_requires_the_real_materialized_registration_keys():
    from test_runtime_registry_projection import Router, fixture

    from minecraft_mod_ai.host_prerequisite_api import java_api_declarations
    from minecraft_mod_ai.source_runtime_values import (
        plan_runtime_value,
        runtime_value_local,
    )

    plan = reconcile_behavior_state(object(), projection_plan())
    projections = collection_writes(plan.request_scope, plan.structured_sections)
    binding = projections["redeemable_tokens"]
    writer, _ = plan.request_scope["behavior_requirements"]
    runtime = fixture()
    members = "".join(f'public static final Token {c} = Registry.register(REG, Keys.{c}, new Token("{c}"));'
                      for c in "ABC")
    keys = "".join(f'public static final ResourceKey<Token> {c} = ResourceKey.create(REG, '
                   f'Identifier.fromNamespaceAndPath("example", "{c.lower()}"));' for c in "ABC")
    pages = [
        java_api_declarations("package example; import net.minecraft.core.Registry; "
                              "public class Tokens { static final Object REG = new Object(); " + members + "}",
                              path="src/main/java/example/Tokens.java"),
        java_api_declarations("package example; import net.minecraft.resources.Identifier; "
                              "import net.minecraft.resources.ResourceKey; public class Keys { "
                              "static final Object REG = new Object(); " + keys + "}",
                              path="src/main/java/example/Keys.java"),
        runtime["materialized_prerequisite_api"][-1],
    ]
    record = plan.structured_sections["resources_and_ui"]["specification"]["registries"][0]
    runtime.update(behavior=writer, materialized_prerequisite_api=pages,
                   source_records=[{"record_ref": binding["record_ref"], "record": record}])
    observed = plan_runtime_value(Router(), **runtime)
    name = runtime["source_name"]
    owner = writer["behavior_id"]
    local = runtime_value_local(owner, name)
    inputs = [{"name": local, "observation": name, "type": observed["java_type"]}]
    writes = projected_writes(projections, owner, inputs, {name: observed}, pages)
    expression = writes["redeemable_tokens"]
    assert expression.startswith("((java.util.Collection<?>) " + local)
    assert all(f'java.util.Map.entry(example.Tokens.{c}, "example:{c.lower()}")' in expression for c in "ABC")
    with pytest.raises(ValueError, match="REGISTRY_COLLECTION_MEMBER_KEY_UNPROVEN"):
        projected_writes(projections, owner, inputs, {name: observed}, [pages[0], pages[2]])
    assert projected_writes(projections, "other-writer", inputs, {name: observed}, pages) == {}



def test_reconciled_registry_state_reaches_production_abi_gate():
    from minecraft_mod_ai.authored_production import _plan_capability_contracts
    from minecraft_mod_ai.typed_plan_authoring import (
        _extract_state_variable_types, semantic_dispatch_schema,
    )

    plan = reconcile_behavior_state(object(), projection_plan())
    state_types = _extract_state_variable_types(plan.structured_sections)
    assert state_types == {"phase": "int", "redeemable_tokens": "list"}
    _plan_capability_contracts(plan)
    schema = semantic_dispatch_schema(state_types, {}, state_only=True)
    # Scalar-only dispatch cannot fabricate a registry projection.
    assert "redeemable_tokens" not in str(schema)
    assert "phase" in str(schema)
    assert collection_writes(plan.request_scope, plan.structured_sections)["redeemable_tokens"]


def test_an_already_declared_world_list_gets_the_checked_registry_producer():
    plan = projection_plan()
    scope = deepcopy(plan.request_scope)
    sections = deepcopy(plan.structured_sections)
    variables = sections["state_model"]["specification"]["variables"]
    variables[:] = [variables[0], {
        "name": "redeemable_tokens", "owner": "world", "type": "list",
        "unit": "registry identifiers", "default": "empty_list", "domain": "projected registry membership",
    }]
    first, second = scope["behavior_requirements"]
    first["state_writes"] = ["redeemable_tokens"]
    second["state_writes"] = ["phase"]
    for name in ("redeemable token set", "redeemable_tokens"):
        del scope["behavior_state_bindings"][name]
    original = replace(plan, request_scope=scope, structured_sections=sections, content_design={})
    updated = reconcile_behavior_state(None, original)
    assert updated.structured_sections["state_model"]["specification"]["variables"] == variables
    writer = collection_writes(updated.request_scope, updated.structured_sections)["redeemable_tokens"]
    assert writer["source_name"] == "available token list"
    assert writer["behavior_id"] == "write-tokens"
    assert writer["record_ref"] == "resources_and_ui.registries[0]"
    assert "redeemable_tokens" not in original.request_scope["behavior_state_bindings"]
