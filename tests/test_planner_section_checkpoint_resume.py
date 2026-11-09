"""Partial feature planning must resume without reauthoring accepted sections."""
from copy import deepcopy

from minecraft_mod_ai.planner_checkpoint import PlannerCheckpoint
from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS


def _section():
    return {
        "specification": {
            **{name: [] for name in DETAIL_RECORDS["persistence"]},
            "inapplicable_concerns": [
                {"concern": concern, "reason": "Source requires no persistence"}
                for concern in DETAIL_RECORDS["persistence"]
            ],
        },
        "constraint_evidence_refs": [],
    }


def test_completed_section_restores_only_under_exact_feature_and_dependencies(tmp_path, monkeypatch):
    monkeypatch.setenv("MMM_PLAN_CHECKPOINT_DIR", str(tmp_path))
    feature = {
        "requirement_id": "source_a",
        "statement": "One source feature",
        "source_span": {"text": "one source feature"},
    }
    provenance = {"behavior_contract": {"source": "original"}}
    section = _section()
    kwargs = {"prompt": "One request", "model_id": "local-test", "target_version": "26.2"}
    checkpoint = PlannerCheckpoint(**kwargs)
    checkpoint.save_request_design_section(
        feature, [], "persistence", provenance, section,
    )
    loaded = PlannerCheckpoint(**kwargs).load_request_design_section(
        feature, [], "persistence", provenance,
    )
    assert loaded == section
    assert loaded is not section
    loaded["specification"]["stored_state"].append({"tampered": True})
    assert PlannerCheckpoint(**kwargs).load_request_design_section(
        feature, [], "persistence", provenance,
    ) == section
    assert checkpoint.load_request_design_section(
        feature, [], "persistence", {"behavior_contract": {"source": "changed"}},
    ) is None
    assert checkpoint.load_request_design_section(
        {**feature, "statement": "different source"}, [],
        "persistence", provenance,
    ) is None
    assert checkpoint.load_request_design_section(
        feature, [{"name": "new_shared"}], "persistence", provenance,
    ) is None


def test_full_feature_acceptance_clears_only_its_temporary_section_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("MMM_PLAN_CHECKPOINT_DIR", str(tmp_path))
    checkpoint = PlannerCheckpoint(prompt="Many features", model_id="checkpoint-test")
    feature_a = {"requirement_id": "a", "statement": "First"}
    feature_b = {"requirement_id": "b", "statement": "Second"}
    section = _section()
    checkpoint.save_request_design_section(feature_a, [], "persistence", {}, section)
    checkpoint.save_request_design_section(feature_b, [], "persistence", {}, section)
    checkpoint.save_request_design(feature_a, [], {"persistence": section})
    assert checkpoint.load_request_design(feature_a, []) == {"persistence": section}
    assert checkpoint.load_request_design_section(feature_a, [], "persistence", {}) is None
    assert checkpoint.load_request_design_section(feature_b, [], "persistence", {}) == section
