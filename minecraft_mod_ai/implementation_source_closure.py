"""Hash real transitive installed Python sources behind production stages.

A checkpoint's generator identity must cover helpers invoked by a stage, not
just the few module files listed as direct stage owners. Imports in function
bodies also count. This source inspection is independent of Git, model prompts,
and CI and is recomputed from current on-disk bytes on every fingerprint call.

Local dependency paths are AST-resolved and cached by *content digest*, so
changing an import graph invalidates that graph in a long-lived process too.
Dynamic loaders still require an explicit owning module in the stage seed set.
"""
from __future__ import annotations

import ast
import hashlib
from functools import lru_cache
from pathlib import Path
from typing import Iterable


_ROOT = Path(__file__).resolve().parent


def _installed_module_path(module_parts: tuple[str, ...]) -> Path | None:
    if not module_parts or any(
        not token.isidentifier() or token.startswith("__")
        for token in module_parts
    ):
        return None
    root = _ROOT.joinpath(*module_parts)
    candidate = root.with_suffix(".py")
    if candidate.is_file():
        return candidate.resolve()
    candidate = root / "__init__.py"
    if candidate.is_file():
        return candidate.resolve()
    return None


@lru_cache(maxsize=4096)
def _direct_import_paths(source_path: str, source_sha256: str) -> tuple[str, ...]:
    path = Path(source_path)
    actual = hashlib.sha256(path.read_bytes()).hexdigest()
    if actual != source_sha256:
        raise ValueError(
            "IMPLEMENTATION_SOURCE_CHANGED_DURING_FINGERPRINT: " + source_path
        )
    raw = path.read_bytes()
    tree = ast.parse(raw, filename=source_path)
    relative = path.relative_to(_ROOT).with_suffix("").parts
    package = relative[:-1]
    owned: set[str] = set()

    def include(parts: tuple[str, ...]) -> None:
        found = _installed_module_path(parts)
        if found is not None:
            owned.add(str(found))

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for imported in node.names:
                name = imported.name
                if not name.startswith("minecraft_mod_ai."):
                    continue
                parts = tuple(name.split("."))[1:]
                # Importing a.b.c also executes installed package __init__ files.
                for count in range(1, len(parts) + 1):
                    include(parts[:count])
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                if node.level > len(package) + 1:
                    raise ValueError(
                        "IMPLEMENTATION_SOURCE_RELATIVE_IMPORT_OUTSIDE_PACKAGE: "
                        + source_path
                    )
                base = package[:len(package) + 1 - node.level]
                if node.module:
                    base += tuple(node.module.split("."))
            elif node.module and node.module.startswith("minecraft_mod_ai."):
                base = tuple(node.module.split("."))[1:]
            elif node.module == "minecraft_mod_ai":
                base = ()
            else:
                continue
            for count in range(1, len(base) + 1):
                include(base[:count])
            for alias in node.names:
                if alias.name != "*":
                    include((*base, alias.name))
    return tuple(sorted(owned))


def fingerprint_installed_source_closure(
    seeds: Iterable[Path], *, namespace: str,
) -> str:
    """Return an exact hash for all statically reachable local Python code.

    A missing seed or unreadable source fails closed. Non-Python explicit
    resources remain owned by the caller's separate asset/config hash gate.
    """
    if not isinstance(namespace, str) or not namespace.strip():
        raise ValueError("IMPLEMENTATION_SOURCE_NAMESPACE_REQUIRED")
    digest = hashlib.sha256(
        b"mmm/installed-implementation-source-closure-v1\0"
        + namespace.encode("utf-8") + b"\0"
    )
    pending: list[Path] = []
    for raw in seeds:
        p = Path(raw).resolve()
        if p.suffix == ".py":
            pending.append(p)
    visited: dict[Path, str] = {}
    while pending:
        path = pending.pop()
        if path in visited:
            continue
        if not path.is_relative_to(_ROOT):
            # Explicit seed owners outside this installed Python package
            # belong to their own direct digest gate; never descend into
            # unrelated system/site-packages.
            continue
        contents = path.read_bytes()
        file_hash = hashlib.sha256(contents).hexdigest()
        visited[path] = file_hash
        pending.extend(
            Path(source) for source in
            _direct_import_paths(str(path), file_hash)
            if Path(source) not in visited
        )
    if not visited:
        raise ValueError("IMPLEMENTATION_SOURCE_CLOSURE_EMPTY")
    for path, value in sorted(visited.items(), key=lambda pair: pair[0].as_posix()):
        digest.update(path.relative_to(_ROOT).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(bytes.fromhex(value))
    return "sha256:" + digest.hexdigest()
