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


def _lower(node, states, source, *, resolve=None, budget=None):
    # Charge expanded syntax, not just the root AST: a chain of named
    # formulae can otherwise expand exponentially when operands repeat.
    if budget is None:
        budget = [384]
    budget[0] -= 1
    if budget[0] < 0:
        raise ValueError("formula expansion budget")
    def lower(child):
        return _lower(child, states, source, resolve=resolve, budget=budget)
    if isinstance(node, ast.Name):
        if node.id in states:
            return {"kind": "state_ref", "name": node.id}, states[node.id]["type"]
        if resolve is not None:
            return resolve(node.id)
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
        expr, kind = lower(node.operand)
        if kind in _NUM:
            return {"kind": "arithmetic", "op": "-", "left": {"kind": "number", "value": "0"}, "right": expr}, "number"
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        expr, kind = lower(node.operand)
        if kind == "boolean":
            return {"kind": "not", "term": expr}, "boolean"
    if isinstance(node, ast.BoolOp) and isinstance(node.op, (ast.And, ast.Or)):
        terms = [lower(value) for value in node.values]
        if terms and all(kind == "boolean" for _, kind in terms):
            return {"kind": "and" if isinstance(node.op, ast.And) else "or",
                    "terms": [expr for expr, _ in terms]}, "boolean"
    if isinstance(node, ast.BinOp):
        ops = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*", ast.Div: "/", ast.Mod: "%"}
        left, lt = lower(node.left)
        right, rt = lower(node.right)
        if type(node.op) in ops and lt in _NUM and rt in _NUM:
            return {"kind": "arithmetic", "op": ops[type(node.op)], "left": left, "right": right}, "number"
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        ops = {ast.Eq: "==", ast.NotEq: "!=", ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">="}
        left, lt = lower(node.left)
        right, rt = lower(node.comparators[0])
        if type(node.ops[0]) in ops and (lt == rt or lt in _NUM and rt in _NUM):
            return {"kind": "compare", "op": ops[type(node.ops[0])], "left": left, "right": right}, "boolean"
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
        name = node.func.id
        items = [lower(arg) for arg in node.args]
        kinds = [kind for _, kind in items]
        valid = ((name in {"size", "len", "count"} and len(items) == 1 and kinds[0] in {"list", "map", "string"})
                 or (name == "sum" and bool(items) and all(k in _NUM | {"list", "map"} for k in kinds))
                 or (name in {"min", "max"} and bool(items) and all(k in _NUM for k in kinds))
                 or (name == "abs" and len(items) == 1 and kinds[0] in _NUM))
        if valid:
            return {"kind": "call", "name": name, "args": [expr for expr, _ in items]}, "number"
    raise ValueError("unsupported formula expression")


def formula_projection(name, *, requirement_id, states, formulae):
    """Compile an exact same-owner formula DAG into read-only canonical IR.

    Named derived inputs are resolved before Java generation. Only unique
    original assignments are admissible, and every terminal input is an
    already declared state field. A cycle, unsupported expression or
    ambiguous definition cannot become a default or a guessed producer.
    """
    definitions = {}
    for index, row in enumerate(formulae):
        if row.get("source_requirement_id") != requirement_id:
            continue
        expression = row.get("expression")
        if not isinstance(expression, str) or len(expression) > 512:
            continue
        try:
            tree = ast.parse(expression, mode="exec")
            if len(tree.body) != 1 or not isinstance(tree.body[0], ast.Assign):
                continue
            assignment = tree.body[0]
            if len(assignment.targets) != 1 or not isinstance(assignment.targets[0], ast.Name):
                continue
            output = assignment.targets[0].id
            definitions.setdefault(output, []).append((index, row, expression, assignment.value))
        except (SyntaxError, ValueError, TypeError, RecursionError):
            continue
    active, used = set(), {}
    budget = [384]

    def resolve(output):
        candidates = definitions.get(output, ())
        if len(candidates) != 1 or output in active or len(active) >= 16:
            raise ValueError("unresolved, ambiguous or cyclic formula dependency")
        index, row, expression, value = candidates[0]
        if any(str(row.get(key) or "").strip().casefold() not in
               {"", "none", "not applicable", "n/a", "no rounding", "no clamping"}
               for key in ("rounding", "clamping")):
            raise ValueError("unsupported formula rounding/clamping")
        if sum(1 for _ in ast.walk(value)) > 96:
            raise ValueError("formula syntax budget")
        digest = hashlib.sha256(json.dumps(row, sort_keys=True, ensure_ascii=False,
            separators=(",", ":"), allow_nan=False).encode()).hexdigest()
        used[output] = {"formula_ref": f"algorithm.formulae[{index}]", "formula_sha256": digest}
        active.add(output)
        try:
            return _lower(value, states, expression, resolve=resolve, budget=budget)
        finally:
            active.remove(output)

    try:
        expr, kind = resolve(name)
        refs = set()
        pending = [expr]
        while pending:
            node = pending.pop()
            if isinstance(node, dict):
                if node.get("kind") == "state_ref":
                    refs.add(node["name"])
                pending.extend(node.values())
            elif isinstance(node, list):
                pending.extend(node)
        if not refs or kind not in _TYPES:
            return None
        from .structured_state_runtime import validate_state_expr_ir
        validate_state_expr_ir(expr, symbols=set(states))
        root = used[name]
        dependencies = {key: used[key] for key in sorted(used) if key != name}
        # Preserve the direct formula identity and bind every transitive
        # formula to the generated accessor identity on chained routes.
        identity = name + ":" + root["formula_sha256"]
        if dependencies:
            identity += ":" + hashlib.sha256(json.dumps(dependencies, sort_keys=True,
                separators=(",", ":")).encode()).hexdigest()
        return {"type": kind, "projection": expr,
            "dependencies": {key: {"type": states[key]["type"], "scope": states[key]["owner"]}
                             for key in sorted(refs)},
            **root, **({"formula_dependencies": dependencies} if dependencies else {}),
            "getter": "readUiProjection_" + hashlib.sha256(identity.encode()).hexdigest()[:24]}
    except (SyntaxError, ValueError, TypeError, KeyError, RecursionError):
        return None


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
