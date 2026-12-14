"""Cross-record transport evidence is exact, source-owned and reproducible."""
from copy import deepcopy
import pytest

from minecraft_mod_ai.source_interaction_partition import (
    PARTITION, needs_exact_interaction_partition, partition_interactions,
    validate_partition_rows,
)
from minecraft_mod_ai.typed_action_authoring import _received_selection_fields


def fixture():
    row = {"source_requirement_id": "r",
           "trigger": ("Player right-clicks a processing station block while holding an input item; "
                       "server sends a processor_open_screen payload containing inventory materials."),
           "server_action": {"intent": ("Server validates the submitted materials, consumes the "
                                        "selected materials from inventory, grants the output."), "inputs": []},
           "client_feedback": "Confirmation result"}
    witness = {"source_requirement_id": "r", "owner": "server", "trigger": "open_processor",
               "boundary": ("The server opens a processing station block screen populated from the player's inventory. "
                            "The client sends the chosen material set and operation selection back to the server, "
                            "which validates the material and grants the output.")}
    return {"resources_and_ui": {"specification": {"interactions": [row]}},
            "integration": {"specification": {"entry_points": [witness]}}}


def test_exact_external_submission_owns_activation_and_inputs():
    sections = fixture()
    assert needs_exact_interaction_partition(sections)
    result = partition_interactions(None, sections, {"r"}, exact_only=True)
    rows = result["resources_and_ui"]["specification"]["interactions"]
    assert len(rows) == 2
    assert rows[0][PARTITION]["part"] == "open"
    assert rows[1][PARTITION]["part"] == "submit"
    assert rows[1]["server_action"] == sections["resources_and_ui"]["specification"]["interactions"][0]["server_action"]
    assert "consumes" not in rows[0]["server_action"]["intent"]
    fields = {f["name"]: f for f in _received_selection_fields(rows[1])}
    assert fields["material_set"]["encoding"] == "inventory_slots"
    assert fields["operation_selection_id"]["type"] == "string"
    validate_partition_rows(rows, sections=result)
    assert partition_interactions(None, result, {"r"}, exact_only=True) == result
    damaged = deepcopy(result)
    damaged["integration"]["specification"]["entry_points"][0]["boundary"] += " Altered."
    with pytest.raises(ValueError, match="EXTERNAL_WITNESS_MISSING"):
        validate_partition_rows(rows, sections=damaged)


@pytest.mark.parametrize("change", ["no_client_send", "different_owner", "wrong_target",
                                   "mutates_on_open", "ambiguous_opener", "ambiguous_witness"])
def test_cannot_create_a_submit_without_a_unique_actual_witness(change):
    sections = fixture()
    row = sections["resources_and_ui"]["specification"]["interactions"][0]
    witness = sections["integration"]["specification"]["entry_points"][0]
    if change == "no_client_send":
        witness["boundary"] = witness["boundary"].replace("The client sends", "The client displays")
    elif change == "different_owner":
        witness["source_requirement_id"] = "other"
    elif change == "wrong_target":
        witness["boundary"] = witness["boundary"].replace("processing station block", "different station block")
    elif change == "mutates_on_open":
        row["trigger"] = row["trigger"].replace("server sends", "server consumes materials and sends")
    elif change == "ambiguous_opener":
        sections["resources_and_ui"]["specification"]["interactions"].append(deepcopy(row))
    else:
        sections["integration"]["specification"]["entry_points"].append(deepcopy(witness))
    assert not needs_exact_interaction_partition(sections)
    assert partition_interactions(None, sections, {"r"}, exact_only=True) == sections
