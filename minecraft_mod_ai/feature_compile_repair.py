"""Compile-backed, bounded repair for one already-staged feature source.

The host compiles the *real* project. The model may propose at most two full
replacement versions of the task-owned file, grounded in compiler diagnostics.
This module does not claim runtime behavior or package a JAR.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from .generation_target_compile import run_generation_target_compile
from .java_region_parser import _parse


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _owned_target(root: Path, relative: str) -> Path:
    if (not relative or not isinstance(relative, str) or
            not relative.startswith(("src/main/java/", "src/client/java/"))
            or not relative.endswith(".java") or "\\" in relative):
        raise ValueError("FEATURE_COMPILE_TARGET_INVALID")
    result = (root / relative).resolve()
    if not result.is_relative_to(root):
        raise ValueError("FEATURE_COMPILE_TARGET_OUTSIDE_PROJECT")
    if not result.is_file() or result.is_symlink():
        raise ValueError("FEATURE_COMPILE_TARGET_NOT_STAGED")
    return result


def _diagnostics(receipt: Mapping[str, Any], target: str) -> list[dict[str, Any]]:
    return [dict(row) for row in (receipt.get("diagnostics") or ())
            if isinstance(row, Mapping) and row.get("path") == target
            and row.get("severity", 1) == 1]


def compile_and_repair_feature(
    project_root: str | Path,
    *,
    target_path: str,
    edit: Callable[[str, tuple[dict[str, Any], ...], int], str],
    max_repairs: int = 2,
    validate_compiled: Callable[[str], Any] | None = None,
    compile_target: Callable[..., Mapping[str, Any]] = run_generation_target_compile,
    initial_diagnostics: tuple[dict[str, Any], ...] = (),
) -> dict[str, Any]:
    """Compile and fix only the currently owned Java file.

    `edit` receives the exact previous source and at most eight focused
    compiler errors; it must return a complete source replacement. A repeated
    source or repeated diagnostic set stops immediately. The caller owns the
    model prompt and is forbidden to change other files.
    """
    if type(max_repairs) is not int or max_repairs < 0:
        raise ValueError("FEATURE_COMPILE_REPAIR_LIMIT_INVALID")
    root = Path(project_root).resolve()
    path = _owned_target(root, target_path)
    original = path.read_text(encoding="utf-8")
    if not original.strip():
        raise ValueError("FEATURE_COMPILE_EMPTY_SOURCE")
    from .construction_direct_writer import _read_checkpoint, _save_checkpoint, _digest as checkpoint_digest
    resume_id = checkpoint_digest({"target": target_path, "baseline_sha256": _digest(original)})
    candidate_path = root / ".mmm" / "failed_compile_members" / (resume_id + ".json")
    saved = _read_checkpoint(candidate_path, resume_id)
    seen_sources = {_digest(original)}
    repairs = 0
    status = "FAILED"
    details: list[dict[str, Any]] = []
    try:
        if saved:
            # A failed candidate is not a published source. Recompile the
            # exact saved bytes against today's dependencies before repairing.
            candidate = saved["source"]
            _parse(candidate)
            path.write_text(candidate, encoding="utf-8")
            seen_sources.add(_digest(candidate))
            print("JAVA_COMPILE_REPAIR_RESUME: " + target_path, flush=True)
        pending_diagnostics = tuple(initial_diagnostics) if not saved else ()
        while True:
            if pending_diagnostics:
                receipt = {"status": "FAIL", "diagnostics": pending_diagnostics}
                pending_diagnostics = ()
            else:
                receipt = compile_target(root, target_path=target_path)
            raw = str(receipt.get("status", "")).upper()
            owned = _diagnostics(receipt, target_path)
            details.append({
                "status": raw, "target_path": target_path,
                "diagnostic_count": len(owned),
                "diagnostics": owned,
            })
            if raw == "PASS":
                if validate_compiled is not None:
                    try:
                        validate_compiled(path.read_text(encoding="utf-8"))
                    except (ValueError, RuntimeError, OSError) as exc:
                        status = "TYPED_REPAIR_VALIDATION_FAILED"
                        details[-1]["typed_validation_error"] = str(exc)
                        break
                status = "COMPILED"
                break
            if raw != "FAIL" or not owned:
                status = "COMPILER_UNAVAILABLE" if raw == "UNAVAILABLE" else "BLOCKED"
                break
            current = path.read_text(encoding="utf-8")
            _save_checkpoint(candidate_path, resume_id, {
                "source": current, "diagnostic": json.dumps(owned, ensure_ascii=False, default=str),
            })
            if repairs >= max_repairs:
                status = "REPAIR_EXHAUSTED"
                break
            # The same diagnostic at another source revision is useful
            # feedback. Only identical source bytes are a no-progress stop.
            next_source = edit(current, tuple(owned), repairs + 1)
            repairs += 1
            if not isinstance(next_source, str) or not next_source.strip():
                status = "INVALID_REPAIR"
                break
            digest = _digest(next_source)
            if digest in seen_sources:
                status = "NO_PROGRESS"
                break
            seen_sources.add(digest)
            try:
                _parse(next_source)
            except Exception:
                status = "INVALID_REPAIR"
                break
            # Keep the target's package and primary class unchanged. The
            # actual compiler still establishes target API compatibility.
            from .construction_context import java_source_units
            try:
                before = java_source_units(original, path=target_path)
                after = java_source_units(next_source, path=target_path)
            except Exception:
                status = "INVALID_REPAIR"
                break
            before_signature = {
                (row.get("owner"), row.get("kind"), row.get("name"),
                 tuple((p.get("type"), p.get("name")) for p in row.get("parameters", ())),
                 row.get("return_type"))
                for row in before
            }
            after_signature = {
                (row.get("owner"), row.get("kind"), row.get("name"),
                 tuple((p.get("type"), p.get("name")) for p in row.get("parameters", ())),
                 row.get("return_type"))
                for row in after
            }
            if not before_signature or before_signature != after_signature:
                status = "INVALID_REPAIR"
                break
            _save_checkpoint(candidate_path, resume_id, {
                "source": next_source, "diagnostic": json.dumps(owned, ensure_ascii=False, default=str),
            })
            path.write_text(next_source, encoding="utf-8")
    finally:
        if status != "COMPILED" and path.read_text(encoding="utf-8") != original:
            # Failed repair must never silently leave an unverified mutation.
            path.write_text(original, encoding="utf-8")
    if status == "COMPILED":
        candidate_path.unlink(missing_ok=True)
    return {
        "schema_version": "mmm/feature-compile-repair-v1",
        "status": status,
        "compile_passed": status == "COMPILED",
        "target_path": target_path,
        "repair_attempts": repairs,
        "original_sha256": _digest(original),
        "compiled_sha256": (_digest(path.read_text(encoding="utf-8"))
                            if status == "COMPILED" else ""),
        "history": details,
        "retained_failed_candidate": str(candidate_path) if candidate_path.is_file() else None,
        "runtime_verified": False,
    }
