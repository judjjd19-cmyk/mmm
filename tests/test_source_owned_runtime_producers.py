"""Regression gates for missing source-owned runtime observations."""
import pytest

from minecraft_mod_ai.feature_source_work_graph import (
    build_source_work_graph, require_runtime_observers,
)
from minecraft_mod_ai.host_rule_provenance import RuleMissingRuntimeProducer


def _graph():
    return build_source_work_graph(
        [{"behavior_id": "season", "trigger": "When a day begins",
          "runtime_state_reads": ["clock", "calendar", "crop_rules"]}],
        producer_obligations=[
            {"behavior_id": "season", "name": "calendar",
             "reason": "no_inspected_semantic_source"},
            {"behavior_id": "season", "name": "crop_rules",
             "reason": "no_inspected_semantic_source"},
        ],
        inspected_hooks=[{"event_id": "real#SERVER_TICK"}],
    )


def test_missing_read_handoff_requires_producer_jobs_and_preserves_order():
    behavior = {"behavior_id": "season",
                "runtime_state_reads": ["clock", "crop_rules", "calendar"]}
    missing = [{"name": "calendar", "reason": "no_inspected_semantic_source"},
               {"name": "crop_rules", "reason": "no_inspected_semantic_source"}]
    slots = require_runtime_observers(_graph(), behavior, missing)
    assert [row["source_name"] for row in slots] == ["crop_rules", "calendar"]
    assert len({row["name"] for row in slots}) == 2
    assert all(row["task_id"].startswith("runtime_producer:") for row in slots)


@pytest.mark.parametrize("missing", [
    [{"name": "unowned", "reason": "no_inspected_semantic_source"}],
    [{"name": "clock", "reason": "no_inspected_semantic_source"}],
    [{"name": "calendar", "reason": "no_single_callback_supplies_required_sources"}],
])
def test_unbacked_or_different_failures_keep_strict_provenance_gate(missing):
    with pytest.raises(RuleMissingRuntimeProducer):
        require_runtime_observers(
            _graph(),
            {"behavior_id": "season", "runtime_state_reads":
             ["clock", "calendar", "crop_rules", "unowned"]},
            missing,
        )


def test_unrelated_behavior_cannot_borrow_source_observer():
    with pytest.raises(RuleMissingRuntimeProducer):
        require_runtime_observers(
            _graph(),
            {"behavior_id": "other", "runtime_state_reads": ["calendar"]},
            [{"name": "calendar", "reason": "no_inspected_semantic_source"}],
        )
