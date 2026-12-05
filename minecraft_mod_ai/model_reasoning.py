"""Carry host-owned repair intent into model requests."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator

_REPAIR_ACTIVE: ContextVar[bool] = ContextVar("model_repair_active", default=False)


@contextmanager
def repair_reasoning_scope(active: bool = True) -> Iterator[None]:
    """Mark semantic correction without changing its prompt or output schema."""
    token = _REPAIR_ACTIVE.set(active or _REPAIR_ACTIVE.get())
    try:
        yield
    finally:
        _REPAIR_ACTIVE.reset(token)


def repair_reasoning_metadata() -> dict[str, bool]:
    return {"mmm_repair_reasoning": True} if _REPAIR_ACTIVE.get() else {}
