"""Compile explicit source-owned calculations into real typed producer DAGs.

A formula is not a guessed getter name. When the accepted worksheet defines
an exact output, resolve all of its input ports through the same inspected
runtime/prerequisite producer backend. Host lowers the complete expression,
preserving the record, every input identity, type and source reference.
No prompt-specific rules or new model inference are used here.
"""
from __future__ import annotations

import ast
import hashlib
import json
import math
import re
from collections.abc import Mapping

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_FORMULA_REF = re.compile(r"algorithm\.formulae\[\d+\]")
_NUMERIC = ("int", "long", "float", "double")
_ARITHMETIC = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*", ast.Div: "/"}
_COMPARE = {ast.Eq: "==", ast.NotEq: "!=", ast.Lt: "<",
            ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">="}
_CONTRACT = "mmm/source-formula-dag-v1"
_MAX_NODES = 96


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                      separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _definitions(records, owner):
    result = {}
    for entry in records:
        if not isinstance(entry, Mapping) or not _FORMULA_REF.fullmatch(str(entry.get("record_ref", ""))):
            continue
        row = entry.get("record")
        if not isinstance(row, Mapping) or row.get("source_requirement_id") != owner:
            continue
        text = row.get("expression")
        if not isinstance(text, str):
            continue
        # Exact assignment identity, not prose similarity. Unsupported syntax
        # on a declared output remains explicit unresolved implementation work.
        match = re.match(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=(?!=)", text)
        if not match:
            continue
        name = match.group(1)
        if name in result:
            # Independent outputs must not be blocked by an unrelated
            # ambiguous definition. Reject only if the DAG uses this port.
            result[name] = None
        else:
            result[name] = {"record_ref": entry["record_ref"], "record": dict(row)}
    return result


def _expression(row, name):
    record = row["record"]
    # A separate nontrivial rounding/clamping policy must be compiled by
    # its owner, not silently omitted by this arithmetic-only backend.
    for key in ("rounding", "clamping"):
        value = record.get(key)
        if value is not None and (not isinstance(value, str)
                                  or value.strip().casefold() not in {"", "none"}):
            raise ValueError("SOURCE_FORMULA_POLICY_UNIMPLEMENTED: " + key)
    text = record["expression"].strip()
    if len(text) > 2048:
        raise ValueError("SOURCE_FORMULA_BUDGET")
    try:
        tree = ast.parse(text, mode="exec")
    except (SyntaxError, ValueError) as exc:
        raise ValueError("SOURCE_FORMULA_SYNTAX_INVALID: " + name) from exc
    if (len(tree.body) != 1 or not isinstance(tree.body[0], ast.Assign)
            or len(tree.body[0].targets) != 1
            or not isinstance(tree.body[0].targets[0], ast.Name)
            or tree.body[0].targets[0].id != name
            or sum(1 for _ in ast.walk(tree)) > _MAX_NODES):
        raise ValueError("SOURCE_FORMULA_NOT_SINGLE_TYPED_ASSIGNMENT: " + name)
    return tree.body[0].value


def _numeric(a, b):
    if a not in _NUMERIC or b not in _NUMERIC:
        raise ValueError("SOURCE_FORMULA_NUMERIC_OPERAND_REQUIRED")
    return _NUMERIC[max(_NUMERIC.index(a), _NUMERIC.index(b))]


def _lower(definitions, root, leaf_resolver, required):
    used_definitions, leaves, visiting, cached = {}, {}, set(), {}
    budget = _MAX_NODES
    def resolve(name):
        if name in cached:
            return cached[name]
        if name in visiting:
            raise ValueError("SOURCE_FORMULA_DEPENDENCY_CYCLE: " + name)
        if name in definitions:
            visiting.add(name)
            try:
                row = definitions[name]
                if row is None:
                    raise ValueError("SOURCE_FORMULA_OUTPUT_AMBIGUOUS: " + name)
                used_definitions[name] = row
                result = emit(_expression(row, name))
            finally:
                visiting.remove(name)
        else:
            leaf = leaf_resolver(name)
            if not isinstance(leaf, Mapping):
                raise ValueError("SOURCE_FORMULA_INPUT_NOT_MATERIALIZED: " + name)
            expr, typ, refs = leaf.get("expression"), leaf.get("java_type"), leaf.get("source_symbol_refs")
            if (typ not in (*_NUMERIC, "boolean")
                    or not isinstance(expr, str) or not expr.strip()
                    or not isinstance(refs, list) or not refs
                    or any(not isinstance(ref, str) or not ref for ref in refs)):
                raise ValueError("SOURCE_FORMULA_INPUT_ABI_INVALID: " + name)
            leaves[name] = {"expression": expr, "java_type": typ,
                            "source_symbol_refs": list(refs)}
            result = ("(" + expr + ")", typ)
        if len(result[0]) > 16384:
            raise ValueError("SOURCE_FORMULA_BUDGET")
        cached[name] = result
        return result

    def emit(node):
        nonlocal budget
        budget -= 1
        if budget < 0:
            raise ValueError("SOURCE_FORMULA_BUDGET")
        if isinstance(node, ast.Name) and _IDENT.fullmatch(node.id):
            return resolve(node.id)
        if isinstance(node, ast.Constant):
            value = node.value
            from .java_operation_ir import java_literal
            if type(value) is bool:
                typ = "boolean"
            elif type(value) is int and -(2**63) <= value < 2**63:
                typ = "int" if -(2**31) <= value < 2**31 else "long"
            elif type(value) is float and math.isfinite(value):
                typ = "double"
            else:
                raise ValueError("SOURCE_FORMULA_LITERAL_TYPE")
            return java_literal(value, typ), typ
        if isinstance(node, ast.BinOp) and type(node.op) in _ARITHMETIC:
            a, at = emit(node.left)
            b, bt = emit(node.right)
            typ = _numeric(at, bt)
            if isinstance(node.op, ast.Div) and typ in {"int", "long"}:
                # Mathematical division and Java truncation are not the same.
                raise ValueError("SOURCE_FORMULA_INTEGER_DIVISION_POLICY_REQUIRED")
            return "(" + a + " " + _ARITHMETIC[type(node.op)] + " " + b + ")", typ
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub, ast.Not)):
            expr, typ = emit(node.operand)
            if isinstance(node.op, ast.Not):
                if typ != "boolean":
                    raise ValueError("SOURCE_FORMULA_BOOLEAN_OPERAND_REQUIRED")
                return "(!" + expr + ")", typ
            if typ not in _NUMERIC:
                raise ValueError("SOURCE_FORMULA_NUMERIC_OPERAND_REQUIRED")
            return "(" + ("-" if isinstance(node.op, ast.USub) else "+") + expr + ")", typ
        if isinstance(node, ast.Compare) and len(node.ops) == len(node.comparators) == 1:
            op = _COMPARE.get(type(node.ops[0]))
            a, at = emit(node.left)
            b, bt = emit(node.comparators[0])
            if op is None or (at == "boolean" and (bt != at or op not in {"==", "!="})):
                raise ValueError("SOURCE_FORMULA_COMPARISON_INVALID")
            if at != "boolean":
                _numeric(at, bt)
            return "(" + a + " " + op + " " + b + ")", "boolean"
        if isinstance(node, ast.BoolOp) and isinstance(node.op, (ast.And, ast.Or)):
            items = [emit(value) for value in node.values]
            if any(typ != "boolean" for _, typ in items):
                raise ValueError("SOURCE_FORMULA_BOOLEAN_OPERAND_REQUIRED")
            return "(" + (" && " if isinstance(node.op, ast.And) else " || ").join(
                value for value, _ in items) + ")", "boolean"
        raise ValueError("SOURCE_FORMULA_OPERATION_UNSUPPORTED: " + type(node).__name__)

    expression, java_type = resolve(root)
    if not leaves:
        raise ValueError("SOURCE_FORMULA_WITHOUT_RUNTIME_DEPENDENCY")
    if required is not None and java_type != required:
        raise ValueError("SOURCE_FORMULA_RESULT_TYPE_MISMATCH")
    if len(expression) > 16384:
        raise ValueError("SOURCE_FORMULA_BUDGET")
    return expression, java_type, used_definitions, leaves


def _plan(fact):
    definitions, leaves = fact["definitions"], fact["leaves"]
    # Recompile from exact typed source leaves; never trust saved Java text.
    expr, typ, used, inputs = _lower(definitions, fact["output"], leaves.get, fact["required_java_type"])
    if used != definitions or inputs != leaves:
        raise ValueError("SOURCE_FORMULA_DEPENDENCY_RECEIPT_DRIFT")
    return {"expression": expr, "java_type": typ,
            "source_symbol_refs": sorted({ref for leaf in leaves.values()
                                          for ref in leaf["source_symbol_refs"]}),
            "key_types": {}, "item_types": [],
            "provenance": "host_composed_inspected_source_unverified",
            "source_formula_receipt": dict(fact),
            "source_formula_sha256": _digest(fact), "runtime_verified": False}


def try_compile_formula(*, graph, behavior, source_records, leaf_resolver):
    """Return an actual new value producer for an exact source formula."""
    if not isinstance(behavior, Mapping):
        return None
    output, owner = graph.get("source_name"), behavior.get("requirement_id")
    if (not isinstance(output, str) or not _IDENT.fullmatch(output) or not owner
            or output not in (behavior.get("runtime_state_reads") or ())
            or output in (behavior.get("runtime_state_writes") or ())
            or (graph.get("binding") or {}).get("verified_symbol_ref")):
        return None
    from .construction_behavior_state import _runtime_owned_state_reference
    if _runtime_owned_state_reference(output):
        return None
    definitions = _definitions(source_records, owner)
    if output not in definitions:
        return None
    _, _, used, leaves = _lower(definitions, output, leaf_resolver, graph.get("required_java_type"))
    return _plan({"schema": _CONTRACT, "owner": owner, "output": output,
                  "required_java_type": graph.get("required_java_type"),
                  "definitions": used, "leaves": leaves})


def verify_formula_plan(plan, graph):
    fact = plan.get("source_formula_receipt")
    if (not isinstance(fact, Mapping) or fact.get("schema") != _CONTRACT
            or fact.get("owner") != graph.get("source_requirement_id")
            or fact.get("output") != graph.get("source_name")
            or fact.get("required_java_type") != graph.get("required_java_type")
            or _definitions(list(fact["definitions"].values()), fact["owner"]) != fact["definitions"]
            or any(row["record_ref"] not in graph.get("available_source_record_refs", ())
                   for row in fact["definitions"].values())):
        raise ValueError("SOURCE_FORMULA_RECEIPT_OWNER_DRIFT")
    again = _plan(fact)
    if any(plan.get(key) != value for key, value in again.items()):
        raise ValueError("SOURCE_FORMULA_RECEIPT_DRIFT")
