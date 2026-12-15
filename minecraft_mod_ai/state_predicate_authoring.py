"""Typed boolean construction and local repair of legacy value-shaped guards.

Predicates and values occupy different grammar positions. A model cannot
connect arbitrary numeric/string/collection values with Boolean operators.
For a legacy malformed comparison, the host owns the operands and the
model chooses a small, finite relationship, not another expression tree.
"""
from collections.abc import Mapping
from copy import deepcopy

from jsonschema import Draft202012Validator

from .structured_state_runtime import (
    _ordered_operand_family,
    _state_variable_value_kind,
    _validate_state_comparisons,
    state_expr_schema,
    validate_state_expr_ir,
)


def predicate_schema(symbols, *, allow_context_predicate=True):
    """Project the existing expression grammar onto Boolean positions.

    Reuse the complete value grammar inside comparisons, so working
    arithmetic/function operands and domain checks are not changed.
    """
    original = state_expr_schema(symbols)
    branches = original["oneOf"]
    by_kind = {b["properties"]["kind"].get("const"): b for b in branches}
    # Context values remain available as comparison operands. In the
    # recovery grammar they must be explicitly compared to a Boolean or
    # other typed value; an ambiguous context alias cannot repeat a bare
    # nonboolean predicate.
    leaves = [deepcopy(by_kind["context_ref"])] if allow_context_predicate else []
    literal = deepcopy(by_kind["literal"])
    literal["properties"]["value"] = {"type": "boolean"}
    leaves.append(literal)
    names = sorted(name for name in symbols.declared_names
                   if _state_variable_value_kind(symbols.variables.get(name))
                   in {"boolean", "unknown"})
    if names:
        state = deepcopy(by_kind["state_ref"])
        state["properties"]["name"] = {"type": "string", "enum": names}
        leaves.append(state)
    negation = deepcopy(by_kind["not"])
    negation["properties"]["term"] = {"oneOf": deepcopy(leaves)}
    from .state_guard_contract import comparison_branches
    atoms = [*comparison_branches(original, symbols, _ordered_operand_family), *leaves]
    # Preserve the existing complete comparison/compound grammar without
    # duplicating the much larger value schema inside every negation.
    logical = deepcopy(next(b for b in branches
                            if b["properties"]["kind"].get("enum") == ["and", "or"]))
    logical["properties"]["terms"]["items"] = {"oneOf": deepcopy(atoms)}
    return {"oneOf": [*atoms, negation, logical]}


def invalid_predicates(expr, symbols):
    """Return actual type errors at predicate positions, not value operands."""
    from .state_source_draft_repair import guard_nonboolean_refs

    types = {name: row.get("type") for name, row in symbols.variables.items()}
    return guard_nonboolean_refs(expr, types)


def legacy_bad_predicate(error, symbols):
    """Recover only a structurally intact legacy value-shaped expression.

    Do not discard unknown fields or fix arbitrary malformed JSON.
    """
    import json
    try:
        raw = json.loads(error.output)
    except (AttributeError, TypeError, ValueError):
        return None
    if (not isinstance(raw, dict) or set(raw) != {"expression"}
            or not Draft202012Validator(state_expr_schema(symbols)).is_valid(raw["expression"])):
        return None
    from .state_guard_contract import invalid_ordered_comparisons
    expr = raw["expression"]
    return expr if (invalid_predicates(expr, symbols) or any(
        invalid_ordered_comparisons(expr, symbols, _ordered_operand_family))) else None


def _contains_source(node):
    if isinstance(node, Mapping):
        if node.get("kind") in {"state_ref", "context_ref"}:
            return True
        return any(_contains_source(value) for value in node.values())
    if isinstance(node, list):
        return any(_contains_source(value) for value in node)
    return False


def _relation_candidates(left, right, symbols):
    """Enumerate only well-typed comparisons of the exact supplied operands."""
    if left == right or not (_contains_source(left) or _contains_source(right)):
        return {}
    families = {_ordered_operand_family(left, symbols),
                _ordered_operand_family(right, symbols)}
    if ("unknown" not in families and len(families) > 1
            and "null" not in families):
        return {}
    options = {}
    for key, op in (("equal", "=="), ("not_equal", "!="),
                    ("greater", ">"), ("greater_or_equal", ">="),
                    ("less", "<"), ("less_or_equal", "<=")):
        expr = {"kind": "compare", "op": op, "left": deepcopy(left), "right": deepcopy(right)}
        try:
            validate_state_expr_ir(expr, symbols=symbols)
            _validate_state_comparisons(expr, symbols)
        except ValueError:
            continue
        options[key] = expr
    return options


def repair_predicate(expr, *, symbols, decide, current, charge=None):
    """Produce a replacement Boolean IR, retaining valid sibling predicates.

    A pair of nonboolean operands joined as logical terms is a missing
    relation, not a Boolean conjunction. Where a complete source relation
    cannot be inferred from those operands, use the typed predicate producer.
    Never coerce a number to truthiness or silently turn a guard into true.
    """
    schema = {"type": "object", "properties": {
        "expression": predicate_schema(symbols, allow_context_predicate=False)},
        "required": ["expression"], "additionalProperties": False}
    child_schema = deepcopy(schema)
    # A replacement in an existing logical term must fit that term's
    # storage/Java grammar. Inserting a fresh compound tree there would
    # merely move the failure to the worksheet compiler.
    child_schema["properties"]["expression"]["oneOf"] = [
        branch for branch in child_schema["properties"]["expression"]["oneOf"]
        if branch["properties"]["kind"].get("const") in {"compare", "literal", "state_ref"}]

    def choose(node, root):
        if charge is not None:
            charge()
        # A finite scalar choice cannot repeat the invalid tree. The original
        # trigger and operands remain in the semantic context.
        candidates = {}
        terms = node.get("terms", ())
        if (node.get("kind") in {"and", "or"} and len(terms) == 2
                and all(invalid_predicates(term, symbols) for term in terms)):
            candidates = _relation_candidates(terms[0], terms[1], symbols)
        if candidates:
            choices = {**candidates}
            if root and str(current.get("trigger") or "").strip():
                choices["no_additional_guard"] = {"kind": "literal", "value": True}
            selection = {
                "type": "object",
                "properties": {"relation": {"type": "string",
                                             "enum": [*choices, "different_predicate"]}},
                "required": ["relation"], "additionalProperties": False,
            }
            selected = decide(
                current={**current, "rejected_predicate": node,
                         "host_relation_candidates": choices},
                schema=selection,
                instruction=(
                    "Select the actual missing relation between the two original operands. "
                    "The host constructs the selected comparison. Select no_additional_guard "
                    "only when the fixed activation fully determines the operation and "
                    "there is genuinely no additional eligibility predicate. "
                    "If these operands do not express the original condition, select "
                    "different_predicate; do not invent a comparison or weaken the condition."
                ),
                description="Select the missing typed predicate relation.")
            relation = selected.get("relation")
            if relation in choices:
                return deepcopy(choices[relation])
            if relation != "different_predicate":
                raise ValueError("STATE_PREDICATE_RELATION_INVALID")
            if charge is not None:
                charge()
        # The replacement uses Boolean-only positions rather than the legacy
        # value-expression grammar that produced the invalid predicate.
        result = decide(
            current={**current, "rejected_predicate": node,
                     "original_guard": expr},
            schema=schema if root else child_schema,
            instruction=(
                "Construct the actual replacement Boolean predicate for just the "
                "rejected subtree. Keep the original trigger and all other "
                "predicates unchanged. Every logical term is a comparison or "
                "Boolean state/literal. For a genuine Boolean event input, explicitly "
                "compare its context_ref to a Boolean literal. Use the original "
                "required condition, not a placeholder or numeric truthiness."
            ),
            description="Construct a typed Boolean predicate subtree.")["expression"]
        return result

    def walk(node, root=False):
        if not invalid_predicates(node, symbols):
            return deepcopy(node)
        if node.get("kind") in {"and", "or"}:
            terms = node["terms"]
            # Preserve valid predicates and their original connective. An
            # entirely malformed pair is repaired as one missing relation.
            if len(terms) == 2 and all(invalid_predicates(t, symbols) for t in terms):
                return choose(node, root)
            if any(not invalid_predicates(t, symbols) for t in terms):
                repaired = []
                i = 0
                while i < len(terms):
                    term = terms[i]
                    if (invalid_predicates(term, symbols) and i + 1 < len(terms)
                            and invalid_predicates(terms[i + 1], symbols)
                            and _relation_candidates(term, terms[i + 1], symbols)):
                        repaired.append(choose({"kind": node["kind"],
                                                "terms": terms[i:i + 2]}, False))
                        i += 2
                    else:
                        repaired.append(walk(term))
                        i += 1
                return {**node, "terms": repaired}
        # An invalid negation is a whole predicate. Replacing its numeric
        # operand by a comparison would violate the bounded storage shape.
        return choose(node, root)

    result = walk(expr, True)
    if invalid_predicates(result, symbols):
        raise ValueError("STATE_PREDICATE_REPAIR_INVALID: " + repr(result))
    validate_state_expr_ir(result, symbols=symbols)
    if not Draft202012Validator(state_expr_schema(symbols)).is_valid(result):
        raise ValueError("STATE_PREDICATE_STORAGE_SHAPE_DRIFT")
    return result
