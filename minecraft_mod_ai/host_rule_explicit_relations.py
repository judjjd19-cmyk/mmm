"""Compile *complete* source-written boolean comparisons into typed RuleProgram IR.

No model-chosen operator, arbitrary Java expression, or partial-clause
acceptance.  A small original-source expression is parsed using Java boolean
precedence (&& binds tighter than ||), while explicit parentheses override it.
Anything not in this bounded grammar remains unresolved producer work.
"""
from __future__ import annotations

import re
from collections.abc import Mapping

_COMPARISON = r"[A-Za-z_][A-Za-z0-9_]*\s*(?:>=|<=|==|!=|>|<)\s*[A-Za-z_][A-Za-z0-9_]*"
_TOKEN = re.compile(
    r"\s*(?:"
    r"(?P<comparison>" + _COMPARISON + r")"
    r"|(?P<conjunction>&&|\band\b|그리고|및)"
    r"|(?P<disjunction>\|\||\bor\b|또는)"
    r"|(?P<paren>[()])"
    r")",
    re.IGNORECASE,
)
_PARTS = re.compile(
    r"(?P<lhs>[A-Za-z_][A-Za-z0-9_]*)\s*"
    r"(?P<op>>=|<=|==|!=|>|<)\s*"
    r"(?P<rhs>[A-Za-z_][A-Za-z0-9_]*)"
)
_TRIGGER = re.compile(r"(?i)\b(?:only\s+when|only\s+if|when|if|while)\b")
_POST_CONDITION = re.compile(
    r"(?i)\b(?:if|when|while|unless|provided|except)\b|"
    r"(?:\band\b|\bor\b|&&|\|\||그리고|또는|및)\s+"
    r"(?:[A-Za-z_][A-Za-z0-9_]*\s+(?:is|are|has|can|must)\b)"
)


def _source_condition(source: str) -> str | None:
    """Isolate one complete condition; never silently drop other preconditions."""
    markers = list(_TRIGGER.finditer(source))
    if len(markers) > 1:
        return None
    if markers:
        prefix = source[:markers[0].start()]
        if re.search(r"(?i)\b(?:not|never|unless|except|without)\b", prefix):
            return None
        candidate = source[markers[0].end():]
    else:
        candidate = source
    # A comma/semicolon/period ends the occurrence's condition before its
    # consequence ("..., then show HUD"). A new condition *after* that boundary
    # requires a separate original-source rule, not guessed omission here.
    # '!=' is a comparison operator, NOT the end of the condition.
    boundary = re.search(r"[,;.\n]|!(?!=)|\?", candidate)
    trailing = candidate[boundary.end():] if boundary else ""
    candidate = candidate[:boundary.start()] if boundary else candidate
    if (_POST_CONDITION.search(trailing)
            or re.match(
                r"(?i)^\s*(?:and\b|or\b|&&|\|\||그리고|또는|및)",
                trailing,
            )):
        return None
    condition = candidate.strip()
    if not condition:
        return None
    if not markers and not (condition.startswith("(")
                            or re.match(_COMPARISON, condition)):
        return None
    return condition


def _typed_tree(program, condition: str):
    """Pure parse/validation; do not mutate RuleProgram before full acceptance."""
    bound = program.behavior.get("runtime_source_values") or {}
    if not isinstance(bound, Mapping) or not bound:
        return None
    tokens = []
    pos = 0
    while pos < len(condition):
        if condition[pos:].isspace():
            break
        result = _TOKEN.match(condition, pos)
        if not result or result.end() <= pos or len(tokens) >= 64:
            return None
        pos = result.end()
        kind = result.lastgroup
        if kind == "comparison":
            match = _PARTS.fullmatch(result["comparison"])
            if match is None:
                return None
            left_name, right_name = match["lhs"], match["rhs"]
            if left_name == right_name or left_name not in bound or right_name not in bound:
                return None
            left, right = bound[left_name], bound[right_name]
            if (left == right or left not in program.active
                    or right not in program.active):
                return None
            try:
                if program._infer(
                    "binary", [left, right], {"operator": match["op"]}
                ) != "boolean":
                    return None
            except ValueError:
                return None
            tokens.append(("comparison", left, match["op"], right))
        elif kind == "conjunction":
            tokens.append(("and",))
        elif kind == "disjunction":
            tokens.append(("or",))
        else:
            tokens.append((result["paren"],))
    if not tokens:
        return None
    index = 0

    def primary():
        nonlocal index
        if index >= len(tokens):
            raise ValueError("SOURCE_PREDICATE_INCOMPLETE")
        current = tokens[index]
        index += 1
        if current[0] == "comparison":
            return current
        if current[0] != "(":
            raise ValueError("SOURCE_PREDICATE_EXPECTED_ATOM")
        branch = disjunction()
        if index >= len(tokens) or tokens[index][0] != ")":
            raise ValueError("SOURCE_PREDICATE_UNBALANCED_GROUP")
        index += 1
        return branch

    def conjunction():
        nonlocal index
        node = primary()
        while index < len(tokens) and tokens[index][0] == "and":
            index += 1
            node = ("and", node, primary())
        return node

    def disjunction():
        nonlocal index
        node = conjunction()
        while index < len(tokens) and tokens[index][0] == "or":
            index += 1
            node = ("or", node, conjunction())
        return node

    try:
        ast = disjunction()
    except ValueError:
        return None
    return ast if index == len(tokens) else None


def compile_explicit_original_source_relations(program, source: str):
    """Lower only the whole checked source predicate; return None if ambiguous."""
    if not isinstance(source, str) or not source.strip():
        return None
    condition = _source_condition(source)
    if condition is None:
        return None
    ast = _typed_tree(program, condition)
    if ast is None:
        return None

    def emit(node):
        if node[0] == "comparison":
            return program.value(
                "binary", [node[1], node[3]], operator=node[2],
                purpose="Exact original source comparison",
            )
        left = emit(node[1])
        right = emit(node[2])
        return program.value(
            "binary", [left, right],
            operator="&&" if node[0] == "and" else "||",
            purpose="Exact original source Boolean grouping",
        )

    return emit(ast)
