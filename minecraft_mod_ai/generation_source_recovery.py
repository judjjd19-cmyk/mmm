"""Owner-bound recovery of approved generation dependencies.

The graph is immutable. Only exact host-originated failures may select an
existing producer. Invalidation and the durable attempt receipt share one
SQLite transaction; no unapproved module or foreign source is synthesized.
"""
from __future__ import annotations

import json
import hashlib
from pathlib import Path, PurePosixPath


_META = "source_dependency_recovery_v1"

# Historical stage identities are retained only to read existing ledgers.
# Exhausted member authoring is terminal: replaying an unchanged approved
# job is not a repair. Only explicit unresolved binding stages can requeue.
_SOURCE_REPAIR_STAGES = {
    "SOURCE_PRODUCER_ABI_UNRESOLVED": "abi",
    "SOURCE_STORAGE_POPULATION_UNRESOLVED": "population",
    "SOURCE_STORAGE_CONSUMER_UNCONNECTED": "consumer",
    "SOURCE_MEMBER_RECOVERY_NO_PROGRESS": "member",
    "SOURCE_MEMBER_PRODUCER_UNRESOLVED": "member",
    "SOURCE_MEMBER_EFFECT_AUTHORING_STALLED": "effect_abi",
}
_SOURCE_ATOM_FAILURES = frozenset(_SOURCE_REPAIR_STAGES)
_RECOVERABLE_SOURCE_ATOM_FAILURES = frozenset(
    code for code, stage in _SOURCE_REPAIR_STAGES.items()
    if stage in {"abi", "population", "consumer"}
)


def source_recovery_for_atom(recovery, atomic_ref):
    """Keep the exact previous failure for this atom, not an unrelated job."""
    if not isinstance(recovery, dict):
        return None
    history = recovery.get("atom_failures", [recovery])
    if not isinstance(history, list):
        raise ValueError("SOURCE_RECOVERY_HISTORY_INVALID")
    applicable = []
    for row in history:
        if not isinstance(row, dict) or row.get("code") not in _SOURCE_ATOM_FAILURES:
            continue
        if row.get("atomic_ref") == atomic_ref:
            item = {"code": row["code"], "atomic_ref": atomic_ref}
            if row.get("consumer_atomic_ref"):
                item["consumer_atomic_ref"] = row["consumer_atomic_ref"]
        elif (row["code"] == "SOURCE_STORAGE_CONSUMER_UNCONNECTED"
                and row.get("consumer_atomic_ref") == atomic_ref):
            # The failure is a missing transfer in this consumer, not a
            # request to regenerate an unrelated producer's data.
            item = {"code": row["code"], "atomic_ref": atomic_ref,
                    "producer_atomic_ref": row["atomic_ref"]}
        else:
            continue
        if isinstance(row.get("diagnostic"), str) and row["diagnostic"]:
            item["diagnostic"] = row["diagnostic"]
        applicable.append(item)
    if not applicable:
        return None
    return {"reason": "approved_source_recovery", **applicable[-1],
            **({"previous_failures": applicable[:-1]} if len(applicable) > 1 else {})}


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


def _approved_java_jobs(jobs, *, create_only=True):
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
                and (not create_only or spec.get("operation") == "CREATE_FILE")):
            result[job.job_id] = (job.owner_module, path)
    return result


def approved_source_job_edges(jobs):
    """Derive producer edges from approved port IDs and explicit required paths.

    Optional content hints cannot create scheduling dependencies. Missing
    external source paths remain unresolved; no arbitrary path owner is invented.
    """
    from .implementation_identity import ExecutorType
    from .task_template_catalog import canonical_specification_input
    from .artifact_java_dependencies import validate_java_dependency_sides
    jobs = tuple(jobs)
    validate_java_dependency_sides(jobs)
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


def _ancestors(nodes, seed):
    pending = [seed]
    found = set()
    while pending:
        node = pending.pop()
        if node in found or node not in nodes:
            continue
        found.add(node)
        pending.extend(nodes[node].dependencies)
    return found


def select_recovery_requests(plan, approved_jobs, failures, project_root):
    """Resolve exact source paths and job failures against the approved DAG."""
    nodes = {n.node_id: n for n in plan.nodes}
    module_nodes = {}
    for node in plan.nodes:
        if not node.stage.startswith("generate:"):
            continue
        for member in node.payload.get("members", ()):
            owner = member.get("module_id")
            if owner in module_nodes:
                raise ValueError("SOURCE_RECOVERY_MODULE_OWNER_AMBIGUOUS")
            module_nodes[owner] = node.node_id
    approved_jobs = tuple(approved_jobs)
    jobs = _approved_java_jobs(approved_jobs)
    job_objects = {job.job_id: job for job in approved_jobs}
    consumers = _approved_java_jobs(approved_jobs, create_only=False)
    job_edges = approved_source_job_edges(approved_jobs)

    def dependency_closure(job_id):
        pending = list(job_edges.get(job_id, ()))
        seen = set()
        while pending:
            dependency = pending.pop()
            if dependency not in seen:
                seen.add(dependency)
                pending.extend(job_edges.get(dependency, ()))
        return seen

    paths = {}
    for job_id, (_owner, path) in jobs.items():
        paths.setdefault(path, []).append(job_id)
    root = Path(project_root).resolve()
    selected = {}
    for failed_node, failure in sorted(failures.items()):
        if failed_node not in nodes or not nodes[failed_node].stage.startswith("generate:"):
            continue
        origin = failure.get("job_id")
        if origin not in consumers:
            continue
        allowed = _ancestors(nodes, failed_node)
        if module_nodes.get(consumers[origin][0]) not in allowed:
            continue
        code = failure.get("code")
        consumer_ref = None
        if code in {"ARTIFACT_REQUIRED_JAVA_SOURCE_NOT_MATERIALIZED",
                    "ARTIFACT_REQUIRED_SOURCE_NOT_MATERIALIZED",
                    "ARTIFACT_APPROVED_PRODUCER_SOURCE_MISSING"}:
            path = _source_path(failure.get("path"))
            matching = paths.get(path, ())
            if len(matching) != 1:
                continue
            job_id = matching[0]
            # A module ancestor is not authority over every file it owns.
            # A deleted own checkpoint is self-recovery; otherwise require
            # a concrete approved job-level dependency on the producer.
            if code == "ARTIFACT_APPROVED_PRODUCER_SOURCE_MISSING":
                if job_id != origin:
                    continue
            elif job_id not in dependency_closure(origin):
                continue
            candidate = root / path
            if (candidate.exists() or candidate.is_symlink()
                    or any(parent.is_symlink() for parent in candidate.parents
                           if parent != root and parent.is_relative_to(root))):
                continue
        elif code in _RECOVERABLE_SOURCE_ATOM_FAILURES:
            # This is an actual failed producer, not permission to invent an
            # unknown dependency. Give its own approved source job a fresh
            # bounded source-production attempt.
            job_id = origin
            if job_id not in jobs:
                continue
            path = jobs[job_id][1]
            # Only the original approved worksheet can authorize atom-level
            # replanning. A string from a compiler/model error is not authority.
            from .task_template_catalog import canonical_specification_input
            from .source_platform_member_units import source_platform_units
            approved = job_objects[job_id]
            spec = canonical_specification_input(
                approved.canonical_leaf, approved.deterministic_inputs["_canonical_inputs"])
            units = source_platform_units(
                (spec.get("bindings") or {}).get("source_platform_records_json", "[]"),
                side=spec.get("side") or "COMMON")
            by_atom = {unit["source_platform_atomic"]["atomic_ref"]: unit
                       for unit in units}
            if failure.get("atomic_ref") not in by_atom:
                continue
            if code == "SOURCE_STORAGE_CONSUMER_UNCONNECTED":
                consumer_ref = failure.get("consumer_atomic_ref")
                source = by_atom[failure["atomic_ref"]]
                target = by_atom.get(consumer_ref)
                owner = source["source_platform_record"].get("source_requirement_id")
                # Without an exact consumer ID the failed connection cannot
                # authorize another generation attempt.
                if (target is None or consumer_ref == failure["atomic_ref"] or not owner
                        or target["source_platform_record"].get("source_requirement_id") != owner):
                    continue
        else:
            continue
        seed = module_nodes.get(jobs[job_id][0])
        if seed not in allowed:
            continue
        key = hashlib.sha256(json.dumps(
            [plan.graph_hash, job_id, code, path, failure.get("atomic_ref"), consumer_ref],
            separators=(",", ":"), sort_keys=True).encode()).hexdigest()
        selected[key] = {
            "fingerprint": key, "graph_hash": plan.graph_hash,
            "job_id": job_id, "module_id": jobs[job_id][0],
            "seed_node_id": seed, "failed_node_id": failed_node,
            "source_path": path, "code": code,
            "atomic_ref": failure.get("atomic_ref"),
            **({"consumer_atomic_ref": consumer_ref} if consumer_ref else {}),
            **({"diagnostic": failure["diagnostic"][:2048]}
               if isinstance(failure.get("diagnostic"), str) and failure["diagnostic"] else {}),
        }
    return list(selected.values())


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
    """A node's identity changes on every approved recovery invalidation."""
    with ledger._connect() as connection:
        attempts = _read_attempts(connection, ledger)
    return _epochs_from_attempts(attempts)


def _epochs_from_attempts(attempts):
    histories = {}
    for row in attempts:
        for node_id in row["impacted_node_ids"]:
            histories.setdefault(node_id, []).append(row["fingerprint"])
    return {node: hashlib.sha256(json.dumps(history, separators=(",", ":")).encode()).hexdigest()
            for node, history in histories.items()}


def load_source_recovery_intents(ledger):
    with ledger._connect() as connection:
        rows = _read_attempts(connection, ledger)
    result = {}
    for row in rows:
        job = row["job_id"]
        previous = result.get(job, {})
        history = list(previous.get("atom_failures", ()))
        if row.get("code") in _SOURCE_ATOM_FAILURES:
            history.append({"atomic_ref": row["atomic_ref"], "code": row["code"],
                            **({"consumer_atomic_ref": row["consumer_atomic_ref"]}
                               if row.get("consumer_atomic_ref") else {}),
                            **({"diagnostic": row["diagnostic"]}
                               if isinstance(row.get("diagnostic"), str) and row["diagnostic"] else {})})
        result[job] = {**row, "atom_failures": history}
    return result


def invalidate_source_recovery(ledger, plan, requests, *, max_attempts=None):
    """Atomically requeue exact producer roots and their graph descendants."""
    if plan.graph_hash != ledger.graph_hash:
        raise ValueError("SOURCE_RECOVERY_GRAPH_MISMATCH")
    with ledger._connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        attempts = _read_attempts(connection, ledger)
        seen = {row["fingerprint"] for row in attempts}
        # At most one structural recovery per approved atom and distinct
        # backend stage. A changed diagnostic or synonymous member error
        # cannot buy another attempt at the same failed strategy. Missing
        # artifact restoration remains bounded once per producer job.
        def scope(row):
            stage = _SOURCE_REPAIR_STAGES.get(row.get("code"))
            return (row["job_id"], row.get("atomic_ref") if stage else None, stage,
                    row.get("consumer_atomic_ref") if stage == "consumer" else None)
        scopes_seen = {scope(row) for row in attempts}
        jobs_in_batch = set()
        novel = []
        for row in requests:
            if row.get("code") in _SOURCE_ATOM_FAILURES - _RECOVERABLE_SOURCE_ATOM_FAILURES:
                continue
            if max_attempts is not None and len(attempts) + len(novel) >= max_attempts:
                break
            if (row["fingerprint"] in seen or scope(row) in scopes_seen
                    or row["job_id"] in jobs_in_batch):
                continue
            if row["graph_hash"] != plan.graph_hash:
                raise ValueError("SOURCE_RECOVERY_REQUEST_GRAPH_MISMATCH")
            state = connection.execute("SELECT state FROM tasks WHERE node_id = ?",
                                       (row["failed_node_id"],)).fetchone()
            if state is None or state[0] != "failed":
                continue
            novel.append(row)
            seen.add(row["fingerprint"])
            scopes_seen.add(scope(row))
            jobs_in_batch.add(row["job_id"])
        if not novel:
            return ()
        # The orchestrator calls this only after all generation and review
        # workers have drained. A different live lease must not be revoked.
        if connection.execute("SELECT 1 FROM tasks WHERE state = 'running' LIMIT 1").fetchone():
            return ()
        if connection.execute("SELECT value FROM metadata WHERE key = 'cancel_requested'").fetchone():
            return ()
        impacted = ledger._invalidate_many(connection, sorted({r["seed_node_id"] for r in novel}))
        if not impacted or any(r["failed_node_id"] not in impacted for r in novel):
            raise ValueError("SOURCE_RECOVERY_DEPENDENCY_CLOSURE_INVALID")
        attempts.extend({**r, "impacted_node_ids": list(impacted)} for r in novel)
        connection.execute("INSERT OR REPLACE INTO metadata(key, value) VALUES (?, ?)",
                           (_META + ":" + plan.graph_hash, json.dumps({"graph_hash": plan.graph_hash, "attempts": attempts},
                                             sort_keys=True, ensure_ascii=False)))
        connection.commit()
        return impacted
