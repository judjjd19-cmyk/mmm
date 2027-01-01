"""Compiler evidence and prompt policy shared without importing compiler or author owners."""
from __future__ import annotations

import hashlib


class JavaRepairContextCapacity(ValueError):
    """The full mandatory compiler evidence cannot fit the active author."""


class JavaCompilationFailure(ValueError):
    """Exact compiler evidence for the owner of a rejected, unpublished unit.

    The bounded display message remains compatible with existing diagnostics;
    the author receives the original output and exact compiled bytes separately.
    """
    def __init__(self, diagnostic, *, target_path, source, companions):
        self.diagnostic = diagnostic
        self.target_path = target_path
        self.source = source
        self.dependency_signatures = ()
        self.dependencies = tuple(
            {"path": path, "sha256": hashlib.sha256(code.encode("utf-8")).hexdigest()}
            for path, code in sorted(companions.items())
        )
        super().__init__("JAVA_PROJECT_ANALYSIS_FAILED: " + _trim_javac_output(diagnostic))

    def author_context(self):
        return {
            "target_path": self.target_path,
            "compiled_source": self.source,
            "compiled_source_sha256": hashlib.sha256(self.source.encode("utf-8")).hexdigest(),
            "diagnostic": self.diagnostic,
            "dependencies": list(self.dependencies),
            "dependency_signatures": list(self.dependency_signatures),
        }


def _trim_javac_output(text: str, limit: int = 14000) -> str:
    """Keep leading root-cause compiler errors rather than tail-slicing them off."""
    if len(text) <= limit:
        return text
    first_error = text.find(': error:')
    start = text.rfind('\n', 0, first_error) + 1 if first_error != -1 else 0
    body = text[start:]
    if len(body) <= limit:
        return body
    lines = text.splitlines()
    summary = lines[-1] if lines and lines[-1].strip().endswith((' error', ' errors')) else ''
    reserve = len(summary) + 1 if summary else 0
    head = body[:max(0, limit - reserve)]
    cut = head.rfind('\n')
    if cut > 0:
        head = head[:cut]
    return f'{head}\n{summary}' if summary and not head.endswith(summary) else head


def compiler_failure_details(error):
    """Find the exact compile evidence even when owner recovery wraps it."""
    cause, seen = error, set()
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        if isinstance(cause, JavaCompilationFailure):
            return {"compiler_context": cause.author_context()}
        cause = cause.__cause__ or cause.__context__
    return {}


def require_compiler_context_capacity(task, room):
    # Exact evidence is mandatory, not an optional packed row.
    if task.get("compiler_context") and room < 0:
        raise JavaRepairContextCapacity(
            "JAVA_REPAIR_CONTEXT_CAPACITY: complete compiler evidence and response do not fit")


def compiler_feedback_instruction(payload, regions):
    if not payload.get("compiler_context"):
        return ""
    instruction = (
        " compiler_context contains the actual original compiler output and full compiled "
        "source, including immutable host-generated helpers. Use the matching target path "
        "and dependency evidence; do not modify independent dependency owners or redeclare "
        "host helpers. Repair the cause, preserving working behavior."
    )
    if not regions:
        instruction += (
            " The prior fragment strategy cannot resolve this fault. Revise the whole "
            "editable feature (initializer_body and members) as a coherent implementation; "
            "keep unrelated valid behavior and use the exact compiler evidence."
        )
    return instruction
