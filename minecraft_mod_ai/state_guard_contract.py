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


def comparison_branches(original, symbols, family):
    """Disjoint operator alternatives. Ordered values cannot use string/Boolean state."""
    by_kind = {row["properties"]["kind"].get("const"): row
               for row in original["oneOf"]}
    equality = deepcopy(by_kind["compare"])
    equality["properties"]["op"]["enum"] = ["==", "!="]
    ordered = deepcopy(by_kind["compare"])
    ordered["properties"]["op"]["enum"] = [">=", "<=", ">", "<"]
    leaves = [deepcopy(by_kind[kind]) for kind in ("number", "context_ref")]
    names = sorted(name for name in symbols.declared_names
                   if family({"kind": "state_ref", "name": name}, symbols)
                   in {"number", "unknown"})
    if names:
        state = deepcopy(by_kind["state_ref"])
        state["properties"]["name"] = {"type": "string", "enum": names}
        leaves.append(state)
    arithmetic = deepcopy(by_kind["arithmetic"])
    for side in ("left", "right"):
        arithmetic["properties"][side] = {"oneOf": deepcopy(leaves)}
    # Numeric functions have different input families. Preserve collection
    # counting and summation without allowing abs/min/max of declared strings.
    calls = []
    sum_leaves = deepcopy(leaves)
    collection_names = sorted(name for name in symbols.declared_names
        if family({"kind": "state_ref", "name": name}, symbols) in {"map", "list"})
    if collection_names:
        # Replace the numeric state_ref alternative rather than adding a
        # second branch that could accept the same object under oneOf.
        sum_leaves = [leaf for leaf in sum_leaves
                      if leaf["properties"]["kind"]["const"] != "state_ref"]
        state = deepcopy(by_kind["state_ref"])
        state["properties"]["name"] = {"type": "string",
                                       "enum": sorted([*names, *collection_names])}
        sum_leaves.append(state)
    for functions, inputs in ((["abs", "min", "max"], leaves),
                              (["sum"], sum_leaves),
                              (["count", "size", "len"], None)):
        call = deepcopy(by_kind["call"])
        call["properties"]["name"]["enum"] = functions
        if inputs is not None:
            call["properties"]["args"]["items"] = {"oneOf": deepcopy(inputs)}
        calls.append(call)
    numeric = {"oneOf": [*leaves, arithmetic, *calls]}
    for side in ("left", "right"):
        ordered["properties"][side] = deepcopy(numeric)
    return [equality, ordered]


def invalid_ordered_comparisons(node, symbols, family):
    if isinstance(node, Mapping):
        if node.get("kind") == "compare" and node.get("op") in _ORDERED:
            if any(family(node.get(side), symbols) not in {"number", "unknown"}
                   for side in ("left", "right")):
                yield node
        for child in node.values():
            yield from invalid_ordered_comparisons(child, symbols, family)
    elif isinstance(node, list):
        for child in node:
            yield from invalid_ordered_comparisons(child, symbols, family)


def _references_value(node):
    if isinstance(node, Mapping):
        return (node.get("kind") in {"state_ref", "context_ref"}
                or any(_references_value(v) for v in node.values()))
    return isinstance(node, list) and any(_references_value(v) for v in node)


def _contains_boolean_keyword_ref(node):
    if isinstance(node, Mapping):
        return ((node.get("kind") == "context_ref" and node.get("name") in {"true", "false"})
                or any(_contains_boolean_keyword_ref(v) for v in node.values()))
    return isinstance(node, list) and any(_contains_boolean_keyword_ref(v) for v in node)


def _validate_replacement_comparison(node, symbols):
    """A repair cannot replace a real source predicate by constants or a self-test."""
    if node.get("kind") in {"and", "or"}:
        for term in node["terms"]:
            _validate_replacement_comparison(term, symbols)
        return
    left, right = node["left"], node["right"]
    same_reference = (left.get("kind") in {"state_ref", "context_ref"}
                      and right.get("kind") in {"state_ref", "context_ref"}
                      and left.get("name") == right.get("name")
                      and left.get("name") in symbols.declared_names)
    if (left == right or same_reference or _contains_boolean_keyword_ref(node)
            or not (_references_value(left) or _references_value(right))):
        raise ValueError("STATE_GUARD_REPAIR_SOURCE_REQUIRED: " + repr(node))


class OrderedGuardRepair:
    def __init__(self, *, decide, requires_numeric, symbols, context, charge, family, schema,
                 comparison_schemas, validate_expr):
        self.decide = decide
        self.requires_numeric = requires_numeric
        self.symbols = symbols
        self.context = context
        self.charge = charge
        self.schema = schema
        self.family = family
        self.validate_expr = validate_expr
        self.comparison_schemas = comparison_schemas

    def repair_operand(self, node, side):
        operand = node[side]
        if self.family(operand, self.symbols) in {"number", "unknown"}:
            return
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
        _validate_replacement_comparison(node, self.symbols)

    def repair_comparison(self, node, *, allow_compound):
        # There is no valid numeric source to preserve. A two-sided operand
        # repair changes the meaning while retaining an unsupported operator.
        # Regenerate just the failed relation, not the enclosing valid guard.
        branches = deepcopy(self.comparison_schemas)
        if allow_compound:
            branches.append({"type": "object", "properties": {
                "kind": {"type": "string", "enum": ["and", "or"]},
                "terms": {"type": "array", "minItems": 1,
                          "items": {"oneOf": deepcopy(self.comparison_schemas)},
                          "x-mmm-token-budgeted-array": True}},
                "required": ["kind", "terms"], "additionalProperties": False})
        schema = {"type": "object", "properties": {
            "expression": {"oneOf": branches}},
            "required": ["expression"], "additionalProperties": False}
        if self.charge is not None:
            self.charge()
        repaired = self.decide(
            current={**self.context, "rejected_comparison": deepcopy(node)},
            schema=schema,
            instruction=("The rejected operator and operands do not form a valid numeric source relation. "
                         "Reconstruct the actual eligibility comparison from the original requirement "
                         "and fixed trigger. Choose a compatible operator and real state or event inputs. "
                         "Do not retain an invalid operator, invent inputs, compare constants, or remove "
                         "any real eligibility condition. Preserve all other accepted predicates."),
            description="Reconstruct one invalid typed comparison.")
        Draft202012Validator(schema).validate(repaired)
        replacement = repaired["expression"]
        self.validate_expr(replacement, symbols=self.symbols)
        from .structured_state_runtime import _validate_state_comparisons
        _validate_state_comparisons(replacement, self.symbols)
        _validate_replacement_comparison(replacement, self.symbols)
        return replacement

    def walk(self, node, *, root=True):
        if not isinstance(node, Mapping):
            return deepcopy(node)
        if node.get("kind") == "compare":
            if node.get("left") == node.get("right"):
                raise ValueError("STATE_GUARD_TAUTOLOGY: comparison operands are identical")
            result = deepcopy(node)
            if node.get("op") not in _ORDERED:
                return result
            bad = [side for side in ("left", "right")
                   if self.family(node[side], self.symbols) not in {"number", "unknown"}]
            if not bad:
                return result
            for side in bad:
                name = node[side].get("name")
                if (name in self.symbols.variables
                        and self.requires_numeric(self.symbols.variables[name])):
                    raise ValueError("STATE_GUARD_NONNUMERIC_ORDERING: repair declared numeric state " + str(name))
            if len(bad) == 1:
                other = "right" if bad[0] == "left" else "left"
                if _references_value(node[other]):
                    self.repair_operand(result, bad[0])
                    return result
            return self.repair_comparison(node, allow_compound=root)
        if node.get("kind") in {"and", "or"}:
            terms = node["terms"]
            if root and len(terms) == 1 and list(invalid_ordered_comparisons(
                    terms[0], self.symbols, self.family)):
                # A unary logical wrapper adds no independent predicate.
                # Allow its sole damaged comparison to recover the complete guard.
                return self.walk(terms[0], root=True)
            return {**deepcopy(node), "terms": [self.walk(term, root=False)
                                                for term in terms]}
        return deepcopy(node)
