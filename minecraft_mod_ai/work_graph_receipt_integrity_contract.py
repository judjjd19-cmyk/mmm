from __future__ import annotations

"""Compatibility surface for the canonical source-owned receipt implementation.

Do not replace ledger methods at import or test time. The same implementation
must handle production, resume, read boundaries and regression tests.
"""

from typing import Any


def _receipt_hash(receipt_json: str) -> str:
    from .work_graph import DurableWorkLedger

    return DurableWorkLedger._receipt_hash(receipt_json)


def install(work_graph_module: Any) -> None:
    cls = work_graph_module.DurableWorkLedger
    for name in ("succeed", "succeed_checkpoint", "cached_receipt",
                 "cached_checkpoint", "task", "tasks", "resume_run",
                 "export_receipts", "_verify_stored_receipts"):
        method = getattr(cls, name)
        if getattr(method, "__module__", "") != work_graph_module.__name__:
            raise RuntimeError("Receipt integrity must remain source-owned: " + name)
    if not getattr(cls.succeed, "_mmm_verifier_receipt_truth_integrated", False):
        raise RuntimeError("Verifier truth is not integrated into receipt persistence.")


__all__ = ["install"]
