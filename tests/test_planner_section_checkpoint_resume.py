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


def test_accepted_batch_stage_is_input_addressed_and_removed_after_full_feature(tmp_path, monkeypatch):
    monkeypatch.setenv("MMM_PLAN_CHECKPOINT_DIR", str(tmp_path))
    feature = {"requirement_id": "feature_1", "statement": "Source feature"}
    section = _section()
    checkpoint = PlannerCheckpoint(prompt="Source feature", model_id="stage-test")
    inputs = {"absolute_offset": 20, "schema": "canonical-page-v1",
              "source_revision": "source-only"}
    checkpoint.save_request_design_stage(
        feature, [], "persistence::stored_state::batch:20", inputs,
        [{"index": 1, "value": {"stored_state": [{"state": "x"}]}}],
    )
    saved = PlannerCheckpoint(
        prompt="Source feature", model_id="stage-test",
    ).load_request_design_stage(
        feature, [], "persistence::stored_state::batch:20", inputs,
    )
    assert saved[0]["value"]["stored_state"][0]["state"] == "x"
    assert checkpoint.load_request_design_stage(
        feature, [], "persistence::stored_state::batch:20",
        {**inputs, "absolute_offset": 24},
    ) is None
    checkpoint.save_request_design_section(
        feature, [], "persistence", {}, section,
    )
    assert checkpoint.load_request_design_stage(
        feature, [], "persistence::stored_state::batch:20", inputs,
    ) is None


def test_full_request_checkpoint_clears_temporary_stage_and_section_data(tmp_path, monkeypatch):
    monkeypatch.setenv("MMM_PLAN_CHECKPOINT_DIR", str(tmp_path))
    feature = {"requirement_id": "one", "statement": "one"}
    section = _section()
    checkpoint = PlannerCheckpoint(prompt="one request", model_id="full-test")
    checkpoint.save_request_design_section(feature, [], "persistence", {}, section)
    checkpoint.save_request_design_stage(
        feature, [], "persistence::stored_state::batch:0",
        {"proof": "source"}, {"record": "accepted"},
    )
    checkpoint.save_sections({"persistence": section})
    reloaded = PlannerCheckpoint(prompt="one request", model_id="full-test")
    assert reloaded.load_sections() == {"persistence": section}
    assert reloaded.load_request_design_section(feature, [], "persistence", {}) is None
    assert reloaded.load_request_design_stage(
        feature, [], "persistence::stored_state::batch:0", {"proof": "source"},
    ) is None


def test_unscoped_request_uses_exact_original_prompt_as_checkpoint_owner(monkeypatch):
    from minecraft_mod_ai import request_structured_design as request_design

    recorded = []

    def author(_router, prompt, **kwargs):
        recorded.append((prompt, kwargs))
        return {}

    monkeypatch.setattr(request_design.design, "author_structured_sections", author)
    checkpoint = object()
    request_design.author_request_structured_sections(
        object(), "A generic source requirement", {"requirements": []},
        checkpoint=checkpoint,
    )
    request_design.author_request_structured_sections(
        object(), "A DIFFERENT source requirement", {"requirements": []},
        checkpoint=checkpoint,
    )
    assert len(recorded) == 2
    assert recorded[0][1]["checkpoint"] is checkpoint
    assert recorded[0][1]["feature"]["requirement_id"] != recorded[1][1]["feature"]["requirement_id"]
    assert recorded[0][1]["feature"]["source_span"]["text"] == "A generic source requirement"


def test_semantically_failed_section_eviction_preserves_other_accepted_sections(tmp_path, monkeypatch):
    monkeypatch.setenv("MMM_PLAN_CHECKPOINT_DIR", str(tmp_path))
    feature = {"requirement_id": "one", "statement": "source one"}
    ckpt = PlannerCheckpoint(prompt="request", model_id="failed-section")
    persistence_inputs = {"cursor": "first_page"}
    other_inputs = {"cursor": "other_page"}
    ckpt.save_request_design_stage(
        feature, [], "persistence::stored_state::batch:0",
        persistence_inputs, {"rows": ["needs reauthoring"]},
    )
    ckpt.save_request_design_stage(
        feature, [], "verification::success_cases::batch:0",
        other_inputs, {"rows": ["accepted"]},
    )
    ckpt.invalidate_request_design_stages(feature, "persistence")
    restarted = PlannerCheckpoint(prompt="request", model_id="failed-section")
    assert restarted.load_request_design_stage(
        feature, [], "persistence::stored_state::batch:0",
        persistence_inputs,
    ) is None
    assert restarted.load_request_design_stage(
        feature, [], "verification::success_cases::batch:0",
        other_inputs,
    ) == {"rows": ["accepted"]}


def test_rejected_full_design_invalidates_feature_and_page_caches(tmp_path, monkeypatch):
    monkeypatch.setenv("MMM_PLAN_CHECKPOINT_DIR", str(tmp_path))
    ckpt = PlannerCheckpoint(prompt="Generic feature", model_id="reject-all")
    feature = {"requirement_id": "source_1", "statement": "Source"}
    state = _section()
    ckpt.save_request_design(feature, [], {"persistence": state})
    ckpt.save_request_design_section(feature, [], "persistence", {}, state)
    ckpt.save_request_design_stage(feature, [], "persistence::counts", {"a": 1}, {"n": 1})
    ckpt.save_sections({"persistence": state})
    ckpt.clear_sections()
    resumed = PlannerCheckpoint(prompt="Generic feature", model_id="reject-all")
    assert resumed.load_sections() is None
    assert resumed.load_request_design(feature, []) is None
    assert resumed.load_request_design_section(feature, [], "persistence", {}) is None
    assert resumed.load_request_design_stage(
        feature, [], "persistence::counts", {"a": 1},
    ) is None


def test_failed_feature_checkpoint_write_does_not_publish_memory_only_success(tmp_path, monkeypatch):
    import pytest

    monkeypatch.setenv("MMM_PLAN_CHECKPOINT_DIR", str(tmp_path))
    ckpt = PlannerCheckpoint(prompt="Generic feature", model_id="atomic-save")
    feature = {"requirement_id": "source_2", "statement": "Source"}
    section = _section()
    ckpt.save_request_design_section(feature, [], "persistence", {}, section)
    original = ckpt._write

    def fail():
        raise OSError("simulated storage failure")

    monkeypatch.setattr(ckpt, "_write", fail)
    with pytest.raises(OSError, match="storage failure"):
        ckpt.save_request_design(feature, [], {"persistence": section})
    assert ckpt.load_request_design(feature, []) is None
    assert ckpt.load_request_design_section(feature, [], "persistence", {}) == section
    monkeypatch.setattr(ckpt, "_write", original)
    ckpt.save_request_design(feature, [], {"persistence": section})
    assert ckpt.load_request_design(feature, []) == {"persistence": section}


def test_planning_failure_zip_resumes_only_matching_accepted_work(tmp_path, monkeypatch):
    import zipfile
    import pytest
    from minecraft_mod_ai.colab_run_modes import download_failure_logs
    from minecraft_mod_ai.planner_checkpoint import PLANNING_ARCHIVE_MEMBER

    monkeypatch.setenv("MMM_PLAN_CHECKPOINT_DIR", str(tmp_path / "first"))
    monkeypatch.setenv("MMM_ROOT_CAUSE_TRACE_PATH", str(tmp_path / "trace" / "root_cause.jsonl"))
    monkeypatch.setattr("minecraft_mod_ai.colab_run_modes.download_colab_zip", lambda p: True)
    args = dict(prompt="Keep my work", model_id="planner", target_version="26.2")
    feature = {"requirement_id": "req"}
    ck = PlannerCheckpoint(**args)
    ck.save_request_design_stage(feature, {}, "algorithm::steps::batch:0", {"count": 1}, ["accepted"])
    unrelated = PlannerCheckpoint(**{**args, "prompt": "Other request"})
    unrelated.save_request_scope({"private": "unrelated"})
    output = tmp_path / "out"
    result = download_failure_logs(output, stage="planning", planning_checkpoint=ck.path)
    with zipfile.ZipFile(result) as archive:
        assert archive.read(PLANNING_ARCHIVE_MEMBER) == ck.path.read_bytes()
    monkeypatch.setenv("MMM_PLAN_CHECKPOINT_DIR", str(tmp_path / "fresh"))
    with pytest.raises(ValueError, match="INPUT_MISMATCH"):
        PlannerCheckpoint(**{**args, "prompt": "Wrong input"}, recovery_archive=result)
    restored = PlannerCheckpoint(**args, recovery_archive=result)
    assert restored.load_request_design_stage(feature, {}, "algorithm::steps::batch:0", {"count": 1}) == ["accepted"]
    restored.save_request_scope({"stage": "newer"})
    assert PlannerCheckpoint(**args, recovery_archive=result).load_request_scope() == {"stage": "newer"}
    later = download_failure_logs(output, stage="planning")
    assert later != result
    with pytest.raises(ValueError, match="CHECKPOINT_MISSING"):
        PlannerCheckpoint(**args, recovery_archive=later)
