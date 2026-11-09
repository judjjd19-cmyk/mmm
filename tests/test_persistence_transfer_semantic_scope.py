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
