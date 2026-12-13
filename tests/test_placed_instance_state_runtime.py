"""The physical state transport uses the actual bound block entity, not a second map."""
import pytest

from minecraft_mod_ai.placed_instance_state_runtime import validate_fields, bind_state_runtime, registry_members
from minecraft_mod_ai.production_state_compiler import render_production_state_java
from minecraft_mod_ai.host_block_entity_shell import basic_block_entity_candidate_contract


def variables():
    return [
        {"name": "phase", "owner": "block", "type": "int", "unit": "unitless", "default": "0", "domain": "0 to 3"},
        {"name": "ready", "owner": "block", "type": "boolean", "unit": "unitless", "default": "false", "domain": "boolean"},
        {"name": "player_points", "owner": "player", "type": "int", "unit": "unitless", "default": "0", "domain": "nonnegative"},
    ]


def test_exact_fields_and_host_mold():
    assert validate_fields(["ready", "phase"], variables()) == ("phase", "ready")
    for fields in (["missing"], ["player_points"], ["phase", "phase"]):
        with pytest.raises(ValueError):
            validate_fields(fields, variables())
    section = {"specification": {"variables": variables()}}
    ordinary = render_production_state_java(section, package_name="example")
    placed = render_production_state_java(section, package_name="example", placed_fields=["phase", "ready"])
    assert "runPlacedState(" not in ordinary
    assert 'java.util.Set.of("phase", "ready")' in placed
    assert "PLACED_STATE_LIVE_OWNER_REQUIRED" in placed
    assert "PLACED_STATE_EXPORT_FORBIDDEN" in placed
    assert "PLACED_STATE_IMPORT_FORBIDDEN" in placed
    assert "commit.accept(after, java.util.Map.copyOf(encoded));" in placed
    assert "$mmmPlacedActive.remove();" in placed
    with pytest.raises(ValueError, match="CANONICAL_MOLD_DRIFT"):
        bind_state_runtime("class Fake {}", ["phase"], variables())


def test_bound_registry_persistence_and_exact_type_set():
    mold = basic_block_entity_candidate_contract(package_name="example.generated", class_name="Storage",
        mod_id="example", subject="storage", minecraft_version="26.2",
        bound_block_subjects=("first", "second"))["render_mold"]
    assert mold.count('output.store("mmmPlacedState"') == 1
    assert mold.count('input.read("mmmPlacedState"') == 1
    assert "actual != BLOCK_0 && actual != BLOCK_1" in mold
    assert "java.util.Map.copyOf(instance.mmmPlacedState)" in mold
    assert "instance.setChanged();" in mold
    assert "actual != BLOCK" in registry_members(1)
