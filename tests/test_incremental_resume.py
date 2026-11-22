"""Resume is feature-scoped, never a global replanning loop."""
from __future__ import annotations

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