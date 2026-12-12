"""Preserve the latest accepted authored plan before compiling its execution graph."""
from contextvars import ContextVar
from contextlib import contextmanager

_SINK = ContextVar("mmm_prepared_plan_snapshot_sink", default=None)


@contextmanager
def prepared_plan_snapshot(sink):
    token = _SINK.set(sink)
    try:
        yield
    finally:
        _SINK.reset(token)


def persist_prepared_plan(plan):
    sink = _SINK.get()
    if sink is not None:
        if not getattr(plan, "typed_plan_ir", None):
            raise ValueError("PREPARED_PLAN_TYPED_IR_REQUIRED")
        sink(plan)


def persist_runtime_ready_plan(router, plan, adapter, design):
    from .block_instance_sampling_plan import bind_sampling_plan
    plan = bind_sampling_plan(router, plan, adapter.minecraft_version)
    design["authored_plan"] = plan.to_dict()
    persist_prepared_plan(plan)
    return plan
