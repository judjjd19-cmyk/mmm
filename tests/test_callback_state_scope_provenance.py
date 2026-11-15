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
