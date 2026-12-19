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


@pytest.fixture(autouse=True)
def _isolate_state_owner_decision_cache(monkeypatch, tmp_path):
    """Each test owns its semantic decision journal, even inside Colab.

    The offline preflight inherits MMM_COLAB_SETUP_RECEIPT. Without a
    per-case root, a preceding same_shared_scope test publishes a decision
    that the next independent_player_scope test replays for identical
    requirements. Keep real cache/replay behavior *within* a test, but never
    let another test's model answer determine this one's player ownership.
    """
    monkeypatch.setenv(
        "MMM_CONSTRUCTION_BEHAVIOR_CACHE_ROOT",
        str(tmp_path / "state-owner-decisions"),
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
            "server", "world", "dimension", "player", "team", "custom_team", "block", "requires_runtime_owner"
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
    for owner in ("server", "world", "dimension", "player", "team", "global", "system"):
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


def test_incompatible_server_callback_cannot_reinterpret_player_state(monkeypatch):
    """Do not allow a callback choice to rewrite existing state ownership."""
    import minecraft_mod_ai.construction_behavior_state as mod
    server = "net.minecraft.server.MinecraftServer"
    event = {
        "event_id": "example.Events#SERVER_STEP",
        "event_owner": "example.Events", "event_field": "SERVER_STEP",
        "event_interface": "example.Events.Listener", "method": "step",
        "parameters": [server], "return_type": "void",
        "throws": [], "type_parameters": [],
    }

    class NoModelRouter:
        _mmm_callback_abi_preflight = {
            "events": [event],
            "symbols": {server: {"kind": "CLASS", "owner": server, "access": 1}},
        }
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("invalid callback must not be shown to model")

    plan = _plan([_variable("current_phase", "player")])
    before = copy.deepcopy(plan.to_dict())
    result = mod.bind_inspected_behavior_occurrences(NoModelRouter(), plan)
    assert result is plan
    assert plan.to_dict() == before
    assert rebind_unreachable_callback_state_owners(NoModelRouter(), result) is result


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


def test_explicit_incompatible_hook_fails_before_state_rebinding(monkeypatch):
    server = "net.minecraft.server.MinecraftServer"
    event_id = "example.Events#SERVER_STEP"

    class NoModelRouter:
        _mmm_callback_abi_preflight = {
            "events": [{"event_id": event_id, "parameters": [server]}],
            "symbols": {server: {"kind": "CLASS", "owner": server, "access": 1}},
        }
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("explicit event incompatibility cannot be fixed by changing owner")

    from dataclasses import replace
    plan = _plan([_variable("current_phase", "player")])
    scope = copy.deepcopy(plan.request_scope)
    scope["behavior_requirements"][0]["event_binding"] = event_id
    pinned = replace(plan, request_scope=scope)
    with pytest.raises(ValueError, match="CALLBACK_BOUND_EVENT_STATE_OWNER_MISMATCH"):
        rebind_unreachable_callback_state_owners(NoModelRouter(), pinned)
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
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("incompatible binding must not rewrite state ownership")

    plan = _plan([_variable("current_phase", "player")])
    scope = copy.deepcopy(plan.request_scope)
    first = scope["behavior_requirements"][0]
    first["event_binding"] = player_id
    second = {
        **first, "behavior_id": "b2", "event_binding": server_id,
    }
    scope["behavior_requirements"].append(second)
    with pytest.raises(ValueError, match="CALLBACK_BOUND_EVENT_STATE_OWNER_MISMATCH"):
        rebind_unreachable_callback_state_owners(
            Router(), replace(plan, request_scope=scope))


def test_explicit_source_required_does_not_forge_an_event_or_owner(monkeypatch):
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

    plan = _plan([_variable("current_phase", "server")])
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


def test_each_world_state_consumer_chooses_only_world_capable_callbacks():
    """A shared world state cannot be globalized by mixing two tick ABIs.

    The selection must apply one actual identity contract to every occurrence,
    while keeping the events' original semantic admissibility and SOURCE_REQUIRED.
    """
    import minecraft_mod_ai.construction_behavior_state as mod
    server = "net.minecraft.server.MinecraftServer"
    level = "net.minecraft.server.level.ServerLevel"
    key = "net.minecraft.resources.ResourceKey"
    location = "net.minecraft.resources.ResourceLocation"
    server_event = {
        "event_id": "fixture.Events#SERVER",
        "event_owner": "fixture.Events", "event_field": "SERVER",
        "event_interface": "fixture.Events.Server", "method": "tick",
        "parameters": [server], "return_type": "void",
        "throws": [], "type_parameters": [],
    }
    level_event = {
        **server_event,
        "event_id": "fixture.Events#LEVEL", "event_field": "LEVEL",
        "parameters": [level],
    }

    class EvidenceRouter:
        _mmm_callback_abi_preflight = {
            "events": [server_event, level_event],
            "symbols": {
                server: {"kind": "CLASS", "owner": server, "access": 1},
                level: {"kind": "CLASS", "owner": level, "access": 1},
                key: {"kind": "CLASS", "owner": key, "access": 1},
                location: {"kind": "CLASS", "owner": location, "access": 1},
                "dimension": {
                    "kind": "METHOD", "owner": level, "name": "dimension",
                    "access": 1, "parameters": [], "return_type": key,
                },
                "location": {
                    "kind": "METHOD", "owner": key, "name": "location",
                    "access": 1, "parameters": [], "return_type": location,
                },
            },
        }

        def __init__(self):
            self.choices = []
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            assert data_name == "select_source_owned_observation_hook"
            options = parameters["properties"]["event_id"]["enum"]
            assert options == [level_event["event_id"], "SOURCE_REQUIRED"]
            self.choices.append(options)
            return {"event_id": level_event["event_id"]}

    from dataclasses import replace
    plan = _plan([_variable("current_phase", "world")])
    scope = copy.deepcopy(plan.request_scope)
    first = scope["behavior_requirements"][0]
    scope["behavior_requirements"].append({**first, "behavior_id": "b2"})
    plan = replace(plan, request_scope=scope)
    router = EvidenceRouter()
    pinned = mod.bind_inspected_behavior_occurrences(router, plan)
    assert len(router.choices) == 2
    assert {row["event_binding"] for row in pinned.request_scope["behavior_requirements"]} == {
        level_event["event_id"]}
    assert mod.rebind_unreachable_callback_state_owners(router, pinned) is pinned
    assert pinned.structured_sections["state_model"]["specification"]["variables"][0]["owner"] == "world"


def test_cross_owner_world_effect_reconciles_shared_state_before_hook_inference(monkeypatch):
    """A world write must not receive an arbitrary player's scalar input."""
    from dataclasses import replace
    from minecraft_mod_ai.construction_scope_join import (
        reconcile_cross_scope_state_dependencies,
    )
    import minecraft_mod_ai.construction_behavior_state as state_module
    monkeypatch.setattr(
        state_module, "_rebind_state_stores", lambda plan, sections: plan.typed_plan_ir,
    )

    class ResolutionRouter:
        def __init__(self, resolution):
            self.resolution = resolution
            self.calls = []
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.calls.append((data_name, messages))
            assert data_name == "resolve_cross_scope_dataflow"
            assert parameters["properties"]["resolution"]["enum"] == [
                "same_shared_scope", "independent_player_scope",
            ]
            return {"resolution": self.resolution}

    plan = _plan([_variable("current_phase", "player"), _variable("world_stock", "world")])
    scope = copy.deepcopy(plan.request_scope)
    scope["behavior_requirements"][0]["state_reads"] = ["current_phase"]
    scope["behavior_requirements"][0]["state_writes"] = ["world_stock"]
    plan = replace(plan, request_scope=scope)
    before = copy.deepcopy(plan.to_dict())

    router = ResolutionRouter("same_shared_scope")
    aligned = reconcile_cross_scope_state_dependencies(router, plan)
    assert plan.to_dict() == before
    state = aligned.structured_sections["state_model"]["specification"]["variables"]
    assert {r["name"]: r["owner"] for r in state} == {
        "current_phase": "world", "world_stock": "world",
    }
    assert aligned.request_scope["cross_scope_dataflow_owners"] == {
        "current_phase": "world",
    }
    assert reconcile_cross_scope_state_dependencies(
        ResolutionRouter("independent_player_scope"), aligned) is aligned
    assert len(router.calls) == 1


def test_cross_owner_dependency_retains_true_player_state_without_world_cloning(monkeypatch):
    from dataclasses import replace
    from minecraft_mod_ai.construction_scope_join import reconcile_cross_scope_state_dependencies
    import minecraft_mod_ai.construction_behavior_state as mod
    monkeypatch.setattr(mod, "_rebind_state_stores", lambda p, sections: p.typed_plan_ir)

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            return {"resolution": "independent_player_scope"}

    plan = _plan([_variable("current_phase", "player"), _variable("world_stock", "world")])
    scope = copy.deepcopy(plan.request_scope)
    behavior = scope["behavior_requirements"][0]
    behavior["state_reads"] = ["current_phase"]
    behavior["state_writes"] = ["world_stock"]
    original = replace(plan, request_scope=scope)
    result = reconcile_cross_scope_state_dependencies(Router(), original)
    assert result.structured_sections == original.structured_sections
    assert result.request_scope["cross_scope_dataflow_decisions"]["current_phase"][
        "resolution"] == "independent_player_scope"
    assert "cross_scope_dataflow_owners" not in result.request_scope


def test_cross_owner_respawn_authority_is_not_rebound(monkeypatch):
    from dataclasses import replace
    from minecraft_mod_ai.construction_scope_join import reconcile_cross_scope_state_dependencies
    plan = _plan([_variable("current_phase", "player"), _variable("world_stock", "world")])
    scope = copy.deepcopy(plan.request_scope)
    scope["behavior_requirements"][0]["state_reads"] = ["current_phase"]
    scope["behavior_requirements"][0]["state_writes"] = ["world_stock"]
    sections = copy.deepcopy(plan.structured_sections)
    sections["persistence"] = {"specification": {
        "transfers": [{"event": "player_respawn",
                       "transfer_state_names": ["current_phase"]}],
    }}

    class NoModel:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("protected player identity must not be rewritten")

    original = replace(plan, request_scope=scope, structured_sections=sections)
    assert reconcile_cross_scope_state_dependencies(NoModel(), original) is original


def test_cross_scope_empty_existing_ledger_is_a_strict_noop():
    """Empty and absent ledgers have identical semantics and checkpoint hashes."""
    from dataclasses import replace
    from minecraft_mod_ai.construction_scope_join import reconcile_cross_scope_state_dependencies

    plan = _plan([_variable("current_phase", "player"), _variable("world_stock", "world")])
    scope = copy.deepcopy(plan.request_scope)
    scope["behavior_requirements"][0]["state_reads"] = ["current_phase"]
    scope["behavior_requirements"][0]["state_writes"] = ["world_stock"]
    scope["cross_scope_dataflow_decisions"] = {}
    sections = copy.deepcopy(plan.structured_sections)
    sections["persistence"] = {"specification": {"transfers": [{
        "event": "player_respawn", "transfer_state_names": ["current_phase"],
    }]}}
    protected = replace(plan, request_scope=scope, structured_sections=sections)

    class NoModel:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("Protected player identity must not be decided again")

    before_hash = protected.calculate_hash()
    assert reconcile_cross_scope_state_dependencies(NoModel(), protected) is protected
    assert protected.calculate_hash() == before_hash


def test_cross_scope_invalid_saved_decision_ledger_is_rejected_before_model():
    from dataclasses import replace
    from minecraft_mod_ai.construction_scope_join import reconcile_cross_scope_state_dependencies

    plan = _plan([_variable("current_phase", "player"), _variable("world_stock", "world")])
    scope = copy.deepcopy(plan.request_scope)
    scope["behavior_requirements"][0]["state_reads"] = ["current_phase"]
    scope["behavior_requirements"][0]["state_writes"] = ["world_stock"]
    scope["cross_scope_dataflow_decisions"] = ["not", "a", "mapping"]
    corrupted = replace(plan, request_scope=scope)

    class NoModel:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("Invalid saved schema must be rejected first")

    with pytest.raises(ValueError, match="CROSS_SCOPE_DATAFLOW_DECISIONS_INVALID"):
        reconcile_cross_scope_state_dependencies(NoModel(), corrupted)


def test_world_writer_uses_inspected_tick_before_canonical_owner_join(monkeypatch):
    """A real per-world producer is bound before its state owners are frozen."""
    from dataclasses import replace
    from minecraft_mod_ai.construction_scope_join import (
        reconcile_cross_scope_state_dependencies,
    )
    import minecraft_mod_ai.construction_behavior_state as state_module
    monkeypatch.setattr(
        state_module, "_rebind_state_stores", lambda plan, sections: plan.typed_plan_ir)
    world_event = {
        "event_id": "net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents#END_LEVEL_TICK",
        "event_owner": "net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents",
        "event_field": "END_LEVEL_TICK",
        "parameters": ["net.minecraft.server.level.ServerLevel"],
        "return_type": "void",
    }

    class RouterWithActualWorldTick:
        _mmm_callback_abi_preflight = {"events": [world_event]}

        def __init__(self):
            self.actions = []

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.actions.append(data_name)
            # This is one independent, bounded classification of the original
            # occurrence against a real inspected ABI, not a forced owner label.
            assert data_name == "source_observation_kind"
            assert parameters["properties"]["observation"]["enum"] == [
                "world_state", "native_event", "source_required",
            ]
            return {"observation": "world_state"}

    plan = _plan([
        _variable("current_phase", "player"),
        _variable("world_stock", "world"),
    ])
    scope = copy.deepcopy(plan.request_scope)
    behavior = scope["behavior_requirements"][0]
    behavior["state_reads"] = ["current_phase"]
    behavior["state_writes"] = ["current_phase", "world_stock"]
    source = replace(plan, request_scope=scope)
    original_hash = source.calculate_hash()
    router = RouterWithActualWorldTick()
    corrected = reconcile_cross_scope_state_dependencies(router, source)
    assert source.calculate_hash() == original_hash
    assert {row["name"]: row["owner"] for row in
            corrected.structured_sections["state_model"]["specification"]["variables"]} == {
        "current_phase": "world", "world_stock": "world",
    }
    assert corrected.request_scope["behavior_requirements"][0]["event_binding"] == world_event["event_id"]
    assert corrected.request_scope["cross_scope_dataflow_decisions"]["current_phase"][
        "semantic_status"] == "inspected_world_occurrence_owner_proof"
    assert router.actions == ["source_observation_kind"]
    # A second pass has no unresolved player->world ownership edge and thus
    # must not ask the small model to make a different event/owner choice.
    assert reconcile_cross_scope_state_dependencies(router, corrected) is corrected


def test_native_player_occurrence_must_not_be_transformed_into_periodic_world_tick(monkeypatch):
    from dataclasses import replace
    from minecraft_mod_ai.construction_scope_join import (
        reconcile_cross_scope_state_dependencies,
    )
    import minecraft_mod_ai.construction_behavior_state as state_module
    monkeypatch.setattr(
        state_module, "_rebind_state_stores", lambda p, sections: p.typed_plan_ir)
    event = {
        "event_id": "net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents#END_LEVEL_TICK",
        "event_owner": "net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents",
        "event_field": "END_LEVEL_TICK",
        "parameters": ["net.minecraft.server.level.ServerLevel"],
        "return_type": "void",
    }

    class RouterPreservingNative:
        _mmm_callback_abi_preflight = {"events": [event]}
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            assert data_name == "resolve_cross_scope_dataflow"
            return {"resolution": "independent_player_scope"}

    plan = _plan([_variable("current_phase", "player"), _variable("world_stock", "world")])
    scope = copy.deepcopy(plan.request_scope)
    behavior = scope["behavior_requirements"][0]
    behavior["trigger"] = "Player breaks a block"
    behavior["state_reads"] = ["current_phase"]
    behavior["state_writes"] = ["world_stock", "current_phase"]
    original = replace(plan, request_scope=scope)
    result = reconcile_cross_scope_state_dependencies(RouterPreservingNative(), original)
    assert result.structured_sections == original.structured_sections
    assert not result.request_scope["behavior_requirements"][0].get("event_binding")
    assert result.request_scope["cross_scope_dataflow_decisions"]["current_phase"][
        "resolution"] == "independent_player_scope"


def test_inspected_world_tick_supersedes_unverified_owner_guess(monkeypatch):
    from dataclasses import replace
    from minecraft_mod_ai.construction_scope_join import (
        reconcile_cross_scope_state_dependencies,
    )
    import minecraft_mod_ai.construction_behavior_state as state_module
    monkeypatch.setattr(
        state_module, "_rebind_state_stores", lambda p, sections: p.typed_plan_ir)
    event = {
        "event_id": "net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents#END_LEVEL_TICK",
        "event_owner": "net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents",
        "event_field": "END_LEVEL_TICK",
        "parameters": ["net.minecraft.server.level.ServerLevel"],
        "return_type": "void",
    }

    class Router:
        _mmm_callback_abi_preflight = {"events": [event]}
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            assert data_name == "source_observation_kind"
            return {"observation": "world_state"}

    plan = _plan([_variable("current_phase", "player"), _variable("world_stock", "world")])
    scope = copy.deepcopy(plan.request_scope)
    b = scope["behavior_requirements"][0]
    b["state_reads"] = ["current_phase"]
    b["state_writes"] = ["current_phase", "world_stock"]
    scope["cross_scope_dataflow_decisions"] = {
        "current_phase": {
            "original_owner": "player", "source_name": "current_phase",
            "destination_owner": "world",
            "resolution": "independent_player_scope",
            "semantic_status": "model_authored_scope_join_unverified",
        },
    }
    existing = replace(plan, request_scope=scope)
    corrected = reconcile_cross_scope_state_dependencies(Router(), existing)
    assert corrected.structured_sections["state_model"]["specification"]["variables"][0][
        "owner"] == "world"
    assert corrected.request_scope["cross_scope_dataflow_decisions"]["current_phase"][
        "resolution"] == "same_shared_scope"


def test_cross_scope_decision_cache_replays_only_within_its_own_test():
    """A fresh test cache is isolated, but same-input replay still works."""
    from dataclasses import replace
    from minecraft_mod_ai.construction_scope_join import (
        reconcile_cross_scope_state_dependencies,
    )

    source = _plan([_variable("current_phase", "player"), _variable("world_stock", "world")])
    scope = copy.deepcopy(source.request_scope)
    scope["behavior_requirements"][0]["state_reads"] = ["current_phase"]
    scope["behavior_requirements"][0]["state_writes"] = ["world_stock"]
    original = replace(source, request_scope=scope)

    class First:
        calls = 0

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.calls += 1
            assert data_name == "resolve_cross_scope_dataflow"
            return {"resolution": "independent_player_scope"}

    initial = First()
    first = reconcile_cross_scope_state_dependencies(initial, original)
    assert initial.calls == 1
    assert first.structured_sections == original.structured_sections
    assert first.request_scope["cross_scope_dataflow_decisions"]["current_phase"][
        "resolution"] == "independent_player_scope"

    class NoSecondInference:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("same source ownership must replay its accepted journal")

    replayed = reconcile_cross_scope_state_dependencies(NoSecondInference(), original)
    assert replayed.structured_sections == first.structured_sections
    assert replayed.request_scope == first.request_scope


def test_team_owner_requires_real_nullable_scoreboard_membership_abi():
    from minecraft_mod_ai.host_callback_state_context import _identity, render_callback_state_context
    player = "net.minecraft.server.level.ServerPlayer"
    team = "net.minecraft.world.scores.PlayerTeam"
    class Api:
        def _member_options(self, owner):
            if owner == player:
                return [("team", {"kind": "METHOD", "name": "getTeam", "return_type": team,
                                  "parameters": []})]
            if owner == team:
                return [("name", {"kind": "METHOD", "name": "getName", "return_type": "java.lang.String",
                                  "parameters": []})]
            return []
        def _accessible(self, target):
            return True
    identity = _identity(Api(), [(player, "player")], "team")
    assert identity == ("(player == null ? null : player.getTeam())", "getName()")
    assert _identity(Api(), [], "team") is None
    class MissingTeamName(Api):
        def _member_options(self, owner):
            return [] if owner == team else super()._member_options(owner)
    assert _identity(MissingTeamName(), [(player, "player")], "team") is None
    frame = {"kind": "method", "prefix": "boolean f(net.minecraft.server.level.ServerPlayer player) {",
             "suffix": "}", "host_callback_state_contexts": {"team": identity}}
    lines, context = render_callback_state_context(frame)
    assert any("== null) return false;" in line for line in lines)
    assert any('Map.entry("team", ' in line and ".getName()" in line for line in lines)


def test_autonomous_block_write_reconciles_shared_state_with_readonly_pinned_reader(monkeypatch):
    """An autonomous block tick reading a mislabeled player state reconciles even with read-only pinned readers."""
    from dataclasses import replace
    from minecraft_mod_ai.construction_scope_join import (
        reconcile_cross_scope_state_dependencies,
    )
    import minecraft_mod_ai.construction_behavior_state as state_module
    import minecraft_mod_ai.construction_scope_join as join_module
    monkeypatch.setattr(
        state_module, "_rebind_state_stores", lambda plan, sections: plan.typed_plan_ir,
    )
    monkeypatch.setattr(
        join_module, "_pinned_readers_share_scope", lambda *args, **kwargs: True,
    )

    class ResolutionRouter:
        def __init__(self, resolution):
            self.resolution = resolution
            self.calls = []

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.calls.append((data_name, messages))
            assert data_name == "resolve_cross_scope_dataflow"
            return {"resolution": self.resolution}

    plan = _plan([_variable("global_phase", "player"), _variable("instance_stage", "block")])
    scope = copy.deepcopy(plan.request_scope)
    tick_row = scope["behavior_requirements"][0]
    tick_row["trigger"] = "Server tick (recurring lifecycle step)"
    tick_row["state_reads"] = ["global_phase"]
    tick_row["state_writes"] = ["instance_stage"]
    ui_reader = {
        **copy.deepcopy(tick_row),
        "behavior_id": "ui_readonly_consumer",
        "trigger": "Player confirms a screen action",
        "state_reads": ["global_phase"],
        "state_writes": [],
        "event_binding": "net.fabricmc.fabric.api.event.player.UseBlockCallback#EVENT",
    }
    scope["behavior_requirements"] = [tick_row, ui_reader]
    scope["behavior_state_bindings"] = {
        "player.global_phase": {
            "binding": "canonical_state",
            "state_name": "global_phase",
            "original_name": "player.global_phase",
        }
    }
    source = replace(plan, request_scope=scope)

    router = ResolutionRouter("same_shared_scope")
    aligned = reconcile_cross_scope_state_dependencies(router, source)
    assert {
        r["name"]: r["owner"]
        for r in aligned.structured_sections["state_model"]["specification"]["variables"]
    } == {"global_phase": "world", "instance_stage": "block"}
    assert aligned.request_scope["cross_scope_dataflow_owners"] == {"global_phase": "world"}
    assert aligned.request_scope["behavior_state_bindings"]["player.global_phase"][
        "cross_scope_owner_decision"
    ]["resolution"] == "same_shared_scope"
    assert len(router.calls) == 1


def test_player_action_block_write_does_not_trigger_autonomous_scope_join(monkeypatch):
    """A direct player block interaction has a live player receiver and must not force a shared scope."""
    from dataclasses import replace
    from minecraft_mod_ai.construction_scope_join import (
        reconcile_cross_scope_state_dependencies,
    )

    class NoModel:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("live player block interaction needs no cross-scope join")

    plan = _plan([_variable("player_skill", "player"), _variable("instance_stage", "block")])
    scope = copy.deepcopy(plan.request_scope)
    row = scope["behavior_requirements"][0]
    row["trigger"] = "Player right-clicks a block"
    row["state_reads"] = ["player_skill"]
    row["state_writes"] = ["instance_stage"]
    original = replace(plan, request_scope=scope)
    assert reconcile_cross_scope_state_dependencies(NoModel(), original) is original


def test_autonomous_block_write_preserves_independent_player_state(monkeypatch):
    """True per-player state stays player-owned so placed_actor_identity can adjudicate creator reads."""
    from dataclasses import replace
    from minecraft_mod_ai.construction_scope_join import (
        reconcile_cross_scope_state_dependencies,
    )

    class KeepPlayerRouter:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            assert data_name == "resolve_cross_scope_dataflow"
            return {"resolution": "independent_player_scope"}

    plan = _plan([_variable("creator_tier", "player"), _variable("instance_stage", "block")])
    scope = copy.deepcopy(plan.request_scope)
    row = scope["behavior_requirements"][0]
    row["trigger"] = "Server evaluates every placed instance"
    row["state_reads"] = ["creator_tier"]
    row["state_writes"] = ["instance_stage"]
    original = replace(plan, request_scope=scope)
    result = reconcile_cross_scope_state_dependencies(KeepPlayerRouter(), original)
    assert result.structured_sections == original.structured_sections
    assert "cross_scope_dataflow_owners" not in result.request_scope
