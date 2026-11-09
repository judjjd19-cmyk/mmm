"""Content-model context is concern-scoped; no authored facts are discarded."""

from minecraft_mod_ai.authored_content_contract import content_request_catalog
from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS


def _section():
    section = {key: [] for key in DETAIL_RECORDS["resources_and_ui"]}
    section["inapplicable_concerns"] = []
    return section


def test_each_driver_keeps_all_its_source_rows_without_entire_worksheet_in_prompt():
    records = _section()
    records["assets"] = [
        {"kind": "item", "purpose": "ore icon " + "A" * 400},
        {"kind": "block", "purpose": "ore tile " + "B" * 400},
    ]
    records["interactions"] = [
        {"trigger": "interact", "server_action": "mine a block", "client_feedback": "ore acquired"},
    ]
    records["registries"] = [
        {"purpose": "attach item registration", "identifier": "ore_item", "binding_requirement": "ore"}
    ]
    section = {"resources_and_ui": {"specification": records, "constraint_evidence_refs": []}}
    catalog = content_request_catalog(section, requested_prompt="mine ore and trade")
    requirements = {entry["coverage_ref"]: entry for entry in catalog["requirements"]}
    assert set(requirements) == {"resources_and_ui.assets", "resources_and_ui.interactions"}
    assert requirements["resources_and_ui.assets"]["source_records"] == records["assets"]
    assert requirements["resources_and_ui.interactions"]["source_records"] == records["interactions"]
    assert catalog["host_constraints"]["registries"] == records["registries"]
    for entry in requirements.values():
        assert "authored_prerequisites" not in entry["design_context"]
        assert "resource_constraints" not in entry["design_context"]
        assert "source_records" in entry["statement"]
        assert entry["design_context"]["requested_prompt"] == "mine ore and trade"


def test_unrelated_concern_does_not_change_existing_content_identity():
    records = _section()
    records["assets"] = [{"kind": "item", "purpose": "ore icon"}]
    section = {"resources_and_ui": {"specification": records, "constraint_evidence_refs": []}}
    before = content_request_catalog(section, requested_prompt="make ore")
    records["interactions"] = [
        {"trigger": "mine", "server_action": "grant ore", "client_feedback": "collected"}
    ]
    after = content_request_catalog(section, requested_prompt="make ore")
    assert before["requirements"][0] == after["requirements"][0]
    assert len(after["requirements"]) == 2
