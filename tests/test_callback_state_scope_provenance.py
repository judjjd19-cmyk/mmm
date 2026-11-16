"""Semantic owner admission before any expensive model/Java generation."""
import copy

import pytest

from minecraft_mod_ai.authored_plan import AuthoredPlan
from minecraft_mod_ai.planner_state_authoring import _state_scalar_schema
from minecraft_mod_ai.structured_state_runtime import (
    CALLBACK_STATE_SCOPE_CHOICES, model_callback_state_owner_schema,
)
from minecraft_mod_ai.worksheet_atomic_chunker import (
    WorksheetConcernChunk, worksheet_chunk_schema,
)
from minecraft_mod_ai.construction_behavior_state import (
    rebind_unreachable_callback_state_owners,
)


def _variable(name, owner):
    return {"name": name, "owner": owner, "type": "string", "unit": "phase",
            "default": "ready", "domain": "ready|paused"}


def _plan(vars_, *, referenced=True):
    return AuthoredPlan(
        requested_prompt="Add a game phase that players view in an interface.",
        text="Source-backed requested design",
        structured_sections={"state_model": {"specification": {"variables": vars_}}},
        request_scope={
            "behavior_requirements": [{
                "behavior_id": "b1", "intent": "Update the current phase",
                "trigger": "Game phase changes",
                "effects": "Update the current phase state",
                "source_quote": "Show game phase in a screen",
                "state_reads": ["current_phase"] if referenced else [],
                "state_writes": ["current_phase"] if referenced else [],
            }],
        },
    )


class Router:
    def __init__(self, scope="world"):
        self.scope = scope
        self.calls = []
    def generate_structured_data(self, role, messages, *, data_name, parameters):
        self.calls.append((role, messages, data_name, parameters))
        assert parameters["properties"]["owner"]["enum"] == [
            "server", "world", "dimension", "player", "requires_runtime_owner"
        ]
        return {"owner": self.scope}


def test_planner_owner_schema_is_finite_before_model_generation():
    schema = model_callback_state_owner_schema({"type": "string", "maxLength": 128})
    assert schema["enum"] == list(CALLBACK_STATE_SCOPE_CHOICES)
    assert "Screen" not in schema["enum"]
    scalar = _state_scalar_schema("variables", "owner", {"type": "string"}, {})
    assert scalar["enum"] == schema["enum"]
    worksheet = worksheet_chunk_schema(
        "state_model",
        WorksheetConcernChunk(("variables",), {"variables": ("owner",)}),
        record_counts={"variables": 1},
    )
    assert worksheet["properties"]["variables"]["items"]["properties"]["owner"]["enum"] == schema["enum"]


def test_rebind_existing_bad_gui_owner_before_java_without_changing_state_name(monkeypatch):
    import minecraft_mod_ai.construction_behavior_state as mod
    monkeypatch.setattr(mod, "_rebind_state_stores", lambda plan, sections: plan.typed_plan_ir)
    original = _plan([_variable("current_phase", "GameScreen")])
    before = copy.deepcopy(original.to_dict())
    router = Router()
    repaired = rebind_unreachable_callback_state_owners(router, original)
    state = repaired.structured_sections["state_model"]["specification"]["variables"][0]
    assert state["name"] == "current_phase"
    assert state["owner"] == "world"
    assert original.to_dict() == before
    assert len(router.calls) == 1
    audit = repaired.request_scope["callback_state_owner_rebindings"]["current_phase"]
    assert audit["original_owner"] == "GameScreen"
    assert audit["semantic_status"] == "model_authored_owner_rebinding_unverified"
    assert rebind_unreachable_callback_state_owners(Router(), repaired).to_dict() == repaired.to_dict()


def test_explicit_custom_runtime_owner_is_not_silently_globalized(monkeypatch):
    import minecraft_mod_ai.construction_behavior_state as mod
    monkeypatch.setattr(mod, "_rebind_state_stores", lambda plan, sections: plan.typed_plan_ir)
    original = _plan([_variable("current_phase", "ship")])
    with pytest.raises(ValueError, match="CALLBACK_CUSTOM_STATE_IDENTITY_SOURCE_REQUIRED"):
        rebind_unreachable_callback_state_owners(Router("requires_runtime_owner"), original)
    assert original.structured_sections["state_model"]["specification"]["variables"][0]["owner"] == "ship"


def test_supported_owner_scopes_and_unused_custom_owners_are_preserved():
    for owner in ("server", "world", "dimension", "player", "global", "system"):
        original = _plan([_variable("current_phase", owner)])
        router = Router()
        assert rebind_unreachable_callback_state_owners(router, original) is original
        assert router.calls == []
    original = _plan([_variable("current_phase", "guild")], referenced=False)
    router = Router()
    assert rebind_unreachable_callback_state_owners(router, original) is original
    assert router.calls == []


def test_saved_scope_repair_rejects_wrong_identity_without_invoking_model(monkeypatch, tmp_path):
    import minecraft_mod_ai.construction_behavior_state as mod
    monkeypatch.setattr(mod, "_rebind_state_stores", lambda plan, sections: plan.typed_plan_ir)
    # Test invariant: a new state binding with explicit custom owner cannot
    # accidentally be overridden by a source response for a different key.
    plan = _plan([_variable("current_phase", "InterfacePanel")])
    router = Router("player")
    repaired = rebind_unreachable_callback_state_owners(router, plan)
    assert repaired.request_scope["callback_state_owner_rebindings"]["current_phase"]["resolved_scope"] == "player"
    assert all(x.get("owner") == "player" for x in
               repaired.structured_sections["state_model"]["specification"]["variables"])


def test_inspected_server_callback_reconciles_unreachable_player_owner_before_java(monkeypatch):
    """Owner scope is checked against the chosen callback, not its name alone."""
    import minecraft_mod_ai.construction_behavior_state as mod
    monkeypatch.setattr(mod, "_rebind_state_stores", lambda plan, sections: plan.typed_plan_ir)
    server = "net.minecraft.server.MinecraftServer"
    event = {
        "event_id": "example.Events#SERVER_STEP",
        "event_owner": "example.Events", "event_field": "SERVER_STEP",
        "event_interface": "example.Events.Listener", "method": "step",
        "parameters": [server], "return_type": "void",
        "throws": [], "type_parameters": [],
    }

    class PlanningRouter:
        def __init__(self):
            self.calls = []
            self._mmm_callback_abi_preflight = {
                "events": [event],
                "symbols": {server: {
                    "kind": "CLASS", "owner": server, "access": 1,
                }},
            }

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.calls.append((data_name, parameters))
            if data_name == "select_source_owned_observation_hook":
                assert event["event_id"] in parameters["properties"]["event_id"]["enum"]
                return {"event_id": event["event_id"]}
            if data_name == "resolve_behavior_state_owner":
                assert parameters["properties"]["owner"]["enum"] == [
                    "server", "requires_runtime_owner",
                ]
                return {"owner": "server"}
            raise AssertionError(data_name)

    plan = _plan([_variable("current_phase", "player")])
    baseline = copy.deepcopy(plan.to_dict())
    router = PlanningRouter()
    pinned = mod.bind_inspected_behavior_occurrences(router, plan)
    assert pinned.request_scope["behavior_requirements"][0]["event_binding"] == event["event_id"]
    repaired = rebind_unreachable_callback_state_owners(router, pinned)
    state = repaired.structured_sections["state_model"]["specification"]["variables"][0]
    assert state["name"] == "current_phase"
    assert state["owner"] == "server"
    assert plan.to_dict() == baseline
    assert repaired.request_scope["callback_state_owner_rebindings"]["current_phase"]["original_owner"] == "player"
    # Replay of the exact verified event/owner contract never invokes the
    # model a second time or drifts the generated state store.
    assert rebind_unreachable_callback_state_owners(router, repaired) is repaired
    assert [name for name, _ in router.calls] == [
        "select_source_owned_observation_hook", "resolve_behavior_state_owner",
    ]


def test_real_player_receiver_preserves_per_player_scope_without_rebinding(monkeypatch):
    import minecraft_mod_ai.construction_behavior_state as mod
    monkeypatch.setattr(mod, "_rebind_state_stores", lambda plan, sections: plan.typed_plan_ir)
    player = "net.minecraft.server.level.ServerPlayer"
    uuid = "java.util.UUID"
    event = {
        "event_id": "example.Events#PLAYER_ACT",
        "event_owner": "example.Events", "event_field": "PLAYER_ACT",
        "event_interface": "example.Events.Listener", "method": "act",
        "parameters": [player], "return_type": "void",
        "throws": [], "type_parameters": [],
    }

    class NoModelRouter:
        _mmm_callback_abi_preflight = {
            "events": [event],
            "symbols": {
                player: {"kind": "CLASS", "owner": player, "access": 1},
                uuid: {"kind": "CLASS", "owner": uuid, "access": 1},
                player + "#getUUID": {
                    "kind": "METHOD", "owner": player,
                    "name": "getUUID", "access": 1, "parameters": [],
                    "return_type": uuid,
                },
            },
        }

        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("A verified player owner needs no reauthoring")

    plan = _plan([_variable("current_phase", "player")])
    scope = copy.deepcopy(plan.request_scope)
    scope["behavior_requirements"][0]["event_binding"] = event["event_id"]
    from dataclasses import replace
    pinned = replace(plan, request_scope=scope)
    assert rebind_unreachable_callback_state_owners(NoModelRouter(), pinned) is pinned


def test_inspected_scope_rebinding_never_silently_globalizes_custom_identity(monkeypatch):
    import minecraft_mod_ai.construction_behavior_state as mod
    monkeypatch.setattr(mod, "_rebind_state_stores", lambda plan, sections: plan.typed_plan_ir)
    server = "net.minecraft.server.MinecraftServer"
    event_id = "example.Events#SERVER_STEP"

    class RouterRequiringOwner:
        _mmm_callback_abi_preflight = {
            "events": [{
                "event_id": event_id, "parameters": [server],
            }],
            "symbols": {
                server: {"kind": "CLASS", "owner": server, "access": 1},
            },
        }

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            assert parameters["properties"]["owner"]["enum"] == [
                "server", "requires_runtime_owner",
            ]
            return {"owner": "requires_runtime_owner"}

    from dataclasses import replace
    plan = _plan([_variable("current_phase", "player")])
    scope = copy.deepcopy(plan.request_scope)
    scope["behavior_requirements"][0]["event_binding"] = event_id
    pinned = replace(plan, request_scope=scope)
    with pytest.raises(ValueError, match="CALLBACK_CUSTOM_STATE_IDENTITY_SOURCE_REQUIRED"):
        rebind_unreachable_callback_state_owners(RouterRequiringOwner(), pinned)
    assert pinned.structured_sections["state_model"]["specification"]["variables"][0]["owner"] == "player"


def test_joint_owner_scope_intersects_every_behavior_using_the_variable(monkeypatch):
    import minecraft_mod_ai.construction_behavior_state as mod
    from dataclasses import replace
    monkeypatch.setattr(mod, "_rebind_state_stores", lambda plan, sections: plan.typed_plan_ir)
    server = "net.minecraft.server.MinecraftServer"
    player = "net.minecraft.server.level.ServerPlayer"
    uuid = "java.util.UUID"
    server_id, player_id = "x.Events#SERVER", "x.Events#PLAYER"

    class Router:
        _mmm_callback_abi_preflight = {
            "events": [
                {"event_id": server_id, "parameters": [server]},
                {"event_id": player_id, "parameters": [player]},
            ],
            "symbols": {
                server: {"kind": "CLASS", "owner": server, "access": 1},
                player: {"kind": "CLASS", "owner": player, "access": 1},
                uuid: {"kind": "CLASS", "owner": uuid, "access": 1},
                player + "#getUUID": {
                    "kind": "METHOD", "owner": player,
                    "name": "getUUID", "access": 1,
                    "parameters": [], "return_type": uuid,
                },
            },
        }
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            assert data_name == "resolve_behavior_state_owner"
            # A player identity available on only ONE of two consumers does
            # not certify shared player state for the other server callback.
            assert parameters["properties"]["owner"]["enum"] == [
                "server", "requires_runtime_owner",
            ]
            return {"owner": "server"}

    plan = _plan([_variable("current_phase", "player")])
    scope = copy.deepcopy(plan.request_scope)
    first = scope["behavior_requirements"][0]
    first["event_binding"] = player_id
    second = {
        **first, "behavior_id": "b2", "event_binding": server_id,
    }
    scope["behavior_requirements"].append(second)
    repaired = rebind_unreachable_callback_state_owners(
        Router(), replace(plan, request_scope=scope))
    assert repaired.structured_sections["state_model"]["specification"]["variables"][0]["owner"] == "server"


def test_explicit_source_required_does_not_forge_an_event_or_owner(monkeypatch):
    from dataclasses import replace
    import minecraft_mod_ai.construction_behavior_state as mod
    monkeypatch.setattr(mod, "_rebind_state_stores", lambda plan, sections: plan.typed_plan_ir)

    class DeclinesHook:
        _mmm_callback_abi_preflight = {
            "events": [{
                "event_id": "x.Events#TICK", "parameters": ["example.Server"],
            }],
            "symbols": {"example.Server": {
                "kind": "CLASS", "owner": "example.Server", "access": 1,
            }},
        }
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            assert data_name == "select_source_owned_observation_hook"
            return {"event_id": "SOURCE_REQUIRED"}

    plan = _plan([_variable("current_phase", "player")])
    unchanged = mod.bind_inspected_behavior_occurrences(DeclinesHook(), plan)
    assert unchanged is plan
    assert "event_binding" not in unchanged.request_scope["behavior_requirements"][0]


def test_selected_event_is_retained_through_canonical_behavior_materialization():
    from minecraft_mod_ai.construction_task import BehaviorRequirement
    event = "example.Events#SCHEDULED"
    row = {
        "behavior_id": "b1", "requirement_id": "r1",
        "intent": "Update an observed state", "source_quote": "Update state",
        "trigger": "An event occurs", "effects": "Write updated state",
        "event_binding": event,
    }
    materialized = BehaviorRequirement(**row)
    assert materialized.event_binding == event
    assert materialized.to_dict()["event_binding"] == event
    assert BehaviorRequirement(**materialized.to_dict()).event_binding == event
    legacy = {key: value for key, value in row.items() if key != "event_binding"}
    assert "event_binding" not in BehaviorRequirement(**legacy).to_dict()


def test_event_binding_survives_grounded_behavior_rehydration():
    """The implementation ledger must not drop the preselected inspected hook."""
    from minecraft_mod_ai.construction_planner import author_behavior_requirements

    source = "When a server condition changes, update its state"
    event = "example.Events#TICK"
    scope = {
        "requirements": [{
            "requirement_id": "r1", "statement": source,
        }],
        "behavior_requirements": [{
            "behavior_id": "b1", "requirement_id": "r1",
            "intent": "Update the observed state",
            "trigger": "When a server condition changes",
            "source_quote": source,
            "effects": "Update its state",
            "state_reads": [], "state_writes": [],
            "event_binding": event,
        }],
    }
    first = author_behavior_requirements(scope, router=None)
    assert first[0].event_binding == event
    persisted = first[0].to_dict()
    assert persisted["event_binding"] == event
    second = author_behavior_requirements({
        **scope, "behavior_requirements": [persisted],
    }, router=None)
    assert second[0].to_dict() == persisted


def test_verified_respawn_transfer_cannot_be_rebound_to_global_server(monkeypatch):
    from dataclasses import replace
    import minecraft_mod_ai.construction_behavior_state as mod
    monkeypatch.setattr(mod, "_rebind_state_stores", lambda plan, sections: plan.typed_plan_ir)
    server = "net.minecraft.server.MinecraftServer"
    event_id = "example.Events#GLOBAL_TICK"

    class Router:
        _mmm_callback_abi_preflight = {
            "events": [{
                "event_id": event_id, "event_owner": "example.Events",
                "event_field": "GLOBAL_TICK", "event_interface": "example.Events.Listener",
                "method": "tick", "parameters": [server], "return_type": "void",
                "type_parameters": [], "throws": [],
            }],
            "symbols": {server: {"kind": "CLASS", "owner": server, "access": 1}},
        }
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("A proven transfer owner is not a semantic guess")

    plan = _plan([_variable("current_phase", "player")])
    sections = copy.deepcopy(plan.structured_sections)
    sections["persistence"] = {
        "specification": {
            "transfers": [{
                "event": "respawn", "transfer_state_names": ["current_phase"],
            }],
        },
    }
    scoped = replace(plan, structured_sections=sections)
    # The original event does not carry a player identity. The planner
    # preserves the outstanding source/adapter obligation, not a global clone.
    unchanged = mod.bind_inspected_behavior_occurrences(Router(), scoped)
    assert unchanged is scoped
    b = copy.deepcopy(scoped.request_scope)
    b["behavior_requirements"][0]["event_binding"] = event_id
    with pytest.raises(ValueError, match="CALLBACK_PLAYER_TRANSFER_OWNER_OCCURRENCE_INCOMPATIBLE"):
        mod.rebind_unreachable_callback_state_owners(
            Router(), replace(scoped, request_scope=b))


def test_only_verified_respawn_event_family_constrains_per_player_transfer():
    from minecraft_mod_ai.construction_behavior_state import _respawn_transfer_state_names

    sections = {"persistence": {"specification": {"transfers": [
        {"event": "respawn", "transfer_state_names": ["health"]},
        {"event": "player_respawn", "transfer_state_names": ["inventory"]},
        {"event": "dimension_change", "transfer_state_names": ["world_region"]},
        {"event": "world_save", "transfer_state_names": ["world_timers"]},
    ]}}}
    assert _respawn_transfer_state_names(sections) == {"health", "inventory"}
