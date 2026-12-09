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
            if not path.is_file():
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


def _owned_group_contexts(root, paths, owned, supplied):
    """Require a verified repair contract for every diagnosed owner."""
    from .typed_repair_context import load_typed_repair_context
    contexts = {}
    for path in sorted(paths):
        context = (supplied or {}).get(path)
        if context is None:
            context = load_typed_repair_context(root, path, owned[path])
        if (not isinstance(context, Mapping) or context.get("target_path") != path
                or context.get("source_sha256") != owned[path]
                or not callable(context.get("_typed_validate_candidate"))):
            raise ValueError("TYPED_REPAIR_CONTEXT_REQUIRED: " + path)
        contexts[path] = context
    return contexts


def _repair_owned_group(router, root, paths, owned, errors, supplied, receipt):
    """Stage all diagnosed owners together; publish only after real compilation.

    A per-file full Gradle success is impossible while another file is broken.
    Do not count an unrelated error as success, and do not discard good edits.
    """
    from contextlib import ExitStack
    from .artifact_job_checkpoint import _file_publication_transaction, _locked_artifact_targets
    from .construction_coverage import _authored_source_path, record_authored_source_calls
    from .compiled_feature_patch import _path as patch_path, persist_compiled_repair
    from .construction_host_member_repair import repair_compiler_member
    from .construction_direct_writer import _digest, _save_checkpoint
    from .generation_target_compile import run_generation_target_compile
    from .java_region_parser import _parse
    from .construction_context import java_source_units

    def signature(source, path):
        return sorted((str(row.get("owner")), str(row.get("kind")), str(row.get("name")),
                       str(row.get("return_type")),
                       tuple((str(p.get("type")), str(p.get("name"))) for p in row.get("parameters", ())))
                      for row in java_source_units(source, path=path))

    try:
        contexts = _owned_group_contexts(root, paths, owned, supplied)
    except (ValueError, RuntimeError, OSError) as exc:
        receipt.update(status="TYPED_REPAIR_CONTEXT_REQUIRED", diagnostic=str(exc))
        return receipt
    sidecars, originals = {}, {}
    history = []
    try:
        for path, context in contexts.items():
            sidecars[path] = tuple(dict.fromkeys((
                _authored_source_path(root, path), patch_path(root, path),
                *(context.get("_typed_publication_paths") or ()))))
            originals[path] = (root / path).read_text(encoding="utf-8")
        group_id = _digest({"owners": owned, "paths": sorted(paths)})
        recovery = root / ".mmm" / "failed_compile_groups" / (group_id + ".json")
        with ExitStack() as stack:
            for path in sorted(paths):
                stack.enter_context(_locked_artifact_targets(
                    root, "final-compile-group:" + path, path, sidecars[path]))
                if hashlib.sha256((root / path).read_bytes()).hexdigest() != owned[path]:
                    raise ValueError("TYPED_FINAL_REPAIR_SOURCE_DRIFT: " + path)
            tracked = [p for path in sorted(paths) for p in (root / path, *sidecars[path])]
            commit = stack.enter_context(_file_publication_transaction(tracked))
            diagnostics = list(errors)
            seen = set()
            attempt = 0
            while diagnostics:
                attempt += 1
                changed = False
                for path in sorted(paths):
                    scoped = [row for row in diagnostics if row.get("path") == path and row.get("line")]
                    if not scoped:
                        continue
                    context = contexts[path]
                    current = (root / path).read_text(encoding="utf-8")
                    focused = "\n".join(
                        str(context["filename"]) + ":" + str(row["line"]) + ": error: " +
                        str(row.get("message") or row.get("code") or "javac error")
                        for row in scoped)
                    reauthor = context.get("_typed_reauthor_candidate")
                    revised = (reauthor(router, current, focused, attempt) if callable(reauthor)
                               else repair_compiler_member(router, current, focused, **{
                                   **{k: v for k, v in context.items()
                                      if k != "source_sha256" and not k.startswith("_typed_")},
                                   "attempt": attempt}))
                    if not isinstance(revised, str) or revised == current:
                        continue
                    _parse(revised)
                    if signature(revised, path) != signature(originals[path], path):
                        raise ValueError("TYPED_REPAIR_SIGNATURE_DRIFT: " + path)
                    (root / path).write_text(revised, encoding="utf-8")
                    changed = True
                    _save_checkpoint(recovery, group_id, {
                        "sources_json": json.dumps({p: (root / p).read_text(encoding="utf-8") for p in paths}, ensure_ascii=False),
                        "diagnostics_json": json.dumps(diagnostics, ensure_ascii=False, default=str)})
                state = tuple(hashlib.sha256((root / p).read_bytes()).hexdigest() for p in sorted(paths))
                if not changed or state in seen:
                    raise ValueError("TYPED_GROUP_REPAIR_NO_PROGRESS")
                seen.add(state)
                compiled = run_generation_target_compile(root, target_path=paths[0])
                history.append({"attempt": attempt, "status": compiled.get("status"),
                                "diagnostics": compiled.get("all_compiler_diagnostics", [])})
                if compiled.get("status") == "PASS":
                    break
                diagnostics = [row for row in compiled.get("all_compiler_diagnostics", ())
                               if row.get("severity") == 1 and row.get("source") == "javac"]
                _save_checkpoint(recovery, group_id, {
                    "sources_json": json.dumps({p: (root / p).read_text(encoding="utf-8") for p in paths}, ensure_ascii=False),
                    "diagnostics_json": json.dumps(diagnostics, ensure_ascii=False, default=str)})
                if not diagnostics or any(row.get("path") not in contexts for row in diagnostics):
                    raise ValueError("TYPED_GROUP_REPAIR_EXTERNAL_DIAGNOSTIC")
            if not history or history[-1]["status"] != "PASS":
                raise ValueError("TYPED_GROUP_REPAIR_COMPILE_REQUIRED")
            patches = {}
            for path in sorted(paths):
                candidate = (root / path).read_text(encoding="utf-8")
                contexts[path]["_typed_validate_candidate"](candidate)
            for path in sorted(paths):
                candidate = (root / path).read_text(encoding="utf-8")
                record_authored_source_calls(root, path, candidate, source_kind="typed")
                publish = contexts[path].get("_typed_publish_candidate")
                if callable(publish):
                    publish(candidate)
                patches[path] = persist_compiled_repair(
                    root, path, original_sha256=owned[path], compiled_source=candidate)
            commit()
        recovery.unlink(missing_ok=True)
        receipt.update(status="COMPILER_REPAIRED", repaired_files=paths,
                       resume_patches=patches, build_recheck_required=True)
    except (ValueError, RuntimeError, OSError) as exc:
        receipt.update(status="REPAIR_FAILED", diagnostic=str(exc))
    receipt["repair_history"] = history
    return receipt


def repair_failed_build_with_model(
    router: Any,
    project_root: str | Path,
    build: Mapping[str, Any],
    *,
    max_files: int | None = None,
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
    if max_files is not None and (type(max_files) is not int or max_files < 1):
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
    if max_files is not None and len(paths) > max_files:
        receipt["status"] = "CALLER_REPAIR_FILE_BUDGET"
        return receipt
    if len(paths) > 1:
        return _repair_owned_group(router, root, paths, owned, errors, typed_repair_contexts, receipt)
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
