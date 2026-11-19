"""Default worksheet (kind/purpose/owner) can name new data safely."""
import pytest

from minecraft_mod_ai.runtime_source_authority import (
    explicitly_owned_design_data,
)
from minecraft_mod_ai.source_runtime_values import plan_runtime_value
from minecraft_mod_ai.runtime_source_graph import RuntimeSourceWorkRequired


def _behavior(*, name="phase_table", effect="Change the visible gameplay mode"):
    return {
        "behavior_id": "source-owner-generic",
        "requirement_id": "req-one",
        "source_quote": "Create an original set of phase settings for gameplay.",
        "intent": "Read the originally configured phase table",
        "trigger": "When the game mechanic activates",
        "effects": effect,
        "runtime_state_reads": [name],
        "runtime_state_writes": [],
    }


def _record(purpose, *, kind="configuration"):
    return [{
        "record_ref": "resources_and_ui.data_resources[0]",
        "record": {
            "source_requirement_id": "req-one",
            "kind": kind,
            "purpose": purpose,
            "owner": "original-feature",
        },
    }]


def test_valid_canonical_data_resource_can_bind_named_readonly_source():
    # This is what the NORMAL worksheet writes: no generated source_value_name
    # field, just the original kind/purpose/owner plus host-stamped owner ID.
    assert explicitly_owned_design_data(
        _behavior(), "phase_table", None,
        _record("Store phase table settings for the feature"))


def test_unrelated_only_resource_or_ambiguous_resource_does_not_prove_source():
    behavior = _behavior()
    assert not explicitly_owned_design_data(
        behavior, "phase_table", None,
        _record("Store unrelated transaction defaults"))
    assert not explicitly_owned_design_data(
        behavior, "phase_table", None,
        _record("Store phase table settings") +
        [{"record_ref": "resources_and_ui.data_resources[1]",
          "record": {**_record("Duplicate phase table defaults")[0]["record"]}}])


def test_source_mentioned_as_effect_target_remains_live():
    dynamic = _behavior(name="stamina",
                        effect="Stamina decreases while player runs")
    assert not explicitly_owned_design_data(
        dynamic, "stamina", None,
        _record("Store stamina settings for the feature"))
    assert not explicitly_owned_design_data(
        _behavior(name="phase_table", effect="Change phase table each tick"),
        "phase_table", None, _record("Store phase table settings"))


def test_original_configuration_without_declared_name_can_be_materialized():
    class Model:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            if data_name.startswith("design_data_nodes_"):
                return {
                    "root_kind": "map", "root_text": "",
                    "nodes": [
                        {"path": "/first", "kind": "integer", "text": "5"},
                        {"path": "/second", "kind": "integer", "text": "8"},
                    ],
                    "has_more": False,
                }
            raise AssertionError("Unexpected model operation " + data_name)

    b = _behavior()
    plan = plan_runtime_value(
        Model(), behavior=b, source_name="phase_table",
        callback_params=[{"name": "world", "type": "example.World"}],
        binding=None, source_records=_record("Store phase table settings"),
        symbols={}, strict_source=True, allow_source_authoring=True,
        required_java_type="java.util.Map",
    )
    assert plan["java_type"] == "java.util.Map"
    assert plan["provenance"] == "host_authored_design_data_unverified"
    assert "5L" in plan["expression"]


def test_dynamic_current_stamina_stays_blocked_even_with_named_resource():
    class NoStaticGeneration:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("runtime value cannot be static")
    b = _behavior(name="stamina",
                  effect="Stamina decreases while player runs")
    with pytest.raises(RuntimeSourceWorkRequired):
        plan_runtime_value(
            NoStaticGeneration(), behavior=b, source_name="stamina",
            callback_params=[{"name": "world", "type": "example.World"}],
            binding={"binding": "world_state",
                     "semantic_status": "host_classified_unbound_read",
                     "original_name": "stamina"},
            source_records=_record("Store stamina settings"),
            symbols={}, strict_source=True, allow_source_authoring=True,
            required_java_type="long",
        )



def test_dynamic_energy_not_static_even_if_effects_hide_actual_state_name():
    behavior = {
        "behavior_id": "energy-drain", "requirement_id": "req-one",
        "source_quote": (
            "Each game tick energy must decrease while running, "
            "even though energy settings exist."
        ),
        "intent": "Show current energy",
        "effects": "Decrease this counter during every tick.",
        "runtime_state_reads": ["energy"],
        "runtime_state_writes": [],
    }
    # Model-authored 'configuration' and missing write MUST NOT override
    # explicitly changing original user state.
    assert not explicitly_owned_design_data(
        behavior, "energy", None,
        _record("Energy settings for the original feature"),
    )


def test_original_cyclic_boundary_policy_can_be_static_without_gameplay_probe():
    behavior = {
        "behavior_id": "boundary-contract", "requirement_id": "req-one",
        "source_quote": "Change game behavior repeatedly at distinct boundaries.",
        "intent": "Store original boundary policy",
        "effects": "Run the next scripted action",
        "runtime_state_reads": ["configured_boundaries"],
        "runtime_state_writes": [],
    }
    assert explicitly_owned_design_data(
        behavior, "configured_boundaries", None,
        _record("Store configured boundaries policy", kind="registry"),
    )
