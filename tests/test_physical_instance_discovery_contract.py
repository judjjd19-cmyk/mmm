"""Only approved physical/clock combinations enter material owner discovery."""
from minecraft_mod_ai.authored_content_contract import physical_instance_obligations


def test_physical_owner_records_are_scoped_and_preserve_exact_endpoints():
    records = [
        {"source_requirement_id": "factory", "trigger": "Player right-clicks a machine block",
         "server_action": "Place a work item into the machine.", "client_feedback": ""},
        {"source_requirement_id": "factory", "trigger": "day transition fires automatically",
         "server_action": "Advance each placed machine.", "client_feedback": ""},
        {"source_requirement_id": "other", "trigger": "Player right-clicks a stone block",
         "server_action": "Read the ordinary block.", "client_feedback": ""},
    ]
    sections = {"resources_and_ui": {"specification": {"interactions": records}},
                "persistence": {"specification": {"stored_state": [
                    {"source_requirement_id": "factory", "state": "work_ticks",
                     "scope": "per placed machine"},
                    {"source_requirement_id": "other", "state": "unrelated"}]}}}
    obligations = physical_instance_obligations(sections, {"factory", "other"})
    assert list(obligations) == ["factory"]
    entry = obligations["factory"]
    assert entry["occurrences"]["block_use"] == records[:1]
    assert entry["occurrences"]["sampled_world_clock"] == records[1:2]
    assert entry["source_records"] == [{"record_ref": "persistence.stored_state[0]",
        "record": sections["persistence"]["specification"]["stored_state"][0]}]
