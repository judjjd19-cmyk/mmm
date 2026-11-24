"""Generic sampled-condition activation, without lexical trigger classifiers."""
import pytest

from minecraft_mod_ai.host_tick_activation import select_sampled_activation

_TICKS = "net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents"


def event(field="END_LEVEL_TICK"):
    return {
        "event_id": _TICKS + "#" + field, "event_owner": _TICKS,
        "event_field": field, "return_type": "void",
        "parameters": ["net.minecraft.server.level.ServerLevel"],
    }


def runtime(name="sample"):
    return [{"name": name, "type": "long",
             "observation": "source_observation", "producer_value_ref": "v2"}]


class Choices:
    def __init__(self, activation):
        self.activation = activation
        self.calls = []
    def generate_structured_data(self, role, messages, *, data_name, parameters):
        self.calls.append((role, messages, data_name, parameters))
        modes = parameters["properties"]["activation"]["enum"]
        assert modes[:2] == ["on_rising_edge", "while_true"]
        assert modes[-1] == "SOURCE_UNRESOLVED"
        return {"activation": self.activation}


@pytest.mark.parametrize("mode", ["on_rising_edge", "while_true"])
@pytest.mark.parametrize("trigger", [
    "When a numeric limit becomes satisfied",
    "The controller keeps updating while enabled",
    "조건의 상태가 변하면 실행",
])
def test_host_observation_semantics_are_explicit_and_do_not_parse_words(mode, trigger):
    router = Choices(mode)
    chosen = select_sampled_activation(
        router, {"behavior_id": "b1", "trigger": trigger,
                 "source_quote": trigger, "effects": "Perform source effect"},
        event(), runtime())
    assert chosen == mode
    assert len(router.calls) == 1


def test_unknown_sampled_activation_does_not_guess_fallback():
    router = Choices("SOURCE_UNRESOLVED")
    with pytest.raises(ValueError, match="CALLBACK_SAMPLED_ACTIVATION_SEMANTICS_REQUIRED"):
        select_sampled_activation(router, {
            "behavior_id": "b1", "trigger": "condition",
        }, event(), runtime())


def test_typed_cycle_uses_sample_value_dedup_and_no_model_reclassification():
    class Never:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("cycle contract already fixes crossing semantics")
    typed = [*runtime(), {
        "name": "schedule", "type": "java.util.Map", "observation": "data",
        "source_contract": "mmm/cyclic-clock-boundaries-v1",
    }]
    assert select_sampled_activation(Never(), {"behavior_id": "b1"}, event(), typed) == "once_per_sample_value"


def test_without_sampled_input_or_real_tick_listener_no_mode_is_invented():
    class Never:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("unsampled event is not an edge-condition planner task")
    assert select_sampled_activation(Never(), {"behavior_id": "b1"}, event(), []) == "while_true"
    assert select_sampled_activation(Never(), {"behavior_id": "b1"},
        {**event(), "event_owner": "example.OtherEvent"}, runtime()) == "while_true"


def test_activation_checkpoint_identity_changes_with_effect_and_trigger():
    class NamingRouter(Choices):
        pass
    router = NamingRouter("while_true")
    b = {"behavior_id": "stable-id", "trigger": "Initial occurrence",
         "source_quote": "Same origin", "effects": "run exactly once"}
    select_sampled_activation(router, b, event(), runtime())
    b = {**b, "effects": "run each sample"}
    select_sampled_activation(router, b, event(), runtime())
    b = {**b, "trigger": "A different source condition"}
    select_sampled_activation(router, b, event(), runtime())
    names = [call[2] for call in router.calls]
    assert len(names) == len(set(names)) == 3


def test_host_generated_sampled_mixin_reuses_same_edge_semantics_as_native_tick():
    source = {
        "event_id": "example.source.MmmEvent123#EVENT",
        "event_owner": "example.source.MmmEvent123",
        "event_field": "EVENT",
        "parameters": ["net.minecraft.server.level.ServerLevel",
                       "java.util.function.BooleanSupplier"],
        "return_type": "void",
        "provenance": "verified_source_site_mixin",
        "source_site_ref": "net.minecraft.server.level.ServerLevel#tick(Ljava/util/function/BooleanSupplier;)V",
        "sampled_state_tick": True,
    }
    router = Choices("on_rising_edge")
    assert select_sampled_activation(
        router, {"behavior_id": "season", "trigger": "Game time crosses a boundary"},
        source, runtime("game_time")) == "on_rising_edge"
    assert len(router.calls) == 1


def test_generated_sampled_mixin_cyclic_schedule_is_deduplicated():
    source = {
        **event(), "event_owner": "example.MixinEvent",
        "provenance": "verified_source_site_mixin",
        "source_site_ref": "net.minecraft.server.level.ServerLevel#tick",
        "sampled_state_tick": True,
    }
    class Never:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("cyclic sample should use host-owned identity")
    typed = [*runtime("game_time"), {
        "name": "schedule", "type": "java.util.Map",
        "observation": "boundary schedule",
        "source_contract": "mmm/cyclic-clock-boundaries-v1",
    }]
    assert select_sampled_activation(
        Never(), {"behavior_id": "season"}, source, typed) == "once_per_sample_value"


def test_unmarked_custom_mixin_is_not_treated_as_a_tick():
    class Never:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("an ordinary Mixin is not a tick")
    ordinary = {**event(), "event_owner": "example.CustomEvent",
                "provenance": "verified_source_site_mixin"}
    assert select_sampled_activation(
        Never(), {"behavior_id": "action"}, ordinary, runtime()) == "while_true"

def test_sampled_callback_only_receiver_predicate_does_not_silently_repeat():
    # Even without a separately materialized scalar, an inspected world
    # receiver can feed a source-grounded Java condition.
    router = Choices("on_rising_edge")
    assert select_sampled_activation(
        router, {"behavior_id": "season", "trigger": "World predicate becomes true"},
        event(), []) == "on_rising_edge"
    assert len(router.calls) == 1


def test_invalid_schedule_input_cannot_skip_typed_abi_preflight():
    class Never:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("invalid source ABI must fail before inference")
    invalid = [*runtime(), {
        "source_contract": "mmm/cyclic-clock-boundaries-v1",
        "name": "", "type": "java.util.Map",
    }]
    with pytest.raises(ValueError, match="CALLBACK_SAMPLED_RUNTIME_INPUT_ABI_REQUIRED"):
        select_sampled_activation(Never(), {"behavior_id": "clock"}, event(), invalid)
    with pytest.raises(ValueError, match="CALLBACK_SAMPLED_RUNTIME_INPUT_ABI_REQUIRED"):
        select_sampled_activation(Never(), {"behavior_id": "clock"}, event(), "invalid")


@pytest.mark.parametrize("mode", [
    "value_change_0", "value_transition_0",
    "guarded_value_change_0", "guarded_value_transition_0",
])
def test_typed_scalar_change_modes_are_available(mode):
    router = Choices(mode)
    assert select_sampled_activation(
        router, {"behavior_id": "b1", "trigger": "dynamic observation"},
        event(), runtime()) == mode
    assert mode in router.calls[0][3]["properties"]["activation"]["enum"]


def test_mutable_object_has_no_unverified_value_transition():
    router = Choices("SOURCE_UNRESOLVED")
    with pytest.raises(ValueError, match="CALLBACK_SAMPLED_ACTIVATION_SEMANTICS_REQUIRED"):
        select_sampled_activation(
            router, {"behavior_id": "b1", "trigger": "dynamic observation"},
            event(), [{"name": "data", "type": "java.util.List"}])
    assert router.calls[0][3]["properties"]["activation"]["enum"] == [
        "on_rising_edge", "while_true", "SOURCE_UNRESOLVED"]


def test_stable_collection_and_multiple_source_keys_have_distinct_modes():
    rows = [*runtime(), {
        "name": "data", "type": "java.util.List",
        "snapshot_kind": "stable_membership",
        "producer_value_ref": "collection-source",
    }]
    router = Choices("value_change_1")
    assert select_sampled_activation(
        router, {"behavior_id": "b1", "trigger": "dynamic observation"},
        event(), rows) == "value_change_1"
    modes = router.calls[0][3]["properties"]["activation"]["enum"]
    assert "value_change_0" in modes and "value_change_1" in modes
