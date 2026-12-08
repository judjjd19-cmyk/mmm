"""Typed ordering and bounded operand repair shared by planning and storage."""
from collections.abc import Mapping
from copy import deepcopy

from jsonschema import Draft202012Validator

_ORDERED = {"<", "<=", ">", ">="}


def validate_ordered_comparison(node, symbols, family):
    if node.get("kind") != "compare" or node.get("op") not in _ORDERED:
        return
    for operand in (node.get("left"), node.get("right")):
        if family(operand, symbols) not in {"number", "unknown"}:
            raise ValueError("STATE_GUARD_NONNUMERIC_ORDERING: " + repr(operand))
    if node.get("left") == node.get("right"):
        raise ValueError("STATE_GUARD_TAUTOLOGY: comparison operands are identical")


def operand_schema(alternatives, numeric_names):
    branches = [branch for branch in alternatives
                if branch.get("properties", {}).get("kind", {}).get("const")
                in {"number", "context_ref"}]
    if numeric_names:
        branches.insert(0, {"type": "object", "properties": {
            "kind": {"const": "state_ref"},
            "name": {"type": "string", "enum": numeric_names},
        }, "required": ["kind", "name"], "additionalProperties": False})
    return {"type": "object", "properties": {"operand": {"oneOf": branches}},
            "required": ["operand"], "additionalProperties": False}


class OrderedGuardRepair:
    def __init__(self, *, decide, requires_numeric, symbols, context, charge, family, schema, validate_expr):
        self.decide = decide
        self.requires_numeric = requires_numeric
        self.symbols = symbols
        self.context = context
        self.charge = charge
        self.schema = schema
        self.family = family
        self.validate_expr = validate_expr

    def repair_operand(self, node, side):
        operand = node[side]
        if self.family(operand, self.symbols) in {"number", "unknown"}:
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
                or self.family(candidate, self.symbols) not in {"number", "unknown"}
                or candidate.get("name") in {"true", "false"}
                or candidate == node["right" if side == "left" else "left"]):
            raise ValueError("STATE_GUARD_NUMERIC_OPERAND_REPAIR_FAILED: " + repr(candidate))
        self.validate_expr(candidate, symbols=self.symbols)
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
