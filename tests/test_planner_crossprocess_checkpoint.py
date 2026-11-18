"""Actual stale-kernel checkpoint writes must not erase accepted source work."""
from __future__ import annotations

import pytest

from minecraft_mod_ai.planner_checkpoint import PlannerCheckpoint
from minecraft_mod_ai.checkpoint_transaction import CheckpointConcurrentConflict


def _instance(tmp_path, monkeypatch):
    monkeypatch.setenv("MMM_PLAN_CHECKPOINT_DIR", str(tmp_path))
    monkeypatch.setattr(
        "minecraft_mod_ai.planner_checkpoint._planner_contract_fingerprint",
        lambda: "source-code-owner-fingerprint",
    )
    return PlannerCheckpoint(prompt="Build a reusable gameplay engine", model_id="test-model")


def _feature(name):
    return {"requirement_id": name, "statement": "Preserve " + name}


def test_two_stale_instances_merge_independent_source_pages(tmp_path, monkeypatch):
    a = _instance(tmp_path, monkeypatch)
    b = _instance(tmp_path, monkeypatch)
    f1, f2 = _feature("a"), _feature("b")
    a.save_request_design_stage(f1, (), "state_model::variables", {}, {"a": 1})
    b.save_request_design_stage(f2, (), "persistence::transfer", {}, {"b": 2})
    replay = _instance(tmp_path, monkeypatch)
    assert replay.load_request_design_stage(f1, (), "state_model::variables", {}) == {"a": 1}
    assert replay.load_request_design_stage(f2, (), "persistence::transfer", {}) == {"b": 2}
    # The second kernel now includes the first kernel's accepted work.
    assert b.load_request_design_stage(f1, (), "state_model::variables", {}) == {"a": 1}


def test_two_stale_instances_cannot_overwrite_same_source_row(tmp_path, monkeypatch):
    a = _instance(tmp_path, monkeypatch)
    b = _instance(tmp_path, monkeypatch)
    f = _feature("same")
    a.save_request_design_stage(f, (), "state_model::variables", {}, {"value": "original"})
    with pytest.raises(CheckpointConcurrentConflict, match="CONCURRENT_RECORD_CONFLICT"):
        b.save_request_design_stage(
            f, (), "state_model::variables", {}, {"value": "contradiction"})
    replay = _instance(tmp_path, monkeypatch)
    assert replay.load_request_design_stage(f, (), "state_model::variables", {}) == {
        "value": "original",
    }


def test_conflicting_global_design_invalidation_cannot_revive_stale_work(tmp_path, monkeypatch):
    a = _instance(tmp_path, monkeypatch)
    b = _instance(tmp_path, monkeypatch)
    a.save_request_design_stage(_feature("created"), (), "state_model::variables", {}, {"a": 1})
    with pytest.raises(CheckpointConcurrentConflict, match="DESIGN_INVALIDATION_CONFLICT"):
        b.save_sections({"state_model": {"specification": {}}})
    replay = _instance(tmp_path, monkeypatch)
    assert replay.load_request_design_stage(
        _feature("created"), (), "state_model::variables", {}) == {"a": 1}


def test_stale_instances_can_merge_top_level_unrelated_records(tmp_path, monkeypatch):
    a = _instance(tmp_path, monkeypatch)
    b = _instance(tmp_path, monkeypatch)
    a.save_request_scope({"requirements": [{"requirement_id": "A"}]})
    b.save_request_design_stage(_feature("B"), (), "persistence::updates", {}, {"b": True})
    replay = _instance(tmp_path, monkeypatch)
    assert replay.load_request_scope() == {"requirements": [{"requirement_id": "A"}]}
    assert replay.load_request_design_stage(
        _feature("B"), (), "persistence::updates", {}) == {"b": True}

def test_failed_content_design_publication_is_not_visible_as_completed(tmp_path, monkeypatch):
    current = _instance(tmp_path, monkeypatch)
    catalog = {"requirements": [], "schema_version": "test-source"}
    current._select_catalog(catalog)
    before = current.load_content_design(catalog)
    assert before is None

    def rejected():
        raise CheckpointConcurrentConflict("PLANNER_CHECKPOINT_CONCURRENT_FIELD_CONFLICT")

    monkeypatch.setattr(current, "_write", rejected)
    with pytest.raises(CheckpointConcurrentConflict):
        current.save_content_design(catalog, {"modules": ["uncommitted"]})
    assert current.load_content_design(catalog) is None


def test_old_partial_writer_cannot_resurrect_pages_after_global_design_accepted(tmp_path, monkeypatch):
    stale = _instance(tmp_path, monkeypatch)
    canonical = _instance(tmp_path, monkeypatch)
    canonical.save_sections({"state_model": {"specification": {"variables": []}}})
    with pytest.raises(CheckpointConcurrentConflict, match="STALE_DESIGN_PRODUCER"):
        stale.save_request_design_stage(
            _feature("old"), (), "state_model::variables", {}, {"obsolete": True},
        )
    reread = _instance(tmp_path, monkeypatch)
    assert reread.load_request_design_stage(
        _feature("old"), (), "state_model::variables", {}) is None


def test_old_content_writer_cannot_cross_new_catalog(tmp_path, monkeypatch):
    stale = _instance(tmp_path, monkeypatch)
    current = _instance(tmp_path, monkeypatch)
    old_catalog = {"id": "original"}
    new_catalog = {"id": "different"}
    current.save_content_design(new_catalog, {"modules": [{"id": "new"}]})
    with pytest.raises(CheckpointConcurrentConflict, match="CONTENT_INVALIDATION_CONFLICT"):
        stale.save_content_design(old_catalog, {"modules": [{"id": "obsolete"}]})
    reread = _instance(tmp_path, monkeypatch)
    assert reread.load_content_design(new_catalog) == {
        "modules": [{"id": "new"}],
    }


def test_feature_finalization_conflicts_with_unknown_concurrent_partial(tmp_path, monkeypatch):
    feature = _feature("shared")
    stale = _instance(tmp_path, monkeypatch)
    fresh = _instance(tmp_path, monkeypatch)
    fresh.save_request_design_stage(
        feature, (), "persistence::transfer", {}, {"fresh": True},
    )
    with pytest.raises(CheckpointConcurrentConflict, match="RETIRED_PARTIAL_CONFLICT"):
        stale.save_request_design(feature, (), {"persistence": {"complete": True}})
    reread = _instance(tmp_path, monkeypatch)
    assert reread.load_request_design_stage(
        feature, (), "persistence::transfer", {}) == {"fresh": True}
