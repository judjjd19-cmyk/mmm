"""Lossless completion of model-transport-saturated worksheet prose.

A 160-character decoder field is NOT evidence that a gameplay instruction
ended at 160 characters. Its canonical source field can hold up to 512. If
a bounded page ends with an unfinished clause near its transport boundary,
the host requests only a bounded SUFFIX, appends it to the exact original
bytes, revalidates against the canonical schema, and checkpoint-publishes
the complete record. The model cannot rewrite, shorten, reorder or replace
already accepted requirements or row identities.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from copy import deepcopy
from typing import Any

from jsonschema import Draft202012Validator

from .model_output_atomicity_contract import (
    effective_structured_output_token_ceiling,
)
from .worksheet_atomic_chunker import worksheet_chunk_schema

# This only handles unconstrained prose strings. Enumerated source hooks,
# state DSL, exact IDs, Java ABI selectors and original user literals never
# pass this predicate. Both lengths come from the existing schema contracts.
_END_MARKERS = (".", "!", "?", ";", "。", "！", "？")
_CONNECTIVES = frozenset({
    "a", "an", "and", "as", "at", "be", "been", "by", "for", "from",
    "in", "into", "is", "it", "of", "on", "or", "so", "the", "then",
    "to", "with", "without", "that", "this", "when", "while", "after",
    "before", "must", "should", "will", "was", "were", "are", "has",
    "have", "had", "not", "only", "also", "no", "if", "each", "all",
})


def _source_word(token: str) -> str:
    word = token.casefold()
    if len(word) > 5 and word.endswith("ing"):
        word = word[:-3]
    elif len(word) > 5 and word.endswith("ed"):
        word = word[:-2]
    elif len(word) > 5 and word.endswith("ly"):
        word = word[:-2]
    elif len(word) > 4 and word.endswith("s"):
        word = word[:-1]
    return word


def _require_source_anchored_tail(
    source_text: str, accepted_prefix: str, suffix: str,
) -> None:
    """Do not let model-only suffix text add a new source actor or action.

    This is a *conservative lexical gate*, not a proof that two natural
    language sentences mean the same thing. Unexplained vocabulary keeps
    the work unresolved rather than silently adding gameplay. The canonical
    source or previously accepted immutable prefix must own each new content
    word and number. This works across Latin and Unicode word tokens.
    """
    authority = source_text + " " + accepted_prefix
    known = {_source_word(word) for word in
             re.findall(r"[^\\W_]+", authority.casefold())}
    unknown = [
        word for word in re.findall(r"[^\\W_]+", suffix.casefold())
        if _source_word(word) not in known
        and word not in _CONNECTIVES
    ]
    if unknown:
        raise ValueError(
            "WORKSHEET_SEMANTIC_TAIL_UNGROUNDED_SOURCE_WORDS: "
            + ", ".join(list(dict.fromkeys(unknown))[:12])
        )


def _needs_completion(
    value: Any, transport: Mapping[str, Any],
    canonical: Mapping[str, Any],
) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    if (transport.get("type") != "string"
            or canonical.get("type") != "string"
            or any(k in transport for k in ("const", "enum", "pattern"))
            or any(k in canonical for k in ("const", "enum", "pattern"))):
        return False
    cap = transport.get("maxLength")
    maximum = canonical.get("maxLength")
    if not isinstance(cap, int) or not isinstance(maximum, int):
        return False
    # At the wire limit a syntactically complete clause might still be
    # shortened. Do not rewrite finished clauses. Very near the limit, an
    # unterminated sentence is strong evidence of truncation pressure.
    return (cap < maximum
            and cap - 4 <= len(value) <= cap
            and not value.rstrip().endswith(_END_MARKERS))


def _append_source_owned_tail(
    request: Any, *, concern: str, field: str, row_index: int,
    prefix: str, record: Mapping[str, Any], canonical_field: Mapping[str, Any],
) -> str:
    from .fixed_template_generation import generate_fixed_template_value

    maximum = canonical_field.get("maxLength")
    if not isinstance(maximum, int) or maximum <= len(prefix):
        raise ValueError(
            "WORKSHEET_SEMANTIC_FIELD_CANONICAL_CAPACITY_MISSING: "
            + request.section + "." + concern + "." + field
        )
    tail_schema = {
        "type": "object",
        "properties": {
            "tail": {"type": "string", "minLength": 1,
                     "maxLength": maximum - len(prefix)},
        },
        "required": ["tail"],
        "additionalProperties": False,
    }
    from .authored_structured_design import _feature_original_source_text
    source_text = _feature_original_source_text(request.feature) or request.prompt
    evidence = {
        "original_source": source_text,
        "feature": request.prompt,
        "section": request.section,
        "concern": concern,
        "field": field,
        "row_index": row_index,
        "accepted_exact_prefix": prefix,
        # The already accepted other fields are read-only context; they may
        # not be altered by this model call.
        "same_record_other_fields": {
            key: value for key, value in record.items() if key != field
        },
        "canonical_max_length": maximum,
    }
    if request.budget is not None:
        request.budget.consume(
            "structured." + request.section + ".source_field_completion")
    result = generate_fixed_template_value(
        request.router, "planner",
        (
            {"role": "system", "content": (
                "Continue an unfinished model-transport-limited gameplay "
                "sentence. The accepted prefix is immutable and will be "
                "appended by the host. Return only the missing suffix without "
                "copying the prefix, and complete its existing condition or "
                "action as a finite, grammatically finished instruction. "
                "Preserve the original requirement and accepted record; "
                "do not introduce a different gameplay feature, invented "
                "external API, state owner or action. No JSON text in tail."
            )},
            {"role": "user", "content": json.dumps(
                evidence, ensure_ascii=False, sort_keys=True, default=str)},
        ),
        response_schema=tail_schema, enable_tools=False,
        description="Finish one saturated semantic worksheet field without rewriting its source",
        output_token_ceiling=effective_structured_output_token_ceiling(tail_schema),
    )
    Draft202012Validator(tail_schema).validate(result)
    joined = prefix + result["tail"]
    Draft202012Validator(canonical_field).validate(joined)
    _require_source_anchored_tail(source_text, prefix, result["tail"])
    if not joined.strip().endswith(_END_MARKERS):
        raise ValueError(
            "WORKSHEET_SEMANTIC_FIELD_CONTINUATION_UNFINISHED: "
            + request.section + "." + concern + "." + field
        )
    return joined


def complete_saturated_concern_rows(
    request: Any,
    concern: str,
    pages: Sequence[tuple[int, Sequence[str]]],
    rows: Sequence[Mapping[str, Any]],
    results: Sequence[tuple[int, Mapping[str, Any]]],
) -> tuple[list[dict[str, Any]], list[tuple[int, dict[str, Any]]]]:
    """Return full source-owned rows and same-order checkpoint projections.

    Existing short/finished outputs have zero additional model calls. Every
    expanded field is checked against its *canonical* original source schema.
    The new text is written into all matching page projections before the
    caller's one atomic batch checkpoint, never as an independent partial
    acceptance.
    """
    output_rows = [deepcopy(dict(row)) for row in rows]
    output_results = [(index, deepcopy(dict(value))) for index, value in results]
    if request.section == "state_model" or not output_rows:
        return output_rows, output_results

    by_index = {index: data for index, data in output_results}
    if len(by_index) != len(output_results):
        raise ValueError("WORKSHEET_SEMANTIC_COMPLETION_PAGE_INDEX_DUPLICATE")

    for index, projection in pages:
        if index not in by_index:
            raise ValueError("WORKSHEET_SEMANTIC_COMPLETION_PAGE_MISSING")
        transport = worksheet_chunk_schema(
            request.section, projection,
            record_counts={concern: len(output_rows)},
        )
        canonical = worksheet_chunk_schema(
            request.section, projection,
            record_counts={concern: len(output_rows)},
            model_transport=False,
        )
        visible = by_index[index].get(concern)
        if not isinstance(visible, list) or len(visible) != len(output_rows):
            raise ValueError("WORKSHEET_SEMANTIC_COMPLETION_ROW_DRIFT")
        tfields = transport["properties"][concern]["items"]["properties"]
        cfields = canonical["properties"][concern]["items"]["properties"]
        for row_index, row in enumerate(output_rows):
            for field in tfields:
                prior = row.get(field)
                # A full-row author might already have supplied longer text;
                # never change it or treat it as an invalid 160-char page.
                if _needs_completion(prior, tfields[field], cfields[field]):
                    if visible[row_index].get(field) != prior:
                        raise ValueError(
                            "WORKSHEET_SEMANTIC_COMPLETION_SOURCE_DRIFT")
                    finished = _append_source_owned_tail(
                        request, concern=concern, field=field,
                        row_index=row_index, prefix=prior,
                        record=row, canonical_field=cfields[field],
                    )
                    row[field] = finished
                    visible[row_index][field] = finished
        Draft202012Validator(canonical).validate(by_index[index])
    return output_rows, output_results
