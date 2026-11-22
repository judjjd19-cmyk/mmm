"""Verify exact compiled resource references without inventing replacement art.

A successful javac/Gradle ZIP is not evidence that an item/block model can be
rendered. For local namespace references, the referenced JSON/PNG must exist
in the *same* JAR. Other namespaces are external dependencies, not silently
replaced by generated placeholders.
"""
from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

_SAFE_RESOURCE = re.compile(r"^[a-z0-9_./-]+$")
_SAFE_NAMESPACE = re.compile(r"^[a-z0-9_.-]+$")


def _local_file(reference: object, mod_id: str, kind: str) -> str | None:
    if not isinstance(reference, str) or ":" not in reference:
        return None
    namespace, path = reference.split(":", 1)
    if namespace != mod_id:
        return None
    relative = PurePosixPath(path)
    if (not _SAFE_NAMESPACE.fullmatch(namespace)
            or not _SAFE_RESOURCE.fullmatch(path)
            or relative.is_absolute()
            or ".." in relative.parts
            or not relative.parts):
        return "invalid_resource_reference:" + reference
    suffix = ".png" if kind == "texture" else ".json"
    folder = "textures" if kind == "texture" else "models"
    return f"assets/{namespace}/{folder}/{relative.as_posix()}{suffix}"


def missing_compiled_resource_references(
    jar_path: str | Path, *, mod_id: str,
) -> tuple[str, ...]:
    """Inspect custom item/block texture + item model references in one JAR.

    Return actionable, deduplicated missing/malformed resource paths.
    A Minecraft/other-namespace resource is not claimed as locally present.
    """
    missing: set[str] = set()
    with ZipFile(jar_path) as archive:
        names = {name for name in archive.namelist() if not name.endswith("/")}
        model_root = f"assets/{mod_id}/models/"
        item_root = f"assets/{mod_id}/items/"
        for name in sorted(names):
            if not (
                name.startswith(model_root)
                or name.startswith(item_root)
                or name.startswith(f"assets/{mod_id}/blockstates/")
            ) or not name.endswith(".json"):
                continue
            try:
                document = json.loads(archive.read(name))
            except (ValueError, UnicodeError):
                missing.add("invalid_json:" + name)
                continue
            if not isinstance(document, dict):
                missing.add("invalid_json:" + name)
                continue
            if name.startswith(model_root):
                textures = document.get("textures", {})
                if not isinstance(textures, dict):
                    missing.add("invalid_model_textures:" + name)
                    continue
                for reference in textures.values():
                    if isinstance(reference, str) and reference.startswith("#"):
                        continue
                    path = _local_file(reference, mod_id, "texture")
                    if path is not None and path not in names:
                        missing.add(path)
            elif name.startswith(item_root):
                model = document.get("model")
                if not isinstance(model, dict):
                    missing.add("invalid_client_item_model:" + name)
                    continue
                reference = model.get("model")
                path = _local_file(reference, mod_id, "model")
                if path is not None and path not in names:
                    missing.add(path)
            else:
                # A blockstate may describe a single variant, many variants or
                # multipart cases. Check every model binding regardless of nest.
                stack: list[object] = [document]
                while stack:
                    node = stack.pop()
                    if isinstance(node, dict):
                        for key, value in node.items():
                            if key == "model":
                                path = _local_file(value, mod_id, "model")
                                if path is not None and path not in names:
                                    missing.add(path)
                            else:
                                stack.append(value)
                    elif isinstance(node, list):
                        stack.extend(node)
    return tuple(sorted(missing))
