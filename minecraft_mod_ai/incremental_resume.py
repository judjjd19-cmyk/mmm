"""Explicit-resume policy for an approved incremental feature graph.

Only stopped generation tasks in the SAME durable graph are resubmitted.
Successful features and their compiler/receipt evidence remain untouched.
No automatic in-run retry loop or prompt-specific error matching occurs here.
"""
from __future__ import annotations

from collections.abc import Sequence
from typing import Any


def requeue_stopped_generation(
    ledger: Any, generation_nodes: Sequence[Any], *, resume: bool,
) -> tuple[str, ...]:
    if not resume:
        return ()
    retried: list[str] = []
    for node in generation_nodes:
        node_id = str(node.node_id)
        state = str(ledger.task(node_id)["state"])
        if state in {"failed", "input_required"}:
            # The ledger itself checks that the task is stopped and that its
            # identity remains bound to the approved plan. Succeeded work is
            # never invalidated or recomputed by this recovery operation.
            ledger.retry(node_id)
            retried.append(node_id)
    return tuple(sorted(retried))