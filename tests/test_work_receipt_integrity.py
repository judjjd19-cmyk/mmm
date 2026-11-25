from __future__ import annotations

import sqlite3
from pathlib import Path

from minecraft_mod_ai.work_graph import (
    DurableWorkLedger,
    WorkGraphPlan,
    WorkNode,
    WorkState,
)


def _ledger(tmp_path: Path) -> DurableWorkLedger:
    ledger = DurableWorkLedger(
        tmp_path / "work.sqlite",
        proposal_hash="sha256:proposal",
    )
    ledger.sync_plan(
        WorkGraphPlan(
            schema_version="mmm/production-work-graph-v1",
            proposal_hash="sha256:proposal",
            graph_hash="sha256:graph",
            module_count=2,
            nodes=(
                WorkNode("a", "generate", "sha256:a", (), {"kind": "a"}),
                WorkNode("b", "validate", "sha256:b", ("a",), {"kind": "b"}),
            ),
        )
    )
    return ledger


def test_receipt_hash_is_independent_from_artifact_output_hash(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    ledger.begin("a")
    ledger.succeed("a", {"files": ["a.java"]}, output_hash="sha256:artifact")

    with sqlite3.connect(ledger.path) as connection:
        output_hash, receipt_hash = connection.execute(
            "SELECT output_hash, receipt_hash FROM tasks WHERE node_id = 'a'"
        ).fetchone()

    assert output_hash == "sha256:artifact"
    assert receipt_hash.startswith("sha256:")
    assert receipt_hash != output_hash
    assert ledger.cached_receipt("a") == {"files": ["a.java"]}


def test_corrupt_task_receipt_is_invalidated_with_descendants_on_resume(
    tmp_path: Path,
) -> None:
    ledger = _ledger(tmp_path)
    ledger.begin("a")
    ledger.succeed("a", {"value": "a"})
    ledger.begin("b")
    ledger.succeed("b", {"value": "b"})

    with sqlite3.connect(ledger.path) as connection:
        connection.execute(
            "UPDATE tasks SET receipt_json = ? WHERE node_id = 'a'",
            ('{"value":"tampered"}',),
        )
        connection.commit()

    reopened = DurableWorkLedger(
        ledger.path,
        proposal_hash="sha256:proposal",
    )

    assert reopened.task("a")["state"] == WorkState.PENDING.value
    assert reopened.task("b")["state"] == WorkState.PENDING.value
    assert reopened.cached_receipt("a") is None
    assert reopened.cached_receipt("b") is None


def test_legacy_receipt_is_promoted_only_when_old_hash_proves_same_payload(
    tmp_path: Path,
) -> None:
    ledger = _ledger(tmp_path)
    ledger.begin("a")
    ledger.succeed("a", {"value": "legacy"})
    with sqlite3.connect(ledger.path) as connection:
        connection.execute("UPDATE tasks SET receipt_hash = NULL WHERE node_id = 'a'")
        connection.commit()

    reopened = DurableWorkLedger(
        ledger.path,
        proposal_hash="sha256:proposal",
    )

    assert reopened.cached_receipt("a") == {"value": "legacy"}
    with sqlite3.connect(ledger.path) as connection:
        receipt_hash = connection.execute(
            "SELECT receipt_hash FROM tasks WHERE node_id = 'a'"
        ).fetchone()[0]
    assert receipt_hash.startswith("sha256:")


def test_unverifiable_legacy_custom_output_hash_cannot_survive_resume(
    tmp_path: Path,
) -> None:
    ledger = _ledger(tmp_path)
    ledger.begin("a")
    ledger.succeed("a", {"value": "legacy"}, output_hash="sha256:artifact")
    with sqlite3.connect(ledger.path) as connection:
        connection.execute("UPDATE tasks SET receipt_hash = NULL WHERE node_id = 'a'")
        connection.commit()

    reopened = DurableWorkLedger(
        ledger.path,
        proposal_hash="sha256:proposal",
    )

    assert reopened.task("a")["state"] == WorkState.PENDING.value
    assert reopened.cached_receipt("a") is None


def test_corrupt_checkpoint_receipt_is_failed_and_cannot_be_reused(
    tmp_path: Path,
) -> None:
    ledger = _ledger(tmp_path)
    ledger.begin_checkpoint("checkpoint", stage="plan", input_hash="sha256:input")
    ledger.succeed_checkpoint(
        "checkpoint",
        input_hash="sha256:input",
        receipt={"plan": "trusted"},
    )
    with sqlite3.connect(ledger.path) as connection:
        connection.execute(
            "UPDATE checkpoints SET receipt_json = ? WHERE checkpoint_id = 'checkpoint'",
            ('{"plan":"tampered"}',),
        )
        connection.commit()

    reopened = DurableWorkLedger(
        ledger.path,
        proposal_hash="sha256:proposal",
    )

    assert reopened.cached_checkpoint(
        "checkpoint", input_hash="sha256:input"
    ) is None
    with sqlite3.connect(ledger.path) as connection:
        state, receipt_json, receipt_hash = connection.execute(
            "SELECT state, receipt_json, receipt_hash FROM checkpoints "
            "WHERE checkpoint_id = 'checkpoint'"
        ).fetchone()
    assert state == WorkState.FAILED.value
    assert receipt_json is None
    assert receipt_hash is None


def test_filtered_task_page_verifies_replacement_rows_after_invalidation(tmp_path):
    ledger = DurableWorkLedger(tmp_path / "page.sqlite", proposal_hash="sha256:proposal")
    nodes = tuple(WorkNode(name, "generate:test", "sha256:" + name, (), {})
                  for name in ("a", "b", "c", "d"))
    ledger.sync_plan(WorkGraphPlan(schema_version="mmm/production-work-graph-v1",
                                 proposal_hash="sha256:proposal", graph_hash="sha256:graph",
                                 module_count=4, nodes=nodes))
    for node in nodes:
        ledger.begin(node.node_id)
        ledger.succeed(node.node_id, {"value": node.node_id})
    with sqlite3.connect(ledger.path) as connection:
        connection.execute("UPDATE tasks SET receipt_json = ? WHERE node_id IN ('a','b','c')",
                           ('{"value":"corrupt"}',))
    page = ledger.tasks(limit=1, state=WorkState.SUCCEEDED)
    assert [row["node_id"] for row in page["tasks"]] == ["d"]
    assert page["next_cursor"] == ""
    assert all(ledger.task(name)["state"] == WorkState.PENDING.value
               for name in ("a", "b", "c"))


def test_receipt_compatibility_install_does_not_rebind_production_methods():
    from minecraft_mod_ai import work_graph
    from minecraft_mod_ai.work_graph_receipt_integrity_contract import install

    original = work_graph.DurableWorkLedger.succeed
    install(work_graph)
    assert work_graph.DurableWorkLedger.succeed is original


def test_fresh_work_evidence_invalidates_dependent_success(tmp_path):
    from minecraft_mod_ai.complete_orchestrator import CompleteProductionOrchestrator

    ledger = _ledger(tmp_path)
    mark = CompleteProductionOrchestrator._succeed_work_node
    mark(ledger, "a", {"value": "first"})
    mark(ledger, "b", {"value": "dependent"})
    mark(ledger, "a", {"value": "first"})
    assert ledger.cached_receipt("b") == {"value": "dependent"}
    mark(ledger, "a", {"value": "replacement"})
    assert ledger.cached_receipt("a") == {"value": "replacement"}
    assert ledger.task("b")["state"] == WorkState.PENDING.value
    assert ledger.cached_receipt("b") is None


def test_fresh_missing_evidence_revokes_previous_success(tmp_path):
    from minecraft_mod_ai.complete_orchestrator import CompleteProductionOrchestrator

    ledger = _ledger(tmp_path)
    mark = CompleteProductionOrchestrator._succeed_work_node
    mark(ledger, "a", {"value": "first"})
    mark(ledger, "b", {"value": "dependent"})
    CompleteProductionOrchestrator._require_work_node_input(ledger, "a", "missing")
    assert ledger.task("a")["state"] == WorkState.INPUT_REQUIRED.value
    assert ledger.cached_receipt("a") is None
    assert ledger.task("b")["state"] == WorkState.PENDING.value
