"""Verify the actual render dataflow for every host-bound named UI endpoint."""
from __future__ import annotations


def verify_named_ui_consumers(raw, root, reachable, endpoints, *, enclosing_class,
                              reaching_values, local_methods, reachable_nodes):
    from .java_region_parser import _name, _text
    import re
    imports = {}
    package = ""
    for node in root.named_children:
        if node.type == "import_declaration":
            match = re.fullmatch(r"import\s+([\w.$]+)\s*;", _text(raw, node).strip())
            if match:
                name = match.group(1)
                imports[name.rsplit(".", 1)[-1]] = name
        elif node.type == "package_declaration":
            package = _text(raw, node).removeprefix("package").strip().rstrip(";").strip()
    text_draws = {"text", "drawString", "drawText", "drawCenteredString", "centeredText", "drawTextWithShadow"}
    def reaches(node, endpoint, seen=frozenset()):
        if node is None or node.id in seen:
            return False
        seen = seen | {node.id}
        if node.type in {"identifier", "field_access"}:
            definitions = reaching_values(node)
            return bool(definitions) and all(reaches(item, endpoint, seen) for item in definitions)
        if node.type == "ternary_expression":
            condition = node.child_by_field_name("condition")
            literal = _text(raw, condition).strip("() \t\r\n") if condition else ""
            if literal == "false":
                return reaches(node.child_by_field_name("alternative"), endpoint, seen)
            if literal == "true":
                return reaches(node.child_by_field_name("consequence"), endpoint, seen)
            # Pending-state placeholder is allowed, but the actual data must
            # contribute to at least one reachable rendered value.
            return any(reaches(node.child_by_field_name(key), endpoint, seen)
                       for key in ("consequence", "alternative"))
        if node.type == "method_invocation":
            name = _name(node, raw)
            obj = node.child_by_field_name("object")
            receiver = _text(raw, obj) if obj is not None else None
            args = node.child_by_field_name("arguments")
            arguments = args.named_children if args is not None else ()
            if receiver == endpoint["owner"] and name == endpoint["getter"] and not arguments:
                return True
            called = local_methods(node, receiver, name, len(arguments))
            if called:
                returns = [value for method in called
                           for statement in reachable_nodes(method.child_by_field_name("body"))
                           if statement.type == "return_statement" for value in statement.named_children]
                return bool(returns) and all(reaches(value, endpoint, seen) for value in returns)
            if name in {"literal", "translatable", "of", "format", "valueOf", "toString",
                        "append", "concat", "get", "getAsString", "intValue", "longValue", "doubleValue",
                        "entrySet", "keySet", "values", "getKey", "getValue", "size", "length",
                        "isEmpty", "iterator", "next", "getFirst", "getLast"}:
                return reaches(obj, endpoint, seen) or any(reaches(item, endpoint, seen) for item in arguments)
            return False
        if node.type in {"binary_expression", "parenthesized_expression", "cast_expression", "argument_list"}:
            return any(reaches(child, endpoint, seen) for child in node.named_children)
        return False

    observed = set()
    for endpoint in endpoints:
        identity = (endpoint["recipient"], endpoint["route_id"], endpoint["state"])
        if identity in observed:
            raise ValueError("SOURCE_UI_DELIVERY_DUPLICATE_ENDPOINT")
        observed.add(identity)
        found = False
        for node in reachable:
            cls = enclosing_class(node)
            if cls is None or _name(cls, raw) != endpoint["class_name"]:
                continue
            name = _name(node, raw)
            arguments = node.child_by_field_name("arguments")
            args = arguments.named_children if arguments is not None else ()
            displayed = (args[1:2] if name in text_draws else args[:1] if name == "setMessage"
                         else args if name in {"fill", "blit", "blitSprite"} else ())
            if any(reaches(value, endpoint) for value in displayed):
                found = True
                break
        if not found:
            raise ValueError("SOURCE_UI_DELIVERY_RENDER_REQUIRED: " + endpoint["recipient"]
                             + ":" + endpoint["state"])
