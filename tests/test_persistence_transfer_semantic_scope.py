from copy import deepcopy

import pytest

from minecraft_mod_ai.persistence_transfer_semantics import (
    assert_supported_transfer_coverage,
    normalize_transfer_obligations,
    transfer_event_scope,
)


def _design(rows):
    return {
        "state_model": {"specification": {"variables": [
            {"name": "current_season_index", "owner": "seasonal_crop_system"},
        ]}},
        "persistence": {
            "specification": {
                "transfers": deepcopy(rows),
                "stored_state": [{"state": "current_season_index"}],
                "save_triggers": [],
                "inapplicable_concerns": [],
            },
            "constraint_evidence_refs": [],
        },
    }


def test_real_cooking_log_nontransfer_rows_not_mistaken_for_player_respawn():
    rows = [
        {"event": "cooking_session_started", "copy_rule": "event",
         "ownership": "cooking_system"},
        {"event": "seasonal_calendar_open",
         "copy_rule": "seasonal_crop_system persists current_season_index and selected_season; cooking_system persists selected_recipe_id separately",
         "ownership": "seasonal_crop_system"},
    ]
    raw = _design(rows)
    normalized = normalize_transfer_obligations(
        raw, original_request="계절마다 다른 작물을 재배하고 요리하는 모드를 만들어줘.",
    )
    assert normalized["persistence"]["specification"]["transfers"] == []
    assert normalized["persistence"]["specification"]["stored_state"] == raw["persistence"]["specification"]["stored_state"]
    assert raw["persistence"]["specification"]["transfers"] == rows
    assert_supported_transfer_coverage(normalized)


def test_requested_respawn_transfer_is_preserved_and_supported():
    rows = [{"event": "respawn", "copy_rule": "copy player-owned coins",
             "ownership": "player"}]
    raw = _design(rows)
    assert transfer_event_scope(rows[0]) == "respawn"
    result = normalize_transfer_obligations(raw, original_request="Keep player coins on respawn")
    assert result == raw
    assert_supported_transfer_coverage(result)


def test_nonrespawn_genuine_transfer_preserved_but_cannot_claim_backend_coverage():
    rows = [{"event": "dimension_change", "copy_rule": "copy ship fuel to new world",
             "ownership": "ship"}]
    result = normalize_transfer_obligations(_design(rows), original_request="cook vegetables")
    assert result["persistence"]["specification"]["transfers"] == rows
    with pytest.raises(ValueError, match="TYPED_STATE_TRANSFER_HOOK_UNSUPPORTED"):
        assert_supported_transfer_coverage(result)


def test_user_requested_transfer_with_bad_metadata_not_silently_erased():
    rows = [{"event": "cooking_session_started", "copy_rule": "event",
             "ownership": "player"}]
    result = normalize_transfer_obligations(
        _design(rows), original_request="Transfer ingredients to another player on cooking",
    )
    assert result["persistence"]["specification"]["transfers"] == rows
    with pytest.raises(ValueError, match="TYPED_STATE_TRANSFER_HOOK_UNSUPPORTED"):
        assert_supported_transfer_coverage(result)


def test_unrelated_model_events_are_not_renamed_to_respawn():
    assert transfer_event_scope({"event": "seasonal_calendar_open", "copy_rule": "persist"}) == "not_a_transfer"
    assert transfer_event_scope({"event": "player_respawn", "copy_rule": "copy coins"}) == "respawn"
    assert transfer_event_scope({"event": "dimension_transfer", "copy_rule": "copy fuel"}) == "other_transfer"


def test_canonical_state_store_rejects_unsupported_transfer_before_java_codegen():
    from minecraft_mod_ai.typed_host_generation_contract import (
        canonical_typed_state_store_config,
    )
    sections = _design([{"event": "dimension_change", "copy_rule": "copy ship state",
                         "ownership": "ship"}])
    with pytest.raises(ValueError, match="TYPED_STATE_TRANSFER_HOOK_UNSUPPORTED"):
        canonical_typed_state_store_config(
            structured_sections=sections, transfer_required=True,
        )


def test_canonical_state_store_preflights_respawn_player_owner():
    from minecraft_mod_ai.typed_host_generation_contract import (
        canonical_typed_state_store_config,
    )
    sections = _design([{"event": "respawn", "copy_rule": "copy player state",
                         "ownership": "player"}])
    with pytest.raises(ValueError, match="TYPED_STATE_RESPAWN_PLAYER_STATE_REQUIRED"):
        canonical_typed_state_store_config(
            structured_sections=sections, transfer_required=True,
        )


def test_native_respawn_transfer_contract_remains_enabled_for_actual_player_state():
    from minecraft_mod_ai.typed_host_generation_contract import (
        canonical_typed_state_store_config,
    )
    sections = _design([{"event": "respawn", "copy_rule": "copy player-owned coins",
                         "ownership": "player"}])
    sections["state_model"]["specification"]["variables"] = [
        {"name": "coins", "owner": "player", "type": "long",
         "unit": "credits", "default": "0", "domain": "nonnegative"},
    ]
    config = canonical_typed_state_store_config(
        structured_sections=sections, transfer_required=True,
    )
    assert config["transfer_on_respawn"] is True


def test_seasonal_cooking_keeps_persistence_without_respawn_transfer():
    from minecraft_mod_ai.typed_host_generation_contract import (
        canonical_typed_state_store_config,
    )
    rows = [{"event": "cooking_session_started", "copy_rule": "event",
             "ownership": "cooking_system"}]
    normalized = normalize_transfer_obligations(
        _design(rows),
        original_request="계절마다 다른 작물을 재배하고 요리하는 모드를 만들어줘.",
    )
    config = canonical_typed_state_store_config(
        structured_sections=normalized, transfer_required=False,
    )
    assert config["transfer_on_respawn"] is False


@pytest.mark.parametrize("original", [
    "계절이 바뀌면 농장으로 이동할 수 있는 작물 요리 모드",
    "Teleport to seasonal farms to grow food",
    "Make recipes players can copy into a cookbook",
])
def test_nontransfer_planning_row_does_not_survive_unrelated_movement_request(original):
    rows = [{"event": "cooking_session_started", "copy_rule": "event", "ownership": "cooking_system"}]
    result = normalize_transfer_obligations(_design(rows), original_request=original)
    assert result["persistence"]["specification"]["transfers"] == []


def test_explicit_inventory_transfer_still_requires_executable_binding():
    rows = [{"event": "inventory_button_pressed", "copy_rule": "event", "ownership": "player"}]
    original = "사망 후 플레이어 인벤토리 아이템을 다른 플레이어에게 옮기게 해줘"
    result = normalize_transfer_obligations(_design(rows), original_request=original)
    assert result["persistence"]["specification"]["transfers"] == rows
    with pytest.raises(ValueError, match="TYPED_STATE_TRANSFER_HOOK_UNSUPPORTED"):
        assert_supported_transfer_coverage(result)


def test_precompiled_plan_with_false_respawn_scope_reauthors_typed_ir(monkeypatch):
    from dataclasses import replace
    from minecraft_mod_ai.authored_plan import AuthoredPlan
    from minecraft_mod_ai.complete_planner import CompleteGameDesignPlanner
    import minecraft_mod_ai.authored_production as production

    plan = AuthoredPlan(
        requested_prompt="계절마다 다른 작물을 재배하고 요리하는 모드를 만들어줘.",
        text="Seasonal crops and cooking",
        structured_sections=_design([{
            "event": "cooking_session_started", "copy_rule": "event",
            "ownership": "cooking_system",
        }]),
        typed_plan_ir={"stale": "player_respawn_transfer"},
    )
    seen = []

    def reauthor(authored):
        seen.append(authored)
        return replace(authored, typed_plan_ir={"rebuilt": True})

    monkeypatch.setattr(
        CompleteGameDesignPlanner, "_author_for_production", lambda self, authored: reauthor(authored),
    )
    from types import SimpleNamespace
    from contextlib import nullcontext
    import minecraft_mod_ai.complete_planner as planner_module
    monkeypatch.setattr(
        production, "compile_authored_design",
        lambda router, authored, **kwargs: SimpleNamespace(
            assets=(), typed_plan_ir=authored.typed_plan_ir,
        ),
    )
    monkeypatch.setattr(planner_module, "trace_scope", lambda *args, **kwargs: nullcontext())
    monkeypatch.setattr(planner_module, "emit_root_cause", lambda *args, **kwargs: None)
    monkeypatch.setattr(planner_module, "repository_revision", lambda: {})
    planner = CompleteGameDesignPlanner(router=object())
    compiled = planner.compile_for_production(plan)
    assert len(seen) == 1
    assert seen[0].typed_plan_ir == {}
    assert seen[0].structured_sections["persistence"]["specification"]["transfers"] == []
    assert compiled.typed_plan_ir == {"rebuilt": True}
    assert plan.typed_plan_ir == {"stale": "player_respawn_transfer"}
