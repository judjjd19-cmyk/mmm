"""Unverified player actions may not poison accepted model journal positions."""
import pytest

from minecraft_mod_ai.construction_journal import JournaledConstructionRouter
from minecraft_mod_ai.player_action_evidence import author_player_action_evidence
from minecraft_mod_ai.source_occurrence_error import SourceHookUnavailable
from minecraft_mod_ai.source_owned_ui_event import _author_explicit_activation


SPEC = {"language": "java", "target_path": "src/main/java/example/Action.java"}
CONTEXT = {
    "target": {"minecraft": "26.2"}, "prerequisite_hashes": {},
    "authoring_contract": {},
}


class DecisionModel:
    def __init__(self, response=None):
        self.response = response
        self.calls = 0

    def generate_structured_data(self, *args, **kwargs):
        self.calls += 1
        if self.response is None:
            raise AssertionError("An accepted journal decision must replay without inference")
        return self.response


def _journal(model, directory):
    return JournaledConstructionRouter(model, directory, SPEC, CONTEXT)


def test_invented_explicit_ui_activation_is_not_journaled(tmp_path):
    behavior = {
        "behavior_id": "request-1",
        "trigger": "Player confirms the trade",
        "source_quote": "Player confirms the trade",
        "intent": "Apply the trade", "effects": "Exchange two items",
    }
    invalid = DecisionModel({
        "activation": "typed_ui_action", "trigger_quote": "Player clicks a different UI",
    })
    previous = _journal(invalid, tmp_path)
    with pytest.raises(SourceHookUnavailable):
        _author_explicit_activation(previous, behavior)
    assert previous.rows == []

    accepted_model = DecisionModel({
        "activation": "typed_ui_action", "trigger_quote": "Player confirms the trade",
    })
    accepted = _journal(accepted_model, tmp_path)
    assert _author_explicit_activation(accepted, behavior) is None
    assert len(accepted.rows) == 1
    replay = DecisionModel()
    assert _author_explicit_activation(_journal(replay, tmp_path), behavior) is None
    assert replay.calls == 0


def test_unanchored_action_evidence_is_not_journaled(tmp_path):
    behavior = {
        "behavior_id": "request-2",
        "trigger": "When the equipment is ready",
        "source_quote": "Player confirms the exchange when ready",
        "intent": "Player confirms an exchange",
        "effects": "Transfer the selected items",
    }
    invalid = DecisionModel({
        "activation": "typed_ui_action", "request_field": "intent",
        "request_quote": "Player presses an invented button",
    })
    previous = _journal(invalid, tmp_path)
    with pytest.raises(SourceHookUnavailable):
        author_player_action_evidence(previous, behavior)
    assert previous.rows == []

    model = DecisionModel({
        "activation": "typed_ui_action", "request_field": "intent",
        "request_quote": "Player confirms an exchange",
    })
    accepted = _journal(model, tmp_path)
    result = author_player_action_evidence(accepted, behavior)
    assert result["request_field"] == "intent"
    assert result["request_quote"] == behavior["intent"]
    assert len(accepted.rows) == 1

    replay = DecisionModel()
    assert author_player_action_evidence(_journal(replay, tmp_path), behavior) == result
    assert replay.calls == 0
