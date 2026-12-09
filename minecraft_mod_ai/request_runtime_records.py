"""Pure runtime-record views and materialized source context, without model dependencies."""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path, PurePosixPath, PureWindowsPath

TYPED_UI_OWNER = "__typed_ui__"


def feature_module_id(feature_id: str) -> str:
    return "feature_" + re.sub(r"[^a-z0-9_]", "_", feature_id.casefold())


def _runtime_records(sections):
    for section in ("behavior_contract", "algorithm", "failure_and_limits", "state_model", "integration"):
        value = (sections or {}).get(section, {})
        specification = value.get("specification", {}) if isinstance(value, Mapping) else {}
        if not isinstance(specification, Mapping):
            continue
        for concern, rows in specification.items():
            if not isinstance(rows, list) or concern == "inapplicable_concerns":
                continue
            if section == "state_model" and concern not in {"transitions", "updates"}:
                continue
            if section == "integration" and concern != "entry_points":
                continue
            for index, row in enumerate(rows):
                if isinstance(row, Mapping):
                    yield f"{section}.{concern}[{index}]", deepcopy(dict(row))


    from .source_ui_actions import is_native_interaction
    interactions = (sections or {}).get("resources_and_ui", {}).get("specification", {}).get("interactions", ())
    for index, row in enumerate(interactions):
        if is_native_interaction(row):
            yield f"resources_and_ui.interactions[{index}]", deepcopy(dict(row))


def ensure_native_interaction_owners(plan):
    """Migrate exact source-owned native worksheet records into old ledgers."""
    from dataclasses import replace
    scope = plan.request_scope
    ids = {r["requirement_id"] for r in scope.get("requirements", ())}
    existing = plan.content_design.get("_request_runtime_owners")
    if existing is None:
        return plan
    owners = deepcopy(existing)
    by_ref = {ref: owner for owner in owners for ref in owner.get("worksheet_record_refs", ())}
    changed = False
    for ref, record in _runtime_records(plan.structured_sections):
        if not ref.startswith("resources_and_ui.interactions["):
            continue
        parent = record["source_requirement_id"]
        if parent not in ids:
            raise ValueError("NATIVE_INTERACTION_REQUIREMENT_UNKNOWN: " + ref)
        if ref in by_ref:
            if by_ref[ref]["feature_id"] != parent:
                raise ValueError("NATIVE_INTERACTION_OWNER_DRIFT: " + ref)
            continue
        owner = next((r for r in owners if r["feature_id"] == parent), None)
        if owner is None:
            owner = {"feature_id": parent, "owner_module": feature_module_id(parent),
                     "worksheet_record_refs": []}
            owners.append(owner)
        owner["worksheet_record_refs"].append(ref)
        changed = True
    if not changed:
        return plan
    owned_record_refs(plan.structured_sections, owners, include_typed_ui=True)
    return replace(plan, content_design={**plan.content_design, "_request_runtime_owners": owners})


def owned_record_refs(sections, owners, *, include_typed_ui=False):
    known = dict(_runtime_records(sections))
    result, seen = set(), set()
    for owner in owners:
        for ref in owner.get("worksheet_record_refs", ()):
            if ref not in known:
                raise ValueError("RUNTIME_OWNER_RECORD_UNKNOWN: " + ref)
            if ref in seen:
                raise ValueError("RUNTIME_OWNER_RECORD_DUPLICATE: " + ref)
            seen.add(ref)
            if include_typed_ui or owner["feature_id"] != TYPED_UI_OWNER:
                result.add(ref)
    return result


def runtime_sections(sections, owners, *, for_ui=False):
    """Project only the records implemented by this Typed dispatcher."""
    moved = owned_record_refs(sections, owners, include_typed_ui=True)
    ui = {ref for owner in owners if owner["feature_id"] == TYPED_UI_OWNER
          for ref in owner["worksheet_record_refs"]}
    removed = (set(dict(_runtime_records(sections))) - ui
               if for_ui and owners else moved)
    result = deepcopy(dict(sections or {}))
    for section, value in result.items():
        spec = value.get("specification", {})
        for concern, rows in list(spec.items()):
            if concern == "inapplicable_concerns" or not isinstance(rows, list):
                continue
            spec[concern] = [row for index, row in enumerate(rows)
                             if f"{section}.{concern}[{index}]" not in removed]
    return result


def owner_records(sections, owners, feature_id):
    records = dict(_runtime_records(sections))
    return [{"record_ref": ref, "record": records[ref],
             **({"ui_action": owner["ui_action"]} if owner.get("ui_action") else {})}
            for owner in owners if owner["feature_id"] == feature_id
            for ref in owner["worksheet_record_refs"]]


def ui_record_action_guards(sections, owners):
    """Retain exact action identity after callback-owned rows are projected out."""
    assigned = {ref: owner["ui_action"] for owner in owners
                if owner["feature_id"] == TYPED_UI_OWNER
                for ref in owner["worksheet_record_refs"]}
    projected = {}
    indices = {}
    for ref, _record in _runtime_records(sections):
        if ref not in assigned:
            continue
        concern = ref.split("[", 1)[0]
        index = indices.get(concern, 0)
        projected[f"{concern}[{index}]"] = assigned[ref]
        indices[concern] = index + 1
    return projected


def checked_prerequisite_source_path(project_root, relative):
    """Resolve a portable source path without allowing lexical or symlink aliases."""
    if not isinstance(relative, str):
        raise ValueError("RUNTIME_OWNER_SOURCE_PATH_INVALID")
    # Windows separators can arrive doubled in persisted portable paths.
    # Canonicalize them before de-duplication, but still reject traversal,
    # absolute paths, empty POSIX segments and symlink aliases below.
    portable = re.sub(r"\\+", "/", relative)
    segments = PurePosixPath(portable).parts
    if (not portable or "\x00" in portable
            or PureWindowsPath(relative).is_absolute() or PureWindowsPath(relative).drive
            or PurePosixPath(portable).is_absolute()
            or any(segment in {"", ".", ".."} for segment in portable.split("/"))
            or tuple(segments[:3]) not in (("src", "main", "java"), ("src", "client", "java"))
            or len(segments) < 5 or not portable.endswith(".java")):
        raise ValueError("RUNTIME_OWNER_SOURCE_PATH_INVALID")
    root = Path(project_root).resolve()
    path = root
    for segment in segments:
        path = path / segment
        if path.is_symlink():
            raise ValueError("RUNTIME_OWNER_SOURCE_PATH_INVALID: symlink " + portable)
    if not path.resolve().is_relative_to(root):
        raise ValueError("RUNTIME_OWNER_SOURCE_PATH_INVALID")
    return portable, path


def generated_owner_source_context(project_root, spec, *, required_paths=()):
    """Read only materialized approved sources; required graph edges never vanish."""
    root = Path(project_root).resolve()
    bindings = spec.get("bindings", {})
    optional_paths = json.loads(bindings.get("content_dependency_paths_json", "[]"))
    source_required = json.loads(bindings.get("required_content_source_paths_json", "[]"))
    if not isinstance(source_required, list) or any(
        not isinstance(path, str) for path in source_required
    ):
        raise ValueError("RUNTIME_OWNER_REQUIRED_SOURCE_LIST_INVALID")
    if not isinstance(optional_paths, list) or any(not isinstance(item, str) for item in optional_paths):
        raise ValueError("RUNTIME_OWNER_SOURCE_PATH_LIST_INVALID")
    if not isinstance(required_paths, (tuple, list)) or any(not isinstance(item, str) for item in required_paths):
        raise ValueError("RUNTIME_OWNER_REQUIRED_SOURCE_LIST_INVALID")
    required = {checked_prerequisite_source_path(root, path)[0]
                for path in (*source_required, *required_paths)}
    target = spec.get("target_path")
    target_portable = (checked_prerequisite_source_path(root, target)[0]
                       if isinstance(target, str) and target else None)
    from .artifact_java_dependencies import assert_source_visible, source_visible
    side = spec.get("side")
    if target_portable is not None and target_portable in required:
        raise ValueError("RUNTIME_OWNER_SOURCE_SELF_DEPENDENCY")
    if side:
        for path in sorted(required):
            assert_source_visible(side, path, consumer=target_portable or side)
    readable = []
    seen = set()
    for relative in (*optional_paths, *source_required, *required_paths):
        portable, path = checked_prerequisite_source_path(root, relative)
        if (portable in seen or portable == target_portable
                or (side and not source_visible(side, portable))):
            continue
        seen.add(portable)
        if not path.is_file() or path.stat().st_size > 512 * 1024:
            if portable in required:
                if not path.exists():
                    from .generation_source_recovery import SourceDependencyFailure
                    raise SourceDependencyFailure(
                        "ARTIFACT_REQUIRED_JAVA_SOURCE_NOT_MATERIALIZED", path=portable)
                raise ValueError("ARTIFACT_REQUIRED_JAVA_SOURCE_NOT_MATERIALIZED: " + relative)
            continue  # Only explicitly optional sources may be omitted.
        readable.append((portable, path))
    result = []
    per_file = max(1, 9000 // max(1, len(readable)))
    for relative, path in readable:
        raw = path.read_bytes()
        source = raw.decode("utf-8")
        # Exact declarations include methods below a long implementation body;
        # an arbitrary prefix alone would still force the coder to guess APIs.
        declarations = "\n".join(match.group(0) for match in re.finditer(
            r"\b(?:public|protected)\s+[^{};]+[;{]", source))
        declarations = declarations[:min(1800, per_file // 2)]
        excerpt = source[:min(2500, per_file - len(declarations))]
        result.append({"path": relative, "sha256": hashlib.sha256(raw).hexdigest(),
                       "source": excerpt, "public_declarations": declarations,
                       "truncated": len(excerpt) < len(source),
                       "authority": "materialized_prerequisite_source"})
    return result


def verified_graph_java_source_paths(job, *, context, port_registry, project_root):
    """Consume exact admitted producer ports instead of trusting model-supplied paths.

    The registry of typed ports comes from completed ArtifactJobs. A producer
    must have actually published a code fragment identical to its materialized
    source; mere presence of a filename does not satisfy the dependency.
    """
    from .artifact_ports import PortKind

    mapping = context.get("_artifact_java_source_ports") or {}
    declared = tuple(name for name in job.requires if name in mapping)
    if job.canonical_leaf == "minecraft/entity/registry" and not declared:
        raise ValueError("ARTIFACT_ENTITY_TYPE_SOURCE_DEPENDENCY_MISSING: " + job.job_id)
    root = Path(project_root).resolve()
    paths = []
    for name in declared:
        port = port_registry.get(name) if port_registry is not None else None
        if port is None or port.port_kind is not PortKind.GENERIC or port.target_type != "code_fragment":
            raise ValueError("ARTIFACT_REQUIRED_SOURCE_PORT_MISSING: " + name)
        try:
            source = json.loads(port.value)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError("ARTIFACT_REQUIRED_SOURCE_PORT_INVALID: " + name) from exc
        if not isinstance(source, str) or not source.strip():
            raise ValueError("ARTIFACT_REQUIRED_SOURCE_PORT_INVALID: " + name)
        relative = mapping[name]
        try:
            portable, resolved = checked_prerequisite_source_path(root, relative)
        except ValueError as exc:
            raise ValueError("ARTIFACT_REQUIRED_SOURCE_PATH_INVALID: " + name) from exc
        if not resolved.is_file():
            from .generation_source_recovery import SourceDependencyFailure
            raise SourceDependencyFailure("ARTIFACT_REQUIRED_SOURCE_NOT_MATERIALIZED", path=portable)
        # Exact source bytes, including line endings, are part of the port ABI.
        if resolved.read_bytes() != source.encode("utf-8"):
            raise ValueError("ARTIFACT_REQUIRED_SOURCE_CONTENT_MISMATCH: " + name)
        paths.append(portable)
    return tuple(dict.fromkeys(paths))
