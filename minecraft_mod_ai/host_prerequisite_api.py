"""Complete declaration evidence from materialized Java dependencies.

Source prefixes are not API contracts: an initializer can consume the entire
budget before a single usable method, or hide the fifth dependency entirely.
Tree-sitter removes implementation bodies rather than truncating declarations.
The project compiler remains the authority for type checking these APIs.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from .java_region_parser import _parse, _text
from .construction_type_contracts import class_simple_name

_TYPES = frozenset({
    "class_declaration", "interface_declaration", "enum_declaration",
    "record_declaration", "annotation_type_declaration",
})
_IDENTIFIER_OWNERS = frozenset({"net.minecraft.resources.Identifier",
                                "net.minecraft.resources.ResourceLocation", "net.minecraft.util.Identifier"})


def _modifier_flags(node):
    modifiers = next((child for child in node.named_children if child.type == "modifiers"), None)
    return {child.type for child in modifiers.children} if modifiers is not None else set()


def _is_private(node) -> bool:
    return "private" in _modifier_flags(node)


def _members(body):
    for child in body.named_children:
        if child.type == "enum_body_declarations":
            yield from child.named_children
        else:
            yield child


def _verified_typed_plan_dispatch_ids(raw, java_class):
    """Derive real action keys from a *materialized* typed-plan switch AST.

    Declared `invoke(String, Map)` alone does not certify any string action.
    Never manufacture an ID from the method that is trying to call it.
    """
    if b"MMM:TYPED_PLAN_OWNER" not in raw:
        return None
    if java_class.child_by_field_name("name") is None:
        return None
    if _text(raw, java_class.child_by_field_name("name")) != "AuthoredProgram":
        return None
    body = java_class.child_by_field_name("body")
    if body is None:
        return None
    methods = [
        n for n in body.named_children
        if n.type == "method_declaration"
        and n.child_by_field_name("name") is not None
        and _text(raw, n.child_by_field_name("name")) == "invoke"
    ]
    if len(methods) != 1:
        return None
    method = methods[0]
    params = method.child_by_field_name("parameters")
    implementation = method.child_by_field_name("body")
    if (params is None or implementation is None
            or not {"public", "static"} <= _modifier_flags(method)):
        return []
    parameters = [node for node in params.named_children
                  if node.type == "formal_parameter"]
    if len(parameters) != 2:
        return []
    selector = parameters[0].child_by_field_name("name")
    selector_type = parameters[0].child_by_field_name("type")
    if (selector is None or selector_type is None
            or _text(raw, selector_type) not in {"String", "java.lang.String"}):
        return []
    # The generated dispatcher uses one top-level switch on its actual
    # function argument. A nested switch over recipe names, or a switch
    # inside an unrelated lambda, is not another callable action.
    switches = []
    for child in implementation.named_children:
        if child.type not in {"switch_expression", "switch_statement"}:
            continue
        condition = child.child_by_field_name("condition")
        if condition is None:
            continue
        while condition.type == "parenthesized_expression":
            children = [node for node in condition.named_children
                        if node.type not in {"line_comment", "block_comment"}]
            if len(children) != 1:
                break
            condition = children[0]
        if condition.type == "identifier" and _text(raw, condition) == _text(raw, selector):
            switches.append(child)
    if len(switches) != 1:
        return []
    dispatch = switches[0].child_by_field_name("body")
    if dispatch is None:
        return []
    result = set()
    for group in dispatch.named_children:
        if group.type not in {"switch_block_statement_group", "switch_rule"}:
            continue
        for label in group.named_children:
            if label.type != "switch_label":
                continue
            for child in label.named_children:
                if child.type != "string_literal":
                    continue
                try:
                    literal = json.loads(_text(raw, child))
                except (ValueError, TypeError):
                    continue
                if isinstance(literal, str):
                    result.add(literal)
    return sorted(result)


def java_api_declarations(source: str, *, path: str) -> dict:
    raw, root = _parse(source)
    package = next((
        _text(raw, identifier)
        for child in root.named_children if child.type == "package_declaration"
        for identifier in child.named_children
        if identifier.type in {"identifier", "scoped_identifier"}
    ), "")
    imports = [_text(raw, child) for child in root.named_children
               if child.type == "import_declaration"]
    declarations = []
    # Only initializer calls on the actual platform Registry owner count.
    # A public static final object alone can be null, a key, or an unrelated
    # helper constant. Keep the field's declaration and registration receipt
    # without retaining arbitrary initializer bodies in the model context.
    registry_classes = {"net.minecraft.core.Registry", "net.minecraft.registry.Registry"}
    registry_receivers = set(registry_classes)
    if any("".join(statement.split()) == "import" + owner + ";"
           for statement in imports for owner in registry_classes):
        registry_receivers.add("Registry")
    imported = {statement.removeprefix("import ").removesuffix(";").strip().rsplit(".", 1)[-1]:
                statement.removeprefix("import ").removesuffix(";").strip() for statement in imports}

    def exact_id(value):
        if value is None or value.type not in {"method_invocation", "object_creation_expression"}:
            return None
        constructor = value.type == "object_creation_expression"
        target = value.child_by_field_name("type" if constructor else "object")
        if target is None:
            return None
        receiver = _text(raw, target)
        owner = imported.get(receiver, receiver)
        name = "<init>" if constructor else _text(raw, value.child_by_field_name("name"))
        args = value.child_by_field_name("arguments").named_children
        if owner == "net.minecraft.resources.ResourceKey" and name == "create" and len(args) == 2:
            return exact_id(args[1])
        if (owner not in _IDENTIFIER_OWNERS or name not in {"fromNamespaceAndPath", "<init>"}
                or len(args) != 2 or any(arg.type != "string_literal" for arg in args)):
            return None
        namespace, path = (_text(raw, arg)[1:-1] for arg in args)
        if re.fullmatch(r"[a-z0-9_.-]+:[a-z0-9_./-]+", namespace + ":" + path):
            return namespace + ":" + path
        return None

    def qualified_key(value, owner):
        direct = exact_id(value)
        if direct is not None:
            return {"id": direct}
        text = _text(raw, value)
        if value.type == "identifier":
            return {"ref": owner + "#" + text}
        if value.type != "field_access" or not re.fullmatch(r"[\w$]+(?:\.[\w$]+)+", text):
            return {}
        receiver, field = text.rsplit(".", 1)
        enclosing_type = imported.get(receiver, receiver if "." in receiver else package + "." + receiver)
        return {"ref": enclosing_type + "#" + field}

    def visit(node, parent_owner: str, *, public_parent=True, implicit_public=False):
        if _is_private(node):
            return
        name = node.child_by_field_name("name")
        body = node.child_by_field_name("body")
        if name is None or body is None:
            return
        owner = ".".join(part for part in (parent_owner, _text(raw, name)) if part)
        publicly_accessible = public_parent and (
            implicit_public or "public" in _modifier_flags(node))
        members = []
        empty_void_methods = []
        registered_fields = []
        registration_keys, identifier_fields = {}, {}
        for member in _members(body):
            if _is_private(member):
                continue
            if member.type in _TYPES:
                visit(member, owner, public_parent=publicly_accessible,
                      implicit_public=node.type in {"interface_declaration", "annotation_type_declaration"})
            elif member.type in {"method_declaration", "constructor_declaration",
                                 "compact_constructor_declaration", "annotation_type_element_declaration"}:
                implementation = member.child_by_field_name("body")
                end = implementation.start_byte if implementation else member.end_byte
                header = raw[member.start_byte:end].decode("utf-8").strip().rstrip(";")
                if member.type == "compact_constructor_declaration":
                    parameters = node.child_by_field_name("parameters")
                    header += _text(raw, parameters)
                signature = header + ";"
                members.append(signature)
                return_type = member.child_by_field_name("type")
                if (member.type == "method_declaration" and return_type is not None
                        and return_type.type == "void_type" and implementation is not None
                        and all(child.type in {"line_comment", "block_comment"}
                                for child in implementation.named_children)):
                    empty_void_methods.append(signature)
            elif member.type in {"field_declaration", "constant_declaration"}:
                field_type = member.child_by_field_name("type")
                if field_type is None:
                    continue
                prefix = raw[member.start_byte:field_type.end_byte].decode("utf-8")
                names = []
                for declarator in member.named_children:
                    if declarator.type != "variable_declarator":
                        continue
                    field_name = declarator.child_by_field_name("name")
                    if field_name is not None:
                        dimensions = declarator.child_by_field_name("dimensions")
                        names.append(_text(raw, field_name) + (
                            _text(raw, dimensions) if dimensions is not None else ""))
                        value = declarator.child_by_field_name("value")
                        field = _text(raw, field_name)
                        if {"public", "static", "final"} <= _modifier_flags(member):
                            identifier = exact_id(value)
                            if identifier is not None:
                                identifier_fields[field] = identifier
                        if value is not None and value.type == "method_invocation":
                            receiver = value.child_by_field_name("object")
                            method = value.child_by_field_name("name")
                            if (receiver is not None and method is not None
                                    and _text(raw, method) == "register"
                                    and _text(raw, receiver) in registry_receivers):
                                registered_fields.append(field)
                                args = value.child_by_field_name("arguments").named_children
                                if len(args) == 3:
                                    key = qualified_key(args[1], owner)
                                    if key:
                                        registration_keys[field] = key
                if names:
                    members.append(prefix + " " + ", ".join(names) + ";")
            elif member.type == "enum_constant":
                enum_name = member.child_by_field_name("name")
                if enum_name is not None:
                    members.append(_text(raw, enum_name))
        record = {
            "owner": owner,
            "declaration": raw[node.start_byte:body.start_byte].decode("utf-8").strip(),
            "members": members,
            "publicly_accessible": publicly_accessible,
            **({"empty_void_methods": empty_void_methods} if empty_void_methods else {}),
            **({"registered_fields": sorted(set(registered_fields))}
               if registered_fields else {}),
            **({"registration_keys": registration_keys} if registration_keys else {}),
            **({"identifier_fields": identifier_fields} if identifier_fields else {}),
        }
        verified_actions = _verified_typed_plan_dispatch_ids(raw, node)
        if verified_actions is not None:
            record["verified_dispatch_ids"] = verified_actions
        declarations.append(record)

    for child in root.named_children:
        if child.type in _TYPES:
            visit(child, package)
    return {
        "path": path, "authority": "materialized_prerequisite_declarations",
        "source_sha256": hashlib.sha256(raw).hexdigest(),
        "imports": imports, "types": declarations,
    }


def read_prerequisite_apis(context: dict, *, target_path: str, source_context=()) -> list[dict]:
    """Read all dependency APIs once, preserving overloads and generic types."""
    from .request_runtime_records import checked_prerequisite_source_path
    root = Path(context["project_root"]).resolve()
    rows, seen = [], set()
    for item in source_context:
        relative = item.get("path") if isinstance(item, dict) else None
        if not isinstance(relative, str) or not relative.endswith(".java"):
            continue
        portable, absolute = checked_prerequisite_source_path(root, relative)
        if portable == target_path.replace("\\", "/") or portable in seen:
            continue
        if not absolute.is_file():
            raise ValueError("CONSTRUCTION_PREREQUISITE_MISSING: " + portable)
        data = absolute.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if item.get("sha256") is not None and item["sha256"] != digest:
            raise ValueError("CONSTRUCTION_PREREQUISITE_HASH_MISMATCH: " + portable)
        seen.add(portable)
        rows.append(java_api_declarations(data.decode("utf-8"), path=portable))

    return rows



def inspected_prerequisite_symbols(declarations: list[dict]) -> dict:
    """Index callable Java declarations from already materialized prerequisites.

    The Minecraft classpath is indexed before generated dependencies exist.
    A generated entity/registry therefore remains invisible unless the host
    imports its *actual* declaration ABI. Names, signatures, and visibility
    are parsed from saved source, never inferred from a planner label.
    """
    import re

    primitive = {"void", "boolean", "byte", "short", "int", "long",
                 "float", "double", "char"}
    java_lang = {"String", "Object", "Class", "Boolean", "Integer", "Long",
                 "Double", "Float", "Byte", "Short", "Character", "Exception",
                 "RuntimeException", "Throwable"}
    all_types = {
        entry.get("owner")
        for page in declarations if isinstance(page, dict)
        for entry in page.get("types", ()) if isinstance(entry, dict)
    }
    symbols = {}

    def erase(value):
        depth, chars = 0, []
        for char in value:
            if char == "<":
                depth += 1
            elif char == ">":
                depth -= 1
            elif depth == 0:
                chars.append(char)
        return "".join(chars).strip().replace("...", "[]")

    def resolve(value, *, owner, aliases):
        plain = erase(str(value or ""))
        suffix = ""
        while plain.endswith("[]"):
            suffix = "[]" + suffix
            plain = plain[:-2].strip()
        if not plain:
            return None
        if plain in primitive:
            return plain + suffix
        if plain in aliases:
            return aliases[plain] + suffix
        if plain in java_lang:
            return "java.lang." + plain + suffix
        if "." in plain:
            return plain + suffix if plain.startswith(
                ("java.", "javax.", "net.", "org.", "com.", "dev.", "io.")
            ) or plain in all_types else None
        local = owner.rpartition(".")[0] + "." + plain
        return local + suffix if local in all_types else None

    for page in declarations:
        if not isinstance(page, dict):
            continue
        aliases = {}
        for statement in page.get("imports", ()):
            if not isinstance(statement, str):
                continue
            match = re.fullmatch(
                r"\s*import\s+((?:[A-Za-z_$][\w$]*\.)+[A-Za-z_$][\w$]*)\s*;\s*",
                statement,
            )
            if match:
                fqcn = match.group(1)
                aliases[fqcn.rpartition(".")[2]] = fqcn
        for declaration in page.get("types", ()):
            if not isinstance(declaration, dict):
                continue
            owner = declaration.get("owner")
            if not isinstance(owner, str) or owner not in all_types:
                continue
            class_header = str(declaration.get("declaration") or "")
            if declaration.get("publicly_accessible") is not True:
                # Legacy records may predate the visibility field. Requiring
                # an actual AST token prevents annotation strings from acting
                # as visibility, while fresh records retain outer-owner access.
                if "publicly_accessible" in declaration:
                    continue
                try:
                    _, class_tree = _parse(class_header + " {}")
                except (ValueError, TypeError):
                    continue
                classes = [item for item in class_tree.named_children if item.type in _TYPES]
                if len(classes) != 1 or "public" not in _modifier_flags(classes[0]):
                    continue
            parent = re.search(r"\bextends\s+([A-Za-z_$][\w$.<>]*)", class_header)
            superclass = (resolve(parent.group(1), owner=owner, aliases=aliases)
                          if parent else None)
            if owner in symbols:
                raise ValueError("CONSTRUCTION_PREREQUISITE_OWNER_COLLISION: " + owner)
            symbols[owner] = {
                "kind": "CLASS", "owner": owner, "name": class_simple_name(owner), "access": 1,
                "provenance": "materialized_prerequisite_declaration",
                "source_path": page.get("path"),
                "source_hash": page.get("source_sha256"),
                **({"superclass": superclass} if superclass else {}),
            }
            for header in declaration.get("members", ()):
                if not isinstance(header, str):
                    continue
                try:
                    raw, root = _parse("class MmmHeader {\n" + header + "\n}")
                except (ValueError, TypeError):
                    # Some legal signatures require source-level context
                    # (generic type variables, nested owners, etc.).
                    # Never invent a callable signature from a failed parse.
                    continue
                outer = next((node for node in root.named_children
                              if node.type == "class_declaration"), None)
                if outer is None:
                    continue
                members = outer.child_by_field_name("body")
                if members is None:
                    continue
                for member in members.named_children:
                    if member.type not in {"method_declaration", "field_declaration"}:
                        continue
                    flags = _modifier_flags(member)
                    if "public" not in flags:
                        continue
                    static = "static" in flags
                    access = 1 | (8 if static else 0)
                    type_node = member.child_by_field_name("type")
                    if type_node is None:
                        continue
                    dimensions = member.child_by_field_name("dimensions")
                    return_type = resolve(
                        _text(raw, type_node) + (_text(raw, dimensions) if dimensions is not None else ""),
                        owner=owner, aliases=aliases)
                    if return_type is None:
                        continue
                    if member.type == "field_declaration":
                        for child in member.named_children:
                            if child.type != "variable_declarator":
                                continue
                            field_name = child.child_by_field_name("name")
                            if field_name is None:
                                continue
                            name = _text(raw, field_name)
                            dimensions = child.child_by_field_name("dimensions")
                            field_type = return_type + (
                                "".join(_text(raw, dimensions).split()) if dimensions is not None else "")
                            key = "materialized:" + owner + "#" + name
                            if key in symbols:
                                raise ValueError("CONSTRUCTION_PREREQUISITE_MEMBER_COLLISION: " + key)
                            symbols[key] = {
                                "kind": "FIELD", "owner": owner, "name": name,
                                "return_type": field_type, "access": access,
                                "static": static,
                                "final": "final" in flags,
                                "registered": name in declaration.get("registered_fields", ()),
                                "provenance": "materialized_prerequisite_declaration",
                            }
                    else:
                        # Unknown checked exceptions must not leak into a rule
                        # whose callback contract does not declare them.
                        if re.search(r"\bthrows\b", header):
                            continue
                        name_node = member.child_by_field_name("name")
                        parameters_node = member.child_by_field_name("parameters")
                        if name_node is None or parameters_node is None:
                            continue
                        types = []
                        for param in parameters_node.named_children:
                            if param.type in {"line_comment", "block_comment", "receiver_parameter"}:
                                continue
                            if param.type != "formal_parameter":
                                types = []
                                break
                            param_type = param.child_by_field_name("type")
                            dimensions = param.child_by_field_name("dimensions")
                            resolved = (resolve(_text(raw, param_type) + (
                                                "".join(_text(raw, dimensions).split()) if dimensions is not None else ""),
                                                owner=owner, aliases=aliases)
                                        if param_type is not None else None)
                            if resolved is None:
                                types = []
                                break
                            types.append(resolved)
                        else:
                            name = _text(raw, name_node)
                            key = ("materialized:" + owner + "#" + name
                                   + "(" + ",".join(types) + ")")
                            if key in symbols:
                                raise ValueError("CONSTRUCTION_PREREQUISITE_MEMBER_COLLISION: " + key)
                            symbols[key] = {
                                "kind": "METHOD", "owner": owner, "name": name,
                                "return_type": return_type, "parameters": types,
                                "access": access, "static": static, "throws": [],
                                "provenance": "materialized_prerequisite_declaration",
                            }
    return symbols
