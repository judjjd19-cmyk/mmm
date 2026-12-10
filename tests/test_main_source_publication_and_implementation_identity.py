"""Source-code regressions: no cached fake success and no stale executable owner.

These are local checks of the production paths, not a Minecraft gameplay test.
"""
from __future__ import annotations


import pytest

from minecraft_mod_ai.construction_journal import JournaledConstructionRouter
from minecraft_mod_ai.construction_planner import author_behavior_requirements
from minecraft_mod_ai.host_callback_dispatch import select_callback_results
from minecraft_mod_ai.implementation_source_closure import (
    fingerprint_installed_source_closure,
)
from minecraft_mod_ai.structured_output import StructuredOutputValidationError


SPEC = {
    "language": "java",
    "target_path": "src/main/java/example/AuditedFeature.java",
}
CONTEXT = {
    "target": {"minecraft": "26.2", "loader": "fabric"},
    "prerequisite_hashes": {},
    "authoring_contract": {},
}


def _journal(tmp_path, model):
    return JournaledConstructionRouter(model, tmp_path, SPEC, CONTEXT)


class Replies:
    def __init__(self, *values):
        self.values = iter(values)
        self.calls = []

    def generate_structured_data(
        self, role, messages, *, data_name, parameters,
    ):
        self.calls.append((role, data_name))
        return next(self.values)


def test_durable_structured_decision_never_commits_invalid_schema(tmp_path):
    schema = {
        "type": "object",
        "properties": {"choice": {"enum": ["verified_choice"]}},
        "required": ["choice"],
        "additionalProperties": False,
    }
    kwargs = {
        "data_name": "source_owner_choice",
        "parameters": schema,
    }
    messages = [{"role": "user", "content": "Implement original request"}]
    bad = _journal(tmp_path, Replies({"choice": "invented_choice"}))
    with pytest.raises((ValueError, StructuredOutputValidationError)):
        bad.generate_structured_data("coder", messages, **kwargs)
    assert bad.rows == []
    good = _journal(tmp_path, Replies({"choice": "verified_choice"}))
    assert good.generate_structured_data("coder", messages, **kwargs) == {
        "choice": "verified_choice"
    }
    assert len(good.rows) == 1


def test_custom_lowerer_cannot_bypass_base_schema_publication(tmp_path):
    schema = {
        "type": "object",
        "properties": {"active": {"type": "boolean"}},
        "required": ["active"],
        "additionalProperties": False,
    }
    router = _journal(tmp_path, Replies({"active": "true"}))
    with pytest.raises((ValueError, StructuredOutputValidationError)):
        router.generate_validated_structured_data(
            "planner",
            [{"role": "user", "content": "authored state change"}],
            data_name="source_owner_validation",
            parameters=schema,
            validate=lambda value: value,
        )
    assert router.rows == []


def test_nonexistent_source_quote_is_not_a_durable_behavior(tmp_path):
    requirement = {
        "requirement_id": "original-A",
        "statement": "Activate the travel beacon",
        "source_span": {"text": "Activate the travel beacon"},
    }
    scope = {"requirements": [requirement]}
    bad = Replies({
        "status": "behavior",
        "intent": "Invent a different game action",
        "source_quote": "Player presses an invented key",
        "trigger": "An invented button",
        "effects": "Invent an effect",
        "state_reads": [],
        "state_writes": [],
    })
    journal = _journal(tmp_path, bad)
    produced = author_behavior_requirements(scope, journal)
    assert all(row.source_quote != "Player presses an invented key"
               for row in produced)
    assert any(row.source_status == "source_preserved_unresolved"
               for row in produced)
    assert journal.rows == []

    valid = Replies(
        {
            "status": "behavior",
            "intent": "Activate the travel beacon",
            "source_quote": "Activate the travel beacon",
            "trigger": "When the beacon is activated",
            "effects": "Activate the beacon",
            "state_reads": [],
            "state_writes": [],
        },
        {
            "status": "complete",
            "intent": "",
            "source_quote": "",
            "trigger": "",
            "effects": "",
            "state_reads": [],
            "state_writes": [],
        },
    )
    good = _journal(tmp_path, valid)
    accepted = author_behavior_requirements(scope, good)
    assert any(row.source_quote == requirement["statement"]
               for row in accepted)
    assert len(good.rows) == 2


def test_invalid_callback_java_expression_cannot_poison_resume(tmp_path):
    from minecraft_mod_ai.structured_output import StructuredOutputValidationError

    event = {"return_type": "example.CheckedResult", "parameters": []}
    symbols = {
        value: {"kind": "FIELD", "owner": event["return_type"], "name": value,
                "return_type": event["return_type"], "access": 25}
        for value in ("PASS", "SUCCESS")
    }
    invalid = _journal(tmp_path, Replies({
        "expression": "return example.CheckedResult.SUCCESS;",
    }))
    with pytest.raises(StructuredOutputValidationError, match="is not one of"):
        select_callback_results(invalid, event, symbols)
    assert invalid.rows == []

    model = Replies(
        {"expression": "example.CheckedResult.PASS"},
        {"expression": "example.CheckedResult.SUCCESS"},
    )
    accepted = select_callback_results(_journal(tmp_path, model), event, symbols)
    assert accepted == {
        "unhandled": "example.CheckedResult.PASS",
        "handled": "example.CheckedResult.SUCCESS",
    }
    assert len(model.calls) == 2


def test_transitive_source_hash_tracks_actual_helpers_but_not_unrelated_files(
    tmp_path, monkeypatch,
):
    import minecraft_mod_ai.implementation_source_closure as code

    root = tmp_path / "minecraft_mod_ai"
    root.mkdir()
    entry = root / "entry.py"
    helper = root / "helper.py"
    unrelated = root / "unrelated.py"
    entry.write_text(
        "def run():\n    from .helper import checked\n    return checked()\n",
        encoding="utf-8",
    )
    helper.write_text("def checked(): return 1\n", encoding="utf-8")
    unrelated.write_text("def not_called(): return 10\n", encoding="utf-8")
    monkeypatch.setattr(code, "_ROOT", root)
    first = fingerprint_installed_source_closure([entry], namespace="production:content")
    unrelated.write_text("def not_called(): return 22\n", encoding="utf-8")
    assert fingerprint_installed_source_closure(
        [entry], namespace="production:content") == first
    helper.write_text("def checked(): return 2\n", encoding="utf-8")
    assert fingerprint_installed_source_closure(
        [entry], namespace="production:content") != first
