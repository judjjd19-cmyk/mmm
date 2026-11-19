"""Static design admission applies at every producer entry, not just strict builds."""
import pytest

from minecraft_mod_ai.runtime_source_authority import explicitly_owned_design_data
from minecraft_mod_ai.runtime_source_scheduler import (
    execute_missing_runtime_producer,
    SourceWorkExecutionBlocked,
)
from minecraft_mod_ai.runtime_source_graph import pending_runtime_source_work
from minecraft_mod_ai.source_runtime_values import plan_runtime_value


def _dynamic():
    return {
        "behavior_id": "energy-drain",
        "requirement_id": "req-original",
        "source_quote": (
            "In the game design, the energy configuration decreases "
            "on every game tick while running."
        ),
        "intent": "Show the live energy meter",
        "effects": "Decrease this counter on every tick",
        "runtime_state_reads": ["energy"],
        "runtime_state_writes": [],  # deliberate model omission
    }


def _records():
    return [{
        "record_ref": "resources_and_ui.data_resources[0]",
        "record": {
            "source_requirement_id": "req-original",
            "source_value_name": "energy",
            "kind": "configuration",
            "purpose": "Original energy settings",
        },
    }]


def test_same_source_mutation_overrides_model_configuration_label():
    assert not explicitly_owned_design_data(
        _dynamic(), "energy", None, _records())


def test_strict_authoring_never_promotes_legacy_preview_to_a_live_source():
    from minecraft_mod_ai.runtime_source_graph import RuntimeSourceWorkRequired
    seen = []
    class Router:
        def generate_structured_data(self, *args, **kwargs):
            seen.append(kwargs)
            raise AssertionError("No runtime source or immutable proof exists")

    # Only the *preview* API may create a speculative unverified configuration.
    # Real production MUST keep the missing state as source-work rather than
    # turning it into a compile-valid constant.
    with pytest.raises(RuntimeSourceWorkRequired):
        plan_runtime_value(
            Router(), behavior=_dynamic(), source_name="energy",
            callback_params=[{"name": "world", "type": "example.World"}],
            symbols={}, source_records=_records(),
            strict_source=True, allow_source_authoring=False,
        )
    assert seen == []


def test_direct_scheduler_allow_design_data_flag_cannot_override_source():
    behavior = _dynamic()
    graph = pending_runtime_source_work(
        behavior, "energy", required_java_type="long", binding=None,
        inspected_callback=[{"name": "world", "type": "example.World"}],
        source_record_refs=["resources_and_ui.data_resources[0]"],
    )
    class Router:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("No static generation permitted")
    with pytest.raises(SourceWorkExecutionBlocked):
        execute_missing_runtime_producer(
            graph, behavior=behavior, source_records=_records(),
            callback_params=[{"name": "world", "type": "example.World"}],
            symbols={"example.World": {
                "kind": "CLASS", "owner": "example.World", "access": 1,
            }}, router=Router(), allow_source_authoring=True,
            allow_design_data=True,
        )



def test_explicit_canonical_integer_is_not_runtime_energy_when_user_changes_it():
    from minecraft_mod_ai.runtime_source_graph import RuntimeSourceWorkRequired
    record = _records()
    record[0]["record"]["source_value"] = 100
    class NoModel:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("never invent live state data")

    with pytest.raises(RuntimeSourceWorkRequired):
        plan_runtime_value(
            NoModel(), behavior=_dynamic(), source_name="energy",
            callback_params=[{"name": "world", "type": "example.World"}],
            symbols={}, source_records=record,
            strict_source=True, required_java_type="long",
            allow_source_authoring=False,
        )


def test_cached_canonical_integer_must_revalidate_original_source_mutation():
    with pytest.raises(ValueError, match="CANONICAL_DATA_NOT_ORIGINAL_READONLY"):
        plan_runtime_value(
            None, behavior=_dynamic(), source_name="energy",
            callback_params=[{"name": "world", "type": "example.World"}],
            symbols={}, source_records=_records(),
            required_java_type="long", strict_source=True,
            prior_plan={"provenance": "bound_canonical_source_value_unverified",
                        "source_name": "energy", "java_type": "long",
                        "expression": "100L"},
        )
