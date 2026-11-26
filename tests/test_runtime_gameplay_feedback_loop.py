"""Behavior-level gameplay observation -> owner repair re-entry regression."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from minecraft_mod_ai import complete_orchestrator_services as services
from minecraft_mod_ai import execution_feedback_replan_contract as feedback
from minecraft_mod_ai.runtime_gameplay_feedback import (
    RuntimeGameplayFailure,
    load_runtime_repair_intents,
    save_runtime_repair_intent,
)
from minecraft_mod_ai.complete_runtime_evidence import playtest_evidence_passed


class _ObservedBot:
    """Only test evidence adapters; never claim this is a Minecraft E2E run."""

    ACTIONS = frozenset({"connect", "disconnect", "use_item", "inventory", "status", "wait_for"})
    WAIT_FOR_CONDITIONS = frozenset({"inventory_contains"})
    match_after_interaction = False

    def __init__(self):
        self.waits = 0
        self.closed = False

    def call(self, action, **params):
        if action == "connect":
            return {"connected": True}
        if action == "use_item":
            return {"used": True}
        if action == "wait_for":
            self.waits += 1
            return {"matched": self.waits > 1 and self.match_after_interaction,
                    "type": "inventory_contains", "count": 0}
        if action == "inventory":
            return {"items": []}
        raise AssertionError("Unrecognized fake bot action")

    def close(self):
        self.closed = True


_ACTIONS = [
    {"action": "use_item", "params": {}},
    {"action": "wait_for", "module_id": "garden",
     "acceptance_test": "harvest adds item",
     "params": {"condition": {"type": "inventory_contains", "item": "demo:crop"}}},
]


def _failure(*, owner="garden", before=False, after=False):
    return RuntimeGameplayFailure(
        module_id=owner, acceptance_test="harvest adds item",
        condition={"type": "inventory_contains", "item": "demo:crop"},
        precondition={"matched": before, "type": "inventory_contains"},
        observation={"matched": after, "type": "inventory_contains"},
        interaction_results=[{"action": "use_item", "result": {"used": True}}],
    )


def test_negative_real_playtest_assertion_is_explicit_observation(monkeypatch):
    monkeypatch.setattr(services, "MineflayerBridge", _ObservedBot)
    with pytest.raises(RuntimeGameplayFailure) as raised:
        services.run_playtest(_ACTIONS, ("harvest adds item",))
    exc = raised.value
    assert exc.module_id == "garden"
    assert exc.observation["precondition"]["matched"] is False
    assert exc.observation["result"]["matched"] is False
    assert exc.observation["prior_interactions"][-1]["action"] == "use_item"
    accepted = feedback.runtime_gameplay_failure_feedback(exc)
    assert accepted["module_ids"] == ["garden"]
    assert accepted["failure_scope"] == "runtime_gameplay_observation"


def test_matched_real_playtest_does_not_request_regeneration(monkeypatch):
    class _SuccessBot(_ObservedBot):
        match_after_interaction = True
    monkeypatch.setattr(services, "MineflayerBridge", _SuccessBot)
    receipt = services.run_playtest(_ACTIONS, ("harvest adds item",))
    assert receipt["status"] == "PASS"
    assert receipt["results"][2]["module_id"] == "garden"
    assert playtest_evidence_passed(receipt, ("harvest adds item",))


@pytest.mark.parametrize("owner,before,after", [
    ("", False, False), ("garden", True, False),
    ("garden", False, True),
])
def test_unscoped_or_nonnegative_observations_cannot_trigger_repair(owner, before, after):
    assert feedback.runtime_gameplay_failure_feedback(
        _failure(owner=owner, before=before, after=after)
    ) is None


def test_runtime_feedback_persists_by_owner_and_detects_tampering(tmp_path):
    ledger = SimpleNamespace(path=tmp_path / "work-ledger.sqlite3")
    first = feedback.runtime_gameplay_failure_feedback(_failure())
    save_runtime_repair_intent(ledger, first)
    loaded = load_runtime_repair_intents(ledger)
    assert set(loaded) == {"garden"}
    assert loaded["garden"]["runtime_observation"]["result"]["matched"] is False
    second = feedback.runtime_gameplay_failure_feedback(_failure(owner="other"))
    save_runtime_repair_intent(ledger, second)
    assert set(load_runtime_repair_intents(ledger)) == {"garden", "other"}
    path = tmp_path / "runtime-repair-intents.json"
    parsed = json.loads(path.read_text(encoding="utf-8"))
    parsed["owners"]["garden"]["acceptance_test"] = "different"
    path.write_text(json.dumps(parsed), encoding="utf-8")
    with pytest.raises(ValueError, match="HASH_INVALID"):
        load_runtime_repair_intents(ledger)


def test_execution_reenters_for_exact_approved_runtime_owner(tmp_path, monkeypatch):
    monkeypatch.setattr(feedback, "emit_root_cause", lambda *a, **k: None)

    class _Ledger:
        path = tmp_path / "work-ledger.sqlite3"
        def __init__(self):
            self.invalidations = []
        def invalidate_execution_feedback(self, row):
            self.invalidations.append(row)
            return {
                "feedback_fingerprint": "sha256:first",
                "global_replan_required": False,
                "impacted_generation_node_ids": ["generate:garden"],
            }

    class _Owner:
        def __init__(self):
            self.calls = 0
            self.ledger = _Ledger()
        @feedback.execution_feedback_scoped
        def execute(self, proposal, **kwargs):
            self.calls += 1
            self._mmm_feedback_ledger = self.ledger
            self._mmm_feedback_plan = object()
            if self.calls == 1:
                raise _failure()
            assert kwargs["options"].resume is True
            return "regenerated"

    owner = _Owner()
    proposal = SimpleNamespace(
        acceptance_tests=("harvest adds item",),
        modules=(SimpleNamespace(module_id="garden"),),
    )
    assert owner.execute(proposal) == "regenerated"
    assert owner.calls == 2
    assert len(owner.ledger.invalidations) == 1
    assert owner.ledger.invalidations[0]["module_ids"] == ["garden"]
    assert set(load_runtime_repair_intents(owner.ledger)) == {"garden"}


def test_repeated_unfixed_observation_cannot_loop_forever(tmp_path, monkeypatch):
    monkeypatch.setattr(feedback, "emit_root_cause", lambda *a, **k: None)

    class _Ledger:
        path = tmp_path / "work-ledger.sqlite3"
        def invalidate_execution_feedback(self, row):
            return {
                "feedback_fingerprint": "sha256:repeat",
                "global_replan_required": False,
                "impacted_generation_node_ids": ["generate:garden"],
            }

    class _Owner:
        def __init__(self):
            self.calls = 0
            self._mmm_feedback_ledger = _Ledger()
            self._mmm_feedback_plan = object()
        @feedback.execution_feedback_scoped
        def execute(self, proposal, **kwargs):
            self.calls += 1
            raise _failure()

    proposal = SimpleNamespace(
        acceptance_tests=("harvest adds item",),
        modules=(SimpleNamespace(module_id="garden"),),
    )
    owner = _Owner()
    with pytest.raises(RuntimeGameplayFailure):
        owner.execute(proposal)
    assert owner.calls == 2


def test_observed_feedback_changes_generator_input_instead_of_reusing_cache():
    source = Path(__file__).resolve().parents[1] / "minecraft_mod_ai"
    checkpoint = (source / "artifact_job_checkpoint.py").read_text(encoding="utf-8")
    dispatcher = (source / "integrity_dispatcher.py").read_text(encoding="utf-8")
    construction = (source / "construction_generation.py").read_text(encoding="utf-8")
    journal = (source / "construction_journal.py").read_text(encoding="utf-8")
    assert '"runtime_repair_feedback_sha256": digest(repair_feedback)' in checkpoint
    from minecraft_mod_ai.artifact_job_checkpoint import _can_refresh_generator_validation
    inputs = {
        "is_generator": True, "repair_feedback": None, "source_recovery": None,
        "target_changed": True, "sources_match": True, "dependencies_match": True,
        "compatible_input": True, "language": "java", "java_classpath": ["target.jar"],
    }
    assert _can_refresh_generator_validation(**inputs) is True
    assert _can_refresh_generator_validation(
        **{**inputs, "repair_feedback": {"observation": "failed"}}) is False
    assert _can_refresh_generator_validation(
        **{**inputs, "source_recovery": {"job_id": "producer"}}) is False
    assert _can_refresh_generator_validation(
        **{**inputs, "repair_feedback": {}, "source_recovery": {}}) is False
    for flag in ("is_generator", "target_changed", "sources_match",
                 "dependencies_match", "compatible_input"):
        assert _can_refresh_generator_validation(**{**inputs, flag: False}) is False
    assert _can_refresh_generator_validation(**{**inputs, "java_classpath": []}) is False
    assert _can_refresh_generator_validation(
        **{**inputs, "language": "json", "java_classpath": []}) is True
    # The actual checkpoint execution must call the same tested decision.
    import ast
    tree = ast.parse(checkpoint)
    assert any(
        isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "validation_refresh"
                for target in node.targets)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
        and node.value.func.id == "_can_refresh_generator_validation"
        and {"repair_feedback", "source_recovery"} <= {kw.arg for kw in node.value.keywords}
        for node in ast.walk(tree)
    )
    assert 'extra_context["runtime_repair_feedback"] = repair_feedback' in dispatcher
    assert "runtime_repair_feedback_sha256" in construction
    assert "_ObservedFailureRouter(router, observed)" in journal


def test_failed_feature_evidence_contains_only_its_interaction_phase(monkeypatch):
    class TwoPhaseBot(_ObservedBot):
        def __init__(self):
            super().__init__()
            self.phase = 0
        def call(self, action, **params):
            if action == "use_item":
                self.phase += 1
                return {"used": True}
            if action == "wait_for":
                return {"matched": params.get("timeout_ms") != 1 and self.phase == 1,
                        "type": "inventory_contains"}
            return super().call(action, **params)
    monkeypatch.setattr(services, "MineflayerBridge", TwoPhaseBot)
    actions = [*_ACTIONS, {"action": "use_item", "params": {}},
        {"action": "wait_for", "module_id": "storage", "acceptance_test": "store item",
         "params": {"condition": {"type": "inventory_contains", "item": "demo:stored"}}}]
    with pytest.raises(RuntimeGameplayFailure) as raised:
        services.run_playtest(actions, ("harvest adds item", "store item"))
    evidence = raised.value.observation
    assert evidence["module_id"] == "storage"
    assert evidence["phase_id"] == 1 and evidence["action_index"] == 3
    assert [row["action_index"] for row in evidence["prior_interactions"]] == [2]
    assert evidence["passed_assertions"][0]["module_id"] == "garden"


def test_phase_receipt_rejects_cross_feature_assertion_rebinding(monkeypatch):
    class Success(_ObservedBot):
        match_after_interaction = True
    monkeypatch.setattr(services, "MineflayerBridge", Success)
    receipt = services.run_playtest(_ACTIONS, ("harvest adds item",))
    assert playtest_evidence_passed(receipt, ("harvest adds item",))
    receipt["results"][2]["phase_id"] = 9
    assert not playtest_evidence_passed(receipt, ("harvest adds item",))


def test_distinct_features_do_not_share_three_attempt_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(feedback, "emit_root_cause", lambda *a, **k: None)
    owners = tuple("feature" + str(i) for i in range(5))
    class Ledger:
        path = tmp_path / "work-ledger.sqlite3"
        def __init__(self):
            self.invalidations = []
        def invalidate_execution_feedback(self, row):
            owner = row["module_ids"][0]
            self.invalidations.append(owner)
            return {"feedback_fingerprint": owner,
                    "global_replan_required": False,
                    "impacted_generation_node_ids": ["generate:" + owner]}
    class Production:
        def __init__(self):
            self.calls = 0
            self._mmm_feedback_ledger = Ledger()
            self._mmm_feedback_plan = object()
        @feedback.execution_feedback_scoped
        def execute(self, proposal, **kwargs):
            self.calls += 1
            if self.calls <= len(owners):
                raise _failure(owner=owners[self.calls - 1])
            return "finished"
    production = Production()
    proposal = SimpleNamespace(acceptance_tests=("harvest adds item",),
        modules=tuple(SimpleNamespace(module_id=owner) for owner in owners))
    assert production.execute(proposal) == "finished"
    assert production._mmm_feedback_ledger.invalidations == list(owners)


def test_different_feature_owners_require_separate_interactions(monkeypatch):
    class MustNotConnect(_ObservedBot):
        def __init__(self):
            raise AssertionError("ambiguous feature scope must fail before connecting")
    monkeypatch.setattr(services, "MineflayerBridge", MustNotConnect)
    actions = [*_ACTIONS,
        {"action": "wait_for", "module_id": "storage", "acceptance_test": "store item",
         "params": {"condition": {"type": "inventory_contains", "item": "demo:stored"}}}]
    with pytest.raises(services.CompleteProductionError, match="PLAYTEST_FEATURE_PHASE_AMBIGUOUS"):
        services.run_playtest(actions, ("harvest adds item", "store item"))


def test_cross_phase_negative_observation_cannot_authorize_repair(monkeypatch):
    monkeypatch.setattr(services, "MineflayerBridge", _ObservedBot)
    with pytest.raises(RuntimeGameplayFailure) as raised:
        services.run_playtest(_ACTIONS, ("harvest adds item",))
    error = raised.value
    assert feedback.runtime_gameplay_failure_feedback(error) is not None
    error.observation["prior_interactions"][0]["phase_id"] = 99
    assert feedback.runtime_gameplay_failure_feedback(error) is None
