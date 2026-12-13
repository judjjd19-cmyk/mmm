"""Check the entire semantic selection boundary, including actual router admission.

The contradictory old response is a recorded failure, not a production rule.
The runtime never depends on a feature name or on a preselected host.
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from itertools import product
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator

from minecraft_mod_ai.content_relation_adjudication import (
    _select_physical_host_set, adjudicate_relation_graph,
)
from minecraft_mod_ai.model_router import ModelRouter
from minecraft_mod_ai.model_output_atomicity_contract import (
    assert_atomic_model_schema, effective_model_transport_schema,
)
from minecraft_mod_ai.structured_output import StructuredOutputValidationError
from minecraft_mod_ai.planner_checkpoint import PlannerCheckpoint, PLANNING_ARCHIVE_MEMBER


class JournalRouter(ModelRouter):
    """Real router and fixed-template admission; only inference is injected."""
    def __init__(self, answers):
        self._agent_require_fresh_evidence = False
        self.answers = iter(answers)
        self.requests = []
        self.adapter = SimpleNamespace(generate=self._generate)

    def _generate(self, request):
        self.requests.append(request)
        return json.dumps(next(self.answers))

    def _generation_adapter(self, role):
        return SimpleNamespace(adapter="llama_cpp"), self.adapter

    def _tools_enabled(self, **kwargs):
        return False

    @contextmanager
    def _generation_scope(self, config):
        yield


def graph(names):
    entities = {name: {"entity_id": name, "kind": "block",
                       "role": "A registered placed device variant.",
                       "requirement_refs": ["r"]} for name in names}
    entity = {"entity_id": "storage", "kind": "block_entity",
              "role": "State attached to the registered device variants.",
              "requirement_refs": ["r"]}
    entities["storage"] = entity
    witnesses = {"w": {"requirement_id": "r",
                       "text": "Store the installed device's runtime state."}}
    return entity, entities, witnesses


def invoke(router, names, progress=None, checkpoint=None):
    entity, entities, witnesses = graph(names)
    return _select_physical_host_set(
        router, {}, {}, "storage", list(names), entity, entities, witnesses,
        progress or {}, checkpoint,
    )


@pytest.mark.parametrize("names", [
    ("device_a", "device_b", "device_c", "device_d", "device_e"),
    ("station",), ("machine_x", "machine_y", "machine_z"),
])
def test_all_existing_host_subsets_have_one_authority(names):
    for flags in product((False, True), repeat=len(names)):
        if not any(flags):
            continue
        receipt = {}
        raw = {"blocks": dict(zip(names, flags)), "witness": "w"}
        router = JournalRouter([raw])
        expected = sorted(n for n, flag in zip(names, flags) if flag)
        choice, mode, hosts = invoke(router, names, checkpoint=lambda k, v: receipt.update({k: v}))
        assert mode == "existing_blocks" and hosts == expected
        assert choice == {"mode": mode, "blocks": hosts, "witness": "w"}
        assert len(router.requests) == 1 and len(receipt) == 1
        replay = JournalRouter([])
        assert invoke(replay, names, progress=receipt) == (choice, mode, hosts)
        assert not replay.requests


def test_old_contradictory_reply_cannot_be_admitted():
    # The original production failure selected an existing physical host
    # and simultaneously requested an unrelated, contradictory owned block.
    names = ("autumn_crop_block", "cooking_station", "spring_crop_block",
             "summer_crop_block", "winter_crop_block")
    old = {"mode": "owned_block", "blocks": dict.fromkeys(names, False), "witness": "w"}
    old["blocks"]["cooking_station"] = True
    stored = {}
    with pytest.raises(StructuredOutputValidationError):
        invoke(JournalRouter([old]), names, checkpoint=lambda k, v: stored.update({k: v}))
    assert stored == {}
    # Replay the actual non-redundant selection ports against the new
    # transport, not a hard-coded correction in the production implementation.
    choice, mode, hosts = invoke(JournalRouter([{k: v for k, v in old.items() if k != "mode"}]),
                                 names, checkpoint=lambda k, v: stored.update({k: v}))
    assert mode == "existing_blocks" and hosts == ["cooking_station"]


def test_empty_selection_requires_separate_evidence_and_unresolved_is_not_cached():
    names = ("a", "b")
    no_hosts = {"blocks": dict.fromkeys(names, False), "witness": "w"}
    stored = {}
    checkpoint = lambda k, v: stored.update({k: v})
    failed = JournalRouter([no_hosts, {"disposition": "unresolved", "witness": "w"}])
    with pytest.raises(ValueError, match="BLOCK_ENTITY_HOST_SET_UNRESOLVED"):
        invoke(failed, names, checkpoint=checkpoint)
    assert stored == {} and len(failed.requests) == 2
    successful = JournalRouter([no_hosts, {"disposition": "owned_block", "witness": "w"}])
    choice, mode, hosts = invoke(successful, names, progress=stored, checkpoint=checkpoint)
    assert mode == "owned_block" and hosts == []
    assert len(stored) == 1
    replay = JournalRouter([])
    assert invoke(replay, names, progress=stored) == (choice, mode, hosts)
    assert len(replay.requests) == 0


def test_physical_relationship_not_readjudicated_by_ordinary_reviewer(monkeypatch):
    import minecraft_mod_ai.content_relation_adjudication as relation
    names = ("a", "b")
    entity, entities, witnesses = graph(names)
    physical = [{"source_id": "storage", "target_id": name, "relation_type": "requires"}
                for name in names]
    ordinary = {"source_id": "a", "target_id": "b", "relation_type": "requires"}
    seen = []
    def ordinary_review(router, template, normalized, candidates, **kwargs):
        seen.extend(candidates)
        return []
    monkeypatch.setattr(relation, "review_source_edges", ordinary_review)
    monkeypatch.setattr(relation, "_physical_host_witnesses", lambda *a: witnesses)
    router = JournalRouter([{"blocks": {"a": True, "b": False}, "witness": "w"}])
    edges, metadata = adjudicate_relation_graph(
        router, {}, {}, [ordinary, *physical], entities=entities, pair_contexts={})
    assert seen == [ordinary]
    assert len(router.requests) == 1
    assert [edge["target_id"] for edge in edges] == ["a"]
    assert metadata["_physical_host_contracts"]["storage"]["mode"] == "existing_blocks"


def test_production_checkpoint_archive_retains_only_its_bound_ledger(tmp_path, monkeypatch):
    import zipfile
    from minecraft_mod_ai.colab_run_modes import download_failure_logs
    monkeypatch.setenv("MMM_PLAN_CHECKPOINT_DIR", str(tmp_path / "first"))
    monkeypatch.setenv("MMM_ROOT_CAUSE_TRACE_PATH", str(tmp_path / "trace" / "root_cause.jsonl"))
    monkeypatch.setattr("minecraft_mod_ai.colab_run_modes.download_colab_zip", lambda p: True)
    args = {"prompt": "One accepted plan", "model_id": "model", "target_version": "26.2"}
    catalog = {"requirements": ["r"]}
    ledger = PlannerCheckpoint(**args)
    ledger.content_progress(catalog)
    ledger.save_content_record("accepted", {"value": "exact receipt"})
    unrelated = PlannerCheckpoint(**{**args, "prompt": "Unrelated"})
    unrelated.save_request_scope({"private": "not exported"})
    result = download_failure_logs(tmp_path / "out", stage="production",
                                   planning_checkpoint=ledger.path)
    with zipfile.ZipFile(result) as archive:
        assert archive.read(PLANNING_ARCHIVE_MEMBER) == ledger.path.read_bytes()
        assert b"not exported" not in archive.read(PLANNING_ARCHIVE_MEMBER)
    monkeypatch.setenv("MMM_PLAN_CHECKPOINT_DIR", str(tmp_path / "fresh"))
    restored = PlannerCheckpoint(**args, recovery_archive=result)
    assert restored.content_progress(catalog) == {"accepted": {"value": "exact receipt"}}
    with pytest.raises(ValueError, match="PLANNING_CHECKPOINT_INPUT_MISMATCH"):
        PlannerCheckpoint(**{**args, "prompt": "Changed"}, recovery_archive=result)
