"""Check compiled class closure against real Fabric entrypoints and approved owners.

This is a cheap packaging check, not semantic or runtime certification.
"""
from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from zipfile import ZipFile


def source_ui_requires_feature_closure(manifest):
    typed = manifest.get("typed_program") or {}
    return "ui.invoke_source_action" in (typed.get("capabilities") or ())


def required_authored_classes(manifest, *, final=False, project_root=None):
    """Use declared source paths, never prompt keywords or guessed class names."""
    typed = manifest.get("typed_program") or {}
    paths = list((typed.get("dry_compile") or {}).get("paths") or ())
    for unit in manifest.get("request_feature_units") or ():
        path = unit["path"]
        if (final or source_ui_requires_feature_closure(manifest)
                or (project_root is not None and (Path(project_root) / path).is_file())):
            paths.append(path)
    classes = set()
    for path in paths:
        if not isinstance(path, str):
            raise ValueError("COMPILED_SOURCE_PATH_INVALID")
        prefix = next((p for p in ("src/main/java/", "src/client/java/")
                       if path.startswith(p)), None)
        if prefix is None or not path.endswith(".java") or ".." in Path(path).parts or "\\" in path:
            raise ValueError("COMPILED_SOURCE_PATH_INVALID: " + path)
        classes.add(path[len(prefix):-5] + ".class")
    return classes


def missing_compiled_fabric_classes(archive: ZipFile, *, final=False, project_root=None):
    names = set(archive.namelist())
    metadata = json.loads(archive.read("fabric.mod.json"))
    expected = set()
    for entries in metadata.get("entrypoints", {}).values():
        for entry in entries:
            if isinstance(entry, Mapping):
                if entry.get("adapter", "default") != "default":
                    continue
                entry = entry.get("value")
            if not isinstance(entry, str) or not entry:
                raise ValueError("COMPILED_ENTRYPOINT_INVALID")
            expected.add(entry.split("::", 1)[0].replace(".", "/") + ".class")
    # Use the existing hash-checked proposal reader, not a second ad hoc parser.
    index = "META-INF/mmm-complete-proposal.json"
    if index in names:
        from .proposal_store import load_sharded_complete_proposal_from_zip
        proposal = load_sharded_complete_proposal_from_zip(archive, index)
        manifest = proposal.game_design.get("_authored_execution_manifest") or {}
        expected.update(required_authored_classes(
            manifest, final=final, project_root=project_root))
    return tuple(sorted(expected - names))
