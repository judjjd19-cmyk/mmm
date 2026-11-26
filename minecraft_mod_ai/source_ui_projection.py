"""Lower exact, approved formula assignments into read-only canonical state IR.

Never turn an arbitrary worksheet label into a guessed formula or runtime
constant. A formula must identify its output, use declared state inputs, and
have supported rounding/clamping semantics. Unsupported expressions remain
source-owned runtime producer work.
"""
from __future__ import annotations

import ast
import hashlib
import json
import re
from collections.abc import Mapping

_NUM = {"int", "long", "double", "number"}
_TYPES = _NUM | {"boolean", "string", "list", "map"}


def _lower(node, states, source):
    if isinstance(node, ast.Name) and node.id in states:
        return {"kind": "state_ref", "name": node.id}, states[node.id]["type"]
    if isinstance(node, ast.Constant):
        value = node.value
        if type(value) is bool:
            return {"kind": "literal", "value": value}, "boolean"
        if type(value) in (int, float):
            import math
            if type(value) is float and not math.isfinite(value):
                raise ValueError("nonfinite formula literal")
            # Canonical number IR intentionally excludes exponent notation.
            from decimal import Decimal
            literal = ast.get_source_segment(source, node)
            if (literal is None or len(literal) > 128 or
                    not re.fullmatch(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,3})?", literal)):
                raise ValueError("unsupported exact formula number")
            number = Decimal(literal)
            if abs(number.adjusted()) > 256 or abs(number.as_tuple().exponent) > 256:
                raise ValueError("formula number budget")
            return {"kind": "number", "value": format(number, "f")}, "number"
        if isinstance(value, str) and value != "null" and not any(c in value for c in "{}[]"):
            return {"kind": "literal", "value": value}, "string"
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        expr, kind = _lower(node.operand, states, source)
        if kind in _NUM:
            return {"kind": "arithmetic", "op": "-", "left": {"kind": "number", "value": "0"}, "right": expr}, "number"
    if isinstance(node, ast.BinOp):
        ops = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*", ast.Div: "/", ast.Mod: "%"}
        left, lt = _lower(node.left, states, source)
        right, rt = _lower(node.right, states, source)
        if type(node.op) in ops and lt in _NUM and rt in _NUM:
            return {"kind": "arithmetic", "op": ops[type(node.op)], "left": left, "right": right}, "number"
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        ops = {ast.Eq: "==", ast.NotEq: "!=", ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">="}
        left, lt = _lower(node.left, states, source)
        right, rt = _lower(node.comparators[0], states, source)
        if type(node.ops[0]) in ops and (lt == rt or lt in _NUM and rt in _NUM):
            return {"kind": "compare", "op": ops[type(node.ops[0])], "left": left, "right": right}, "boolean"
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
        name = node.func.id
        items = [_lower(arg, states, source) for arg in node.args]
        kinds = [kind for _, kind in items]
        valid = ((name in {"size", "len", "count"} and len(items) == 1 and kinds[0] in {"list", "map", "string"})
                 or (name == "sum" and bool(items) and all(k in _NUM | {"list", "map"} for k in kinds))
                 or (name in {"min", "max"} and bool(items) and all(k in _NUM for k in kinds))
                 or (name == "abs" and len(items) == 1 and kinds[0] in _NUM))
        if valid:
            return {"kind": "call", "name": name, "args": [expr for expr, _ in items]}, "number"
    raise ValueError("unsupported formula expression")


def formula_projection(name, *, requirement_id, states, formulae):
    """Find one exact named formula, with an auditable state dependency set."""
    matches = []
    for index, row in enumerate(formulae):
        if row.get("source_requirement_id") != requirement_id:
            continue
        expression = row.get("expression")
        if not isinstance(expression, str) or len(expression) > 512:
            continue
        # Rounding/clamping cannot be silently discarded.
        if any(str(row.get(key) or "").strip().casefold() not in {"", "none", "not applicable", "n/a", "no rounding", "no clamping"}
               for key in ("rounding", "clamping")):
            continue
        try:
            tree = ast.parse(expression, mode="exec")
            if len(tree.body) != 1 or not isinstance(tree.body[0], ast.Assign):
                continue
            assignment = tree.body[0]
            if len(assignment.targets) != 1 or not isinstance(assignment.targets[0], ast.Name) or assignment.targets[0].id != name:
                continue
            if sum(1 for _ in ast.walk(tree)) > 96:
                continue
            expr, kind = _lower(assignment.value, states, expression)
            refs = sorted({node.id for node in ast.walk(assignment.value)
                           if isinstance(node, ast.Name) and node.id in states})
            if not refs or kind not in _TYPES:
                continue
            from .structured_state_runtime import validate_state_expr_ir
            validate_state_expr_ir(expr, symbols=set(states))
            digest = hashlib.sha256(json.dumps(row, sort_keys=True, ensure_ascii=False,
                separators=(",", ":"), allow_nan=False).encode()).hexdigest()
            matches.append({"type": kind, "projection": expr,
                "dependencies": {key: {"type": states[key]["type"], "scope": states[key]["owner"]} for key in refs},
                "formula_ref": f"algorithm.formulae[{index}]", "formula_sha256": digest,
                "getter": "readUiProjection_" + hashlib.sha256((name + ":" + digest).encode()).hexdigest()[:24]})
        except (SyntaxError, ValueError, TypeError, KeyError, RecursionError):
            continue
    return matches[0] if len(matches) == 1 else None


def render_projection_accessors(routes, declared):
    from .structured_state_runtime import compile_state_expr_ir
    members = {}
    for route in routes.values():
        for field in route["fields"].values():
            if "projection" not in field:
                continue
            expression = compile_state_expr_ir(field["projection"], declared=set(declared), exact_numbers=True)
            code = (f"public static synchronized Object {field['getter']}"
                    "(java.util.Map<String, Object> context) {\n"
                    f"    return {expression};\n}}")
            if field["getter"] in members and members[field["getter"]] != code:
                raise ValueError("SOURCE_UI_PROJECTION_IDENTITY_COLLISION")
            members[field["getter"]] = code
    return "\n\n".join(members.values())
