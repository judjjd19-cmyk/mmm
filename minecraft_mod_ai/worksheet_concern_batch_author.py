"""Source-faithful, bounded full-row authoring before field-page fallback.

The old planner generated each column with a separate 9B completion. It
multiplied calls and let independent columns drift semantically. This is a
generic transport optimization: one complete concern record is requested
only when the *same validated* per-field schemas fit a single atomic output.
Host cardinality, every required field, native source, checkpoint projections
and continuation receipts remain unchanged. If a full row does not fit the
decoder or context, the existing lossless field-page path remains authoritative.
"""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from copy import deepcopy
from typing import Any

from jsonschema import Draft202012Validator

from .execution_contract_policy import PLANNER_RECORD_PAGE_OUTPUT_TOKEN_CEILING
from .planning_detail_slots import DETAIL_RECORDS
from .worksheet_atomic_chunker import worksheet_chunk_schema, _chunk_projection


def full_concern_page_fields(
    section: str, concern: str,
    transport_fields: Mapping[str, Any], canonical_fields: Mapping[str, Any],
) -> dict[str, Any]:
    """Project the wire fields shared by full-row generation and completion."""
    from .worksheet_field_semantics import semantic_field_kind

    fields = {}
    for name, original_contract in transport_fields.items():
        contract = deepcopy(original_contract)
        if (section, concern, name) == ("algorithm", "atomic_mutations", "mutations"):
            from .worksheet_mutation_effects import mutation_edits_schema

            # Model state writes are rendered to the canonical string after inference.
            contract = mutation_edits_schema()
        full = canonical_fields[name]
        if (semantic_field_kind(section, concern, name) in {"prose", "symbolic"}
                and contract.get("type") == "string" and full.get("type") == "string"
                and not any(key in contract or key in full for key in ("enum", "const", "pattern"))
                and isinstance(full.get("maxLength"), int)
                and full["maxLength"] > contract.get("maxLength", 0)):
            contract["maxLength"] = full["maxLength"]
        fields[name] = contract
    return fields


def full_concern_transport_schema(
    section: str, concern: str,
    pages: Sequence[tuple[int, Sequence[str]]],
    *, record_count: int,
) -> dict[str, Any] | None:
    """Join the original exact field schemas; never weaken constraints.

    The *measured schema output ceiling*, not a fixed number of columns,
    determines when a whole record can be authored atomically.
    """
    if type(record_count) is not int or record_count < 1 or not pages:
        return None
    properties: dict[str, Any] = {}
    for _index, projection in pages:
        partial = worksheet_chunk_schema(
            section, projection, record_counts={concern: record_count})
        canonical = worksheet_chunk_schema(
            section, projection, record_counts={concern: record_count},
            model_transport=False)
        row = partial["properties"][concern]["items"]
        full_fields = canonical["properties"][concern]["items"]["properties"]
        for name, contract in full_concern_page_fields(
            section, concern, row["properties"], full_fields,
        ).items():
            if name in properties and properties[name] != contract:
                raise ValueError(
                    "FULL_CONCERN_FIELD_SCHEMA_CONFLICT: "
                    + section + "." + concern + "." + name)
            properties[name] = contract
    ordered = DETAIL_RECORDS[section][concern].split()
    if set(properties) != set(ordered):
        raise ValueError(
            "FULL_CONCERN_FIELD_COVERAGE_MISSING: "
            + section + "." + concern
        )
    item = {
        "type": "object",
        "properties": {name: properties[name] for name in ordered},
        "required": list(ordered), "additionalProperties": False,
    }
    schema = {
        "type": "object",
        "description": "Complete bounded source-owned concern: "
                       + section + "." + concern,
        "properties": {
            concern: {
                "type": "array", "minItems": record_count,
                "maxItems": record_count, "items": item,
            },
        },
        "required": [concern], "additionalProperties": False,
    }
    from .model_output_atomicity_contract import (
        assert_atomic_model_schema, effective_structured_output_token_ceiling,
    )
    # The full-row option is an optimization, never permission to ignore
    # transport limits when a feature needs many fields or nested records.
    try:
        assert_atomic_model_schema(
            schema, surface="full concern " + section + "." + concern)
        bound = effective_structured_output_token_ceiling(
            schema, absolute_ceiling=None)
    except ValueError:
        return None
    # A full record cannot request more than four ordinary planner pages'
    # decoder budget. The same record is always recoverable through the
    # unchanged field-page route if this transport exceeds the bounded
    # context available to a small model.
    if bound > 4 * PLANNER_RECORD_PAGE_OUTPUT_TOKEN_CEILING:
        return None
    return schema


def try_author_full_concern_rows(
    request: Any,
    concern: str,
    pages: Sequence[tuple[int, Sequence[str]]],
    *,
    record_count: int,
    context: Mapping[str, Any] | None = None,
) -> list[tuple[int, dict[str, Any]]] | None:
    """Produce all columns in one verified transaction, or use old pages.

    Never treat a failed/full result as completed progress. The caller's
    original per-column path remains the fallback, and only a fully checked
    whole-row result can be projected into the existing source ledger.
    """
    if (request.section == "state_model" or len(pages) < 2
            or type(record_count) is not int or record_count <= 0):
        return None
    router = request.router
    if not any(callable(getattr(router, name, None)) for name in (
            "generate_structured_data", "generate_text", "generate_tool_decision")):
        # A caller without a model transport (e.g. an already replayed
        # deterministic author) uses the existing page executor.
        return None
    schema = full_concern_transport_schema(
        request.section, concern, pages, record_count=record_count)
    if schema is None:
        return None

    from .fixed_template_generation import generate_fixed_template_value
    from .model_output_atomicity_contract import (
        effective_structured_output_token_ceiling,
    )
    from .planning_section_dependencies import SECTION_DEPENDENCIES
    from .task_template_catalog import load_record_template
    from .authored_structured_design import (
        _normalize_authored_nullable_absence, _unresolved_authored_page,
        _feature_original_source_text,
    )
    from .planning_timing_provenance import invented_numeric_timing_fields
    from .llama_finish_reason_contract import (
        CONTEXT_PRESSURE, OUTPUT_EXHAUSTED, completion_boundary_error,
    )
    from .structured_output import StructuredOutputValidationError

    prerequisites = {
        key: request.completed[key]
        for key in SECTION_DEPENDENCIES.get(request.section, ())
        if key in request.completed
    }
    original = _feature_original_source_text(request.feature) or request.prompt
    fields = schema["properties"][concern]["items"]["required"]
    task = load_record_template(
        "feature/" + request.section + "/" + concern)
    active_feature = (
        {
            "requirement_id": request.feature.get("requirement_id"),
            "statement": request.feature.get("statement"),
            "original_source_span": (
                (request.feature.get("source_span") or {}).get("text")
                if isinstance(request.feature.get("source_span"), Mapping)
                else None
            ),
        }
        if isinstance(getattr(request, "feature", None), Mapping)
        else None
    )
    evidence = {
        "original_source": original,
        "active_feature": active_feature,
        "feature_request": request.prompt,
        "section": request.section,
        "concern": concern,
        "concern_contract": {
            "task": task.get("task", ""),
            "rules": task.get("rules", ()),
        },
        "required_fields": fields,
        "host_fixed_record_count": record_count,
        "prerequisite_records": prerequisites,
        "accepted_section_context": context or {},
    }
    messages = (
        {"role": "system", "content": (
            "Author complete, source-owned concern records as atomic objects, "
            "keeping related semantic fields together. The active_feature "
            "identity owns this batch; never substitute a neighboring feature. "
            "The host already fixed "
            "the exact number of records and their complete field names. "
            "Do not add or omit gameplay requirements, source records or fields. "
            "Do not invent external APIs or verified source evidence. "
            "Every returned row must implement the specified concern rather "
            "than paraphrase an unrelated part of the feature. "
            "Where a field schema requests typed writes, output the exact "
            "typed target, operator and operand fields; never a free prose "
            "description or an invented API. "
            "Return only the schema-constrained object."
        )},
        {"role": "user", "content": json.dumps(
            evidence, ensure_ascii=False, sort_keys=True, default=str)},
    )
    if request.budget is not None:
        request.budget.consume(
            "structured." + request.section + ".full_concern_record")
    try:
        answer = generate_fixed_template_value(
            router, "planner", messages, response_schema=schema,
            media_paths=request.media_paths, enable_tools=False,
            description="Author one complete bounded concern record batch.",
            output_token_ceiling=effective_structured_output_token_ceiling(
                schema, absolute_ceiling=None),
        )
    except StructuredOutputValidationError:
        # One wide response may omit a field even when the individually
        # constrained pages are feasible. Reauthor EVERY field using the
        # original pages; the invalid wide response is not checkpointed.
        return None
    except Exception as exc:
        from .llama_completion_liveness_contract import is_degenerate_decode_error
        if is_degenerate_decode_error(exc):
            print(f"WORKSHEET_REPEATED_OUTPUT_SPLIT: {request.section}.{concern}", flush=True)
            return None
        boundary = completion_boundary_error(exc)
        if boundary is not None and boundary.kind in {
            CONTEXT_PRESSURE, OUTPUT_EXHAUSTED,
        }:
            # Field-level splitting is a measured decoder/context fallback.
            # Do not silently swallow semantic violations or unavailable models.
            return None
        raise
    Draft202012Validator(schema).validate(answer)
    answer = _normalize_authored_nullable_absence(answer, schema)
    # Decoder grammar can be stricter than the canonical storage ABI.
    # Render each typed write transaction BEFORE checking/publishing pages.
    # Do not downgrade invalid typed writes into a source-owned string.
    validated_schema = schema
    if request.section == "algorithm" and concern == "atomic_mutations":
        from .worksheet_mutation_effects import render_mutation_edits
        from .planning_detail_slots import record_field_schema
        validated_schema = deepcopy(schema)
        canonical_mutations = record_field_schema(
            "algorithm", "atomic_mutations", "mutations"
        )
        for row in answer[concern]:
            candidate = render_mutation_edits(
                row["mutations"],
                schema["properties"][concern]["items"]["properties"]["mutations"],
                canonical_mutations,
            )
            if candidate is None:
                return None
            row["mutations"] = candidate
        validated_schema["properties"][concern]["items"]["properties"][
            "mutations"
        ] = canonical_mutations
        Draft202012Validator(validated_schema).validate(answer)
    missing = _unresolved_authored_page(
        answer, validated_schema, section=request.section, section_context=context,
    )
    timing_notes = invented_numeric_timing_fields(
        request.prompt, section=request.section, concern=concern, value=answer,
    )
    if timing_notes:
        print("MMM_TIMING_REVIEW_ADVISORY: " + ", ".join(timing_notes), flush=True)
    if missing:
        # Retain required-field/protocol admission; do not duplicate semantic
        # review or reject a design based on a timing regex.
        return None
    rows = answer[concern]
    if len(rows) != record_count:
        raise ValueError("FULL_CONCERN_CARDINALITY_DRIFT: " + concern)
    # Project the whole accepted rows onto every *original* page. Downstream
    # checkpoints, row alignment, source identity and state validators receive
    # the identical structure they already consume.
    results = []
    for index, projection in pages:
        selected = _chunk_projection(request.section, projection)[concern]
        result = {concern: [
            {field: deepcopy(row[field]) for field in selected}
            for row in rows
        ]}
        page_schema = worksheet_chunk_schema(
            request.section, projection,
            record_counts={concern: record_count},
            model_transport=False)
        Draft202012Validator(page_schema).validate(result)
        results.append((index, result))
    return results
