"""A saved identity mutation can be repaired without reauthoring the request."""
from copy import deepcopy

import pytest

from minecraft_mod_ai import state_identity_repair as repair


def fixture():
    state = {
        "variables": [
            {"name": "world_active_season", "type": "string", "domain": "spring | summer"},
            {"name": "world_ticks", "type": "int"},
        ],
        "transitions": [
            {"trigger": "tick", "mutation": [
                {"target": "world_ticks", "operator": "+=", "value": {"kind": "number", "value": "1"}},
            ]},
            {"trigger": "season_change", "source_requirement_id": "season", "mutation": [
                {"target": "world_active_season", "operator": "=",
                 "value": {"kind": "state_ref", "name": "world_active_season"}},
                {"target": "world_ticks", "operator": "=", "value": {"kind": "number", "value": "0"}},
            ]},
        ],
    }
    return {"state_model": {"specification": state}}


SCOPE = {"requested_prompt": "Change spring to summer on season_change.",
         "requirements": [{"requirement_id": "season", "statement": "Change spring to summer."}]}


def test_repairs_only_diagnosed_rhs(monkeypatch):
    sections = fixture()
    original = deepcopy(sections)
    calls = []

    def generate(*args, **kwargs):
        calls.append(args[2])
        return {"value": {"kind": "literal", "value": "summer"}}

    monkeypatch.setattr(repair, "generate_fixed_template_value", generate)
    result = repair.repair_state_identity_mutations(object(), sections, sections, SCOPE)
    expected = deepcopy(original)
    expected["state_model"]["specification"]["transitions"][1]["mutation"][0]["value"] = {
        "kind": "literal", "value": "summer",
    }
    assert result == expected
    assert sections == original
    assert len(calls) == 1
    assert "STATE_IDENTITY_MUTATION" in calls[0][-1]["content"]
    assert repair.repair_state_identity_mutations(object(), result, result, SCOPE) is result
    assert len(calls) == 1


def test_repeated_identity_is_not_accepted(monkeypatch):
    sections = fixture()
    original = deepcopy(sections)
    calls = []

    def generate(*args, **kwargs):
        calls.append(1)
        return {"value": {"kind": "state_ref", "name": "world_active_season"}}

    monkeypatch.setattr(repair, "generate_fixed_template_value", generate)
    with pytest.raises(ValueError, match="STATE_IDENTITY_REPAIR_EXHAUSTED"):
        repair.repair_state_identity_mutations(object(), sections, sections, SCOPE)
    assert len(calls) == 2
    assert sections == original


def test_filtered_source_owned_draft_is_preserved(monkeypatch):
    sections = fixture()
    checking = deepcopy(sections)
    checking["state_model"]["specification"]["transitions"].pop()
    monkeypatch.setattr(repair, "generate_fixed_template_value",
                        lambda *a, **k: pytest.fail("deferred draft was regenerated"))
    assert repair.repair_state_identity_mutations(None, sections, checking, SCOPE) is sections
