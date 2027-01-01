from __future__ import annotations

"""Deterministic dependency executor for already-expanded ArtifactJobs."""

import heapq
import os
import time
from collections.abc import Callable, Iterable
from contextvars import copy_context
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any

from .artifact_job import ArtifactJob
from .artifact_job_checkpoint import execute_checkpointed_job
from .artifact_ports import PortRegistry
from .model_completion_trace import completion_trace_context, report_active_completions
from .model_concurrency import (
    ModelExecutionBudget,
    ModelExecutionDeadlineExceeded,
    planning_work_unit_timeout_seconds,
    run_with_model_execution_deadline,
)
from .task_template_runner import execute_artifact_template


class ArtifactGraphError(RuntimeError):
    pass


def _producer_index(jobs: list[ArtifactJob]) -> dict[str, str]:
    producers: dict[str, str] = {}
    for job in jobs:
        for port_name in job.produces:
            prior = producers.get(port_name)
            if prior is not None and prior != job.job_id:
                raise ArtifactGraphError(
                    f"ARTIFACT_DUPLICATE_PRODUCER: {port_name!r} is produced by "
                    f"{prior!r} and {job.job_id!r}"
                )
            producers[port_name] = job.job_id
    return producers


def _declared_java_source_ports(jobs: list[ArtifactJob]) -> dict[str, str]:
    """Map admitted producer ports to actual Java paths, not guessed class names."""
    from .implementation_identity import ExecutorType
    from .artifact_java_dependencies import java_code_port_paths
    from .task_template_catalog import canonical_specification_input

    paths: dict[str, str] = {}
    for job in jobs:
        if job.executor_type is not ExecutorType.PYTHON_GENERATOR or not job.canonical_leaf:
            continue
        # Publication is optional, as in execute_generator_job. A standalone
        # feature can materialize its Java source without exposing graph ports.
        if not job.produces:
            continue
        inputs = job.deterministic_inputs.get("_canonical_inputs")
        if not isinstance(inputs, dict):
            continue
        try:
            spec = canonical_specification_input(job.canonical_leaf, inputs)
            paths.update(java_code_port_paths(job, spec))
        except ValueError as exc:
            raise ArtifactGraphError(str(exc)) from exc
    return paths



def _wire_validated_java_startup(jobs, receipts, *, context, base_dir) -> None:
    """Connect only materialized, graph-validated Fabric Java producer owners."""
    if not isinstance(context, dict):
        return
    root_value = context.get("project_root") or base_dir
    if not root_value:
        return
    root = Path(root_value).resolve()
    if not (root / "src/main/resources/fabric.mod.json").is_file():
        return
    approved = []
    by_path = {}
    for job, receipt in zip(jobs, receipts, strict=True):
        if not job.canonical_leaf or not isinstance(receipt, dict):
            continue
        materialization = receipt.get("materialization")
        if not isinstance(materialization, dict):
            continue
        raw = materialization.get("path")
        if not isinstance(raw, str) or not raw.endswith(".java"):
            continue
        path = Path(raw)
        if not path.is_absolute():
            path = (Path(base_dir).resolve() if base_dir else root) / path
        # Check the lexical path before following symlinks; otherwise a
        # producer path alias could launder another generated class as its
        # own verified Java initializer.
        if not path.is_absolute():
            raise ArtifactGraphError("ARTIFACT_JAVA_STARTUP_SOURCE_INVALID")
        relative = path.relative_to(root) if path.is_relative_to(root) else None
        if relative is None or ".." in relative.parts:
            raise ArtifactGraphError("ARTIFACT_JAVA_STARTUP_SOURCE_OUTSIDE_WORKSPACE")
        current = root
        for component in relative.parts:
            current /= component
            if current.is_symlink():
                raise ArtifactGraphError("ARTIFACT_JAVA_STARTUP_SOURCE_SYMLINK")
        resolved = path.resolve()
        if not resolved.is_relative_to(root):
            raise ArtifactGraphError("ARTIFACT_JAVA_STARTUP_SOURCE_OUTSIDE_WORKSPACE")
        by_path.setdefault(resolved, []).append((
            job.canonical_leaf, materialization,
            str(getattr(job, "template_id", "") or ""),
        ))

    for resolved, contributions in by_path.items():
        # Anchored registries compose several jobs into one compilation unit.
        # Verify every intermediate receipt reaches the actual final bytes via
        # other validated, same-path Java patches, independent of finish order.
        import hashlib

        from .artifact_java_materialization import (
            read_java_patch_history,
            verify_java_patch_chain,
        )
        if not resolved.is_file():
            raise ArtifactGraphError("ARTIFACT_JAVA_STARTUP_SOURCE_UNVERIFIED")
        final_hash = hashlib.sha256(resolved.read_bytes()).hexdigest()
        relative = resolved.relative_to(root).as_posix()
        history = read_java_patch_history(root, relative, final_hash)
        if not verify_java_patch_chain([row for _, row, _ in contributions] + history, final_hash):
            raise ArtifactGraphError(
                "ARTIFACT_JAVA_STARTUP_SOURCE_UNVERIFIED: " + resolved.relative_to(root).as_posix())
        approved.extend((resolved.relative_to(root).as_posix(), leaf, template_id)
                        for leaf, _, template_id in contributions)
    if approved:
        from .host_fabric_initializer_wiring import wire_completed_fabric_java
        wire_completed_fabric_java(root, approved)


def _configured_positive_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ArtifactGraphError(f"{name} must be a positive integer") from exc
    if value < 1:
        raise ArtifactGraphError(f"{name} must be a positive integer")
    return value


def _parallelism(job_count: int) -> int:
    """Bound fan-out so a large graph cannot overwhelm local model/I/O resources."""
    default = min(8, max(2, os.cpu_count() or 2))
    return min(job_count, _configured_positive_int("MMM_ARTIFACT_MAX_WORKERS", default))


def _generation_parallelism(job_count: int, router: Any) -> int:
    """Avoid starting more competing native inference leases than actual slots.

    A graph may own eight artifact threads while a single-GPU llama server only
    runs one decoder. The old surplus threads consumed their whole work-unit
    deadline waiting for capacity, causing unrelated generation jobs to fail
    before they made any model request.
    """
    workers = _parallelism(job_count)
    from .model_concurrency import (
        router_native_model_parallelism,
        router_owns_native_model,
    )
    if router_owns_native_model(router, role="coder"):
        workers = min(workers, router_native_model_parallelism(router, role="coder"))
    return max(1, workers)


def _validation_parallelism(job_count: int, generation_workers: int) -> int:
    """Keep validation concurrent without allowing it to dominate the machine."""
    default = min(4, max(1, generation_workers))
    return min(job_count, _configured_positive_int("MMM_ARTIFACT_VALIDATION_WORKERS", default))


def _execute_one(
    job: ArtifactJob,
    *,
    context: dict[str, Any] | None,
    router: Any,
    registry: PortRegistry,
    base_dir: Any,
) -> dict[str, Any]:
    with completion_trace_context(job_id=job.job_id, canonical_leaf=job.canonical_leaf):
        try:
            return execute_checkpointed_job(
                job,
                context=context,
                router=router,
                registry=registry,
                base_dir=base_dir,
                execute=execute_artifact_template,
                validate_output=lambda receipt: _validate_completed_job(
                    job, receipt, context=context, registry=registry, base_dir=base_dir,
                ),
            )
        except Exception as exc:
            from .generation_source_recovery import source_failure
            failure = source_failure(exc)
            if failure is not None and failure.job_id is None:
                failure.job_id = job.job_id
            raise


def _validate_completed_job(
    job: ArtifactJob,
    receipt: dict[str, Any],
    *,
    context: dict[str, Any] | None,
    registry: PortRegistry,
    base_dir: Any,
) -> None:
    """Validate one materialized artifact without mutating scheduler state."""
    from .resolved_version_context import execution_context

    resolved = execution_context(context, job)
    if resolved is not None:
        resolved.assert_context(receipt.get("context_id"))
    if receipt.get("status") != "PASS":
        raise ArtifactGraphError(
            f"ARTIFACT_JOB_FAILED: {job.job_id!r} returned {receipt.get('status')!r}"
        )

    missing_outputs = [
        name
        for name in job.produces
        if not registry.has(name)
    ]
    if missing_outputs:
        raise ArtifactGraphError(
            f"ARTIFACT_OUTPUT_PORT_MISSING: {job.job_id!r} did not publish "
            f"{missing_outputs}"
        )

    materialization = receipt.get("materialization")
    if materialization is not None:
        import hashlib
        import re

        if not isinstance(materialization, dict) or materialization.get("status") not in {"SUCCESS", "PASS"}:
            raise ArtifactGraphError(f"ARTIFACT_MATERIALIZATION_INVALID: {job.job_id!r}")
        raw_path = materialization.get("path")
        evidence_hash = materialization.get("after_sha256")
        if (not isinstance(raw_path, str) or not raw_path.strip()
                or not isinstance(evidence_hash, str)
                or re.fullmatch(r"[0-9a-f]{64}", evidence_hash) is None):
            raise ArtifactGraphError(f"ARTIFACT_MATERIALIZATION_EVIDENCE_MISSING: {job.job_id!r}")
        path = Path(raw_path)
        if not path.is_absolute() and base_dir is not None:
            path = Path(base_dir) / path
        if path.is_symlink() or not path.is_file():
            raise ArtifactGraphError(
                f"ARTIFACT_OUTPUT_MISSING: {job.job_id!r} materialized {path} but it is not a regular file"
            )
        if base_dir is not None and not path.resolve().is_relative_to(Path(base_dir).resolve()):
            raise ArtifactGraphError(f"ARTIFACT_OUTPUT_OUTSIDE_PROJECT: {job.job_id!r}")
        actual = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                actual.update(block)
        if actual.hexdigest() != evidence_hash:
            # A shared Java registry or JSON language file can contain later
            # independently committed contributions. The earlier job's whole-
            # file digest is then historical, not corrupt. Only accept a later
            # exact file if the durable *same-job* checkpoint and host-owned
            # preserving patch/merge proof attest the retained contribution.
            # This branch never applies to exclusive/whole-file operations.
            from .artifact_job_checkpoint import (
                _locked_artifact_targets, _read_job_record, _read_path_hash,
                _verify_retained_contribution,
            )

            op = materialization.get("operation")
            # JSON_ARRAY_MERGE is committed by the host's additive-array
            # materializer as a whole_file receipt. Its operation *intent*
            # remains explicit on the job and the retained contribution check
            # requires every earlier list entry to survive.
            shared_array = (
                op == "whole_file"
                and job.operation == "JSON_ARRAY_MERGE"
                and path.suffix == ".json"
            )
            if (base_dir is None
                    or (op not in {"java_patch", "json_merge"} and not shared_array)
                    or (op == "java_patch" and path.suffix != ".java")
                    or (op == "json_merge" and path.suffix != ".json")):
                raise ArtifactGraphError(f"ARTIFACT_OUTPUT_HASH_DRIFT: {job.job_id!r}")
            root = Path(base_dir).resolve()
            relative = path.resolve().relative_to(root).as_posix()
            if job.target_path and (root / job.target_path).resolve() != path.resolve():
                raise ArtifactGraphError(f"ARTIFACT_OUTPUT_TARGET_MISMATCH: {job.job_id!r}")
            with _locked_artifact_targets(root, job.job_id, relative):
                # Read the bytes and ledger under the same target lock; another
                # artifact worker may be appending a third contribution now.
                current_hash = hashlib.sha256(path.read_bytes()).hexdigest()
                if current_hash != evidence_hash:
                    if _read_path_hash(root, relative) != current_hash:
                        raise ArtifactGraphError(
                            f"ARTIFACT_OUTPUT_HASH_DRIFT: {job.job_id!r}"
                        )
                    checkpoint = _read_job_record(root, job.job_id, relative)
                    saved = (checkpoint or {}).get("receipt") or {}
                    if (not isinstance(checkpoint, dict)
                            or checkpoint.get("status") != "SUCCESS"
                            or checkpoint.get("target_path") != relative
                            or checkpoint.get("after_hash") != evidence_hash
                            or saved.get("status") != "PASS"
                            or saved.get("job_id") != job.job_id
                            or saved.get("materialization") != materialization
                            or saved.get("rendered_output") != receipt.get("rendered_output")
                            or saved.get("ports_published") != receipt.get("ports_published")):
                        raise ArtifactGraphError(
                            f"ARTIFACT_RETAINED_CONTRIBUTION_UNBOUND: {job.job_id!r}"
                        )
                    try:
                        _verify_retained_contribution(
                            root, relative, current_hash, checkpoint, job.operation,
                        )
                    except ValueError as exc:
                        raise ArtifactGraphError(
                            f"ARTIFACT_OUTPUT_HASH_DRIFT: {job.job_id!r}"
                        ) from exc

    validator: Callable[[ArtifactJob, dict[str, Any]], Any] | None = None
    if isinstance(context, dict):
        candidate = context.get("artifact_validator")
        if callable(candidate):
            validator = candidate
    if validator is not None:
        validation = validator(job, receipt)
        if validation is False:
            raise ArtifactGraphError(f"ARTIFACT_VALIDATION_FAILED: {job.job_id!r}")
        if isinstance(validation, dict) and validation.get("status") not in {None, "PASS"}:
            raise ArtifactGraphError(
                f"ARTIFACT_VALIDATION_FAILED: {job.job_id!r} returned {validation.get('status')!r}"
            )


def _timeout_recovery_context(job, context, error, *, base_dir):
    """Retry only a completed worker's rejected source authoring strategy."""
    from .implementation_identity import ExecutorType
    if (base_dir is None or job.executor_type is not ExecutorType.PYTHON_GENERATOR
            or not isinstance(error, ModelExecutionDeadlineExceeded)
            or getattr(error, "source_authoring_engine", None) not in {
                "incremental_java_operations", "checked_host_rule_template"}):
        return None
    from .integrity_dispatcher import _canonical_inputs_for_job
    from .task_template_catalog import load_template
    inputs = _canonical_inputs_for_job(job, context)
    if not isinstance(inputs, dict):
        return None
    manifest = load_template(job.canonical_leaf)
    spec = inputs.get(next(row["name"] for row in manifest["inputs"] if row["type"] == "specification"))
    if (not isinstance(spec, dict) or spec.get("language") != "java"
            or not spec.get("bindings", {}).get("request_feature_entrypoint")):
        return None
    return {**context, "_artifact_timeout_recovery": {
        "job_id": job.job_id, "owner_module": job.owner_module,
        "target_path": spec["target_path"],
        "rejected_engine": error.source_authoring_engine,
        "next_engine": "host_members",
    }}


def _artifact_failure_evidence(job, error, *, stage, validated, dependency_ids):
    from .root_cause_trace import emit_root_cause
    details = {
        "job_id": job.job_id, "owner_module": job.owner_module,
        "target_path": job.target_path,
        "dependency_job_ids": sorted(dependency_ids[job.job_id]),
        "validated_job_ids": sorted(validated),
    }
    # An exhausted author repair or an unowned compiler fault is terminal at
    # this boundary. Preserve the exact evidence in the existing durable trace
    # rather than asking a different artifact author to guess a repair.
    from .construction_project_compile import JavaCompilationFailure
    cause, seen = error, set()
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        if isinstance(cause, JavaCompilationFailure):
            details["compiler_context"] = cause.author_context()
            break
        cause = cause.__cause__ or cause.__context__
    emit_root_cause("artifact_job_failure", stage="generation", operation=stage,
        result="FAIL", exc=error, details=details)


def _artifact_worker_pools(job_count, generation_workers, validation_workers):
    """One artifact needs one watchdog worker, not separate idle pools."""
    generation = ThreadPoolExecutor(max_workers=generation_workers,
                                    thread_name_prefix="mmm-artifact-generate")
    if job_count == 1:
        return generation, generation
    try:
        validation = ThreadPoolExecutor(max_workers=validation_workers,
                                        thread_name_prefix="mmm-artifact-validate")
    except BaseException:
        generation.shutdown(wait=True, cancel_futures=True)
        raise
    return generation, validation


def _shutdown_artifact_pools(generation, validation):
    for pool in dict.fromkeys((generation, validation)):
        pool.shutdown(wait=True, cancel_futures=True)


def execute_artifact_graph(
    jobs: Iterable[ArtifactJob],
    *,
    context: dict[str, Any] | None = None,
    router: Any = None,
    port_registry: PortRegistry | None = None,
    base_dir: Any = None,
) -> dict[str, Any]:
    """Run generation and validation as a bounded event-driven dependency pipeline.

    Readiness is maintained with producer indegrees and a deterministic heap. No job
    list is rescanned after each completion, so scheduler work grows with graph edges
    instead of degenerating toward quadratic work on large artifact sets. Generation
    and validation carry shared, progress-refreshable deadlines. Teardown cancels
    their publication scopes and joins workers before returning the workspace.
    """
    ordered_jobs = list(jobs)
    from .resolved_version_context import execution_context

    context = dict(context or {})
    for job in ordered_jobs:
        execution_context(context, job)
    if len({job.job_id for job in ordered_jobs}) != len(ordered_jobs):
        raise ArtifactGraphError("ARTIFACT_DUPLICATE_JOB_ID")
    # Unlike the approval-time graph validator, this public execution
    # boundary accepts externally published ports. It still must reject
    # every intrinsic producer/consumer cycle. Single and multiple jobs
    # use the same watchdog and publication fencing.
    for job in ordered_jobs:
        overlap = sorted(set(job.requires) & set(job.produces))
        if overlap:
            raise ArtifactGraphError(
                f"ARTIFACT_GRAPH_SELF_DEPENDENCY: {job.job_id}: {overlap}"
            )
        if len(job.produces) != len(set(job.produces)):
            raise ArtifactGraphError(
                f"ARTIFACT_GRAPH_DUPLICATE_OUTPUT: {job.job_id}"
            )
    registry = port_registry or PortRegistry()
    if context and context.get("resolved_version_context"):
        from .resolved_version_context import ResolvedVersionContext

        registry.bind_context(ResolvedVersionContext.from_dict(context["resolved_version_context"]).context_id)
    if not ordered_jobs:
        return {
            "status": "PASS",
            "completed_jobs": [],
            "receipts": [],
            "ports": {name: port.to_dict() for name, port in registry.all_ports().items()},
        }

    producers = _producer_index(ordered_jobs)
    # The scheduler already knows which approved producer owns each code port.
    # Make its materialized path visible to the consumer before Java authoring.
    context["_artifact_java_source_ports"] = _declared_java_source_ports(ordered_jobs)
    missing_external: dict[str, list[str]] = {}
    for job in ordered_jobs:
        missing = [
            name
            for name in job.requires
            if name not in producers and not registry.has(name)
        ]
        if missing:
            missing_external[job.job_id] = missing
    if missing_external:
        raise ArtifactGraphError(f"ARTIFACT_GRAPH_MISSING_PRODUCER: {missing_external}")

    # Every execution uses the same approved graph.
    from .generation_source_recovery import approved_source_job_edges
    try:
        source_edges = approved_source_job_edges(ordered_jobs)
    except ValueError as exc:
        raise ArtifactGraphError(str(exc)) from exc

    order = {job.job_id: index for index, job in enumerate(ordered_jobs)}
    by_id = {job.job_id: job for job in ordered_jobs}
    dependency_ids: dict[str, set[str]] = {}
    dependents: dict[str, list[str]] = {job.job_id: [] for job in ordered_jobs}
    for job in ordered_jobs:
        required_producers = {
            producers[name]
            for name in job.requires
            if name in producers
        }
        required_producers.update(source_edges[job.job_id])
        dependency_ids[job.job_id] = required_producers
        for producer_id in required_producers:
            dependents[producer_id].append(job.job_id)
    indegree = {job_id: len(required) for job_id, required in dependency_ids.items()}
    for dependent_ids in dependents.values():
        dependent_ids.sort(key=order.__getitem__)

    ready_heap: list[tuple[int, str]] = [
        (order[job.job_id], job.job_id)
        for job in ordered_jobs
        if indegree[job.job_id] == 0
    ]
    heapq.heapify(ready_heap)
    pending_ids = set(by_id)
    generation_futures: dict[Future[dict[str, Any]], ArtifactJob] = {}
    validation_futures: dict[Future[None], tuple[ArtifactJob, dict[str, Any]]] = {}
    future_deadlines: dict[Future[Any], ModelExecutionBudget] = {}
    results: dict[str, dict[str, Any]] = {}
    validated_jobs: set[str] = set()
    retry_contexts: dict[str, dict[str, Any]] = {}
    generation_workers = _generation_parallelism(len(ordered_jobs), router)
    validation_workers = _validation_parallelism(len(ordered_jobs), generation_workers)

    def submit_ready(pool: ThreadPoolExecutor) -> int:
        submitted = 0
        slots = generation_workers - len(generation_futures)
        while slots > 0 and ready_heap:
            _index, job_id = heapq.heappop(ready_heap)
            if job_id not in pending_ids:
                continue
            pending_ids.remove(job_id)
            job = by_id[job_id]
            deadline = ModelExecutionBudget(time.monotonic() + planning_work_unit_timeout_seconds())
            future = pool.submit(
                copy_context().run, run_with_model_execution_deadline,
                deadline,
                _execute_one,
                job,
                context=retry_contexts.get(job_id, context),
                router=router,
                registry=registry,
                base_dir=base_dir,
            )
            generation_futures[future] = job
            future_deadlines[future] = deadline
            submitted += 1
            slots -= 1
        return submitted

    generation_pool, validation_pool = _artifact_worker_pools(
        len(ordered_jobs), generation_workers, validation_workers)
    try:
        submit_ready(generation_pool)
        while pending_ids or generation_futures or validation_futures:
            if not generation_futures and not validation_futures:
                blocked = {
                    job_id: [
                        name
                        for name in by_id[job_id].requires
                        if producers.get(name) not in validated_jobs
                        and not (producers.get(name) is None and registry.has(name))
                    ]
                    for job_id in sorted(pending_ids, key=order.__getitem__)
                }
                raise ArtifactGraphError(f"ARTIFACT_GRAPH_DEADLOCK: {blocked}")

            active = tuple(generation_futures) + tuple(validation_futures)
            nearest_deadline = min(future_deadlines[future].deadline for future in active)
            timeout = max(0.0, nearest_deadline - time.monotonic())
            done, _ = wait(
                active,
                timeout=timeout,
                return_when=FIRST_COMPLETED,
            )
            if not done:
                now = time.monotonic()
                expired = [
                    future
                    for future in active
                    if now >= future_deadlines[future].deadline
                ]
                if not expired:
                    continue
                owners = [
                    generation_futures[future].job_id
                    if future in generation_futures
                    else validation_futures[future][0].job_id
                    for future in expired
                ]
                report_active_completions(owners, reason="ARTIFACT_GRAPH_WORK_TIMEOUT")
                for future in expired:
                    future_deadlines[future].cancel()
                    future.cancel()
                # An uncooperative worker may still hold a publication/target
                # lock. Never run its replacement concurrently. A finished
                # cooperative deadline failure can be rerouted below.
                done = {
                    future for future in expired
                    if future.done() and not future.cancelled()
                    and isinstance(future.exception(timeout=0), ModelExecutionDeadlineExceeded)
                }
                if len(done) != len(expired):
                    error = ArtifactGraphError(f"ARTIFACT_GRAPH_WORK_TIMEOUT: {owners}")
                    for future in expired:
                        job = (generation_futures[future] if future in generation_futures
                               else validation_futures[future][0])
                        _artifact_failure_evidence(job, error,
                            stage="generation_timeout" if future in generation_futures else "validation_timeout",
                            validated=validated_jobs, dependency_ids=dependency_ids)
                    raise error

            newly_validated: list[str] = []
            for future in done:
                future_deadlines.pop(future, None)
                if future in generation_futures:
                    job = generation_futures.pop(future)
                    try:
                        receipt = future.result(timeout=0)
                    except Exception as error:
                        recovery = (None if job.job_id in retry_contexts else
                                    _timeout_recovery_context(job, context, error, base_dir=base_dir))
                        _artifact_failure_evidence(job, error, stage="generation",
                            validated=validated_jobs, dependency_ids=dependency_ids)
                        if recovery is None:
                            raise
                        # The old future has finished, including rollback of
                        # unpublished artifacts. Only this job gets a new
                        # lease and different source authoring representation.
                        retry_contexts[job.job_id] = recovery
                        job.status = "PENDING"
                        pending_ids.add(job.job_id)
                        heapq.heappush(ready_heap, (order[job.job_id], job.job_id))
                        continue
                    validation_deadline = ModelExecutionBudget(
                        time.monotonic() + planning_work_unit_timeout_seconds()
                    )
                    validation_future = validation_pool.submit(
                        copy_context().run, run_with_model_execution_deadline,
                        validation_deadline,
                        _validate_completed_job,
                        job,
                        receipt,
                        context=context,
                        registry=registry,
                        base_dir=base_dir,
                    )
                    validation_futures[validation_future] = (job, receipt)
                    future_deadlines[validation_future] = validation_deadline
                else:
                    job, receipt = validation_futures.pop(future)
                    try:
                        future.result(timeout=0)
                    except Exception as error:
                        _artifact_failure_evidence(job, error, stage="validation",
                            validated=validated_jobs, dependency_ids=dependency_ids)
                        raise
                    validated_jobs.add(job.job_id)
                    results[job.job_id] = receipt
                    newly_validated.append(job.job_id)

            # Apply all completions as one deterministic readiness update. The heap
            # restores original job order even when futures finish in a different order.
            for producer_id in sorted(newly_validated, key=order.__getitem__):
                for dependent_id in dependents[producer_id]:
                    indegree[dependent_id] -= 1
                    if indegree[dependent_id] < 0:
                        raise ArtifactGraphError(
                            f"ARTIFACT_GRAPH_INDEGREE_CORRUPT: {dependent_id}"
                        )
                    if indegree[dependent_id] == 0:
                        heapq.heappush(
                            ready_heap,
                            (order[dependent_id], dependent_id),
                        )

            # A dependent becomes eligible only after its producer validates, while
            # unrelated generation keeps all available slots busy.
            submit_ready(generation_pool)
    finally:
        for budget in future_deadlines.values():
            budget.cancel()
        for future in generation_futures:
            future.cancel()
        for future in validation_futures:
            future.cancel()
        # Cancellation is cooperative. A running worker can still own a
        # target transaction; do not release the graph to the orchestrator
        # (or a replacement producer) until all its workers have exited.
        _shutdown_artifact_pools(generation_pool, validation_pool)

    completed_jobs = [job.job_id for job in ordered_jobs]
    receipts = [results[job.job_id] for job in ordered_jobs]
    _wire_validated_java_startup(
        ordered_jobs, receipts, context=context, base_dir=base_dir,
    )
    return {
        "status": "PASS",
        "completed_jobs": completed_jobs,
        "receipts": receipts,
        "ports": {name: port.to_dict() for name, port in registry.all_ports().items()},
    }
