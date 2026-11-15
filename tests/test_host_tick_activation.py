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
        assert parameters["properties"]["activation"]["enum"] == [
            "on_rising_edge", "while_true", "SOURCE_UNRESOLVED"]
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
