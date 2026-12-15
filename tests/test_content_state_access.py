"""Read-only worksheet state access must not require a physical registry host."""
from copy import deepcopy
from dataclasses import dataclass, field

import pytest

from minecraft_mod_ai.authored_content_contract import (
    content_request_catalog, _gameplay_content_requirements,
)
from minecraft_mod_ai.content_state_access import (
    KEY, CONSTRAINT, expected_lookup_owners, lookup_projection_current,
    needs_lookup_recompile, assert_lookup_projection_current,
)
from minecraft_mod_ai.runtime_material_contract import invalidate_stale_material_projection


PROMPT = "Track and retrieve stored device records."
SCOPE = {"requirements": [{"requirement_id": "device", "statement": PROMPT}]}


def fixture():
    sections = {
        "state_model": {"specification": {"variables": [
            {"name": "device_records", "owner": "server", "type": "map",
             "default": "{}", "domain": "Map<Position, Record>", "unit": "unitless"}]}},
        "algorithm": {"specification": {"steps": [
            {"operation": "lookup", "input": "device_records[target_position]",
             "output": "record", "next_step": "validate record and branch",
             "source_requirement_id": "device"},
            {"operation": "register the physical processing block", "input": "block settings",
             "output": "ProcessingBlock", "next_step": "place block",
             "source_requirement_id": "device"},
        ]}},
    }
    # Use the actual canonical section schema for catalog tests. Rejected
    # lookup variants below intentionally exercise the narrow replay gate.
    from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS
    for section, container in sections.items():
        container["constraint_evidence_refs"] = []
        spec = container["specification"]
        for concern in DETAIL_RECORDS[section]:
            if concern != "inapplicable_concerns":
                spec.setdefault(concern, [])
        spec["inapplicable_concerns"] = [
            {"concern": name, "reason": "Not applicable to this fixture."}
            for name, rows in spec.items() if name != "inapplicable_concerns" and not rows]
    return sections


def test_canonical_lookup_has_no_material_discovery_task_and_keeps_source():
    sections = fixture()
    before = deepcopy(sections)
    rows = _gameplay_content_requirements(sections, requested_prompt=PROMPT)
    lookup, physical = (row["requirement_id"] for row in rows)
    catalog = content_request_catalog(sections, requested_prompt=PROMPT, request_scope=SCOPE)
    assert sections == before
    ids = {row["requirement_id"] for row in catalog["requirements"]}
    assert ids == {"device", physical}
    owners = catalog["host_constraints"][CONSTRAINT]
    assert list(owners) == [lookup]
    proof = owners[lookup]
    assert proof["source_record"] == sections["algorithm"]["specification"]["steps"][0]
    assert proof["access"] == {"mode": "read", "state": "device_records",
                              "key_ref": "target_position", "result_ref": "record"}
    assert proof["state_declaration"] == sections["state_model"]["specification"]["variables"][0]
    assert proof["runtime_verified"] is False
    assert expected_lookup_owners(sections, SCOPE, PROMPT) == owners
    assert any(row["record"] == proof["source_record"]
               for row in catalog["host_constraints"]["resource_execution_behaviors"])


@pytest.mark.parametrize("change", ["undeclared", "scalar", "physical_owner", "duplicate",
                                   "unknown_expression", "compound", "literal_output",
                                   "unowned", "non_gameplay", "extra_effect"])
def test_noncanonical_or_material_operations_are_not_silently_routed(change):
    sections = fixture()
    scope = deepcopy(SCOPE)
    variables = sections["state_model"]["specification"]["variables"]
    step = sections["algorithm"]["specification"]["steps"][0]
    if change == "undeclared":
        variables.clear()
    elif change == "scalar":
        variables[0]["type"] = "string"
    elif change == "physical_owner":
        variables[0]["owner"] = "block_entity"
    elif change == "duplicate":
        variables.append(deepcopy(variables[0]))
    elif change == "unknown_expression":
        step["input"] = "device_records[getPosition()]"
    elif change == "compound":
        step["operation"] = "lookup and register a block"
    elif change == "literal_output":
        step["output"] = "register a new block"
    elif change == "unowned":
        step["source_requirement_id"] = "other"
    elif change == "non_gameplay":
        scope["requirements"][0]["implementation_role"] = "presentation"
    elif change == "extra_effect":
        step["effects"] = "spawn block entity"
    assert expected_lookup_owners(sections, scope, PROMPT) == {}


@dataclass
class Plan:
    structured_sections: dict
    request_scope: dict
    requested_prompt: str
    content_design: dict
    typed_plan_ir: dict = field(default_factory=dict)


def test_replayed_material_owner_is_invalidated_without_changing_worksheet():
    sections = fixture()
    owners = expected_lookup_owners(sections, SCOPE, PROMPT)
    lookup = next(iter(owners))
    stale = {"_content_entities": [{"entity_id": "renamed_physical_store",
            "kind": "block_entity", "requirement_refs": [lookup]}],
            "_planning_state": {"preserved": True}, KEY: owners}
    plan = Plan(sections, deepcopy(SCOPE), PROMPT, stale, {"functions": ["stale"]})
    before = deepcopy(plan)
    assert needs_lookup_recompile(sections, SCOPE, PROMPT, stale)
    with pytest.raises(ValueError, match="CONTENT_STATE_LOOKUP_REAUTHOR_REQUIRED"):
        assert_lookup_projection_current(plan)
    new = invalidate_stale_material_projection(plan)
    assert plan == before
    assert new.structured_sections == sections
    assert new.typed_plan_ir == {}
    assert new.content_design == {"_planning_state": {"preserved": True}}
    current = {KEY: owners, "_content_entities": [
        {"entity_id": "physical_store", "kind": "block_entity", "requirement_refs": ["device"]}]}
    assert lookup_projection_current(current, owners)
    assert not needs_lookup_recompile(sections, SCOPE, PROMPT, current)
    assert not lookup_projection_current({}, owners)


def test_unrelated_legacy_plan_remains_reusable():
    sections = fixture()
    sections["algorithm"]["specification"]["steps"] = []
    assert not needs_lookup_recompile(sections, SCOPE, PROMPT, {"_content_entities": []})
