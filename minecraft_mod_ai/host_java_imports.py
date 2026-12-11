"""Host-owned Java import resolution against inspected Fabric classpath symbols.

Use the installed tree-sitter-java parser for type references and the existing
FileAPIEvidence accessibility index. Never ask the coder to emit imports or
pick an arbitrary collision winner. The project compiler remains authoritative.
"""
from __future__ import annotations

import re

from .construction_file_api_evidence import FileAPIEvidence
from .java_region_parser import _parse, _text
from .java_operation_ir import parameter_types


# Unqualified JDK names that javac resolves from java.lang automatically.
_JAVA_LANG = frozenset({
    "Object", "String", "StringBuilder", "StringBuffer", "Class",
    "Enum", "Record", "Exception", "RuntimeException", "Error",
    "IllegalArgumentException", "IllegalStateException", "Override",
    "SuppressWarnings", "Deprecated", "FunctionalInterface", "Integer",
    "Long", "Boolean", "Double", "Float", "Short", "Byte", "Character",
    "Void", "Math", "System", "Iterable", "Comparable", "Number",
    "Thread", "Throwable", "AutoCloseable",
})
# These are known Java SE types; javac validates their presence and signatures.
_JDK_IMPORTS = {
    name: "java.util." + name
    for name in (
        "List", "ArrayList", "Map", "HashMap", "LinkedHashMap", "Set",
        "HashSet", "LinkedHashSet", "Collection", "Collections", "Objects",
        "Optional", "UUID", "Iterator", "Comparator", "Arrays", "Deque",
        "ArrayDeque", "Queue", "PriorityQueue", "TreeMap", "TreeSet",
        "Random", "Spliterator", "EnumMap", "EnumSet", "LinkedList",
    )
}


def _type_mentions(source: str, static_uses=None) -> set[str]:
    raw, tree = _parse(source)
    own_types: set[str] = set()
    references: set[str] = set()
    value_names: set[str] = set()
    type_parameters: set[str] = set()
    owner_references: set[str] = set()
    member_uses = {}

    def visit(node):
        if node.type in {"variable_declarator", "formal_parameter",
                         "spread_parameter", "catch_formal_parameter",
                         "enhanced_for_statement", "resource",
                         "type_pattern", "record_pattern", "lambda_expression",
                         "inferred_parameters"}:
            # Conservative shadowing: a declared value must never be used
            # as evidence about a static type owner, even across scopes.
            declared = node.child_by_field_name("name")
            if declared is not None:
                value_names.add(_text(raw, declared))
            if node.type in {"inferred_parameters", "spread_parameter",
                             "type_pattern", "record_pattern"}:
                value_names.update(_text(raw, child) for child in node.named_children
                                   if child.type == "identifier")
            if node.type == "lambda_expression":
                params = node.child_by_field_name("parameters")
                if params is not None and params.type == "identifier":
                    value_names.add(_text(raw, params))
        if node.type == "type_parameter" and node.named_children:
            type_parameters.add(_text(raw, node.named_children[0]))
        if node.type in {"class_declaration", "interface_declaration",
                         "enum_declaration", "record_declaration",
                         "annotation_type_declaration"}:
            own = node.child_by_field_name("name")
            if own is not None:
                own_types.add(_text(raw, own))
        if node.type == "type_identifier":
            # Import the root type only: EntityType.Builder needs EntityType,
            # not an unrelated inspected class also named Builder.
            spelling = _text(raw, node)
            parent = node.parent
            if parent is not None and parent.type in {
                "scoped_type_identifier", "scoped_identifier",
            }:
                qualified = _text(raw, parent)
                root_name = qualified.split(".", 1)[0]
                if root_name != spelling or root_name[:1].islower():
                    spelling = ""
            if spelling:
                references.add(spelling)
        if node.type == "method_reference":
            # Method references such as Registry::register also contain an
            # unqualified type owner, even when no Java type declaration does.
            qualifier = next((child for child in node.named_children
                              if child.type in {"identifier", "type_identifier",
                                                "scoped_identifier", "scoped_type_identifier"}), None)
            if qualifier is not None:
                simple = _text(raw, qualifier).split(".", 1)[0]
                if simple[:1].isupper():
                    owner_references.add(simple)
        if node.type in {"method_invocation", "field_access"}:
            # A static API invocation (Registry.register, EntityType.Builder)
            # may never occur in a declared Java type position.
            obj = node.child_by_field_name("object")
            if obj is not None and obj.type == "identifier":
                spelling = _text(raw, obj)
                if spelling[:1].isupper():
                    owner_references.add(spelling)
                    if node.type == "method_invocation":
                        name = node.child_by_field_name("name")
                        args = node.child_by_field_name("arguments")
                        if name is not None and args is not None:
                            arity = sum(child.type not in {"line_comment", "block_comment"}
                                        for child in args.named_children)
                            member_uses.setdefault(spelling, set()).add(
                                ("METHOD", _text(raw, name), arity))
                    else:
                        name = node.child_by_field_name("field")
                        if name is not None:
                            member_uses.setdefault(spelling, set()).add(
                                ("FIELD", _text(raw, name), None))
        for child in node.named_children:
            visit(child)

    visit(tree)
    shadowed = value_names | own_types | type_parameters
    if static_uses is not None:
        static_uses.update({name: uses for name, uses in member_uses.items()
                            if name not in shadowed})
    return (references | (owner_references - value_names)) - own_types - type_parameters


def _owners_satisfying_static_uses(index, candidates, uses):
    """Eliminate owners lacking directly referenced accessible static members.

    No package preference or guessed API. A unique survivor still undergoes
    javac overload/type checking; genuinely ambiguous references remain errors.
    """
    if not uses:
        return candidates
    survivors = []
    for owner in candidates:
        members = [row for _, row in index._member_options(owner)
                   if int(row.get("access") or 0) & 8 or row.get("static") is True]

        def matches(use, row):
            kind, name, arity = use
            if row.get("kind") != kind or row.get("name") != name:
                return False
            if kind == "FIELD":
                return True
            count = len(parameter_types(row))
            varargs = row.get("varargs") or int(row.get("access") or 0) & 0x80
            return arity == count or (varargs and arity >= count - 1)

        if all(any(matches(use, row) for row in members) for use in uses):
            survivors.append(owner)
    return survivors


def host_add_verified_imports(source: str, *, symbols: dict,
                              owner: str, target_path: str) -> str:
    """Add only unique and accessible type owners to a host-assembled file.

    Any ambiguous simple name is a hard error, not a guess. Unknown names are
    left for javac's concrete error (e.g. same-package sibling declarations).
    """
    if re.search(r"(?m)^\s*import\s", source):
        raise ValueError("JAVA_HOST_IMPORTS_MUST_BE_HOST_OWNED")
    package_match = re.match(r"\s*package\s+([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*)\s*;", source)
    if not package_match:
        raise ValueError("JAVA_HOST_IMPORTS_PACKAGE_REQUIRED")
    package = package_match.group(1)
    index = FileAPIEvidence(symbols, target_path=target_path, owner=owner)
    imports: set[str] = set()
    static_uses = {}
    for simple in sorted(_type_mentions(source, static_uses)):
        if simple in _JAVA_LANG:
            continue
        candidates = sorted(set(name for name in index.simple.get(simple, ())
                                if index._accessible(name)))
        # Types in this package or nested inside this owner need no imports.
        if package + "." + simple in candidates or owner + "." + simple in candidates:
            continue
        if len(candidates) > 1:
            supported = _owners_satisfying_static_uses(
                index, candidates, static_uses.get(simple, ()))
            if len(supported) != 1:
                raise ValueError("JAVA_HOST_IMPORT_AMBIGUOUS: " + simple + ": " +
                                 ", ".join(supported or candidates))
            candidates = supported
        if len(candidates) == 1:
            # Java packages are NOT hierarchical visibility scopes:
            # example.generated.Widget is NOT in package example.
            if candidates[0].rpartition(".")[0] != package:
                imports.add(candidates[0])
        elif simple in _JDK_IMPORTS:
            imports.add(_JDK_IMPORTS[simple])
    if not imports:
        return source
    header = "\n".join("import " + item + ";" for item in sorted(imports))
    return source[:package_match.end()] + "\n\n" + header + source[package_match.end():]
