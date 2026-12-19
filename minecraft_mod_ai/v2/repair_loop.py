"""Stage 4: Targeted javac compile + bounded hook repair loop."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any

from .behavior_author import author_single_hook
from .compiler import CompiledModV2

_JAVAC_ERROR_RE = re.compile(r"^(?P<file>(?:[A-Za-z]:)?[^\n:]+\.java):(?P<line>\d+):\s*error:\s*(?P<msg>.+)$")


@dataclass(frozen=True)
class CompileResult:
    passed: bool
    log_text: str


@dataclass(frozen=True)
class RepairOutcome:
    passed: bool
    rounds_used: int
    repaired_hooks: tuple[str, ...]
    last_errors: dict[str, list[str]]
    last_log: str


def _normalize_java_rel(raw_path: str, project_root: Path) -> str:
    cleaned = raw_path.strip().replace("\\", "/")
    root_posix = project_root.resolve().as_posix().rstrip("/") + "/"
    if cleaned.startswith(root_posix):
        return cleaned[len(root_posix):]
    marker = "src/main/java/"
    idx = cleaned.find(marker)
    return cleaned[idx:] if idx >= 0 else cleaned


def parse_javac_errors(log_text: str, project_root: Path) -> dict[str, list[str]]:
    """Group javac error diagnostics by project-relative Java file path."""
    by_file: dict[str, list[str]] = {}
    lines = log_text.splitlines()
    for idx, line in enumerate(lines):
        match = _JAVAC_ERROR_RE.match(line.strip())
        if not match:
            continue
        rel = _normalize_java_rel(match.group("file"), project_root)
        snippet = [f"line {match.group('line')}: {match.group('msg')}"]
        for offset in (1, 2):
            if idx + offset < len(lines):
                nxt = lines[idx + offset].rstrip()
                if nxt and not _JAVAC_ERROR_RE.match(nxt.strip()):
                    snippet.append(nxt)
        by_file.setdefault(rel, []).append(" | ".join(snippet))
    return by_file


def _failing_hooks(
    errors_by_file: Mapping[str, list[str]],
    compiled: CompiledModV2,
) -> dict[str, list[str]]:
    path_to_hook = {rel: hid for hid, rel in compiled.hook_files.items()}
    return {
        path_to_hook[rel]: msgs
        for rel, msgs in errors_by_file.items()
        if rel in path_to_hook
    }


def _repair_hook_batch(
    router: Any,
    spec: Mapping[str, Any],
    compiled: CompiledModV2,
    root: Path,
    hook_errors: Mapping[str, list[str]],
    *,
    attempt: int,
    role: str,
) -> list[str]:
    hooks_by_id = {h["id"]: h for h in spec["hooks"]}
    ordered = sorted(hook_errors.items())
    if len(ordered) == 1:
        hid, errs = ordered[0]
        author_single_hook(
            router, spec, hooks_by_id[hid], compiled, root,
            role=role, compiler_errors=errs, attempt=attempt,
        )
        return [hid]
    repaired: list[str] = []
    with ThreadPoolExecutor(max_workers=min(4, len(ordered))) as pool:
        futures = [
            (
                hid,
                pool.submit(
                    author_single_hook,
                    router,
                    spec,
                    hooks_by_id[hid],
                    compiled,
                    root,
                    role=role,
                    compiler_errors=errs,
                    attempt=attempt,
                ),
            )
            for hid, errs in ordered
        ]
        for hid, fut in futures:
            fut.result()
            repaired.append(hid)
    return repaired


def compile_and_repair_v2(
    router: Any,
    spec: Mapping[str, Any],
    compiled: CompiledModV2,
    project_root: str | Path,
    *,
    compile_fn: Callable[[Path], CompileResult],
    max_rounds: int = 3,
    role: str = "coder",
) -> RepairOutcome:
    """Compile the project and repair only failing hook files up to max_rounds."""
    root = Path(project_root).expanduser().resolve()
    repaired_all: list[str] = []
    rounds_used = 0
    last_errors: dict[str, list[str]] = {}
    last_log = ""

    for attempt in range(max_rounds + 1):
        check = compile_fn(root)
        last_log = check.log_text
        if check.passed:
            return RepairOutcome(
                passed=True,
                rounds_used=rounds_used,
                repaired_hooks=tuple(repaired_all),
                last_errors={},
                last_log=last_log,
            )
        last_errors = parse_javac_errors(check.log_text, root)
        hook_errors = _failing_hooks(last_errors, compiled)
        if not hook_errors or attempt >= max_rounds:
            break
        rounds_used += 1
        repaired_all.extend(
            _repair_hook_batch(
                router,
                spec,
                compiled,
                root,
                hook_errors,
                attempt=rounds_used,
                role=role,
            )
        )

    return RepairOutcome(
        passed=False,
        rounds_used=rounds_used,
        repaired_hooks=tuple(repaired_all),
        last_errors=last_errors,
        last_log=last_log,
    )
