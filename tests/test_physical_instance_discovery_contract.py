"""Only approved physical/clock combinations enter material owner discovery."""
from minecraft_mod_ai.authored_content_contract import physical_instance_obligations


def _canonical_section(section, records):
    """Complete one worksheet section with the empty concerns it must declare."""
    from minecraft_mod_ai.planning_detail_template import worksheet_section_schema

    required = worksheet_section_schema(section)["properties"]["specification"]["required"]
    specification = {
        concern: list(records.get(concern, ()))
        for concern in required
        if concern != "inapplicable_concerns"
    }
    specification["inapplicable_concerns"] = []
    return {"specification": specification, "constraint_evidence_refs": []}


def test_physical_owner_records_are_scoped_and_preserve_exact_endpoints():
    records = [
        {"source_requirement_id": "factory", "trigger": "Player right-clicks a machine block",
         "server_action": "Place a work item into the machine.",
         "client_feedback": "The machine accepts the work item."},
        {"source_requirement_id": "factory", "trigger": "day transition fires automatically",
         "server_action": "Advance each placed machine.",
         "client_feedback": "Each machine advances one work tick."},
        {"source_requirement_id": "other", "trigger": "Player right-clicks a stone block",
         "server_action": "Read the ordinary block.",
         "client_feedback": "The block reports its ordinary state."},
    ]
    stored_state = [
        {"source_requirement_id": "factory", "state": "work_ticks",
         "owner": "placed_machine", "scope": "per placed machine"},
        {"source_requirement_id": "other", "state": "unrelated",
         "owner": "world", "scope": "global"},
    ]
    sections = {
        "resources_and_ui": _canonical_section(
            "resources_and_ui", {"interactions": records}),
        "persistence": _canonical_section(
            "persistence", {"stored_state": stored_state}),
    }
    obligations = physical_instance_obligations(sections, {"factory", "other"})
    assert list(obligations) == ["factory"]
    entry = obligations["factory"]
    assert entry["occurrences"]["block_use"] == records[:1]
    assert entry["occurrences"]["sampled_world_clock"] == records[1:2]
    assert entry["source_records"] == [{"record_ref": "persistence.stored_state[0]",
        "record": sections["persistence"]["specification"]["stored_state"][0]}]


def test_typed_integration_tick_activates_physical_discovery_without_ui_clock():
    """A recurring lifecycle hook may be outside the interactions worksheet."""
    use = {"source_requirement_id": "machine", "trigger": "Player right-clicks a machine block",
           "server_action": "Insert an item.", "client_feedback": "Item inserted."}
    tick = {"source_requirement_id": "machine", "trigger": "server_tick",
            "owner": "MachineSystem", "boundary": "Advance each placed machine."}
    other_tick = {**tick, "source_requirement_id": "other"}
    sections = {
        "resources_and_ui": _canonical_section("resources_and_ui", {"interactions": [use]}),
        "integration": _canonical_section("integration", {"entry_points": [tick, other_tick]}),
    }
    obligations = physical_instance_obligations(sections, {"machine", "other"})
    assert list(obligations) == ["machine"]
    assert obligations["machine"]["occurrences"] == {"block_use": [use], "server_tick": [tick]}

    sections["integration"]["specification"]["entry_points"] = [other_tick]
    assert physical_instance_obligations(sections, {"machine", "other"}) == {}

    sections["integration"]["specification"]["entry_points"] = [{**tick, "trigger": "player_join"}]
    assert physical_instance_obligations(sections, {"machine", "other"}) == {}
