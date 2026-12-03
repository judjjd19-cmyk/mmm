"""A failed scheduler must fence its workers; healthy decode may refresh its lease."""
from __future__ import annotations

import threading
import time

import pytest

import minecraft_mod_ai.artifact_graph_executor as executor
from minecraft_mod_ai.artifact_job import ArtifactJob
from minecraft_mod_ai.artifact_materializer import materialize_whole_file
from minecraft_mod_ai.artifact_ports import PortRegistry
from minecraft_mod_ai.model_concurrency import (
    _MODEL_EXECUTION_DEADLINE,
    refresh_model_execution_deadline,
    remaining_model_execution_seconds,
)


@pytest.fixture(autouse=True)
def _isolate_version_gate(monkeypatch):
    monkeypatch.setattr('minecraft_mod_ai.resolved_version_context.execution_context',
                        lambda *_: None)
    monkeypatch.setenv('MMM_ARTIFACT_MAX_WORKERS', '2')
    monkeypatch.setattr(executor, 'planning_work_unit_timeout_seconds', lambda: 0.08)


def _jobs():
    return [ArtifactJob(job_id=name, template_id='test', owner_module='test')
            for name in ('slow', 'peer')]


@pytest.mark.parametrize('late_action', ['model_capacity', 'port', 'file'])
def test_timeout_cancels_running_worker_before_late_side_effect(monkeypatch, tmp_path, late_action):
    started, stopped = threading.Event(), threading.Event()
    registry = PortRegistry()
    proceeded = []
    errors = []
    target = tmp_path / 'late.java'

    def execute(job, **_):
        if job.job_id == 'peer':
            assert started.wait(2)
            return {'status': 'PASS'}
        started.set()
        try:
            budget = _MODEL_EXECUTION_DEADLINE.get()
            assert budget is not None and budget.cancelled.wait(2)
            if late_action == 'model_capacity':
                remaining_model_execution_seconds()
            elif late_action == 'port':
                registry.register('late', 'invalid')
            else:
                materialize_whole_file(target, 'late result')
            proceeded.append('late work')
            return {'status': 'PASS'}
        except Exception as exc:
            errors.append(exc)
            raise
        finally:
            stopped.set()

    monkeypatch.setattr(executor, '_execute_one', execute)
    with pytest.raises(executor.ArtifactGraphError, match='ARTIFACT_GRAPH_WORK_TIMEOUT'):
        executor.execute_artifact_graph(_jobs(), port_registry=registry)
    assert stopped.is_set()
    assert not proceeded
    assert errors and 'cancel' in str(errors[0]).lower()
    assert not registry.has('late')
    assert not target.exists()


def test_graph_observes_worker_progress_refreshed_deadline(monkeypatch):
    def execute(job, **_):
        if job.job_id == 'slow':
            until = time.monotonic() + 0.20
            while time.monotonic() < until:
                refresh_model_execution_deadline(0.12)
                time.sleep(0.01)
        return {'status': 'PASS'}

    monkeypatch.setattr(executor, '_execute_one', execute)
    result = executor.execute_artifact_graph(_jobs())
    assert result['status'] == 'PASS'
    assert result['completed_jobs'] == ['slow', 'peer']


def test_timed_out_receipt_cannot_start_validation(monkeypatch):
    def wait_timeout_with_late_receipt(active, **_):
        for future in active:
            assert future.result(timeout=2) == {'status': 'PASS'}
        return set(), set(active)

    def unexpected_validation(*args, **kwargs):
        pytest.fail('an expired receipt reached validation')

    monkeypatch.setattr(executor, 'planning_work_unit_timeout_seconds', lambda: 0.0)
    monkeypatch.setattr(executor, 'wait', wait_timeout_with_late_receipt)
    monkeypatch.setattr(executor, '_execute_one', lambda *args, **kwargs: {'status': 'PASS'})
    monkeypatch.setattr(executor, '_validate_completed_job', unexpected_validation)
    with pytest.raises(executor.ArtifactGraphError, match='ARTIFACT_GRAPH_WORK_TIMEOUT'):
        executor.execute_artifact_graph([_jobs()[0]])


def test_peer_failure_cancels_running_sibling(monkeypatch):
    started, release, stopped = threading.Event(), threading.Event(), threading.Event()
    proceeded = []

    def execute(job, **_):
        if job.job_id == 'peer':
            assert started.wait(2)
            raise RuntimeError('peer failed')
        started.set()
        try:
            assert release.wait(2)
            remaining_model_execution_seconds()
            proceeded.append('late work')
            return {'status': 'PASS'}
        finally:
            stopped.set()

    monkeypatch.setattr(executor, '_execute_one', execute)
    try:
        with pytest.raises(RuntimeError, match='peer failed'):
            executor.execute_artifact_graph(_jobs())
    finally:
        release.set()
        assert stopped.wait(2)
    assert not proceeded


@pytest.mark.parametrize('kind', ['artifact', 'checkpoint'])
def test_cancellation_between_staging_and_publication_is_fenced(monkeypatch, tmp_path, kind):
    from pathlib import Path

    from minecraft_mod_ai.artifact_job_checkpoint import _record_path, _write_record

    staging, release, stopped = threading.Event(), threading.Event(), threading.Event()
    target = (tmp_path / 'late.java' if kind == 'artifact'
              else _record_path(tmp_path, 'jobs', 'late'))
    original = Path.write_bytes if kind == 'artifact' else Path.write_text

    def delayed_write(path, *args, **kwargs):
        staging.set()
        assert release.wait(2)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'write_bytes' if kind == 'artifact' else 'write_text', delayed_write)

    def execute(job, **_):
        if job.job_id == 'peer':
            assert staging.wait(2)
            return {'status': 'PASS'}
        try:
            if kind == 'artifact':
                materialize_whole_file(target, 'late result')
            else:
                _write_record(tmp_path, 'jobs', 'late', {'status': 'SUCCESS'})
            return {'status': 'PASS'}
        finally:
            stopped.set()

    monkeypatch.setattr(executor, '_execute_one', execute)
    try:
        with pytest.raises(executor.ArtifactGraphError, match='ARTIFACT_GRAPH_WORK_TIMEOUT'):
            executor.execute_artifact_graph(_jobs())
        assert not target.exists()
    finally:
        release.set()
        assert stopped.wait(2)
    assert not target.exists()
    assert not list(tmp_path.rglob('*.tmp'))


def test_single_job_has_same_timeout_and_cancellation_fence(monkeypatch):
    started, release, stopped = threading.Event(), threading.Event(), threading.Event()
    def execute(job, **kwargs):
        started.set()
        try:
            assert release.wait(2)
            remaining_model_execution_seconds()
            raise AssertionError("late execution was not fenced")
        finally:
            stopped.set()
    monkeypatch.setattr(executor, "_execute_one", execute)
    try:
        with pytest.raises(executor.ArtifactGraphError, match="ARTIFACT_GRAPH_WORK_TIMEOUT"):
            executor.execute_artifact_graph([_jobs()[0]])
        assert started.is_set()
    finally:
        release.set()
        assert stopped.wait(2)


def test_completed_timeout_worker_retries_only_its_job_with_new_context(monkeypatch, tmp_path):
    from minecraft_mod_ai.model_concurrency import ModelExecutionDeadlineExceeded
    calls = []
    def execute(job, *, context, **kwargs):
        calls.append((job.job_id, bool(context.get("_artifact_timeout_recovery"))))
        if job.job_id == "slow" and not context.get("_artifact_timeout_recovery"):
            raise ModelExecutionDeadlineExceeded("cooperative deadline")
        return {"status": "PASS"}
    def recover(job, context, error, *, base_dir):
        assert isinstance(error, ModelExecutionDeadlineExceeded)
        return {**context, "_artifact_timeout_recovery": {"job_id": job.job_id}}
    monkeypatch.setattr(executor, "_execute_one", execute)
    monkeypatch.setattr(executor, "_timeout_recovery_context", recover)
    result = executor.execute_artifact_graph(_jobs(), base_dir=tmp_path)
    assert result["status"] == "PASS"
    assert sorted(calls) == [("peer", False), ("slow", False), ("slow", True)]
