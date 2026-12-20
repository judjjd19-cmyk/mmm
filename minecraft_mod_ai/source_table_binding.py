"""Lower a split, typed lookup table onto its one declared cache and reader.

The compiler owns the join. A worksheet can declare the rows in one span
and consume a second registry in another. Neither initializer may replace
the other or mutate the upstream immutable snapshot.
"""
from __future__ import annotations

import re

from .java_region_parser import _parse, _text

_ROW_TYPES = {
    f"java.util.Map<java.lang.String,java.util.Map<java.lang.String,java.lang.{kind}>>":
        f"java.util.Map<java.lang.String,java.lang.{kind}>"
    for kind in ("Integer", "Long", "Double", "Boolean", "Float")
}
_TEXT = "java.util.Map<java.lang.String,java.util.Map<java.lang.String,java.lang.String>>"
_MAP = "java.util.LinkedHashMap"


def install_owner_context(frame, owner_parts):
    if owner_parts.get("host_table_binding"):
        frame["host_table_binding"] = owner_parts["host_table_binding"]
    frame["host_source_owner_fields"] = [
        child["name"] for child in owner_parts["fields"] if child.get("static")]
    frame["host_completed_owner_fields"] = [
        child["source"] for child in owner_parts["fields"] if "source" in child]
    frame["host_completed_owner_auxiliaries"] = [
        child["source"] for child in owner_parts["methods"]
        if child.get("host_source_auxiliary") and not child.get("host_source_sync_callback")
        and "source" in child]


def _cache_field(parts, table_type):
    fields = [f for f in parts["fields"] if f.get("host_source_auxiliary")
              and f.get("static") and not f.get("final")
              and f["type"].replace(" ", "") == table_type]
    if len(fields) != 1 or not re.search(r"\b(?:cache|registry|lookup table)\b", fields[0].get("purpose", ""), re.IGNORECASE):
        return None
    return fields[0]


def bind_table_fields(parts, atoms, inputs):
    """Resolve only an unambiguous same-ABI auxiliary cache and one incoming edge."""
    targets = [a for a in atoms if inputs.get(a["atomic_ref"])]
    if len(targets) != 1 or len(atoms) < 2:
        return parts
    ref = targets[0]["atomic_ref"]
    readers = inputs[ref]
    if len(readers) != 1:
        return parts
    table_type = readers[0]["java_type"].replace(" ", "")
    if table_type not in _ROW_TYPES:
        return parts
    field = _cache_field(parts, table_type)
    if field is None:
        return parts
    name = field["name"]
    text = name + "_text"
    if any(f["name"] == text for f in parts["fields"]):
        return parts
    # A single layout is shared by every span from this owner. Only add a
    # parallel text column when the contract actually requests text keys.
    needs_text = re.search(r"\b(?:[a-z_]+_key|locali[sz]ation|translation keys?)\b",
                           str(targets[0]["record"].get("purpose", "")), re.IGNORECASE)
    layout = {"field": name, "text": text if needs_text else None, "consumer": ref,
              "table_type": table_type, "row_type": _ROW_TYPES[table_type]}
    fields = list(parts["fields"])
    if needs_text:
        fields.append({**field, "name": text, "type": _TEXT, "final": True,
                       "purpose": "Text columns of " + name + " by row and key",
                       "initialization": "empty_mutable_collection"})
    return {**parts, "fields": fields, "host_table_binding": layout}


def _join(target, source):
    # Row copies also detach nested unmodifiable maps. The upstream registry
    # is authoritative on key conflicts; local-only columns survive.
    return f"""for (var __mmmEntry : {source}.entrySet()) {{
    var __mmmMerged = new java.util.LinkedHashMap<>({target}.getOrDefault(
        __mmmEntry.getKey(), java.util.Map.of()));
    __mmmMerged.putAll(__mmmEntry.getValue());
    {target}.put(__mmmEntry.getKey(), __mmmMerged);
}}"""


def _publish(target, source):
    # An authored initializer may be immutable. Preserve its rows, then
    # take a mutable copy before the first update, including on replay.
    return (f"{target} = {target} == null ? new java.util.LinkedHashMap<>()"
            f" : new java.util.LinkedHashMap<>({target});\n" + _join(target, source))


def _direct_snapshot(statements, table_type, table, source, read):
    # A verified map reader always returns a non-null snapshot. Drop only
    # an unreachable null fallback on that exact, immediately bound local.
    # It can otherwise contain untypeable invented default records.
    if len(statements) == 3:
        first, branch, _ = statements
        if (first.type == "local_variable_declaration" and branch.type == "if_statement"
                and branch.child_by_field_name("alternative") is None
                and re.sub(r"\s+", "", read(first)) == table_type + table + "=" + source + ";"
                and re.sub(r"\s+", "", read(branch.child_by_field_name("condition"))) == "(" + table + "==null)"):
            return True
    return False


def _row_names(statements, table, read):
    # Infer row depth from the actual insertion edge. Decoder output can
    # repeat the outer generic type for every row local.
    children = set()
    for node in statements[:-1]:
        op = _expression(node)
        if (op.type == "method_invocation" and read(op.child_by_field_name("object")) == table
                and read(op.child_by_field_name("name")) == "put"):
            args = op.child_by_field_name("arguments").named_children
            if len(args) == 2 and args[1].type == "identifier":
                children.add(read(args[1]))
    return children


def _bind_snapshot(output, first, read, table, source):
    # Bind the existing table at construction, not as a detached local
    # putAll side effect. Keep all later defaults and transformations.
    if first.type != "local_variable_declaration":
        return False
    init = first.child_by_field_name("declarator")
    if init is None or read(init.child_by_field_name("name")) != table:
        return False
    value = read(init.child_by_field_name("value"))
    if re.sub(r"\s+", "", value) != "new" + _MAP + "<>()":
        return False
    output[0] = output[0].replace(value, f"new {_MAP}<>({source})", 1)
    # A plain copy immediately after the allocation is now redundant.
    copy = f"{table}.putAll({source});"
    if len(output) > 1 and re.sub(r"\s+", "", output[1]) in {
            copy, f"if({source}!=null){{{copy}}}", f"if({source}!=null){copy}"}:
        del output[1]
    return True


def _map_declaration(op, read, owner, layout):
    variables = [v for v in op.named_children if v.type == "variable_declarator"]
    if len(variables) != 1:
        return None
    var = variables[0]
    name = read(var.child_by_field_name("name"))
    if name in {owner, layout["field"], layout["text"]} or name.startswith("__mmm"):
        return None
    typ = read(op.child_by_field_name("type")).replace(" ", "")
    init = re.sub(r"\s+", "", read(var.child_by_field_name("value")))
    if init != "new" + _MAP + "<>()" or typ not in {layout["row_type"], layout["table_type"]}:
        return name, None
    return name, typ


def _bind_text_columns(node, op, read, table, rows, edits, owner, layout):
    if op.type != "method_invocation" or read(op.child_by_field_name("name")) != "put":
        return
    receiver = read(op.child_by_field_name("object"))
    args = op.child_by_field_name("arguments").named_children
    if len(args) != 2 or args[0].type != "string_literal":
        return
    key, value = map(read, args)
    if receiver in rows and args[1].type == "string_literal" and layout["text"]:
        rows[receiver].append((key, value))
        edits[node] = ""
    if receiver == table and rows.get(value):
        edits[node] = read(node) + "".join(
            f"\n{owner}.{layout['text']}.computeIfAbsent({key}, "
            f"__k -> new {_MAP}<>()).put({column}, {literal});"
            for column, literal in rows[value])
        rows[value].clear()


def _build_rows(statements, table, read, owner, layout):
    table_type, row_type = layout["table_type"], layout["row_type"]
    children = _row_names(statements, table, read)
    rows, edits = {}, {}
    declared = False
    for node in statements[:-1]:
        op = _expression(node)
        if op.type == "local_variable_declaration":
            variable = _map_declaration(op, read, owner, layout)
            if variable is None:
                return None
            name, typ = variable
            if typ and name in children:
                rows[name] = []
                if typ == table_type:
                    edits[node] = read(node).replace(read(op.child_by_field_name("type")), row_type, 1)
            if typ == table_type and name == table:
                declared = True
            continue
        _bind_text_columns(node, op, read, table, rows, edits, owner, layout)
    if not declared or any(rows.values()):
        return None

    # Preserve the authored local computation, including defaults and guards.
    # Only bind bodies that actually publish the declared table.
    return [edits.get(node, read(node)) for node in statements[:-1]]


def _published_variable(last, read, layout, target):
    if (last.type != "assignment_expression" or read(last.child_by_field_name("operator")) != "="
            or read(last.child_by_field_name("left")) not in {layout["field"], target}
            or last.child_by_field_name("right").type != "identifier"):
        return None
    return read(last.child_by_field_name("right"))


def _expression(node):
    if node.type == "expression_statement" and len(node.named_children) == 1:
        return node.named_children[0]
    return node


def _read_table_method(body):
    raw, root = _parse("class Table { void fill() {\n" + body + "\n} }")
    method = root.named_children[0].child_by_field_name("body").named_children[0]
    statements = method.child_by_field_name("body").named_children

    def read(node):
        return _text(raw, node) if node is not None else ""

    return statements, read


def lower_table_body(body, frame):
    layout = frame.get("host_table_binding")
    if not layout or frame.get("host_source_storage") or frame.get("host_source_sync_callback"):
        return body
    table_type = layout["table_type"]
    owner = frame["host_source_producer_owner"]
    target = owner + "." + layout["field"]
    statements, read = _read_table_method(body)
    if not statements:
        return body
    table = _published_variable(_expression(statements[-1]), read, layout, target)
    if not table:
        return body
    bindings = frame.get("host_source_input_bindings", ())
    incoming = frame["host_single_source_record"] == layout["consumer"]
    if incoming and (len(bindings) != 1 or bindings[0]["java_type"].replace(" ", "") != table_type):
        return body
    source = bindings[0]["name"] if incoming else None
    if source and _direct_snapshot(statements, table_type, table, source, read):
        return _publish(target, source)
    output = _build_rows(statements, table, read, owner, layout)
    if output is None:
        return body
    if source and not _bind_snapshot(output, statements[0], read, table, source):
        return body
    output.append(_publish(target, table))
    return "\n".join(output)
