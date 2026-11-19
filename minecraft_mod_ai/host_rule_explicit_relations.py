"""Lower explicit original-source comparisons using only checked runtime inputs.

A model cannot invent its own comparator from a list of numbers. If the exact
original source supplies a named expression such as "current >= minimum and
current <= maximum", the host resolves identifiers to preverified callback
inputs and constructs typed RuleProgram nodes without LLM inference. Other
natural language relations remain separate unresolved authoring work.
"""
from __future__ import annotations

import re
from collections.abc import Mapping

_COMPARISON = re.compile(
    r"\b(?P<lhs>[A-Za-z_][A-Za-z0-9_]*)\s*"
    r"(?P<op>>=|<=|==|!=|>|<)\s*"
    r"(?P<rhs>[A-Za-z_][A-Za-z0-9_]*)\b"
)
_AND = frozenset({"and", "&&", "그리고", "및"})
_OR = frozenset({"or", "||", "또는"})


def compile_explicit_original_source_relations(program, source: str):
    """Return a fully typed boolean value ref, or None when not source-proven.

    No string-to-Java conversion, raw expression, arbitrary literal or API
    lookup is allowed; actual source identifiers must exactly name currently
    materialized bound values. The connective BETWEEN each comparison must
    also be present in the user's original source.
    """
    if not isinstance(source, str) or not source.strip():
        return None
    bindings = program.behavior.get("runtime_source_values") or {}
    if not isinstance(bindings, Mapping) or not bindings:
        return None
    matches = list(_COMPARISON.finditer(source))
    if not matches:
        return None
    # Comparing two named values is not permission to DROP another condition
    # from the same original occurrence. Resolve the entire condition clause,
    # not a matching substring. Unknown preceding or trailing conjuncts must
    # continue as explicit unresolved source work instead of being silently
    # erased from a Java predicate.
    prefix = source[:matches[0].start()]
    triggers = list(re.finditer(
        r"(?i)\b(?:only\s+when|when|only\s+if|if|while)\b",
        prefix,
    ))
    if triggers:
        before_comparison = prefix[triggers[-1].end():].strip()
        if before_comparison.strip(" (") not in {"", "("}:
            return None
    trailing = source[matches[-1].end():].strip()
    # A trailing explanatory clause after punctuation is not part of the
    # predicate. An unparsed AND/OR/condition before that delimiter is.
    tail_clause = re.split(r"[,;.!?]", trailing, maxsplit=1)[0].strip()
    if re.match(r"(?i)^(?:and|or|&&|\|\||while|if|when)\b", tail_clause):
        return None
    planned = []
    previous = None
    for match in matches:
        lhs, rhs = match["lhs"], match["rhs"]
        if lhs not in bindings or rhs not in bindings or lhs == rhs:
            return None
        left, right = bindings[lhs], bindings[rhs]
        if left == right or left not in program.active or right not in program.active:
            return None
        try:
            if program._infer(
                "binary", [left, right], {"operator": match["op"]}
            ) != "boolean":
                return None
        except ValueError:
            return None
        connector = None
        if previous is not None:
            bridge = source[previous.end():match.start()].strip().casefold()
            if bridge in _AND:
                connector = "&&"
            elif bridge in _OR:
                connector = "||"
            else:
                return None
        planned.append((left, match["op"], right, connector))
        previous = match
    # No accepted text edits until EVERY declared comparison is complete
    # and the overall source expression has been checked.
    results = []
    for left, op, right, connector in planned:
        current = program.value(
            "binary", [left, right], operator=op,
            purpose="Original-source typed comparison",
        )
        if results:
            current = program.value(
                "binary", [results[-1], current], operator=connector,
                purpose="Original-source typed Boolean connective",
            )
        results.append(current)
    return results[-1]
