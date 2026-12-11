"""Carry a verified source candidate across a changed approved work graph.

Never migrate a work-node success, old JAR, build evidence, shared Java patch,
or removed job. The new graph materializes its own current deterministic
artifacts and publishes fresh receipts for compatible, revalidated candidates.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path, PurePosixPath

ORIGIN_FILE = ".minecraft_ai/recovery-origin.json"
SCHEMA = "mmm/source-recovery-origin-v1"


def _safe_child(root, relative):
    root = Path(root).resolve()
    if not isinstance(relative, str) or not relative or "\\" in relative:
        raise ValueError("RECOVERY_ORIGIN_PATH_INVALID")
    parts = PurePosixPath(relative).parts
    if not parts or relative.startswith("/") or any(part in {"..", "."} or ":" in part for part in parts):
        raise ValueError("RECOVERY_ORIGIN_PATH_INVALID")
    path = root.joinpath(*parts)
    if any(item.is_symlink() for item in (path, *path.parents)
           if item != root and item.is_relative_to(root)):
        raise ValueError("RECOVERY_ORIGIN_SYMLINK")
    return path


def write_recovery_origin(run_root, *, origin_run, project, proposal_hash, graph_hash):
    root = Path(run_root)
    if not re.fullmatch(r"[a-z0-9_-]+", origin_run):
        raise ValueError("RECOVERY_ORIGIN_RUN_INVALID")
    if not project.startswith("base/workspaces/") or len(PurePosixPath(project).parts) != 3:
        raise ValueError("RECOVERY_ORIGIN_PROJECT_INVALID")
    _safe_child(root, project)
    for digest in (proposal_hash, graph_hash):
        if not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise ValueError("RECOVERY_ORIGIN_ID_INVALID")
    path = _safe_child(root, ORIGIN_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema": SCHEMA, "origin_run": origin_run,
        "project": project, "proposal_hash": proposal_hash, "graph_hash": graph_hash},
        sort_keys=True) + "\n", encoding="utf-8")


def _read_origin(root):
    path = _safe_child(root, ORIGIN_FILE)
    if not path.is_file():
        return None
    row = json.loads(path.read_text(encoding="utf-8"))
    if row.get("schema") != SCHEMA or not re.fullmatch(r"[a-z0-9_-]+", row.get("origin_run", "")):
        raise ValueError("RECOVERY_ORIGIN_INVALID")
    return row


def inherit_recovery_origin(old_root, new_root):
    """Keep origin pointer only, not old executable work or success state."""
    old_root, new_root = Path(old_root).resolve(), Path(new_root).resolve()
    if old_root.parent != new_root.parent:
        raise ValueError("RECOVERY_ORIGIN_WORKSPACE_MISMATCH")
    row = _read_origin(old_root)
    if row is None:
        return False
    write_recovery_origin(new_root, **{k: row[k] for k in
                          ("origin_run", "project", "proposal_hash", "graph_hash")})
    return True


def prior_recovery_project(run_root, project_root):
    """Resolve only a user-restored, sibling run with its original ledger."""
    from .production_result_recovery import _metadata
    root = Path(run_root).resolve()
    row = _read_origin(root)
    if row is None or row["origin_run"] == root.name:
        return None
    if Path(project_root).resolve() != _safe_child(root, row["project"]):
        return None
    parent = _safe_child(root.parent, row["origin_run"])
    old_project = _safe_child(parent, row["project"])
    ledger = _safe_child(parent, ".minecraft_ai/work-ledger.sqlite3")
    if not old_project.is_dir() or not ledger.is_file():
        return None
    metadata = _metadata(ledger)
    if any(metadata.get(key) != row[key] for key in ("proposal_hash", "graph_hash")):
        raise ValueError("RECOVERY_ORIGIN_LEDGER_MISMATCH")
    return old_project


def _hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def _reusable_source_record(prior, job, spec, implementation_fingerprint):
    from .host_structural_registry_contract import host_registry_source_owned

    if not isinstance(prior, dict):
        return False
    leaf = getattr(job, "canonical_leaf", spec.get("leaf_id"))
    # A compiler receipt for an older native producer cannot prove a current registry write.
    return (not host_registry_source_owned(leaf, spec)
            or prior.get("implementation_fingerprint") == implementation_fingerprint)


def recover_source_candidate(origin, root, job, spec, *, approved_binding,
                             dependencies, source_hashes, implementation_fingerprint):
    """Only reuse unchanged, exclusively-owned candidates with exact input evidence.

    Different graph node IDs and proposal hashes are intentionally irrelevant;
    the approved job definition, template, contract, consumed ports and all
    captured source bytes are the actual reuse boundary. All other candidates
    are left intact in the old workspace for inspection or later repair.
    """
    from .artifact_job_checkpoint import _read_job_record, _read_record
    from .construction_coverage import _authored_source_path
    from .artifact_job_checkpoint import _sidecar_publications
    if (not origin or spec.get("language") != "java"
            or spec.get("operation") != "CREATE_FILE"):
        return None
    origin, root = Path(origin).resolve(), Path(root).resolve()
    relative = spec["target_path"]
    target = _safe_child(root, relative)
    if target.exists():
        return None
    try:
        old_target = _safe_child(origin, relative)
        prior = _read_job_record(origin, job.job_id, relative)
        if not _reusable_source_record(prior, job, spec, implementation_fingerprint):
            return None
        record = _read_record(origin, "paths", relative)
        receipt = prior.get("receipt") or {}
        materialization = receipt.get("materialization") or {}
        source = receipt.get("rendered_output")
        if (prior.get("status") != "SUCCESS"
                or prior.get("input_schema") != "mmm/artifact-job-input-v2"
                or prior.get("approved_input_hash") != approved_binding
                or prior.get("dependency_hashes") != dependencies
                or prior.get("target_path") != relative
                or receipt.get("status") != "PASS"
                or receipt.get("job_id") != job.job_id
                or receipt.get("context_id") != job.context_id
                or materialization.get("operation") != "whole_file"
                or not isinstance(record, dict) or record.get("job_id") != job.job_id
                or not isinstance(source, str)):
            return None
        sha = _hash(old_target)
        if (not sha or record.get("sha256") != sha
                or prior.get("after_hash") != sha
                or materialization.get("after_sha256") != sha
                or hashlib.sha256(source.encode("utf-8")).hexdigest() != sha):
            return None
        previous = prior.get("materialized_source_hashes", {})
        if not isinstance(previous, dict):
            return None
        if any(previous.get(path) != value for path, value in source_hashes.items()):
            return None
        # Captured transitive companions must also exist with the exact bytes
        # that the previous compile used. Missing/changed prerequisite = regenerate.
        for path, expected in previous.items():
            if not expected or _hash(_safe_child(root, path)) != expected.removeprefix("sha256:"):
                return None
            if _hash(_safe_child(origin, path)) != expected.removeprefix("sha256:"):
                return None
        authorship_path = _authored_source_path(origin, relative)
        authorship = None
        if authorship_path.is_file():
            authorship = json.loads(authorship_path.read_text(encoding="utf-8"))
            if (authorship.get("schema_version") != "mmm/construction-authorship-v2"
                    or authorship.get("target_path") != relative
                    or authorship.get("source_sha256") != sha
                    or authorship.get("status") not in {
                        "DIRECT_SOURCE_RENDERED_RUNTIME_UNVERIFIED",
                        "TYPED_SOURCE_RENDERED_RUNTIME_UNVERIFIED"}):
                return None
        if spec.get("bindings", {}).get("construction_behaviors_json") and authorship is None:
            return None
        # Specialized runtime/storage/synchronization proofs are not migrated
        # as successes. Their owning generator must reconstruct them.
        for sidecar in _sidecar_publications(origin, spec):
            rel = sidecar.relative_to(origin).as_posix()
            if (sidecar.is_file() and rel.startswith(".mmm/")
                    and not rel.startswith((".mmm/construction_authorship/",
                                            ".mmm/construction_coverage/"))):
                return None
        return {"source": source, "sha256": sha, "authorship": authorship,
                "original_implementation_fingerprint": prior.get("implementation_fingerprint"),
                "current_implementation_fingerprint": implementation_fingerprint}
    except (OSError, ValueError, KeyError, TypeError):
        # Old corrupt/obsolete evidence never blocks new generation.
        return None
