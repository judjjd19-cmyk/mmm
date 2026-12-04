"""Resume is feature-scoped, never a global replanning loop."""
from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

from minecraft_mod_ai.incremental_resume import requeue_stopped_generation


class Ledger:
    def __init__(self):
        self.state = {
            "ready": "succeeded",
            "failed": "failed",
            "waiting": "input_required",
            "new": "pending",
            "running": "running",
            "cancelled": "cancelled",
        }
        self.retried = []

    def task(self, node_id):
        return {"state": self.state[node_id]}

    def retry(self, node_id):
        assert self.state[node_id] in {"failed", "input_required"}
        self.state[node_id] = "pending"
        self.retried.append(node_id)


def test_explicit_resume_only_requeues_failed_and_input_required():
    ledger = Ledger()
    nodes = [
        SimpleNamespace(node_id=node_id)
        for node_id in ledger.state
    ]
    retried = requeue_stopped_generation(ledger, nodes, resume=True)
    assert retried == ("failed", "waiting")
    assert ledger.state["ready"] == "succeeded"
    assert ledger.state["running"] == "running"
    assert ledger.state["cancelled"] == "cancelled"
    assert ledger.state["new"] == "pending"
    assert requeue_stopped_generation(ledger, nodes, resume=True) == ()


def test_new_run_or_nonresumed_plan_never_mutates_prior_receipts():
    ledger = Ledger()
    nodes = [SimpleNamespace(node_id=node_id) for node_id in ledger.state]
    assert requeue_stopped_generation(ledger, nodes, resume=False) == ()
    assert ledger.retried == []
    assert ledger.state["ready"] == "succeeded"
    assert ledger.state["failed"] == "failed"


def test_resume_reopens_the_revision_with_the_exact_approved_plan(tmp_path):
    from minecraft_mod_ai.complete_orchestrator import CompleteProductionOrchestrator
    from minecraft_mod_ai.work_graph import WorkGraphPlan, WorkNode

    job = WorkNode("generate-content-00000000", "generate:content", "job-input", (), {})
    ready = WorkNode("generate-content-00000001", "generate:content", "ready-input", (), {})
    original = WorkGraphPlan(
        "mmm/production-work-graph-v1", "first-approval", "first-graph", 2, (job, ready),
    )
    current = replace(original, proposal_hash="second-approval", graph_hash="second-graph")
    runner = CompleteProductionOrchestrator(workspace_root=tmp_path)

    original_root, original_ledger, _ = runner._open_run("colab-run", original, resume=True)
    current_root, current_ledger, resumed = runner._open_run("colab-run", current, resume=True)
    assert not resumed
    assert current_root != original_root
    assert current_ledger.claim_ready("first-attempt")["node_id"] == job.node_id
    current_ledger.fail(job.node_id, "member body was rejected")
    current_ledger.begin(ready.node_id)
    current_ledger.succeed(ready.node_id, {"schema_version": "test-receipt-v1", "status": "SUCCEEDED"})
    successful_receipt = current_ledger.cached_receipt(ready.node_id)
    assert successful_receipt is not None

    reopened_root, reopened_ledger, resumed = runner._open_run("colab-run", current, resume=True)
    assert resumed
    assert reopened_root == current_root
    assert reopened_ledger.task(job.node_id)["attempt"] == 1
    assert requeue_stopped_generation(reopened_ledger, current.nodes, resume=True) == (job.node_id,)
    assert reopened_ledger.cached_receipt(ready.node_id) == successful_receipt
    assert original_ledger.task(job.node_id)["attempt"] == 0
    assert {path.name for path in tmp_path.iterdir()} == {"colab-run", "colab-run-revision-2"}
