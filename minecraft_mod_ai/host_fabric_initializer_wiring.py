"""Wire graph-proven generated Java into Fabric startup, never from prompt text.

A Java class compiling successfully does not cause Fabric to load it. Register
actual ModInitializer/ClientModInitializer owners in fabric.mod.json. For a
completed canonical registry leaf with a public static register() method, emit
a tiny independently compiled ModInitializer bootstrap calling that method.
This operation runs only after artifact materialization and graph validation.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from collections.abc import Sequence

from .host_prerequisite_api import java_api_declarations
from .project_write_lock import project_write_lock


_MAIN = "net.fabricmc.api.ModInitializer"
_CLIENT = "net.fabricmc.api.ClientModInitializer"
_REGISTRATION = re.compile(r"^\s*public\s+static\s+(?:synchronized\s+)?void\s+(register|initialize)\s*\(\s*\)\s*;\s*$")


def _requires_registry_startup(leaf):
    return isinstance(leaf, str) and (leaf.endswith("/registry")
                                      or leaf in {"minecraft/network_payload/registration",
                                                  "minecraft/component/type"})


def _registry_key_only_template(template_id: str) -> bool:
    """Recognize declared Fabric key-definition artifacts, not registry executors.

    An ID template publishes ResourceKey constants; loading that class is not
    the same as invoking the registry that publishes blocks/items. Only the
    graph-verified template identity may exempt the initialization contract.
    """
    parts = template_id.split("/")
    return (len(parts) == 3 and parts[0] == "fabric"
            and parts[2] in {"key", "key_identifier", "key_resource_location"})

_IDENTIFIER = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")


def _admitted_java(root: Path, relative: str):
    if (not isinstance(relative, str)
            or not relative.startswith(("src/main/java/", "src/client/java/"))
            or not relative.endswith(".java") or Path(relative).is_absolute()
            or ".." in Path(relative).parts):
        raise ValueError("FABRIC_INIT_JAVA_PATH_UNVERIFIED")
    path = root
    for part in Path(relative).parts:
        path /= part
        if path.is_symlink():
            raise ValueError("FABRIC_INIT_JAVA_SYMLINK")
    actual = path.resolve()
    if not actual.is_relative_to(root) or not actual.is_file():
        raise ValueError("FABRIC_INIT_JAVA_MISSING: " + relative)
    return actual


def _java_owner(path: Path, source: str, relative: str):
    api = java_api_declarations(source, path=relative)
    owners = [
        row for row in api["types"]
        if row["owner"].rsplit(".", 1)[-1] == path.stem
        and re.search(
            r"\b(?:public\s+)?(?:final\s+)?class\s+" + re.escape(path.stem) + r"\b",
            row["declaration"],
        )
    ]
    if len(owners) != 1:
        raise ValueError("FABRIC_INIT_COMPILED_OWNER_MISMATCH: " + relative)
    owner = owners[0]["owner"]
    source_path = (relative.removeprefix("src/main/java/")
                   if relative.startswith("src/main/java/")
                   else relative.removeprefix("src/client/java/"))
    expected_package = source_path.rsplit("/", 1)[0].replace("/", ".")
    if owner.rpartition(".")[0] != expected_package:
        raise ValueError("FABRIC_INIT_OWNER_PACKAGE_MISMATCH: " + relative)
    return owner, owners[0]


def _entrypoint_kind(source: str, declaration: str) -> str | None:
    # Resolve only Fabric's real loader interfaces, with an explicit import
    # or fully qualified name, not an unrelated custom ModInitializer class.
    for field, short, qualified in (
        ("client", "ClientModInitializer", _CLIENT),
        ("main", "ModInitializer", _MAIN),
    ):
        if not re.search(r"\b" + short + r"\b", declaration):
            continue
        if (qualified in declaration or
                re.search(r"(?m)^\s*import\s+" + re.escape(qualified) + r"\s*;", source)):
            return field
    return None



def _has_loader_registry_method(source: str, owner: str, kind: str) -> bool:
    """Check a concrete public loader ABI on the exact top-level owner.

    The already materialized registry may implement Fabric's instance entry
    point directly. Requiring a second static entry point would either reject
    valid source or register the same content twice.
    """
    from .java_region_parser import _parse, _name, _modifiers, _text
    raw, root = _parse(source)
    if root.has_error:
        return False
    expected = "onInitializeClient" if kind == "client" else "onInitialize"
    name = owner.rsplit(".", 1)[-1]
    for cls in root.named_children:
        if cls.type != "class_declaration" or _name(cls, raw) != name:
            continue
        modifiers = _modifiers(cls, raw)
        if "public" not in modifiers or "abstract" in modifiers:
            return False
        body = cls.child_by_field_name("body")
        if body is None:
            return False
        constructors = [member for member in body.named_children
                        if member.type == "constructor_declaration"]
        if constructors and not any(
            "public" in _modifiers(member, raw)
            and not member.child_by_field_name("parameters").named_children
            for member in constructors
        ):
            return False
        for member in body.named_children:
            if member.type != "method_declaration" or _name(member, raw) != expected:
                continue
            flags = _modifiers(member, raw)
            params = member.child_by_field_name("parameters")
            result = member.child_by_field_name("type")
            if ("public" in flags and "static" not in flags
                    and params is not None and not params.named_children
                    and result is not None and _text(raw, result) == "void"
                    and member.child_by_field_name("body") is not None):
                return True
    return False


def _already_called_by_loader(root: Path, entrypoints: dict, kind: str,
                              owner: str, method: str) -> bool:
    """Check loader-registered startup bodies for an exact static call.

    This avoids duplicating ModBlocks.initialize() or another user-owned
    registration already called by the canonical ModInitializer. No textual
    occurrence in a comment, string, unrelated method, or wrong package counts.
    """
    from .java_region_parser import _parse, _text

    entries = entrypoints.get(kind, [])
    if not isinstance(entries, list):
        raise ValueError("FABRIC_INIT_ENTRYPOINT_KIND_INVALID: " + kind)
    for item in entries:
        entry = item.get("value") if isinstance(item, dict) else item
        if not isinstance(entry, str) or not entry:
            continue
        package, dot, class_name = entry.rpartition(".")
        if not dot or not all(_IDENTIFIER.fullmatch(part) for part in entry.split(".")):
            continue
        root_dir = "src/client/java" if kind == "client" else "src/main/java"
        relative = root_dir + "/" + entry.replace(".", "/") + ".java"
        source_path = root / relative
        if not source_path.is_file():
            continue
        source_path = _admitted_java(root, relative)
        source = source_path.read_text(encoding="utf-8")
        imported = (
            re.search(
                r"(?m)^\s*import\s+" + re.escape(owner) + r"\s*;",
                source,
            ) is not None
        )
        simple = owner.rsplit(".", 1)[-1]
        can_use_short_name = imported or owner.rpartition(".")[0] == package
        raw, tree = _parse(source)

        from .java_region_parser import _name, _modifiers

        def exact_call(node):
            if node.type != "method_invocation":
                return False
            method_node = node.child_by_field_name("name")
            receiver_node = node.child_by_field_name("object")
            args = node.child_by_field_name("arguments")
            if method_node is None or receiver_node is None or args is None or args.named_children:
                return False
            actual_owner = _text(raw, receiver_node)
            return (_text(raw, method_node) == method
                    and (actual_owner == owner or
                         (can_use_short_name and actual_owner == simple)))

        def nested_call(node):
            return exact_call(node) or any(nested_call(child) for child in node.named_children)

        for node in tree.named_children:
            if node.type != "class_declaration" or _name(node, raw) != class_name:
                continue
            body = node.child_by_field_name("body")
            if body is None:
                continue
            for member in body.named_children:
                if member.type != "method_declaration":
                    continue
                params = member.child_by_field_name("parameters")
                method_body = member.child_by_field_name("body")
                if (method_body is None or params is None or params.named_children
                        or "static" in _modifiers(member, raw)
                        or _name(member, raw) != (
                            "onInitializeClient" if kind == "client" else "onInitialize"
                        )):
                    continue
                direct = 0
                uncertain = False
                for statement in method_body.named_children:
                    if statement.type in {"return_statement", "throw_statement"}:
                        break
                    if statement.type == "if_statement":
                        condition = statement.child_by_field_name("condition")
                        if condition is not None and _text(raw, condition).strip("() \t\r\n") == "false":
                            alternative = statement.child_by_field_name("alternative")
                            if alternative is None:
                                continue
                    if (statement.type == "expression_statement"
                            and len(statement.named_children) == 1
                            and exact_call(statement.named_children[0])):
                        direct += 1
                    elif nested_call(statement):
                        uncertain = True
                if uncertain or direct > 1:
                    # An uncertain existing occurrence cannot authorize a
                    # second registration. Keep the source for explicit
                    # repair rather than guessing whether the call runs.
                    raise ValueError("FABRIC_INIT_REGISTRATION_CONTROL_FLOW_UNRESOLVED: " + owner)
                if direct == 1:
                    return True
    return False


def wire_completed_fabric_java(
    project_root: str | Path,
    approved: Sequence[tuple[str, str] | tuple[str, str, str]],
) -> dict:
    """Add verified startup obligations; cannot silently rewrite user classes.

    approved=(materialized relative Java path, canonical leaf, template id)\n    tuples; legacy two-field tuples are also supported. The
    caller must pass only successfully published and validated graph jobs.
    Empty/missing scaffold is not claimed as verified startup.
    """
    root = Path(project_root).resolve()
    meta = root / "src/main/resources/fabric.mod.json"
    if not approved or not meta.is_file():
        return {"status": "NOT_APPLICABLE", "wired": []}
    with project_write_lock(root):
        if meta.is_symlink():
            raise ValueError("FABRIC_INIT_METADATA_SYMLINK")
        from .artifact_materializer import _resolve_path
        _resolve_path(meta, root)
        original_metadata = meta.read_bytes()
        data = json.loads(original_metadata.decode("utf-8"))
        entrypoints = data.get("entrypoints")
        if not isinstance(entrypoints, dict):
            raise ValueError("FABRIC_INIT_METADATA_ENTRYPOINTS_INVALID")
        mutations: list[tuple[str, str, str | None]] = []
        registry_entrypoints = set()
        for record in sorted(set(approved)):
            if len(record) == 2:
                relative, leaf = record
                template_id = ""
            elif len(record) == 3:
                relative, leaf, template_id = record
            else:
                raise ValueError("FABRIC_INIT_APPROVAL_INVALID")
            source_path = _admitted_java(root, relative)
            source = source_path.read_text(encoding="utf-8")
            try:
                owner, declaration = _java_owner(source_path, source, relative)
            except ValueError:
                # Java enum/record/interface artifacts are valid graph outputs
                # but cannot implement a public class loader initializer.
                # Registry leaf owners, however, MUST publish a callable ABI.
                if _requires_registry_startup(leaf):
                    raise
                continue
            kind = _entrypoint_kind(source, declaration["declaration"])
            is_registry = (_requires_registry_startup(leaf)
                           and not _registry_key_only_template(template_id))
            expected_kind = ("client" if relative.startswith("src/client/java/") else "main")
            # A client loader entrypoint may be in the main source set on
            # unsplit Fabric targets. A dedicated-server entrypoint must
            # never originate in the client-only source set.
            if kind == "main" and expected_kind == "client":
                raise ValueError("FABRIC_INIT_ENTRYPOINT_SOURCE_SIDE_MISMATCH: " + owner)
            if kind and is_registry:
                if not _has_loader_registry_method(source, owner, kind):
                    raise ValueError("FABRIC_INIT_REGISTRY_ENTRYPOINT_MISSING: " + owner)
                registry_entrypoints.add((kind, owner))
                mutations.append((kind, owner, None))
                # Fabric invokes this method directly. Never create another
                # bootstrap for a static helper in the same registry.
                continue
            if kind:
                mutations.append((kind, owner, None))
            if is_registry:
                methods = [
                    _REGISTRATION.fullmatch(method)
                    for method in declaration["members"]
                ]
                static_initializers = [match.group(1) for match in methods if match]
                if not static_initializers:
                    raise ValueError("FABRIC_INIT_REGISTRY_ENTRYPOINT_MISSING: " + owner)
                # Prefer the explicit registration method when both a loader
                # initialize method and a registry factory are declared.
                method_name = ("register" if "register" in static_initializers
                               else "initialize")
                package = owner.rpartition(".")[0]
                bootstrap_kind = (
                    "client" if relative.startswith("src/client/java/") else "main"
                )
                if _already_called_by_loader(
                    root, entrypoints, bootstrap_kind, owner, method_name,
                ):
                    continue
                if not all(_IDENTIFIER.fullmatch(part) for part in package.split(".")):
                    raise ValueError("FABRIC_INIT_REGISTRY_PACKAGE_INVALID")
                bootstrap = "MmmRegistryBootstrap" + hashlib.sha256(
                    owner.encode("utf-8")).hexdigest()[:16]
                bootstrap_owner = package + "." + bootstrap
                client_source = relative.startswith("src/client/java/")
                source_root = "src/client/java" if client_source else "src/main/java"
                bootstrap_kind = "client" if client_source else "main"
                interface = _CLIENT if client_source else _MAIN
                method = "onInitializeClient" if client_source else "onInitialize"
                bootstrap_source = (
                    "package " + package + ";\n\n"
                    "public final class " + bootstrap
                    + " implements " + interface + " {\n"
                    "    @Override public void " + method + "() {\n"
                    "        " + owner + "." + method_name + "();\n"
                    "    }\n}\n"
                )
                bootstrap_path = root / source_root / Path(*package.split(".")) / (bootstrap + ".java")
                if bootstrap_path.is_symlink():
                    raise ValueError("FABRIC_INIT_BOOTSTRAP_SYMLINK")
                if bootstrap_path.exists() and bootstrap_path.read_text(encoding="utf-8") != bootstrap_source:
                    raise ValueError("FABRIC_INIT_BOOTSTRAP_CONFLICT: " + bootstrap_owner)
                registry_entrypoints.add((bootstrap_kind, bootstrap_owner))
                mutations.append((bootstrap_kind, bootstrap_owner, bootstrap_source))
        new_sources = {}
        for kind, owner, source in mutations:
            collection = entrypoints.setdefault(kind, [])
            if not isinstance(collection, list):
                raise ValueError("FABRIC_INIT_ENTRYPOINT_KIND_INVALID: " + kind)
            existing = {
                str(row.get("value")) if isinstance(row, dict) else str(row)
                for row in collection
            }
            if source is not None:
                package = owner.rpartition(".")[0]
                filename = owner.rsplit(".", 1)[-1] + ".java"
                target = root / ("src/client/java" if kind == "client"
                                 else "src/main/java") / Path(*package.split(".")) / filename
                _resolve_path(target, root)
                if target.exists():
                    if not target.is_file() or target.read_text(encoding="utf-8") != source:
                        raise ValueError("FABRIC_INIT_BOOTSTRAP_CONFLICT: " + owner)
                else:
                    previous = new_sources.setdefault(target, source)
                    if previous != source:
                        raise ValueError("FABRIC_INIT_BOOTSTRAP_CONFLICT: " + owner)
            if owner not in existing:
                if (kind, owner) in registry_entrypoints:
                    # Keep the template's canonical main entrypoint first,
                    # then initialize registries before generated gameplay
                    # listeners. This also holds across separate graph shards.
                    position = 1 if collection else 0
                    while (position < len(collection)
                           and ("MmmRegistryBootstrap" in str(collection[position])
                                or (kind, collection[position].get("value")
                                    if isinstance(collection[position], dict)
                                    else collection[position]) in registry_entrypoints)):
                        position += 1
                    collection.insert(position, owner)
                else:
                    collection.append(owner)
        # Validate and prepare the entire update before touching either
        # Java or metadata. If publication fails after an atomic rename,
        # roll back every staged path, including the manifest itself.
        _publish_startup_transaction(
            meta, original_metadata, new_sources,
            (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        )
        return {"status": "PASS", "wired": [
            {"entrypoint": kind, "owner": owner} for kind, owner, _ in mutations
        ]}


def _publish_startup_transaction(meta, original_metadata, new_sources, updated_metadata):
    from .artifact_materializer import _publish_bytes
    from uuid import uuid4

    staged = [(path, source.encode("utf-8")) for path, source in new_sources.items()]
    original_mode = meta.stat().st_mode & 0o777
    try:
        for path, data in staged:
            _publish_bytes(path, data)
        if updated_metadata != original_metadata:
            _publish_bytes(meta, updated_metadata)
    except BaseException as error:
        failures = []
        # Restore the manifest first so it cannot reference a removed source.
        try:
            if meta.is_symlink() or not meta.is_file():
                raise ValueError("metadata owner missing or redirected")
            if meta.read_bytes() != original_metadata:
                if meta.read_bytes() != updated_metadata:
                    raise ValueError("unexpected metadata contents")
                temporary = meta.with_name(f".{meta.name}.{uuid4().hex}.rollback")
                try:
                    temporary.write_bytes(original_metadata)
                    temporary.chmod(original_mode)
                    temporary.replace(meta)
                finally:
                    temporary.unlink(missing_ok=True)
            if meta.read_bytes() != original_metadata:
                raise ValueError("metadata rollback differs")
        except BaseException as exc:
            failures.append((str(meta), str(exc)))
        for path, data in reversed(staged):
            try:
                if path.exists() or path.is_symlink():
                    if path.is_symlink() or not path.is_file() or path.read_bytes() != data:
                        raise ValueError("unexpected bootstrap contents")
                    path.unlink()
                if path.exists() or path.is_symlink():
                    raise ValueError("bootstrap rollback differs")
            except BaseException as exc:
                failures.append((str(path), str(exc)))
        if failures:
            raise ValueError("FABRIC_INIT_ROLLBACK_UNCERTAIN: " + repr(failures)) from error
        raise
