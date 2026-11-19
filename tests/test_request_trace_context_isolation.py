"""No mutable process-global ContextVar default across parallel planner requests."""
import threading
import pytest

from minecraft_mod_ai import model_completion_trace, root_cause_trace


@pytest.mark.parametrize("context", [
    model_completion_trace._CONTEXT,
    root_cause_trace._DIAGNOSTIC_CONTEXT,
])
def test_unbound_request_context_cannot_be_modified(context):
    with pytest.raises(TypeError):
        context.get()["poison_job"] = "cross_request"


def test_model_completion_trace_context_is_nested_copy_on_write():
    assert "job_id" not in model_completion_trace._CONTEXT.get()
    with model_completion_trace.completion_trace_context(job_id="first"):
        assert model_completion_trace._CONTEXT.get()["job_id"] == "first"
        with model_completion_trace.completion_trace_context(job_id="inner"):
            assert model_completion_trace._CONTEXT.get()["job_id"] == "inner"
        assert model_completion_trace._CONTEXT.get()["job_id"] == "first"
    assert "job_id" not in model_completion_trace._CONTEXT.get()


def test_root_diagnostics_do_not_modify_unbound_default():
    assert "stage" not in root_cause_trace._DIAGNOSTIC_CONTEXT.get()
    with root_cause_trace.diagnostic_context(stage="source-authoring"):
        assert root_cause_trace._DIAGNOSTIC_CONTEXT.get()["stage"] == "source-authoring"
    assert "stage" not in root_cause_trace._DIAGNOSTIC_CONTEXT.get()


def test_parallel_workers_get_separate_request_diagnostics():
    barrier = threading.Barrier(2)
    seen = {}
    errors = []

    def worker(name):
        try:
            with model_completion_trace.completion_trace_context(job_id=name):
                with root_cause_trace.diagnostic_context(stage=name):
                    barrier.wait(timeout=10)
                    seen[name] = (
                        model_completion_trace._CONTEXT.get()["job_id"],
                        root_cause_trace._DIAGNOSTIC_CONTEXT.get()["stage"],
                    )
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(x,)) for x in ("A", "B")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)
    assert not errors
    assert seen == {"A": ("A", "A"), "B": ("B", "B")}
    assert "job_id" not in model_completion_trace._CONTEXT.get()
