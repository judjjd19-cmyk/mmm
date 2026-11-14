"""Planner-only successes must never become independent runtime evidence."""
from __future__ import annotations

import json

from minecraft_mod_ai import small_model_agent_policy as policy


def test_planner_output_is_recorded_as_unverified(tmp_path, monkeypatch):
    monkeypatch.setenv("MMM_AGENT_WORKFLOW_MEMORY_PATH", str(tmp_path / "memory.jsonl"))
    with policy._LOCK:
        policy._SESSION.clear()
    policy._record(("stage:design",), ("contract_first",), (), {"complete": True})
    rows = [json.loads(row) for row in (tmp_path / "memory.jsonl").read_text().splitlines()]
    assert len(rows) == 1
    assert rows[0]["verified_success"] is False
    assert rows[0]["evidence_class"] == "planner_schema_accepted_unverified"
    assert policy._matches(("stage:design",)) == []


def test_legacy_fake_verified_workflow_does_not_reduce_model_search(tmp_path, monkeypatch):
    path = tmp_path / "memory.jsonl"
    path.write_text(json.dumps({
        "schema_version": "mmm/small-agent-workflow-v1",
        "workflow_id": "sha256:legacy-unverified",
        "features": ["stage:design", "size:small"],
        "strategy_modules": ["minimal_complete_page"],
        "verified_success": True,
        "recovered_from": [],
    }) + "\n")
    monkeypatch.setenv("MMM_AGENT_WORKFLOW_MEMORY_PATH", str(path))
    with policy._LOCK:
        policy._SESSION.clear()
    assert policy._matches(("stage:design", "size:small")) == []
    assert policy.planner_search_width_hint("a simple request", "design", maximum=3) is None


def test_planner_prelude_never_claims_unproven_memory_verified():
    prompt = policy._policy(("contract_first",), [], "", 0)
    assert "A verified workflow" not in prompt
