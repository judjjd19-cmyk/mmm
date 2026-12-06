"""Typed, bounded transport for executable or symbolic worksheet expressions.

A formula is not narrative prose and is not necessarily a short ABI symbol.
The planner's old 160-char string transport truncated an expression silently;
its subsequent nonprose fail-closed gate aborted the entire request. This
module validates syntax-bearing formula segments, preserving every segment in
one original canonical field without appending an unverified clipped tail.

This is not a Python/Java expression compiler or a semantic correctness proof:
it checks balanced syntax, closed segment boundaries, data provenance and the
canonical host contract. Downstream implementers still own language-specific
symbol/type verification and runtime tests.
"""
from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any

from jsonschema import Draft202012Validator

_SEGMENT_MAX = 118
_SEGMENT_COUNT = 4
_DANGLING = re.compile(
    r"(?:==|!=|<=|>=|:=|&&|\|\||[=+\-*/%&|^<>!,:.({\[])\s*$"
)
_DANGLING_WORD = re.compile(
    r"\b(?:and|or|not|in|is|mod|if|else|then|by|of|to|return|with)\s*$",
    re.IGNORECASE,
)
_REPEATED = re.compile(r"(.)\1{23,}")


def _no_mixed_confusable_identifier_scripts(expression: str) -> bool:
    """Mixed Latin/Greek/Cyrillic inside one identifier is likely corruption.

    Korean/Latin combinations are deliberately allowed in user-selected
    identifiers; Latin/Cyrillic confusables such as recipе (Cyrillic e) are
    not silently published as new state variables.
    """
    for word in re.findall(r"[^\W\d][\w]*", expression, flags=re.UNICODE):
        scripts: set[str] = set()
        for letter in word:
            if not letter.isalpha():
                continue
            name = unicodedata.name(letter, "")
            for script in ("LATIN", "GREEK", "CYRILLIC"):
                if script in name:
                    scripts.add(script)
        if len(scripts) > 1:
            return False
    return True


def is_closed_symbolic_expression(value: str, cap: int | None) -> bool:
    """Check complete lexical units and delimiter balance, not a final period."""
    if (not isinstance(value, str) or not value or value != value.strip()
            or (cap is not None and len(value) >= cap - 3) or _REPEATED.search(value)
            or not _no_mixed_confusable_identifier_scripts(value)):
        return False
    from .authored_structured_design import (
        _is_model_protocol_contamination, _UNAUTHORED_TEXT,
    )
    if _is_model_protocol_contamination(value) or value.casefold() in _UNAUTHORED_TEXT:
        return False
    pairs = {")": "(", "]": "[", "}": "{"}
    stack: list[str] = []
    quote = None
    escaped = False
    for char in value:
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char in ("'", '"'):
            quote = char
        elif char in "([{":
            stack.append(char)
        elif char in ")]}":
            if not stack or stack.pop() != pairs[char]:
                return False
    if quote or stack:
        return False
    for statement in value.split(";"):
        text = statement.strip()
        if not text or _DANGLING.search(text) or _DANGLING_WORD.search(text):
            return False
        # A single bounded segment must carry one assignment/predicate,
        # not a repeated concatenation of many implicit statements.
        # Exclude comparison operators from the assignment count.
        if len(re.findall(r"(?<![=!<>])=(?!=)", text)) > 1:
            return False
        if text.endswith(("…", "...", "\\", "->", "=>")):
            return False
    return True


def symbolic_segments_schema(anchors: Sequence[str]) -> dict[str, Any]:
    allowed = list(dict.fromkeys(str(x) for x in anchors if str(x)))
    if not allowed:
        allowed = ["original_user_source"]
    schema = {
        "type": "object",
        "properties": {
            "basis": {"type": "string", "enum": allowed},
            "segments": {
                "type": "array",
                "items": {
                    "type": "string", "minLength": 1,
                    "maxLength": _SEGMENT_MAX,
                },
                "minItems": 1, "maxItems": _SEGMENT_COUNT,
            },
        },
        "required": ["basis", "segments"],
        "additionalProperties": False,
    }
    from .model_output_atomicity_contract import (
        assert_atomic_model_schema, effective_structured_output_token_ceiling,
    )
    assert_atomic_model_schema(schema, surface="worksheet symbolic expression")
    effective_structured_output_token_ceiling(schema, absolute_ceiling=None)
    return schema


def render_symbolic_segments(
    response: Any, schema: Mapping[str, Any],
    canonical_field: Mapping[str, Any],
) -> str | None:
    if not isinstance(response, Mapping):
        return None
    if not Draft202012Validator(schema).is_valid(response):
        return None
    values = response["segments"]
    cleaned: list[str] = []
    for value in values:
        if not is_closed_symbolic_expression(value, _SEGMENT_MAX):
            return None
        if ";" in value:
            # Segment-to-statement boundaries are host-owned. A segment
            # cannot smuggle a second unvalidated instruction inside it.
            return None
        cleaned.append(value)
    if len(set(cleaned)) != len(cleaned):
        return None
    candidate = "; ".join(cleaned)
    if not Draft202012Validator(canonical_field).is_valid(candidate):
        return None
    if not is_closed_symbolic_expression(
        candidate, canonical_field.get("maxLength"),
    ):
        return None
    return candidate


def symbolic_expression_requires_reauthor(
    value: Any, transport: Mapping[str, Any],
    canonical: Mapping[str, Any],
) -> bool:
    if (not isinstance(value, str)
            or transport.get("type") != "string"
            or canonical.get("type") != "string"
            or any(tag in transport or tag in canonical
                   for tag in ("enum", "const", "pattern"))):
        return False
    cap = transport.get("maxLength")
    if not isinstance(cap, int):
        from .token_budgeted_text import is_token_budgeted_text
        return (is_token_budgeted_text(transport)
                and not is_closed_symbolic_expression(value, None))
    return (len(value) >= cap - 3
            or not is_closed_symbolic_expression(value, cap))


def author_symbolic_expression(
    request: Any, *, concern: str, field: str, row_index: int,
    record: Mapping[str, Any], all_rows: Sequence[Mapping[str, Any]],
    canonical_field: Mapping[str, Any], original_source: str,
    transport_bounds: Mapping[str, int] | None = None,
) -> str:
    """One bounded atomic source-oriented author, not repeated prose retries."""
    from .fixed_template_generation import generate_fixed_template_value
    from .model_output_atomicity_contract import (
        effective_structured_output_token_ceiling,
    )
    from .worksheet_atomic_proposition import stable_sibling_evidence
    from .planning_timing_provenance import invented_numeric_timing_fields
    from .structured_output import StructuredOutputValidationError

    if not original_source.strip():
        raise ValueError("WORKSHEET_SYMBOLIC_SOURCE_REQUIRED")
    if not any(callable(getattr(request.router, name, None)) for name in (
        "generate_text", "generate_structured_data", "generate_tool_decision",
    )):
        raise ValueError("WORKSHEET_SYMBOLIC_MODEL_UNAVAILABLE")
    if (canonical_field.get("type") != "string"
            or any(k in canonical_field for k in ("enum", "const", "pattern"))):
        raise ValueError("WORKSHEET_SYMBOLIC_NONEXPRESSION_FIELD")
    siblings, excluded = stable_sibling_evidence(
        record, field=field, transport_bounds=transport_bounds,
        section=request.section, concern=concern,
    )
    from .worksheet_row_identity import semantic_repair_row_scope
    if dict(record) != dict(all_rows[row_index]):
        raise ValueError("WORKSHEET_SYMBOLIC_ROW_SOURCE_DRIFT")
    try:
        row_scope = semantic_repair_row_scope(
            all_rows, row_index=row_index, field=field,
            accepted_siblings=[
                stable_sibling_evidence(
                    r, field=field, transport_bounds=transport_bounds,
                    section=request.section, concern=concern,
                )[0] for r in all_rows
            ],
            transport_bounds=transport_bounds,
        )
    except ValueError as exc:
        raise ValueError("WORKSHEET_SYMBOLIC_ROW_IDENTITY_UNPROVEN") from exc
    schema = symbolic_segments_schema(list(siblings) or ["original_user_source"])
    feature = getattr(request, "feature", None)
    statement = feature.get("statement") if isinstance(feature, Mapping) else None
    evidence = {
        "original_user_source": original_source,
        "active_feature_statement": statement,
        "section": request.section,
        "concern": concern,
        "field": field,
        "host_record_index": row_index,
        "host_record_count": len(all_rows),
        "accepted_sibling_candidates": siblings,
        "excluded_unfinished_sibling_fields": excluded,
        "host_row_disambiguation": row_scope,
        "previous_truncated_draft_not_evidence": True,
        # Keep source, stable same-row bindings and field ownership only.
        # The entire previously authored worksheet is not source evidence.
        # It can contain thousands of model-invented tokens that distract a
        # small model and cause it to copy an unfinished semantic explanation.
    }
    if request.budget is not None:
        request.budget.consume(
            "structured." + request.section + ".symbolic_expression"
        )
    try:
        answer = generate_fixed_template_value(
            request.router, "planner", (
                {"role": "system", "content": (
                    "Author exactly the source-owned symbolic calculation "
                    "requested by the host as one to four COMPLETE, independent "
                    "short expressions. Each segment is one complete formula "
                    "statement (not a free-text explanation or incomplete "
                    "suffix). Do not copy, assume continuation of, or complete "
                    "a clipped prior model output. Preserve the existing "
                    "state variables and the original requirement; do not "
                    "invent external API/Java facts. Return only constrained JSON."
                )},
                {"role": "user", "content": json.dumps(
                    evidence, ensure_ascii=False, sort_keys=True, default=str,
                )},
            ),
            response_schema=schema,
            enable_tools=False,
            media_paths=getattr(request, "media_paths", ()),
            description="Author bounded symbolic worksheet statements.",
            output_token_ceiling=effective_structured_output_token_ceiling(
                schema, absolute_ceiling=None,
            ),
        )
    except StructuredOutputValidationError as exc:
        raise ValueError(
            "WORKSHEET_SYMBOLIC_UNRESOLVED: model schema violation"
        ) from exc
    candidate = render_symbolic_segments(answer, schema, canonical_field)
    if candidate is None:
        raise ValueError(
            "WORKSHEET_SYMBOLIC_UNRESOLVED: malformed or unfinished expressions"
        )
    from .worksheet_row_identity import assert_repaired_row_is_distinct
    try:
        assert_repaired_row_is_distinct(
            all_rows, row_index=row_index, field=field, candidate=candidate,
        )
    except ValueError as exc:
        raise ValueError("WORKSHEET_SYMBOLIC_ROW_COLLISION") from exc
    if invented_numeric_timing_fields(
        original_source, section=request.section, concern=concern,
        value={concern: [{**record, field: candidate}]},
    ):
        raise ValueError("WORKSHEET_SYMBOLIC_UNRESOLVED: unsupported timing")
    return candidate


__all__ = [
    "is_closed_symbolic_expression", "symbolic_segments_schema",
    "render_symbolic_segments", "symbolic_expression_requires_reauthor",
    "author_symbolic_expression",
]
