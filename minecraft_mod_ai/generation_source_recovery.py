"""Approved source dependencies and diagnostics from failed generation."""
from __future__ import annotations

import json
import hashlib
from pathlib import PurePosixPath


_META = "source_dependency_recovery_v1"

class SourceDependencyFailure(ValueError):
    def __init__(self, code, *, path=None, atomic_ref=None, detail=None,
                 consumer_atomic_ref=None):
        self.code = code
        self.path = path
        self.atomic_ref = atomic_ref
        self.consumer_atomic_ref = consumer_atomic_ref
        # This is diagnostic data, not authority to select a different job.
        # Bound the diagnostic before persisting it or presenting it to the model.
        self.detail = str(detail)[:2048] if detail is not None else ""
        self.job_id = None
        super().__init__(code + ": " + str(path or atomic_ref or "")
                         + ("; " + str(detail) if detail else ""))


def source_failure(error):
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, SourceDependencyFailure):
            return error
        error = error.__cause__ or error.__context__
    return None


def failure_record(error):
    failure = source_failure(error)
    if failure is None or not failure.job_id:
        return None
    return {"code": failure.code, "path": failure.path,
            "atomic_ref": failure.atomic_ref, "job_id": failure.job_id,
            **({"consumer_atomic_ref": failure.consumer_atomic_ref}
               if failure.consumer_atomic_ref else {}),
            **({"diagnostic": failure.detail} if failure.detail else {})}


def _source_path(value):
    if not isinstance(value, str) or "\\" in value or "\x00" in value:
        return None
    parts = PurePosixPath(value).parts
    if (len(parts) < 5 or parts[:3] not in {
            ("src", "main", "java"), ("src", "client", "java")}
            or ".." in parts or not value.endswith(".java")
            or PurePosixPath(value).as_posix() != value):
        return None
    return value


def _approved_java_jobs(jobs):
    from .implementation_identity import ExecutorType
    from .task_template_catalog import canonical_specification_input
    result = {}
    for job in jobs:
        if job.executor_type is not ExecutorType.PYTHON_GENERATOR:
            continue
        inputs = job.deterministic_inputs.get("_canonical_inputs")
        if not isinstance(inputs, dict):
            continue
        spec = canonical_specification_input(job.canonical_leaf, inputs)
        path = _source_path(spec.get("target_path"))
        if (path and spec.get("language") == "java"
                and spec.get("operation") == "CREATE_FILE"):
            result[job.job_id] = (job.owner_module, path)
    return result


def approved_source_job_edges(jobs):
    """Derive producer edges from approved port IDs and explicit required paths.

    Optional content hints cannot create scheduling dependencies. Missing
    external source paths remain unresolved; no arbitrary path owner is invented.
    """
    from .implementation_identity import ExecutorType
    from .task_template_catalog import canonical_specification_input
    jobs = tuple(jobs)
    producers = {}
    for job in jobs:
        for port in job.produces:
            if port in producers and producers[port] != job.job_id:
                raise ValueError("SOURCE_RECOVERY_PORT_OWNER_AMBIGUOUS: " + port)
            producers[port] = job.job_id
    path_producers = {}
    for job_id, (_owner, path) in _approved_java_jobs(jobs).items():
        path_producers.setdefault(path, []).append(job_id)
    edges = {job.job_id: set() for job in jobs}
    for job in jobs:
        edges[job.job_id].update(producers[port] for port in job.requires if port in producers)
        if job.executor_type is not ExecutorType.PYTHON_GENERATOR:
            continue
        inputs = job.deterministic_inputs.get("_canonical_inputs")
        if not isinstance(inputs, dict):
            continue
        spec = canonical_specification_input(job.canonical_leaf, inputs)
        if spec.get("language") != "java":
            continue
        bindings = spec.get("bindings") or {}
        required = json.loads(bindings.get("required_content_source_paths_json", "[]"))
        if not isinstance(required, list) or any(not isinstance(path, str) for path in required):
            raise ValueError("SOURCE_RECOVERY_REQUIRED_PATHS_INVALID")
        for raw in required:
            path = _source_path(raw.replace("\\", "/"))
            if path is None:
                raise ValueError("SOURCE_RECOVERY_REQUIRED_PATHS_INVALID: " + raw)
            owners = path_producers.get(path, ())
            if len(owners) > 1:
                raise ValueError("SOURCE_RECOVERY_PATH_OWNER_AMBIGUOUS: " + raw)
            if owners:
                edges[job.job_id].add(owners[0])
        if job.job_id in edges[job.job_id]:
            raise ValueError("SOURCE_RECOVERY_SELF_DEPENDENCY: " + job.job_id)
    # Fail before any source work, not after scheduler deadlock.
    from graphlib import TopologicalSorter, CycleError
    try:
        tuple(TopologicalSorter(edges).static_order())
    except CycleError as exc:
        raise ValueError("SOURCE_RECOVERY_APPROVED_ARTIFACT_CYCLE") from exc
    return edges


def _read_attempts(connection, ledger):
    row = connection.execute("SELECT value FROM metadata WHERE key = ?",
                             (_META + ":" + ledger.graph_hash,)).fetchone()
    if row is None:
        return []
    value = json.loads(row[0])
    if (not isinstance(value, dict) or value.get("graph_hash") != ledger.graph_hash
            or not isinstance(value.get("attempts"), list)):
        raise ValueError("SOURCE_RECOVERY_LEDGER_BINDING_INVALID")
    return value["attempts"]


def source_recovery_node_epochs(ledger):
    """Check old build candidates against recovery epochs recorded before retries were removed."""
    with ledger._connect() as connection:
        attempts = _read_attempts(connection, ledger)
    histories = {}
    for row in attempts:
        for node_id in row["impacted_node_ids"]:
            histories.setdefault(node_id, []).append(row["fingerprint"])
    return {node: hashlib.sha256(json.dumps(history, separators=(",", ":")).encode()).hexdigest()
            for node, history in histories.items()}
