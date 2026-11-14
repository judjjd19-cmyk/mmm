"""Source argument names are host-owned, not inferred form counts."""
from __future__ import annotations

import pytest

from minecraft_mod_ai.typed_action_authoring import (
    _call_style_action_arguments, _author_prose_action_inputs,
)


def test_explicit_action_operands_are_preserved_even_if_model_would_say_zero():
    record = {"server_action": "perform_action(crop_id, plot_id)"}
    requests = []

    def ask(name, schema, **extra):
        requests.append(name)
        assert name != "input_count"
        if name == "label":
            return {"label": "Perform action"}
        if name == "input_argument_type":
            return {"type": "string"}
        raise AssertionError(name)

    _, inputs = _author_prose_action_inputs(ask, record=record, state_context={})
    assert [row["name"] for row in inputs] == ["crop_id", "plot_id"]
    assert [row["type"] for row in inputs] == ["string", "string"]
    assert "input_count" not in requests


def test_exact_state_ownership_is_explicitly_classified_not_invented():
    record = {"server_action": "choose_item(selected_item, current_round)"}
    contexts = {"variables": [{"name": "current_round", "type": "int"}]}

    def ask(name, schema, **extra):
        if name == "label":
            return {"label": "Choose item"}
        if name == "input_argument_type":
            assert extra["argument_name"] == "selected_item"
            return {"type": "string"}
        if name == "input_origin":
            assert extra["argument_name"] == "current_round"
            assert schema["origin"]["enum"] == ["client_input", "server_state"]
            return {"origin": "server_state"}
        raise AssertionError(name)

    _, inputs = _author_prose_action_inputs(ask, record=record, state_context=contexts)
    assert [row["name"] for row in inputs] == ["selected_item"]


def test_source_selection_preserves_named_input_with_empty_saved_metadata():
    from minecraft_mod_ai.typed_action_authoring import author_action_metadata

    class Coder:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            assert data_name == "ui_action_input_argument_type"
            return {"type": "string"}

    record = {
        "trigger": "Player chooses a recipe row whose recipe_id matches their station.",
        "server_action": {"intent": "Queue the chosen recipe_id for the station.", "inputs": []},
    }
    action = author_action_metadata(Coder(), record)
    assert [row["name"] for row in action["inputs"]] == ["recipe_id"]
    assert action["intent"] == record["server_action"]["intent"]


@pytest.mark.parametrize("operation", [
    "change state", "make(1 + 2)", "State setter(key) and then wait",
    "execute(new Entity())",
])
def test_prose_and_expressions_are_not_misread_as_call_style_abi(operation):
    assert _call_style_action_arguments({"server_action": operation}) is None


def test_duplicate_explicit_argument_cannot_be_accepted_as_two_independent_fields():
    with pytest.raises(ValueError, match="ACTION_SOURCE_SIGNATURE_INVALID"):
        _call_style_action_arguments({"server_action": "perform(item_id, item_id)"})


def test_saved_empty_metadata_never_erases_explicit_source_signature_operands():
    from minecraft_mod_ai.typed_action_authoring import author_action_metadata

    class Coder:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            assert data_name != "ui_action_input_count"
            if data_name == "ui_action_input_argument_type":
                return {"type": "string"}
            raise AssertionError(data_name)

    record = {
        "server_action": {
            "intent": "perform_action(crop_id, plot_id)",
            "inputs": [],
        },
    }
    metadata = author_action_metadata(Coder(), record)
    assert metadata["intent"] == record["server_action"]["intent"]
    assert [field["name"] for field in metadata["inputs"]] == [
        "crop_id", "plot_id",
    ]


def test_partial_saved_action_signature_is_completed_not_silently_shortened():
    from minecraft_mod_ai.typed_action_authoring import author_action_metadata

    class Coder:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            if data_name == "ui_action_input_argument_type":
                return {"type": "int"}
            if data_name == "ui_action_input_bounds":
                return {"minimum": 1, "maximum": 100}
            raise AssertionError(data_name)

    metadata = author_action_metadata(Coder(), {
        "server_action": {
            "intent": "modify(crop_id, growth_delta)",
            "inputs": [{"name": "crop_id", "type": "string", "label": "Crop",
                        "max_length": 32, "choices": []}],
        },
    })
    assert [field["name"] for field in metadata["inputs"]] == [
        "crop_id", "growth_delta",
    ]
    assert metadata["inputs"][0]["max_length"] == 32
    assert metadata["inputs"][1]["type"] == "int"
