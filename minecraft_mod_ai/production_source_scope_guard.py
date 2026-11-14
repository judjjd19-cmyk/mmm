"""Prevent costly Minecraft generation after a Python closure-scope regression.

The host must validate its own authoring source *before* loading any planning
model. compileall/py_compile do not diagnose reads of a closure parameter
shadowed by a later local assignment (UnboundLocalError).
"""
from __future__ import annotations

import ast
from pathlib import Path

_CRITICAL_MODULES = (
    "api.py", "artifact_graph_executor.py", "artifact_job_checkpoint.py",
    "canonical_generators.py", "complete_orchestrator.py",
    "complete_orchestrator_services.py", "construction_generation.py",
    "construction_journal.py", "execution_feedback_replan_contract.py",
    "integrity_dispatcher.py", "parallel_model_tasks.py",
    "runtime_gameplay_feedback.py",
)
_SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
_COMP_NODES = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def _arguments(args: ast.arguments) -> set[str]:
    return {arg.arg for arg in (
        *args.posonlyargs, *args.args, *args.kwonlyargs,
        *((args.vararg,) if args.vararg else ()),
        *((args.kwarg,) if args.kwarg else ()),
    )}


def _own_names(node: ast.FunctionDef | ast.AsyncFunctionDef):
    """Read/write coordinates in just this function, excluding child scopes."""
    reads: dict[str, list[ast.Name]] = {}
    writes: dict[str, list[ast.Name]] = {}
    declarations: set[str] = set()
    stack = list(reversed(node.body))
    while stack:
        child = stack.pop()
        if isinstance(child, (ast.Global, ast.Nonlocal)):
            declarations.update(child.names)
            continue
        if isinstance(child, (*_SCOPE_NODES, *_COMP_NODES)):
            continue
        if isinstance(child, ast.Name):
            if isinstance(child.ctx, ast.Load):
                reads.setdefault(child.id, []).append(child)
            elif isinstance(child.ctx, (ast.Store, ast.Del)):
                writes.setdefault(child.id, []).append(child)
        stack.extend(reversed(list(ast.iter_child_nodes(child))))
    return reads, writes, declarations


def find_nested_shadow_reads(source: str, *, filename: str = "<source>") -> list[str]:
    """Catch a closure load preceding an assignment that makes it local.

    This deliberately recognizes only the high-confidence lexical pattern:
    the same name already belongs to an enclosing function, is loaded in a
    child before any child-local assignment, and is neither a child argument
    nor explicitly global/nonlocal. No model-supplied text is evaluated.
    """
    tree = ast.parse(source, filename=filename)
    findings: set[str] = set()

    def walk(node: ast.AST, outer: frozenset[str]) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = _arguments(node.args)
            reads, writes, declarations = _own_names(node)
            for name in writes.keys() & outer - args - declarations:
                first_read = min(
                    ((n.lineno, n.col_offset) for n in reads.get(name, ())),
                    default=None,
                )
                first_write = min((n.lineno, n.col_offset) for n in writes[name])
                if first_read is not None and first_read < first_write:
                    findings.add(
                        f"{filename}:{first_read[0]}: "
                        f"NESTED_LOCAL_SHADOW_READ {node.name}.{name}"
                    )
            expanded = frozenset(outer | args | writes.keys())
            for child in node.body:
                if isinstance(child, _SCOPE_NODES):
                    walk(child, expanded)
                else:
                    # Find functions nested in if/try/with/for, too.
                    for part in ast.walk(child):
                        if part is not child and isinstance(part, _SCOPE_NODES):
                            walk(part, expanded)
            return
        if isinstance(node, ast.ClassDef):
            # Class attributes are not lexical locals of its methods.
            for child in node.body:
                walk(child, outer)
            return
        if isinstance(node, ast.Lambda):
            return
        for child in ast.iter_child_nodes(node):
            walk(child, outer)

    walk(tree, frozenset())
    return sorted(findings)


def assert_critical_production_sources_safe(
    package_dir: str | Path | None = None,
) -> None:
    """Refuse expensive production if an authoring module has broken Python."""
    root = (Path(package_dir) if package_dir is not None
            else Path(__file__).resolve().parent)
    failures: list[str] = []
    for name in _CRITICAL_MODULES:
        path = root / name
        try:
            source = path.read_text(encoding="utf-8")
            failures.extend(find_nested_shadow_reads(source, filename=name))
        except (OSError, UnicodeError, SyntaxError) as exc:
            failures.append(f"{name}: {type(exc).__name__}: {exc}")
    if failures:
        raise RuntimeError(
            "PRODUCTION_SOURCE_PREFLIGHT_FAILED: " + "; ".join(failures[:16])
        )


__all__ = ["find_nested_shadow_reads", "assert_critical_production_sources_safe"]
