"""Small-model source hook selection: never invent event receiver or key press."""
import pytest

from minecraft_mod_ai.source_owned_hook import choose_source_hook, SourceHookUnavailable


class HookPicker:
    def __init__(self, choice):
        self.choice = choice
        self.calls = []

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        self.calls.append((role, data_name, parameters, messages))
        return {"event_id": self.choice}


def _hook(event_id):
    return {
        "event_id": event_id,
        "event_owner": "net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents",
        "event_field": "END_SERVER_TICK",
        "event_interface": "net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents.EndTick",
        "method": "onEndTick",
        "parameters": ["net.minecraft.server.MinecraftServer"],
        "return_type": "void",
    }


def _behavior():
    return {
        "behavior_id": "space-world-1",
        "source_quote": "Explore the planets and build a spacecraft",
        "intent": "Travel between worlds",
        "trigger": "Space travel condition becomes true",
        "effects": "Transition to another planet",
    }


def test_source_hook_choice_is_one_bounded_real_callback():
    picker = HookPicker("real#END")
    found = choose_source_hook(picker, _behavior(), [_hook("real#END"), _hook("other#START")])
    assert found["event_id"] == "real#END"
    assert len(picker.calls) == 1
    role, data_name, schema, messages = picker.calls[0]
    assert role == "planner"
    assert data_name == "select_source_owned_observation_hook"
    assert sorted(schema["properties"]["event_id"]["enum"]) == [
        "SOURCE_REQUIRED", "other#START", "real#END",
    ]
    assert "minecraft.server" in messages[-1]["content"]


def test_explicit_inspected_event_does_not_ask_model_again():
    picker = HookPicker("SOURCE_REQUIRED")
    b = {**_behavior(), "event_binding": "real#END"}
    assert choose_source_hook(picker, b, [_hook("real#END")])["event_id"] == "real#END"
    assert not picker.calls


def test_clock_wording_does_not_select_a_native_event_without_semantic_choice():
    from minecraft_mod_ai.structured_output import StructuredOutputValidationError

    behavior = {**_behavior(), "trigger": "Game time reaches the next round boundary"}
    tick = {**_hook("real#END_LEVEL_TICK"), "event_field": "END_LEVEL_TICK",
            "parameters": ["net.minecraft.server.level.ServerLevel"]}
    unrelated = _hook("other#END_SERVER_TICK")
    picker = HookPicker(tick["event_id"])
    assert choose_source_hook(picker, behavior, [unrelated, tick]) == tick
    assert len(picker.calls) == 1
    offered = picker.calls[0][2]["properties"]["event_id"]["enum"]
    assert tick["event_id"] in offered
    assert unrelated["event_id"] in offered
    # A nonexistent event is never invented simply because words match.
    with pytest.raises(StructuredOutputValidationError):
        choose_source_hook(HookPicker("unrelated#AFTER"), behavior, [unrelated, tick])
    with pytest.raises(SourceHookUnavailable, match="SOURCE_HOOK_PRODUCER_REQUIRED"):
        choose_source_hook(HookPicker("SOURCE_REQUIRED"), behavior, [unrelated])


def test_paraphrased_observations_share_the_same_checked_event_inventory():
    variants = (
        "When day time reaches the cycle marker",
        "A reactor enters the next operational phase",
        "게임 월드 시간이 시작점에 도달",
        "On a sampled value change",
    )
    hooks = [_hook("verified#A"), _hook("verified#B")]
    for trigger in variants:
        picker = HookPicker("verified#B")
        result = choose_source_hook(picker, {**_behavior(), "trigger": trigger}, hooks)
        assert result["event_id"] == "verified#B"
        assert len(picker.calls) == 1
        assert picker.calls[0][2]["properties"]["event_id"]["enum"] == [
            "verified#A", "verified#B", "SOURCE_REQUIRED"
        ]


def test_missing_actual_hook_is_owned_work_not_random_fallback():
    picker = HookPicker("SOURCE_REQUIRED")
    with pytest.raises(SourceHookUnavailable, match="SOURCE_HOOK_PRODUCER_REQUIRED"):
        choose_source_hook(picker, _behavior(), [_hook("real#END")])
    assert len(picker.calls) == 1


def test_no_inspected_hook_requires_new_source_before_codegen():
    with pytest.raises(SourceHookUnavailable, match="no_inspected_callback"):
        choose_source_hook(HookPicker("real#END"), _behavior(), [])


def test_unknown_explicit_hook_is_rejected():
    with pytest.raises(ValueError, match="SOURCE_HOOK_NOT_IN_INSPECTED_ABI"):
        choose_source_hook(HookPicker("other#EVENT"),
                           {**_behavior(), "event_binding": "fabricated#EVENT"},
                           [_hook("real#END")])


def test_colonization_world_transition_cannot_use_damage_event():
    from minecraft_mod_ai.structured_output import StructuredOutputValidationError

    behavior = {
        "behavior_id": "colonize",
        "trigger": ("Player reaches a planet or space location and "
                    "initiates colonization"),
        "intent": "Colonize available planets",
        "runtime_state_reads": ["Player location", "Available planets",
                                "Colonization prerequisites"],
    }
    damaged = {
        "event_id": "net.fabricmc.fabric.api.entity.event.v1.ServerLivingEntityEvents#AFTER_DAMAGE",
        "parameters": ["net.minecraft.world.entity.LivingEntity",
                       "net.minecraft.world.damagesource.DamageSource"],
    }
    changed = {
        "event_id": (
            "net.fabricmc.fabric.api.entity.event.v1."
            "ServerEntityLevelChangeEvents#AFTER_PLAYER_CHANGE_LEVEL"
        ),
        "parameters": ["net.minecraft.server.level.ServerPlayer",
                       "net.minecraft.server.level.ServerLevel",
                       "net.minecraft.server.level.ServerLevel"],
    }
    picker = HookPicker(changed["event_id"])
    chosen = choose_source_hook(picker, behavior, [damaged, changed])
    assert chosen == changed
    offered = picker.calls[0][2]["properties"]["event_id"]["enum"]
    assert changed["event_id"] in offered
    assert damaged["event_id"] not in offered
    with pytest.raises(StructuredOutputValidationError):
        choose_source_hook(
            HookPicker(damaged["event_id"]), behavior, [damaged, changed])


def test_unobservable_world_change_requires_real_source_not_arbitrary_event():
    behavior = {
        "behavior_id": "change",
        "trigger": "Player enters another world",
    }
    with pytest.raises(SourceHookUnavailable, match="no_matching_original_occurrence_callback"):
        choose_source_hook(HookPicker("bad#DAMAGE"), behavior, [{
            "event_id": "bad#DAMAGE", "parameters": [
                "net.minecraft.world.entity.LivingEntity"],
        }])


def test_explicit_world_transition_cannot_bind_unrelated_damage_abi():
    behavior = {
        "behavior_id": "colonize",
        "trigger": "Player reaches another planet and initiates colonization",
        "event_binding": "real#AFTER_DAMAGE",
    }
    bad = {
        "event_id": "real#AFTER_DAMAGE",
        "parameters": ["net.minecraft.world.entity.LivingEntity"],
    }
    with pytest.raises(SourceHookUnavailable, match="explicit_hook_cannot_observe_original_occurrence"):
        choose_source_hook(HookPicker("real#AFTER_DAMAGE"), behavior, [bad])


def test_owner_contract_filters_candidate_before_small_model_sees_it():
    server = _hook("verified#server")
    player = {**_hook("verified#player"),
              "parameters": ["net.minecraft.server.level.ServerPlayer"]}
    picker = HookPicker(player["event_id"])
    result = choose_source_hook(
        picker, _behavior(), [server, player],
        contract_check=lambda row: row["event_id"] == player["event_id"],
    )
    assert result == player
    offered = picker.calls[0][2]["properties"]["event_id"]["enum"]
    assert server["event_id"] not in offered
    assert player["event_id"] in offered


def test_unreachable_state_owner_fails_before_model_hook_selection():
    picker = HookPicker("verified#server")
    with pytest.raises(SourceHookUnavailable, match="no_inspected_callback_binds_required_runtime_identity"):
        choose_source_hook(picker, _behavior(), [_hook("verified#server")],
                           contract_check=lambda event: False)
    assert not picker.calls


def test_explicit_unreachable_state_owner_cannot_bypass_contract():
    picker = HookPicker("verified#server")
    behavior = {**_behavior(), "event_binding": "verified#server"}
    with pytest.raises(SourceHookUnavailable, match="explicit_hook_missing_required_runtime_identity"):
        choose_source_hook(picker, behavior, [_hook("verified#server")],
                           contract_check=lambda event: False)
    assert not picker.calls
