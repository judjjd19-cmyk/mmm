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
import json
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
    return (cap <= maximum
            and cap - 4 <= len(value) <= cap
            and not value.rstrip().endswith(_END_MARKERS))


def _is_closed_reauthored_prose(value: str, canonical_max: int) -> bool:
    """Reject obvious open output; punctuation is not semantic proof.

    Predicate expressions, identifiers and natural-language descriptions
    need not end with a full stop. A result that again reaches its true
    canonical bound is suspect, as are dangling delimiters or connectives.
    """
    if not isinstance(value, str) or not value or value != value.strip():
        return False
    if len(value) >= canonical_max - 4:
        return False
    if value.endswith((",", ":", ";", "-", "/", "(", "[", "{")):
        return False
    last = value.rstrip(".!?。！？").rsplit(None, 1)[-1].lower()
    return last not in {
        "and", "or", "not", "because", "while", "when", "if",
        "is", "are", "was", "were", "a", "an", "the", "to", "of", "by",
    }



def _has_unresolved_reauthored_field(
    *, section: str, concern: str, field: str,
    value: str, canonical_field: Mapping[str, Any],
) -> bool:
    """Apply the normal authored-page placeholder gate to repaired fields."""
    from .authored_structured_design import _unresolved_authored_page

    return bool(_unresolved_authored_page(
        {concern: [{field: value}]},
        {"properties": {concern: {"items": {
            "required": [field],
            "properties": {field: dict(canonical_field)},
        }}}},
        section=section,
    ))


def _author_source_anchored_single_row_field(
    request: Any, *, concern: str, field: str, row_index: int,
    row_count: int, record: Mapping[str, Any],
    canonical_field: Mapping[str, Any], original_source: str,
    all_rows: Sequence[Mapping[str, Any]],
) -> str | None:
    """Replace a saturated multirow field with one bounded semantic row unit.

    Multirow JSON often forces each field down to ~160 characters even when
    canonical storage permits more. Reasking for the *feature* in a 512-char
    string only repeats the same truncation. Instead, make one independent
    record/field boundary, with host-frozen sibling identity and one exact
    canonical field contract. No text from an unfinished sibling is treated
    as evidence; all four rows remain an atomic host transaction.
    """
    if row_count <= 1 or canonical_field.get("type") != "string":
        return None
    if any(k in canonical_field for k in ("enum", "const", "pattern")):
        return None
    from .fixed_template_generation import generate_fixed_template_value
    from .model_output_atomicity_contract import (
        effective_structured_output_token_ceiling,
    )
    from .planning_timing_provenance import invented_numeric_timing_fields
    from .task_template_catalog import load_record_template
    from .llama_finish_reason_contract import (
        CONTEXT_PRESSURE, OUTPUT_EXHAUSTED, completion_boundary_error,
    )
    from .structured_output import StructuredOutputValidationError

    def stable_context(row: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
        certain: dict[str, Any] = {}
        uncertain: list[str] = []
        for name, value in row.items():
            if name == field:
                continue
            # A prior page can already contain a decoder-clipped sibling.
            # Such text is not a trustworthy row anchor or source evidence.
            if isinstance(value, str) and (
                not value.strip()
                or (len(value) >= 128 and not value.rstrip().endswith(_END_MARKERS))
            ):
                uncertain.append(name)
            else:
                certain[name] = value
        return certain, uncertain

    stable, excluded = stable_context(record)
    if not stable:
        # Without even one stable sibling there is no row-specific identity;
        # use the ordinary full-field recovery, never invent an ordinal rule.
        return None
    if len(all_rows) != row_count:
        raise ValueError("WORKSHEET_ATOMIC_ROW_CARDINALITY_DRIFT")
    signatures = [
        json.dumps(stable_context(row)[0], sort_keys=True,
                   ensure_ascii=False, default=str)
        for row in all_rows
    ]
    if len(set(signatures)) != row_count:
        # An ordinal alone cannot distinguish semantically identical rows.
        # Reuse the old whole-field author rather than inventing identities.
        return None

    schema = {
        "type": "object",
        "properties": {field: deepcopy(dict(canonical_field))},
        "required": [field], "additionalProperties": False,
    }
    try:
        ceiling = effective_structured_output_token_ceiling(
            schema, absolute_ceiling=None,
        )
    except ValueError:
        return None
    task = load_record_template(
        f"feature/{request.section}/{concern}"
    )
    feature = getattr(request, "feature", None)
    feature_statement = (
        feature.get("statement") if isinstance(feature, Mapping) else None
    )
    evidence = {
        "original_user_source": original_source,
        "feature_statement": (
            feature_statement if isinstance(feature_statement, str) else None
        ),
        "section": request.section,
        "concern": concern,
        "field": field,
        "host_fixed_record_index": row_index,
        "host_fixed_record_count": row_count,
        "trusted_sibling_fields": stable,
        "excluded_unfinished_sibling_fields": excluded,
        "concern_task": task.get("task", ""),
        "concern_rules": task.get("rules", ()),
    }
    if request.budget is not None:
        request.budget.consume(
            f"structured.{request.section}.atomic_row_field_reauthor"
        )
    try:
        answer = generate_fixed_template_value(
            request.router, "planner", (
                {"role": "system", "content": (
                    "Author one complete semantic field for ONLY the specified "
                    "single existing record, using its trusted sibling values "
                    "as the fixed record identity. Never narrate all records or "
                    "the whole feature as the field value. This is an atomic "
                    "single-row authoring operation, not a continuation of a "
                    "truncated draft. Other row and field values are immutable. "
                    "Do not turn a design decision into claimed original-source "
                    "evidence or invent external API facts. Return only the "
                    "schema-constrained field object."
                )},
                {"role": "user", "content": json.dumps(
                    evidence, ensure_ascii=False, sort_keys=True, default=str,
                )},
            ),
            response_schema=schema,
            media_paths=getattr(request, "media_paths", ()),
            enable_tools=False,
            description="Author one source-anchored atomic worksheet field.",
            output_token_ceiling=ceiling,
        )
    except StructuredOutputValidationError:
        return None
    except Exception as exc:
        boundary = completion_boundary_error(exc)
        if boundary is not None and boundary.kind in {
            CONTEXT_PRESSURE, OUTPUT_EXHAUSTED,
        }:
            return None
        raise
    if not Draft202012Validator(schema).is_valid(answer):
        return None
    candidate = answer[field]
    cap = canonical_field["maxLength"]
    if not (_is_closed_reauthored_prose(candidate, cap)
            and not _has_unresolved_reauthored_field(
                section=request.section, concern=concern, field=field,
                value=candidate, canonical_field=canonical_field,
            )
            and not invented_numeric_timing_fields(
                original_source, section=request.section, concern=concern,
                value={concern: [{**record, field: candidate}]},
            )):
        return None
    return candidate


def _reauthor_nonverbatim_field(
    request: Any, *, concern: str, field: str, row_index: int,
    prefix: str, record: Mapping[str, Any], canonical_field: Mapping[str, Any],
    original_source: str, row_count: int = 1,
    all_rows: Sequence[Mapping[str, Any]] = (),
) -> str:
    """Repair a saturated *model paraphrase*, not an original-source quote.

    Only a byte-identical user quotation may be continued mechanically.
    When a constrained model transport truncated a newly authored semantic
    sentence, the candidate is invalidated and the whole field is generated
    again under its canonical schema. Other fields and the host row identity
    are retained, and the caller publishes only the complete validated batch.
    This is unverified design authoring, never proof of source entailment.
    """
    from .fixed_template_generation import generate_fixed_template_value
    from .model_output_atomicity_contract import (
        effective_structured_output_token_ceiling,
    )
    from .planning_timing_provenance import invented_numeric_timing_fields
    from .task_template_catalog import load_record_template
    from .llama_finish_reason_contract import (
        CONTEXT_PRESSURE, OUTPUT_EXHAUSTED, completion_boundary_error,
    )
    from .structured_output import StructuredOutputValidationError

    if not original_source.strip():
        raise ValueError("WORKSHEET_SEMANTIC_REAUTHOR_ORIGINAL_SOURCE_REQUIRED")
    if not any(callable(getattr(request.router, name, None)) for name in (
        "generate_structured_data", "generate_text", "generate_tool_decision"
    )):
        raise ValueError("WORKSHEET_SEMANTIC_REAUTHOR_MODEL_UNAVAILABLE")

    schema = {
        "type": "object",
        "properties": {"complete_field": deepcopy(dict(canonical_field))},
        "required": ["complete_field"], "additionalProperties": False,
    }
    field_schema = schema["properties"]["complete_field"]
    if (field_schema.get("type") != "string"
            or not isinstance(field_schema.get("maxLength"), int)
            or field_schema["maxLength"] < len(prefix)):
        raise ValueError("WORKSHEET_SEMANTIC_REAUTHOR_NOT_PROSE")
    source_anchored = _author_source_anchored_single_row_field(
        request, concern=concern, field=field, row_index=row_index,
        row_count=row_count, record=record, canonical_field=canonical_field,
        original_source=original_source, all_rows=all_rows,
    )
    if source_anchored is not None:
        return source_anchored

    template = load_record_template(
        f"feature/{request.section}/{concern}"
    )
    evidence = {
        "original_user_source": original_source,
        "active_feature": request.prompt,
        "section": request.section,
        "concern": concern,
        "field": field,
        "row_index": row_index,
        "concern_task": template.get("task", ""),
        "concern_rules": template.get("rules", ()),
        "sibling_fields": {
            key: value for key, value in record.items() if key != field
        },
        "transport_field_length": len(prefix),
        "reason": "model_transport_field_saturation",
    }
    # A bounded two-stage representation repair, not repeated sampling of
    # the same failed text. First try the canonical field. If that is still
    # unfinished, request independent complete clauses and assemble only
    # host-validated sentences. No arbitrary tail can be synthesized.
    clauses_schema = {
        "type": "object",
        "properties": {"clauses": {
            "type": "array", "minItems": 1, "maxItems": 4,
            "items": {
                "type": "string", "minLength": 1,
                "maxLength": min(len(prefix), field_schema["maxLength"]),
            },
        }},
        "required": ["clauses"], "additionalProperties": False,
    }
    for mode, active_schema in (
        ("complete_field", schema), ("clauses", clauses_schema),
    ):
        if request.budget is not None:
            request.budget.consume(
                f"structured.{request.section}.semantic_field_reauthor"
            )
        evidence["requested_representation"] = mode
        try:
            answer = generate_fixed_template_value(
                request.router, "planner", (
                    {"role": "system", "content": (
                        "Reauthor this incomplete semantic field using the "
                        "original requirement and fixed sibling fields. The "
                        "truncated draft is not an accepted source quotation. "
                        "Generate a complete independent replacement, not an "
                        "appended tail. In clauses mode, return separate complete "
                        "sentences in order; the host will assemble and validate "
                        "them. Do not invent user requirements or verified facts. "
                        "Return only the schema-constrained response."
                    )},
                    {"role": "user", "content": json.dumps(
                        evidence, ensure_ascii=False, sort_keys=True, default=str,
                    )},
                ),
                response_schema=active_schema,
                media_paths=getattr(request, "media_paths", ()),
                enable_tools=False,
                description="Independently reauthor incomplete worksheet prose.",
                output_token_ceiling=effective_structured_output_token_ceiling(
                    active_schema, absolute_ceiling=None,
                ),
            )
        except StructuredOutputValidationError:
            # A failed decoder shape is not an accepted source decision.
            evidence["previous_repair_rejected"] = "Invalid bounded response"
            continue
        except Exception as exc:
            boundary = completion_boundary_error(exc)
            if boundary is not None and boundary.kind in {
                CONTEXT_PRESSURE, OUTPUT_EXHAUSTED,
            }:
                evidence["previous_repair_rejected"] = "Transport exhausted"
                continue
            raise
        if not Draft202012Validator(active_schema).is_valid(answer):
            evidence["previous_repair_rejected"] = "Invalid field schema"
            continue
        if mode == "complete_field":
            candidate = answer["complete_field"]
        else:
            parts = [part.strip() for part in answer["clauses"]]
            if (len(set(parts)) != len(parts)
                    or any(not part.endswith(_END_MARKERS) for part in parts)):
                evidence["previous_repair_rejected"] = "Unfinished or duplicated clause"
                continue
            candidate = " ".join(parts)
        # A valid whole-field regeneration may naturally share the
        # original draft's beginning. It is never a host-spliced suffix.
        # Length, structural closure and source-dependent validation control
        # acceptance, not character-level similarity to an old model draft.
        if (candidate != prefix
                and _is_closed_reauthored_prose(
                    candidate, field_schema["maxLength"],
                )
                and Draft202012Validator(canonical_field).is_valid(candidate)
                and not _has_unresolved_reauthored_field(
                    section=request.section, concern=concern, field=field,
                    value=candidate, canonical_field=canonical_field,
                )
                and not invented_numeric_timing_fields(
                    original_source, section=request.section,
                    concern=concern,
                    value={concern: [{**record, field: candidate}]},
                )):
            return candidate
        evidence["previous_repair_rejected"] = (
            "Incomplete, duplicate, appended, overlong or unsupported numeric data"
        )
    raise ValueError(
        "WORKSHEET_SEMANTIC_REAUTHOR_UNRESOLVED: "
        + request.section + "." + concern + "." + field
        + " reason=" + str(evidence.get("previous_repair_rejected", "unknown"))
    )


def _append_source_owned_tail(
    request: Any, *, concern: str, field: str, row_index: int,
    prefix: str, record: Mapping[str, Any], canonical_field: Mapping[str, Any],
    row_count: int = 1,
    all_rows: Sequence[Mapping[str, Any]] = (),
) -> str:
    """Restore proven original bytes or reauthor the whole unverified field."""
    from .authored_structured_design import _feature_original_source_text

    maximum = canonical_field.get("maxLength")
    if not isinstance(maximum, int) or maximum < len(prefix):
        raise ValueError(
            "WORKSHEET_SEMANTIC_FIELD_CANONICAL_CAPACITY_MISSING: "
            + request.section + "." + concern + "." + field
        )
    original_span = _feature_original_source_text(request.feature)
    if request.feature is not None and not original_span:
        # A model summary cannot stand in for an absent original source span.
        # A standalone request without a feature wrapper uses its direct prompt.
        raise ValueError("WORKSHEET_SEMANTIC_ORIGINAL_SOURCE_REQUIRED")
    source_text = original_span or request.prompt
    if prefix in source_text:
        # Only user-source byte spans require source-verbatim continuation.
        suffix = _exact_original_continuation(source_text, prefix, maximum)
        joined = prefix + suffix
        if not joined.rstrip().endswith(_END_MARKERS):
            raise ValueError(
                "WORKSHEET_SEMANTIC_FIELD_CONTINUATION_UNFINISHED: "
                + request.section + "." + concern + "." + field
            )
    else:
        # A model-authored paraphrase, especially across languages, has no
        # legitimate original-source *textual* suffix. Rewrite the whole
        # bounded field instead of promoting arbitrary text into evidence.
        joined = _reauthor_nonverbatim_field(
            request, concern=concern, field=field, row_index=row_index,
            prefix=prefix, record=record, canonical_field=canonical_field,
            original_source=source_text, row_count=row_count,
            all_rows=all_rows,
        )
    Draft202012Validator(canonical_field).validate(joined)
    # A newly authored predicate may be a valid expression without punctuation;
    # never confuse English sentence markers with source/provenance evidence.
    return joined


def complete_saturated_concern_rows(
    request: Any,
    concern: str,
    pages: Sequence[tuple[int, Sequence[str]]],
    rows: Sequence[Mapping[str, Any]],
    results: Sequence[tuple[int, Mapping[str, Any]]],
    *,
    adaptive_transport: bool = False,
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
        if adaptive_transport:
            from .worksheet_atomic_chunker import (
                worksheet_adaptive_semantic_page_schema,
            )
            transport = worksheet_adaptive_semantic_page_schema(
                request.section, projection,
                record_counts={concern: len(output_rows)},
            )
        else:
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
                        row_count=len(output_rows),
                        all_rows=output_rows,
                    )
                    row[field] = finished
                    visible[row_index][field] = finished
        Draft202012Validator(canonical).validate(by_index[index])
    return output_rows, output_results
