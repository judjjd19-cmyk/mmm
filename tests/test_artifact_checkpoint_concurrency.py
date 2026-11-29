from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest
from hashlib import sha256
from threading import Barrier, Event

from minecraft_mod_ai.artifact_job import ArtifactJob
from minecraft_mod_ai.artifact_job_checkpoint import (
    _read_job_record,
    _read_path_hash,
    execute_checkpointed_job,
)
from minecraft_mod_ai.artifact_ports import PortRegistry


@pytest.fixture(autouse=True)
def _isolate_graph_scheduling_from_host_version_gate(monkeypatch):
    """These scheduling/locking tests mock execution; version isolation is
    tested separately against real immutable host bundles."""
    monkeypatch.setattr(
        "minecraft_mod_ai.resolved_version_context.execution_context",
        lambda _context, _job: None,
    )



def _job(job_id: str, target_path: str) -> ArtifactJob:
    return ArtifactJob(
        job_id=job_id,
        template_id="test/template",
        owner_module="test-module",
        target_path=target_path,
    )


def _receipt(job: ArtifactJob) -> dict[str, object]:
    return {
        "status": "PASS",
        "rendered_output": job.target_path,
        "validations": [],
        "ports_published": {},
    }


def _checkpoint_files(tmp_path):
    root = tmp_path / ".mmm/artifact_jobs"
    jobs = tuple((root / "jobs").glob("*.json"))
    paths = tuple((root / "paths").glob("*.json"))
    return jobs, paths


def test_checkpoint_allows_different_targets_to_execute_concurrently(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "minecraft_mod_ai.artifact_job_checkpoint.load_template",
        lambda _template_id: {"schema": "test"},
    )
    entered = Barrier(2)
    release = Barrier(3)

    def execute(job, *, base_dir, **_kwargs):
        entered.wait(timeout=2)
        release.wait(timeout=2)
        target = base_dir / job.target_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(job.job_id, encoding="utf-8")
        return _receipt(job)

    registry = PortRegistry()
    jobs = (_job("a", "out/a.txt"), _job("b", "out/b.txt"))
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(
                execute_checkpointed_job,
                job,
                context={},
                router=None,
                registry=registry,
                base_dir=tmp_path,
                execute=execute,
            )
            for job in jobs
        ]
        release.wait(timeout=2)
        receipts = [future.result(timeout=2) for future in futures]

    assert [receipt["status"] for receipt in receipts] == ["PASS", "PASS"]
    job_records, path_records = _checkpoint_files(tmp_path)
    assert len(job_records) == 2
    assert len(path_records) == 2
    assert not (tmp_path / ".mmm/artifact_jobs.json").exists()
    assert _read_job_record(tmp_path, "a")["target_path"] == "out/a.txt"
    assert _read_job_record(tmp_path, "b")["target_path"] == "out/b.txt"


def test_checkpoint_serializes_jobs_that_share_a_target(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "minecraft_mod_ai.artifact_job_checkpoint.load_template",
        lambda _template_id: {"schema": "test"},
    )
    first_entered = Event()
    second_call_started = Event()
    second_entered = Event()
    release_first = Event()

    def execute(job, *, base_dir, **_kwargs):
        if job.job_id == "first":
            first_entered.set()
            assert release_first.wait(timeout=2)
        else:
            second_entered.set()
        target = base_dir / job.target_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(job.job_id, encoding="utf-8")
        return _receipt(job)

    registry = PortRegistry()
    first = _job("first", "out/shared.txt")
    second = _job("second", "out/shared.txt")

    def run_second():
        second_call_started.set()
        return execute_checkpointed_job(
            second,
            context={},
            router=None,
            registry=registry,
            base_dir=tmp_path,
            execute=execute,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        first_future = pool.submit(
            execute_checkpointed_job,
            first,
            context={},
            router=None,
            registry=registry,
            base_dir=tmp_path,
            execute=execute,
        )
        assert first_entered.wait(timeout=2)
        second_future = pool.submit(run_second)
        assert second_call_started.wait(timeout=2)
        assert not second_entered.wait(timeout=0.05)
        release_first.set()
        assert first_future.result(timeout=2)["status"] == "PASS"
        assert second_future.result(timeout=2)["status"] == "PASS"

    assert second_entered.is_set()
    target = tmp_path / "out/shared.txt"
    assert target.read_text(encoding="utf-8") == "second"
    target_hash = sha256(target.read_bytes()).hexdigest()
    job_records, path_records = _checkpoint_files(tmp_path)
    assert len(job_records) == 2
    assert len(path_records) == 1
    assert _read_path_hash(tmp_path, "out/shared.txt") == target_hash
    assert _read_job_record(tmp_path, "second")["after_hash"] == target_hash


def test_checkpoint_reuse_does_not_reexecute_target(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "minecraft_mod_ai.artifact_job_checkpoint.load_template",
        lambda _template_id: {"schema": "test"},
    )

    def reject_generator_refresh(**_kwargs):
        pytest.fail("template checkpoint entered generator-only refresh")

    monkeypatch.setattr(
        "minecraft_mod_ai.artifact_job_checkpoint._can_refresh_generator_validation",
        reject_generator_refresh,
    )
    calls = 0

    def execute(job, *, base_dir, **_kwargs):
        nonlocal calls
        calls += 1
        target = base_dir / job.target_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("stable", encoding="utf-8")
        return _receipt(job)

    registry = PortRegistry()
    first = _job("stable", "out/stable.txt")
    original = execute_checkpointed_job(
        first,
        context={"_artifact_java_source_ports": {}},
        router=None,
        registry=registry,
        base_dir=tmp_path,
        execute=execute,
    )
    second = _job("stable", "out/stable.txt")
    reused = execute_checkpointed_job(
        second,
        context={"_artifact_java_source_ports": {"other.source": "src/main/java/example/Other.java"}},
        router=None,
        registry=registry,
        base_dir=tmp_path,
        execute=execute,
    )

    assert original["status"] == "PASS"
    assert reused["reuse"] == "VERIFIED_CHECKPOINT"
    assert calls == 1
    job_records, path_records = _checkpoint_files(tmp_path)
    assert len(job_records) == 1
    assert len(path_records) == 1
    assert not (tmp_path / ".mmm/artifact_jobs.json").exists()


@pytest.mark.parametrize("original", [None, "previous-valid-bytes"])
def test_failed_generation_restores_target_and_allows_same_job_retry(
        tmp_path, monkeypatch, original):
    monkeypatch.setattr(
        "minecraft_mod_ai.artifact_job_checkpoint.load_template",
        lambda _template_id: {"schema": "test"},
    )
    target = tmp_path / "out/retry.txt"
    target.parent.mkdir(parents=True)
    if original is not None:
        target.write_text(original, encoding="utf-8")
    job = _job("retry", "out/retry.txt")
    registry = PortRegistry()

    def rejected(job, *, base_dir, **_kwargs):
        (base_dir / job.target_path).write_text("uncommitted", encoding="utf-8")
        raise ValueError("COVERAGE_MISSING_AFTER_MATERIALIZATION")

    with pytest.raises(ValueError, match="COVERAGE_MISSING"):
        execute_checkpointed_job(
            job, context={}, router=None, registry=registry,
            base_dir=tmp_path, execute=rejected,
        )
    assert target.read_text(encoding="utf-8") == original if original is not None else not target.exists()
    assert _read_path_hash(tmp_path, "out/retry.txt") is None

    def accepted(job, *, base_dir, **_kwargs):
        (base_dir / job.target_path).write_text("verified", encoding="utf-8")
        return _receipt(job)

    receipt = execute_checkpointed_job(
        _job("retry", "out/retry.txt"),
        context={}, router=None, registry=registry,
        base_dir=tmp_path, execute=accepted,
    )
    assert receipt["status"] == "PASS"
    assert target.read_text(encoding="utf-8") == "verified"


def test_precommit_validation_failure_uses_same_rollback_path(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "minecraft_mod_ai.artifact_job_checkpoint.load_template",
        lambda _template_id: {"schema": "test"},
    )
    job = _job("validate", "out/validate.txt")
    target = tmp_path / job.target_path

    def execute(job, *, base_dir, **_kwargs):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("invalid", encoding="utf-8")
        return _receipt(job)

    def reject(_receipt):
        raise ValueError("VALIDATION_FAILED")

    with pytest.raises(ValueError, match="VALIDATION_FAILED"):
        execute_checkpointed_job(
            job, context={}, router=None, registry=PortRegistry(),
            base_dir=tmp_path, execute=execute, validate_output=reject,
        )
    assert not target.exists()
    assert not _checkpoint_files(tmp_path)[1]


def test_precommit_rejection_retracts_only_new_port_values(tmp_path, monkeypatch):
    from minecraft_mod_ai.artifact_ports import TypedPort, PortKind

    monkeypatch.setattr(
        "minecraft_mod_ai.artifact_job_checkpoint.load_template",
        lambda _template_id: {"schema": "test"},
    )
    job = _job("port-test", "out/result.txt")
    job.produces = ("new-value",)
    registry = PortRegistry()
    original = TypedPort(
        "unrelated", PortKind.GENERIC, "String", "stable",
    )
    registry.publish(original)

    def execute(job, *, base_dir, port_registry, **_kwargs):
        target = base_dir / job.target_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("bad", encoding="utf-8")
        port_registry.publish(TypedPort(
            "new-value", PortKind.GENERIC, "String", "uncommitted",
        ))
        return _receipt(job)

    def rejected(_receipt):
        raise ValueError("POST_PUBLICATION_VALIDATION_FAILED")

    with pytest.raises(ValueError, match="POST_PUBLICATION_VALIDATION_FAILED"):
        execute_checkpointed_job(
            job, context={}, router=None, registry=registry,
            base_dir=tmp_path, execute=execute, validate_output=rejected,
        )
    assert not registry.has("new-value")
    assert registry.get("unrelated") == original
    assert not (tmp_path / job.target_path).exists()


def test_generator_sidecar_and_retired_java_are_rolled_back_before_checkpoint(tmp_path):
    from minecraft_mod_ai.artifact_job_checkpoint import (
        _rollback_uncommitted_artifact,
        _sidecar_publications,
    )
    from minecraft_mod_ai.construction_coverage import (
        _authored_source_path,
        _coverage_path,
    )

    output = tmp_path / "src/client/java/author/client/generated/Generated.java"
    output.parent.mkdir(parents=True)
    legacy = tmp_path / "src/main/java/author/client/generated/Generated.java"
    legacy.parent.mkdir(parents=True)
    legacy.write_bytes(b"old compilable client source")
    spec = {
        "language": "java", "side": "CLIENT",
        "target_path": output.relative_to(tmp_path).as_posix(),
        "bindings": {
            "parent_requirement_id": "owned-feature",
            "construction_behaviors_json": '[{"behavior_id":"b1"}]',
        },
    }
    sidecars = _sidecar_publications(tmp_path, spec)
    authorship = _authored_source_path(tmp_path, spec["target_path"])
    coverage = _coverage_path(tmp_path, "owned-feature")
    from minecraft_mod_ai.source_storage_evidence import storage_evidence_path
    from minecraft_mod_ai.construction_coverage import _safe_source_evidence_path
    storage = storage_evidence_path(tmp_path, spec["target_path"])
    reuse = _safe_source_evidence_path(tmp_path, "construction_runtime_reuse", spec["target_path"])
    sync = _safe_source_evidence_path(tmp_path, "construction_source_sync", spec["target_path"])
    repair = _safe_source_evidence_path(tmp_path, "construction_typed_repair", spec["target_path"])
    assert set(sidecars) == {legacy, authorship, coverage, storage, reuse, sync, repair}
    sync.parent.mkdir(parents=True)
    sync.write_bytes(b"previous sync evidence")
    storage.parent.mkdir(parents=True)
    storage.write_bytes(b"previous producer evidence")
    authorship.parent.mkdir(parents=True)
    authorship.write_bytes(b"previous authorship")
    job = _job("transaction", spec["target_path"])
    with pytest.raises(ValueError, match="LATE_REJECTION"):
        with _rollback_uncommitted_artifact(
                output, job, PortRegistry(), {}, sidecars):
            output.write_bytes(b"uncommitted source")
            legacy.unlink()
            authorship.write_bytes(b"uncommitted authorship")
            coverage.parent.mkdir(parents=True, exist_ok=True)
            coverage.write_bytes(b"uncommitted coverage")
            storage.write_bytes(b"uncommitted producer evidence")
            reuse.parent.mkdir(parents=True)
            reuse.write_bytes(b"uncommitted reuse evidence")
            sync.write_bytes(b"uncommitted sync evidence")
            repair.parent.mkdir(parents=True)
            repair.write_bytes(b"uncommitted repair contract")
            raise ValueError("LATE_REJECTION")
    assert not output.exists()
    assert legacy.read_bytes() == b"old compilable client source"
    assert authorship.read_bytes() == b"previous authorship"
    assert not coverage.exists()
    assert storage.read_bytes() == b"previous producer evidence"
    assert not reuse.exists()
    assert sync.read_bytes() == b"previous sync evidence"
    assert not repair.exists()
    assert job.status == "FAILED"


def test_generator_sidecars_stay_published_after_checkpoint_commit(tmp_path):
    from minecraft_mod_ai.artifact_job_checkpoint import _rollback_uncommitted_artifact

    job = _job("complete", "target.java")
    target = tmp_path / "target.java"
    receipt = tmp_path / "coverage.json"
    with _rollback_uncommitted_artifact(
            target, job, PortRegistry(), {}, (receipt,)) as commit:
        target.write_bytes(b"verified")
        receipt.write_bytes(b"verified coverage")
        commit()
    assert target.read_bytes() == b"verified"
    assert receipt.read_bytes() == b"verified coverage"


def test_checkpoint_cannot_record_success_from_a_failed_generator_receipt(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "minecraft_mod_ai.artifact_job_checkpoint.load_template",
        lambda _template_id: {"schema": "test"},
    )
    job = _job("failed", "out/failure.txt")
    target = tmp_path / job.target_path

    def execute(job, *, base_dir, **_kwargs):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"failed candidate")
        return {**_receipt(job), "status": "FAIL"}

    with pytest.raises(ValueError, match="ARTIFACT_GENERATION_NOT_PASS"):
        execute_checkpointed_job(
            job, context={}, router=None, registry=PortRegistry(),
            base_dir=tmp_path, execute=execute,
        )
    assert not target.exists()
    assert _read_path_hash(tmp_path, job.target_path) is None


def test_checkpoint_replay_rejects_current_validator_and_retracts_ports(
        tmp_path, monkeypatch):
    from minecraft_mod_ai.artifact_ports import TypedPort, PortKind

    monkeypatch.setattr(
        "minecraft_mod_ai.artifact_job_checkpoint.load_template",
        lambda _template_id: {"schema": "test"},
    )
    created = _job("replay", "out/replay.txt")
    created.produces = ("verified-port",)
    port = TypedPort("verified-port", PortKind.GENERIC, "String", "old-output")

    def execute(job, *, base_dir, port_registry, **_kwargs):
        target = base_dir / job.target_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"output")
        port_registry.publish(port)
        return {
            **_receipt(job),
            "ports_published": {port.name: port.to_dict()},
        }

    execute_checkpointed_job(
        created, context={}, router=None, registry=PortRegistry(),
        base_dir=tmp_path, execute=execute,
    )
    reused = _job("replay", "out/replay.txt")
    reused.produces = ("verified-port",)
    replay_registry = PortRegistry()

    def reject(_receipt):
        raise ValueError("CURRENT_VALIDATOR_REJECTED_OLD_OUTPUT")

    with pytest.raises(ValueError, match="CURRENT_VALIDATOR_REJECTED"):
        execute_checkpointed_job(
            reused, context={}, router=None, registry=replay_registry,
            base_dir=tmp_path, execute=execute, validate_output=reject,
        )
    assert reused.status == "FAILED"
    assert not replay_registry.has(port.name)
    assert _read_path_hash(tmp_path, "out/replay.txt") is not None


def test_checkpoint_rejects_in_project_symlink_target_before_generation(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "minecraft_mod_ai.artifact_job_checkpoint.load_template",
        lambda _template_id: {"schema": "test"},
    )
    owner = tmp_path / "owned.txt"
    owner.write_bytes(b"owner bytes")
    alias = tmp_path / "alias.txt"
    alias.symlink_to(owner)
    attempted = []

    def execute(job, **_kwargs):
        attempted.append(job.job_id)
        raise AssertionError("untrusted symlink should fail before execution")

    with pytest.raises(ValueError, match="ARTIFACT_TARGET_SYMLINK"):
        execute_checkpointed_job(
            _job("alias", "alias.txt"), context={}, router=None,
            registry=PortRegistry(), base_dir=tmp_path, execute=execute,
        )
    assert attempted == []
    assert owner.read_bytes() == b"owner bytes"


def test_disjoint_jobs_serialize_on_same_evidence_sidecar(tmp_path):
    from threading import Event
    from minecraft_mod_ai.artifact_job_checkpoint import _locked_artifact_targets

    shared = tmp_path / ".mmm" / "construction_coverage" / "same.json"
    entered = Event()
    release = Event()
    second_entered = Event()

    def first():
        with _locked_artifact_targets(
                tmp_path, "producer-a", "src/A.java", (shared,)):
            entered.set()
            assert release.wait(timeout=3)

    def second():
        assert entered.wait(timeout=3)
        with _locked_artifact_targets(
                tmp_path, "producer-b", "src/B.java", (shared,)):
            second_entered.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first_future = pool.submit(first)
        second_future = pool.submit(second)
        assert entered.wait(timeout=3)
        assert not second_entered.wait(timeout=0.05)
        release.set()
        first_future.result(timeout=3)
        second_future.result(timeout=3)
    assert second_entered.is_set()


def test_commit_record_failure_after_atomic_replace_restores_target_and_proof(
        tmp_path, monkeypatch):
    import minecraft_mod_ai.artifact_job_checkpoint as checkpoint

    monkeypatch.setattr(
        checkpoint, "load_template", lambda _template_id: {"schema": "test"})
    job = _job("proof-failure", "out/candidate.txt")
    target = tmp_path / job.target_path
    target.parent.mkdir(parents=True)
    target.write_bytes(b"previous")

    def execute(job, *, base_dir, **_kwargs):
        (base_dir / job.target_path).write_bytes(b"uncommitted")
        return _receipt(job)

    original_write = checkpoint._write_record
    def fail_after_publish(root, namespace, key, value):
        original_write(root, namespace, key, value)
        if namespace == "paths":
            raise OSError("simulated interrupted checkpoint publish")

    monkeypatch.setattr(checkpoint, "_write_record", fail_after_publish)
    with pytest.raises(OSError, match="interrupted checkpoint"):
        execute_checkpointed_job(
            job, context={}, router=None, registry=PortRegistry(),
            base_dir=tmp_path, execute=execute,
        )
    assert target.read_bytes() == b"previous"
    assert _read_path_hash(tmp_path, job.target_path) is None


def test_checkpoint_index_cannot_be_redirected_via_symlink(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "minecraft_mod_ai.artifact_job_checkpoint.load_template",
        lambda _template_id: {"schema": "test"})
    outside = tmp_path / "outside"
    outside.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    (project / ".mmm").symlink_to(outside, target_is_directory=True)
    called = []

    def execute(job, **_kwargs):
        called.append(job.job_id)
        return _receipt(job)

    with pytest.raises(ValueError, match="ARTIFACT_CHECKPOINT_PATH_SYMLINK"):
        execute_checkpointed_job(
            _job("untrusted", "out/candidate.txt"),
            context={}, router=None, registry=PortRegistry(),
            base_dir=project, execute=execute,
        )
    assert called == []


def test_checkpoint_fences_alternate_resource_roots_until_rollback_finishes(tmp_path):
    from minecraft_mod_ai.artifact_job_checkpoint import _locked_artifact_targets
    first_entered, second_entered, release = Event(), Event(), Event()
    paths = ("src/main/resources/data/demo/recipe/a.json",
             "src/main/generated/data/demo/recipe/a.json")
    def first():
        with _locked_artifact_targets(tmp_path, "first", paths[0]):
            first_entered.set()
            assert release.wait(timeout=3)
    def second():
        assert first_entered.wait(timeout=3)
        with _locked_artifact_targets(tmp_path, "second", paths[1]):
            second_entered.set()
    with ThreadPoolExecutor(max_workers=2) as workers:
        a = workers.submit(first)
        b = workers.submit(second)
        try:
            assert first_entered.wait(timeout=3)
            assert not second_entered.wait(timeout=0.05)
        finally:
            release.set()
        a.result(timeout=3)
        b.result(timeout=3)
    assert second_entered.is_set()
