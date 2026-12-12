"""Native Minecraft state must never become disconnected persisted scalars."""

import pytest

from minecraft_mod_ai.construction_behavior_state import (
    _runtime_owned_state_reference,
    _validate_replayed_binding,
    reconcile_behavior_state,
)
from test_construction_behavior_state import BindingRouter, plan, variable


@pytest.mark.parametrize("name", [
    "Player health", "player health", "alien.health", "Alien entity health",
    "player hunger", "Weapon durability", "player armor durability",
    "Combat damage", "player.weapon_damage", "player position",
    "player.inventory.currency", "current world", "game mode", "alien.alive",
    "Combat particles and effects", "available planets",
])
def test_native_state_is_classified_as_live_runtime(name):
    assert _runtime_owned_state_reference(name)
    router = BindingRouter()
    resolved = reconcile_behavior_state(router, plan(reads=[name], writes=[name]))
    behavior = resolved.request_scope["behavior_requirements"][0]
    assert behavior["state_reads"] == []
    assert behavior["state_writes"] == []
    assert behavior["runtime_state_reads"] == [name]
    assert behavior["runtime_state_writes"] == [name]
    assert resolved.request_scope["behavior_state_bindings"][name]["semantic_status"] == "host_native_runtime_owner"
    assert router.calls == []
    assert resolved.structured_sections["state_model"]["specification"]["variables"] == [variable()]


@pytest.mark.parametrize("name", [
    "ship_performance_level", "crew_level", "credits", "custom_ship_power",
    "spacecraft_construction_progress", "weapon_level",
])
def test_custom_state_is_not_reclassified_as_vanilla(name):
    assert not _runtime_owned_state_reference(name)


def test_stale_native_scalar_binding_is_rejected_even_if_previously_saved():
    with pytest.raises(ValueError, match="BEHAVIOR_STATE_NATIVE_RUNTIME_OWNER_NOT_SCALAR"):
        _validate_replayed_binding("Player health", {
            "original_name": "Player health", "binding": "new_scalar_state",
            "state_name": "state_unsafe",
            "variable": {"name": "state_unsafe", "owner": "player"},
        }, [variable()])



def test_saved_legacy_native_scalar_is_migrated_without_reusing_fake_health():
    import hashlib

    original_name = "Player health"
    shadow = "state_" + hashlib.sha256(original_name.encode()).hexdigest()[:20]
    record = {"name": shadow, "owner": "player", "type": "int", "unit": "health",
              "default": "20", "domain": "nonnegative"}
    original = plan(reads=[shadow], writes=[shadow],
                    variables=[variable(), record])
    original.request_scope["behavior_state_bindings"] = {original_name: {
        "original_name": original_name, "binding": "new_scalar_state",
        "state_name": shadow, "variable": record,
        "semantic_status": "model_authored_unverified",
    }}
    before = original.to_dict()
    resolved = reconcile_behavior_state(BindingRouter(), original)
    assert original.to_dict() == before
    assert resolved.structured_sections["state_model"]["specification"]["variables"] == [variable()]
    behavior = resolved.request_scope["behavior_requirements"][0]
    assert behavior["state_reads"] == behavior["state_writes"] == []
    assert behavior["runtime_state_reads"] == behavior["runtime_state_writes"] == [original_name]
    assert resolved.request_scope["behavior_state_bindings"][original_name]["binding"] == "world_state"
    assert reconcile_behavior_state(BindingRouter(), resolved).to_dict() == resolved.to_dict()


def test_saved_native_scalar_migration_rejects_unrelated_declaration():
    import hashlib

    original_name = "Player health"
    shadow = "state_" + hashlib.sha256(original_name.encode()).hexdigest()[:20]
    original = plan(writes=[shadow], variables=[
        variable(), variable(shadow, "int", "9"),
    ])
    original.request_scope["behavior_state_bindings"] = {original_name: {
        "original_name": original_name, "binding": "new_scalar_state",
        "state_name": shadow, "variable": variable(shadow, "int", "20"),
    }}
    with pytest.raises(ValueError, match="BEHAVIOR_STATE_NATIVE_SCALAR_MIGRATION_UNSAFE"):
        reconcile_behavior_state(BindingRouter(), original)


def test_native_clock_is_never_detached_configuration():
    from minecraft_mod_ai.construction_behavior_state import (
        _runtime_owned_state_reference,
    )
    for name in ("game_time", "world_time", "server_tick_count",
                 "current_game_ticks", "level_time"):
        assert _runtime_owned_state_reference(name), name
    for name in ("season_start_times", "configured_schedule", "custom_clock_table"):
        assert not _runtime_owned_state_reference(name), name

@pytest.mark.parametrize("owner,field", [
    ("world", "current_phase"),
    ("world", "active_work_order"),
    ("world", "resource_quota"),
    ("player", "health_bonus"),
    ("server", "tick_budget"),
    ("block", "position_offset"),
    ("team", "damage_multiplier"),
])
def test_declared_scoped_fields_are_not_classified_by_keyword(owner, field):
    ref = owner + "." + field
    declared = variable(field, "int") | {"owner": owner}
    original = plan(reads=[ref, field], writes=[ref], variables=[declared])
    router = BindingRouter()
    resolved = reconcile_behavior_state(router, original)
    b = resolved.request_scope["behavior_requirements"][0]
    assert b["state_reads"] == b["state_writes"] == [field]
    assert not b.get("runtime_state_reads")
    assert not b.get("runtime_state_writes")
    assert resolved.structured_sections == original.structured_sections
    assert resolved.request_scope["behavior_state_bindings"][ref]["state_name"] == field
    assert router.calls == []
    assert reconcile_behavior_state(BindingRouter(), resolved).to_dict() == resolved.to_dict()


def test_historical_false_native_classification_recovers_declared_field():
    reference = "world.current_phase"
    declared = variable("current_phase", "string", "idle") | {"owner": "world"}
    original = plan(variables=[declared])
    b = original.request_scope["behavior_requirements"][0]
    b["runtime_state_reads"] = [reference]
    original.request_scope["behavior_state_bindings"] = {reference: {
        "original_name": reference, "binding": "world_state", "observation": reference,
        "semantic_status": "host_native_runtime_owner",
    }}
    before = original.to_dict()
    router = BindingRouter()
    fixed = reconcile_behavior_state(router, original)
    b = fixed.request_scope["behavior_requirements"][0]
    assert b["state_reads"] == ["current_phase"]
    assert b["runtime_state_reads"] == []
    assert fixed.request_scope["behavior_state_bindings"][reference]["binding"] == "canonical_state"
    assert original.to_dict() == before
    assert not router.calls


def test_explicitly_pinned_native_observation_keeps_its_owner():
    reference = "world.current_phase"
    declared = variable("current_phase", "string", "idle") | {"owner": "world"}
    original = plan(variables=[declared])
    original.request_scope["behavior_requirements"][0]["runtime_state_reads"] = [reference]
    original.request_scope["behavior_state_bindings"] = {reference: {
        "original_name": reference, "binding": "world_state", "observation": reference,
        "semantic_status": "host_native_runtime_owner", "verified_symbol_ref": "inspected:phase",
    }}
    resolved = reconcile_behavior_state(BindingRouter(), original)
    b = resolved.request_scope["behavior_requirements"][0]
    assert b["state_reads"] == []
    assert b["runtime_state_reads"] == [reference]


@pytest.mark.parametrize("reference", [
    "world.game_time", "world.current_game_time", "server.tick_count",
    "player.health", "player.inventory", "entity.position", "item.durability",
    "block.position", "game.mode", "player.inventory.currency",
])
def test_native_paths_do_not_author_disconnected_state(reference):
    assert _runtime_owned_state_reference(reference)
    router = BindingRouter()
    result = reconcile_behavior_state(router, plan(reads=[reference], writes=[reference]))
    b = result.request_scope["behavior_requirements"][0]
    assert b["state_reads"] == b["state_writes"] == []
    assert b["runtime_state_reads"] == b["runtime_state_writes"] == [reference]
    assert router.calls == []


def test_declared_writer_and_qualified_reader_share_new_field():
    ref = "world.current_phase"
    # The qualified writer is an explicit host-owned declaration. The
    # model no longer chooses between a live observation and a stored field.
    router = BindingRouter([{"type": "string"},
                            {"unit": "unitless"}, {"default": "idle"}, {"domain": "idle|active"}])
    result = reconcile_behavior_state(router, plan(reads=["CurrentPhase"], writes=[ref]))
    b = result.request_scope["behavior_requirements"][0]
    assert b["state_reads"] == b["state_writes"] == ["current_phase"]
    state = result.structured_sections["state_model"]["specification"]["variables"]
    assert state[-1]["name"] == "current_phase" and state[-1]["owner"] == "world"
    assert reconcile_behavior_state(BindingRouter(), result).to_dict() == result.to_dict()
