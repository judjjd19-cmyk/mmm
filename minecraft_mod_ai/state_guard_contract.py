"""Typed ordering and bounded operand repair shared by planning and storage."""
from collections.abc import Mapping
from copy import deepcopy

from jsonschema import Draft202012Validator

_ORDERED = {"<", "<=", ">", ">="}


def operand_family(node, symbols):
    from .structured_state_runtime import _state_expr_value_family, _state_variable_value_kind
    if isinstance(node, Mapping) and node.get("kind") == "context_ref":
        name = node.get("name")
        if name in symbols.declared_names:
            return _state_variable_value_kind(symbols.variables.get(name))
    return _state_expr_value_family(node, symbols)


def validate_ordered_comparison(node, symbols):
    if node.get("kind") != "compare" or node.get("op") not in _ORDERED:
        return
    for operand in (node.get("left"), node.get("right")):
        if operand_family(operand, symbols) not in {"number", "unknown"}:
            raise ValueError("STATE_GUARD_NONNUMERIC_ORDERING: " + repr(operand))
    if node.get("left") == node.get("right"):
        raise ValueError("STATE_GUARD_TAUTOLOGY: comparison operands are identical")


def _operand_schema(symbols):
    from .structured_state_runtime import state_expr_schema, _state_variable_value_kind
    alternatives = state_expr_schema(symbols)["oneOf"]
    branches = [branch for branch in alternatives
                if branch.get("properties", {}).get("kind", {}).get("const")
                in {"number", "context_ref"}]
    numeric_names = sorted(name for name in symbols.declared_names
                           if _state_variable_value_kind(symbols.variables.get(name)) == "number")
    if numeric_names:
        branches.insert(0, {"type": "object", "properties": {
            "kind": {"const": "state_ref"},
            "name": {"type": "string", "enum": numeric_names},
        }, "required": ["kind", "name"], "additionalProperties": False})
    return {"type": "object", "properties": {"operand": {"oneOf": branches}},
            "required": ["operand"], "additionalProperties": False}


class OrderedGuardRepair:
    def __init__(self, *, decide, requires_numeric, symbols, context, charge):
        self.decide = decide
        self.requires_numeric = requires_numeric
        self.symbols = symbols
        self.context = context
        self.charge = charge
        self.schema = _operand_schema(symbols)

    def repair_operand(self, node, side):
        from .structured_state_runtime import validate_state_expr_ir
        operand = node[side]
        if operand_family(operand, self.symbols) in {"number", "unknown"}:
            return
        name = operand.get("name") if isinstance(operand, Mapping) else None
        if name in self.symbols.declared_names and self.requires_numeric(self.symbols.variables[name]):
            raise ValueError("STATE_GUARD_NONNUMERIC_ORDERING: repair declared numeric state " + str(name))
        if self.charge is not None:
            self.charge()
        repaired = self.decide(
            current={**self.context, "rejected_comparison": deepcopy(node), "repair_side": side},
            schema=self.schema,
            instruction="Replace only the invalid ordered operand with the actual numeric threshold, "
                        "stored state or event value. For a fixed threshold use kind=number "
                        "with the numeric value as a decimal string. Never repeat the opposite "
                        "operand, invent an event value, or alias nonnumeric state as context. "
                        "Keep the operator and all other predicates unchanged.",
            description="Repair one invalid numeric operand of a complete condition.")
        candidate = repaired.get("operand")
        if (not Draft202012Validator(self.schema).is_valid(repaired)
                or operand_family(candidate, self.symbols) not in {"number", "unknown"}
                or candidate.get("name") in {"true", "false"}
                or candidate == node["right" if side == "left" else "left"]):
            raise ValueError("STATE_GUARD_NUMERIC_OPERAND_REPAIR_FAILED: " + repr(candidate))
        validate_state_expr_ir(candidate, symbols=self.symbols)
        node[side] = candidate

    def walk(self, node):
        if not isinstance(node, Mapping):
            return
        if node.get("kind") == "compare":
            if node.get("left") == node.get("right"):
                raise ValueError("STATE_GUARD_TAUTOLOGY: comparison operands are identical")
            if node.get("op") in _ORDERED:
                self.repair_operand(node, "left")
                self.repair_operand(node, "right")
        for child in node.values():
            if isinstance(child, Mapping):
                self.walk(child)
            elif isinstance(child, list):
                for item in child:
                    self.walk(item)
