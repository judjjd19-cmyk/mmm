"""Lossless completion of model-transport-saturated worksheet prose.

A 160-character decoder field is NOT evidence that a gameplay instruction
ended at 160 characters. Its canonical source field can hold up to 512. If
a bounded page ends with an unfinished clause near its transport boundary,
the host restores only an unambiguous suffix that is present byte-for-byte
in the original user source. A model-generated paraphrase or contradictory
suffix is never accepted as semantic proof. The host revalidates the canonical
schema and checkpoint-publishes only the fully assembled record.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from typing import Any

from jsonschema import Draft202012Validator

from .worksheet_atomic_chunker import worksheet_chunk_schema

# This only handles unconstrained prose strings. Enumerated source hooks,
# state DSL, exact IDs, Java ABI selectors and original user literals never
# pass this predicate. Both lengths come from the existing schema contracts.
_END_MARKERS = (".", "!", "?", ";", "。", "！", "？")
def _require_source_anchored_tail(
    source_text: str, accepted_prefix: str, suffix: str,
) -> None:
    """Require byte-for-byte original-source continuation, not shared words.

    A model can express an opposite action using only words from the source:
    'never spawn monsters' -> 'never spawn monsters and spawn monsters'.
    Set inclusion or punctuation alone cannot prove semantic preservation.
    An exact original contiguous span is a necessary source-owned proof.
    """
    if (not isinstance(source_text, str) or not isinstance(accepted_prefix, str)
            or not accepted_prefix or not isinstance(suffix, str)
            or not suffix or accepted_prefix + suffix not in source_text):
        raise ValueError(
            "WORKSHEET_SEMANTIC_TAIL_NOT_IN_ORIGINAL_SOURCE"
        )


def _exact_original_continuation(
    source_text: str, prefix: str, maximum: int,
) -> str:
    """Recover only a uniquely determined finite sentence from original bytes.

    No LLM choice is made. If the worksheet field is a paraphrase rather
    than an exact original-source span, the semantic work remains unresolved;
    silently inventing a 'plausible' tail would change the user's mechanics.
    """
    if not source_text or not prefix or prefix not in source_text:
        raise ValueError("WORKSHEET_SEMANTIC_ORIGINAL_CONTINUATION_UNPROVEN")
    candidates = set()
    search = 0
    while (start := source_text.find(prefix, search)) >= 0:
        search = start + 1
        remaining = source_text[start + len(prefix):]
        boundary = next(
            (i + 1 for i, char in enumerate(remaining)
             if char in _END_MARKERS),
            None,
        )
        if boundary is None:
            continue
        tail = remaining[:boundary]
        if tail and len(prefix) + len(tail) <= maximum:
            candidates.add(tail)
    if len(candidates) != 1:
        raise ValueError("WORKSHEET_SEMANTIC_ORIGINAL_CONTINUATION_UNPROVEN")
    result = candidates.pop()
    _require_source_anchored_tail(source_text, prefix, result)
    return result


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
    """Deterministically restore exact source bytes; no model suffix calls."""
    from .authored_structured_design import _feature_original_source_text

    del record
    maximum = canonical_field.get("maxLength")
    if not isinstance(maximum, int) or maximum <= len(prefix):
        raise ValueError(
            "WORKSHEET_SEMANTIC_FIELD_CANONICAL_CAPACITY_MISSING: "
            + request.section + "." + concern + "." + field
        )
    source_text = _feature_original_source_text(request.feature) or request.prompt
    suffix = _exact_original_continuation(source_text, prefix, maximum)
    joined = prefix + suffix
    Draft202012Validator(canonical_field).validate(joined)
    if not joined.rstrip().endswith(_END_MARKERS):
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
