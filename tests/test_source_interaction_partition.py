from copy import deepcopy
from types import SimpleNamespace
import pytest

from minecraft_mod_ai.source_interaction_partition import (
    PARTITION, partition_candidates, apply_partition, validate_partition_rows,
)
from minecraft_mod_ai.source_ui_actions import is_native_interaction
from minecraft_mod_ai.typed_action_authoring import _selected_action_arguments


def fixture():
    return {"source_requirement_id": "work",
            "trigger": ("Player right-clicks a placed processing block; "
                        "The player opens the ProcessingUI. "
                        "Pressing Confirm sends the chosen entryId to the server."),
            "server_action": {"intent": "Validate inventory, spend input and award output.", "inputs": []},
            "client_feedback": "Show the actual processing result."}


def test_compound_occurrence_partitions_only_real_source_clauses():
    row = fixture()
    before = deepcopy(row)
    clauses, native, opening, submit = partition_candidates(row)
    assert native == ["0"] and opening == ["1"] and submit == ["2"]
    parts = apply_partition(row, {"decision": "partition", "native": "0",
                                  "opening": "1", "submission": "2", "input": "entryId"})
    assert row == before
    assert is_native_interaction(parts[0])
    assert not is_native_interaction(parts[1])
    assert "spend input" not in parts[0]["server_action"]["intent"]
    assert parts[1]["server_action"] == row["server_action"]
    assert _selected_action_arguments(parts[1]) == ["entryId"]
    validate_partition_rows(parts)
    assert partition_candidates(parts[0]) is None
    with pytest.raises(ValueError, match="INCOMPLETE"):
        validate_partition_rows(parts[:1])
    broken = deepcopy(parts)
    broken[1]["server_action"]["intent"] = "Discard all inputs"
    with pytest.raises(ValueError, match="ROW_DRIFT"):
        validate_partition_rows(broken)


def test_physical_action_and_ui_only_action_are_not_artificially_partitioned():
    row = fixture()
    row["trigger"] = "Player right-clicks a placed processing block"
    assert partition_candidates(row) is None
    row["trigger"] = "Player clicks the Confirm button on the screen"
    assert partition_candidates(row) is None
