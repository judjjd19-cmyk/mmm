"""Conservative generic evidence from inspected signatures, never model claims."""
from __future__ import annotations
import re


def parse_type(value):
    if not isinstance(value, str):
        return None
    tokens = re.findall(r"[\w.$]+|\[\]|[<>,?]", value)
    if re.sub(r"\s+", "", value) != "".join(tokens):
        return None
    pos = 0
    def read():
        nonlocal pos
        if pos >= len(tokens):
            raise ValueError
        name = tokens[pos]
        pos += 1
        args = []
        if name == "?":
            if pos < len(tokens) and tokens[pos] in {"extends", "super"}:
                name += tokens[pos]
                pos += 1
                args.append(read())
            return name, tuple(args)
        if not re.fullmatch(r"[\w.$]+", name):
            raise ValueError
        if pos < len(tokens) and tokens[pos] == "<":
            pos += 1
            while True:
                args.append(read())
                if pos >= len(tokens):
                    raise ValueError
                separator = tokens[pos]
                pos += 1
                if separator == ">":
                    break
                if separator != ",":
                    raise ValueError
        while pos < len(tokens) and tokens[pos] == "[]":
            name += "[]"
            pos += 1
        return name, tuple(args)
    try:
        result = read()
        return result if pos == len(tokens) else None
    except (ValueError, RecursionError):
        return None


def substitute(value, bindings):
    if value is None:
        return None
    name, args = value
    if name in bindings and not args:
        return bindings[name]
    return name, tuple(substitute(arg, bindings) for arg in args)


def formals(row):
    return [v.split()[0] for v in row.get("type_parameters", ()) if isinstance(v, str) and v.split()]


def project(graph, actual, owner, seen=frozenset()):
    if actual is None or actual in seen:
        return None
    name, args = actual
    if name == owner:
        return actual
    row = graph.symbols.get(name, {})
    variables = formals(row)
    bindings = dict(zip(variables, args)) if len(variables) == len(args) else {}
    parents = [row.get("generic_superclass") or row.get("superclass"),
               *(row.get("generic_interfaces") or row.get("interfaces", ()))]
    for parent in parents:
        if parent:
            found = project(graph, substitute(parse_type(parent), bindings), owner, seen | {actual})
            if found is not None:
                return found
    return None


def node_type(graph, ref, seen=frozenset()):
    if ref in seen or ref not in graph.nodes:
        return None
    node = graph.nodes[ref]
    op, attrs, refs = node["op"], node["attributes"], node["input_refs"]
    fallback = parse_type(node["typed_result"])
    seen = seen | {ref}
    if op == "parameter":
        for param in graph.declaration.get("parameters", ()):
            if isinstance(param, dict) and param.get("name") == attrs["name"]:
                return parse_type(param.get("generic_type") or param["type"]) or fallback
    if op == "local":
        # Infer only immutable locals. Mutable/reassigned values have no
        # stronger generic evidence than their declared erased type.
        matches = [v for v in graph.nodes.values() if v["op"] == "declare"
                   and v["attributes"].get("name") == attrs["name"]
                   and v["attributes"].get("final") and len(v["input_refs"]) == 1]
        if len(matches) == 1:
            return node_type(graph, matches[0]["input_refs"][0], seen) or fallback
    if op in {"field", "call"}:
        row = graph.symbols.get(attrs["symbol_ref"], {})
        bindings = {}
        if not row.get("static") and refs:
            actual = project(graph, node_type(graph, refs[0], seen), row["owner"])
            if actual is not None:
                bindings = dict(zip(formals(graph.symbols.get(row["owner"], {})), actual[1]))
        # Method variables shadow class variables; do not invent their values.
        bindings = {k: v for k, v in bindings.items() if k not in formals(row)}
        return substitute(parse_type(row.get("generic_return_type")), bindings) or fallback
    if op == "ternary" and len(refs) == 3:
        a, b = node_type(graph, refs[1], seen), node_type(graph, refs[2], seen)
        if a == b:
            return a or fallback
    return fallback


def concrete(graph, value):
    if value is None:
        return None
    name, args = value
    if name == "?extends" and len(args) == 1:
        return concrete(graph, args[0])
    if name.startswith("?"):
        return None
    if name in graph.known_types:
        return name
    return None


def iterable_element_type(graph, ref):
    actual = project(graph, node_type(graph, ref), "java.lang.Iterable")
    if actual is not None and len(actual[1]) == 1:
        return concrete(graph, actual[1][0]) or "java.lang.Object"
    return "java.lang.Object"


def validate_receiver_arguments(graph, node, row):
    refs = node["input_refs"]
    if row.get("static") or not refs:
        return
    actual = project(graph, node_type(graph, refs[0]), row["owner"])
    if actual is None:
        return
    bindings = dict(zip(formals(graph.symbols.get(row["owner"], {})), actual[1]))
    bindings = {k: v for k, v in bindings.items() if k not in formals(row)}
    if not bindings:
        return
    for ref, formal in zip(refs[1:], row.get("generic_parameters", ())):
        parsed = parse_type(formal)
        if not parsed or parsed[0] not in bindings or parsed[1]:
            continue
        bound = bindings[parsed[0]]
        if bound[0] == "?super" and len(bound[1]) == 1:
            bound = bound[1][0]
        elif bound[0].startswith("?"):
            if graph.nodes[ref]["op"] == "literal" and graph.nodes[ref]["attributes"].get("value") is None:
                continue
            raise ValueError("CONSTRUCTION_GENERIC_CAPTURE_WRITE")
        required = concrete(graph, bound)
        given = concrete(graph, node_type(graph, ref)) or graph.types[ref]
        if required and not graph.assignable(given, required):
            raise ValueError("CONSTRUCTION_GENERIC_ARGUMENT_TYPE: " + given + " -> " + required)
