"""Compile-backed repair of hash-proven typed production Java.

A final javac failure is not authority to reconstruct the original semantic
work order. Reuse the exact typed member repair context when supplied.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any


def _owned_typed_sources(root: Path, targets) -> dict[str, str]:
    """Read ownership only for actual compiler-diagnostic targets."""
    from .construction_coverage import _authored_source_path

    owned: dict[str, str] = {}
    for rel in dict.fromkeys(targets):
        if not isinstance(rel, str) or not rel.startswith(("src/main/java/", "src/client/java/")) or not rel.endswith(".java"):
            continue
        raw = root / rel
        if (raw.relative_to(root).as_posix() != rel or ".." in Path(rel).parts
                or any(parent.is_symlink() for parent in (raw, *raw.parents)
                       if parent != root and parent.is_relative_to(root))):
            continue
        try:
            path = _authored_source_path(root, rel)
            if not path.is_file() or path.stat().st_size > 32 * 1024:
                continue
            row = json.loads(path.read_text(encoding="utf-8"))
            if (not isinstance(row, Mapping)
                    or row.get("schema_version") != "mmm/construction-authorship-v2"
                    or row.get("status") != "TYPED_SOURCE_RENDERED_RUNTIME_UNVERIFIED"
                    or row.get("target_path") != rel
                    or not raw.is_file()
                    or hashlib.sha256(raw.read_bytes()).hexdigest() != row.get("source_sha256")):
                continue
        except (OSError, ValueError):
            continue
        owned[rel] = row["source_sha256"]
    return owned


def repair_failed_build_with_model(
    router: Any,
    project_root: str | Path,
    build: Mapping[str, Any],
    *,
    max_files: int = 1,
    typed_repair_contexts: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Do not turn GameTest, EULA or cache failure into model retries."""
    root = Path(project_root).resolve()
    receipt: dict[str, Any] = {
        "schema_version": "mmm/production-compile-repair-v1",
        "status": "NOT_APPLICABLE",
        "repaired_files": [],
        "build_recheck_required": False,
        "runtime_verified": False,
    }
    if build.get("status") == "PASS":
        return receipt
    if max_files != 1:
        raise ValueError("PRODUCTION_COMPILE_REPAIR_LIMIT_INVALID")
    compiler_errors = [
        row for row in build.get("diagnostics", ())
        if isinstance(row, Mapping)
        and row.get("severity") == 1
        and row.get("source") == "javac"
        and isinstance(row.get("path"), str)
    ]
    owned = _owned_typed_sources(root, (row["path"] for row in compiler_errors))
    errors = [row for row in compiler_errors if row["path"] in owned]
    if not errors:
        receipt["status"] = "NO_OWNED_JAVAC_ERROR"
        return receipt
    paths = list(dict.fromkeys(str(row["path"]) for row in errors))
    if len(paths) != 1:
        receipt["status"] = "MULTIPLE_OWNED_FILES"
        return receipt
    repair_context = (typed_repair_contexts or {}).get(paths[0])
    if repair_context is None:
        from .typed_repair_context import load_typed_repair_context
        try:
            repair_context = load_typed_repair_context(root, paths[0], owned[paths[0]])
        except (ValueError, OSError, RuntimeError) as exc:
            receipt["status"] = "TYPED_REPAIR_CONTEXT_INVALID"
            receipt["diagnostic"] = str(exc)
            return receipt
    if (not isinstance(repair_context, Mapping)
            or repair_context.get("target_path") != paths[0]
            or repair_context.get("source_sha256") != owned[paths[0]]):
        # The generation-stage compiler has the original behavior, state,
        # producer and consumer contracts; an unscoped final build does not.
        receipt["status"] = "TYPED_REPAIR_CONTEXT_REQUIRED"
        return receipt
    from .focused_method_compile_repair import repair_staged_java_with_model
    from .artifact_job_checkpoint import _file_publication_transaction, _locked_artifact_targets
    from .construction_coverage import _authored_source_path, record_authored_source_calls
    from .compiled_feature_patch import _path as patch_path, persist_compiled_repair
    target_path = paths[0]
    target = root / target_path
    try:
        sidecars = tuple(dict.fromkeys((
            _authored_source_path(root, target_path), patch_path(root, target_path),
            *(repair_context.get("_typed_publication_paths") or ()),
        )))
        with _locked_artifact_targets(root, "final-compile-repair:" + target_path, target_path, sidecars):
            if hashlib.sha256(target.read_bytes()).hexdigest() != owned[target_path]:
                raise ValueError("TYPED_FINAL_REPAIR_SOURCE_DRIFT")
            with _file_publication_transaction((target, *sidecars)) as commit:
                repair = repair_staged_java_with_model(router, root, target_path=target_path,
                                                      typed_repair_context=repair_context,
                                                      initial_diagnostics=tuple(errors))
                receipt["repair"] = repair
                if repair.get("status") != "COMPILED" or repair.get("compile_passed") is not True:
                    receipt["status"] = "REPAIR_FAILED"
                    return receipt
                source = target.read_text(encoding="utf-8")
                source_hash = hashlib.sha256(source.encode("utf-8")).hexdigest()
                if (repair.get("original_sha256") != owned[target_path]
                        or repair.get("compiled_sha256") != source_hash):
                    raise ValueError("TYPED_FINAL_REPAIR_COMPILED_SOURCE_DRIFT")
                record_authored_source_calls(root, target_path, source, source_kind="typed")
                publish = repair_context.get("_typed_publish_candidate")
                if callable(publish):
                    publish(source)
                patch = persist_compiled_repair(
                    root, target_path, original_sha256=owned[target_path], compiled_source=source)
                commit()
    except (ValueError, RuntimeError, OSError) as exc:
        receipt["status"] = "REPAIR_FAILED"
        receipt["diagnostic"] = str(exc)
        return receipt
    receipt.update(status="COMPILER_REPAIRED", repaired_files=paths,
                   compiled_source_sha256=source_hash, resume_patch=patch,
                   build_recheck_required=True)
    return receipt
