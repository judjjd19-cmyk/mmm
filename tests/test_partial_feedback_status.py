"""A delivered partial JAR is never an end-to-end PASS in trace evidence."""
from types import SimpleNamespace

import minecraft_mod_ai.execution_feedback_replan_contract as feedback


def test_partial_pipeline_result_records_partial_not_success(monkeypatch):
    events = []
    monkeypatch.setattr(
        feedback, "emit_root_cause",
        lambda event, **kwargs: events.append((event, kwargs)),
    )
    def execute(_self):
        return SimpleNamespace(status="PARTIAL_BUILD_ONLY", release_ready=False)
    result = feedback.execution_feedback_scoped(execute)(SimpleNamespace())
    assert result.status == "PARTIAL_BUILD_ONLY"
    matches = [kwargs for event, kwargs in events
               if event == "pipeline_boundary_result"]
    assert len(matches) == 1
    assert matches[0]["result"] == "PARTIAL"


def test_completed_pipeline_retains_normal_success_trace(monkeypatch):
    events = []
    monkeypatch.setattr(
        feedback, "emit_root_cause",
        lambda event, **kwargs: events.append((event, kwargs)),
    )
    def execute(_self):
        return SimpleNamespace(status="COMPLETE", release_ready=True)
    feedback.execution_feedback_scoped(execute)(SimpleNamespace())
    matches = [kwargs for event, kwargs in events
               if event == "pipeline_boundary_result"]
    assert len(matches) == 1
    assert matches[0]["result"] == "PASS"