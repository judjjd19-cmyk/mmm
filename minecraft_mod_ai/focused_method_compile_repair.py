"""Compile-backed staged repair through the exact original typed contract."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .construction_context import java_source_units
from .feature_compile_repair import compile_and_repair_feature


def _failing_method(source: str, target_path: str, diagnostics: tuple[dict[str, Any], ...]):
    units = java_source_units(source, path=target_path)
    eligible = [row for row in units if row.get("kind") == "method"
                and row.get("has_body")]
    for diagnostic in diagnostics:
        try:
            line = int(diagnostic.get("line") or 0)
        except (ValueError, TypeError):
            continue
        matched = [row for row in eligible
                   if int(row.get("start_line") or 0) <= line
                   <= int(row.get("end_line") or 0)]
        if len(matched) == 1:
            return matched[0]
    return None


def repair_staged_java_with_model(
    router: Any, project_root: str | Path, *, target_path: str,
    max_repairs: int = 2, typed_repair_context=None, initial_diagnostics=(),
) -> dict[str, Any]:
    """Use the original host repair contract, not unscoped Java text inference."""
    import hashlib
    from collections.abc import Mapping
    from .construction_host_member_repair import repair_compiler_member
    root = Path(project_root).resolve()
    target = (root / target_path).resolve()
    required = {"filename", "target_path", "symbols", "owner", "api_evidence",
                "original_requirement", "source_sha256"}
    if (not isinstance(typed_repair_context, Mapping)
            or not required <= typed_repair_context.keys()
            or typed_repair_context.get("target_path") != target_path
            or not target.is_relative_to(root) or not target.is_file()
            or hashlib.sha256(target.read_bytes()).hexdigest() != typed_repair_context["source_sha256"]):
        return {"status": "TYPED_REPAIR_CONTEXT_REQUIRED", "compile_passed": False,
                "target_path": target_path, "runtime_verified": False}
    context = dict(typed_repair_context)
    context.pop("source_sha256")
    context.pop("typed_source_members", None)  # legacy persisted contexts
    validate = context.pop("_typed_validate_candidate", None)
    reauthor = context.pop("_typed_reauthor_candidate", None)
    context.pop("_typed_publish_candidate", None)
    context.pop("_typed_publication_paths", None)

    def rewrite(source: str, diagnostics: tuple[dict[str, Any], ...], attempt: int) -> str:
        focused = "\n".join(
            context["filename"] + ":" + str(row["line"]) + ": error: "
            + str(row.get("message") or row.get("code") or "javac error")
            for row in diagnostics if row.get("line"))
        if not focused:
            return source
        # Only a real method, constructor, or initialized field may be repaired.
        from .java_member_diagnostics import _failing_member
        try:
            _failing_member(source, focused, filename=context["filename"])
        except ValueError as exc:
            if "NOT_A_MEMBER_DIAGNOSTIC" not in str(exc):
                return source
            from .direct_feature_repair import _field_initializer
            try:
                _field_initializer(source, focused, context["filename"])
            except ValueError:
                return source
        candidate = (reauthor(router, source, focused, attempt) if callable(reauthor)
                     else repair_compiler_member(router, source, focused,
                                                 **{**context, "attempt": attempt}))
        return candidate

    return compile_and_repair_feature(
        project_root, target_path=target_path, edit=rewrite,
        max_repairs=max_repairs, initial_diagnostics=tuple(initial_diagnostics),
        **({"validate_compiled": validate} if callable(validate) else {}),
    )
