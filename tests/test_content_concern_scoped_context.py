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
        {"kind": "item", "production_owner": "ore_item", "purpose": "ore icon " + "A" * 400},
        {"kind": "block", "production_owner": "ore_block", "purpose": "ore tile " + "B" * 400},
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
    records["assets"] = [{"kind": "item", "production_owner": "ore_item", "purpose": "ore icon"}]
    section = {"resources_and_ui": {"specification": records, "constraint_evidence_refs": []}}
    before = content_request_catalog(section, requested_prompt="make ore")
    records["interactions"] = [
        {"trigger": "mine", "server_action": "grant ore", "client_feedback": "collected"}
    ]
    after = content_request_catalog(section, requested_prompt="make ore")
    assert before["requirements"][0] == after["requirements"][0]
    assert len(after["requirements"]) == 2


def test_huge_unrelated_authored_prerequisites_cannot_expand_model_context():
    # The previous production crash came from copying the entire unrelated
    # prerequisite worksheet into EACH content requirement.
    import json

    records = _section()
    records["assets"] = [{"kind": "item", "production_owner": "ore_item", "purpose": "ore collection icon"}]
    huge = "unrelated prerequisite " + "x" * 150_000
    structured = {
        "resources_and_ui": {"specification": records, "constraint_evidence_refs": []},
        "persistence": {
            "specification": {
                **{key: [] for key in DETAIL_RECORDS["persistence"]},
                "stored_state": [{"state": huge, "owner": "world", "scope": "world"}],
                "inapplicable_concerns": [],
            },
            "constraint_evidence_refs": [],
        },
        "authority_and_network": {
            "specification": {
                **{key: [] for key in DETAIL_RECORDS["authority_and_network"]},
                "decisions": [{"decision": huge, "authoritative_side": "server"}],
                "inapplicable_concerns": [],
            },
            "constraint_evidence_refs": [],
        },
    }
    catalog = content_request_catalog(structured, requested_prompt="mine ore")
    asset = next(x for x in catalog["requirements"]
                 if x.get("coverage_ref") == "resources_and_ui.assets")
    model_context = {
        "requirement": asset["statement"],
        "design_context": asset["design_context"],
        "source_records": asset["source_records"],
    }
    assert len(json.dumps(model_context, ensure_ascii=False).encode("utf-8")) < 4096
    assert asset["source_records"] == records["assets"]


def test_content_source_clause_retains_full_authored_semantics():
    from minecraft_mod_ai.content_design_graph import _authored_requirement_source_clause

    source = [
        {"purpose": "grant alien mineral after mining", "kind": "item"},
        {"purpose": "build ship reactor only after spending credits", "kind": "item"},
    ]
    context = {
        "requirement": "Implement resources_and_ui.assets from source_records.",
        "source_records": source,
    }
    clause = _authored_requirement_source_clause(context)
    for row in source:
        assert row["purpose"] in clause
    assert _authored_requirement_source_clause({"requirement": "plain gameplay"}) == "plain gameplay"
